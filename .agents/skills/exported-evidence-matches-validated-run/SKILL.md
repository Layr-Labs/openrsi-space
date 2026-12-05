---
name: exported-evidence-matches-validated-run
description: Check that exported run evidence matches what validation checked, even when another process replaces the run files during export or the record is a link. Use after changing `bundle`, `_read_and_validate_once`, `_text_event` or `attach` in client/local_evidence.py, or `_check_record_metadata`, `_record` or `_check_calls` in client/local_check.py.
---

# Check that exported run evidence matches what validation checked

The evidence that `remote submit` uploads must come from the exact versions of `record.json` and `usage/events.jsonl` that passed the readiness check.

If the export uses different versions, funding can be granted on evidence that misstates the run. The upload can contain a different number of model exchanges or a different runtime revision without the client detecting the change.

The check is a TLA+ model (`ExportedEvidenceMatchesValidatedRun.tla`) checked with TLC by `check.py`, plus runs of the real `bundle` (`--repro`). TLA+ fits because the question is whether a write to the run folder can land between two reads, and TLC tries every order in a small model.

## When to run the check

Run this check when you change the covered code, add another read of `record.json` or `usage/events.jsonl` for export, or change how `bundle` treats a kind of run folder. `check.py` stops with `DRIFT` when a covered file differs from its pinned SHA-256.

## Run the check

Needs Python 3.11 or later, the client's own minimum (the commands below use 3.12), and, except for `--facts` and `--repro`, a JDK and `tla2tools.jar` v1.7.4 (sha256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`; `check.py` refuses any other jar). Java comes from `JAVA_HOME`, then `/opt/homebrew/opt/openjdk`, then `PATH`; the jar from `TLA2TOOLS_JAR`, then `~/.local/share/tlaplus/tla2tools-1.7.4.jar`.

`check.py` runs everything it executes in a private temp folder that it removes when the run ends: a copy of the jar bytes it hashed, a copy of the model, TLC's configs and state files, a home folder and a temp folder for TLC, and the seeded Python copies of `--prove`. Java inherits only `PATH` and the locale variables from the environment, so `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS` and `JDK_JAVA_OPTIONS` cannot add flags or agents. TLC runs with `user.home` set to the private home folder, whose `.tlaplus/esc.txt` says `NO_STATISTICS`, so it does not report the run to tlapl.us and never reads your own `~/.tlaplus`. In tla2tools 1.7.4 that file is the switch: setting the `util.ExecutionStatisticsCollector.id` property, to any value, turns the report on. TLC also runs with `java.io.tmpdir`, `TMPDIR`, `TEMP` and `TMP` set to the private temp folder, so its copies of the standard modules do not land in the shared temp folder. `java -version` is stopped after 30 seconds and each TLC run after 120 (`ERROR`, exit 2; the log keeps what TLC printed until then).

From the repository root:

```sh
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --facts   # code facts, kinds of run folder and drift only, no Java
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --repro   # the real bundle on five run folders, no Java
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py           # every configuration
python3.12 .agents/skills/exported-evidence-matches-validated-run/check.py --prove   # baseline, then three reread controls, then three seeded breaks that the check and real Python must both catch
```

Exit 0: the rule holds. Exit 1: the rule breaks (the report names the configuration and the TLC trace file), `--repro` shows the real `bundle` exporting files that validation never read, or `--prove` finds the rule broken, or a reread control or a seeded break that is not caught (`PROVE FAILED`). Exit 2: setup error, `DRIFT`, code the script no longer recognizes (`OUT OF SYNC`), a fixture that no longer drives the code or a TLC run with no clear result (`ERROR`), or a model that cannot reach the states its rule is about (`UNREACHABLE`). `OUT OF SYNC`, `ERROR` and setup messages go to stderr; the report goes to stdout. A copy of each TLC config and each TLC log goes to `--out DIR` (refused when `DIR` is a link to a folder that does not exist), or to a temp folder that is kept, and named in the last line, only when the run ends with exit 1 or 2; a run that removes its temp folder prints no trace file path. Nothing in `DIR` is read or run: a `.tla` file there cannot stand in for a standard module, and a file or link that has the name of a config or log is replaced, not written through. `--repro` works in temp folders; nothing is written to the checkout. It is not part of `make check`.

