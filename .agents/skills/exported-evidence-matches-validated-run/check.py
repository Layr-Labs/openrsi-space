#!/usr/bin/env python3
"""Check that exported run evidence matches what validation checked.

Reads four code facts from the client, runs TLC on ExportedEvidenceMatchesValidatedRun.tla for
each configuration, and prints one verdict per configuration.
Exit 0: the rule holds. Exit 1: the rule breaks (see the report), --repro
shows the real bundle exporting files that validation never read, or --prove
finds the rule broken, or a reread control or a seeded break that is not caught.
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
    EVIDENCE: "2170be6f3ed2d95a9cc1e349ed4dd0d95bdf48ca8cb117aa9e3673762cb66622",
    CHECK: "fd6999ae74622b35ffac047b0f1f5c1a358a594a8879ff575dc4c14207bfe130",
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
    environment: dict


def environment(writer, leaves_folder, paths=ALL_PATHS):
    return {"Paths": paths, "WriterMayReplace": writer, "ExportLeavesFolder": leaves_folder}


CONCURRENT = Config("concurrent-update", "Another process may replace the record or transcript during export, "
                    "and record.json may be a link to, or name, a record in another folder.",
                    environment(True, True))
LINKED = Config("linked-record", "Nothing changes the run files, but record.json is a link to, or names, "
                "a record in another folder.", environment(False, True))
DEFAULT = Config("default-path", "Another process may replace the files, and the run folder is the default kind: "
                 "a UTF-8 transcript beside the record.", environment(True, False, ("default",)))
UNCHANGED_FOLDER = Config("unchanged-folder", "The run files stay unchanged during export and sit in one folder.",
                          environment(False, False))
CONFIGS = [CONCURRENT, LINKED, DEFAULT, UNCHANGED_FOLDER]
# Each reread the code no longer has, and the configuration it breaks. --prove sets the fact to TRUE there
# and TLC must break the rule, so a pass with the fact FALSE is not a model that cannot see a reread.
REREAD_CONTROLS = (("BinaryFallbackRereadsTranscript", CONCURRENT), ("SeparateExportRereadsRecord", LINKED),
                   ("SeparateExportRereadsTranscript", LINKED))

# Code shapes, written as ast.unparse prints them.
READ_RECORD = "path, record, metadata = _record(path, with_metadata=True)"
RESOLVE_SELECTED = ["path = path.resolve()", "document = read_json(path)"]
RESOLVE_NAMED = ["path = (adjacent if adjacent.is_file() else Path(document['record_path'])).expanduser().resolve()",
                 "document = read_json(path)"]
RETURN_RECORD = "return (path, document, metadata) if with_metadata else (path, document)"
RUN_FILTER = "event.get('run_id') != run_id or event.get('kind') not in KINDS"
VALIDATE_CALLS = "calls = validate_exchanges(events, models)"
COUNT_GUARD = "len(calls) != data['usage']['model_requests']"
RECORD_READS = {"read_json", "open", "read_text", "read_bytes"}  # _check_record_metadata leaves these to _record
ONCE_OPEN = "(record_path.parent / 'usage/events.jsonl').open('rb')"
ONE_PASS_CHECK = "_check_calls(data, events, models)"
ONCE_START = ["run_id = data['run_id']", "events, raw_size, export_size, export_error = ([], 0, 0, None)"]
ONCE_END = [ONE_PASS_CHECK, "if export_error is not None:\n    raise export_error", "return (events, export_size)"]
ONCE_CALLS = {"open", "readline", "len", "OpenRSIError", "_text_event", "loads", "isinstance", "get", "_project",
              "canonical", "append", "_check_calls"}
BUNDLE_START = ["record_path, record, check = _check_record_metadata(Path(path), body)", "data = record['data']",
                "_check_usage(data)", "events, size = _read_and_validate_once(record_path, data, check['models'])"]
SIZE_GUARD = "len(canonical(document)) + size + len(events) - 1 > MAX_BYTES"
BUNDLE_END = ["document['events'] = events", "return document"]
BUNDLE_CALLS = {"_check_record_metadata", "Path", "_check_usage", "_read_and_validate_once", "digest", "get", "len",
                "canonical", "OpenRSIError"}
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
    """Name of each function or method called inside node, once per call. None for a call of anything else."""
    return [n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
            for n in ast.walk(node) if isinstance(n, ast.Call)]


def returns(node):
    """How many `return` statements node holds."""
    return sum(isinstance(n, ast.Return) for n in ast.walk(node))


def raises_only(node):
    """Whether an `if` does nothing but raise, with no `else`."""
    return len(node.body) == 1 and isinstance(node.body[0], ast.Raise) and not node.orelse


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
    """local_check.py: validation reads record.json once, behind any link, then
    one count check runs. Returns whether that check compares the request count."""
    record, check_record_metadata, check_calls = module_functions(
        path, "_record", "_check_record_metadata", "_check_calls")
    record_steps, named = statements(record.body), branches(record, "'record_path' in document")
    require(record_steps[2:4] == RESOLVE_SELECTED and len(named) == 1
            and statements(named[0].body)[-2:] == RESOLVE_NAMED and not named[0].orelse
            and called(record).count("read_json") == 2 and assigned(record, "path") == 4
            and record_steps[-1] == RETURN_RECORD,
            "_record no longer resolves a link before each read of a record and returns the path it read")
    metadata_steps, metadata_calls = statements(check_record_metadata.body), called(check_record_metadata)
    require(READ_RECORD in metadata_steps and metadata_calls.count("_record") == 1
            and not RECORD_READS & set(metadata_calls)
            and assigned(check_record_metadata, "path") == 1 and assigned(check_record_metadata, "record") == 1
            and metadata_steps[-1] == "return (path, record, check)" and returns(check_record_metadata) == 1,
            "_check_record_metadata no longer reads record.json once, through _record, and returns that record "
            "and its path")
    check_steps = statements(check_calls.body)
    require(check_steps[0] == VALIDATE_CALLS and check_steps[-1] == "return calls",
            "_check_calls no longer validates the exchanges it is given and returns them")
    count_guards = [n for n in branches(check_calls, COUNT_GUARD) if raises_only(n)]
    count_reads = [n for n in ast.walk(check_calls) if isinstance(n, ast.Call) and ast.unparse(n) == "len(calls)"]
    if count_guards and len(count_reads) == 1:
        return True
    require(not count_reads, "_check_calls compares the exchanges in a shape the model does not know")
    return False


def require_export_shape(path):
    """local_evidence.py: bundle has the one shape the model knows, in which
    every run folder takes one pass and no file is opened twice."""
    read_once, bundle, attach = module_functions(path, "_read_and_validate_once", "bundle", "attach")

    # The one pass: open the transcript once, as bytes, keep this run's events, check their count, return them.
    once_steps, once_calls = statements(read_once.body), called(read_once)
    require(opened(read_once) == [ONCE_OPEN] and once_calls.count("open") == 1 and RUN_FILTER in tests(read_once),
            "_read_and_validate_once no longer reads this run's events from usage/events.jsonl once, as bytes")
    # Its six statements: two that set up, the pass, the count check, the export error, the one return.
    # Nothing between the count check and the return can change the events, and no call is one the pass lacks today.
    require(len(once_steps) == 6 and once_steps[:2] == ONCE_START
            and once_steps[2].splitlines()[0] == f"with {ONCE_OPEN} as stream:" and once_steps[3:] == ONCE_END
            and returns(read_once) == 1 and set(once_calls) == ONCE_CALLS
            and once_calls.count("_check_calls") == 1 and assigned(read_once, "events") == 1,
            "_read_and_validate_once no longer checks and returns the events it read, with no other call or return")

    # bundle: read the record, run the one pass, build the document from both, refuse one too large. Nothing else.
    bundle_steps, bundle_calls = statements(bundle.body), called(bundle)
    require(bundle_steps[:len(BUNDLE_START)] == BUNDLE_START and bundle_steps[-len(BUNDLE_END):] == BUNDLE_END
            and len(bundle_steps) == len(BUNDLE_START) + 2 + len(BUNDLE_END)  # the document and its size limit
            and isinstance(bundle.body[5], ast.If) and ast.unparse(bundle.body[5].test) == SIZE_GUARD
            and raises_only(bundle.body[5]) and returns(bundle) == 1 and set(bundle_calls) == BUNDLE_CALLS
            and all(bundle_calls.count(name) == 1 for name in ("_check_record_metadata", "_read_and_validate_once"))
            and assigned(bundle, "record") == 1 and assigned(bundle, "events") == 1,
            "bundle no longer reads the record once, runs one pass over the transcript, and returns the document, "
            "with no other call or return")
    documents = [n.value for n in bundle.body
                 if isinstance(n, ast.Assign) and len(n.targets) == 1 and ast.unparse(n.targets[0]) == "document"]
    require(len(documents) == 1 and assigned(bundle, "document") == 1 and isinstance(documents[0], ast.Dict)
            and all(isinstance(key, ast.Constant) for key in documents[0].keys),  # a ** entry has no key
            "bundle no longer builds one document dict from literal keys")
    fields = {key.value: ast.unparse(value) for key, value in zip(documents[0].keys, documents[0].values)}
    require(fields.get("runtime_revision", "").startswith("record['data']")
            and fields.get("run_id") == "check['run_id']" and fields.get("models") == "check['models']"
            and fields.get("events") == "[]",
            "bundle's document takes its record, run bindings or events from a source the model does not know")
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
    # The one shape matched above opens each file once, so no kind of run folder is read again. A reread
    # in any shape is OUT OF SYNC, not TRUE.
    return {
        "CheckComparesCount": compares,
        "BinaryFallbackRereadsTranscript": False,
        "SeparateExportRereadsRecord": False,
        "SeparateExportRereadsTranscript": False,
    }


# What the matched shape does with each kind of run folder, in plain words.
FOLDER_REPORT = """Kinds of run folder, all read by bundle in one pass:
  default (a UTF-8 transcript beside the record): exports the record and events validation read.
  binary (a non-UTF-8 locale, a bare carriage return, or a 192 MiB line): the same pass, which reads bytes.
  separate (record.json is a link into another folder, or names another record): the same pass, on the
    record the link leads to and the transcript beside it. The record is not followed to a second one."""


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
        shutil.copyfile(SPEC, private / SPEC.name)  # not copy: a read-only model must leave a removable copy
        # tla2tools 1.7.4 reports a run unless ~/.tlaplus/esc.txt is absent or says NO_STATISTICS. Setting
        # -Dutil.ExecutionStatisticsCollector.id, to any value, turns the report on.
        for folder in ("tmp", "home", "home/.tlaplus"):
            (private / folder).mkdir(mode=0o700)
        (private / "home/.tlaplus/esc.txt").write_text("NO_STATISTICS\n", encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired) as error:
        fail(f"Cannot run Java, read the jar, or copy the jar and the model: {error}")
    return java


def model_constants(facts, config):
    return {**BOUNDS, **facts, **config.environment}


def reachability_checks(constants):
    """The cases a run must be able to reach for a pass to mean anything, each
    under the model invariant that TLC must find broken to show it is reached."""
    cases = {f"ReachNo{kind.capitalize()}Upload": f"an upload for a {kind} run folder" for kind in constants["Paths"]}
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


def run_config(name, constants, java, private, work):
    """Whether the rule breaks, or None if the model cannot reach a required case.
    A run where the rule holds also runs the reachability checks; a broken rule
    already has its trace."""
    if rule_breaks(name, constants, java, private, work):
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
    name the same two files."""
    real, alias = root / "real", root / "alias"
    put(real, record_gen, transcript_gen)
    alias.mkdir()
    (alias / "record.json").symlink_to(real / "record.json")
    (alias / "usage").symlink_to(real / "usage")
    return alias, real


