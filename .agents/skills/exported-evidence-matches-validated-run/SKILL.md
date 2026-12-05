---
name: exported-evidence-matches-validated-run
description: Check that exported run evidence matches what validation checked, even when another process replaces the run files during export or the record is a link. Use after changing `bundle`, `_read_and_validate_once`, `_read_export_events` or `attach` in client/local_evidence.py, or `_check_record_metadata`, `_record`, `_check_calls`, `check_recorded_calls` or `recorded_events` in client/local_check.py.
---

# Check that exported run evidence matches what validation checked

The evidence that `remote submit` uploads must come from the exact versions of `record.json` and `usage/events.jsonl` that passed the readiness check.

If the export uses different versions, funding can be granted on evidence that misstates the run. The upload can contain a different number of model exchanges or a different runtime revision without the client detecting the change.

The check is a TLA+ model (`ExportedEvidenceMatchesValidatedRun.tla`) checked with TLC by `check.py`, plus runs of the real `bundle` (`--repro`). TLA+ fits because the question is whether a write to the run folder can land between two reads, and TLC tries every order in a small model.

## When to run the check

Run this check when you change the covered code, add another read of `record.json` or `usage/events.jsonl` for export, or change which path `bundle` takes. `check.py` stops with `DRIFT` when a covered file differs from its pinned SHA-256.

## Run the check

Needs Python 3.11 or later, the client's own minimum (the commands below use 3.12), and, except for `--facts` and `--repro`, a JDK and `tla2tools.jar` v1.7.4 (sha256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`; `check.py` refuses any other jar). Java comes from `JAVA_HOME`, then `/opt/homebrew/opt/openjdk`, then `PATH`; the jar from `TLA2TOOLS_JAR`, then `~/.local/share/tlaplus/tla2tools-1.7.4.jar`.

`check.py` runs everything it executes in a private temp folder that it removes when the run ends: a copy of the jar bytes it hashed, a copy of the model, TLC's configs and state files, a home folder and a temp folder for TLC, and the seeded Python copies of `--prove`. Java inherits only `PATH` and the locale variables from the environment, so `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS` and `JDK_JAVA_OPTIONS` cannot add flags or agents. TLC runs with `user.home` set to the private home folder, whose `.tlaplus/esc.txt` says `NO_STATISTICS`, so it does not report the run to tlapl.us and never reads your own `~/.tlaplus`. In tla2tools 1.7.4 that file is the switch: setting the `util.ExecutionStatisticsCollector.id` property, to any value, turns the report on. TLC also runs with `java.io.tmpdir`, `TMPDIR`, `TEMP` and `TMP` set to the private temp folder, so its copies of the standard modules do not land in the shared temp folder. `java -version` is stopped after 30 seconds and each TLC run after 120 (`ERROR`, exit 2; the log keeps what TLC printed until then).

From the repository root:

```sh
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --facts   # code facts, paths and drift only, no Java
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --repro   # the real bundle on five run folders, no Java
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py           # every configuration
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --prove   # baseline, then four seeded breaks that the check and real Python must both catch
```

Exit 0: the rule holds. Exit 1: the rule breaks (the report names the configuration and the TLC trace file), `--repro` shows the real `bundle` exporting files that validation never read, or `--prove` finds a result that is not the known one or a seeded break that is not caught (`PROVE FAILED`). Exit 2: setup error, `DRIFT`, code the script no longer recognizes (`OUT OF SYNC`), a fixture that no longer drives the code or a TLC run with no clear result (`ERROR`), or a model that cannot reach the states its rule is about (`UNREACHABLE`). `OUT OF SYNC`, `ERROR` and setup messages go to stderr; the report goes to stdout. A copy of each TLC config and each TLC log goes to `--out DIR` (refused when `DIR` is a link to a folder that does not exist), or to a temp folder that is kept, and named in the last line, only when the run ends with exit 1 or 2; a run that removes its temp folder prints no trace file path. Nothing in `DIR` is read or run: a `.tla` file there cannot stand in for a standard module, and a file or link that has the name of a config or log is replaced, not written through. `--repro` works in temp folders; nothing is written to the checkout. It is not part of `make check`.

