"""Drive the installed openrsi-space CLI the way a solver does and keep the evidence.

`make verify` runs the repository checks, then drives a freshly installed wheel against a loopback
evaluator; PROVE=1 also seeds each fault. Read .agents/skills/verify-openrsi-space/SKILL.md.
"""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / ".verify/evidence.json"
# `remote` operation: the route it reads and what the loopback evaluator serves there.
POLICIES = {
    "funding-policy": ("/public/funding-policy", {"protocol": "catalyst-funding-policy-v1", "providers": []}),
    "build-policy": ("/public/build-policy", {
        "protocol": "catalyst-build-dependency-policy-v1", "version": "verify-1", "digest": "a" * 64,
        "operator_override": False, "enabled_profiles": ["python"],
        "rules": [{"host": "pypi.org", "include_subdomains": False}]}),
    "limits": ("/public/submission-policy", {
        "protocol": "catalyst-submission-policy-v1", "max_expanded_source_bytes": 8 * 1024 * 1024,
        "max_archive_bytes": 4 * 1024 * 1024}),
}
ROUTES = dict(POLICIES.values())
# The tests that hold the evidence export to one read of each run file, the line in the installed
# client/local_evidence.py that validates what was read, and the fault seeded after it: a second
# read of the log, as text in the locale's encoding, whose events replace the validated ones.
EXPORT_TESTS = ("test_carriage_returns_do_not_reopen_the_log",
                "test_non_utf8_locale_exports_the_validated_log_after_replacement")
VALIDATED = b"    _check_calls(data, events, models)\n"
REREAD = VALIDATED + b"""\
    with (record_path.parent / 'usage/events.jsonl').open() as stream:
        events = [_project(event) for event in map(json.loads, stream)
                  if event.get('run_id') == data['run_id'] and event.get('kind') in KINDS]
"""
COMMANDS = []


class Red(Exception):
    """A check failed; the message is its diagnostic."""


def run(*argv, cwd=ROOT, env=None, timeout: int = 600):
    argv = [str(part) for part in argv]
    started = time.monotonic()
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, check=False, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        # A killed command is a failed one: every caller already fails closed on a nonzero exit.
        done = subprocess.CompletedProcess(argv, 124, "", f"{argv[0]} did not finish in {timeout} seconds")
    COMMANDS.append({"argv": argv, "exit": done.returncode, "seconds": round(time.monotonic() - started, 2)})
    return done


def passed(done):
    """Return stdout, or raise Red with the last line the command printed."""
    if done.returncode:
        raise Red((done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}").splitlines()[-1])
    return done.stdout


def expect(condition, message):
    if not condition:
        raise Red(message)


def redact(value, path):
    """`value` with `path` shown as $SCRATCH in every string, before JSON escaping can disguise it."""
    if isinstance(value, str):
        # An OSError message holds repr(filename), which escapes backslashes and newlines in the path.
        return value.replace(path, "$SCRATCH").replace(repr(path)[1:-1], "$SCRATCH")
    if isinstance(value, dict):
        return {redact(key, path): redact(item, path) for key, item in value.items()}
    return [redact(item, path) for item in value] if isinstance(value, (list, tuple)) else value


def git(*args):
    # Without optional locks `git status` reads .git/index but never rewrites it, so the doctor stays read-only.
    return run("git", *args, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})


def doctor():
    """Read-only: is this checkout worth driving? Returns HEAD and git status to compare after the run."""
    head, status = git("rev-parse", "HEAD"), git("status", "--porcelain")
    problems = [message for bad, message in (
        (sys.version_info < (3, 11), "Python 3.11 or newer is required"),
        (shutil.which("uv") is None, "uv is not installed"),
        (status.returncode != 0, "this is not a git checkout"),
        (head.returncode != 0, "HEAD is not a commit"),
        (git("check-ignore", "-q", EVIDENCE).returncode != 0, ".verify/ is not gitignored"),
    ) if bad]
    expect(not problems, "doctor: " + "; ".join(problems))
    uv = passed(run("uv", "--version")).strip()
    print(f"doctor: Python {platform.python_version()}, {uv}, .verify/ ignored, "
          f"checkout {'dirty' if status.stdout else 'clean'}", flush=True)
    return (head.stdout, status.stdout), uv