def linked_record_own_transcript(root, put, record_gen=1, transcript_gen=1):
    """alias/record.json is a link to real/record.json. Each folder has its own
    transcript: the given generation beside the record, the other one beside the link."""
    real, alias = root / "real", root / "alias"
    put(real, record_gen, transcript_gen)
    put(alias, None, 3 - transcript_gen)  # of the two generations, the one real/ does not hold
    (alias / "record.json").symlink_to(real / "record.json")
    return alias, real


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
    kind: str         # the kind of run folder, one of ALL_PATHS
    layout: Callable
    replace: tuple    # generations put in place of (record.json, usage/events.jsonl) right after validation


CASES = [
    Case("Default folder. Both files replaced right after the count check.", "default", one_folder, (2, 2)),
    Case("Non-UTF-8 locale. Transcript replaced right after the count check.", "binary", one_folder, (None, 2)),
    Case("record.json is a link. Both files replaced right after the count check.",
         "separate", linked_folder, (2, 2)),
    Case("record.json links into another folder, and each folder has its own transcript. Nothing replaced.",
         "separate", linked_record_own_transcript, (None, None)),
    Case("The record names another record. Nothing replaced.", "separate", record_names_another, (None, None)),
]


def locale_for(kind):
    """For the binary kind, open text files as Latin-1, as a locale that is not
    UTF-8 does (Windows without UTF-8 mode, for one). The repository's own
    tests stand in for such a locale the same way. Other kinds open as usual."""
    if kind != "binary":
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
    count_check = local_evidence._check_calls
    print("[repro] Run the real bundle and compare what it exports with what validation read.")
    for number, case in enumerate(CASES, 1):
        with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-") as temporary, \
                locale_for(case.kind):
            target, folder = case.layout(Path(temporary).resolve(), put)
            validated = []

            def check_then_replace(data, events, models):
                """The count check: note what it validated, then let the writer in."""
                calls = count_check(data, events, models)
                validated.append((data["usage"]["model_requests"], len(calls),
                                  data["configuration"]["repository"]["commit"]))
                put(folder, *case.replace)
                return calls

            mismatch = f"{case.name} The fixture in check.py no longer matches the code: bundle "
            try:  # reading the documents stays in here: a document without these fields is a stale fixture too
                untouched = exported_from(local_evidence.bundle(target, body)) if any(case.replace) else None
                with mock.patch.object(local_evidence, "_check_calls", check_then_replace):
                    exported = exported_from(local_evidence.bundle(target, body))
            except Exception as error:
                raise RuntimeError(f"{mismatch}stopped with {type(error).__name__}: {error}.") from error
        if untouched is not None and untouched != (1, "1" * 40):
            raise RuntimeError(f"{mismatch}did not export generation 1 from an untouched folder.")
        if len(validated) != 1:
            raise RuntimeError(f"{mismatch}ran the count check {count(len(validated), 'time')}, not once.")
        requests, checked, revision = validated[0]
        print(f"  {number}. {case.name}")
        print(f"     Validation read: {count(requests, 'request')}, {count(checked, 'exchange')}, "
              f"runtime revision {revision[:7]}.")
        results.append(exported != (checked, revision))
        print(f"     Export holds:    {count(exported[0], 'exchange')}, runtime revision {exported[1][:7]}. "
              f"{'DIFFERS from' if results[-1] else 'Matches'} what validation read.")
    differ = [str(number) for number, differs in enumerate(results, 1) if differs]
    print(f"REPRODUCED: In case{'s' if len(differ) != 1 else ''} {', '.join(differ)} the export holds a record or "
          "transcript that validation did not read." if differ
          else "NOT REPRODUCED: Every export matches what validation read.")
    return results


