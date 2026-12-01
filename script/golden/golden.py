#!/usr/bin/env python3
"""Check the Workspace launch API and run read view v1."""

from contextlib import contextmanager
import ast
import errno
import fcntl
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from urllib import error, request
import uuid

from faults import FAULTS
from packages import consumer_declarations, field, package_id, parse_json, signed_document
from runtime import (CAUGHT, INTERRUPTS, CheckError, Docker, command, finish_processes,
                     ignore_interrupts, replace_once, require, sandbox, stop_command_group, wait_for)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
VERIFY = ROOT / ".verify"
OUT = VERIFY / "golden"
STAGES = ("install", "package", "runs", "table", "trusted step", "render", "pins")
REPEAT = 3
ECHO = "echo.42/v1"
FIXTURE_SECRET = "golden-fixture"
MASKED_DEFECT = ("known product defect masked: the gateway cannot write its usage directory as the host user "
                 "on this daemon's bind mounts (Colima)")
NAME = "Echo 42 reference harness"
MODEL = {"name": "gpt-6.2-sol", "reasoning_effort": "medium"}
INSTALL = ("README ./start-manager, uv --offline --locked. Pre-created venv, cached setuptools pin, "
           "no build isolation, --help probe. Manager flags: --mac-only --no-runtime-setup "
           "--problem-tools --port 0.")
REFERENCE = "Reference harness used because stock harness Dockerfiles use remote ADD."
RELAUNCH = "The relaunch install route is an open question for Duy and Bowen."
NOT_PROVEN = ("NOT proven: a local run becoming an official receipt and a rendered board row (stages 5-6 skipped), "
              "or the product's own fetch of the gateway and tools pins (golden hands it local checkouts).")
TRUSTED = ("skipped: the verifier accepts harness source, not a workspace run's evidence "
           "(scripts/check-local-e2e.py --harness); no local-to-official evidence contract "
           "(catalyst-local-evidence-v2) exists yet. Question for Bowen and Sreeram (I15): which trusted path "
           "and evidence bundle should a workspace run hand the verifier? Also: the verifier's end-to-end "
           "leg needs Linux x86-64 (Gitleaks).")
RENDER = ("skipped: no public-run record exists (stage 5 skipped); synthetic local-test receipts are not eligible "
          "for openrsi-public-runs-v1; the board replay (yukon #1707) has no feed input and does not rank Echo 42. "
          "Question for Duy: should the board show Echo 42 runs, and should the replay accept a feed file?")
UNSEEDABLE = "not seedable: receipt bound to the wrong run (stage 5 skipped)"
STOP_ERRORS = CAUGHT + (KeyboardInterrupt,)


def read_json(path):
    return parse_json(path.read_bytes(), path)


def write_json(path, value):
    with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def show(message):
    print(message, flush=True)


def git(repo, *args):
    return command("git", "-C", repo, *args, env=git_env())


def git_env():
    return {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}


def git_bytes(repo, *args, data=None):
    result = subprocess.run(["git", "-C", repo, *args], input=data, capture_output=True, env=git_env(), timeout=60)
    require(not result.returncode, f"Git could not read {repo.name}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def archive_tree(repo, ref, target):
    target.mkdir()
    archive = subprocess.Popen(["git", "-C", repo, "archive", ref], stdout=subprocess.PIPE,
                               env=git_env(), start_new_session=True)
    try:
        command("tar", "-xf", "-", "-C", target, stdin=archive.stdout, timeout=120, start_new_session=True)
        require(archive.wait(timeout=10) == 0, f"Could not archive {repo.name} at {ref}.")
    except (Exception, KeyboardInterrupt) as failure:
        if archive.poll() is None:
            stop_command_group(archive, failure)
        raise
    finally:
        archive.stdout.close()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class FixtureSecretLeak(CheckError):
    pass


def redact(value, token):
    if isinstance(value, str):
        return value.replace(token, "[redacted]") if token else value
    if isinstance(value, dict):
        return {redact(key, token): redact(item, token) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, token) for item in value]
    return value


def api_client(url, token):
    require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/", url), "Manager did not advertise a loopback URL.")
    opener = request.build_opener(request.ProxyHandler({}))

    def call(path, body=None, status=200):
        headers = {"Authorization": "Bearer " + token}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = request.Request(url.rstrip("/") + path, data=data, headers=headers)
        try:
            try:
                with opener.open(req, timeout=10) as response:
                    require(response.status == status, f"{path} returned HTTP {response.status}, expected {status}.")
                    payload = parse_json(response.read(), path)
            except error.HTTPError as failure:
                with failure:
                    detail = failure.read(2048).decode(errors="replace")
                if FIXTURE_SECRET in detail:
                    raise FixtureSecretLeak(f"{path} exposed the fixture provider secret.") from None
                raise CheckError(f"{path} returned HTTP {failure.code}: {redact(detail, token)}") from None
        except (error.URLError, http.client.HTTPException) as failure:
            raise CheckError(f"{path} failed: {redact(str(failure), token)}") from None
        require(isinstance(payload, dict), f"{path} must return a JSON object.")
        return redact(payload, token)

    return call


