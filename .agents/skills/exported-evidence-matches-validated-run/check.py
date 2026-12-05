#!/usr/bin/env python3
"""Check that exported run evidence matches what validation checked.

Reads four code facts from the client, runs TLC on ExportedEvidenceMatchesValidatedRun.tla for
each configuration, and prints one verdict per configuration.
Exit 0: the rule holds. Exit 1: the rule breaks (see the report), --repro
shows the real bundle exporting files that validation never read, or --prove
finds a result that is not the known one or a seeded break that is not caught.
Exit 2: setup error, a covered file that differs from its pinned SHA-256, code
the script does not recognize, a fixture that no longer drives the code, a TLC
run with no clear result, or a model that cannot reach the states its rule is about.
"""
import argparse
import ast
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Callable, NamedTuple
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = HERE / "ExportedEvidenceMatchesValidatedRun.tla"
REPO = HERE.parents[2]
# --repro and --prove import the client from this checkout and must write nothing to it.
sys.path.insert(0, str(REPO / "src"))
sys.dont_write_bytecode = True
# Each covered file is pinned by the SHA-256 of its bytes, not by a commit, so
# the pins still match after a squash merge or a rebase.
EVIDENCE = "src/openrsi_space/client/local_evidence.py"
CHECK = "src/openrsi_space/client/local_check.py"
COVERED_FILES = {
    EVIDENCE: "df957fd14336059a7d6d9f2fe6a395dfd9e497bf9d2087de54df138066bb25a1",
    CHECK: "087372cc26640c40082f797a97d98ecdaa2d6d6d7e1d7b730be9842cabc9bdb9",
}
# The one TLC release this check runs on: tla2tools.jar v1.7.4, pinned by its SHA-256.
TLA2TOOLS_VERSION = "1.7.4"
TLA2TOOLS_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
JAR_READ_LIMIT = 16 * 1024**2  # the pinned jar is 2.2 MB
DEFAULT_JAR = Path.home() / f".local/share/tlaplus/tla2tools-{TLA2TOOLS_VERSION}.jar"
HOMEBREW_JAVA = Path("/opt/homebrew/opt/openjdk/bin/java")
JAR = "tla2tools.jar"  # the verified copy's name in the private folder
# All that Java inherits: no JAVA_TOOL_OPTIONS, _JAVA_OPTIONS or JDK_JAVA_OPTIONS to add flags or agents,
# no HOME, no temp folder (tlc names its own), no secrets.
JAVA_ENV = {name: value for name, value in os.environ.items()
            if name in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL", "LC_CTYPE")}
JAVA_VERSION_SECONDS, TLC_SECONDS = 30, 120  # a TLC run here takes about a second

BOUNDS = {"Generations": 2}
RULE = "ExportMatchesCheckedFiles"
ALL_PATHS = ("default", "binary", "separate")


class Config(NamedTuple):
    name: str
    meaning: str
    overrides: dict     # code facts this configuration sets instead of reading
    environment: dict
    holds: bool         # the rule's known verdict for the pinned files


def environment(writer, leaves_folder, paths=ALL_PATHS):
    return {"Paths": paths, "WriterMayReplace": writer, "ExportLeavesFolder": leaves_folder}


CONCURRENT = Config("concurrent-update", "Another process may replace the record or transcript during export.",
                    {}, environment(True, False), False)
LINKED = Config("linked-record", "Nothing changes the run files, but record.json is a link to, or names, "
                "a record in another folder.", {}, environment(False, True), False)
DEFAULT = Config("default-path", "Another process may replace the files, and the run takes the default path: "
                 "a UTF-8 transcript beside the record.", {}, environment(True, False, ("default",)), True)
UNCHANGED_FOLDER = Config("unchanged-folder", "The run files stay unchanged during export and sit in one folder.",
                          {}, environment(False, False), True)
FIX = Config("fix", "The proposed fix exports the record and transcript that validation read, on every path. "
             "Another process may still replace the files, and the record may still be a link.",
             {"BinaryFallbackRereadsTranscript": False, "SeparateExportRereadsRecord": False,
              "SeparateExportRereadsTranscript": False}, environment(True, True), True)
CONFIGS = [CONCURRENT, LINKED, DEFAULT, UNCHANGED_FOLDER, FIX]

# Code shapes, written as ast.unparse prints them.
READ_RECORD = "path, record, metadata = _record(path, with_metadata=True)"
BINARY_OPEN = "(path.parent / 'usage/events.jsonl').open('rb')"
RUN_FILTER = "event.get('run_id') != run_id or event.get('kind') not in KINDS"
VALIDATE_CALLS = "calls = validate_exchanges(events, models)"
COUNT_GUARD = "len(calls) != data['usage']['model_requests']"
CHECK_RECORDED = "return _check_calls(data, recorded_events(path, data['run_id']), models)"
REREAD_OPEN = "(path.parent / 'usage/events.jsonl').open()"
ONCE_OPEN = "(record_path.parent / 'usage/events.jsonl').open()"
DEFAULT_CHECK = "_check_calls(data, events, models)"
BINARY_CHECK = "check_recorded_calls(record_path, data, models)"
BINARY_FALLBACK = [BINARY_CHECK, "events, export_size = _read_export_events(record_path, run_id)",
                   "validate_exchanges(events, models)", "return (events, export_size)"]
BUNDLE_START = ["record_path, record, check = _check_record_metadata(Path(path), body)", "data = record['data']"]
SEPARATE_CHECK = "check_recorded_calls(record_path, data, check['models'])"
SEPARATE_EXPORT = [SEPARATE_CHECK, "export_path, record = _record(record_path)",
                   "events, size = _read_export_events(export_path, check['run_id'])"]
ONE_PASS = ["events, size = _read_and_validate_once(record_path, data, check['models'])"]
SEPARATE_SHAPE_CHECK = ["validate_exchanges(events, check['models'])"]
ATTACH = ["document = bundle(local_check.get('local_run_path') or local_check['record_path'], body)",
          "raw_document = canonical(document)", "expected = hashlib.sha256(raw_document).hexdigest()"]


class OutOfSync(Exception):
    pass


# What a failed setup or run raises: no client package, no temp folder, no Java, a TLC run that hangs
# or has no clear result, a fixture the code no longer accepts. Each ends the run with ERROR and exit 2,
# never exit 1.
SETUP_ERRORS = (RuntimeError, OSError, ImportError)


def to_stderr(message):
    sys.stdout.flush()  # keep the message after the report lines when both streams share a pipe
    print(message, file=sys.stderr)


def fail(message):
    to_stderr(message)
    sys.exit(2)


def require(condition, what):
    if not condition:
        raise OutOfSync(what)


def module_functions(path, *names):
    """The named top-level functions of the file, from one parse of it."""
    found = {node.name: node for node in ast.parse(path.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef)}
    for name in names:
        require(name in found, f"{path.name}: {name} not found")
    return [found[name] for name in names]


def called(node):
    """Name of each function or method called inside node, once per call."""
    return [n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
            for n in ast.walk(node) if isinstance(n, ast.Call)]


def statements(body):
    return [ast.unparse(s) for s in body]


def opened(node):
    """What each `with` block inside node opens, every item of a multi-item `with` included."""
    return [ast.unparse(item.context_expr) for n in ast.walk(node) if isinstance(n, ast.With) for item in n.items]


def tests(node):
    return [ast.unparse(n.test) for n in ast.walk(node) if isinstance(n, ast.If)]


def assigned(node, name):
    """How many times node assigns the variable `name`."""
    return sum(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store) for n in ast.walk(node))


