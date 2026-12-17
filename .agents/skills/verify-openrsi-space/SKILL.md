---
name: verify-openrsi-space
description: Drive the installed openrsi-space CLI the way a solver does (local commands, plus the public remote policy commands against a loopback evaluator) and keep the evidence. Use to prove a CLI, packaging or client change works, or to check that the loop still catches known faults.
---

# Verify openrsi-space

`openrsi-space` is a short-lived CLI, so there is no server to keep alive. One command builds a wheel from `src/`, installs it alone in a scratch environment, drives it and writes evidence. The harness is `script/verify.py` (standard library only); run it through `make`.

## Launch

- `make verify` runs the repository checks, then installs and drives the CLI. `verify: PASSED` and exit 0 mean every step held. Under a minute on a warm uv cache.
- `make verify PROVE=1` does the same, then seeds each fault below and requires the loop to turn red.
- Needs Python 3.11 or 3.12, `uv`, git, a POSIX system, and network access for locked dependencies and the pinned problem sources. A shallow clone is enough: no step reads git history.
- Nothing to tear down by hand: the script stops its loopback server and removes its scratch directory on exit, pass or fail.

## Doctor

`make verify-doctor` is read-only and also runs at the start of every `make verify`. It requires Python 3.11+, `uv`, a git checkout with a `HEAD` commit and `.verify/` ignored by git, then prints one `doctor:` line. Exit 1 names what is missing, on an older Python too. Its git commands run with `GIT_OPTIONAL_LOCKS=0`, so `git status` does not rewrite `.git/index`. On its own it runs `python3 script/verify.py --doctor` without `uv run`, so it never creates or syncs `.venv` and reports the `python3` on `PATH`; inside `make verify` it reports the Python that `uv` chose. The run also compares `HEAD` and `git status` before and after, and fails if either changed or can no longer be read; that failure is added to an earlier one, not written over it.

## Drive

Each step is a function in `script/verify.py`; its name appears in the output and in the evidence. The CLI runs from the scratch install with only `PATH`, `HOME`, `TMPDIR` and `OPENRSI_EVALUATOR_URL` set, so no source tree, login or token reaches it. Four steps read the checkout, and none of them reads `src/`: `installed_wheel` runs `script/check_installed.py`, `local_cli` reads the version in `pyproject.toml`, and `evidence_export` and `openai_oauth` run tests from `tests/`. All four exercise `openrsi_space` from the scratch install.

| Step | Commands | Must hold |
|---|---|---|
| `repository_checks` | `python script/check.py` | Tests pass; a fresh wheel passes `script/check_installed.py` |
| `install` | `uv build --wheel`, `uv export --locked`, `uv venv`, `uv pip install` | The wheel installs with locked dependencies |
| `installed_wheel` | `venv/bin/python -I script/check_installed.py` | Papers prepare offline; assets and starter work from site-packages |
| `local_cli` | `openrsi-space --version`, `problem list`, `journey status --json`, `journey list --json`, `harness create verify-loop --executable --output DIR` | Version matches `pyproject.toml`; `ecdsa.fail` is listed; journey reports no records and writes nothing; the starter exists |
| `harness_build` | `openrsi-space harness build DIR` | Prints a `local-build` record and saves the same record under `--state`; `source.zip` there is a readable archive holding every harness file byte for byte (`harness.json` and `agent.py` among them) plus `catalyst-snapshot.json`, a JSON object, with no other entry and no name stored twice |
| `remote_policies` | `openrsi-space remote funding-policy`, `remote build-policy`, `remote limits DIR` | Each prints a JSON object holding the policy the loopback evaluator served; `limits` counts the harness files; exactly three requests, none with `Authorization` |
| `evidence_export` | `venv/bin/python -B -m unittest` on `test_carriage_returns_do_not_reopen_the_log` and `test_non_utf8_locale_exports_the_validated_log_after_replacement`, from `tests/` | The installed evidence export opens each run file once and exports the log that validation read |
| `openai_oauth` | `venv/bin/python -B -m unittest test_openai_oauth` from `tests/` | Local login validates signed identity and scope, saved profiles remain distinct, refresh serializes, and a package launch stages only access and expiry for the child runtime |

## Seeded faults

`make verify PROVE=1` seeds each fault in the scratch install, reruns the named step, and requires its last line to equal the diagnostic. It then undoes the fault and reruns every drive step, which must be green again. It prints `N of N faults caught`; any miss exits 1.