def stage_gateway(target, answer, owner, runtime_user):
    replace_once(target / "gateway_models.py", '"https://api.openai.com/v1"',
                 '"https://127.0.0.1:8443/openai/v1"')
    shutil.copyfile(HERE / "fixture_provider.py", target / "verify_provider.py")
    (target / "fixture-answer").write_text(answer + "\n")
    command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=golden-fixture", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", "verify-key.pem", "-out", "verify-cert.pem", cwd=target)
    (target / "verify-key.pem").chmod(0o600)
    for name in ("verify_provider.py", "verify-cert.pem", "fixture-answer"):
        (target / name).chmod(0o444)
    with (target / "Dockerfile").open("a") as recipe:
        recipe.write(f'\nUSER root\nLABEL openrsi.golden="{owner}"\n'
                     'COPY verify_provider.py verify-key.pem verify-cert.pem fixture-answer /app/\n'
                     f'RUN chown {runtime_user} verify-key.pem && cat verify-cert.pem >> "$(python -m certifi)"\n')


def declared_pin(path, constant):
    try:
        body = ast.parse(path.read_bytes(), filename=str(path)).body
    except SyntaxError as error:
        raise CheckError(f"Cannot read pin from {path.name}: {error}") from None
    pins = []
    for assignment in body:
        if isinstance(assignment, (ast.Assign, ast.AnnAssign)):
            targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
            if any(isinstance(target, ast.Name) and target.id == constant for target in targets):
                value = assignment.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str) and re.fullmatch(r"[0-9a-f]{40}", value.value):
                    pins.append(value.value)
    return pins


def optional_pin_info(read):
    try:
        return read()
    except CAUGHT + (ValueError,):
        return None


