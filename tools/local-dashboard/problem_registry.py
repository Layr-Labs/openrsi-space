"""Persistent local problem projects. Draft evidence never grants publication authority."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import uuid

import jobs
import draft_local_run
import starter_harnesses
from harness_registry import read_regular

BRIEF_FIELDS = {"name", "description", "authorGuidance", "output", "score", "direction", "rules"}
ID = re.compile(r"[a-f0-9-]{32,36}\Z")
IGNORED = {".git", ".venv", "__pycache__", ".DS_Store"}

def brief_key(brief):
    """Deduplicate repeated handoffs, preserving distinct rules and scoring choices."""
    normalized = {key: brief.get(key, "").strip() for key in BRIEF_FIELDS}
    # An optional display title doesn't make a different import of the same source.
    normalized.pop("name")
    normalized["direction"] = normalized["direction"] or "lower"
    if not normalized["description"]:
        return None
    return hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()


def source_identity(folder):
    """Same canonical inventory as problem.py; unfinished/unsafe sources can still be registered."""
    inventory, total = [], 0
    for directory, dirs, names in os.walk(folder, followlinks=False):
        base = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in IGNORED)
        if any((base / d).is_symlink() for d in dirs):
            raise ValueError("Source directory symlinks are not supported.")
        for name in sorted(names):
            if name in IGNORED:
                continue
            path = base / name
            rel = path.relative_to(folder).as_posix()
            if (any(c in rel for c in "\\\0\n\r,") or name == ".env" or name.startswith(".env.")
                    or name.endswith((".key", ".pem"))):
                raise ValueError("Remove unsupported paths or credentials from the problem source.")
            raw = read_regular(path, 32 * 1024**2)
            total += len(raw)
            if total > 512 * 1024**2 or len(inventory) >= 10000:
                raise ValueError("Draft source exceeds 512 MiB or 10,000 files.")
            inventory.append({"path": rel, "sha256": hashlib.sha256(raw).hexdigest(),
                              "executable": bool(path.stat().st_mode & 0o111)})
    inventory.sort(key=lambda item: item["path"])
    return hashlib.sha256(json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def absolute_folder(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("Source must be an absolute local folder path.")
    folder = Path(value).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("Source must be a local folder.")
    return folder


class ProblemRegistry:
    def __init__(self, state, workspace, tools=None):
        self.workspace = Path(workspace)
        self.root = Path(state) / "problem-projects"
        self.root.mkdir(exist_ok=True, parents=True, mode=0o700)
        self.path = self.root / "index.json"
        self.tools = Path(tools or os.environ.get("OPENRSI_PROBLEM_TOOLS")
                          or Path(workspace) / "openrsi-problems").expanduser().resolve()
        self.source_cache = {}
        self.profiles = Path(os.environ.get("OPENRSI_MAC_REQUESTS", Path(workspace) / "mac-requests"))

    def identity(self, folder):
        # Polling checks metadata first; large dependency sources are only read when changed.
        stamp = []
        for directory, dirs, names in os.walk(folder, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED)
            for name in sorted(dirs + names):
                if name in IGNORED:
                    continue
                path = Path(directory) / name
                stat = path.lstat()
                stamp.append((str(path.relative_to(folder)), stat.st_size, stat.st_mtime_ns,
                              stat.st_ctime_ns, stat.st_mode))
                if len(stamp) > 20000:
                    raise ValueError("Draft source contains too many entries.")
        cached = self.source_cache.get(str(folder))
        if cached and cached[0] == stamp:
            return cached[1]
        digest = source_identity(folder)
        self.source_cache[str(folder)] = (stamp, digest)
        return digest

    def items(self):
        try:
            value = json.loads(read_regular(self.path, 4 * 1024**2))
        except FileNotFoundError:
            return []
        if (not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("items"), list)
                or any(not isinstance(p, dict) or not ID.fullmatch(p.get("id", "")) for p in value["items"])):
            raise ValueError("Invalid problem registry. Preserve the file and inspect it.")
        return value["items"]

    def save(self, items):
        value = {"version": 1, "items": items}
        if len(json.dumps(value).encode()) > 4 * 1024**2:
            raise ValueError("Problem registry exceeds 4 MiB.")
        jobs.write(self.path, value)

    def get(self, identity, items=None):
        project = next((p for p in (self.items() if items is None else items) if p["id"] == identity), None)
        if not project:
            raise ValueError("Unknown problem project ID.")
        return project

    def register(self, body):
        if set(body) - {"project_id", "request_id", "brief", "path", "archived", "relocate_from"}:
            raise ValueError("Use project_id, request_id, brief, path, archived or relocate_from.")
        if "brief" not in body and "path" not in body and "archived" not in body:
            raise ValueError("Supply a brief or a source folder.")
        identity = body.get("project_id")
        old_path = body.get("relocate_from")
        if "relocate_from" in body and (not identity or not isinstance(old_path, str)
                or not Path(old_path).is_absolute() or "path" not in body):
            raise ValueError("Relocation requires project_id, path and the absolute previous source path.")
        request = body.get("request_id")
        if any(v is not None and (not isinstance(v, str) or not ID.fullmatch(v)) for v in (identity, request)):
            raise ValueError("Invalid project_id or request_id.")
        folder = absolute_folder(body["path"]) if "path" in body else None
        brief = body.get("brief")
        if "brief" in body and (not isinstance(brief, dict) or brief.keys() - BRIEF_FIELDS
                or any(not isinstance(v, str) or len(v) > 16000 for v in brief.values())):
            raise ValueError("Brief fields must be text, at most 16,000 characters each.")
        key = brief_key(brief) if brief is not None else None
        items = self.items()
        owner = next((p for p in items if folder and p.get("path") == str(folder)), None)
        project = self.get(identity, items) if identity else next(
            (p for p in items if request and p.get("request_id") == request), owner)
        if not identity and request and project and project.get("request_id") == request:
            # Creation/import retries must never overwrite edits made since the first request.
            return self.view(project), False
        if not identity and not folder and key and not project:
            existing = next((p for p in items if not p.get("archived") and
                             (key in p.get("brief_keys", []) or key == brief_key(p.get("brief", {})))), None)
            if existing:
                return self.view(existing), False
        if owner and project and owner["id"] != project["id"]:
            raise ValueError("This source is already attached to draft " + owner["id"] +
                             ". Resume that draft at #problem-project-" + owner["id"] +
                             "; use its project ID when saving the handoff.")
        created = project is None
        if created:
            project = {"id": uuid.uuid4().hex, "request_id": request, "brief": {},
                       "created_at": time.time(), "revisions": [], "checks": [], "runs": [], "archived": False}
            items.append(project)
        if "brief" in body:
            project["brief"] = {key: brief.get(key, "") for key in BRIEF_FIELDS}
            if key:
                project["brief_keys"] = list(dict.fromkeys([*project.get("brief_keys", []), key]))[-20:]
        if folder:
            if project.get("path") not in (None, str(folder)):
                if old_path != project["path"]:
                    raise ValueError("Keep the draft's source folder, or explicitly supply relocate_from after moving it.")
                if Path(old_path).exists() or Path(old_path).is_symlink():
                    raise ValueError("Move the original source folder before updating its registration.")
                if any(jobs.active(Path(r["directory"])) for r in project["checks"] + project["runs"]
                       if r.get("managed")):
                    raise ValueError("Wait for active draft checks and runs before relocating source.")
                project.setdefault("relocations", []).append(
                    {"from": old_path, "to": str(folder), "saved_at": time.time()})
            elif old_path and not any(r["from"] == old_path and r["to"] == str(folder)
                                      for r in project.get("relocations", [])):
                raise ValueError("The previous source path does not match this project.")
            project["path"] = str(folder)
            try:
                digest = self.identity(folder)
                project.pop("source_error", None)
                if not project["revisions"] or project["revisions"][-1]["source_sha256"] != digest:
                    project["revisions"].append({"revision": len(project["revisions"]) + 1,
                                                 "source_sha256": digest, "saved_at": time.time()})
            except (OSError, ValueError) as error:
                project["source_error"] = str(error)
            if not project["brief"].get("name"):
                try:
                    definition = json.loads(read_regular(folder / "definition.json", 64 * 1024))
                    project["brief"]["name"] = str(definition.get("title", folder.name))[:512]
                    project["brief"]["description"] = str(definition.get("description", ""))[:16000]
                except (OSError, ValueError, AttributeError):
                    project["brief"]["name"] = folder.name
        if "archived" in body:
            if type(body["archived"]) is not bool:
                raise ValueError("archived must be a boolean.")
            project["archived"] = body["archived"]
        project["updated_at"] = time.time()
        self.save(items)
        return self.view(project), created

    def evidence(self, project, record, kind="check"):
        directory = Path(record["directory"])
        job = jobs.read(directory / "outcome.json", {}) if record.get("managed") else {}
        report_path = directory / ("delivery/report.json" if record.get("managed") else "report.json")
        progress = jobs.read(report_path.parent / "progress.json", {})
        try:
            report = json.loads(read_regular(report_path, 4 * 1024**2))
            expected = "problem-check" if kind == "check" else "local-draft-run"
            if not isinstance(report, dict) or report.get("kind") != expected:
                raise ValueError("Unexpected report kind.")
        except FileNotFoundError:
            status = job.get("state") or ("queued" if record.get("managed") else "awaiting_report")
            if record.get("managed") and time.time() - record["started_at"] > 10 and not jobs.active(directory):
                status = "interrupted"
            return {**record, "state": status, "error": job.get("error"), "progress": progress}
        except (OSError, ValueError) as error:
            return {**record, "state": "failed", "error": str(error)}
        return {**record, "state": ("completed" if kind == "run" and report.get("completed")
                                  else "passed" if report.get("passed") else "failed"),
                "report_path": str(report_path), "report": report}

    def view(self, project):
        value = dict(project)
        digest = None
        if project.get("path"):
            try:
                digest = self.identity(absolute_folder(project["path"]))
                value.pop("source_error", None)
            except (OSError, ValueError) as error:
                value["source_error"] = str(error)
        value["source_sha256"] = digest
        checks = [self.evidence(project, record) for record in project["checks"][-20:]]
        value["checks"] = checks
        value["runs"] = [self.evidence(project, record, "run") for record in project["runs"][-20:]]
        latest = checks[-1] if checks else None
        report = (latest or {}).get("report", {})
        recorded_digest = report.get("source_sha256")
        value["outdated"] = bool(digest and recorded_digest and recorded_digest != digest)
        registered = project["revisions"][-1]["source_sha256"] if project["revisions"] else None
        value["runnable"] = bool(not project.get("archived") and digest and digest == registered
                                 and not value.get("source_error"))
        checks_current = bool(digest and recorded_digest == digest and report.get("passed") is True
                              and report.get("runtime", {}).get("backend") == "docker"
                              and report.get("compatibility", {}).get("passed") is True)
        checks_run = report.get("checks", [])
        reference = next((c for c in checks_run if c.get("name") == "reference-harness"), {})
        attempts = reference.get("attempts", [])
        value["local_complete"] = bool(
            not project.get("archived") and checks_current and checks_run
            and all(c.get("passed") is True for c in checks_run)
            and len(attempts) >= 2 and all(a == attempts[0] for a in attempts)
            and attempts[0].get("status") == "evaluated"
            and type(attempts[0].get("score")) in (int, float)
            and math.isfinite(attempts[0]["score"]) and attempts[0]["score"] >= 0)
        value["status"] = ("archived" if project.get("archived") else "source_needed" if not project.get("path")
                           else "blocked" if value.get("source_error") else "outdated" if value["outdated"]
                           else "ready" if value["local_complete"] else latest["state"] if latest else "registered")
        value["test_scope"] = "Local Docker run with optional model access; no Mac app or attestation required."
        return value

    def snapshot(self):
        try:
            return {"api_version": 1, "items": [self.view(p) for p in self.items()], "tools": str(self.tools),
                    "tools_available": (self.tools / "script/problem_check.py").is_file(),
                    "local_models": draft_local_run.LOCAL_MODEL_CHOICES,
                    "starter_harnesses": starter_harnesses.available(self.workspace),
                    "local_access": draft_local_run.access_options(self.profiles)}
        except (OSError, ValueError) as error:
            return {"items": [], "error": str(error), "tools": str(self.tools), "tools_available": False}

    def record_check(self, body):
        if set(body) != {"project_id", "check_id", "directory"} or not ID.fullmatch(body.get("check_id", "")):
            raise ValueError("Supply project_id, check_id and the delivery directory.")
        directory = Path(body["directory"])
        if not directory.is_absolute():
            raise ValueError("Delivery directory must be absolute.")
        items = self.items()
        project = self.get(body["project_id"], items)
        source = Path(project.get("path") or "/")
        if directory.resolve().is_relative_to(source):
            raise ValueError("Keep delivery artifacts outside the problem source.")
        record = next((c for c in project["checks"] if c["id"] == body["check_id"]), None)
        if record and record["directory"] != str(directory.resolve()):
            raise ValueError("Keep the same directory when retrying a check registration.")
        if not record:
            project["checks"].append({"id": body["check_id"], "directory": str(directory.resolve()),
                                      "started_at": time.time(), "managed": False})
            self.save(items)
        return self.view(project)

    def import_handoff(self, body):
        if (not isinstance(body, dict) or body.get("version") != 1
                or body.get("kind") != "openrsi-problem-handoff"
                or body.keys() - {"version", "kind", "request_id", "project_id", "path", "deliveries", "relocate_from"}):
            raise ValueError("Expected an OpenRSI problem handoff file, version 1.")
        if not isinstance(body.get("request_id"), str) or not ID.fullmatch(body["request_id"]):
            raise ValueError("Handoff requires a stable request_id.")
        source = absolute_folder(body.get("path"))
        deliveries = body.get("deliveries", [])
        if not isinstance(deliveries, list) or len(deliveries) > 100:
            raise ValueError("Handoff may reference at most 100 deliveries.")
        # Validate all paths before recording anything; import never launches work.
        for value in deliveries:
            if (not isinstance(value, str) or not Path(value).is_absolute()
                    or Path(value).resolve().is_relative_to(source)):
                raise ValueError("Delivery paths must be absolute and outside source.")
        registration = {"path": str(source)}
        if "relocate_from" in body:
            registration["relocate_from"] = body["relocate_from"]
        if body.get("project_id"):
            registration["project_id"] = body["project_id"]
        else:
            registration["request_id"] = body["request_id"]
        project, _ = self.register(registration)
        # Re-imports refresh the source revision, retaining the same project.
        project, _ = self.register({"project_id": project["id"], "path": str(source)})
        for value in deliveries:
            project = self.record_check({"project_id": project["id"],
                "check_id": hashlib.sha256(str(Path(value).resolve()).encode()).hexdigest()[:32], "directory": value})
        return {"project_id": project["id"], "project": project}

    def start(self, body, kind="check"):
        allowed = ({"project_id", "request_id", "runtime"} if kind == "check" else
                   {"project_id", "request_id", "harness_path", "access", "model", "max_elapsed_ms", "max_cost_microusd"})
        if set(body) - allowed or not ID.fullmatch(body.get("request_id", "")):
            raise ValueError("Supply project_id and a stable request_id.")
        items = self.items()
        project = self.get(body.get("project_id"), items)
        key = "checks" if kind == "check" else "runs"
        previous = next((c for c in project[key] if c["id"] == body["request_id"]), None)
        if previous:
            if previous["request"] != body:
                raise ValueError("request_id already used for different settings.")
            return self.view(project)
        if project.get("archived") or not project.get("path"):
            raise ValueError("Restore the draft and register its source folder first.")
        current = self.identity(absolute_folder(project["path"]))
        if not project["revisions"] or project["revisions"][-1]["source_sha256"] != current:
            raise ValueError("Source changed after registration. Register the update and retry.")
        tools = self.tools / "script/problem.py"
        if not tools.is_file() or not (self.tools / "script/problem_check.py").is_file():
            raise ValueError("Set --problem-tools to an openrsi-problems checkout with the preparation/check command.")
        directory = self.root / project["id"] / key / body["request_id"]
        command = [sys.executable, "-u", str(tools), "check" if kind == "check" else "run-draft",
                   project["path"], "--output", str(directory / "delivery")]
        if kind == "check":
            runtime = body.get("runtime", "docker")
            if runtime != "docker":
                raise ValueError("Local draft checks currently use Docker. The selected Mac VM requires signed problems.")
            command += ["--runtime", runtime, "--local-only", "--no-register"]
        else:
            view = self.view(project)
            if not view["runnable"]:
                raise ValueError("Register the current source before starting a local run.")
            config = draft_local_run.settings(body, self.profiles)
            starter_harnesses.validate_access(self.workspace, body.get("harness_path"), config)
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            jobs.write(directory / "local-settings.json", config)
            command = [sys.executable, "-u", str(Path(__file__).with_name("draft_local_run.py")),
                       "--tools", str(self.tools), "--problem", project["path"],
                       "--output", str(directory / "delivery"),
                       "--settings", str(directory / "local-settings.json"),
                       "--source-sha256", current]
            if body.get("harness_path"):
                command += ["--harness", str(absolute_folder(body["harness_path"]))]
        record = {"id": body["request_id"], "directory": str(directory), "started_at": time.time(),
                  "managed": True, "request": body, "source_sha256": current,
                  "revision": project["revisions"][-1]["revision"]}
        # Save identity first: uncertain launch outcomes cannot launch a duplicate.
        project[key].append(record)
        self.save(items)
        try:
            jobs.start(directory, command, self.tools)
        except OSError as error:
            directory.mkdir(parents=True, exist_ok=True)
            jobs.write(directory / "outcome.json", {"state": "failed", "error": str(error)})
            raise
        return self.view(project)

    def detail(self, identity, record_id):
        project = self.get(identity)
        record = next((r for r in project["checks"] + project["runs"] if r["id"] == record_id), None)
        if not record:
            raise ValueError("Unknown check or run ID.")
        directory = Path(record["directory"])
        delivery = directory / "delivery" if record.get("managed") else directory
        logs = []
        paths = [path for path in sorted((delivery / "logs").glob("*")) if path.suffix in (".log", ".json")]
        for path in paths[-12:]:
            if not path.is_symlink():
                with path.open("rb") as stream:
                    stream.seek(max(0, path.stat().st_size - 8192))
                    logs.append({"name": path.name, "text": stream.read(8192).decode(errors="replace")})
        if record.get("managed"):
            for name in ("output.log", "error.log"):
                path = directory / name
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as stream:
                        stream.seek(max(0, path.stat().st_size - 8192))
                        logs.insert(0, {"name": name, "text": stream.read(8192).decode(errors="replace")})
        return {"logs": logs, "record": self.evidence(project, record, "check" if record in project["checks"] else "run")}
