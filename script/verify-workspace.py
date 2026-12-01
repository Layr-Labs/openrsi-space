"""Run the local Workspace checks and prove they detect seeded faults."""
import argparse
import ast
from contextlib import ExitStack, contextmanager, suppress
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / ".verify"
DASH = Path("tools/local-dashboard")
WORKER = DASH / "workspace_local.py"
DOCKER = "check-workbench-docker"
SCRATCH_PREFIX = "openrsi-verify-"
NODE_REPORTER = "spec"
CACHE_COPY_TIMEOUT = 120
DEFAULT_LEG_TIMEOUT = 600
DEFAULT_PYTHON_SKIP = "test_local.LocalRunTests.test_public_local_package_compiles_with_real_dungeness"
TERMINATION_GRACE = 50
POLL_SECONDS = 0.2
PROTECTED_CONTAINERS = {"yukon-commons-beta", "yukon-commons-beta-mail"}
HARNESS_TAG = r"^(?:Successfully tagged |#\d+ naming to docker\.io/library/)(openrsi-local-[0-9a-f]{32}:latest)(?: [0-9.]+s)?(?: done)?$"
LEGS = {
    "check": ["make", "check"],
    "check-workbench": ["make", "-o", "check", "check-workbench"],
    DOCKER: ["make", DOCKER],
}
# Count named registrations separately so a missing registration cannot pass as a bare script.
NODE_SUITES = {
    "check": ("test-*.cjs", 8, 2),
    "check-workbench": ("verify-workbench.cjs", 6, 0),
    DOCKER: ("verify-echo42.cjs", 1, 0),
}
NODE_TITLE = re.compile(
    r"""^\s*(?:test|require\(['"]node:test['"]\))\s*\(\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""", re.M)


class Fault(NamedTuple):
    name: str
    path: Path
    leg: str
    anchor: str
    replacement: str
    marker: str


FAULTS = (
    Fault("saved-score-drift", WORKER, DOCKER,
     'record.update(status="completed", score=score, evaluation={',
     'record.update(status="completed", score=0, evaluation={',
     "The saved score must match the evaluation score"),
    Fault("wrong-score", WORKER, DOCKER,
     'score = result.get("score") if result["status"] == "evaluated" else None',
     'score = 0 if result["status"] == "evaluated" else None',
     "The saved best score must be 1"),
    Fault("leaked-container", DASH / "draft_local_run.py", DOCKER,
     '                        author.docker("rm", "-f", name)',
     '                        pass',
     "The Docker leg leaked containers"),
    Fault("leaked-image", DASH / "draft_local_run.py", DOCKER,
     '    engine.tags.append(tag)\n',
     '',
     "The Docker leg leaked harness images"),
    Fault("reused-attempt", WORKER, "check",
     "        old = jobs.read(receipt)\n        if old:",
     "        old = jobs.read(receipt)\n"
     "        if not old:\n"
     "            settings = {k: v for k, v in body.items() if k != 'request_id'}\n"
     "            for previous in self.root.glob('request-*.json'):\n"
     "                saved = jobs.read(previous)\n"
     "                if {k: v for k, v in saved['body'].items() if k != 'request_id'} == settings:\n"
     "                    old = {'body': body, 'ids': saved['ids']}\n"
     "                    jobs.write(receipt, old)\n"
     "                    break\n"
     "        if old:",
     "A new request must create new attempts for identical settings"),
    Fault("missing-docker-recovery", WORKER, DOCKER,
     'record["failure_code"] = "docker_unavailable"',
     'record.pop("failure_code", None)',
     "Saved failure should name the affected runtime and next action"),
    Fault("launch-response-drift", DASH / "server.py", DOCKER,
     "return self.send(202, workspace_runs.start(body))",
     'receipt = workspace_runs.start(body)\n'
     '                return self.send(202, {"ok": receipt["ok"], "launch": receipt["job"]})',
     "The launch receipt must include its state and distinct run IDs"),
    Fault("corrupt-signed-archive", WORKER, DOCKER,
     '            api.extract(Path(request["package"]), content, definition)',
     '            from shutil import copyfileobj\n'
     '            corrupt = stage / "corrupt-package.tar"\n'
     '            with Path(request["package"]).open("rb") as archive, corrupt.open("wb") as copy:\n'
     '                first_byte = archive.read(1)\n'
     '                copy.write(bytes([first_byte[0] ^ 1]))\n'
     '                copyfileobj(archive, copy)\n'
     '            api.extract(corrupt, content, definition)',
     "Problem package digest mismatch."),
    Fault("missing-repeat-label-gate", DASH / "index.html", "check-workbench",
     "else if (Number(count.value)>1 && !$('#repeatgroup').value.trim()) settingsError = 'Enter a repeat label in Advanced settings.';",
     "else if (Number(count.value)>1 && !$('#repeatgroup').value.trim()) { $('#repeatgroup').required = false; return null; }",
     "A repeat launch must stay blocked until it has a label"),
)