class Seed(NamedTuple):
    name: str         # the readiness step removed from the copy
    file: str
    function: str
    statement: str    # first line of the step, one of the function's own statements, as ast.unparse prints it
    folders: tuple    # (kind, layout) of each still folder that the real bundle refuses and the copy exports
    exports: int      # exchanges the copy exports from each: 2 beside the record, or 1 beside a link to it


EVERY_KIND = (("default", one_folder), ("binary", one_folder), ("separate", linked_folder))
SEEDS = [
    Seed("the request count comparison in _check_calls", CHECK, "_check_calls", f"if {COUNT_GUARD}:",
         EVERY_KIND, 2),
    Seed("the count check in _read_and_validate_once", EVIDENCE, "_read_and_validate_once", ONE_PASS_CHECK,
         EVERY_KIND, 2),
    Seed("the step in _record that resolves a link", CHECK, "_record", RESOLVE_SELECTED[0],
         (("separate", linked_record_own_transcript),), 1),
]


def seed_break(root, scratch, seed):
    """Copy the covered files and delete one readiness step from the copy,
    which is still runnable Python."""
    for name in COVERED_FILES:
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, scratch / name)  # not copy: a read-only checkout must leave a writable copy
    function, = module_functions(scratch / seed.file, seed.function)
    found = [n for n in function.body if ast.unparse(n).splitlines()[0] == seed.statement]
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
    for name in ("_check_calls", "_check_record_metadata", "_check_usage"):
        require(hasattr(check, name), f"{Path(CHECK).name}: {name} not found")
        setattr(evidence, name, getattr(check, name))
    return evidence


