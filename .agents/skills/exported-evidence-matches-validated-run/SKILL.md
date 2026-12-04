---
name: exported-evidence-matches-validated-run
description: Check that exported run evidence matches what validation checked, even when another process replaces the run files during export. Use after changing `bundle` or `attach` in client/local_evidence.py, or `validate_record`, `_record`, `check_recorded_calls` or `recorded_events` in client/local_check.py.
---

# Check that exported run evidence matches what validation checked

The evidence that `remote submit` uploads must come from the exact versions of `record.json` and `usage/events.jsonl` that passed the readiness check.

If the export uses different versions, funding can be granted on evidence that misstates the run. The upload can contain a different number of model exchanges or a different runtime revision without the client detecting the change.

The check is a TLA+ model (`ExportedEvidenceMatchesValidatedRun.tla`) checked with TLC by `check.py`, plus a run of the real `bundle` (`--repro`). TLA+ fits because the question is whether a write to the run folder can land between two reads, and TLC tries every order in a small model.

## When to run the check

Run this check when you change the covered code, add another read of `record.json` or `usage/events.jsonl` for export, or change what `validate_record` returns. `check.py` stops with `DRIFT` when a covered file differs from the sync commit.

## Run the check

Needs Python 3.12 and, except for `--facts` and `--repro`, a JDK and `tla2tools.jar` v1.7.4 (sha256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`, the same pin as the pstack statechart skill; `check.py` refuses any other jar). Java comes from `JAVA_HOME`, then `/opt/homebrew/opt/openjdk`, then `PATH`; the jar from `TLA2TOOLS_JAR`, then `~/.local/share/tlaplus/tla2tools-1.7.4.jar`. From the repository root:

```sh
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --facts   # code facts and drift only, no Java
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --repro   # the real bundle with files replaced after validation, no Java
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py           # every configuration
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --prove   # baseline, then a seeded break that TLC and real Python must both catch
```

Exit 0: the rule holds. Exit 1: the rule breaks (the report names the configuration and the TLC trace file), or `--repro` shows the real `bundle` exporting files readiness never validated. Exit 2: setup error, `DRIFT`, code the script no longer recognizes (`OUT OF SYNC`), a `--repro` control run that fails (`ERROR`), or a model that cannot reach the states its rule is about (`VACUOUS`). TLC output goes to `--out DIR`, or to a temp folder that is kept, and named in the last line, only when the run leaves a trace or an error to read; `--repro` works in a temp folder; nothing is written to the checkout. It is not part of `make check`.

## How the check reads the code

`check.py` reads four facts from the code and passes them to the model, so a code change changes the model without a hand edit. Each fact is read only from the exact code shapes in this table; any other shape stops the run with `OUT OF SYNC` instead of guessing.

| Fact | Where | Today |
| --- | --- | --- |
| `BundleValidatesFirst`: `bundle` starts with `check = validate_record(Path(path), body)`. FALSE when `bundle` never calls it | `client/local_evidence.py:19` | TRUE |
| `CheckComparesCount`: readiness raises when the retained exchanges differ from `usage.model_requests`. FALSE when nothing reads `len(calls)` | `check_recorded_calls`, `client/local_check.py:80-82` | TRUE |
| `BundleRereadsRecord`: `bundle` reopens `record.json` by path with `_record(Path(check['record_path']))` and takes `runtime_revision` from that `record`. FALSE only when `bundle` never calls `_record` and `runtime_revision` reads `check['...']`, a value `validate_record` returned | `client/local_evidence.py:20`, `:47` | TRUE |
| `BundleRereadsTranscript`: `bundle`'s only `with` block reopens `record_path.parent / 'usage/events.jsonl'` and fills the exported `events`. FALSE only when `bundle` has no `with` block and the document's `events` is exactly `check['...']` | `client/local_evidence.py:23-44`, `:48` | TRUE |

A reread fact never reads FALSE because a read went missing: a read moved into a helper matches neither shape and is `OUT OF SYNC`. So is a FALSE reread fact in a `bundle` that does not call `validate_record` first (the `ASSUME` in the model), and a `**` entry in the document, which could replace any field. It also stops with `OUT OF SYNC` if a step the model takes as given is gone: `validate_record` reads `record.json` once and then checks the transcript beside it (`local_check.py:87`, `:128`) and returns the path it read (`:132`); `recorded_events` reads only this run's events from `usage/events.jsonl` beside that record (`:55-63`); `bundle` keeps only `check['run_id']` events (`local_evidence.py:28`), builds one document from literal keys with `run_id` and `models` from `check` (`:45-48`), checks the exported events only with `validate_exchanges` (`:49-50`) and reads no request count; `attach` passes the document `bundle` returns to `digest` (`:73-74`).

Not read by `check.py`, so confirm it by hand when `attach` changes: the upload itself (`:85`, `solver_fetch(..., document=document)`) sends that same document, unchanged since `digest(document)`.

### What the export must match

- `ExportMatchesCheckedFiles`: when evidence is uploaded, `validate_record` passed, the exported events and runtime revision come from the same generation of `usage/events.jsonl` and `record.json` that it read, and the exported exchange count equals the request count it accepted.

### Which conditions the check covers

- `concurrent-update`: the code facts as read; another process may replace `record.json` or `usage/events.jsonl` while `bundle` runs. At the sync commit the rule breaks (the finding below).
- `scoped`: the same code, assuming nothing writes the run folder while `bundle` runs. This is an assumption, not a fix. A pass says readiness and export agree on a still folder, including one an interrupted writer left mixed.
- `fix`: the proposed fix below, with writers allowed.

Every configuration whose rule holds (today `scoped` and `fix`) also confirms, with reach guards, that the model still reaches an upload and a readiness rejection of a folder whose transcript does not match its request count; one that allows writers also reaches an upload after a writer replaced a file that validation had read. If it cannot, the run stops with `VACUOUS`. A broken rule is reported with its trace and needs no reach guard.

A recognizer only reads the shapes it knows. When `DRIFT` stops a run, reading the change against the model is the real check; `--allow-drift` says you did.

## Replacing files after validation can change the export

The shortest trace for `ExportMatchesCheckedFiles` starts with matching files.

1. The run folder holds `record.json` generation 1 (`usage.model_requests` 1) and `usage/events.jsonl` generation 1 (one complete exchange).
2. `attach` calls `bundle`, which calls `validate_record`. It reads `record.json` generation 1 (`local_check.py:87`).
3. `check_recorded_calls` reads `usage/events.jsonl` generation 1: one exchange for one request, so readiness passes (`:128`, `:80-82`).
4. `bundle` reopens `record.json` by path and gets generation 1 (`local_evidence.py:20`).
5. Another process replaces `usage/events.jsonl` with generation 2 (two exchanges for the same `run_id`).
6. `bundle` reopens `usage/events.jsonl` by path and keeps generation 2's two exchanges (`:23-44`).
7. `validate_exchanges` accepts them, because it checks only their shape (`:49-50`), and `attach` uploads the document (`:73-100`). The rule breaks.

A write anywhere between steps 3 and 6 does the same: replacing `record.json` before step 4 exports generation 2's runtime revision, and replacing both files exports a whole coherent generation 2.

`--repro` replays this on the real `bundle`: it writes generation 1 to a temp folder, wraps `validate_record` so that generation 2 is put in place (temp file and rename) the moment it returns, and reads what `bundle` exported. The first case replaces nothing and is the control: `bundle` must call `validate_record` once and export generation 1. If it refuses or exports anything else, the fixture no longer matches the code and the run stops with `ERROR` (exit 2) instead of reporting a result. At the sync commit:

- With the original files, the export contains one exchange and uses the first runtime revision.
- With both files replaced, the export contains two exchanges and uses the second runtime revision.
- With only the transcript replaced, the export contains two exchanges and uses the first runtime revision.

In the last case `bundle` uploads a record and transcript pairing that readiness itself rejects.

In the `fix` configuration, `validate_record` returns the record and the events it validated. `check_recorded_calls` already reads those events through `recorded_events`. `bundle` builds the document from the returned values without reopening the files. When both files change together, their counts can still agree, so an export-time count check would miss the replacement.

## Read the result

Read each TLC trace with the pstack `/statechart` skill: it gives the shortest path to each broken rule in plain words, and draws the whole chart when the rule holds. Its first run may install Java and TLC by itself; where that install is not allowed, point it at the installed JDK and jar, or read the `.out` file directly (each state is numbered and names the action that led to it). Then decide:

- **Real bug**: every step on the path is something the code can do, and each step cites the code that does it. Report it with the path in the code's words, and replay it with `--repro`. Do not weaken the rule or the model to make it pass.
- **Modeling error**: a step on the path is something the code cannot do (for example, a read the code does not make, or a write the model lets land inside one read). Fix the model's action and its code citation, then run again.

## Update the check when the code changes

1. `check.py` stops with `DRIFT`. Read the changed code. Map each changed step to the model action that cites it.
2. If a code fact changed meaning, update `read_facts` in `check.py`, and keep each fact tied to exact shapes in the code. If `check.py` says `OUT OF SYNC`, a step the model relies on moved or is gone: change the model, not the check.
3. Run `check.py --allow-drift` and `check.py --prove --allow-drift`. `--prove` passes only if every configuration gives its known verdict on the real code (`concurrent-update` breaks; `scoped` and `fix` hold with every reach guard reached), `--repro` reproduces the finding, and the seeded break is caught twice. The seed is a scratch copy of `local_check.py` with the count check (`if len(calls) != usage['model_requests']`) deleted from `check_recorded_calls`, which is still runnable Python. TLC must break the `scoped` run on the facts read from that copy. Real Python must agree on the folder TLC's trace starts from, a still folder with `record.json` generation 1 and `usage/events.jsonl` generation 2: the real `bundle` refuses it, and the same `bundle` calling the scratch copy's `validate_record` exports 2 exchanges for 1 recorded request. When the fix lands, the reread facts read FALSE if the fix has the shapes in the table (if not, `OUT OF SYNC`: teach `read_facts` the new shape), `concurrent-update` holds with its reach guards, `--repro` stops reproducing, and `--prove` reports that the baseline changed: set `CONCURRENT` to hold in `check.py` and move the finding here to history. The seed breaks `scoped` before and after the fix. If `check_recorded_calls` no longer has that count check, `--prove` stops with `OUT OF SYNC`: change `seed_break` to remove the readiness step in the new shape.
4. Move the sync commit forward only after you confirm that the model describes the code at the new commit. Update the line numbers here and in `ExportedEvidenceMatchesValidatedRun.tla`.

## Code and cases covered

| Repo | Sync commit | Covered |
| --- | --- | --- |
| openrsi-space | `3860f0b194afcce7d3c3455cfddfdc222bf7ab7b` | `client/local_evidence.py` `bundle`, `attach` (calls `bundle`, uploads `digest(document)`); `client/local_check.py` `validate_record`, `_record`, `check_recorded_calls`, `recorded_events` |

Bounds: 2 generations of each file, any starting mix of them, one `bundle` call, each file replaced at most once while it runs.

Assumptions: a read sees a file before or after a write, never a mix (writers replace a file whole, as `write_json` does at `common.py:57-61`; a torn line makes `json.loads` raise, which stops `bundle`); `run.json` is not replaced (the model folds its read into reading `record.json`); every generation shares the run's `run_id`, models, source, problem and budget cap, so the readiness checks other than the count pass for each.

Left out: who rewrites a run folder after the run ended and how often (the model says what happens if anything does); generations with equal request counts but different bytes (readiness accepts such a mix, and the model treats whatever it read as the validated generation); the earlier readiness check in `check_submission` and `attach`'s reuse of evidence already uploaded (`pending_request`, `local_check['local_evidence']`), which upload nothing new; the 192 MiB and 6000-event limits, which only refuse; server-side screening of the uploaded evidence. A pass covers this model at these bounds, not the whole client.

Tool: TLC v1.7.4, one worker, run on OpenJDK 27 at the sync commit. `concurrent-update` breaks after 38 distinct states with a 7-state trace; `scoped` explores 18 distinct states (depth 6) and `fix` 33 (depth 8); the seeded `scoped` run breaks after 22 distinct states with a 6-state trace. The whole run and `--prove` each take about 6 seconds on a 10-core Mac. The finding was read with `/statechart`, pointed at the installed JDK and jar, and replayed on the real code with `--repro`.