class VerificationError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def sanitize(value, *, mask_scratch=True):
    value = re.sub(r"(?i)(\bBearer\s+)[\w.~/+=-]+", r"\1[redacted]", value)
    value = re.sub(r"(://)[^/\s:@]+:[^/\s@]+@", r"\1[redacted]@", value)
    if mask_scratch:
        value = re.sub(r"(?<=/)openrsi-verify-[a-z0-9_]+", "openrsi-verify-[scratch]", value)
    home = Path.home()
    for path in sorted({str(home), str(home.resolve())}, key=len, reverse=True):
        value = value.replace(path, "<home>")
    username = pwd.getpwuid(os.getuid()).pw_name
    return re.sub(rf"""(?<!://)(?<=/){re.escape(username)}(?=[/\s"']|$)""", "[user]", value)


def run(argv, env, root=ROOT, *, timeout=30):
    return subprocess.run(argv, cwd=root, env=env, text=True, errors="replace",
                          capture_output=True, timeout=timeout)


def capture(argv, env, root=ROOT, *, hint=None, timeout=30):
    try:
        result = run(argv, env, root, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        if hint:
            raise VerificationError(hint) from error
        raise
    require(result.returncode == 0, hint or f"{argv[0]} failed. {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def local_path(env, key, check, description):
    value = env.get(key)
    path = Path(value).expanduser().resolve() if value else None
    require(path and check(path), f"Set {key} to {description}.")
    return path


def inputs(env, pins, cache):
    sys.path.insert(0, str(ROOT / DASH))
    from workspace_bootstrap import document, starters

    cache_key = "OPENRSI_VERIFY_PROBLEM_CACHE"
    echo = None
    snapshots = {}
    try:
        envelopes = starters()["packages"]
        require(isinstance(envelopes, list), "The pinned starter package list changed shape.")
        documents = [(envelope, *document(envelope)) for envelope in envelopes]
    except (KeyError, TypeError, ValueError) as error:
        raise VerificationError(f"Cannot read the pinned starter packages. {error}") from error
    for envelope, snapshot, manifest in documents:
        try:
            problem, title = manifest["id"], manifest["title"]
            archive_pin = manifest["archive"]
            size, archive_digest = archive_pin["bytes"], archive_pin["sha256"]
            evaluator = manifest["evaluator"]["image"]
        except (KeyError, TypeError) as error:
            raise VerificationError("A pinned starter manifest changed shape.") from error
        require(all(isinstance(value, str) for value in (problem, title, archive_digest, evaluator))
                and type(size) is int, "A pinned starter manifest changed shape.")
        archive = cache / snapshot / "package.tar"
        metadata = archive.with_name("download.json")
        require(metadata.is_file() and archive.is_file(),
                f"Set {cache_key} to a cache containing both signed starter packages.")
        require(json.loads(metadata.read_text()) == envelope
                and archive.stat().st_size == size and digest(archive) == archive_digest,
                f"Replace the invalid signed {title} package in {cache_key}.")
        snapshots[problem] = {"snapshot_sha256": snapshot, "archive_sha256": archive_digest}
        if problem == "echo.42":
            echo = (archive, evaluator)
    require(echo is not None, "The pinned starter packages must include echo.42.")
    pins["starter_packages"] = snapshots
    env[cache_key] = str(cache)

    tools_key = "OPENRSI_VERIFY_PROBLEM_TOOLS"
    problem_tools = local_path(env, tools_key, lambda path: (path / "script/problem.py").is_file(),
                               "the local pinned openrsi-problems checkout")
    match = re.search(r'^TOOLS_REVISION = "([a-f0-9]{40})"$', (ROOT / WORKER).read_text(), re.M)
    require(match is not None, "Cannot read the pinned problem tools revision.")
    tools_pin = match[1]
    tools_hint = f"Set {tools_key} to a clean local checkout at {tools_pin}."
    revision = capture(["git", "rev-parse", "HEAD"], env, problem_tools, hint=tools_hint)
    require(revision == tools_pin and not status(env, problem_tools), tools_hint)
    env[tools_key] = str(problem_tools)
    pins["problem_tools"] = {"commit": revision, "source": "local"}

    chrome_key = "OPENRSI_CHROME_PATH"
    chrome = local_path(env, chrome_key, lambda path: path.is_file() and os.access(path, os.X_OK),
                        "an installed Chrome or Chromium executable")
    env[chrome_key] = str(chrome)
    chrome_version = capture([str(chrome), "--version"], env, hint=f"Check {chrome_key}.")
    node = capture(["node", "--version"], env)
    require(int(node.removeprefix("v").split(".")[0]) >= 22, "Use Node 22 or newer.")

    docker_hint = "Set DOCKER_CONTEXT or DOCKER_HOST to an available local Docker engine."
    endpoint = capture(["node", str(DASH / "verify-echo42.cjs"), "--docker-endpoint"], env, hint=docker_hint)
    env.pop("DOCKER_CONTEXT", None)
    env["DOCKER_HOST"] = endpoint
    docker_version = capture(["docker", "version", "--format", "{{.Client.Version}}/{{.Server.Version}}"],
                             env, hint=docker_hint)
    match = re.search(r"^FROM (\S+@sha256:[a-f0-9]{64})$", (ROOT / "harness/return-42/Dockerfile").read_text(), re.M)
    require(match is not None, "Cannot read the pinned Echo 42 base image.")
    base = match[1]
    pins["docker_base_image"] = base
    capture(["docker", "image", "inspect", base], env,
            hint=f"Load the cached Echo 42 base image into DOCKER_CONTEXT or DOCKER_HOST ({base}).")

    lock = json.loads((ROOT / "package-lock.json").read_text())
    try:
        expected_version = lock["packages"]["node_modules/playwright-core"]["version"]
    except (KeyError, TypeError) as error:
        raise VerificationError("Cannot read the Playwright version in package-lock.json.") from error
    require(isinstance(expected_version, str) and expected_version,
            "Cannot read the Playwright version in package-lock.json.")
    installed = ROOT / "node_modules/playwright-core/package.json"
    installed_lock = json.loads(installed.read_text()) if installed.is_file() else None
    require(isinstance(installed_lock, dict) and installed_lock.get("version") == expected_version,
            "Install the locked Node dependencies with npm ci before verifying.")
    python = capture(["uv", "python", "find"], env)
    env["UV_PYTHON"] = python
    pins["tools"].update({"node": node, "npm": capture(["npm", "--version"], env),
                     "uv": capture(["uv", "--version"], env),
                     "python": capture([python, "--version"], env),
                     "docker": docker_version, "chrome": chrome_version})
    pins.update(uv_lock_sha256=digest(ROOT / "uv.lock"), package_lock_sha256=digest(ROOT / "package-lock.json"))
    return echo


def status(env, root=ROOT):
    return capture(["git", "status", "--porcelain"], env, root)


@contextmanager
def disposable(parent, evidence):
    directory = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=parent)).resolve()
    try:
        yield directory
    finally:
        try:
            shutil.rmtree(directory)
        except OSError as error:
            evidence["cleanup_errors"].append(sanitize(f"Cannot remove {directory}: {error}"))