def branches(function, test):
    """Each `if test:` among the function's own statements."""
    return [n for n in function.body if isinstance(n, ast.If) and ast.unparse(n.test) == test]


def validation_compares_count(path):
    """local_check.py: validation reads record.json once, then one count check
    runs on every path. Returns whether that check compares the request count."""
    check_record_metadata, recorded_events, check_calls, check_recorded_calls = module_functions(
        path, "_check_record_metadata", "recorded_events", "_check_calls", "check_recorded_calls")
    metadata_steps = statements(check_record_metadata.body)
    require(READ_RECORD in metadata_steps and called(check_record_metadata).count("_record") == 1
            and metadata_steps[-1] == "return (path, record, check)",
            "_check_record_metadata no longer reads record.json once and returns that record and its path")
    require(opened(recorded_events) == [BINARY_OPEN] and RUN_FILTER in tests(recorded_events),
            "recorded_events no longer reads this run's events from usage/events.jsonl beside the record")
    check_steps = statements(check_calls.body)
    require(check_steps[0] == VALIDATE_CALLS and check_steps[-1] == "return calls",
            "_check_calls no longer validates the exchanges it is given and returns them")
    require(statements(check_recorded_calls.body)[-1] == CHECK_RECORDED,
            "check_recorded_calls no longer runs _check_calls on the events recorded_events read")
    count_guards = [n for n in branches(check_calls, COUNT_GUARD)
                    if len(n.body) == 1 and isinstance(n.body[0], ast.Raise)]
    count_reads = [n for n in ast.walk(check_calls) if isinstance(n, ast.Call) and ast.unparse(n) == "len(calls)"]
    if count_guards and len(count_reads) == 1:
        return True
    require(not count_reads, "_check_calls compares the exchanges in a shape the model does not know")
    return False