## One pass for every kind of run folder

`bundle` reads `record.json` once, through `_check_record_metadata` (`local_evidence.py:98`, `local_check.py:97`), and `usage/events.jsonl` once, in `_read_and_validate_once` (`local_evidence.py:101`, `:55`). It builds the document from that record and those events (`:102-109`) and opens neither file again.

A run folder is of one of three kinds. The names are those of the three paths `bundle` once took, two of which read the files a second time (see the history below).

| Kind | The run folder | What the one pass does |
| --- | --- | --- |
| default | The transcript is UTF-8 text beside the record. CRLF line ends belong here | Reads the transcript, checks the request count, and returns those events (`local_evidence.py:55-94`) |
| binary | The locale's text encoding is not UTF-8 (Python 3.12 on Windows without UTF-8 mode, for one), or the transcript has a bare carriage return or a line of exactly 192 MiB | The same. The pass opens the file as bytes (`:55`), so no locale or newline setting changes what it reads |
| separate | `record.json` is a link to a file in another folder, or the record itself has a `record_path` that names another record | The same, on the record the link leads to and the transcript beside that record. `_record` resolves a link before it reads (`local_check.py:36`, `:45`), and `bundle` follows no `record_path` in the record it gets back |

The pass still refuses a transcript that a UTF-8 text read would not see as the same lines. `_text_event` parses each line as strict UTF-8 text and splits it at a bare carriage return, as text mode does (`local_evidence.py:38-48`). A line it refuses is parsed again as bytes, from memory, so that a readiness error comes first (`:63-67`). A bare carriage return has three outcomes:

- **Last byte of the file, in place of the final line feed:** the run uploads.
- **Inside one event's JSON whitespace:** readiness passes, then `bundle` raises `json.JSONDecodeError`. Nothing uploads.
- **In place of the line feed between two events:** readiness raises (`Extra data`). Nothing uploads.

`tests/test_local_evidence.py` covers all three (`test_carriage_returns_do_not_reopen_the_log`, `test_bare_carriage_returns_do_not_split_readiness_records`). `--repro` has no carriage-return case.

## How the check reads the code

`check.py` reads four facts from the code and passes them to the model. Each fact is read only from the exact code shape in this table; any other shape stops the run with `OUT OF SYNC` instead of guessing.

| Fact | Where | Today |
| --- | --- | --- |
| `CheckComparesCount`: `_check_calls` raises when the validated exchanges differ from `usage.model_requests`. FALSE when nothing there reads `len(calls)` | `client/local_check.py:85-86` | TRUE |
| `BinaryFallbackRereadsTranscript`: FALSE when `_read_and_validate_once` opens `usage/events.jsonl` once, as bytes, runs `_check_calls` on the events it read and returns them | `client/local_evidence.py:55`, `:91`, `:94` | FALSE |
| `SeparateExportRereadsRecord`: FALSE when `bundle` calls `_check_record_metadata` once, assigns `record` once, and the document takes `runtime_revision` from that `record` | `client/local_evidence.py:98`, `:104` | FALSE |
| `SeparateExportRereadsTranscript`: FALSE when `bundle` calls `_read_and_validate_once` once, assigns `events` once, and the document exports those events | `client/local_evidence.py:101`, `:109` | FALSE |

The three reread facts have one known shape each, the code as it is today, and it reads as FALSE. `check.py` knows no shape that reads as TRUE: a reread in any form stops the run with `OUT OF SYNC`. The model keeps the TRUE side of each switch to say what a reread would do, and `--prove` sets each one to TRUE to confirm that TLC still breaks the rule on it (the reread controls below).

`check.py` also stops with `OUT OF SYNC` if a step the model takes as given is gone:

- `_record` resolves a link before each read of a record and returns the path it read (`local_check.py:36-37`, `:45-46`, `:49`), so the transcript beside that path is the record's own.
- `_check_record_metadata` reads `record.json` once, through `_record` and with no read of its own, assigns `path` and `record` once, and has one `return`, of that record and its path (`:97`, `:145`).
- `_check_calls` validates the exchanges it is given and returns them (`:84`, `:87`).
- The one pass keeps only this run's events (`local_evidence.py:70`).
- `_read_and_validate_once` has the six statements it has today: two that set up, the pass over the open transcript, the count check, an `if` that only raises the export error, and its one `return`, of the events the count check saw (`:52-94`).
- `bundle` has the eight statements it has today: read the record, check its usage, run the one pass, build one document from literal keys with `run_id` and `models` from `check`, check its size in an `if` that only raises, add the events, and return it in its one `return` (`:98-110`).
- `_read_and_validate_once` and `bundle` call only the names they call today (`ONCE_CALLS` and `BUNDLE_CALLS` in `check.py`), so no helper can read a run file again.
- `attach` uploads the document `bundle` returns, under the SHA-256 of that document (`:130-133`, `:145`).

`--facts` also prints, in plain words, what the one pass does with each kind of run folder.

### What the export must match

- `ExportMatchesCheckedFiles`: when evidence is uploaded, the exported events and runtime revision come from the same generation of `usage/events.jsonl` and `record.json` that validation read, and the exported exchange count equals the request count it accepted.

### Which conditions the check covers

The rule holds in all four.

- `concurrent-update`: another process may replace `record.json` or `usage/events.jsonl` while `bundle` runs, and `record.json` may be a link to, or name, a record in another folder.
- `linked-record`: nothing writes the run folder, but `record.json` is a link to, or names, a record in another folder.
- `default-path`: writers allowed, and only the default kind of run folder.
- `unchanged-folder`: nothing writes the run folder while `bundle` runs and the files sit in one folder. A pass says readiness and export agree on a still folder, including one an interrupted writer left mixed.

A link changes what the model can reach only when a reread follows it. With the three reread facts FALSE, `linked-record` explores the same states as `unchanged-folder`. It stays because two of the reread controls break in it.

Every configuration also runs reachability checks: the model must still reach an upload for each of its kinds of run folder and, when `CheckComparesCount` is TRUE, a refusal of a folder whose transcript does not match its request count; one that allows writers must also reach an upload after another process replaced a file that validation had read. The report lists each case reached. If the model cannot reach one, the run stops with `UNREACHABLE` and names the case. A broken rule is reported with its trace and needs no reachability check.

`read_facts` only reads the shapes it knows. When `DRIFT` stops a run, reading the change against the model is the real check; `--allow-drift` says you did.

## What `--repro` shows on the real code

`--repro` runs the real `bundle` on temp run folders. It wraps the count check so that it can note what validation read and put replacement files in place (temp file and rename) the moment the check passes. A case that replaces files first runs untouched and must export generation 1; `bundle` must also run the count check exactly once. If not, the fixture no longer matches the code and the run stops with `ERROR` (exit 2). With the pinned files every export matches:

| Case | Validation read | Export holds |
| --- | --- | --- |
| 1. Default folder, both files replaced right after the count check | 1 request, 1 exchange, revision 1 | 1 exchange, revision 1 |
| 2. Non-UTF-8 locale, transcript replaced right after the count check | 1 request, 1 exchange, revision 1 | 1 exchange, revision 1 |
| 3. `record.json` is a link, both files replaced right after the count check | 1 request, 1 exchange, revision 1 | 1 exchange, revision 1 |
| 4. `record.json` links into another folder, and each folder has its own transcript, nothing replaced | 1 request, 1 exchange, revision 1 | 1 exchange, revision 1 |
| 5. The record names another record, nothing replaced | 1 request, 1 exchange, revision 1 | 1 exchange, revision 1 |

Case 2 stands in for a non-UTF-8 locale by opening text files as Latin-1, the same way `tests/test_local_evidence.py` does. In case 4 the folder with the link holds a transcript of 2 exchanges, and in case 5 the record that the first one names counts 2 requests and has runtime revision 2. Neither is read.