def report_stale_scratch(parent, evidence):
    stale = [sanitize(str(directory), mask_scratch=False)
             for directory in sorted(parent.glob(f"{SCRATCH_PREFIX}*"))
             if directory.is_dir() and not directory.is_symlink()]
    evidence["stale_scratch"] = stale
    for path in stale:
        print(f"Stale verification scratch directory: {path}", file=sys.stderr)


def copy_cache(cache, destination, env):
    try:
        if sys.platform == "darwin":
            result = run(["cp", "-cR", cache, str(destination)], env, timeout=CACHE_COPY_TIMEOUT)
            if result.returncode == 0:
                return "clone"
            if destination.exists():
                shutil.rmtree(destination)
        capture(["cp", "-RP", cache, str(destination)], env, timeout=CACHE_COPY_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise VerificationError(
            f"Copying the uv cache exceeded {CACHE_COPY_TIMEOUT} seconds. "
            "Set UV_CACHE_DIR to a smaller warmed cache on the scratch volume."
        ) from error
    return "copy"


def checkout(root, env, commit):
    capture(["git", "clone", "--quiet", "--shared", "--no-checkout", str(ROOT), str(root)], env)
    capture(["git", "checkout", "--quiet", "--detach", commit], env, root)
    (root / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)


def image_exists(reference, env):
    result = run(["docker", "image", "inspect", reference], env)
    require(result.returncode == 0 or "No such image:" in result.stderr, result.stderr.strip())
    return result.returncode == 0


def prepare_evaluator(package, config_id, scratch, env, evidence):
    from evaluator_image import loaded_image_id

    if image_exists(config_id, env):
        return
    archive = scratch / "evaluator.tar.gz"
    try:
        with tarfile.open(package) as bundle:
            try:
                source = bundle.extractfile("evaluator.tar.gz")
            except KeyError as error:
                raise VerificationError("The signed Echo 42 package has no evaluator archive.") from error
            require(source is not None, "The signed Echo 42 evaluator archive is not a file.")
            with source, archive.open("wb") as target:
                shutil.copyfileobj(source, target)
        index_id = loaded_image_id(archive, config_id)
        if image_exists(index_id, env):
            return
        # The manager's load does not keep a receipt. Record this explicit load
        # so cleanup never infers ownership from a difference in the image list.
        output = capture(["docker", "load", "-i", str(archive)], env, timeout=120)
        owned = re.findall(r"^Loaded image ID: (sha256:[a-f0-9]{64})$", output, re.M)
        require(len(owned) == 1 and owned[0] in (config_id, index_id),
                "Docker did not identify the loaded Echo 42 evaluator.")
        evidence["image_loads"].append({"id": owned[0], "receipt": sanitize(output)})
    finally:
        try:
            archive.unlink(missing_ok=True)
        except OSError as error:
            evidence["cleanup_errors"].append(sanitize(f"Cannot remove the evaluator archive: {error}"))


CLEANUP_ERRORS = (OSError, ValueError, KeyError, TypeError, VerificationError, subprocess.TimeoutExpired)


def cleanup_docker(workspace, env, evidence):
    leaked = []
    try:
        containers = capture(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}"], env)
    except CLEANUP_ERRORS as error:
        evidence["cleanup_errors"].append(sanitize(str(error)))
        return leaked
    workspace = workspace.resolve()
    for row in containers.splitlines():
        try:
            container, name = row.split(maxsplit=1)
            if name in PROTECTED_CONTAINERS:
                continue
            inspected = run(["docker", "inspect", "--type", "container", "--format", "{{json .Mounts}}", container], env)
            if inspected.returncode and "No such container" in inspected.stderr:
                continue
            require(inspected.returncode == 0, inspected.stderr.strip())
            mounts = json.loads(inspected.stdout) or []
            require(isinstance(mounts, list), "Docker container inspection did not return mounts.")
            sources = (Path(mount["Source"]).resolve() for mount in mounts
                       if isinstance(mount, dict) and mount.get("Type") == "bind")
            if any(source.is_relative_to(workspace) for source in sources):
                leaked.append(name)
                capture(["docker", "rm", "-f", container], env)
                evidence["docker_cleanup"].append(container)
        except CLEANUP_ERRORS as error:
            evidence["cleanup_errors"].append(sanitize(str(error)))
    return leaked


def cleanup_harness_tags(workspace, env, evidence):
    leaked = []
    for log in workspace.glob("echo42-*/dashboard-state/workspace-runs/*/evidence/logs/*-harness-build.log"):
        try:
            for tag in re.findall(HARNESS_TAG, log.read_text(errors="replace"), re.M):
                if image_exists(tag, env):
                    leaked.append(tag)
                    capture(["docker", "image", "rm", tag], env)
                    evidence["docker_cleanup"].append(tag)
        except CLEANUP_ERRORS as error:
            evidence["cleanup_errors"].append(sanitize(str(error)))
    return leaked


def cleanup_images(env, evidence):
    for load in evidence["image_loads"]:
        try:
            reference = load["id"]
            if image_exists(reference, env):
                capture(["docker", "image", "rm", reference], env)
                evidence["docker_cleanup"].append(reference)
        except CLEANUP_ERRORS as error:
            evidence["cleanup_errors"].append(sanitize(str(error)))


def node_test_names(leg, root):
    pattern, named_count, script_count = NODE_SUITES[leg]
    names, scripts = [], []
    for path in sorted((root / DASH).glob(pattern)):
        titles = NODE_TITLE.findall(path.read_text())
        if titles:
            names.extend(ast.literal_eval(title) for title in titles)
        else:
            scripts.append(path.relative_to(root).as_posix())
    require(len(names) == named_count and len(scripts) == script_count,
            f"{leg} expected {named_count} named Node tests and {script_count} test scripts. "
            f"Found {len(names)} named tests and {len(scripts)} scripts.")
    return names + scripts


def test_counts(leg, log, root):
    summary = re.findall(r"^(?:#|ℹ) (tests|pass|fail|cancelled|skipped|todo) (\d+)$", log, re.M)
    node = {name: int(count) for name, count in summary}
    expected = {"tests", "pass", "fail", "cancelled", "skipped", "todo"}
    require(len(summary) == len(expected) and node.keys() == expected,
            f"{leg} did not report one complete Node test summary.")
    require(node["tests"] > 0 and node["pass"] == node["tests"]
            and not any(node[key] for key in ("fail", "cancelled", "skipped", "todo")),
            f"{leg} must pass every Node test without skips, cancellations, or TODOs.")
    names = re.findall(r"^✔ (.+) \([0-9.]+ms\)$", log, re.M)
    expected_names = node_test_names(leg, root)
    require(node["tests"] == len(expected_names) and sorted(names) == sorted(expected_names),
            f"{leg} did not run the expected Node fixtures. "
            f"Missing: {', '.join(sorted(set(expected_names) - set(names))) or 'none'}. "
            f"Unexpected: {', '.join(sorted(set(names) - set(expected_names))) or 'none'}.")
    counts = {f"node_{key}": count for key, count in node.items()}
    if leg == "check":
        suites = re.findall(r"^Ran (\d+) tests? in", log, re.M)
        require(len(suites) == 1 and int(suites[0]) > 0, "Expected exactly one Python suite.")
        require("Public tests and installed-wheel checks passed." in log, "The installed-wheel check did not finish.")
        skipped = re.search(r"^OK \(skipped=(\d+)\)$", log, re.M)
        skipped_count = int(skipped[1]) if skipped else 0
        skipped_names = re.findall(r"^\S+ \(([^()\n]+)\)(?:\n[^\n]+)? \.\.\. skipped .+$", log, re.M)
        require(len(skipped_names) == skipped_count, "The Python suite did not identify every skipped test.")
        counts.update(unittest=int(suites[0]), unittest_skipped=skipped_count,
                      unittest_skipped_tests=skipped_names, installed_wheel=1)
    if leg == DOCKER:
        cases = re.findall(r"^PASS (F\d\d(?:/F\d\d)*) (.+)$", log, re.M)
        require([case for case, _ in cases] == ["F01", "F04/F05", "F05/F09"],
                "The offline Docker check did not report all scenarios.")
        require("PASS cleanup of disposable managers and workers" in log, "Docker cleanup did not finish.")
        counts["scenarios"] = len(cases)
    return counts


def signal_group(pid, number, env):
    require(pid > 0 and pid != os.getpgrp(), "Refusing to signal the verification wrapper's process group.")
    try:
        os.killpg(pid, number)
        return True
    except ProcessLookupError:
        pass
    except PermissionError:
        if group_alive(pid, env):
            raise
    return False


def group_alive(pid, env):
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Darwin can report EPERM while a terminated group still has zombies.
        processes = capture(["ps", "-axo", "pgid=,uid=,state="], env)
        owner = [str(pid), str(os.geteuid())]
        for line in processes.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[:2] == owner and not parts[2].startswith("Z"):
                return True
        return False
    return True


def terminate_leg(child, env):
    signal_group(child.pid, signal.SIGTERM, env)
    deadline = time.monotonic() + TERMINATION_GRACE
    while group_alive(child.pid, env) and time.monotonic() < deadline:
        child.poll()
        time.sleep(POLL_SECONDS)
    if group_alive(child.pid, env):
        signal_group(child.pid, signal.SIGKILL, env)
    child.wait(timeout=5)


def execute_leg(argv, root, env, output, stopping, cleanup_errors, *, timeout=DEFAULT_LEG_TIMEOUT):
    deadline = time.monotonic() + timeout
    child = subprocess.Popen(argv, cwd=root, env=env, stdout=output, stderr=subprocess.STDOUT,
                             start_new_session=True)
    try:
        while not stopping() and time.monotonic() < deadline:
            try:
                child.wait(timeout=POLL_SECONDS)
                if not stopping():
                    return child.returncode, None
                break
            except subprocess.TimeoutExpired:
                continue
        reason = "Verification was interrupted." if stopping() else f"Leg timed out after {timeout:g} seconds."
    finally:
        try:
            if child.poll() is None or group_alive(child.pid, env):
                terminate_leg(child, env)
        except CLEANUP_ERRORS as error:
            cleanup_errors.append(sanitize(f"Cannot stop verification leg: {error}"))
    return child.returncode, reason


def docker_processes(root, workspace, temp, env):
    scripts = [str(root / DASH / name) for name in ("jobs.py", "workspace_local.py", "runtime_setup.py")]
    manager = str(root / DASH / "server.py")
    for line in capture(["ps", "-axww", "-o", "pid=,pgid=,command="], env).splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) != 3 or not all(value.isdecimal() for value in parts[:2]):
            continue
        pid, group, command = parts
        if int(group) == os.getpgrp():
            continue
        if (f" {manager} --mac-only " in command
                or (str(workspace) + "/" in command and any(f" {path} " in command for path in scripts))
                or f"--user-data-dir={temp}/" in command):
            yield int(pid), int(group), command