def require_export_shape(path):
    """local_evidence.py: every path through bundle has the one shape the model
    knows, today's code, in which the binary fallback and the separate export reread."""
    read_export_events, read_once, bundle, attach = module_functions(
        path, "_read_export_events", "_read_and_validate_once", "bundle", "attach")

    # The default path and the binary fallback.
    require(opened(read_export_events) == [REREAD_OPEN] and RUN_FILTER in tests(read_export_events)
            and statements(read_export_events.body)[-1] == "return (events, size)",
            "_read_export_events no longer reads this run's events from usage/events.jsonl beside the path it is given")
    once_steps, once_calls = statements(read_once.body), called(read_once)
    require(opened(read_once) == [ONCE_OPEN] and RUN_FILTER in tests(read_once),
            "_read_and_validate_once no longer reads this run's events from usage/events.jsonl once")
    fallback = branches(read_once, "binary_readiness")
    require(len(fallback) == 1 and statements(fallback[0].body) == BINARY_FALLBACK and not fallback[0].orelse
            and once_calls.count("check_recorded_calls") == 2 and once_calls.count("_read_export_events") == 1,
            "the binary fallback in _read_and_validate_once has a shape the model does not know")
    # The function must end: the fallback, the count check, the export error, the return.
    require(len(once_steps) >= 4 and read_once.body[-4] is fallback[0] and once_steps[-3] == DEFAULT_CHECK
            and once_steps[-1] == "return (events, export_size)"
            and once_calls.count("_check_calls") == 1 and assigned(read_once, "events") == 2,
            "the default path in _read_and_validate_once no longer checks and returns the events it read")

    # bundle: validation first, then the separate export or the one pass above.
    bundle_steps, bundle_calls = statements(bundle.body), called(bundle)
    require(bundle_steps[:2] == BUNDLE_START and bundle_calls.count("_check_record_metadata") == 1,
            "bundle no longer starts by checking the record with _check_record_metadata")
    separate = branches(bundle, "separate_export")
    require(len(separate) == 2 and statements(separate[0].body) == SEPARATE_EXPORT
            and statements(separate[0].orelse) == ONE_PASS
            and statements(separate[1].body) == SEPARATE_SHAPE_CHECK and not separate[1].orelse
            and assigned(bundle, "record") == 2 and assigned(bundle, "events") == 2
            and all(bundle_calls.count(name) == 1
                    for name in ("_record", "_read_export_events", "check_recorded_calls")),
            "the separate export in bundle has a shape the model does not know")
    documents = [n.value for n in bundle.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "document"]
    require(len(documents) == 1 and assigned(bundle, "document") == 1 and isinstance(documents[0], ast.Dict)
            and all(isinstance(key, ast.Constant) for key in documents[0].keys),  # a ** entry has no key
            "bundle no longer builds one document dict from literal keys")
    fields = {key.value: ast.unparse(value) for key, value in zip(documents[0].keys, documents[0].values)}
    require(fields.get("runtime_revision", "").startswith("record['data']")
            and fields.get("run_id") == "check['run_id']" and fields.get("models") == "check['models']"
            and fields.get("events") == "[]" and "document['events'] = events" in bundle_steps
            and bundle_steps[-1] == "return document",
            "bundle's document takes its record, run bindings or events from a source the model does not know")
    # No path compares the request count after a reread: the Upload step in the model has no such check.
    require(not any("model_requests" in ast.unparse(node) or "_check_calls" in called(node)
                    for node in (bundle, read_export_events, fallback[0])),
            "the export now compares a request count; teach read_facts and the model's Upload step that shape")
    attach_steps = [step for step in statements(attach.body) if step in ATTACH]
    require(attach_steps == ATTACH and assigned(attach, "document") == 1
            and any(keyword.arg == "document" and ast.unparse(keyword.value) == "document"
                    for n in ast.walk(attach) if isinstance(n, ast.Call) for keyword in n.keywords),
            "attach no longer uploads the document bundle returns under its SHA-256")


def read_facts(root):
    """Each switch the model uses, read from one recognized shape in the code.
    Any other shape is OUT OF SYNC, never a silent TRUE or FALSE."""
    compares = validation_compares_count(root / CHECK)
    require_export_shape(root / EVIDENCE)
    # The rereads have one known shape each, matched above: today's code.
    return {
        "CheckComparesCount": compares,
        "BinaryFallbackRereadsTranscript": True,
        "SeparateExportRereadsRecord": True,
        "SeparateExportRereadsTranscript": True,
    }


def path_report(facts):
    """What each path through bundle exports, in plain words, from the facts."""
    again = "it does not compare the request count again"
    binary = ("opens usage/events.jsonl again after validation; " + again
              if facts["BinaryFallbackRereadsTranscript"] else "exports the events validation read")
    reread = [name for name, fact in (("record.json", "SeparateExportRereadsRecord"),
                                      ("usage/events.jsonl", "SeparateExportRereadsTranscript")) if facts[fact]]
    separate = (f"opens {' and '.join(reread)} again after validation; " + again
                if reread else "exports the record and events validation read")
    return ("Paths through bundle:\n"
            "  default (a UTF-8 transcript beside the record): exports the record and events validation read.\n"
            f"  binary fallback (a non-UTF-8 locale, a bare carriage return, or a 192 MiB line): {binary}.\n"
            f"  separate export (record.json is a link into another folder, or names another record): {separate}.")


def drift(root):
    """One line per covered file whose bytes differ from its pin, or an empty string."""
    lines = []
    for name, pinned in COVERED_FILES.items():
        try:
            found = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError as error:
            found = f"unreadable ({error})"
        if found != pinned:
            lines.append(f"  {name}: pinned {pinned}, found {found}")
    return "\n".join(lines)


def tla_value(value):
    if isinstance(value, tuple):
        return "{" + ", ".join(f'"{item}"' for item in value) + "}"
    return "TRUE" if value is True else "FALSE" if value is False else str(value)


def show(facts):
    return ", ".join(f"{k}={tla_value(v)}" for k, v in facts.items())


def cfg_text(constants, invariant):
    lines = ["SPECIFICATION Spec", "CONSTANTS"]
    lines += [f"    {k} = {tla_value(v)}" for k, v in constants.items()]
    lines += ["INVARIANTS", "    TypeOK", f"    {invariant}", "CHECK_DEADLOCK FALSE", ""]
    return "\n".join(lines)


def write_new(path, text):
    """Write text to a new file at path. A link or an old file there is removed first, never written through."""
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666), "w", encoding="utf-8") as stream:
        stream.write(text)