class Case:
    def __init__(self, inputs, fault, root):
        self.inputs, self.fault, self.root = inputs, fault, root
        self.workspace, self.state = root / "workspace", root / "state"
        self.manager, self.gateway, self.tools = root / "manager", root / "runtime", root / "openrsi-problems"
        self.owner = "openrsi-golden-" + uuid.uuid4().hex
        self.process = self.api = self.token = None
        self.ids = []
        self.evidence = {"case": fault.name if fault else "baseline", "stages": [], "sources": {}, "resources": {
            "scratch": str(root), "docker_label": f"openrsi.golden={self.owner}"}}
        self.stage_number = None

    def seed_fault(self, point, target):
        if self.fault and self.fault.point == point:
            return self.fault.seed(self, target)
        return target

    def expect(self, condition, message, expected, actual):
        if not condition:
            self.evidence["observation"] = {"expected": expected, "actual": actual}
            raise CheckError(message)

    def report(self, number, status, message):
        self.evidence["stages"].append({"stage": number, "name": STAGES[number - 1],
                                        "status": status, "message": message})
        show(f"stage {number} {STAGES[number - 1]}: {message}")

    @contextmanager
    def stage(self, number, passed):
        self.stage_number = number
        try:
            yield
        except STOP_ERRORS as failure:
            message = str(failure) if str(failure) else type(failure).__name__
            self.evidence["failure"] = {"stage": number, "message": message}
            self.report(number, "failed", f"failed: {message}")
            raise
        self.report(number, "passed", f"passed: {passed}")

    def extract_source(self, name, target):
        source = self.inputs["sources"] / name
        ref = self.inputs["pins"]["sources"][name]
        archive_tree(source, ref, target)
        self.evidence["sources"][name] = ref

    def install(self):
        commit = self.inputs["workspace_head"]
        self.evidence["workspace_head"] = commit
        self.evidence["install_route"] = INSTALL
        self.evidence["relaunch_question"] = RELAUNCH
        archive_tree(ROOT, commit, self.manager)
        self.workspace.mkdir()
        self.state.mkdir()
        home, temporary = self.root / "home", self.root / "tmp"
        home.mkdir()
        temporary.mkdir()
        self.env.update({
            "HOME": str(home), "TMPDIR": str(temporary), "UV_OFFLINE": "1", "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never", "UV_CACHE_DIR": self.inputs["uv_cache"],
            "UV_PYTHON": self.inputs["python"], "OPENRSI_WORKSPACE": str(self.workspace),
            "OPENRSI_DASH_STATE": str(self.state), "OPENRSI_LOCAL_DUNGENESS": str(self.gateway),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", "BROWSER": "/usr/bin/true",
            "PATH": str(HERE / "bin") + os.pathsep + os.environ["PATH"],
            "DOCKER_HOST": self.inputs["docker"].endpoint, "GOLDEN_DOCKER": self.inputs["docker"].binary,
            "GOLDEN_OWNER": self.owner, "GOLDEN_BIND_USER": self.inputs["bind_user"] or "",
            "GOLDEN_GATEWAY_LOCK": str(self.root / "gateway-build.lock"),
            "GOLDEN_GATEWAY_USER_MARKER": str(self.root / "gateway-user-rewritten"),
        })
        restricted = self.inputs["sandbox"]
        install_options = {"cwd": self.manager, "env": self.env, "timeout": 120, "start_new_session": True}
        setuptools = self.inputs["pins"]["setuptools"]
        command(*restricted, "uv", "venv", "--python", self.inputs["python"], **install_options)
        command(*restricted, "uv", "pip", "install", "--python", ".venv/bin/python", "--no-deps",
                f"setuptools=={setuptools}", **install_options)
        self.env["UV_NO_BUILD_ISOLATION"] = "1"
        self.launcher = [*restricted, "./start-manager"]
        command(*self.launcher, "--help", **install_options)
        self.evidence["uv_lock_sha256"] = file_sha(self.manager / "uv.lock")
        gateway_source = self.manager / "tools/local-dashboard/draft_local_run.py"
        self.seed_fault("gateway pin", gateway_source)
        revisions = declared_pin(gateway_source, "GATEWAY_REVISION")
        require(len(revisions) == 1, "Workspace must declare one gateway revision.")
        self.env["GOLDEN_GATEWAY_TAG"] = f"openrsi-draft-gateway:{revisions[0][:12]}"

    def seed(self):
        packages = {}
        self.evidence["packages"] = packages
        source = self.manager / "tools/local-dashboard/starter-problems.json"
        metadata = read_json(source)
        starters = field(metadata, "packages", list, source)
        public_key = field(field(metadata, "source", dict, source), "public_key", str, source)
        pins = self.inputs["pins"]
        require(public_key == pins["starter_public_key"], "Starter public key differs from pins.json.")
        self.problem_tool("signatures", source, pins["starter_public_key"])
        self.evidence["starter_public_key"] = pins["starter_public_key"]
        expected = pins["packages"]
        for envelope in starters:
            definition, snapshot = signed_document(envelope, source)
            key = package_id(definition)
            title = f'{field(definition, "title", str, source)} {field(definition, "release", str, source)}'
            archive = field(definition, "archive", dict, source)
            archive_digest = field(archive, "sha256", str, source)
            archive_size = field(archive, "bytes", int, source)
            require(key not in packages and key in expected, f"Unexpected starter package {key}.")
            require({"snapshot": snapshot, "archive": archive_digest} == expected[key],
                    f"{title} declarations differ from pins.json.")
            cached = self.inputs["cache"] / snapshot
            target = self.workspace / "problems" / snapshot
            target.mkdir(parents=True)
            shutil.copyfile(cached / "download.json", target / "download.json")
            tar = target / "package.tar"
            require(read_json(target / "download.json") == envelope, f"{title} cached envelope mismatch.")
            hashed, size = hashlib.sha256(), 0
            with (cached / "package.tar").open("rb") as incoming, tar.open("xb") as outgoing:
                while chunk := incoming.read(1024 * 1024):
                    if not size and key == ECHO:
                        chunk = self.seed_fault("Echo archive", chunk)
                    size += len(chunk)
                    require(size <= archive_size, f"{title} archive size mismatch.")
                    hashed.update(chunk)
                    outgoing.write(chunk)
            require(size == archive_size, f"{title} archive size mismatch.")
            digest = hashed.hexdigest()
            self.expect(digest == archive_digest, f"{title} archive digest mismatch.", archive_digest, digest)
            packages[key] = {**expected[key], "bytes": archive_size, "title": title, "signature_verified": True}
        require(packages.keys() == expected.keys(), "Starter metadata must declare both signed packages.")
        return {(item, filename): (self.workspace / "problems" / item / filename).stat()
                for item in (info["snapshot"] for info in packages.values())
                for filename in ("download.json", "package.tar")}

    def compare_consumers(self):
        sources, refs = self.inputs["sources"], self.evidence["sources"]
        pins = self.inputs["pins"]
        expected = self.evidence["packages"]
        consumers = {}
        self.evidence["consumers"] = consumers
        for name, required in pins["consumers"].items():
            if name == "openrsi-space-dev":
                repo, ref = ROOT, self.evidence["workspace_head"]
            else:
                repo, ref = sources / name, pins["sources"][name]
                refs[name] = ref

            consumed = {}
            cache = self.inputs["consumer_cache"]
            if (repo, ref) not in cache:
                cache[repo, ref] = consumer_declarations(git_bytes, repo, ref, pins["packages"])
            declarations, unattributed, skipped = cache[repo, ref]
            consumers[name] = {"ref": ref, "declarations": consumed, "unattributed_digest": unattributed,
                               "skipped_json": skipped}
            for path in skipped:
                show(f"  {name}: skipped invalid JSON at {path}")
            _, declarations = self.seed_fault("consumer declarations", (name, declarations))
            for package, meaning, digest, path in declarations:
                pin = expected[package][meaning]
                consumed.setdefault(package, []).append({"field": meaning, "digest": digest, "file": path})
                self.expect(digest == pin, f"{expected[package]['title']} consumer {meaning} mismatch: "
                            f"{name} at {path} declared {digest}, expected {pin}.", pin, digest)
            for package, metadata in expected.items():
                title = metadata["title"]
                if package in required:
                    require(package in consumed, f"{name} {ref}: expected {title} declaration vanished.")
                elif package in consumed:
                    show(f"  {name} {ref}: new {title} declaration agrees with pins.")
                else:
                    show(f"  {name} {ref}: {title} not declared.")

    def start_manager(self, before):
        log = self.root / "manager.log"
        with log.open("wb") as output:
            self.process = subprocess.Popen(
                [*self.launcher, "--port", "0", "--mac-only", "--no-runtime-setup", "--problem-tools", self.tools],
                cwd=self.manager, env=self.env, stdout=output, stderr=output, start_new_session=True,
            )

        def server_info():
            self.manager_alive()
            info = self.state / "server-info.json"
            return field(read_json(info), "url", str, info) if info.is_file() else None

        url = wait_for(server_info, 30, "manager startup")
        token = self.state / "api-token"
        require(stat.S_IMODE(token.stat().st_mode) == 0o600, "Workspace API token must have mode 0600.")
        self.token = token.read_text().strip()
        require(self.token, "Workspace API token is empty.")
        self.api = api_client(url, self.token)

        def bootstrap_ready():
            self.manager_alive()
            status = field(self.api("/api/state"), "bootstrap", dict, "/api/state")
            state = field(status, "state", str, "Workspace bootstrap")
            self.evidence["bootstrap"] = status
            require(state in {"pending", "ready"},
                    f"Manager attempted to download or could not use a preseeded package: {status}.")
            return state == "ready"

        wait_for(bootstrap_ready, 30, "workspace package bootstrap")
        problems = field(self.api("/api/mac/state"), "problems", list, "/api/mac/state")
        downloaded = {field(p, "snapshot", str, "Workspace problem") for p in problems
                      if field(p, "downloaded", bool, "Workspace problem")}
        require(downloaded == {p["snapshot"] for p in self.evidence["packages"].values()},
                "Manager did not mark both cached packages downloaded.")
        for (snapshot, filename), old in before.items():
            new = (self.workspace / "problems" / snapshot / filename).stat()
            require((old.st_ino, old.st_size, old.st_mtime_ns) == (new.st_ino, new.st_size, new.st_mtime_ns),
                    "Manager replaced a preseeded package file.")
        self.evidence["publisher_check"] = "Bootstrap reported ready with both preseeded downloads unchanged."

    def prepare_harness(self):
        harness = self.workspace / "harness/echo-reference"
        shutil.copytree(HERE / "harness", harness)
        self.seed_fault("harness", harness)
        frozen = self.problem_tool("harness", harness)
        require(re.fullmatch(r"[0-9a-f]{64}", frozen), "Problems tool returned an invalid harness hash.")
        self.evidence["harness_sha256"] = frozen
        self.seed_fault("frozen harness", harness)
        secret = self.root / "fixture-key.json"
        write_json(secret, {"OPENAI_API_KEY": FIXTURE_SECRET})
        profiles = self.workspace / "mac-requests"
        write_json(profiles / "echo-reference.json", {
            "harness": str(harness), "harness_name": NAME,
            "model": {"provider": "openai"}, "credentials_file": str(secret),
        })
        return frozen

    def problem_tool(self, operation, path, *args):
        return command(*self.inputs["sandbox"], self.manager / ".venv/bin/python", "-I", "-B",
                       HERE / "tools_check.py", self.tools, operation, path, *args, env=self.env, cwd=self.manager,
                       start_new_session=True)

    def run_rows(self):
        self.manager_alive()
        try:
            rows = field(self.api("/api/mac/state"), "runs", list, "/api/mac/state")
        except CAUGHT:
            self.manager_alive()
            raise
        require(FIXTURE_SECRET not in json.dumps(rows), "Workspace run read view exposed the fixture provider secret.")
        by_id = {}
        for row in rows:
            run_id = field(row, "id", str, "Run read view")
            if run_id in self.ids:
                require(run_id not in by_id, "Run read view repeated a run ID.")
                field(row, "status", str, "Run read view")
                by_id[run_id] = row
        return [by_id[run_id] for run_id in self.ids if run_id in by_id]

    def manager_alive(self):
        if self.process.poll() is not None:
            raise CheckError(f"Manager stopped with exit {self.process.returncode}.")

    def run_log(self, run_id):
        try:
            log = self.api("/api/workspace/log?id=" + run_id)
            text = field(log, "text", str, "Workspace run log")
        except FixtureSecretLeak:
            raise
        except CAUGHT as failure:
            return None, str(failure)
        if FIXTURE_SECRET in text:
            self.evidence["run_log"] = text.replace(FIXTURE_SECRET, "[redacted]")
            raise FixtureSecretLeak("Workspace run log exposed the fixture provider secret.")
        return text, None

    def record_run_log(self, text, error):
        if error is None:
            self.evidence["run_log"] = text
        else:
            self.evidence["run_log_error"] = error

    def completed_runs(self):
        rows = self.run_rows()
        for row in rows:
            if row["status"] in {"failed", "cancelled"}:
                self.evidence["run_read_view"] = rows
                self.record_run_log(*self.run_log(row["id"]))
                number = self.ids.index(row["id"]) + 1
                raise CheckError(f"Run {number} did not complete: {row.get('error', row['status'])}")
        return rows if len(rows) == REPEAT and all(row["status"] == "completed" for row in rows) else None

    def run_batch(self):
        self.extract_source("dungeness", self.gateway)
        runtime_user = self.inputs["bind_user"] or f"{os.getuid()}:{os.getgid()}"
        stage_gateway(self.gateway / "services/gateway",
                      self.seed_fault("fixture answer", "42"), self.owner, runtime_user)
        self.evidence["patched"] = {
            "gateway_route": "OpenAI built-in upstream points at the loopback TLS fixture.",
            "gateway_layers": "Appended fixture, self-signed cert, certifi trust, and fixture entry point.",
        }
        self.evidence["harness_deviation"] = REFERENCE
        show(f"  {REFERENCE}")
        frozen = self.prepare_harness()
        reply = self.api("/api/workspace/launch", {
            "request_id": uuid.uuid4().hex, "run_mode": "local", "profile": "echo-reference",
            "model": MODEL, "problem": "echo.42", "release": "v1", "repeat": REPEAT,
            "run_name": NAME, "max_elapsed_ms": 60_000, "max_cost_microusd": 1_000_000,
        }, status=202)
        job = field(reply, "job", dict, "Launch API response")
        ids = field(job, "run_ids", list, "Launch API job")
        require(all(isinstance(rid, str) and re.fullmatch(r"[a-f0-9]{32}", rid) for rid in ids),
                "Launch API returned invalid run IDs.")
        self.ids = ids
        require(len(ids) == len(set(ids)) == REPEAT, "Launch API did not return exactly three distinct runs.")
        rows = wait_for(self.completed_runs, 720, "the three workspace runs")
        self.evidence["run_read_view"] = rows
        expected_problem = self.evidence["packages"][ECHO]["snapshot"]
        logs = [self.run_log(run_id) for run_id in ids]
        for run, (row, (log, error)) in enumerate(zip(rows, logs, strict=True), 1):
            try:
                self.check_run(run, row, frozen, expected_problem)
                require(error is None, f"Run {run}: could not read the Workspace run log: {error}")
            except CAUGHT:
                self.record_run_log(log, error)
                raise
        self.manager_log()
        docker = self.inputs["docker"]
        leftover = {kind: docker.owned(self.owner, kind) for kind in ("containers", "networks", "harness_images")}
        self.evidence["product_cleanup"] = leftover
        require(not any(leftover.values()), f"Workspace left Docker resources after its runs: {leftover}.")
        return rows

    def check_run(self, run, row, frozen, expected_problem):
        exit_code = field(row, "harness_exit", int, f"Run {run}")
        require(exit_code == 0, f"Run {run}: reference harness exited with code {exit_code}.")
        require("cleanup_error" not in row, f"Run {run}: Workspace cleanup failed: {row.get('cleanup_error')}")
        require(row.get("backend") == "docker" and row.get("official") is False
                and row.get("problem_id") == "echo.42" and row.get("problem_release") == "v1",
                f"Run {run} did not describe the requested signed local Docker problem.")
        comparison = field(row, "comparison", dict, f"Run {run}")
        attempts = field(comparison, "attempts", int, f"Run {run} comparison")
        require((comparison.get("batch"), attempts, comparison.get("problem")) ==
                (self.ids[0], REPEAT, expected_problem), f"Run {run} did not belong to the requested batch and package.")
        self.expect(comparison.get("source") == frozen, f"Run {run}: frozen harness hash mismatch.",
                    frozen, comparison.get("source"))
        usage = field(row, "usage", dict, f"Run {run}")
        requests = field(usage, "model_requests", int, f"Run {run} usage")
        accounting = {"requests": requests, "state": usage.get("model_accounting_state"),
                      "method": usage.get("accounting_method")}
        self.expect(requests >= 1 and accounting["state"] == "settled" and accounting["method"] == "gateway",
                    f"Run {run}: no settled model request through the gateway.",
                    {"requests": ">=1", "state": "settled", "method": "gateway"}, accounting)
        spend = field(usage, "normalized_usd", (int, float), f"Run {run} usage")
        require(math.isfinite(spend) and spend > 0, f"Run {run} must report positive settled spend.")
        score = row.get("score")
        self.expect(type(score) in (int, float) and score == 1,
                    f"Run {run}: Echo 42 v1 score mismatch. Expected 1, got {score}.", 1, score)

    def manager_log(self):
        log = self.root / "manager.log"
        if log.is_file():
            text = log.read_text(errors="replace")
            require(FIXTURE_SECRET not in text, "Workspace manager.log exposed the fixture provider secret.")
            self.evidence["manager_log"] = redact(text, self.token)

    def report_gateway_patch(self):
        if (self.root / "gateway-user-rewritten").is_file():
            self.evidence["patched"]["gateway_user"] = self.inputs["bind_user"]
            self.evidence["masked_product_defect"] = MASKED_DEFECT
            show(f"stage 3 runs: {MASKED_DEFECT}")

    def table(self, rows):
        items = []
        for number, row in enumerate(rows, 1):
            spend = row["usage"]["normalized_usd"]
            finished = field(row, "finished_at", (int, float), f"Run {number}")
            created = field(row, "created_at", (int, float), f"Run {number}")
            elapsed = finished - created
            require(math.isfinite(elapsed) and elapsed > 0, f"Run {number} has invalid wall time.")
            problem = f'{row["problem_id"].replace(".", " ").capitalize()} {row["problem_release"]}'
            items.append({"harness": field(row, "harness_name", str, f"Run {number}"),
                          "problem": problem, "run": number,
                          "score": row["score"], "settled_usd": spend, "wall_seconds": elapsed})
        self.evidence["table"] = items
        show("  Harness | Problem | Run | Score | Settled spend | Wall time")
        for item in items:
            show(f'  {item["harness"]} | {item["problem"]} | {item["run"]} | {item["score"]} | '
                 f'${item["settled_usd"]:.6f} | {item["wall_seconds"]:.2f}s')

    def check_pins(self):
        pins = self.inputs["pins"]
        head = self.evidence["workspace_head"]
        show(f"  openrsi-space-dev HEAD {head}")
        for name, ref in self.evidence["sources"].items():
            show(f"  {name} {ref}")
        for key, digests in self.evidence["packages"].items():
            show(f"  {key} snapshot {digests['snapshot']} archive {digests['archive']}")
        self.evidence["known_findings"] = [
            "The run read view reports the default gateway pin even under an override (workspace_local.py).",
            "The workspace draft path's upstream override is refused by Dungeness main and #47 (F1).",
        ]
        for finding in self.evidence["known_findings"]:
            show(f"  known finding (not checked by this run): {finding}")
        self.evidence["remote_branches"] = self.inputs["remote_branches"]
        self.evidence["pin_distance"] = self.inputs["pin_distance"]
        for repo, distance in self.inputs["pin_distance"].items():
            unit = "commit" if distance == 1 else "commits"
            show(f"  {repo} pin: {distance} {unit} behind origin/main" if distance is not None
                 else f"  {repo} pin: distance from origin/main unavailable")
        require((self.gateway / "dungeness").is_file(), "The pinned Dungeness tree is missing its launcher.")
        for repo, filename, constant, label in (
                ("dungeness", "draft_local_run.py", "GATEWAY_REVISION", "gateway"),
                ("openrsi-problems", "workspace_local.py", "TOOLS_REVISION", "tools")):
            declared = declared_pin(self.manager / "tools/local-dashboard" / filename, constant)
            pin = pins["sources"][repo]
            show(f"  Workspace {label} declaration: {declared[0] if len(declared) == 1 else declared}")
            self.expect(declared == [pin], f"workspace {label} pin declaration differs from pins.json: {declared}.",
                        pin, declared[0] if len(declared) == 1 else declared)
        managed = self.manager / "src/openrsi_space/integrations/dungeness/managed_runtime.py"
        guides = self.manager / "tools/local-dashboard/problem-guides.json"
        unused = {
            "managed_runtime.py REVISION": optional_pin_info(lambda: declared_pin(managed, "REVISION")),
            "problem-guides.json commit": optional_pin_info(
                lambda: field(read_json(guides), "commit", str, "Workspace problem guides")),
        }
        self.evidence["workspace_pins_not_exercised"] = unused
        for name, pin in unused.items():
            show(f"  Workspace pin not exercised: {name} {pin or 'unavailable'}")

    def cancel(self):
        if self.api and self.ids:
            terminal = {row["id"] for row in self.run_rows() if row["status"] in {"completed", "cancelled", "failed"}}
            for run_id in set(self.ids) - terminal:
                self.api("/api/mac/cancel", {"id": run_id})

    def cleanup(self):
        errors = []
        graceful_errors = []
        diagnostics = []

        def clean(action, *args):
            try:
                action(*args)
            except Exception as failure:
                errors.append(str(failure))

        clean(finish_processes, self.root, self.process, self.cancel, graceful_errors, errors)
        try:
            self.manager_log()
        except Exception as failure:
            diagnostics.append(str(failure))
        try:
            errors.extend(self.inputs["docker"].clean(self.owner))
        except Exception as failure:
            errors.append(str(failure))
        # A hard stop or Docker error can leave a live process using this scratch tree.
        if not errors:
            clean(shutil.rmtree, self.root)
        self.evidence["resources"]["cleanup_errors"] = graceful_errors + diagnostics + errors
        self.evidence["resources"]["removed"] = not errors
        for message in self.evidence["resources"]["cleanup_errors"]:
            show(f"cleanup failed: {message}")

    def run(self):
        self.env = {}
        show(f"\n{self.evidence['case']}")
        show(f"  scratch {self.root} | Docker label openrsi.golden={self.owner}")
        try:
            with self.stage(1, INSTALL):
                self.install()
                show(f"  {RELAUNCH}")
            with self.stage(2, "both signed packages came from the cache and consumer declarations agree"):
                self.extract_source("openrsi-problems", self.tools)
                before = self.seed()
                self.compare_consumers()
                self.start_manager(before)
            with self.stage(3, "three completed runs with score 1, settled gateway requests, and the frozen harness"):
                try:
                    rows = self.run_batch()
                finally:
                    self.report_gateway_patch()
            with self.stage(4, "printed score, settled spend, and wall time from the run read view"):
                self.table(rows)
            self.report(5, "skipped", TRUSTED)
            self.report(6, "skipped", RENDER)
            with self.stage(7, "source pins and workspace declarations agree"):
                self.check_pins()
        except CAUGHT:
            for number in range(self.stage_number + 1, len(STAGES) + 1):
                self.report(number, "skipped", f"skipped: stage {self.stage_number} failed.")
        return self.evidence