def cleanup_detached(root, workspace, temp, env, evidence):
    signalled = set()
    try:
        for pid, _, command in docker_processes(root, workspace, temp, env):
            # The launcher reaps the worker after the worker releases its containers.
            if f" {root / DASH / 'jobs.py'} " not in command:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGTERM)
                    signalled.add(pid)
        for timeout in (8, 3):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if not list(docker_processes(root, workspace, temp, env)):
                    return sorted(signalled)
                time.sleep(POLL_SECONDS)
            for group in {group for _, group, _ in docker_processes(root, workspace, temp, env)}:
                if signal_group(group, signal.SIGKILL, env):
                    signalled.add(group)
        require(not list(docker_processes(root, workspace, temp, env)), "A disposable Docker process did not exit.")
    except CLEANUP_ERRORS as error:
        evidence["cleanup_errors"].append(sanitize(str(error)))
    return sorted(signalled)


def retain_docker(workspace, destination, entry, evidence):
    records = sorted(workspace.glob("echo42-*/dashboard-state/workspace-runs/*/run.json"))
    managers = sorted(workspace.glob("echo42-*/manager.log"))
    for prefix, sources in (("manager", managers), ("run", records)):
        for number, source in enumerate(sources, 1):
            try:
                destination.mkdir(exist_ok=True)
                output = destination / f"{prefix}-{number:02d}{source.suffix}"
                output.write_text(sanitize(source.read_text(errors="replace")))
                entry.setdefault("diagnostics", []).append(str(output.relative_to(ROOT)))
            except OSError as error:
                evidence["cleanup_errors"].append(sanitize(f"Cannot save Docker failure evidence: {error}"))