When both files change together, their counts can still agree, so an export-time count check would miss the replacement. Reading each file once does not.

## Read the result

Read the `.out` trace file the report names for each broken rule. It lists the shortest path to the break: each state is numbered, names the model action that led to it, and gives every variable's value after that step. Each action in `ExportedEvidenceMatchesValidatedRun.tla` cites the code it stands for. Then decide:

- **Real bug**: every step on the path is something the code can do, and each step cites the code that does it. Report it with the path in the code's words, and replay it with `--repro`. Do not weaken the rule or the model to make it pass.
- **Modeling error**: a step on the path is something the code cannot do (for example, a read the code does not make, or a write the model lets land inside one read). Fix the model's action and its code citation, then run again.

## Update the check when the code changes

1. `check.py` stops with `DRIFT`. Read the changed code. Map each changed step to the model action that cites it.
2. If a code fact changed meaning, update `read_facts` in `check.py`, and keep each fact tied to exact shapes in the code. If `check.py` says `OUT OF SYNC`, a step the model relies on moved or is gone: change the model, not the check. The one exception is a new call in `_read_and_validate_once` or `bundle` that reads no run file: add its name to `ONCE_CALLS` or `BUNDLE_CALLS`.
3. Run `check.py --allow-drift` and `check.py --prove --allow-drift`. `--prove` passes only if the rule holds for the real code in every configuration and every `--repro` case, TLC breaks the rule on every reread control, and each seeded break is caught twice.
4. Move the pins forward only after you confirm that the model describes the new code: put each covered file's new SHA-256 (`shasum -a 256 FILE`) in `COVERED_FILES` in `check.py` and in the table below. Update the line numbers here and in `ExportedEvidenceMatchesValidatedRun.tla`.

The pins are SHA-256 digests of file contents, not a commit, so they still match after a squash merge or a rebase.

### The reread controls

A pass with the three reread facts FALSE must not come from a model that cannot see a reread. `--prove` sets one fact at a time to TRUE, leaves the code alone, and TLC must break the rule in the configuration named here. One that holds prints `MISSED` and ends the run with `PROVE FAILED`.

| Fact set to TRUE | Configuration | The break |
| --- | --- | --- |
| `BinaryFallbackRereadsTranscript` | `concurrent-update` | Another process replaces the transcript between validation and the reread |
| `SeparateExportRereadsRecord` | `linked-record` | The reread follows the link or the name to a record validation never read |
| `SeparateExportRereadsTranscript` | `linked-record` | The reread takes the transcript beside that other record |

### The seeded breaks

Each seed deletes one readiness step from a scratch copy of the covered files, which is still runnable Python. Then two things must happen.

- `check.py` must notice. Either it reads changed facts from the copy and TLC breaks the `unchanged-folder` run on them, or it refuses the copy as `OUT OF SYNC`. Reading the same facts as the real code is a miss, and so is a TLC run that holds on the changed facts (it runs the rule alone, with no reachability checks, so it cannot end as `UNREACHABLE`).
- Real Python must agree, on still folders in which `record.json` counts 1 request and the transcript beside it holds 2 exchanges: the real `bundle` refuses each folder, and the copy's `bundle` exports it.

Each miss prints a `MISSED` line and the run ends with `PROVE FAILED` (exit 1), which names every missed seed and also says so when the rule broke on the real code.

| Seed | Step deleted from the copy | How `check.py` notices | Replayed on | The copy exports |
| --- | --- | --- | --- | --- |
| 1 | The count check in `_check_calls` (`if len(calls) != data['usage']['model_requests']`) | `CheckComparesCount` reads FALSE and TLC breaks `unchanged-folder` | One folder of each kind | 2 exchanges for 1 request |
| 2 | `_check_calls(data, events, models)` in `_read_and_validate_once` | `OUT OF SYNC` | One folder of each kind | 2 exchanges for 1 request |
| 3 | `path = path.resolve()` in `_record` | `OUT OF SYNC` | A folder whose `record.json` is a link, with a transcript of 1 exchange beside the link | 1 exchange: the transcript beside the link, not the record's own |

