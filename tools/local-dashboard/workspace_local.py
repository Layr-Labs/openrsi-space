"""Local Docker jobs for published problems, independent of Mac configuration."""
from concurrent.futures import CancelledError as FutureCancelledError
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import urllib.request

import jobs
import draft_local_run
from evaluator_image import load_evaluator

TOOLS_REVISION = "b93db4b98c57213f0e219dffcfb51f914cf63ce9"
MAX_REPEATS = 24


class CancelledError(FutureCancelledError):
    pass


class DockerProbeError(Exception):
    pass


def comparison_evidence(report):
    if not isinstance(report, dict):
        return {}
    evidence = {}
    source = report.get("harness_sha256")
    if isinstance(source, str) and re.fullmatch(r"[0-9a-f]{64}", source):
        evidence["source"] = source
    runtime = report.get("runtime")
    if isinstance(runtime, dict):
        identity = [runtime.get(key) for key in ("engine_version", "daemon_architecture", "execution_mode")]
        if all(isinstance(part, str) and part for part in identity):
            evidence["runtime"] = identity
    return evidence


class LocalRuns:
    def __init__(self, workspace, state, mac, bootstrap, tools):
        self.workspace, self.root = Path(workspace), Path(state) / "workspace-runs"
        self.mac, self.bootstrap, self.tools = mac, bootstrap, Path(tools)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.processes = {}

    def records(self):
        result, legacy = [], {}
        for folder in sorted(self.root.glob("*/")):
            record = jobs.read(folder / "run.json")
            if not isinstance(record, dict) or "status" not in record:
                continue
            if record["status"] in ("preparing", "running"):
                process = self.processes.get(folder.name)
                alive = jobs.active(folder / "job") or (process and process.poll() is None)
                if not alive:
                    record = {**record, "status": "failed", "error": "Local run interrupted. Start a new run to retry."}
            if "comparison" not in record:
                legacy[folder] = record
            result.append(record)
        if legacy:
            self.restore_comparisons(legacy)
        return result

    def restore_comparisons(self, records):
        from workspace_bootstrap import document

        old_ids = {folder.name for folder in records}
        launches = {}
        for path in self.root.glob("request-*.json"):
            receipt = jobs.read(path)
            ids = receipt.get("ids") if isinstance(receipt, dict) else None
            if (isinstance(ids, list) and 1 <= len(ids) <= MAX_REPEATS
                    and all(isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id) for run_id in ids)
                    and len(set(ids)) == len(ids)):
                for run_id in ids:
                    if run_id in old_ids:
                        launches[run_id] = {"batch": ids[0], "attempts": len(ids)}
        for folder, record in records.items():
            comparison = launches.get(folder.name, {}).copy()
            comparison.update(comparison_evidence(jobs.read(folder / "evidence/report.json")))
            try:
                snapshot, problem = document(jobs.read(folder / "request.json")["envelope"])
                if isinstance(problem, dict) and (problem.get("id"), problem.get("release")) == (
                        record.get("problem_id"), record.get("problem_release")):
                    comparison["problem"] = snapshot
            except (KeyError, TypeError, ValueError):
                pass
            if comparison:
                record["comparison"] = comparison

    def log(self, run_id):
        if not self.contains(run_id):
            raise ValueError("Unknown local run.")
        folder = self.root / run_id
        paths = [folder / "job/output.log", *sorted((folder / "evidence/logs").glob("*.log"))]
        sections = []
        for path in paths[-8:]:
            if path.is_file():
                with path.open("rb") as stream:
                    stream.seek(max(0, path.stat().st_size - 16384))
                    sections.append(path.name + "\n" + stream.read(16384).decode(errors="replace"))
        return {"text": "\n\n".join(sections), "path": str(folder / "evidence")}

    def contains(self, run_id):
        return isinstance(run_id, str) and bool(re.fullmatch(r"[0-9a-f]{32}", run_id)) and (
            self.root / run_id / "run.json").is_file()

    def cancel(self, run_id):
        if not self.contains(run_id):
            raise ValueError("Unknown local run.")
        folder = self.root / run_id
        jobs.write(folder / "cancel.json", {"cancelled": True})
        outcome = jobs.read(folder / "job/outcome.json", {})
        if jobs.active(folder / "job") and outcome.get("state") == "running":
            os.kill(outcome["pid"], signal.SIGTERM)

    def start(self, body):
        if set(body) - {"request_id", "run_mode", "profile", "model", "repeat", "run_name",
                        "group", "problem", "release", "max_elapsed_ms", "max_cost_microusd"}:
            raise ValueError("Unsupported local run settings.")
        for field in ("run_name", "group"):
            if not isinstance(body.get(field, ""), str) or len(body.get(field, "")) > 240:
                raise ValueError("Use a run name and group shorter than 240 characters.")
        request_id = body.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
            raise ValueError("Supply a stable request_id.")
        receipt = self.root / ("request-" + hashlib.sha256(request_id.encode()).hexdigest() + ".json")
        old = jobs.read(receipt)
        if old:
            if old["body"] != body:
                raise ValueError("request_id was already used for different settings.")
            return {"ok": True, "job": {"state": "saved", "run_ids": old["ids"]}}
        if body.get("run_mode") != "local":
            raise ValueError("This endpoint only starts local Docker runs.")
        profile = body.get("profile")
        if profile not in {p["id"] for p in self.mac.profiles()}:
            raise ValueError("Choose a registered harness.")
        saved = jobs.read(self.mac.profiles_dir / (profile + ".json"))
        settings = draft_local_run.settings({
            "access": profile if body.get("model") is not None else "none",
            "model": body.get("model") or {},
            "max_elapsed_ms": body.get("max_elapsed_ms", 1200000),
            "max_cost_microusd": body.get("max_cost_microusd", 0)}, self.mac.profiles_dir)
        repeat = body.get("repeat", 1)
        if type(repeat) is not int or not 1 <= repeat <= MAX_REPEATS:
            raise ValueError(f"Choose between 1 and {MAX_REPEATS} runs.")
        harness = Path(saved["harness"]).resolve(strict=True)
        if not harness.is_dir():
            raise ValueError("Harness folder is unavailable.")
        catalog = jobs.read(self.bootstrap.target / "catalog-packages.json", {})
        from workspace_bootstrap import document
        matches = [(envelope, *document(envelope)) for envelope in catalog.get("packages", [])
                   if (document(envelope)[1]["id"], document(envelope)[1]["release"]) ==
                   (body.get("problem"), body.get("release"))]
        if len(matches) != 1:
            raise ValueError("Choose a downloaded problem version.")
        envelope, snapshot, definition = matches[0]
        package = self.bootstrap.target / "problems" / snapshot / "package.tar"
        if not package.is_file():
            raise ValueError("Download the selected problem first.")
        ids = [uuid.uuid4().hex for _ in range(repeat)]
        comparison = {"batch": ids[0], "attempts": repeat, "problem": snapshot}
        for run_id in ids:
            folder = self.root / run_id
            folder.mkdir(mode=0o700)
            jobs.write(folder / "request.json", {
                "settings": settings, "harness": str(harness), "package": str(package),
                "envelope": envelope, "public_key": self.bootstrap.source["public_key"],
                "tools": str(self.tools), "tools_cache": str(self.root / "tools"),
            })
            jobs.write(folder / "run.json", {
                "id": run_id, "status": "preparing", "backend": "docker", "attested": False,
                "official": False, "verification": "local", "result_locked": False,
                "run_name": body.get("run_name") or saved.get("harness_name") or profile,
                "harness_name": saved.get("harness_name") or profile, "group_label": body.get("group"),
                "problem_id": definition["id"], "problem_release": definition["release"],
                "comparison": comparison,
                "created_at": time.time(), "inputs": {k: settings[k] for k in
                    ("model", "max_elapsed_ms", "max_cost_microusd")},
                "runtime_metadata": {"dungeness_commit": draft_local_run.GATEWAY_REVISION},
            })
        jobs.write(receipt, {"body": body, "ids": ids})
        for run_id in ids:
            folder = self.root / run_id
            try:
                self.processes[run_id] = jobs.start(
                    folder / "job", [sys.executable, "-B", str(Path(__file__).resolve()), str(folder)],
                    self.workspace)
            except OSError:
                record = jobs.read(folder / "run.json")
                jobs.write(folder / "run.json", {**record, "status": "failed",
                                                "error": "Could not start the local Docker worker."})
        return {"ok": True, "job": {"state": "preparing", "run_ids": ids}}

    def catalog_jobs(self):
        folder = self.root / "catalog-job"
        outcome = jobs.read(folder / "outcome.json", {})
        active = jobs.active(folder) or (
            self.processes.get("catalog") is not None and self.processes["catalog"].poll() is None)
        request = jobs.read(folder / "request.json", {})
        return [] if not request else [{"id": "local-catalog", "operation": request["operation"],
            "active": bool(active), "state": "running" if active else outcome.get("state", "failed"),
            "error": jobs.read(folder / "result.json", {}).get("error")}]

    def start_catalog(self, operation, body):
        folder = self.root / "catalog-job"
        old = jobs.read(folder / "request.json", {})
        if body.get("request_id") and old.get("request_id") == body["request_id"]:
            if old["operation"] != operation or any(old.get(k) != v for k, v in body.items()):
                raise ValueError("request_id was already used for different settings.")
            if any(job["active"] or job["state"] == "done" for job in self.catalog_jobs()):
                return {"ok": True, "job": {"state": "saved"}}
        if any(job["active"] for job in self.catalog_jobs()):
            raise ValueError("A problem download or sync is already running.")
        expected = set() if operation == "sync" else {"problem", "release"}
        if set(body) - {"request_id"} != expected:
            raise ValueError("Invalid problem catalog request.")
        if "request_id" in body and (not isinstance(body["request_id"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", body["request_id"])):
            raise ValueError("Supply a stable request_id.")
        folder.mkdir(exist_ok=True)
        jobs.write(folder / "request.json", {"operation": operation, **body,
            "target": str(self.bootstrap.target), "source": self.bootstrap.source,
            "tools": str(self.tools), "tools_cache": str(self.root / "tools")})
        jobs.write(folder / "result.json", {})
        self.processes["catalog"] = jobs.start(folder,
            [sys.executable, "-B", str(Path(__file__).resolve()), str(folder), "--catalog"], self.workspace)
        return {"ok": True, "job": {"state": "running"}}


def load_tools(request):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    tools = resolve_tools(request)
    sys.path.insert(0, str(tools / "script"))
    import problem_delivery
    return problem_delivery.package_api()


def catalog(folder):
    request = jobs.read(folder / "request.json")
    try:
        api = load_tools(request)
        from workspace_bootstrap import WorkspaceBootstrap, NoRedirects
        target = Path(request["target"])
        if request["operation"] == "sync":
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects())
            with opener.open(request["source"]["url"], timeout=30) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("Problem catalog exceeds 4 MiB.")
            value = json.loads(raw)
            if value.get("version") != 1 or not isinstance(value.get("packages"), list):
                raise ValueError("Unsupported problem catalog.")
            seen = set()
            for envelope in value["packages"]:
                definition = api.verify(envelope, request["source"]["public_key"])
                identity = (definition["id"], definition["release"])
                if identity in seen:
                    raise ValueError("Publisher catalog contains duplicate versions.")
                seen.add(identity)
            jobs.write(target / "catalog-packages.json", value)
        else:
            packages = jobs.read(target / "catalog-packages.json", {})["packages"]
            matches = [envelope for envelope in packages if
                       ((d := api.verify(envelope, request["source"]["public_key"]))["id"], d["release"]) ==
                       (request["problem"], request["release"])]
            if len(matches) != 1:
                raise ValueError("Sync and choose an available problem version.")
            downloader = WorkspaceBootstrap(target, folder, None, None)
            downloader.source = request["source"]
            downloader.download(matches[0])
        jobs.write(folder / "result.json", {"ok": True})
    except Exception as error:
        jobs.write(folder / "result.json", {"error": str(error)})
        raise


def resolve_tools(request):
    tools = Path(request["tools"])
    if (tools / "script/problem.py").is_file():
        return tools
    # Managed, immutable authoring/runtime adapter. Never clone into the user's
    # problem-development checkout or replace an existing checkout.
    from openrsi_space.integrations.dungeness.managed_runtime import _locked
    root = Path(request["tools_cache"])
    root.mkdir(parents=True, exist_ok=True)
    target = root / TOOLS_REVISION
    with _locked(root / "checkout.lock"):
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=root) as temporary:
                stage = Path(temporary) / "checkout"
                subprocess.run(["git", "clone", "--no-checkout",
                                "https://github.com/Layr-Labs/openrsi-problems.git", str(stage)],
                               check=True, timeout=180)
                subprocess.run(["git", "-C", str(stage), "checkout", "--detach", TOOLS_REVISION],
                               check=True, timeout=30)
                stage.rename(target)
        actual = subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"], text=True).strip()
        dirty = subprocess.check_output(["git", "-C", str(target), "status", "--porcelain"], text=True)
        if actual != TOOLS_REVISION or dirty:
            raise ValueError("Managed problem tools were modified; restore the pinned checkout before running.")
    return target


def execute(folder):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    request, record = jobs.read(folder / "request.json"), jobs.read(folder / "run.json")
    engine, runner = None, None
    stop_requested = False
    def interrupted(*_):
        nonlocal stop_requested
        stop_requested = True
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise CancelledError("Local run cancelled.")
    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    try:
        record["usage"] = draft_local_run.initial_usage(request["settings"]["model"])
        if (folder / "cancel.json").exists():
            interrupted()
        api = load_tools(request)
        import problem as author
        import problem_check
        import problem_delivery
        from check_contract import environment, compatibility
        from local_execution import progress
        definition = api.verify(request["envelope"], request["public_key"])
        output = folder / "evidence"
        output.mkdir()
        # Docker's VM can share the workbench while leaving system temp files out of reach.
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=folder) as temporary:
            stage = Path(temporary)
            source = stage / "source"
            content = source / "content"
            progress(author, output, "Verifying downloaded problem")
            api.extract(Path(request["package"]), content, definition)
            env = environment(source, author)
            env["limits"]["harness"]["memory_mib"] = 2048
            env["limits"]["candidate"].update(memory_mib=2048, timeout_seconds=300)
            env["limits"]["scorer"].update(memory_mib=2048, timeout_seconds=300)
            try:
                actual = problem_check.docker_runtime(author, env, output)
            except CancelledError:
                raise
            except Exception as error:
                raise DockerProbeError(str(error)) from error
            if issues := compatibility(env, actual):
                raise ValueError("\n".join(issues))
            class HarnessChecks(problem_check.DockerChecks):
                def build(self, folder, recipe, **_):
                    return draft_local_run.build_harness(self, folder, recipe)
            engine = HarnessChecks(author, env, output)
            progress(author, output, "Loading publisher evaluator")
            image = load_evaluator(author, problem_delivery, content / "evaluator.tar.gz",
                                   definition["evaluator"]["image"])
            harness_files = author.source_files(Path(request["harness"]))
            evidence = {"runtime": actual, "harness_sha256": author.digest(harness_files)}
            author.copy_files(harness_files, source / "harness")
            runner = draft_local_run.LocalHarness(author, request["settings"], output)
            if "comparison" in record:
                record["comparison"].update(comparison_evidence(evidence))
            record.update(status="running")
            jobs.write(folder / "run.json", record)
            candidate, _, _ = runner(engine, source, definition, {"path": "harness"}, stage / "run")
            if candidate.is_dir():
                author.copy_files(author.source_files(candidate), output / "candidate")
            progress(author, output, "Evaluating candidate")
            result = problem_check.score(author, engine, image,
                                         definition["evaluator"], candidate, stage / "evaluate", env)
            score = result.get("score") if result["status"] == "evaluated" else None
            record.update(status="completed", score=score, evaluation={
                **result, **({"score": {"score": score}} if score is not None else {})},
                research_evaluation={"best_score": score},
                harness_exit=runner.metadata.get("harness_exit_code"))
            author.write_json(output / "report.json", {"result": result, **runner.metadata, **evidence,
                "attested": False, "submission_eligible": False})
    except Exception as error:
        cancelled = stop_requested or (folder / "cancel.json").exists()
        record.update(status="cancelled" if cancelled else "failed", error=str(error))
        if not cancelled and isinstance(error, DockerProbeError):
            record["failure_code"] = "docker_unavailable"
    finally:
        try:
            if engine:
                engine.close()
        except Exception as error:
            record["cleanup_error"] = str(error)
        if runner:
            record["usage"] = runner.metadata["usage"]
        record["finished_at"] = time.time()
        jobs.write(folder / "run.json", record)
        signal.signal(signal.SIGTERM, previous_handler)


if __name__ == "__main__":
    (catalog if "--catalog" in sys.argv else execute)(Path(sys.argv[1]))
