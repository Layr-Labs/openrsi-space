# Remote API contract

Solvers should use [Quickstart](../solver-guide.md). This reference defines the HTTP
transport, wire protocols, and diagnostic projections for client integrators. Retained
wire protocol strings and headers for deployed verifier compatibility live in
[`src/openrsi_space/compatibility.py`](../../src/openrsi_space/compatibility.py).

## Authentication and model access

`OPENRSI_EVALUATOR_URL` (legacy fallback `CATALYST_EVALUATOR_URL`) selects the trusted
HTTPS origin. The client refuses all redirects (`NoRedirect`) so credentials never cross
an HTTP-to-HTTPS redirect; loopback `http://` (`127.0.0.1`, `localhost`, `::1`) is
permitted only for local fixtures without model tokens.

Before sending `Authorization`, model tokens, or a body, the client verifies the TLS
certificate chain, expiration, and hostname against Python/OpenSSL's default trust store
(or an explicit CA override). Keep OS and client CA bundles current; if TLS verification
fails, credentials were not sent—fix the URL, certificate, or trust store and retry the
saved `request_id` without disabling certificate validation (`curl -k`, `verify=False`, or
equivalent).

Model access is separate from Yukon authentication ([model access](../model-access.md)).
Hosted runs use `evaluation.llm_access.grant_id: "grant_platform_funded"` and omit
`MODEL_TOKEN_HEADER` (`X-Catalyst-Model-Token` in
[`compatibility.py`](../../src/openrsi_space/compatibility.py)). Remote subscription-token
submission (including remote `--codex-auth-file`) is removed; API-key handoff
(`grant_temporary_provider` via `--provider-access-file`, `--prompt-model-token`, or
`--model-token-stdin`, restricted to HTTPS `POST /evaluations`) remains implemented for
API keys only and is disabled on the hosted service.