def leg_run(leg, root, env, evidence, log_dir, stopping, *, fault=None):
    log_path = log_dir / f"{fault or leg}.log"
    entry = {"leg": leg, "command": LEGS[leg], "status": "failed",
             "log": str(log_path.relative_to(ROOT))}
    if fault:
        entry["fault"] = fault
    temp = root / ".verify-tmp"
    temp.mkdir(exist_ok=True)
    env = {**env, "TMPDIR": str(temp), "NODE_OPTIONS": f"--test-reporter={NODE_REPORTER}"}
    workspace = temp / "docker"
    if leg == DOCKER:
        env.update(OPENRSI_RUNTIME_CHANNEL="offline", OPENRSI_VERIFY_WORKSPACE_ROOT=str(workspace),
                   OPENRSI_VERIFY_OWNS_WORKSPACE="1")
    if leg == "check":
        env["OPENRSI_CHECK_VERBOSE"] = "1"
    evidence["commands"].append(entry)
    start = time.monotonic()
    try:
        with tempfile.TemporaryFile(dir=temp) as output:
            try:
                code, reason = execute_leg(LEGS[leg], root, env, output, stopping,
                                           evidence["cleanup_errors"],
                                           timeout=evidence["leg_timeout_seconds"])
            finally:
                output.seek(0)
                log = output.read().decode(errors="replace")
                try:
                    log_path.write_text(sanitize(log))
                except OSError as error:
                    evidence["cleanup_errors"].append(sanitize(f"Cannot save the leg log: {error}"))
        entry["exit_code"] = code
        if reason:
            entry["interruption"] = reason
        elif code == 0:
            entry["status"] = "passed"
    finally:
        entry["wall_seconds"] = round(time.monotonic() - start, 3)
        if leg == DOCKER:
            processes = cleanup_detached(root, workspace, temp, env, evidence)
            containers = cleanup_docker(workspace, env, evidence)
            tags = cleanup_harness_tags(workspace, env, evidence)
            if entry["status"] == "passed" and (containers or tags or processes):
                entry["status"] = "failed"
                remaining = [*containers, *tags, *map(str, processes)]
                entry["error"] = sanitize(f"Docker verification needed extra cleanup for: {', '.join(remaining)}.")
            if entry["status"] == "failed":
                retain_docker(workspace, log_path.with_suffix(""), entry, evidence)
    return entry, log


