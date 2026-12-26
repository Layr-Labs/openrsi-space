# Troubleshooting

**Preserve the original source, local run, saved request, receipt, and `--state`
folder before retrying.** Use the same evaluator and Yukon account. Reconnecting
to an existing evaluation never restarts inference; a new run can spend again.

## Check the existing run first

```sh
openrsi-space remote status EVALUATION_ID
openrsi-space remote diagnostics EVALUATION_ID --output diagnostics.json
openrsi-space remote logs EVALUATION_ID --output run-logs.zip
```

These retrieve status or owner-only sanitized diagnostics (`0600` permissions),
never fresh inference. `status` and `wait` require the original `--state`
directory (`session.json`); the evaluation ID alone does not reconstruct missing
local state. Logs may be absent or truncated—check the returned `coverage`
object and keep downloaded files private.

## Find the failed stage

The [state model](submission-states.md) separates execution, verification,
source availability, and optional Yukon publication:

| What you see | What to do |
| --- | --- |
| Asked for an OpenRouter key during a subscription local test | Use local provider `openai-chatgpt` or `claude-subscription` and its [login recipe](local-setup-and-testing.md#3-prepare-only-the-selected-local-access-route), not local `openrouter`. |
| Local run failed or reports only wrapper completion | Check agent outcome, candidate verification, and evidence precheck separately in [local outcomes and diagnostics](local-setup-and-testing.md#local-outcomes-and-diagnostics). |
| No evaluation ID (upload error, HTTP 4xx/5xx, or lost submit response) | Follow [pre-evaluation failures](#submission-failed-before-i-received-an-evaluation-id) or [HTTP 400 admission rejections](#i-received-http-400-without-an-evaluation-id-was-anything-run) without changing source or deleting state. |
| `queued` or `building` | Wait on the existing evaluation; do not submit a duplicate. |
| `running` or `verifying`, terminal disconnected | Reconnect with `openrsi-space remote wait EVALUATION_ID`. |
| Cancellation requested | Poll `remote status` until terminal; already-dispatched requests can still incur charges. |
| `failed` or `cancelled` | Inspect [owner diagnostics](#which-failure-can-i-fix-myself) and [retained candidate recovery](#a-candidate-passed-but-final-verification-or-saving-failed-did-i-lose-it) before [starting a new attempt](#how-do-i-start-a-new-attempt-after-a-terminal-result). |
| `completed`, valid result unclear | Run `openrsi-space remote wait EVALUATION_ID` to validate `judgment.json` and `valid`; `completed` alone is not validity. |
| Source missing from catalog or Yukon job incomplete | See [source publication](#why-is-my-harness-source-not-public) or [publication recovery](#publication-recovery); neither requires another research run. |

## Ask for help safely

Include the request or evaluation ID, correlation/edge IDs, timestamp, safe
error code, failed stage, steps already tried, and whether the evidence points
to the harness or platform. Never paste API keys, login files, private prompts,
or full traces, and keep even sanitized logs private unless the user explicitly
authorizes sharing them.

## Submission failed before I received an evaluation ID

A missing evaluation ID does not by itself prove no run exists: the CLI reports
explicitly when preparation or evidence upload failed before `POST /evaluations`,
whereas a timeout or dropped connection during `POST /evaluations` leaves
acceptance uncertain. Preparation failures may lack both `request_id` and
`evaluation_id`; report the timestamp and any correlation/edge IDs.

If the CLI saved `session.json` in the original `--state` directory, use
`remote status` or `remote wait` with the evaluation ID.
If you still have the pending request, use the original account, endpoint and
`--state` directory to look up acceptance without starting a run.

```sh
openrsi-space remote recover REQUEST_ID
```

The authenticated lookup sends only the request ID and a digest of the saved
request. It never resubmits the source, model key or evidence. A match restores
local polling state in `session.json`. Use `remote status` or `remote wait` with
the returned evaluation ID. For a completed run, `wait` saves the validated
`judgment.json` in the evaluation directory. Package runs have no Yukon
receipt. Legacy runs also retain `verification.json` there, even if the
original harness directory is gone. Use a client with `remote recover` to
finish a restored session. Older clients expect the original harness path.
If export fails after a downgrade, check the retained files before retrying
`wait` with a current client. Do not resubmit to obtain a receipt.

If lookup fails, including HTTP 404 on an older service, keep the request
and ask the operator to check before resubmitting. If the same ID appears in
both pending directories, keep both copies. Recovery stops before lookup.

For a submission retry, use the original account, endpoint,
`--state`, source and settings. The CLI checks saved operations before looking up
the current package or track. While the request is pending, an exact retry of an
accepted submission restores the session and returns the original ID even
after the problem retires.
If several saved operations match, keep them intact and ask the operator to
check their request IDs.

**A retry can spend money.** If the service never accepted the first request,
repeating `remote submit` can start the run. After a terminal `remote wait` or
`remote cancel` clears the pending request, the same command can create a new
evaluation. For lookup only, use `remote recover` with the `request_id` from
the CLI error or the matching JSON file in `<state>/remote/pending/` (older clients used
`<state>/yukon/pending/`). Share only the ID. Keep the file private and intact.
If the operator confirms rejection, resolve the cause and get approval for
any new spending before submitting with a separate `--state` directory.

| Symptom | Next action | Expected result / escalation |
| --- | --- | --- |
| `Local Dungeness check required` | Pass `--local-run PATH` to the original ended local record and check source, problem, model/reasoning, recorded cap, and settled exchanges against [local evidence rules](funding-and-scoring.md#local-access-and-remote-eligibility). | Reuse a qualifying record; run another local test only if a real mismatch or incomplete exchange requires it. A valid local circuit is not required. |
| Local build, model access, or runtime failed | Inspect `run.json` and referenced files using [local outcomes and diagnostics](local-setup-and-testing.md#local-outcomes-and-diagnostics). | Fix the local error. An ended failed/cancelled run with complete settled exchanges can still qualify as evidence. |
| Evidence upload failed | Inspect `<state>/remote/diagnostics/upload-UUID.json` (`operation: local_evidence_upload`, `request_id: null`) and fix the size (192 MiB / 6,000 events / 1,000 calls), privacy, or service error. | Evidence upload creates no evaluation; keep the original local run and retry without rerunning local inference. |
| HTTP 401 / missing login | Restore the same owner's Yukon login or `YUKON_API_TOKEN` ([authentication handoff](solver-guide.md#yukon-authentication-when-needed)) and retry. | The client already retries once after renewing `POST /auth/yukon`. Persistent 401s need operator help; model API keys never replace Yukon auth. |
| HTTP 403 with `local_evidence_required` on retry | Keep the original run and pending request. Ask the operator to confirm acceptance using the request ID. | Retrying reuses the saved reference. Passing `--local-run` again does not refresh expired evidence on a pending request. |
| HTTP 403 | Verify the owner account, `OPENRSI_EVALUATOR_URL`, and board against [Quickstart](solver-guide.md), then inspect `code`. | Escalate with IDs if access or enrollment (`funding_not_enrolled`, `funding_identity_conflict`) remains denied. |
| TLS/certificate failure or refused redirect | Check `OPENRSI_EVALUATOR_URL` and trust store using [HTTPS guidance](maintainers/remote-api.md#authentication-and-model-access). | Credentials were not sent and the saved request remains resumable; never disable TLS verification or switch deployments to recover an existing run. |
| HTTP 429 | Read `code`, `scope` (`account` or `global`), `limit`, `current`, `requested`, and `retry_after_seconds`. Wait the indicated interval and retry the saved request, or follow an already-active evaluation ID. | Distinguishes `account_concurrency`, `global_capacity`, `submission_rate_limit`, `daily_quota`, `local_evidence_rate_limit`, and `funding_allowance_exhausted` (microcredits: `1,000,000` = $1; `scope=global` is separate from your account allowance). |
| HTTP 410 during retry | If the CLI confirms the saved quote expired before acceptance, review the current contract and spending cap before submitting again. | A generic 410 cannot establish rejection. Preserve the request and check with the operator. |
| HTTP 5xx, timeout, or lost connection during submit | If the original spend is still authorized, keep `--state` and inputs unchanged and repeat the exact `remote submit` command with the same account ([operation identity](submission-states.md#current-identifiers-and-safe-retries)). | An accepted pending request recovers its existing ID. If acceptance remains unclear, escalate with `request_id` or `correlation_id`. |

## I received HTTP 400 without an evaluation ID. Was anything run?

Confirmed admission rejections (`400`, `413`, `415`, `422`) happen **before**
the evaluation state machine—no worker ran and there is no evaluation to resume
([admission states](submission-states.md#current-admission-and-remote-evaluation)).
Inspect `<state>/remote/diagnostics/<request-id>.json` for `code`, `stage`,
`field`, `reason`, `expected`, `correlation_id`, and `edge_id`. After an
operator fixes a service-side rejection, retry the unchanged saved request; if
source or settings must change, supply matching local evidence rather than
editing saved requests or local records.

| Error or symptom | Next action |
| --- | --- |
| `source_not_publishable` / `local_evidence_not_private` | Inspect `source_findings` (`file_index` zero-based in sorted relative paths, one-based `line`, `rule`) or `evidence_findings` (`event_index`, `line`, `rule`) in the saved diagnostic JSON; if omitted, give the operator the `request_id`. A screening rule match does not prove a real secret—do not guess at placeholders, send secrets/archives to support, or rerun blindly. Remove any confirmed real credential before resubmitting. |
| `local_evidence_budget_cap_missing` / `local_evidence_budget_cap_invalid` | Update `openrsi-space` and re-export from the unchanged original Dungeness record via `--local-run PATH`; no new local run is needed if that record recorded a valid sufficient cap. |
| `local_evidence_budget_cap_insufficient` | Lower `--budget` or select a matching local run whose recorded cap covers it; actual local spend may be lower (no minimum-spend percentage). |
| `local_evidence_mismatch` / `local_evidence_invalid` | Match source, problem, exact model or supported equivalence, reasoning effort, and complete settled exchanges; never relabel records. |
| `source_package_too_large` (HTTP 413) | Check `current`/`limit` on `source.expanded_bytes` and run `openrsi-space remote limits ./my-harness`; see [source package limits](source-and-build-rules.md#source-package-limits). |
| `release_configuration_mismatch`, `screening_unavailable`, `credential_scanner_unavailable`, or `builder_unavailable` | Keep the saved request and evidence and ask the operator to restore the service; do not switch problem releases or attach personal model keys. |
| Allowance or funding rejection (`funding_*`) | Check `openrsi-space remote funding` and `remote funding-policy` ([allowance and reservations](funding-and-scoring.md#allowance-and-reservations)). Reservations and unsettled holds count; rotating Yukon keys never resets allowance. |

## Which failure can I fix myself?

Read `openrsi-space remote diagnostics EVALUATION_ID`. Sections include
`worker`, `runtime`, `verification`, `evaluations.events`, `model_failures.events`,
and `outcomes`. Multiple events can coexist (the last event is not always the
root cause), and absent fields mean unknown rather than passed.

| Code or symptom | Who acts and what to do | What happens to this attempt? |
| --- | --- | --- |
| `HARNESS_EXIT_NONZERO` or `runtime.reported.exception_type` | Solver: inspect the reported exception/location ([safe diagnostic events](maintainers/remote-api.md#safe-diagnostic-events)) and `remote logs`, reproduce locally, and harden error handling ([Dungeness error handling](https://github.com/Layr-Labs/dungeness/blob/main/docs/error-handling.md)). | A retained candidate may still verify; inspect final validity before starting a new run (edited source requires matching local evidence). |
| `CANDIDATE_REJECTED` | Solver: inspect evaluator feedback and test locally with the assigned `evaluate` CLI. | Active runs can try further candidates; final `valid: false` yields no ranked score and is not itself an infrastructure fault. |
| `HARNESS_TIMEOUT` or `EVALUATION_LIMIT_REACHED` | Solver: review configured time/submission limits and retained candidate scores. | A limit stopped further work; check whether an earlier candidate verified before authorizing another run. |
| `BUILD_DEPENDENCY_*` | Solver/operator: check `openrsi-space remote build-policy` and [build dependency rules](source-and-build-rules.md#dependency-downloads-during-builds). | Build failed before any research model calls. |
| `WORKER_FAILED`, `RUNTIME_ERROR`, `EVALUATOR_ERROR`, `EVALUATOR_RESULT_UNREADABLE`, `EVALUATION_TIMEOUT`, `EVALUATION_INTERRUPTED` | Operator investigates retained records; solver shares `evaluation_id` and whether local checks reproduce it. | Cause is not established by the code alone; ask whether retained results are recoverable before spending again. |
| `MODEL_ACCESS_UNAVAILABLE` | Operator investigates hosted model credentials; never send a personal model key for a platform-funded run. | Attempt ended; restoring service access does not resume it. |
| `MODEL_USAGE_UNAVAILABLE` / `stream_interrupted` without usage | Operator investigates request usage and settlement; solver can review harness stream/timeout handling. | Incomplete accounting blocks a verified receipt even if a candidate passed; later calls do not settle the missing request. |
| `MODEL_RESERVATION_EXCEEDS_REMAINING_BUDGET` | Solver: compare `required_reservation_usd` and `available_usd` (emitted on `bounded-model-admission-v1` gateways, or `model_token_reservation_rejected` when an explicit `--max-tokens` cap is active on `actual-spend-admission-v1`), and shorten context or lower the explicit output-token cap. | Not sent upstream (`upstream_request_sent: false`) and incurred no charge; do not raise the run budget just to diagnose it. |
| Unknown code, absent report, or binding/validation error | Preserve `--state` and `evaluation_id`; ask the operator to inspect retained records or client/service compatibility. | Insufficient evidence to justify another paid run. |

## How do I start a new attempt after a terminal result?

Use this sequence only when you intend a fresh research run (to retrieve a
result or finish Yukon publication, use the existing `EVALUATION_ID` instead):

1. Confirm terminal status with `openrsi-space remote status EVALUATION_ID` and
   finish any candidate/receipt recovery or funding investigation first.
2. Run `openrsi-space remote wait EVALUATION_ID` to finalize local state (a
   nonzero exit is expected for `failed`, `cancelled`, or `valid: false`;
   validated `completed` runs save `judgment.json`). Legacy runs also retain
   `verification.json` and continue any authorized Yukon publication.
   Resolve any validation or
   file-write error rather than deleting pending files manually.
3. Check `openrsi-space remote funding` for available allowance and confirm your
   source/settings have qualifying local evidence (an infrastructure failure on
   unchanged source reuses existing local evidence).
4. With authorization for the new spending cap, run `openrsi-space remote submit`
   with matching `--local-run PATH` and record the new `request_id` and
   `evaluation_id`.

`remote status` leaves a saved pending request in `<state>/remote/pending/` even
after the run is terminal; `remote wait` clears it once terminal failure,
cancellation, or result validation is processed (and a terminal `remote cancel`
clears it when `session.json` is present). Consequently, **the identical
`remote submit` command recovers the old evaluation before cleanup and creates a
new evaluation after cleanup**. If it returns the old ID, process that run with
`remote wait` instead of mutating source or deleting state.

## A candidate passed, but final verification or saving failed. Did I lose it?

Execution and verification are [separate outcomes](submission-states.md#current-separate-outcomes),
and intermediate candidate scores, final verification, and receipt publication
are distinct. `remote wait` exports `<harness>/verification.json` only when
overall status is `completed` and `valid` is `true`. If overall status is
`failed` or `cancelled` without a valid receipt, ask the operator whether
retained candidate artifacts can be recovered **before authorizing another
research run**—stdout numbers are not receipts, and there is no solver
verification-only retry command. Never edit a receipt or score file.

If `remote wait` reports `Submission changed during evaluation`, the validated
receipt and judgment are already retained at
`<state>/remote/evaluations/EVALUATION_ID/verification.json` and `judgment.json`;
only copying into the modified harness folder was refused. Publish that retained
receipt via [manual receipt publication](artifact-sharing.md#manual-receipt-publication)
or `remote wait EVALUATION_ID --publish-to-yukon ...`
([automatic publication recovery](artifact-sharing.md#stopping-the-command-and-recovering))
without rerunning research. For local run failures that still qualify as
readiness evidence, see [local outcomes and diagnostics](local-setup-and-testing.md#local-outcomes-and-diagnostics).

## Why is my harness source not public?

Source publication is independent of leaderboard publication. Inspect
`outcomes.publication.source` and sharing metadata:

```sh
openrsi-space remote diagnostics EVALUATION_ID
openrsi-space remote sharing EVALUATION_ID
openrsi-space remote artifacts EVALUATION_ID
```

| Reported source outcome | Next action |
| --- | --- |
| `pending` while active | Wait for execution to finish and publication screening to complete. |
| `pending` after terminal, or `retryable_failure` | Give the operator the `evaluation_id` and reported error; inspection commands do not retry server source publication. |
| `blocked` | Ask the operator for the screening rule and location. Do not assume a real secret exists or try to bypass screening; editing local files cannot alter the evaluated archive. |
| `published`, but missing from the UI | Compare `evaluation_id` and `source_digest` in `remote artifacts` against the UI entry and report mismatches to the operator; never rerun research for a display bug. |
| Outcome absent or endpoint unavailable | Treat availability as unknown and escalate to the operator. |

`openrsi-space remote publish EVALUATION_ID --harness --confirm-source-reviewed`
([artifact sharing](artifact-sharing.md#download-harness-source-or-publish-historical-source))
publishes reviewed historical private source bytes; it cannot waive a blocked
screening finding on a new submission or publish a score to Yukon.

## Publication recovery

Use the [publication state table and `--retry` commands](artifact-sharing.md#stopping-the-command-and-recovering). Never restart research to fix a Yukon job or source-display issue.