def tlc(java, private, work, name, constants, invariant):
    """(broken, metrics): whether TLC found the invariant broken. Anything unclear is an error.
    TLC reads and writes only in `private`, which `tools` filled, so nothing in `work` (--out) can stand in
    for a standard module or be written through. `work` gets a copy of the config, and the log."""
    config, log = cfg_text(constants, invariant), work / f"{name}.out"
    (private / f"{name}.cfg").write_text(config, encoding="utf-8")
    write_new(work / f"{name}.cfg", config)
    # TLC's arguments are relative to cwd=private. Its home and temp folder are the ones `tools` made there:
    # the home's esc.txt keeps TLC from reporting this run to tlapl.us, and the standard modules TLC copies
    # out of the jar land in the private temp folder, not the shared one.
    # errors="replace": output that is not UTF-8 must still reach the log.
    tmp = str(private / "tmp")
    try:
        result = subprocess.run(
            [java, "-XX:+UseParallelGC", f"-Duser.home={private / 'home'}", f"-Djava.io.tmpdir={tmp}",
             "-jar", JAR, "-workers", "1", "-metadir", f"meta/{name}", "-config", f"{name}.cfg", SPEC.name],
            cwd=private, env={**JAVA_ENV, "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp},
            timeout=TLC_SECONDS, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as error:
        # What TLC printed before the limit: bytes on POSIX even in text mode, str on Windows, None if nothing.
        write_new(log, "".join(part.decode("utf-8", "replace") if isinstance(part, bytes) else part or ""
                               for part in (error.stdout, error.stderr)))
        raise RuntimeError(f"TLC ran longer than {TLC_SECONDS} seconds; see {log}") from error
    write_new(log, result.stdout + result.stderr)
    broken = re.findall(r"Invariant (\w+) is violated", result.stdout)
    if "TypeOK" in broken:
        raise RuntimeError(f"TypeOK broke, so the model itself is wrong; see {log}")
    found = re.search(r"([\d,]+) distinct states found", result.stdout)
    metrics = f"{found.group(1) if found else '?'} distinct states"
    if result.returncode == 12 and broken == [invariant]:
        states = len(re.findall(r"^State \d+:", result.stdout, re.M))
        return True, f"{metrics}, trace of {states} states"
    depth = re.search(r"depth of the complete state graph search is (\d+)", result.stdout)
    if result.returncode == 0 and not broken and "Model checking completed. No error has been found." in result.stdout:
        return False, f"{metrics}, depth {depth.group(1) if depth else '?'}"
    raise RuntimeError(f"TLC exited {result.returncode} without a clear result; see {log}")


def tools(private):
    """A JDK's java, once the folder `private` holds what TLC runs from: the pinned tla2tools.jar, the model,
    and a home and a temp folder for TLC.
    Java runs the bytes that were hashed, so the jar cannot change between the hash and the
    launch, and from a folder with no CommunityModules.jar, which the jar's manifest would load."""
    java_home = os.environ.get("JAVA_HOME")
    java = (Path(java_home) / "bin/java" if java_home
            else HOMEBREW_JAVA if HOMEBREW_JAVA.is_file() else shutil.which("java"))
    jar = Path(os.environ.get("TLA2TOOLS_JAR") or DEFAULT_JAR)
    if not java:
        fail("No java found. Install a JDK and set JAVA_HOME to it (not to the macOS /usr/bin/java stub).")
    if not jar.is_file():
        fail(f"No tla2tools.jar at {jar}. Download v{TLA2TOOLS_VERSION} from "
             f"https://github.com/tlaplus/tlaplus/releases/download/v{TLA2TOOLS_VERSION}/tla2tools.jar "
             f"to {DEFAULT_JAR}, or set TLA2TOOLS_JAR to your copy.")
    # Absolute: TLC runs in another folder. Not resolved: a launcher found through a link runs under its own name.
    java = os.path.abspath(java)
    try:
        if subprocess.run([java, "-version"], capture_output=True, env=JAVA_ENV,
                          timeout=JAVA_VERSION_SECONDS).returncode != 0:
            fail(f"{java} does not run; install a JDK and set JAVA_HOME.")
        # O_NONBLOCK: a FIFO put in the jar's place must fail the regular-file test, not wait for a writer.
        # Neither flag exists on every platform: Windows has no O_NONBLOCK, POSIX no O_BINARY.
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(jar, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                fail(f"{jar} is not a regular file.")
            contents = stream.read(JAR_READ_LIMIT + 1)
        if len(contents) > JAR_READ_LIMIT:
            fail(f"{jar} is larger than {JAR_READ_LIMIT} bytes, so it is not tla2tools v{TLA2TOOLS_VERSION}.")
        digest = hashlib.sha256(contents).hexdigest()
        if digest != TLA2TOOLS_SHA256:
            fail(f"{jar} has sha256 {digest}; this check is pinned to tla2tools v{TLA2TOOLS_VERSION} "
                 f"({TLA2TOOLS_SHA256}).")
        (private / JAR).write_bytes(contents)
        shutil.copy(SPEC, private / SPEC.name)
        # tla2tools 1.7.4 reports a run unless ~/.tlaplus/esc.txt is absent or says NO_STATISTICS. Setting
        # -Dutil.ExecutionStatisticsCollector.id, to any value, turns the report on.
        for folder in ("tmp", "home", "home/.tlaplus"):
            (private / folder).mkdir(mode=0o700)
        (private / "home/.tlaplus/esc.txt").write_text("NO_STATISTICS\n", encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired) as error:
        fail(f"Cannot run Java, read the jar, or copy the jar and the model: {error}")
    return java


def model_constants(facts, config):
    return {**BOUNDS, **facts, **config.overrides, **config.environment}


def reachability_checks(constants):
    """The cases a run must be able to reach for a pass to mean anything, each
    under the model invariant that TLC must find broken to show it is reached."""
    cases = {f"ReachNo{path.capitalize()}Upload": f"an upload on the {path} path" for path in constants["Paths"]}
    if constants["CheckComparesCount"]:  # code that never compares the count has no such refusal to reach
        cases["ReachNoMismatchRejected"] = "a refusal of a folder whose transcript does not match its request count"
    if constants["WriterMayReplace"]:
        cases["ReachNoUploadAfterReplace"] = "an upload after another process replaced a file validation had read"
    return cases


def rule_breaks(name, constants, java, private, work, name_trace=True):
    """Whether TLC finds the rule broken, with that verdict printed. name_trace: print
    the trace file's path, which only helps when the caller keeps `work`."""
    run = f"{name}-{RULE}"
    broken, metrics = tlc(java, private, work, run, constants, RULE)
    print(f"  Export differs from validation ({metrics})." + (f" Trace file: {work / run}.out" if name_trace else "")
          if broken else f"  Export matches validation ({metrics}).")
    return broken


def run_config(name, constants, java, private, work, name_trace=True):
    """Whether the rule breaks, or None if the model cannot reach a required case.
    A run where the rule holds also runs the reachability checks; a broken rule
    already has its trace."""
    if rule_breaks(name, constants, java, private, work, name_trace):
        return True
    cases = reachability_checks(constants)
    for invariant, case in cases.items():
        if not tlc(java, private, work, f"{name}-{invariant}", constants, invariant)[0]:
            print(f"  UNREACHABLE: The model cannot reach {case} ({invariant} holds).")
            return None
    print("  The model reaches every required case: " + "; ".join(cases.values()) + ".")
    return False


RUN_ID = "repro-run"


def fixture():
    """(body, put): a submit request, and put(folder, record, transcript), which
    writes that generation of record.json and of usage/events.jsonl for the
    request's run. None leaves a file as it is."""
    from openrsi_space.common import write_json
    from openrsi_space.compatibility import PROBLEM_DIGEST_LABEL
    from openrsi_space.contracts.harness import INTERFACE
    from openrsi_space.contracts.results import digest

    source, pair = "a" * 64, {"provider": "openai", "model": "gpt-5.6-sol"}
    body = {"source": {"digest": source}, "problem_set": [{"id": "repro-problem"}],
            "evaluation": {"model": {"provider": "openai", "name": "gpt-5.6-sol"}, "max_model_credits": 1}}

    def record(gen):
        return {"labels": {"evidence": "local-development", PROBLEM_DIGEST_LABEL: digest(body["problem_set"])},
                "data": {"run_id": RUN_ID, "status": "completed", "problem": {"id": "repro-problem"},
                         "agent": {"package": {"name": INTERFACE, "version": source}},
                         "model": {"provider": "openai", "request_model": "gpt-5.6-sol"},
                         "configuration": {"resolved": {"limits": {"max_usd": 50}},
                                           "repository": {"commit": str(gen) * 40},
                                           "sources": {"agent": {"document": {
                                               "execution": {"interface": "dungeness-command-v1"}}}}},
                         "execution": {"stats": {"n_completed_trials": 1}},
                         "usage": {"model_requests": gen, "model_accounting_state": "settled"}}}

    def transcript(gen):
        events = []
        for n in range(1, gen + 1):
            base = {"run_id": RUN_ID, "request_id": f"req-{n}"}
            events += [{**base, "kind": "model.request", "sequence": 3 * n - 2,
                        "data": {**pair, "request": {"messages": [{"role": "user", "content": f"call {n}"}]}}},
                       {**base, "kind": "model.response", "sequence": 3 * n - 1,
                        "data": {**pair, "status": 200, "response": {"content": f"reply {n}"}}},
                       {**base, "kind": "model.accounting", "sequence": 3 * n,
                        "data": {**pair, "status": "success", "accounting_method": "gateway",
                                 "total_tokens": 12, "normalized_usd": 0.01}}]
        return "".join(json.dumps(e) + "\n" for e in events)

    def put(folder, record_gen, transcript_gen):
        if record_gen:
            write_json(folder / "record.json", record(record_gen))
        if transcript_gen:
            temporary = folder / "usage/.events.jsonl.tmp"
            temporary.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(transcript(transcript_gen), encoding="utf-8")
            temporary.replace(folder / "usage/events.jsonl")

    return body, put


# Run folder layouts. Each returns (what to hand bundle, the folder a writer replaces files in).

def one_folder(root, put, record_gen=1, transcript_gen=1):
    """record.json and usage/events.jsonl in one plain folder."""
    put(root, record_gen, transcript_gen)
    return root, root


def linked_folder(root, put, record_gen=1, transcript_gen=1):
    """alias/record.json and alias/usage are links into real/, so both folders
    name the same two files. The link sends bundle down the separate export."""
    real, alias = root / "real", root / "alias"
    put(real, record_gen, transcript_gen)
    alias.mkdir()
    (alias / "record.json").symlink_to(real / "record.json")
    (alias / "usage").symlink_to(real / "usage")
    return alias, real


def linked_record_own_transcript(root, put):
    """alias/record.json is a link to real/record.json (1 request). Each folder
    has its own transcript: 1 exchange beside the link, 2 beside its target."""
    real, alias = root / "real", root / "alias"
    put(real, 1, 2)
    put(alias, None, 1)
    (alias / "record.json").symlink_to(real / "record.json")
    return alias, alias


def record_names_another(root, put):
    """run.json names named/record.json (generation 1, which passes validation).
    That record itself names newer/record.json (generation 2)."""
    named, newer = root / "named", root / "newer"
    put(named, 1, 1)
    put(newer, 2, 2)
    wrapper = {"id": RUN_ID, "status": "completed", "record_path": str(newer / "record.json")}
    record = json.loads((named / "record.json").read_text(encoding="utf-8"))
    (named / "record.json").write_text(json.dumps({**record, **wrapper}), encoding="utf-8")
    (root / "run.json").write_text(json.dumps({**wrapper, "record_path": str(named / "record.json")}),
                                   encoding="utf-8")
    return root / "run.json", named


class Case(NamedTuple):
    name: str
    path: str         # the path bundle must take, one of ALL_PATHS
    layout: Callable
    replace: tuple    # generations put in place of (record.json, usage/events.jsonl) right after validation
    differs: bool     # the known result for the pinned files


CASES = [
    Case("Default path. Both files replaced right after the count check.", "default", one_folder, (2, 2), False),
    Case("Binary fallback (non-UTF-8 locale). Transcript replaced after validation.",
         "binary", one_folder, (None, 2), True),
    Case("Separate export (record.json is a link). Both files replaced after validation.",
         "separate", linked_folder, (2, 2), True),
    Case("Separate export (record.json links into another folder). Nothing replaced.",
         "separate", linked_record_own_transcript, (None, None), True),
    Case("Separate export (record.json names another record). Nothing replaced.",
         "separate", record_names_another, (None, None), True),
]


def locale_for(path):
    """On the binary path, open text files as Latin-1, as a locale that is not
    UTF-8 does (Windows without UTF-8 mode, for one). The repository's own
    tests stand in for such a locale the same way. Other paths open as usual."""
    if path != "binary":
        return contextlib.nullcontext()
    real = Path.open

    def open_latin1(file, mode="r", *args, **kwargs):
        if "b" not in mode:
            kwargs["encoding"] = kwargs.get("encoding") or "latin-1"
        return real(file, mode, *args, **kwargs)

    return mock.patch.object(Path, "open", open_latin1)


def exchanges(document):
    return len({e["request_id"] for e in document["events"] if e["kind"] != "evaluation.completed"})


def exported_from(document):
    """(exchanges, runtime revision) of a document bundle returned."""
    return exchanges(document), document["runtime_revision"]


def count(number, word):
    return f"{number} {word}{'' if number == 1 else 's'}"


def repro():
    """Run the real bundle on a temp run folder for each case, and put the
    replacement files in place right after the request count check passes.
    Returns, per case, whether bundle exported a record or transcript that
    validation did not read. A case that replaces files first runs untouched,
    and must then export generation 1."""
    from openrsi_space.client import local_evidence

    body, put = fixture()
    results = []
    print("[repro] Run the real bundle and compare what it exports with what validation read.")
    for number, case in enumerate(CASES, 1):
        with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-") as temporary, \
                locale_for(case.path):
            target, folder = case.layout(Path(temporary).resolve(), put)
            validated = []

            def watch(name, data_at):
                """Wrap one count check: note what it validated, then let the writer in."""
                real = getattr(local_evidence, name)

                def check_then_replace(*args):
                    calls, data = real(*args), args[data_at]
                    validated.append((name, data["usage"]["model_requests"], len(calls),
                                      data["configuration"]["repository"]["commit"]))
                    put(folder, *case.replace)
                    return calls

                return mock.patch.object(local_evidence, name, check_then_replace)

            mismatch = f"{case.name} The fixture in check.py no longer matches the code: bundle "
            try:  # reading the documents stays in here: a document without these fields is a stale fixture too
                untouched = exported_from(local_evidence.bundle(target, body)) if any(case.replace) else None
                refused = None
                with watch("_check_calls", 0), watch("check_recorded_calls", 1), mock.patch.object(
                        local_evidence, "_read_and_validate_once",
                        wraps=local_evidence._read_and_validate_once) as one_pass:
                    try:
                        document = local_evidence.bundle(target, body)
                    except ValueError as error:  # how bundle refuses a run
                        if not validated:
                            raise
                        refused = error
                exported = None if refused is not None else exported_from(document)
            except Exception as error:
                raise RuntimeError(f"{mismatch}stopped with {type(error).__name__}: {error}.") from error
        if untouched is not None and untouched != (1, "1" * 40):
            raise RuntimeError(f"{mismatch}did not export generation 1 from an untouched folder.")
        took = ["default" if name == "_check_calls" else "binary" if one_pass.called else "separate"
                for name, *_ in validated]
        if took != [case.path]:
            raise RuntimeError(f"{mismatch}validated on {took or 'no path'}, not once on the {case.path} path.")
        _, requests, checked, revision = validated[0]
        print(f"  {number}. {case.name}")
        print(f"     Validation read: {count(requests, 'request')}, {count(checked, 'exchange')}, "
              f"runtime revision {revision[:7]}.")
        if refused is not None:
            print(f"     Export refused: {refused}")
            results.append(False)
            continue
        results.append(exported != (checked, revision))
        print(f"     Export holds:    {count(exported[0], 'exchange')}, runtime revision {exported[1][:7]}. "
              f"{'DIFFERS from' if results[-1] else 'Matches'} what validation read.")
    differ = [str(number) for number, differs in enumerate(results, 1) if differs]
    print(f"REPRODUCED: In case{'s' if len(differ) != 1 else ''} {', '.join(differ)} the export holds a record or "
          "transcript that validation did not read." if differ
          else "NOT REPRODUCED: Every export matches what validation read, or was refused.")
    return results


class Seed(NamedTuple):
    name: str         # the readiness step removed from the copy
    file: str
    function: str
    inside: str       # test of the `if` that holds the step, or "" for the function's own statements
    statement: str    # first line of the step, as ast.unparse prints it
    path: str         # the path that then exports a still folder with a mismatched count
    layout: Callable


SEEDS = [
    Seed("the request count comparison in _check_calls", CHECK, "_check_calls", "",
         f"if {COUNT_GUARD}:", "default", one_folder),
    Seed("the default path's count check", EVIDENCE, "_read_and_validate_once", "",
         DEFAULT_CHECK, "default", one_folder),
    Seed("the binary fallback's readiness check", EVIDENCE, "_read_and_validate_once", "binary_readiness",
         BINARY_CHECK, "binary", one_folder),
    Seed("the separate export's readiness check", EVIDENCE, "bundle", "separate_export",
         SEPARATE_CHECK, "separate", linked_folder),
]


def seed_break(root, scratch, seed):
    """Copy the covered files and delete one readiness step from the copy,
    which is still runnable Python."""
    for name in COVERED_FILES:
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, scratch / name)  # not copy: a read-only checkout must leave a writable copy
    function, = module_functions(scratch / seed.file, seed.function)
    blocks = [n.body for n in branches(function, seed.inside)] if seed.inside else [function.body]
    found = [n for block in blocks for n in block if ast.unparse(n).splitlines()[0] == seed.statement]
    require(len(found) == 1, f"the seed needs one `{seed.statement}` in {seed.function}; "
                             "see 'Update the check when the code changes' in SKILL.md")
    lines = (scratch / seed.file).read_text(encoding="utf-8").splitlines(keepends=True)
    del lines[found[0].lineno - 1:found[0].end_lineno]
    (scratch / seed.file).write_text("".join(lines), encoding="utf-8")


def load_seeded(scratch):
    """The scratch copy's local_evidence, calling the scratch copy's local_check.
    Both load under the client package's name so their imports resolve as the real modules' do."""
    def load(name):
        spec = importlib.util.spec_from_file_location(f"openrsi_space.client.seeded_{Path(name).stem}", scratch / name)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    check, evidence = load(CHECK), load(EVIDENCE)
    for name in ("_check_calls", "_check_record_metadata", "_check_usage", "_record", "check_recorded_calls"):
        require(hasattr(check, name), f"{Path(CHECK).name}: {name} not found")
        setattr(evidence, name, getattr(check, name))
    return evidence


def seeded_replay(scratch, seed):
    """Run real Python on the folder a seeded break lets through: a still
    folder that an interrupted writer left with record.json generation 1
    (model_requests 1) and usage/events.jsonl generation 2 (2 exchanges), on
    the seed's path. True when the real bundle refuses it and the scratch
    copy's bundle exports it."""
    from openrsi_space.client import local_evidence

    seeded = load_seeded(scratch)
    body, put = fixture()
    stale = "The fixture in check.py no longer matches the code"

    def exported(bundle, who):
        """How many exchanges bundle exports, or None when it refuses the folder."""
        try:
            return exchanges(bundle(target, body))
        except ValueError as error:  # how bundle refuses a run
            print(f"  {who + ':':<12} bundle refused: {error}")
        except Exception as error:
            raise RuntimeError(f"{stale}: on the {seed.path} path the {who} bundle stopped with "
                               f"{type(error).__name__}: {error}.") from error

    with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-") as temporary, \
            locale_for(seed.path):
        target, _ = seed.layout(Path(temporary).resolve(), put, 1, 2)
        if exported(local_evidence.bundle, "real code") is not None:
            raise RuntimeError("The real bundle exported a folder whose transcript does not match its request "
                               f"count, so the seeded replay shows nothing. {stale}.")
        found = exported(seeded.bundle, "seeded copy")
    if found is None:
        return False
    print(f"  seeded copy: bundle exported {count(found, 'exchange')} for a record.json with model_requests 1")
    return found != 1


def prove(facts, java, private, work, kept):
    """0 when the real code gives every known verdict and every seeded break
    is caught twice, 1 when one is not, 2 when a baseline run is UNREACHABLE. Caught twice: check.py
    reads changed facts that break the unchanged-folder run in TLC (or refuses
    the copy as OUT OF SYNC), and real Python exports the mismatched folder.
    The seeded copies are Python this run executes, so they live in `private`, never in `work` (--out).
    kept: `work` outlives a pass, so the traces of the known breaks can be named."""
    print("\n[prove] Check that the current code gives the expected result in every case.")
    baseline = True
    for config in CONFIGS:
        print(f"[{config.name}] {config.meaning}")
        # A break that is not the known verdict fails the run, which keeps its trace.
        broken = run_config(f"prove-{config.name}", model_constants(facts, config), java, private, work,
                            name_trace=kept or config.holds)
        if broken is None:
            return 2
        baseline &= broken != config.holds
    print()
    baseline &= repro() == [case.differs for case in CASES]
    caught = []
    for number, seed in enumerate(SEEDS, 1):
        print(f"\n[prove] Seeded break {number} of {len(SEEDS)}: remove {seed.name} in a copy. "
              f"Try to export an unchanged run folder on the {seed.path} path.")
        scratch = private / f"seeded-{number}"
        seed_break(REPO, scratch, seed)
        try:
            seeded = read_facts(scratch)
        except OutOfSync as error:
            print(f"  check.py refuses the copy. OUT OF SYNC: {error}.")
            noticed = True
        else:
            print("  Seeded facts: " + show(seeded))
            if seeded == facts:
                print("  MISSED: check.py reads the same facts from the copy.")
                noticed = False
            else:
                # The rule alone, no reachability checks: a seeded run that holds is a miss, not UNREACHABLE.
                noticed = rule_breaks(f"prove-seeded-{number}-{UNCHANGED_FOLDER.name}",
                                      model_constants(seeded, UNCHANGED_FOLDER), java, private, work,
                                      name_trace=kept)
                if not noticed:
                    print("  MISSED: TLC finds no break on the seeded facts.")
        replayed = seeded_replay(scratch, seed)
        if not replayed:
            print("  MISSED: the copy's bundle does not export a transcript that differs from its request count.")
        caught.append(replayed and noticed)
    missed = [str(number) for number, ok in enumerate(caught, 1) if not ok]
    reasons = ((["The current code gives a new result. See SKILL.md."] if not baseline else [])
               + ([f"Missed seeded break {', '.join(missed)}."] if missed else []))
    print("\nPROVE FAILED: " + " ".join(reasons) if reasons else
          f"\nPROVE PASSED: The expected results match, and all {len(SEEDS)} seeded breaks are caught by the check "
          "and by real Python.")
    return 1 if reasons else 0


def check_configs(facts, only, java, private, work):
    status = 0
    for config in CONFIGS:
        if only and config.name != only:
            continue
        print(f"\n[{config.name}] {config.meaning}")
        broken = run_config(config.name, model_constants(facts, config), java, private, work)
        if broken is None:
            return 2
        if broken:
            status = 1
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--only", choices=[c.name for c in CONFIGS], help="run one configuration")
    mode.add_argument("--facts", action="store_true", help="show what the check reads from the client")
    mode.add_argument("--repro", action="store_true",
                      help="check what the real code exports when files change after validation, "
                           "or when the record is a link")
    mode.add_argument("--prove", action="store_true",
                      help="check the expected results and confirm that the check and real Python both catch "
                           "each removed readiness step")
    parser.add_argument("--allow-drift", action="store_true",
                        help="run after you confirm the model still matches the changed client code")
    parser.add_argument("--out", type=Path,
                        help="keep TLC output and configs here, in place of any file or link of the same name "
                             "(default: a temp folder, kept only when a run leaves a trace or an error to read)")
    args = parser.parse_args()

    try:
        facts = read_facts(REPO)
    except (OutOfSync, OSError, SyntaxError, UnicodeDecodeError) as error:  # a covered file that is not UTF-8
        to_stderr(f"OUT OF SYNC: {error}. See 'Update the check when the code changes' in SKILL.md.")
        return 2
    print("Code facts: " + show(facts))
    changed = drift(REPO)
    print(f"DRIFT: covered code differs from its pinned SHA-256:\n{changed}" if changed
          else "Covered files match their pinned SHA-256.")
    if args.facts:
        print(path_report(facts))
    if changed and not args.allow_drift:
        print("Compare the code change with the model before you rerun with --allow-drift. "
              "See 'Update the check when the code changes' in SKILL.md.")
        return 2
    if args.facts:
        return 0
    if args.repro:
        try:
            return 1 if any(repro()) else 0
        except SETUP_ERRORS as error:
            to_stderr(f"ERROR: {error}")
            return 2

    # All that this run executes gets a folder of its own (mode 0o700), never --out: the verified jar, the
    # model, TLC's configs and state files, the seeded copies. It goes when the run ends.
    with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-private-") as private:
        private = Path(private)
        java = tools(private)
        try:
            if args.out is None:
                work = Path(tempfile.mkdtemp(prefix="exported-evidence-matches-validated-run-"))
            else:
                if args.out.is_symlink() and not args.out.exists():
                    fail(f"--out {args.out} is a link to a folder that does not exist; name a real folder.")
                # mkdir before resolve: mkdir refuses a dangling link, where resolve would name the link's
                # target and mkdir would then create it.
                args.out.mkdir(parents=True, exist_ok=True)
                work = args.out.resolve(strict=True)
        except OSError as error:
            fail(f"Cannot create the folder for TLC output: {error}")
        status = None  # still None in `finally` after Ctrl-C or an error this script does not expect
        try:
            status = (prove(facts, java, private, work, bool(args.out)) if args.prove
                      else check_configs(facts, args.only, java, private, work))
        except (OutOfSync, SyntaxError) as error:  # a seed did not apply
            to_stderr(f"OUT OF SYNC: {error}")
            status = 2
        except SETUP_ERRORS as error:
            to_stderr(f"ERROR: {error}")
            status = 2
        finally:
            if args.out or status:  # asked for, or a trace or an error to read
                print(f"\nTLC output and configs: {work}")
            else:
                shutil.rmtree(work, ignore_errors=True)
                print("\nRemoved temporary TLC output. Use --out DIR to keep it.")
        return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # exit 1 says the rule breaks; a crash in this script must not say that
        traceback.print_exc()
        sys.exit(2)