def baseline(root, env, evidence, log_dir, stopping, echo):
    evidence["baseline"] = {"status": "failed"}
    for leg in LEGS:
        require(not stopping(), "Verification was interrupted.")
        if leg == DOCKER:
            prepare_evaluator(*echo, root, env, evidence)
            require(not stopping(), "Verification was interrupted.")
        entry, log = leg_run(leg, root, env, evidence, log_dir, stopping)
        require("interruption" not in entry, entry.get("interruption"))
        evidence["legs_run"].append(leg)
        require("error" not in entry, entry.get("error"))
        require(entry["exit_code"] == 0, f"{leg} failed. See {entry['log']}.")
        counts = evidence["counts"][leg] = test_counts(leg, log, root)
        if leg == "check":
            unexpected = sorted(set(counts["unittest_skipped_tests"]) - set(evidence["allowed_python_skips"]))
            require(not unexpected, f"Unexpected Python skips: {', '.join(unexpected)}. "
                    "Check OPENRSI_VERIFY_ALLOWED_PYTHON_SKIPS.")
    evidence["baseline"]["status"] = "passed"


def reports_assertion(log, marker):
    return any(re.match(r"\s*AssertionError(?: \[ERR_ASSERTION\])?:", line) and marker in line
               for line in log.splitlines())