class Evaluator(BaseHTTPRequestHandler):
    """Loopback evaluator for the public policy routes; a fault sets `answer` for every reply."""

    timeout = 30  # Seconds a request socket may stay silent before its handler gives up.

    def do_GET(self):
        self.server.hits.append({"path": self.path, "authorization": "Authorization" in self.headers})
        status, document = self.server.answer or ((200, ROUTES[self.path]) if self.path in ROUTES else (404, {}))
        body = json.dumps(document).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start(scratch, evidence):
    """Scratch paths, the solver's environment and, last, the loopback evaluator for one run."""
    for folder in ("bin", "home", "tmp", "work"):
        (scratch / folder).mkdir()
    # Docker is the one boundary not crossed: this stand-in answers every call with an image ID.
    docker = scratch / "bin/docker"
    docker.write_text("#!/bin/sh\necho sha256:" + "0" * 64 + "\n")
    docker.chmod(0o755)
    venv, work = scratch / "venv", scratch / "work"
    # No source tree, login or token reaches the installed CLI.
    env = {"PATH": f"{docker.parent}{os.pathsep}{os.environ['PATH']}", "HOME": str(scratch / "home"),
           "TMPDIR": str(scratch / "tmp")}
    # The server comes after everything above that can fail, so a setup failure leaves none behind.
    server = ThreadingHTTPServer(("127.0.0.1", 0), Evaluator)
    try:
        server.hits, server.answer = [], None
        env["OPENRSI_EVALUATOR_URL"] = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
    except BaseException:
        server.server_close()
        raise
    return SimpleNamespace(
        scratch=scratch, evidence=evidence, server=server, venv=venv, python=venv / "bin/python",
        cli=venv / "bin/openrsi-space", work=work, state=work / "state", harness=work / "harness", env=env)


def cli(ctx, *args):
    return passed(run(ctx.cli, "--state", ctx.state, *args, cwd=ctx.work, env=ctx.env))


def repository_checks(ctx):
    done = run(sys.executable, ROOT / "script/check.py")
    (EVIDENCE.parent / "check.log").write_text(done.stdout + done.stderr)
    summary = re.search(r"^Ran (\d+) tests? in .*\n\n(.+)$", done.stderr, re.MULTILINE)
    ctx.evidence["tests"] = {"ran": int(summary[1]), "result": summary[2]} if summary else None
    passed(done)


def install(ctx):
    """Build a wheel from a copy of src/ and install it, with locked dependencies, in a scratch venv."""
    source = ctx.scratch / "source"
    shutil.copytree(ROOT / "src", source / "src",
                    ignore=shutil.ignore_patterns("__pycache__", "*.py[co]", "*.egg-info"))
    shutil.copy2(ROOT / "pyproject.toml", source)
    passed(run("uv", "build", "--wheel", "--out-dir", ctx.scratch / "dist", cwd=source))
    requirements = ctx.scratch / "requirements.txt"
    passed(run("uv", "export", "--locked", "--no-emit-project", "--output-file", requirements))
    passed(run("uv", "venv", "--python", sys.executable, ctx.venv))
    passed(run("uv", "pip", "install", "--python", ctx.python, "-r", requirements,
               *(ctx.scratch / "dist").glob("*.whl")))
    ctx.package = next(ctx.venv.glob("lib/python*/site-packages/openrsi_space"))


def installed_wheel(ctx):
    """The repository's installed-wheel check on this install; check.py already compared file hashes."""
    hashes = ctx.scratch / "no-hashes.json"
    hashes.write_text("{}")
    passed(run(ctx.python, "-I", ROOT / "script/check_installed.py", hashes, cwd=ctx.work, env=ctx.env))


def local_cli(ctx):
    import tomllib  # Python 3.11+; imported here so the doctor can name that requirement on an older Python.
    for stale in (ctx.harness, ctx.state):
        shutil.rmtree(stale, ignore_errors=True)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    expect(cli(ctx, "--version").strip() == f"openrsi-space {version}", "--version does not match pyproject.toml")
    expect("ecdsa.fail" in {problem["id"] for problem in json.loads(cli(ctx, "problem", "list"))},
           "problem list does not show ecdsa.fail")
    expect(json.loads(cli(ctx, "journey", "status", "--json"))["availability"] == "no_records",
           "journey status found records in an empty workspace")
    expect(json.loads(cli(ctx, "journey", "list", "--json"))["harnesses"] == [],
           "journey list found harnesses in an empty workspace")
    expect(not ctx.state.exists(), "a read-only journey command created the state directory")
    created = cli(ctx, "harness", "create", "verify-loop", "--executable", "--output", ctx.harness)
    execution = json.loads((ctx.harness / "harness.json").read_text())["execution"]
    expect(created.strip() == str(ctx.harness) and execution["interface"] == "openrsi-exec-v1"
           and (ctx.harness / execution["dockerfile"]).is_file() and (ctx.harness / "agent.py").is_file(),
           "harness create did not write an executable starter where it said")