def seeded_replay(scratch, seed):
    """Run real Python on each folder a seeded break lets through: a still
    folder that an interrupted writer left with record.json generation 1
    (model_requests 1) and, beside that record, usage/events.jsonl generation 2
    (2 exchanges). True when the real bundle refuses every folder and the
    scratch copy's bundle exports from every one the exchanges the seed names."""
    from openrsi_space.client import local_evidence

    seeded = load_seeded(scratch)
    body, put = fixture()
    stale = "The fixture in check.py no longer matches the code"

    def exported(bundle, who):
        """How many exchanges bundle exports, or None when it refuses the folder."""
        try:
            return exchanges(bundle(target, body))
        except ValueError as error:  # how bundle refuses a run
            print(f"    {who + ':':<12} bundle refused: {error}")
        except Exception as error:
            raise RuntimeError(f"{stale}: on a {kind} folder the {who} bundle stopped with "
                               f"{type(error).__name__}: {error}.") from error

    replayed = True
    for kind, layout in seed.folders:
        print(f"  Kind {kind}, layout {layout.__name__}: record.json counts 1 request, the transcript beside it "
              "holds 2 exchanges.")
        with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-") as temporary, \
                locale_for(kind):
            target, _ = layout(Path(temporary).resolve(), put, 1, 2)
            if exported(local_evidence.bundle, "real code") is not None:
                raise RuntimeError("The real bundle exported a folder whose transcript does not match its "
                                   f"request count, so the seeded replay shows nothing. {stale}.")
            found = exported(seeded.bundle, "seeded copy")
        if found is not None:
            print(f"    seeded copy: bundle exported {count(found, 'exchange')}"
                  + ("" if found == 2 else ", so it read a transcript that is not beside the record"))
        replayed &= found == seed.exports
    return replayed