Seed 3 does not break `ExportMatchesCheckedFiles`: the copy still exports what it validated. It validates the wrong transcript, which the model does not describe, so only the `OUT OF SYNC` shape and real Python catch it.

If a seeded step is no longer in the code, `--prove` stops with `OUT OF SYNC`: change that seed in `SEEDS` to remove the step in its new shape.

## History: the two rereads this check found

`bundle` once took one of three paths, and two of them read the run files a second time after validation.

- **Binary fallback** (a non-UTF-8 locale, a bare carriage return, or a line of exactly 192 MiB): validation read `usage/events.jsonl` as bytes, then the export opened it again as text and checked only the shape of what it read. A write between the two reads uploaded two exchanges for a record that counts one request. On a non-UTF-8 locale the second read also decoded with the locale's encoding, so non-ASCII text changed with no writer at all.
- **Separate export** (`record.json` is a link into another folder, or names another record): validation read the transcript beside the link, then the export ran `_record` again and read the record and transcript beside the link's target, or the record that the first one named. It exported files validation never opened, with no writer at all.

With that code `concurrent-update` broke after 100 distinct states (a 7-state trace) and `linked-record` after 62 (a 6-state trace), and `--repro` cases 2 to 5 exported 2 exchanges or runtime revision 2 where validation had read 1. The fix removed both paths: `_record` resolves a link before it reads, and `bundle` reads each file once, as bytes. The three reread switches in the model, and the reread controls, are what remains of the two paths.

## Code and cases covered

| File in openrsi-space | Pinned SHA-256 | Covered |
| --- | --- | --- |
| `src/openrsi_space/client/local_evidence.py` | `2170be6f3ed2d95a9cc1e349ed4dd0d95bdf48ca8cb117aa9e3673762cb66622` | `bundle`, `_read_and_validate_once`, `_text_event` (parses each line the one pass reads; `check.py` reads no shape from it, so the pin alone covers it), `attach` (calls `bundle`, uploads the document under its SHA-256) |
| `src/openrsi_space/client/local_check.py` | `fd6999ae74622b35ffac047b0f1f5c1a358a594a8879ff575dc4c14207bfe130` | `_check_record_metadata`, `_record`, `_check_calls` |

Bounds: 2 generations of each file, any starting mix of them, one `bundle` call on a run folder of any one of the three kinds, each file replaced at most once while it runs.

Assumptions: a read sees a file before or after a write, never a mix (writers replace a file whole, as `write_json` does at `common.py:59-63`; a torn line makes `json.loads` raise, which stops `bundle`); `run.json` is not replaced (the model folds its read into reading `record.json`); every generation shares the run's `run_id`, models, source, problem and budget cap, so the readiness checks other than the count pass for each; in `linked-record` the other folder's files can hold any generation.

Left out: who rewrites a run folder after the run ended and how often (the model says what happens if anything does); generations with equal request counts but different bytes (readiness accepts such a mix, and the model treats whatever it read as the validated generation); the text of the events (the model follows generations, not bytes; `test_non_utf8_locale_exports_the_validated_log_after_replacement` checks that non-ASCII text is exported unchanged); the earlier readiness check in `check_submission` (`validate_record`, which reads the transcript through `check_recorded_calls`) and `attach`'s reuse of evidence already uploaded (`pending_request`, `local_check['local_evidence']`), which upload nothing new; the 192 MiB and 6000-event limits, which only refuse; server-side screening of the uploaded evidence. A pass covers this model at these bounds, not the whole client.

Tool: TLC v1.7.4, one worker, run on OpenJDK 27 with the pinned files. `concurrent-update` explores 99 distinct states (depth 8), `linked-record` 54 (depth 6), `default-path` 33 (depth 8) and `unchanged-folder` 54 (depth 6). The reread controls break after 96 distinct states (a 7-state trace), 58 and 56 (6-state traces), in the order of the table above; the seeded `unchanged-folder` run breaks after 62 distinct states with a 6-state trace. The whole run takes about 12 seconds on a 10-core Mac and `--prove` about 14.