def harness_build(ctx):
    built = json.loads(cli(ctx, "harness", "build", ctx.harness))
    record = ctx.state / "builds" / built["id"]
    expect(built["evidence"] == "local-build" and built["harness"]["id"] == "verify-loop"
           and json.loads((record / "build.json").read_text()) == built,
           "harness build did not record the build it printed")
    try:
        with zipfile.ZipFile(record / "source.zip") as archive:
            names = archive.namelist()
            source = {name: archive.read(name) for name in names}
        snapshot = json.loads(source.get("catalyst-snapshot.json", b"null"))
    except (OSError, zipfile.BadZipFile, ValueError) as error:
        raise Red(f"source.zip is not a readable zip archive with a JSON snapshot: {error}") from error
    harness = {path.relative_to(ctx.harness).as_posix(): path.read_bytes()
               for path in ctx.harness.rglob("*") if path.is_file()}
    # The archive is the harness directory, byte for byte, plus the one snapshot object the CLI adds;
    # a name stored twice would hide an entry behind the one that was read.
    expect({"harness.json", "agent.py"} <= harness.keys() and len(names) == len(source)
           and set(source) - set(harness) == {"catalyst-snapshot.json"} and isinstance(snapshot, dict)
           and all(source.get(name) == content for name, content in harness.items()),
           "source.zip does not hold exactly the harness files that were built and one snapshot")


def remote_policies(ctx):
    ctx.server.hits.clear()
    shown = {}
    for operation, (_, document) in POLICIES.items():
        shown[operation] = reply = json.loads(
            cli(ctx, "remote", operation, *([ctx.harness] if operation == "limits" else [])))
        expect(isinstance(reply, dict) and all(reply.get(key) == value for key, value in document.items()),
               f"remote {operation} did not print the served policy")
    limits, files = shown["limits"], sum(path.is_file() for path in ctx.harness.rglob("*"))
    expect(limits.get("within_size_limits") is True and isinstance(limits.get("local_source"), dict)
           and limits["local_source"].get("file_count") == files,
           "remote limits did not measure the local harness")
    expect(ctx.server.hits == [{"path": route, "authorization": False} for route in ROUTES],
           f"public policy commands sent unexpected requests: {ctx.server.hits}")


def openai_oauth(ctx):
    done = run(ctx.python, "-B", "-m", "unittest", "test_openai_oauth",
               cwd=ROOT / "tests", env=ctx.env)
    failed = sorted(set(re.findall(r"^(?:FAIL|ERROR): (\w+)", done.stderr, re.MULTILINE)))
    expect(not failed, "OpenAI OAuth tests failed: " + ", ".join(failed))
    passed(done)


def evidence_export(ctx):
    """The checkout's one-read export tests, run on the installed package instead of src/."""
    done = run(ctx.python, "-B", "-m", "unittest",
               *(f"test_local_evidence.EvidenceExportTests.{test}" for test in EXPORT_TESTS),
               cwd=ROOT / "tests", env=ctx.env)
    failed = sorted(set(re.findall(r"^FAIL: (\w+)", done.stderr, re.MULTILINE)))
    expect(not failed, "evidence export tests failed: " + ", ".join(failed))
    passed(done)


DRIVE = (installed_wheel, local_cli, harness_build, remote_policies, evidence_export, openai_oauth)


def faults(ctx):
    """Each row: name, seed, undo, the drive step that must turn red, and its exact last line."""
    paper = min(ctx.package.glob("problem-set/ecdsa-fail/knowledge-base/bundled/*.pdf"))
    dropped = ctx.scratch / "dropped.pdf"
    manifest = ctx.harness / "harness.json"
    good = manifest.read_text()
    broken = json.loads(good)
    broken["execution"]["entrypoint"] = []
    link = ctx.harness / "escape"
    export = ctx.package / "client/local_evidence.py"
    one_read = export.read_bytes()
    expect(one_read.count(VALIDATED) == 1,
           "client/local_evidence.py must call _check_calls(data, events, models) exactly once to seed the reread")
    reread = one_read.replace(VALIDATED, REREAD)
    oauth = ctx.package / "client/openai_oauth.py"
    validated_nonce = oauth.read_bytes()
    nonce_check = b' or not secrets.compare_digest(claim["nonce"].encode(), nonce.encode())'
    expect(validated_nonce.count(nonce_check) == 1, "OpenAI OAuth sign-in must check the signed nonce exactly once.")
    ignored_nonce = validated_nonce.replace(nonce_check, b"")

    def answer(reply):
        return lambda: setattr(ctx.server, "answer", reply)

    return (
        ("bundled-paper-missing", lambda: paper.rename(dropped), lambda: dropped.rename(paper),
         installed_wheel, "AssertionError: Unexpected paper download"),
        ("remote-policy-bad-status", answer((503, {})), answer(None),
         remote_policies, "openrsi-space: Evaluator returned HTTP 503"),
        ("remote-policy-malformed", answer((200, {"protocol": "unknown"})), answer(None),
         remote_policies, "openrsi-space: Evaluator returned an invalid funding policy."),
        ("harness-execution-rejected", lambda: manifest.write_text(json.dumps(broken)),
         lambda: manifest.write_text(good),
         harness_build, "openrsi-space: entrypoint must be a nonempty command argument list."),
        ("symlink-outside-harness", lambda: link.symlink_to(ctx.scratch / "home"), link.unlink,
         harness_build, "openrsi-space: Package symlinks are unsupported: escape"),
        ("export-rereads-run-files", lambda: export.write_bytes(reread), lambda: export.write_bytes(one_read),
         evidence_export, "evidence export tests failed: " + ", ".join(EXPORT_TESTS)),
        ("openai-oauth-ignores-nonce", lambda: oauth.write_bytes(ignored_nonce), lambda: oauth.write_bytes(validated_nonce),
         openai_oauth, "OpenAI OAuth tests failed: test_rejects_wrong_signed_nonce"),
    )