def prove(facts, java, private, work, kept):
    """0 when the rule holds for the real code in every configuration and
    every --repro case, TLC breaks the rule on every reread control, and every
    seeded break is caught twice; 1 when one is not; 2 when a baseline run is
    UNREACHABLE. Caught twice: check.py reads changed facts that break the
    unchanged-folder run in TLC (or refuses the copy as OUT OF SYNC), and real
    Python exports a folder that the real bundle refuses.
    The seeded copies are Python this run executes, so they live in `private`, never in `work` (--out).
    kept: `work` outlives a pass, so the traces of the breaks this run expects can be named."""
    print("\n[prove] Check that the rule holds for the current code in every case.")
    baseline = True
    for config in CONFIGS:
        print(f"[{config.name}] {config.meaning}")
        broken = run_config(f"prove-{config.name}", model_constants(facts, config), java, private, work)
        if broken is None:
            return 2
        baseline &= not broken
    print()
    baseline &= not any(repro())
    unseen = []
    for fact, config in REREAD_CONTROLS:
        print(f"\n[prove] Reread control: set {fact}=TRUE. The rule must break in {config.name}.")
        if not rule_breaks(f"prove-control-{fact}", {**model_constants(facts, config), fact: True},
                           java, private, work, name_trace=kept):
            print("  MISSED: TLC finds no break with the reread back.")
            unseen.append(fact)
    caught = []
    for number, seed in enumerate(SEEDS, 1):
        print(f"\n[prove] Seeded break {number} of {len(SEEDS)}: in a copy, remove {seed.name}. "
              "Try to export unchanged run folders.")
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
            print(f"  MISSED: the copy's bundle does not export {count(seed.exports, 'exchange')} from every "
                  "folder that the real bundle refuses.")
        caught.append(replayed and noticed)
    missed = [str(number) for number, ok in enumerate(caught, 1) if not ok]
    reasons = ((["The current code breaks the rule. See SKILL.md."] if not baseline else [])
               + ([f"The model no longer breaks on {', '.join(unseen)}."] if unseen else [])
               + ([f"Missed seeded break{'' if len(missed) == 1 else 's'} {', '.join(missed)}."] if missed else []))
    print("\nPROVE FAILED: " + " ".join(reasons) if reasons else
          f"\nPROVE PASSED: The rule holds in every case, TLC breaks it on all {len(REREAD_CONTROLS)} reread "
          f"controls, and all {len(SEEDS)} seeded breaks are caught by the check and by real Python.")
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
                      help="check that the rule holds, that the model still breaks on each reread, and that "
                           "the check and real Python both catch each removed readiness step")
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
        print(FOLDER_REPORT)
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