def required_directory(variable):
    path = os.environ.get(variable)
    require(path and Path(path).expanduser().is_dir(), f"Set {variable} to an existing directory.")
    return Path(path).expanduser().resolve()


def doctor():
    require(sys.version_info >= (3, 11), "Run golden with Python 3.11 or newer.")
    prove = os.environ.get("PROVE", "")
    require(prove in {"", "0", "1"}, "Set PROVE to 0 or 1, or leave it unset.")
    cache = required_directory("OPENRSI_VERIFY_PROBLEM_CACHE")
    sources = required_directory("OPENRSI_GOLDEN_SOURCES")
    require(sys.platform == "darwin", "Run golden on the macOS host.")
    for tool in ("git", "uv", "openssl", "tar", "ps", "sandbox-exec"):
        require(shutil.which(tool), f"Required tool is missing: {tool}.")
    dirty = git(ROOT, "status", "--porcelain", "--untracked-files=no", "--", ".", ":(exclude)script/golden")
    require(not dirty, "Commit or restore tracked changes outside script/golden. Golden installs git archive HEAD.")
    golden_dirty = bool(git(ROOT, "status", "--porcelain", "--untracked-files=all", "--", "script/golden"))
    workspace_head = git(ROOT, "rev-parse", "HEAD")
    pins = read_json(HERE / "pins.json")
    for item in pins["packages"].values():
        for filename in ("download.json", "package.tar"):
            require((cache / item["snapshot"] / filename).is_file(),
                    f"OPENRSI_VERIFY_PROBLEM_CACHE is missing {item['snapshot']}/{filename}.")
    remote_branches, distances = {}, {}
    for name, ref in pins["sources"].items():
        repo = sources / name
        require((repo / ".git").exists(), f"Missing source clone: {repo}.")
        try:
            git(repo, "cat-file", "-e", ref + "^{commit}")
        except CheckError:
            raise CheckError(f"{name} is missing pinned commit {ref}.") from None
        objects = git(repo, "rev-list", "--objects", "--missing=print", "--no-walk", ref)
        missing = [line for line in objects.splitlines() if line.startswith("?")]
        require(not missing, f"{name} is missing {len(missing)} objects in pinned tree {ref}.")
        branches = git(repo, "branch", "-r", "--contains", ref, "--format=%(refname:short)")
        require(branches, f"{name} pin {ref} is absent from its remote-tracking branches.")
        remote_branches[name] = branches.splitlines()
        distances[name] = optional_pin_info(lambda: int(git(repo, "rev-list", "--count", f"{ref}..origin/main")))
    docker = Docker(pins["python_image"])
    docker_version = docker.run("version", "--format", "{{.Client.Version}}/{{.Server.Version}}")
    try:
        architecture = docker.run("image", "inspect", "--format", "{{.Architecture}}", docker.image)
    except CheckError:
        architecture = None
    require(architecture == "arm64", f"Cache the pinned ARM64 Docker base image: {docker.image}.")
    python = command("uv", "--offline", "python", "find", "--no-python-downloads", pins["python"])
    restricted = sandbox(docker.endpoint)
    probe = command(*restricted, sys.executable, "-c",
                    'import socket\n'
                    'try:\n    socket.create_connection(("192.0.2.1", 443), timeout=2).close()\n'
                    'except OSError as error:\n    print(error.errno)\n'
                    'else:\n    print("connected")', timeout=5)
    require(probe in {str(errno.EPERM), str(errno.EACCES)},
            f"Manager sandbox did not deny the outbound TCP probe (result {probe}).")
    with tempfile.TemporaryDirectory(prefix="golden-doctor-", dir=VERIFY) as temporary:
        bind_probe = docker.probe(temporary)
    return {"cache": cache, "sources": sources, "pins": pins, "docker": docker, "python": python,
            "workspace_head": workspace_head, "dirty": golden_dirty, "prove": prove == "1",
            "remote_branches": remote_branches, "pin_distance": distances, "consumer_cache": {},
            "sandbox": restricted, "egress_probe": {"address": "192.0.2.1:443", "blocked": True, "errno": int(probe)},
            "uv_cache": command("uv", "cache", "dir"), "bind_probe": bind_probe,
            "bind_user": None if bind_probe["host_writable"] else bind_probe["bind_owner"],
            "versions": {"uv": command("uv", "--version"), "python": command(python, "--version"),
                         "setuptools": pins["setuptools"],
                         "driver_python": sys.version.split()[0], "docker_client/server": docker_version,
                         "openssl": command("openssl", "version"), "git": command("git", "--version")}}


