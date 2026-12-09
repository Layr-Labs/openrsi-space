# Submission state model

This reference defines the evaluation lifecycle, separate outcomes, and operation
identities. For end-to-end component flow, see [architecture](architecture.md#end-to-end-flow);
for diagnosis and retries, see [Troubleshooting](submission-recovery.md).

Remote run status is public under the solver's username, while only accepted,
verified results receive ranked scores and appear automatically on the OpenRSI
dashboard. Stopping the CLI or revoking a Yukon key does not remove an accepted
result from the dashboard. Private local execution evidence, raw logs, and
credentials never enter the public feed. Local evidence establishes admission
readiness rather than an official score; each admitted remote evaluation starts
fresh, and optional Yukon receipt publication reuses the retained verified
result without another research run.

<a id="current-admission-and-remote-evaluation"></a>

## Admission and remote evaluation

Admission checks precede evaluation creation. A `request_id` identifies the
submission attempt: a confirmed admission rejection has no evaluation ID, while
a lost response leaves acceptance unknown (an evaluation may already exist).
Neither case is an evaluation lifecycle state named `failed`.

Once admitted, the evaluation receives a persistent `evaluation_id` and follows:

```text
queued → building → running → verifying → completed
```

| State | Meaning | Terminal? |
| --- | --- | --- |
| `queued` | Accepted and waiting to be claimed. | No |
| `building` | Preparing the run (screening, image build, review, and startup); inference has not necessarily begun. | No |
| `running` | Harness execution has started; gateway usage separately indicates whether model calls occurred. | No |
| `verifying` | Processing and independently checking the run's candidate result. | No |
| `completed` | Result processing finished. Completion alone does not establish a valid circuit (`valid: true`). | Yes |
| `failed` | This attempt stopped with an error. | Yes |
| `cancelled` | This attempt was cancelled. Charges already incurred still count. | Yes |

`queued`, `building`, `running`, and `verifying` runs can end in `cancelled`,
and `building`, `running`, or `verifying` can end in `failed`. Requesting
cancellation of active work (`cancellation_requested: true`) is distinct from
reaching a terminal status.

Transitions are recorded durably and invalid transitions are rejected; terminal
evaluations never re-enter active research. A new research attempt receives a
new evaluation ID and its own spending authorization and limits. Worker
interruption ends started work as `failed` (or `cancelled` if requested) without
replaying potentially paid calls, missing or expired model access ends the
attempt (`MODEL_ACCESS_UNAVAILABLE`) rather than pausing for credentials, and
there is no remote checkpoint-resume operation.

<a id="current-separate-outcomes"></a>

## Separate outcomes

The lifecycle status describes the attempt as a whole, while execution,
verification, and publication outcomes answer separate questions:

| Dimension | Field in owner diagnostics | Current outcomes | Meaning |
| --- | --- | --- | --- |
| Execution | `outcomes.execution` | `not_started`, `running`, `completed`, `failed`, `cancelled` | Harness execution outcome. A retained candidate can sometimes verify even after the harness fails. |
| Verification | `outcomes.verification` | `not_started`, `running`, `passed`, `rejected`, `failed`, `cancelled` | Candidate verification outcome. An invalid candidate (`rejected`) differs from a checker failure (`failed`). |
| Source publication | `outcomes.publication.source` | `pending`, `published`, `blocked`, `retryable_failure` | Evaluated harness source availability under the source-publication policy. |
| Server receipt delivery | `outcomes.publication.leaderboard` | `not_confirmed`, `receipt_delivered` | Verifier delivery toward the leaderboard; neither confirms optional Yukon acceptance nor controls automatic dashboard visibility. |

Owner status responses (`GET /evaluations/ID`) nest these under `diagnostics`
(for example, `diagnostics.outcomes.verification`). The standalone outcomes API
(`openrsi-outcomes-v1`) returns them without the `outcomes` wrapper; its
`receipt_available` flag reflects lifecycle status `completed` and does not
establish `valid: true` or leaderboard eligibility.

These are reported outcomes, not four independently retryable execution engines:

- Execution failure is distinct from overall status `failed`. `remote wait`
  writes `judgment.json` and `verification.json` in client state on validated
  `completed` runs and exports `verification.json` to the harness directory (or
  publishes to Yukon) only when `valid` is `true`.
- `completed` does not imply `valid: true`; intermediate candidate checks, final
  validity, and a verified receipt are separate evidence.
- Published harness source does not imply a verified score or leaderboard acceptance.
- Receipt delivery does not imply Yukon publication, and publication failure
  never returns a completed evaluation to research.
- A terminal status does not by itself prove complete accounting or released
  funding holds; missing usage prevents receipt issuance even if a candidate passed.
- Missing outcome fields in older reports indicate unavailable information.

### Client publication states

Optional Yukon publication is a separate client-side state machine (`not_requested`,
`pending`, `submitting`, `awaiting_yukon`, `published`, `needs_authentication`,
`retryable_failure`, `not_eligible`); see
[publication states and recovery](artifact-sharing.md#stopping-the-command-and-recovering).
Stopping the CLI does not cancel remote research, and Yukon submission/job IDs
identify that downstream operation rather than the remote evaluation.

<a id="current-identifiers-and-safe-retries"></a>

## Identifiers and operation identity

| Identifier | Meaning | Boundary |
| --- | --- | --- |
| Request ID (`request_id`) | Identifies a submission attempt; `{account, endpoint, request_id, payload}` is idempotent. | Reusing it recovers the attempt and never restarts a terminal evaluation. |
| Evaluation ID (`evaluation_id`) | Identifies one admitted remote research attempt and its retained result. | Retrieval never restarts execution. |
| Local run ID or path | Identifies the local Dungeness record used as readiness evidence. | Local results are not official remote scores. |
| Evidence / source digest | SHA-256 of the private local-evidence bundle or public harness snapshot. | Content binding only; neither is a credential or execution checkpoint. |
| Yukon submission / job ID | Identifies optional Yukon publication and its verification job. | Separate from `evaluation_id`. |
| Correlation / edge ID | Identifies an HTTP exchange for support diagnosis, including pre-evaluation errors. | Does not identify a resumable research attempt. |

The CLI binds saved pending requests in `<state>/remote/pending/` to the
evaluator endpoint, source digest, and resolved evaluation/publication settings.
Recovering a pending submission reuses its `request_id` and unchanged payload;
starting a fresh run after cleanup mints a new `request_id` and can incur new
charges. See [starting a new attempt](submission-recovery.md#how-do-i-start-a-new-attempt-after-a-terminal-result)
and <a id="publish-a-verified-receipt"></a>[optional Yukon publication](artifact-sharing.md#optional-yukon-publication).