def prove(scratch, env, evidence, log_dir, stopping):
    for fault in FAULTS:
        require(not stopping(), "Verification was interrupted.")
        verdict = {"fault": fault.name, "file": str(fault.path), "expected_leg": fault.leg,
                   "expected": fault.marker, "exit_code": None, "caught": False}
        evidence["faults"].append(verdict)
        with disposable(scratch, evidence) as root:
            checkout(root, env, evidence["commit"])
            path = root / fault.path
            source = path.read_text()
            if source.count(fault.anchor) != 1:
                verdict["error"] = f"The fault anchor must occur exactly once in {fault.path}."
                continue
            verdict["line"] = source[:source.index(fault.anchor)].count("\n") + 1
            path.write_text(source.replace(fault.anchor, fault.replacement))
            entry, log = leg_run(fault.leg, root, env, evidence, log_dir, stopping, fault=fault.name)
            verdict["exit_code"] = entry["exit_code"]
            require("interruption" not in entry, entry.get("interruption"))
            verdict["caught"] = entry["exit_code"] != 0 and reports_assertion(log, fault.marker)
    missed = [case["fault"] for case in evidence["faults"] if not case["caught"]]
    require(not missed, f"Faults missed their expected failure: {', '.join(missed)}. See .verify/prove.")


def environment():
    keys = ("PATH", "HOME", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_HOST", "UV_CACHE_DIR",
            "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "OPENRSI_VERIFY_PROBLEM_CACHE", "OPENRSI_VERIFY_PROBLEM_TOOLS", "OPENRSI_CHROME_PATH",
            "OPENRSI_VERIFY_WORKSPACE_ROOT", "OPENRSI_VERIFY_LEG_TIMEOUT", "OPENRSI_VERIFY_ALLOWED_PYTHON_SKIPS")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", PYTHONDONTWRITEBYTECODE="1",
               PYTHONNOUSERSITE="1", GIT_ALLOW_PROTOCOL="file", GIT_OPTIONAL_LOCKS="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, DOCKER_BUILDKIT="0")
    return env


def run_suite(env, evidence, log_dir, stopping, should_prove):
    package_cache = local_path(env, "OPENRSI_VERIFY_PROBLEM_CACHE", Path.is_dir,
                               "the local signed starter package cache")
    default_parent = (Path.home() / ".cache/openrsi-workbench-verify").resolve()
    parent = Path(env.get("OPENRSI_VERIFY_WORKSPACE_ROOT") or default_parent).expanduser().resolve()
    with ExitStack() as stack:
        # Keep the default lock even when callers choose different scratch roots.
        for location in dict.fromkeys((default_parent, parent)):
            location.mkdir(parents=True, exist_ok=True)
            lock = stack.enter_context((location / ".verify.lock").open("a"))
            require(wait_for_lock(lock, stopping, "Waiting for the Workspace verification lock."),
                    "Verification was interrupted while waiting for the Workspace verification lock.")
        echo = inputs(env, evidence["pins"], package_cache)
        report_stale_scratch(parent, evidence)
        require(not stopping(), "Verification was interrupted.")
        scratch = stack.enter_context(disposable(parent, evidence))
        cache = capture(["uv", "cache", "dir"], env)
        private_cache = scratch / "uv-cache"
        evidence["uv_cache_copy"] = copy_cache(cache, private_cache, env)
        env = {**env, "UV_CACHE_DIR": str(private_cache)}
        try:
            with disposable(scratch, evidence) as root:
                checkout(root, env, evidence["commit"])
                baseline_env = {**env, "OPENRSI_VERIFY_EVIDENCE_DIR": str(log_dir)}
                baseline(root, baseline_env, evidence, log_dir, stopping, echo)
            if should_prove:
                prove(scratch, env, evidence, log_dir, stopping)
            require(not stopping(), "Verification was interrupted.")
        finally:
            cleanup_images(env, evidence)
    require(not evidence["cleanup_errors"], "Verification cleanup failed. See .verify/evidence.json.")


def leg_timeout(env):
    setting = env.get("OPENRSI_VERIFY_LEG_TIMEOUT", str(DEFAULT_LEG_TIMEOUT))
    message = "Set OPENRSI_VERIFY_LEG_TIMEOUT to a positive number of seconds."
    try:
        seconds = float(setting)
    except ValueError as error:
        raise VerificationError(message) from error
    require(math.isfinite(seconds) and seconds > 0, message)
    return seconds