## The three paths through `bundle`

Every path starts the same way: `_check_record_metadata` reads `record.json` once (`local_evidence.py:114`, `local_check.py:95`). The run folder, not the caller, then picks one path.

| Path | Taken when | Reads after validation |
| --- | --- | --- |
| default | The transcript is UTF-8 text beside the record. CRLF line ends stay here | None. `_read_and_validate_once` reads `usage/events.jsonl` once, checks the count, and returns those events (`local_evidence.py:58-95`, `:107-110`) |
| binary fallback | The locale's text encoding is not UTF-8 (Python 3.12 on Windows without UTF-8 mode, for one), or the text has a bare carriage return or a line of exactly 192 MiB (`:59`, `:64-65`) | `usage/events.jsonl`, a second time (`:103-104`) |
| separate export | `record.json` is a link to a file in another folder, or the record itself has a `record_path` that names another record (`:117-118`) | `record.json` and `usage/events.jsonl`, both a second time (`:120-122`) |

A bare carriage return selects the binary fallback on every locale, UTF-8 macOS and Linux included. What happens next depends on where it sits:

- **Last byte of the file, in place of the final line feed:** the run uploads. `check_recorded_calls` reads bytes and takes the carriage return as trailing JSON whitespace; `_read_export_events` reads text with universal newlines and takes it as the line end. Both pass.
- **Inside one event's JSON whitespace:** `check_recorded_calls` passes. On a still folder the text reread splits the line there and `json.loads` raises, so nothing uploads. If another process replaces the transcript with a clean, `\n`-terminated generation 2 between the two reads, `_read_export_events` reads and uploads generation 2.
- **In place of the line feed between two events:** `check_recorded_calls` itself raises (`Extra data`), so nothing uploads.

So the `concurrent-update` finding below does not need a non-UTF-8 locale. These three were seen by hand on the real `bundle`; `--repro` has no carriage-return case.

## How the check reads the code

`check.py` reads four facts from the code and passes them to the model. Each fact is read only from the exact code shape in this table; any other shape stops the run with `OUT OF SYNC` instead of guessing.

| Fact | Where | Today |
| --- | --- | --- |
| `CheckComparesCount`: `_check_calls` raises when the validated exchanges differ from `usage.model_requests`. FALSE when nothing there reads `len(calls)` | `client/local_check.py:83-84` | TRUE |
| `BinaryFallbackRereadsTranscript`: the `if binary_readiness:` block calls `check_recorded_calls`, then `_read_export_events(record_path, run_id)`, and returns the reread events | `client/local_evidence.py:102-106` | TRUE |
| `SeparateExportRereadsRecord`: the `if separate_export:` block runs `export_path, record = _record(record_path)`, and the document takes `runtime_revision` from that `record` | `client/local_evidence.py:121`, `:127` | TRUE |
| `SeparateExportRereadsTranscript`: the same block runs `_read_export_events(export_path, check['run_id'])` and the document exports those events | `client/local_evidence.py:122`, `:134` | TRUE |

The three reread facts have one known shape each, the code as it is today. A fix gives them a new shape, which reads as `OUT OF SYNC` until `read_facts` learns it.

`check.py` also stops with `OUT OF SYNC` if a step the model takes as given is gone:

- `_check_record_metadata` reads `record.json` once and returns that record and its path (`local_check.py:95`, `:143`).
- `recorded_events` reads only this run's events from `usage/events.jsonl` beside that record (`:54`, `:61`), and `check_recorded_calls` passes them to `_check_calls` (`:90`).
- The default path opens `usage/events.jsonl` once, keeps only this run's events, runs `_check_calls` on them and returns them (`local_evidence.py:58`, `:75`, `:107`, `:110`).
- `_read_export_events` reads only this run's events from `usage/events.jsonl` beside the path it is given (`:39`, `:44`).
- `bundle` builds one document from literal keys, with `run_id` and `models` from `check` (`:125-128`).
- No path compares the request count again after a reread: the reread events get only `validate_exchanges` (`:105`, `:129-130`).
- `attach` uploads the document `bundle` returns, under the SHA-256 of that document (`:155-158`, `:170`).

