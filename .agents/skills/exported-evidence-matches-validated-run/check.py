#!/usr/bin/env python3
"""Check that exported run evidence matches what validation checked.

Reads four code facts from the client, runs TLC on ExportedEvidenceMatchesValidatedRun.tla for
each configuration, and prints one verdict per configuration.
Exit 0: the rule holds. Exit 1: the rule breaks (see the report), or --repro
shows the real bundle exporting files that readiness never validated.
Exit 2: setup error, covered code changed since the sync commit, code the
script does not recognize, a --repro control run that fails, or a model that
cannot reach the states its rule is about.
"""
import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = HERE / "ExportedEvidenceMatchesValidatedRun.tla"
REPO = HERE.parents[2]
# --repro and --prove import the client from this checkout and must write nothing to it.
sys.path.insert(0, str(REPO / "src"))
sys.dont_write_bytecode = True
SYNC = "3860f0b194afcce7d3c3455cfddfdc222bf7ab7b"
COVERED_FILES = ["src/openrsi_space/client/local_evidence.py", "src/openrsi_space/client/local_check.py"]
# Same TLC release and digest as the pstack statechart skill.
TLA2TOOLS_VERSION = "1.7.4"
TLA2TOOLS_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
DEFAULT_JAR = Path.home() / f".local/share/tlaplus/tla2tools-{TLA2TOOLS_VERSION}.jar"
HOMEBREW_JAVA = Path("/opt/homebrew/opt/openjdk/bin/java")

BOUNDS = {"Generations": 2}
RULE = "ExportMatchesCheckedFiles"
REACH_FROZEN = ["ReachNoUpload", "ReachNoMismatchRejected"]
REACH_WRITER = REACH_FROZEN + ["ReachNoUploadAfterReplace"]


class Config(NamedTuple):
    name: str
    meaning: str
    overrides: dict     # code facts this configuration sets instead of reading
    environment: dict
    holds: bool         # the rule's known verdict at the sync commit


CONCURRENT = Config("concurrent-update", "Another process may replace the record or transcript during export.",
                    {}, {"WriterMayReplace": True}, False)
SCOPED = Config("scoped", "The run files stay unchanged during export.",
                {}, {"WriterMayReplace": False}, True)
FIX = Config("fix", "The proposed fix exports the record and transcript that validation read. "
             "Another process may still replace the files.",
             {"BundleRereadsRecord": False, "BundleRereadsTranscript": False}, {"WriterMayReplace": True}, True)
CONFIGS = [CONCURRENT, SCOPED, FIX]

VALIDATE_FIRST = "check = validate_record(Path(path), body)"
REREAD_RECORD = "record_path, record = _record(Path(check['record_path']))"
REREAD_TRANSCRIPT = "(record_path.parent / 'usage/events.jsonl').open()"
RUN_FILTER = "event.get('run_id') != check['run_id'] or event.get('kind') not in KINDS"
KEPT = re.compile(r"check\['\w+'\]")  # a value validate_record returned, not a file read again
CHECK_READS_RECORD = "path, record, metadata = _record(path, with_metadata=True)"
CHECK_READS_CALLS = "check_recorded_calls(path, data, record_models(models))"
CHECK_CALLS = "calls = validate_exchanges(recorded_events(path, data['run_id']), models)"
COUNT_GUARD = "len(calls) != usage['model_requests']"
EVENTS_OPEN = "(path.parent / 'usage/events.jsonl').open('rb')"
EVENTS_FILTER = "event.get('run_id') != run_id or event.get('kind') not in KINDS"
ATTACH_BUNDLE = "document = bundle(local_check.get('local_run_path') or local_check['record_path'], body)"


class OutOfSync(Exception):
    pass


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(2)


def require(condition, what):
    if not condition:
        raise OutOfSync(what)


def module_function(path, name):
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise OutOfSync(f"{path.name}: {name} not found")


def called(node):
    """Name of each function or method called inside node, once per call."""
    return [n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
            for n in ast.walk(node) if isinstance(n, ast.Call)]


