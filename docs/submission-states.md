# Attested-run states and recovery

Use this model to diagnose the Mac workflow. These are **journey stages**, not
invented server status enums. Report the actual app status alongside evaluation
and verification outcomes. For historical remote reruns, use the
[separate state model](old/submission-states.md).

```text
Choose idea → Prepare → Obtain challenge → Execute on Mac → Submit automatically → Accepted and unlocked
                                                                      └→ Unconfirmed or rejected
```

| Stage | Evidence that permits the next step | If blocked |
| --- | --- | --- |
| Choose idea | Human selects a harness idea for Mac execution | Explain Mac compatibility and resolve setup blockers; remote reruns are disabled on dev |
| Prepare | Trusted signed package, compatible configured runtime, harness and authorized model access | Fix setup without starting inference; preserve keys privately |
| Obtain challenge | Authenticated dev verifier approves the exact inputs, runner and image; app validates the challenge | Report authentication or approval error; do not change hashes, disable checks or run hoping to verify later |
| Execute on Mac | Harness execution and publisher evaluation finish; report/exports retained | Inspect actual error, accounting and any retained result; execution completion does not establish validity |
| Submit automatically | Encrypted results, proof, manifest and exact `harness.zip` sent for the issued challenge | Preserve the retained files and check the server outcome if delivery is unconfirmed |
| Accepted and unlocked | Matching server acceptance saved; app records `official: true` | Check for a matching saved acceptance if the result stays locked |

## Identify the attempt

Keep the local run ID/path, verification run ID issued by the challenge, problem
release/hash and safe request/error identifiers. They refer to different objects.
Use `openrsi-space mac runs` and `openrsi-space mac show RUN_ID` for local records. The operator
can look up the authenticated account-owned server outcome at
`GET /v1/executions/RUN_ID`, using the **verification** run ID. Do not substitute a
Yukon submission ID or a remote-rerun evaluation ID.

The run retains `verification-challenge.json`, `receipt.json`,
`execution-proof.json`, exports and, after confirmed acceptance, `acceptance.json`.
Keep original bytes. Do not edit them to match a new package or runtime.

## Recover without unnecessary research reruns

- **Setup/package mismatch:** no research has started if challenge/preflight failed.
  Correct the configured package or have the operator approve the intended profile.
  A new execution needs its own fresh challenge. Do not approve a known-broken package.
- **Harness/gateway error:** inspect the actual failure and retained evaluation.
  Report whether model usage occurred. The wrapper must implement the runtime's
  recovery rules; retryable does not mean retry forever. Preserve completed work.
- **Proof rejected:** retain the rejection code and original evidence. Distinguish
  invalid evaluation from failed proof validation. Ask the operator to diagnose;
  never fabricate evidence or claim acceptance.
- **Proof delivery unconfirmed:** `verification: "not_confirmed"` and `official: false`
  do not prove server rejection. Check the saved server outcome before spending again.
  Choose **Retry submission and unlock** to review and resend the identical retained
  proof and source. The server returns the same acceptance for an identical accepted proof.
  No new challenge or research run is created. Unknown local job outcomes must
  still be inspected and acknowledged before another operation.
- **Local-only result:** it cannot be retroactively attested. A verified attempt
  requires a new authorized execution with verification enabled from the start.
- **Missing local result:** check Verification for the attempt and its acceptance
  status, then check the selected problem version in **Compare harnesses**.

Starting a browser run with verification authorizes automatic submission of the
encrypted results, verification evidence, and harness source. The manager checks
the verifier credentials and the host's `sealed-results-v1` capability before
starting execution, then requests `submission_mode: "automatic"`. Scores and
workspace files unlock after acceptance.

Manual submission remains available for a retained package when the host advertises
`manual-submission-v1`. The authenticated local API exposes
`GET /api/mac/submission?id=LOCAL_RUN_ID` for review and
`POST /api/mac/submit` with `{id, review_sha256, request_id}` to send the reviewed
package. A retry reuses the saved evidence and the original challenge.

For a support report, provide IDs, stage, sanitized error code, checks attempted
and whether execution spent credits. Classify the cause as harness, platform,
account/provider or unresolved. Never post credentials, signatures or full private
traces publicly. Send retained evidence privately only when needed for diagnosis.

The client does not automatically restart research after failures. A new execution
can spend quota again and needs applicable authorization. Cancellation requests
must be followed through to an ended status; retained usage still counts.