`--facts` also prints, in plain words, what each path does after validation.

### What the export must match

- `ExportMatchesCheckedFiles`: when evidence is uploaded, the exported events and runtime revision come from the same generation of `usage/events.jsonl` and `record.json` that validation read, and the exported exchange count equals the request count it accepted.

### Which conditions the check covers

- `concurrent-update`: the code facts as read; another process may replace `record.json` or `usage/events.jsonl` while `bundle` runs. With the pinned files the rule breaks (the first finding below).
- `linked-record`: nothing writes the run folder, but on the separate export `record.json` is a link to, or names, a record in another folder. With the pinned files the rule breaks (the second finding below).
- `default-path`: writers allowed, and only the default path. With the pinned files the rule holds: the default path reads each file once.
- `unchanged-folder`: the same code, assuming nothing writes the run folder while `bundle` runs and the files sit in one folder. This is an assumption, not a fix. A pass says readiness and export agree on a still folder, including one an interrupted writer left mixed.
- `fix`: the proposed fix below, with writers and links allowed.

Every configuration whose rule holds (today `default-path`, `unchanged-folder` and `fix`) also runs reachability checks: the model must still reach an upload on each of its paths and, when `CheckComparesCount` is TRUE, a refusal of a folder whose transcript does not match its request count; one that allows writers must also reach an upload after another process replaced a file that validation had read. The report lists each case reached. If the model cannot reach one, the run stops with `UNREACHABLE` and names the case. A broken rule is reported with its trace and needs no reachability check.

`read_facts` only reads the shapes it knows. When `DRIFT` stops a run, reading the change against the model is the real check; `--allow-drift` says you did.

## Two fallback paths can still export files validation never read

The default path used to reread both files. It now reads each file once, so a write during export can no longer change what it uploads (`default-path` holds, and `--repro` case 1 exports the validated files). The two other paths kept the rereads.

### Replacing files after validation changes the export

The shortest trace for `concurrent-update` is on the binary fallback and starts with matching files.

1. The run folder holds `record.json` generation 1 (`usage.model_requests` 1) and `usage/events.jsonl` generation 1 (one complete exchange). The locale's text encoding is not UTF-8.
2. `attach` calls `bundle`, which reads `record.json` generation 1 (`local_evidence.py:114`, `local_check.py:95`).
3. `check_recorded_calls` reads `usage/events.jsonl` generation 1 as bytes: one exchange for one request, so the count check passes (`local_evidence.py:103`, `local_check.py:83-84`).
4. `bundle` keeps the record it read.
5. Another process replaces `usage/events.jsonl` with generation 2 (two exchanges for the same `run_id`).
6. `_read_export_events` opens `usage/events.jsonl` again and keeps generation 2's two exchanges (`local_evidence.py:104`, `:39`).
7. `validate_exchanges` accepts them, because it checks only their shape (`:105`), and `attach` uploads the document (`:155-170`). The rule breaks: two exchanges are uploaded for a record that counts one request.

The separate export has the same gap for both files. A write between `check_recorded_calls` (`:120`) and the rereads (`:121-122`) exports generation 2's runtime revision, its transcript, or both.

### A linked record exports another folder's files with no writer at all

The separate export rereads by following the link or the name, so it can read files that validation never opened.

- `record.json` is a link into another folder: validation reads the transcript beside the link (`:120`). The export reads the transcript beside the link's target (`:121-122`). `tests/test_local_evidence.py` (`test_export_resolves_record_link_before_selecting_log`) expects this.
- The record names another record: validation checks the record it was given. The export follows `record_path` to the other record and takes its runtime revision and the transcript beside it (`local_check.py:37-44`).