def statements(node):
    return [ast.unparse(s) for s in node.body]


def read_facts(root):
    """Each switch the model uses, read from one recognized shape in the code.
    Any other shape is OUT OF SYNC, never a silent TRUE or FALSE."""
    evidence, check = root / COVERED_FILES[0], root / COVERED_FILES[1]

    validate = module_function(check, "validate_record")
    steps = statements(validate)
    require(CHECK_READS_RECORD in steps and CHECK_READS_CALLS in steps
            and steps.index(CHECK_READS_RECORD) < steps.index(CHECK_READS_CALLS)
            and called(validate).count("_record") == 1,
            "validate_record no longer reads record.json once and then checks the transcript beside it")
    require("'record_path': str(path)" in ast.unparse(validate.body[-1]),
            "validate_record no longer returns the record.json path it read")
    events = module_function(check, "recorded_events")
    require(any(isinstance(n, ast.With) and ast.unparse(n.items[0].context_expr) == EVENTS_OPEN
                for n in ast.walk(events))
            and any(isinstance(n, ast.If) and ast.unparse(n.test) == EVENTS_FILTER for n in ast.walk(events)),
            "recorded_events no longer reads this run's events from usage/events.jsonl beside the record")
    calls = module_function(check, "check_recorded_calls")
    steps = statements(calls)
    require(CHECK_CALLS in steps, "check_recorded_calls no longer validates the retained exchanges")
    guards = [n for n in calls.body if isinstance(n, ast.If) and ast.unparse(n.test) == COUNT_GUARD
              and len(n.body) == 1 and isinstance(n.body[0], ast.Raise)]
    counted = [n for n in ast.walk(calls) if isinstance(n, ast.Call) and ast.unparse(n) == "len(calls)"]
    if guards and len(counted) == 1 and calls.body.index(guards[0]) > steps.index(CHECK_CALLS):
        compares = True
    else:
        require(not counted, "check_recorded_calls compares the exchanges in a shape the model does not know")
        compares = False

    bundle = module_function(evidence, "bundle")
    steps, names = statements(bundle), called(bundle)
    if steps[0] == VALIDATE_FIRST and names.count("validate_record") == 1:
        validates = True
    else:
        require("validate_record" not in names, "bundle calls validate_record in a shape the model does not know")
        validates = False
    document = [n.value for n in bundle.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "document"]
    require(len(document) == 1 and isinstance(document[0], ast.Dict)
            and all(isinstance(k, ast.Constant) for k in document[0].keys),  # a ** entry has no key
            "bundle no longer builds one document dict from literal keys")
    fields = {k.value: ast.unparse(v) for k, v in zip(document[0].keys, document[0].values)}
    revision, exported = fields.get("runtime_revision", ""), fields.get("events", "")
    # Each reread fact has two known shapes: TRUE reopens the file by path as
    # the code does today, FALSE exports a value validate_record returned.
    if REREAD_RECORD in steps and names.count("_record") == 1 and revision.startswith("record['data']"):
        rereads_record = True
    else:
        require("_record" not in names and KEPT.match(revision),
                "bundle takes runtime_revision from a source the model does not know")
        rereads_record = False
    opened = [n for n in ast.walk(bundle) if isinstance(n, ast.With)]
    if (len(opened) == 1 and opened[0] in bundle.body
            and ast.unparse(opened[0].items[0].context_expr) == REREAD_TRANSCRIPT and exported == "events"):
        require(any(isinstance(n, ast.If) and ast.unparse(n.test) == RUN_FILTER for n in ast.walk(opened[0])),
                "bundle no longer keeps only check['run_id'] events from usage/events.jsonl")
        rereads_transcript = True
    else:
        require(not opened and KEPT.fullmatch(exported),
                "bundle takes its events from a source the model does not know")
        rereads_transcript = False
    # The same condition as the ASSUME in ExportedEvidenceMatchesValidatedRun.tla.
    require(validates or (rereads_record and rereads_transcript),
            "bundle exports what validate_record read but does not call it first")
    require(fields.get("run_id") == "check['run_id']" and fields.get("models") == "check['models']",
            "bundle's document takes its run bindings from a source the model does not know")
    require(f"validate_exchanges({exported}, check['models'])" in steps,
            "bundle no longer checks the exported events with validate_exchanges")
    require("model_requests" not in ast.unparse(bundle),
            "bundle now reads a request count; teach read_facts and the model's Upload step that shape")
    attach = module_function(evidence, "attach")
    require(ATTACH_BUNDLE in statements(attach) and "expected = digest(document)" in statements(attach),
            "attach no longer uploads the document bundle returns")

    return {
        "BundleValidatesFirst": validates,
        "CheckComparesCount": compares,
        "BundleRereadsRecord": rereads_record,
        "BundleRereadsTranscript": rereads_transcript,
    }