def save_evidence(evidence, primary_failure):
    try:
        with ignore_interrupts(), tempfile.TemporaryDirectory(prefix=".evidence-", dir=OUT) as temporary:
            path = Path(temporary) / "evidence.json"
            write_json(path, evidence)
            path.replace(OUT / "evidence.json")
    except (OSError, ValueError) as failure:
        if not primary_failure:
            raise CheckError(f"Could not write evidence: {failure}") from None
        try:
            show(f"Could not write evidence: {failure}")
        except OSError:
            pass


def drive(inputs):
    prove = inputs["prove"]
    evidence = {"contract": "Workspace launch API and run read view v1", "mode": "prove" if prove else "baseline",
                "docker_host": inputs["docker"].endpoint, "versions": inputs["versions"], "cases": [],
                "pins": inputs["pins"], "not_proven": NOT_PROVEN, "egress_probe": inputs["egress_probe"],
                "bind_probe": inputs["bind_probe"],
                "dirty": inputs["dirty"], "workspace_head": inputs["workspace_head"]}
    begin = time.monotonic()
    status = 1
    try:
        baseline = execute_case(inputs, evidence, None)
        if "failure" in baseline:
            raise CheckError(baseline["failure"]["message"])
        require(not baseline["resources"]["cleanup_errors"], "Baseline cleanup did not pass.")
        if prove:
            for fault in FAULTS:
                result = execute_case(inputs, evidence, fault)
                failure = result.get("failure", {})
                observation = result.get("observation")
                require(failure.get("stage") == fault.stage and fault.message in failure.get("message", ""),
                        f"PROVE {fault.name} did not fail at stage {fault.stage} with {fault.message!r}.")
                require(observation and fault.observe(observation),
                        f"PROVE {fault.name} did not observe the expected value: {observation}.")
                require(not result["resources"]["cleanup_errors"], f"PROVE {fault.name} cleanup did not pass.")
                show(f"PROVE confirmed | {fault.name} | stage {fault.stage} | {fault.message} | "
                     f"observed {json.dumps(observation, sort_keys=True)}")
            show(UNSEEDABLE)
            evidence["not_seedable"] = UNSEEDABLE
        evidence["cached_images"] = [inputs["docker"].image, *sorted(
            set(inputs["pins"]["echo_evaluator_images"]) & inputs["docker"].images())]
        status = 0
    finally:
        evidence["exit_code"] = status
        evidence["wall_seconds"] = round(time.monotonic() - begin, 3)
        save_evidence(evidence, primary_failure=status != 0)
    show("PASS " + json.dumps({
        "commit": baseline["workspace_head"], "sources": baseline["sources"], "packages": baseline["packages"],
        "starter_public_key": baseline["starter_public_key"], "dirty": evidence["dirty"],
        "harness_sha256": baseline["harness_sha256"], "uv_lock_sha256": baseline["uv_lock_sha256"],
        "python_image": inputs["docker"].image, "docker_host": evidence["docker_host"],
        "cached_images": evidence["cached_images"],
        "tool_versions": evidence["versions"], "patched": baseline["patched"], "wall_seconds": evidence["wall_seconds"],
    }, sort_keys=True) + " " + NOT_PROVEN)