| Route | Auth | Wire contract |
| --- | --- | --- |
| `POST /auth/yukon` | `ykn_...` key | Exchanges a Yukon login or `YUKON_API_TOKEN` (`SESSION_PROTOCOL`) for a `cys_...` session (`expires_in` 60–900s, renewed before expiry or once on HTTP 401 with the same operation key). Ownership is bound by the verifier's configured Yukon instance; clients cannot choose another owner or issuer. |
| `GET /public/funding-policy`, `/public/build-policy`, `/public/submission-policy`, `/public/problems` | None | Public funding/model rules, build-network allowlist, source byte limits, and runnable problem contracts (for `/public/harnesses` and `/public/evaluations/...`, see [artifact sharing](../artifact-sharing.md#find-and-download-published-agents)). |
| `GET /funding` (`?budget=N`) | Solver session | Rolling 24-hour account allowance, reservations, and settled usage. |
| `POST /pricing/quote` | Solver session | Resolves unpinned model prices before admission (HTTP `410` on `POST /evaluations` signals an unaccepted expired quote and triggers one fresh quote retry). |
| `GET /local-evidence/<sha256>`, `POST /local-evidence` | Solver session | Reuses or uploads (`EVIDENCE_PROTOCOL`, 180s timeout) a canonical JSON bundle projecting `model.request`, `model.response`, `model.accounting`, and `evaluation.completed` events (≤192 MiB, ≤6,000 events, ≤1,000 exchanges) for secret scanning and bounded LLM readiness review, returning `{protocol, digest, private: true}` for top-level `local_evidence` ([eligibility rules](../funding-and-scoring.md#local-access-and-remote-eligibility)). |
| `POST /verifications/retrieve` | Solver session or GitHub Actions OIDC | Retrieves a verified judgment for a receipt (`remote-verification-receipt-v1`, `openrsi-space yukon-run`). GitHub OIDC (`audience`: `OIDC_AUDIENCE`) authenticates the workflow only and cannot supply model access or submit runs. |
| `POST /verifications/yukon-bind` | `ykn_...` key | Binds an owned Yukon `job_id` and `benchmark_id` to a receipt (`yukon-execution-binding-v1`). |

## Evaluation requests

`POST /evaluations` accepts the canonical request built by
[`client/evaluations.py`](../../src/openrsi_space/client/evaluations.py) (`request_body`,
forwarded by [`remote.py`](../../src/openrsi_space/remote.py)):

```text
protocol: EVALUATION_PROTOCOL
request_id: canonical UUID v4
source: {digest, archive_base64}
local_evidence: SHA-256 digest of private local-evidence bundle (funded runs)
evaluation: declared model(s), max_model_credits, limits, and llm_access grant
publication: {harness: true, traces: false, license: null | <SPDX>}
problem_set: pinned challenge definition
pricing: pinned reference schedule or /pricing/quote schedule
judge: {policies: {scoring, validity}, fields: {scores, validity}}
context: {kind: "yukon-solver"}
evidence_mode: "remote" (or loopback-only "local-ecdsa" / "local-test")
```

The verifier checks its trusted problem, pricing, policy, source digest, and allowance
rules and returns `{evaluation_id, request_id}`. Retrying the same
`{account, request_id, payload}` is idempotent, while changing the payload under an
existing `request_id` fails (`request_id_conflict`); the client saves pending requests
before dispatch so uncertain responses never create duplicate paid runs. New requests
require `publication` with `harness: true` and `traces: false` (older clients must
upgrade; historical stored requests without `publication` remain readable and
unpublished—see [artifact sharing](../artifact-sharing.md)).

| Owned evaluation route | CLI command / wire behavior |
| --- | --- |
| `GET /evaluations/<id>` | `remote status`, `remote wait` (5s poll); validates cryptographic bindings without enqueueing work ([states](../submission-states.md)). |
| `POST /evaluations/<id>/cancel` | `remote cancel`; requests cooperative cancellation (do not resubmit while pending). |
| `GET /evaluations/<id>/diagnostics` | `remote diagnostics`; owner report (`DIAGNOSTICS_PROTOCOL`, `scoring_evidence: false`). |
| `GET /evaluations/<id>/logs` | `remote logs --output`; sanitized ZIP (≤65 MiB) with `manifest.json` (`openrsi-harness-logs-v1`, `sanitized: true`, `scoring_evidence: false`, `coverage`). |
| `GET /evaluations/<id>/artifacts*`, `GET`/`POST /evaluations/<id>/sharing` | `remote artifacts`, `remote download`, `remote sharing`, `remote publish` (`ARTIFACT_PROTOCOL`). |

Pending `GET /evaluations/<id>` responses include owner-only `progress`
(`schema_version: 1`) from Dungeness's live gateway summary: `phase`,
`phase_elapsed_seconds`, `elapsed_seconds`, `max_model_credits`, `usage` (`budget_usd` or
`normalized_model_credits`, `accounting_state` in `settled`/`pending`/`incomplete`, and
`model_requests` counting admitted in-flight or failed calls while credits reflect
recorded usage so far; omitted before gateway startup rather than reported as zero),
`evaluation` (`completed` count and **provisional** `best_performance`), and
`snapshot_age_seconds` (shown at `>= 30`s so slow calls are not mistaken for fresh
updates), plus terminal `provider_billing` (`complete`, `total_usd`). `remote wait` and
`remote submit --wait` write progress to `stderr` on status changes and every 15 seconds
while keeping final JSON on `stdout` (older services fall back to a periodic waiting
message); progress never exposes prompts, source, tool output, credentials, or server
paths and is never scoring evidence.

## Safe diagnostic events

Harnesses may emit one compact JSON line to `stdout` on error before cleanup that could
itself fail:

```json
{"event":"openrsi.diagnostic","schema_version":1,"stop_reason":"runtime_error","exception_type":"FileExistsError","location":{"file":"agent.py","line":81}}
```

Only allowlisted `stop_reason` and `exception_type` values (`FileExistsError`,
`FileNotFoundError`, `PermissionError`, `TimeoutError`, `ValueError`, `TypeError`,
`KeyError`, `RuntimeError`, `OSError`, `MemoryError`, `JSONDecodeError`, `ContractError`,
`CalledProcessError`, `TimeoutExpired`) and an optional relative `location` inside the
submitted bundle are projected; arbitrary messages and tracebacks are discarded. Treat
this as a best-effort projection of retained runtime output rather than a live logging
channel—keep detailed local logs for error and restart tests, while ensuring each remote
run starts with fresh memory and assigned resources.

See [Troubleshooting](../submission-recovery.md), [submission states](../submission-states.md),
and [artifacts and publication](../artifact-sharing.md) for result handling.