### What `--repro` shows on the real code

`--repro` runs the real `bundle` on temp run folders. It wraps the count check so that it can note what validation read and put replacement files in place (temp file and rename) the moment the check passes. A case that replaces files first runs untouched and must export generation 1; `bundle` must also validate once, on the path the case names. If not, the fixture no longer matches the code and the run stops with `ERROR` (exit 2). With the pinned files:

| Case | Validation read | Export holds |
| --- | --- | --- |
| 1. Default path, both files replaced right after the count check | 1 request, 1 exchange, revision 1 | 1 exchange, revision 1 (matches) |
| 2. Binary fallback, transcript replaced after validation | 1 request, 1 exchange, revision 1 | 2 exchanges, revision 1 |
| 3. Separate export through a link, both files replaced after validation | 1 request, 1 exchange, revision 1 | 2 exchanges, revision 2 |
| 4. Separate export, `record.json` links into another folder, nothing replaced | 1 request, 1 exchange, revision 1 | 2 exchanges, revision 1 |
| 5. Separate export, the record names another record, nothing replaced | 1 request, 1 exchange, revision 1 | 2 exchanges, revision 2 |

Case 2 stands in for a non-UTF-8 locale by opening text files as Latin-1, the same way `tests/test_local_evidence.py` does. In cases 2 and 4 `bundle` uploads a record and transcript pairing that readiness itself rejects.

In the `fix` configuration every path exports the record and the events that validation read, and nothing is opened a second time. When both files change together, their counts can still agree, so an export-time count check would miss the replacement.

## Read the result

Read the `.out` trace file the report names for each broken rule. It lists the shortest path to the break: each state is numbered, names the model action that led to it, and gives every variable's value after that step. Each action in `ExportedEvidenceMatchesValidatedRun.tla` cites the code it stands for. Then decide:

- **Real bug**: every step on the path is something the code can do, and each step cites the code that does it. Report it with the path in the code's words, and replay it with `--repro`. Do not weaken the rule or the model to make it pass.
- **Modeling error**: a step on the path is something the code cannot do (for example, a read the code does not make, or a write the model lets land inside one read). Fix the model's action and its code citation, then run again.

## Update the check when the code changes

1. `check.py` stops with `DRIFT`. Read the changed code. Map each changed step to the model action that cites it.
2. If a code fact changed meaning, update `read_facts` in `check.py`, and keep each fact tied to exact shapes in the code. If `check.py` says `OUT OF SYNC`, a step the model relies on moved or is gone: change the model, not the check.
3. Run `check.py --allow-drift` and `check.py --prove --allow-drift`. `--prove` passes only if every configuration gives its known verdict on the real code, every `--repro` case gives its known result, and each seeded break is caught twice.
4. Move the pins forward only after you confirm that the model describes the new code: put each covered file's new SHA-256 (`shasum -a 256 FILE`) in `COVERED_FILES` in `check.py` and in the table below. Update the line numbers here and in `ExportedEvidenceMatchesValidatedRun.tla`.

The pins are SHA-256 digests of file contents, not a commit, so they still match after a squash merge or a rebase.

### The seeded breaks

Each seed deletes one readiness step from a scratch copy of the covered files, which is still runnable Python. Then two things must happen.

- `check.py` must notice. Either it reads changed facts from the copy and TLC breaks the `unchanged-folder` run on them, or it refuses the copy as `OUT OF SYNC`. Reading the same facts as the real code is a miss, and so is a TLC run that holds on the changed facts (it runs the rule alone, with no reachability checks, so it cannot end as `UNREACHABLE`).
- Real Python must agree, on a still folder with `record.json` generation 1 and `usage/events.jsonl` generation 2: the real `bundle` refuses it, and the copy's `bundle` exports 2 exchanges for 1 recorded request.