def prove(ctx):
    """Seed each fault in the scratch install; its step must fail with the exact diagnostic."""
    results = {}
    for name, seed, undo, step, expected in faults(ctx):
        seed()
        try:
            step(ctx)
            diagnostic = "the loop stayed green"
        except Red as red:
            diagnostic = str(red)
        finally:
            undo()
        results[name] = {"turned_red": diagnostic == expected, "diagnostic": diagnostic}
        print(f"prove: {name}: {'turned red' if diagnostic == expected else 'NOT CAUGHT'}: {diagnostic}", flush=True)
    caught = sum(result["turned_red"] for result in results.values())
    print(f"prove: {caught} of {len(results)} faults caught", flush=True)
    return results, caught == len(results)


def verify(ctx, proving):
    for step in (repository_checks, install, *DRIVE):
        print(f"verify: {step.__name__.replace('_', ' ')} ...", flush=True)
        step(ctx)
        ctx.evidence["drive"][step.__name__] = "passed"
    ctx.evidence["loopback"] = list(ctx.server.hits)
    if proving:
        ctx.evidence["faults"], all_caught = prove(ctx)
        expect(all_caught, "a seeded fault did not turn the loop red")
        for step in DRIVE:
            # A fault that outlives its undo would make the reds above mean nothing.
            step(ctx)
        ctx.evidence["drive"]["green_again_after_faults"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--doctor", action="store_true", help="Only check that this checkout is worth driving.")
    parser.add_argument("--prove", action="store_true", help="Also seed each fault; every one must turn the loop red.")
    args = parser.parse_args()
    try:
        before, uv = doctor()
    except (Red, OSError) as red:
        print(f"verify: {red}", file=sys.stderr)
        return 1
    if args.doctor:
        return 0
    evidence = {
        "passed": False, "failure": None, "commit": before[0].strip(),
        "dirty": bool(before[1]), "platform": platform.platform(), "python": platform.python_version(), "uv": uv,
        "docker": "stand-in script; no image was built", "tests": None, "drive": {}, "loopback": [], "faults": {}}
    EVIDENCE.parent.mkdir(exist_ok=True)
    scratch = ctx = None
    try:
        try:
            # Source capture refuses a symlinked ancestor, and macOS keeps TMPDIR behind the /var symlink.
            # Only a run resolves it: the doctor never probes TMPDIR.
            tempfile.tempdir = os.environ["TMPDIR"] = os.path.realpath(tempfile.gettempdir())
            scratch = Path(tempfile.mkdtemp(prefix="openrsi-verify-"))
            ctx = start(scratch, evidence)
            verify(ctx, args.prove)
        finally:
            try:
                if ctx:
                    try:
                        ctx.server.shutdown()
                    finally:
                        ctx.server.server_close()
            finally:  # A server that will not stop must not keep the scratch directory on disk.
                if scratch:
                    shutil.rmtree(scratch, ignore_errors=False)
        evidence["passed"] = True
    except Exception as red:  # Whatever a step raised, evidence.json records it before the exit.
        evidence["failure"] = f"{type(red).__name__}: {red}"
    after = git("rev-parse", "HEAD"), git("status", "--porcelain")
    changed = [what + (" could not be read" if now.returncode else " changed")
               for what, was, now in zip(("HEAD", "git status"), before, after) if now.returncode or was != now.stdout]
    if changed:
        # Joined to an earlier failure, never in place of it: both are why this run cannot be trusted.
        drift = "the checkout is not as the run found it: " + " and ".join(changed)
        evidence.update(passed=False, failure="; ".join(filter(None, (evidence["failure"], drift))))
    evidence["commands"] = COMMANDS
    EVIDENCE.write_text(json.dumps(redact(evidence, str(scratch)) if scratch else evidence, indent=2) + "\n")
    print(f"verify: {'PASSED' if evidence['passed'] else 'FAILED: ' + evidence['failure']}; "
          f"evidence in {EVIDENCE.relative_to(ROOT)}", file=sys.stdout if evidence["passed"] else sys.stderr)
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