def wait_for_lock(lock, stopping, message):
    while not stopping():
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return not stopping()
        except BlockingIOError:
            if message:
                print(message, file=sys.stderr, flush=True)
                message = None
            time.sleep(POLL_SECONDS)
    return False


def write_evidence(target, evidence, start):
    evidence["wall_seconds"] = round(time.monotonic() - start, 3)
    evidence["legs_skipped"] = [
        {"leg": leg, "reason": evidence.get("error", "The leg did not run.")}
        for leg in LEGS if leg not in evidence["legs_run"]
    ]
    evidence["counts"].update(commands_run=len(evidence["commands"]),
                              legs_skipped=len(evidence["legs_skipped"]),
                              faults_detected=sum(case["caught"] for case in evidence["faults"]))
    temporary = target.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def verify_locked(prove_mode, stopping):
    start = time.monotonic()
    should_prove = prove_mode == "1"
    mode = "prove" if should_prove else "verify"
    evidence = {"mode": mode, "status": "failed", "platform": platform.platform(),
                "pins": {"tools": {"node_reporter": NODE_REPORTER, "wrapper_python": {
                    "version": platform.python_version(), "executable": sanitize(sys.executable)}}},
                "commands": [], "counts": {}, "faults": [], "legs_run": [],
                "cleanup_errors": [], "docker_cleanup": [], "image_loads": []}
    target = OUTPUT / "evidence.json"
    log_dir = OUTPUT / mode
    env = environment()
    before = None
    try:
        require(not stopping(), "Verification was interrupted.")
        if target.exists():
            target.unlink()
        if log_dir.exists():
            shutil.rmtree(log_dir)
        log_dir.mkdir()
        evidence["leg_timeout_seconds"] = leg_timeout(env)
        evidence["allowed_python_skips"] = env.get("OPENRSI_VERIFY_ALLOWED_PYTHON_SKIPS", DEFAULT_PYTHON_SKIP).split()
        evidence["commit"] = capture(["git", "rev-parse", "HEAD"], env)
        before = status(env)
        require(not before, "Commit or stash changes before verifying.")
        run_suite(env, evidence, log_dir, stopping, should_prove)
    except (OSError, SyntaxError, VerificationError, subprocess.TimeoutExpired, ValueError, tarfile.TarError) as error:
        evidence["error"] = sanitize(" ".join(str(error).splitlines()))
    finally:
        try:
            if before is not None:
                unchanged = before == status(env) and evidence["commit"] == capture(["git", "rev-parse", "HEAD"], env)
                evidence["checkout_unchanged"] = unchanged
                require(unchanged, "Verification changed the checkout or HEAD.")
        except (OSError, VerificationError, subprocess.TimeoutExpired) as error:
            evidence["checkout_error"] = sanitize(str(error))
            evidence.setdefault("error", evidence["checkout_error"])
        if stopping():
            evidence.setdefault("error", "Verification was interrupted.")
        if "error" not in evidence and sys.exc_info()[0] is None:
            evidence["status"] = "passed"
        write_evidence(target, evidence, start)
    if evidence["status"] == "failed":
        print(f"FAIL Workspace {mode}. {evidence['error']}", file=sys.stderr)
        return 1
    provenance = {key: evidence[key] for key in ("commit", "pins", "counts", "wall_seconds")}
    print(f"PASS Workspace {mode} " + json.dumps(provenance, sort_keys=True))
    return 0


def main(prove_mode, stamp):
    interrupted = False

    def interrupt(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    def stopping():
        return interrupted or (stamp is not None and not stamp.exists())

    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)
    os.umask(0o077)
    try:
        require(sys.version_info >= (3, 11), "Use Python 3.11 or later for make verify.")
        require(prove_mode in ("", "1"), "Set PROVE to 1 or leave it empty.")
        OUTPUT.mkdir(exist_ok=True)
        with (OUTPUT / "lock").open("a") as lock:
            if not wait_for_lock(lock, stopping, "Waiting for the verification evidence lock.") or stopping():
                print("FAIL Workspace verification interrupted before acquiring the evidence lock.", file=sys.stderr)
                return 1
            return verify_locked(prove_mode, stopping)
    except VerificationError as error:
        print(f"FAIL Workspace verification. {error}", file=sys.stderr)
        return 1
    finally:
        if stamp is not None:
            with suppress(FileNotFoundError):
                stamp.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prove-mode", default="")
    parser.add_argument("--stamp", type=Path)
    args = parser.parse_args()
    stamp = (ROOT / args.stamp).resolve() if args.stamp is not None else None
    if stamp is not None and (stamp.parent != OUTPUT or not re.fullmatch(r"make-\d+", stamp.name)):
        parser.error("Use the make verify target to set the interrupt stamp.")
    sys.exit(main(args.prove_mode, stamp))