def execute_case(inputs, evidence, fault):
    root, case = None, None
    started = time.monotonic()
    try:
        root = Path(tempfile.mkdtemp(prefix="golden-", dir=VERIFY))
        case = Case(inputs, fault, root)
        evidence["cases"].append(case.evidence)
        return case.run()
    finally:
        with ignore_interrupts():
            if case is not None:
                try:
                    if "run_log" in case.evidence:
                        show(case.evidence["run_log"])
                    if "run_log_error" in case.evidence:
                        show(f"Could not read the Workspace run log: {case.evidence['run_log_error']}")
                except Exception as failure:
                    case.evidence["log_error"] = str(failure)
                finally:
                    case.cleanup()
                case.evidence["wall_seconds"] = round(time.monotonic() - started, 3)
            elif root is not None:
                try:
                    shutil.rmtree(root)
                except Exception as cleanup:
                    show(f"cleanup failed: {cleanup}")


def interrupted(*_):
    raise KeyboardInterrupt


def main():
    for number in INTERRUPTS:
        signal.signal(number, interrupted)
    try:
        VERIFY.mkdir(exist_ok=True)
        (VERIFY / ".gitignore").write_text("*\n")
        OUT.mkdir(parents=True, exist_ok=True)
        with (OUT / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CheckError("Another golden invocation owns the evidence lock.") from None
            try:
                inputs = doctor()
            except (Exception, KeyboardInterrupt) as failure:
                detail = str(failure) or type(failure).__name__
                message = "golden doctor: " + " ".join(detail.splitlines())
                show(message)
                save_evidence({"exit_code": 1, "doctor_message": message}, primary_failure=True)
                if not isinstance(failure, STOP_ERRORS):
                    raise
                return 1
            drive(inputs)
    except STOP_ERRORS as failure:
        show(f"golden failed: {str(failure) or type(failure).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