def drift(repo, sync, files):
    try:
        return subprocess.run(["git", "-C", str(repo), "diff", "--stat", sync, "--", *files],
                              capture_output=True, text=True, check=True).stdout.strip() or None
    except subprocess.CalledProcessError:
        return f"sync commit {sync[:7]} is not in {repo}; fetch it, or confirm the model by hand"
    except OSError as error:
        return f"git did not run ({error}); confirm the model by hand"


def tla_value(value):
    return "TRUE" if value is True else "FALSE" if value is False else str(value)


def show(facts):
    return ", ".join(f"{k}={tla_value(v)}" for k, v in facts.items())


def write_cfg(path, constants, invariant):
    lines = ["SPECIFICATION Spec", "CONSTANTS"]
    lines += [f"    {k} = {tla_value(v)}" for k, v in constants.items()]
    lines += ["INVARIANTS", "    TypeOK", f"    {invariant}", "CHECK_DEADLOCK FALSE", ""]
    path.write_text("\n".join(lines))


def tlc(java, jar, work, cfg, invariant):
    """(broken, metrics): whether TLC found the invariant broken. Anything unclear is an error."""
    log = cfg.with_suffix(".out")
    result = subprocess.run([java, "-XX:+UseParallelGC", "-cp", str(jar), "tlc2.TLC", "-workers", "1",
                             "-metadir", str(work / "meta" / cfg.stem), "-config", str(cfg), str(work / SPEC.name)],
                            cwd=work, capture_output=True, text=True)
    log.write_text(result.stdout + result.stderr)
    broken = re.findall(r"Invariant (\w+) is violated", result.stdout)
    if "TypeOK" in broken:
        raise RuntimeError(f"TypeOK broke, so the model itself is wrong; see {log}")
    found = re.search(r"([\d,]+) distinct states found", result.stdout)
    metrics = f"{found.group(1) if found else '?'} distinct states"
    if result.returncode == 12 and broken == [invariant]:
        return True, f"{metrics}, trace of {len(re.findall(r'^State \d+:', result.stdout, re.M))} states"
    depth = re.search(r"depth of the complete state graph search is (\d+)", result.stdout)
    if result.returncode == 0 and not broken and "Model checking completed. No error has been found." in result.stdout:
        return False, f"{metrics}, depth {depth.group(1) if depth else '?'}"
    raise RuntimeError(f"TLC exited {result.returncode} without a clear result; see {log}")


def tools():
    java_home = os.environ.get("JAVA_HOME")
    java = (str((Path(java_home) / "bin/java").resolve()) if java_home  # TLC runs in another folder
            else str(HOMEBREW_JAVA) if HOMEBREW_JAVA.is_file() else shutil.which("java"))
    jar = Path(os.environ.get("TLA2TOOLS_JAR") or DEFAULT_JAR)
    if not java or not jar.is_file():
        fail(f"Set JAVA_HOME to a real JDK (not the macOS /usr/bin/java stub) and TLA2TOOLS_JAR to "
             f"tla2tools.jar v{TLA2TOOLS_VERSION} (default {DEFAULT_JAR}).")
    try:
        runs = subprocess.run([java, "-version"], capture_output=True).returncode == 0
        digest = hashlib.sha256(jar.read_bytes()).hexdigest()
    except OSError as error:
        fail(f"Cannot run Java or read the jar: {error}")
    if not runs:
        fail(f"{java} does not run; install a JDK and set JAVA_HOME.")
    if digest != TLA2TOOLS_SHA256:
        fail(f"{jar} has sha256 {digest}; this check is pinned to tla2tools v{TLA2TOOLS_VERSION} ({TLA2TOOLS_SHA256}).")
    return java, jar.resolve()