| Fault | Seed | Step | Last line |
|---|---|---|---|
| `bundled-paper-missing` | Remove one bundled PDF from the installed package | `installed_wheel` | `AssertionError: Unexpected paper download` |
| `remote-policy-bad-status` | Evaluator answers HTTP 503 | `remote_policies` | `openrsi-space: Evaluator returned HTTP 503` |
| `remote-policy-malformed` | Evaluator answers an unknown protocol | `remote_policies` | `openrsi-space: Evaluator returned an invalid funding policy.` |
| `harness-execution-rejected` | Empty `execution.entrypoint` in `harness.json` | `harness_build` | `openrsi-space: entrypoint must be a nonempty command argument list.` |
| `symlink-outside-harness` | Symlink in the harness pointing outside it | `harness_build` | `openrsi-space: Package symlinks are unsupported: escape` |
| `export-rereads-run-files` | In the installed `client/local_evidence.py`, right after the `_check_calls(data, events, models)` line, read `usage/events.jsonl` a second time, as text in the locale's encoding, and export those events instead of the validated ones | `evidence_export` | `evidence export tests failed: test_carriage_returns_do_not_reopen_the_log, test_non_utf8_locale_exports_the_validated_log_after_replacement` |
| `openai-oauth-ignores-nonce` | Remove the comparison of the signed ID token nonce with the pending nonce | `openai_oauth` | `OpenAI OAuth tests failed: test_rejects_wrong_signed_nonce` |

`evidence_export` builds its own last line from the names of the tests that failed, so the diagnostic names both tests; the other steps take the last line the command printed.

To add a fault, add one row to `faults()` (name, seed, undo, step, exact last line), run `make verify PROVE=1`, and add it to this table.

## Feature map

[features/README.md](features/README.md) lists each user-facing feature, its entry points, the step that drives it and what is not driven. A proof that covers one entry point is incomplete when the map lists others.

## Evidence

- `.verify/evidence.json`: `passed`, `failure`, `commit`, `dirty`, `platform`, `python`, `uv`, `docker` (states that a stand-in answered and no image was built), `tests`, `drive` (step results), `loopback` (requests the evaluator received), `faults` (`turned_red`, `diagnostic`) and `commands` (argv, exit code, seconds; the scratch directory shows as `$SCRATCH`).
- `.verify/check.log`: the full output of `script/check.py`.
- Both are ignored by git, overwritten by the next run, and written on failure too: once the doctor passes, whatever a step raises, a scratch directory that cannot be made included, lands in `failure` before the non-zero exit. Quote the commit and `dirty` flag with any result.

## Cleanup

The script removes everything it creates except `.verify/`. It builds no Docker image and leaves no process. `.venv/` and `src/openrsi_space/problem-set/ecdsa-fail/` come from `uv run` and `script/check.py`; both are ignored by git and belong to normal development.

## Gotchas

- Docker is not run. A stand-in `docker` on `PATH` answers every call with one image ID, so `harness_build` proves validation, source capture and the saved record, not the image. Building the same harness twice in one state directory fails at the stand-in, not in the CLI.
- No command runs unbounded. One that is still running after 600 seconds is killed and recorded as exit 124, which fails its step; the loopback evaluator drops a request socket that stays silent for 30 seconds.
- On Python 3.13, `tests/test_client_https.py` fails (its disposable certificates do not pass that version's strict X.509 checks). Run `UV_PYTHON=3.12 make verify`.
- macOS keeps `TMPDIR` behind the `/var` symlink and source capture refuses a symlinked ancestor. `script/verify.py` resolves `TMPDIR` for itself; plain `make check` needs `TMPDIR=$(cd "$TMPDIR" && pwd -P) make check`.
- The remote commands take no URL flag. They read `OPENRSI_EVALUATOR_URL`, and plain HTTP is accepted only for loopback hosts.
- The protocol names in `POLICIES` are copied from `src/openrsi_space/compatibility.py`. A protocol change turns `remote_policies` red until both match.
- `EXPORT_TESTS` in `script/verify.py` names two tests in `tests/test_local_evidence.py`. Renaming a test turns `evidence_export` red until the names match.
- `VALIDATED` is the `_check_calls(data, events, models)` line of `src/openrsi_space/client/local_evidence.py`, and `REREAD` is that line plus the second read the fault adds. If the installed file does not hold that line exactly once, `PROVE=1` fails before any fault is seeded and names the line. `REREAD` uses `record_path`, `data`, `json`, `_project` and `KINDS` from that file; renaming one makes the seeded tests error instead of fail, and the fault reports `NOT CAUGHT` until `REREAD` matches.
- Keep this skill and the map current with `/maintain-verification-skill`.