Each miss prints a `MISSED` line and the run ends with `PROVE FAILED` (exit 1), which names every missed seed and also says so when the baseline changed.

| Seed | Step deleted from the copy | How `check.py` notices | Replayed on |
| --- | --- | --- | --- |
| 1 | The count check in `_check_calls` (`if len(calls) != data['usage']['model_requests']`) | `CheckComparesCount` reads FALSE and TLC breaks `unchanged-folder` | default path |
| 2 | `_check_calls(data, events, models)` on the default path | `OUT OF SYNC` | default path |
| 3 | `check_recorded_calls(record_path, data, models)` in the binary fallback | `OUT OF SYNC` | binary fallback |
| 4 | `check_recorded_calls(record_path, data, check['models'])` in the separate export | `OUT OF SYNC` | separate export through a link |

If a seeded step is no longer in the code, `--prove` stops with `OUT OF SYNC`: change that seed in `SEEDS` to remove the step in its new shape.

### When the fix lands

The reread facts stop matching their known shape and `check.py` says `OUT OF SYNC`. Teach `read_facts` the fixed shape and let it read those facts as FALSE. Then `concurrent-update` and `linked-record` hold with their reachability checks, `--repro` stops reproducing, and `--prove` reports that the baseline changed: set `CONCURRENT` and `LINKED` to hold and each `Case` to match in `check.py`, and move the findings here to history. Seed 1 breaks `unchanged-folder` before and after the fix.

## Code and cases covered

| File in openrsi-space | Pinned SHA-256 | Covered |
| --- | --- | --- |
| `src/openrsi_space/client/local_evidence.py` | `df957fd14336059a7d6d9f2fe6a395dfd9e497bf9d2087de54df138066bb25a1` | `bundle`, `_read_and_validate_once`, `_read_export_events`, `attach` (calls `bundle`, uploads the document under its SHA-256) |
| `src/openrsi_space/client/local_check.py` | `087372cc26640c40082f797a97d98ecdaa2d6d6d7e1d7b730be9842cabc9bdb9` | `_check_record_metadata`, `_record`, `_check_calls`, `check_recorded_calls`, `recorded_events` |

Bounds: 2 generations of each file, any starting mix of them, one `bundle` call on any one of the three paths, each file replaced at most once while it runs.

Assumptions: a read sees a file before or after a write, never a mix (writers replace a file whole, as `write_json` does at `common.py:59-63`; a torn line makes `json.loads` raise, which stops `bundle`); `run.json` is not replaced (the model folds its read into reading `record.json`); every generation shares the run's `run_id`, models, source, problem and budget cap, so the readiness checks other than the count pass for each; in `linked-record` the other folder's files can hold any generation.

Left out: who rewrites a run folder after the run ended and how often (the model says what happens if anything does); generations with equal request counts but different bytes (readiness accepts such a mix, and the model treats whatever it read as the validated generation); the text of the events (on a non-UTF-8 locale the binary fallback validates the bytes as UTF-8 and exports them decoded with the locale's encoding, so non-ASCII text can differ with no writer at all; seen by hand with Latin-1, not checked here); the earlier readiness check in `check_submission` and `attach`'s reuse of evidence already uploaded (`pending_request`, `local_check['local_evidence']`), which upload nothing new; the 192 MiB and 6000-event limits, which only refuse; server-side screening of the uploaded evidence. A pass covers this model at these bounds, not the whole client.

Tool: TLC v1.7.4, one worker, run on OpenJDK 27 with the pinned files. `concurrent-update` breaks after 100 distinct states with a 7-state trace and `linked-record` after 62 with a 6-state trace; `default-path` explores 33 distinct states (depth 8), `unchanged-folder` 54 (depth 6) and `fix` 99 (depth 8); the seeded `unchanged-folder` run breaks after 62 distinct states with a 6-state trace. The whole run and `--prove` each take about 11 seconds on a 10-core Mac. The findings were read from the TLC traces and replayed on the real code with `--repro`.