def model_constants(facts, config):
    return {**BOUNDS, **facts, **config.overrides, **config.environment}


def run_config(name, constants, java, jar, work):
    """Whether the rule breaks, or None if the model cannot reach a guard state.
    A run where the rule holds also checks that each reach guard state is
    reachable; a broken rule already has its trace."""
    cfg = work / f"{name}-{RULE}.cfg"
    write_cfg(cfg, constants, RULE)
    broken, metrics = tlc(java, jar, work, cfg, RULE)
    print(f"  Export differs from validation ({metrics}). Trace file: {cfg.with_suffix('.out')}" if broken
          else f"  Export matches validation ({metrics}).")
    if not broken:
        reach = REACH_WRITER if constants["WriterMayReplace"] else REACH_FROZEN
        for guard in reach:
            cfg = work / f"{name}-{guard}.cfg"
            write_cfg(cfg, constants, guard)
            if not tlc(java, jar, work, cfg, guard)[0]:
                print(f"  VACUOUS: The model cannot reach the case checked by {guard}.")
                return None
        print(f"  The model reaches all required cases ({', '.join(reach)}).")
    return broken


def fixture():
    """(body, put): a submit request, and put(folder, record, transcript), which
    writes that generation of record.json and of usage/events.jsonl for the
    request's run. None leaves a file as it is."""
    from openrsi_space.common import write_json
    from openrsi_space.compatibility import PROBLEM_DIGEST_LABEL
    from openrsi_space.contracts.harness import INTERFACE
    from openrsi_space.contracts.results import digest

    source, run_id, pair = "a" * 64, "repro-run", {"provider": "openai", "model": "gpt-5.6-sol"}
    body = {"source": {"digest": source}, "problem_set": [{"id": "repro-problem"}],
            "evaluation": {"model": {"provider": "openai", "name": "gpt-5.6-sol"}, "max_model_credits": 1}}

    def record(gen):
        return {"labels": {"evidence": "local-development", PROBLEM_DIGEST_LABEL: digest(body["problem_set"])},
                "data": {"run_id": run_id, "status": "completed", "problem": {"id": "repro-problem"},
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
            base = {"run_id": run_id, "request_id": f"req-{n}"}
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
            temporary.write_text(transcript(transcript_gen))
            temporary.replace(folder / "usage/events.jsonl")

    return body, put


def exchanges(document):
    return len({e["request_id"] for e in document["events"] if e["kind"] != "evaluation.completed"})


def repro():
    """Run the real bundle on a temp run folder and put generation 2 in place
    right after validate_record returns, before bundle reopens the files.
    True when bundle exports a generation that validate_record did not pass.
    The control case replaces nothing and must export generation 1."""
    from openrsi_space.client import local_evidence

    body, put = fixture()
    reproduced = False
    print("[repro] Replace run files after validation and check what the real code exports.")
    # case, then the generation that replaces record.json and usage/events.jsonl
    cases = (("No files replaced (control)", None, None), ("Both files replaced", 2, 2),
             ("Only the transcript replaced", None, 2))
    for case, record_gen, transcript_gen in cases:
        control = not (record_gen or transcript_gen)
        with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-") as temporary:
            folder = Path(temporary)
            put(folder, 1, 1)
            validated = []
            real = local_evidence.validate_record

            def validate_then_replace(path, body):
                check = real(path, body)
                validated.append({name: hashlib.sha256((folder / name).read_bytes()).hexdigest()[:12]
                                  for name in ("record.json", "usage/events.jsonl")})
                put(folder, record_gen, transcript_gen)
                return check

            with mock.patch.object(local_evidence, "validate_record", validate_then_replace):
                try:
                    document = local_evidence.bundle(folder, body)
                except Exception as error:
                    # Only a later case may refuse, and only the way bundle refuses a run.
                    if control or not isinstance(error, ValueError):
                        raise RuntimeError(f"{case}: bundle stopped with {type(error).__name__}: {error}. "
                                           "The fixture in check.py no longer matches the code.") from error
                    print(f"  {case}. Export refused: {error}")
                    continue
            if len(validated) != 1:
                raise RuntimeError(f"{case}: bundle called validate_record {len(validated)} times, not once, so "
                                   "the replay no longer places the write between readiness and export.")
            exported, revision = exchanges(document), document["runtime_revision"]
            print(f"  {case}. Validation passed the original record (one request, sha256 "
                  f"{validated[0]['record.json']}) and transcript (one exchange, sha256 "
                  f"{validated[0]['usage/events.jsonl']}).")
            print(f"    Exported exchanges: {exported}. Run: {document['run_id']}. "
                  f"Runtime revision: {revision[:7]}... (record version {revision[0]}).")
            try:
                local_evidence.validate_record(folder, body)
                print("    The current files pass validation.")
            except ValueError as error:
                print(f"    The current files fail validation: {error}.")
            unvalidated = exported != 1 or revision != "1" * 40
            if control and unvalidated:
                raise RuntimeError(f"{case}: bundle did not export generation 1 from an untouched folder. "
                                   "The fixture in check.py no longer matches the code.")
            reproduced |= unvalidated
    print("REPRODUCED: The export used files that did not pass validation." if reproduced
          else "NOT REPRODUCED: The code exported only validated files or refused to export.")
    return reproduced


def seed_break(root, scratch):
    """Copy the covered files and delete the count check from the copy's
    check_recorded_calls: a removed readiness check that still runs, and that
    the scoped run must catch. Returns the facts read from the copy."""
    for name in COVERED_FILES:
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(root / name, scratch / name)
    check = scratch / COVERED_FILES[1]
    guards = [n for n in module_function(check, "check_recorded_calls").body
              if isinstance(n, ast.If) and ast.unparse(n.test) == COUNT_GUARD]
    require(len(guards) == 1, f"the seed needs one `if {COUNT_GUARD}:` in check_recorded_calls; "
                              "see 'Update the check when the code changes' in SKILL.md")
    lines = check.read_text().splitlines(keepends=True)
    del lines[guards[0].lineno - 1:guards[0].end_lineno]
    check.write_text("".join(lines))
    return read_facts(scratch)


def seeded_replay(scratch):
    """Replay the path TLC finds for the seeded break on real Python: a still
    folder that an interrupted writer left with record.json generation 1
    (model_requests 1) and usage/events.jsonl generation 2 (2 exchanges).
    True when the real bundle refuses it and the same bundle, calling the
    seeded copy's validate_record, exports it."""
    from openrsi_space.client import local_evidence

    # Loaded under the client package's name so its imports resolve as the real module's do.
    spec = importlib.util.spec_from_file_location("openrsi_space.client.seeded_local_check",
                                                  scratch / COVERED_FILES[1])
    seeded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seeded)
    body, put = fixture()
    with tempfile.TemporaryDirectory(prefix="exported-evidence-matches-validated-run-") as temporary:
        folder = Path(temporary)
        put(folder, 1, 2)
        try:
            local_evidence.bundle(folder, body)
        except ValueError as error:
            print(f"  real code:   bundle refused: {error}")
        else:
            raise RuntimeError("the real bundle exported a folder whose transcript does not match its request "
                               "count, so the seeded replay shows nothing. The fixture in check.py no longer "
                               "matches the code.")
        with mock.patch.object(local_evidence, "validate_record", seeded.validate_record):
            try:
                document = local_evidence.bundle(folder, body)
            except ValueError as error:
                print(f"  seeded copy: bundle refused: {error}")
                return False
    print(f"  seeded copy: bundle exported {exchanges(document)} exchanges for a record.json with model_requests 1")
    return exchanges(document) != 1


def prove(facts, java, jar, work):
    """0 when the real code gives every known verdict and both TLC and real
    Python catch the seeded break, 1 when one of them does not, 2 on VACUOUS."""
    seeded = seed_break(REPO, work / "seeded")
    print("Seeded facts: " + show(seeded))
    print("\n[prove] Check that the current code gives the expected result in every case.")
    baseline = True
    for config in CONFIGS:
        print(f"[{config.name}] {config.meaning}")
        broken = run_config(f"prove-{config.name}", model_constants(facts, config), java, jar, work)
        if broken is None:
            return 2
        baseline &= broken != config.holds
    print()
    baseline &= repro() != CONCURRENT.holds
    print("\n[prove] Remove the request count check in a copy. Try to export an unchanged run folder.")
    caught = run_config("prove-seeded-scoped", model_constants(seeded, SCOPED), java, jar, work)
    if caught is None:
        return 2
    caught &= seeded_replay(work / "seeded")
    print("\nPROVE PASSED: The expected results match. TLC and Python both catch the missing count check."
          if baseline and caught else
          "\nPROVE FAILED: " + ("The check missed the missing count check." if baseline
                                else "The current code gives a new result. See SKILL.md."))
    return 0 if baseline and caught else 1


def check_configs(facts, only, java, jar, work):
    status = 0
    for config in CONFIGS:
        if only and config.name != only:
            continue
        print(f"\n[{config.name}] {config.meaning}")
        broken = run_config(config.name, model_constants(facts, config), java, jar, work)
        if broken is None:
            return 2
        if broken:
            status = 1
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--only", choices=[c.name for c in CONFIGS], help="run one case")
    mode.add_argument("--facts", action="store_true", help="show what the check reads from the client")
    mode.add_argument("--repro", action="store_true",
                      help="check what the real code exports when files change after validation")
    mode.add_argument("--prove", action="store_true",
                      help="check the expected results and confirm that TLC and Python catch "
                           "a missing request count check")
    parser.add_argument("--allow-drift", action="store_true",
                        help="run after you confirm the model still matches the changed client code")
    parser.add_argument("--out", type=Path,
                        help="keep TLC output and configs here (default: a temp folder, kept only "
                             "when a run leaves a trace or an error to read)")
    args = parser.parse_args()

    try:
        facts = read_facts(REPO)
    except (OutOfSync, OSError, SyntaxError) as error:
        print(f"OUT OF SYNC: {error}. See 'Update the check when the code changes' in SKILL.md.")
        return 2
    print("Code facts: " + show(facts))
    changed = drift(REPO, SYNC, COVERED_FILES)
    if changed:
        print(f"DRIFT: covered code differs from sync commit {SYNC[:7]}, or cannot be compared with it:\n{changed}")
    if args.facts:
        return 2 if changed else 0
    if changed and not args.allow_drift:
        print("Compare the code change with the model before you rerun with --allow-drift. "
              "See 'Update the check when the code changes' in SKILL.md.")
        return 2
    if args.repro:
        try:
            return 1 if repro() else 0
        except RuntimeError as error:
            print(f"ERROR: {error}")
            return 2

    java, jar = tools()
    work = args.out.resolve() if args.out else Path(tempfile.mkdtemp(prefix="exported-evidence-matches-validated-run-"))
    keep = bool(args.out)
    try:
        work.mkdir(parents=True, exist_ok=True)
        shutil.copy(SPEC, work / SPEC.name)
        status = prove(facts, java, jar, work) if args.prove else check_configs(facts, args.only, java, jar, work)
        keep |= status != 0
    except (OutOfSync, SyntaxError) as error:  # the seed did not apply; TLC has not run
        print(f"OUT OF SYNC: {error}")
        status = 2
    except RuntimeError as error:
        print(f"ERROR: {error}")
        status, keep = 2, True
    if keep:
        print(f"\nTLC output and configs: {work}")
    else:
        shutil.rmtree(work)
        print("\nRemoved temporary TLC output. Use --out DIR to keep it.")
    return status


if __name__ == "__main__":
    sys.exit(main())
