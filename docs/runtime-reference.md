# Runtime and gateway reference

For environment preparation, start with [Local setup](local-setup-and-testing.md); for
Dockerfile, entrypoint, and workspace mount rules, see
[Build a harness](executable-harness.md); for build-time dependency network rules
(`openrsi-space remote build-policy`), see
[source and build rules](source-and-build-rules.md#dependency-downloads-during-builds).

<a id="models-and-credentials"></a>
<a id="optional-token-ceiling"></a>

## Evaluation configuration and limits

`evaluation.json` is optional when `--provider`, `--model`, and `--budget` are supplied
on the CLI; omitted files default to `grant_temporary_provider`,
`max_model_tokens: null` (no token ceiling), and `max_seconds: 10800` (3 hours). When
`evaluation.json` is present, CLI flags override its run limits without modifying the
file on disk. Pass `--provider` and `--model` together—changing them clears any
inherited `reasoning_effort` unless `--reasoning-effort` is also provided.

Version 3 manifests declare a single `model`; version 4 manifests declare `1..16` unique
models in `models`, starting with the default `model`:

```json
{
  "schema_version": 4,
  "llm_access": {"grant_id": "grant_temporary_provider"},
  "model": {"provider": "openai", "name": "gpt-5.6-sol"},
  "models": [
    {"provider": "openai", "name": "gpt-5.6-sol"},
    {"provider": "openai", "name": "gpt-6-astra"}
  ],
  "max_model_credits": 3,
  "limits": {"max_model_tokens": null, "max_seconds": 10800}
}
```

- **Ensembles:** Edit `models` directly in `evaluation.json` rather than passing
  `--provider`, `--model`, or `--reasoning-effort` flags; `--budget`, `--max-tokens`,
  `--no-token-limit`, and `--max-seconds` still apply.
- **Optional token ceiling:** New runs enforce credit and wall-time limits without a
  token cap (`limits.max_model_tokens: null` or omitted). Pass `--no-token-limit` to
  `local run` or `remote submit` to clear a ceiling from an existing manifest, or
  `--max-tokens N` to set a positive cap. Token usage is always recorded; operators that
  require a finite ceiling can reject uncapped runs, though the hosted OpenRSI service
  imposes none by default.
- **Provider and bucket pricing:** Every declared provider must be enabled by the
  runtime and operator, and every nonzero token bucket must have a pinned rate. Models
  that report cache-write tokens without a pinned cache-write rate (or report
  duration-priced cache writes without `cache_write_1h_tokens` /
  `cache_write_1h_per_mtok`) fail closed until cache writes are disabled or pricing is
  updated.

<a id="execution-contract"></a>

## Dungeness command execution

OpenRSI compiles each `openrsi-exec-v1` build into a Dungeness command agent
(`execution_mode: installed`, `execution.interface: dungeness-command-v1`), replacing
retired bundled-agent presets, Codex identity workarounds, and host `harbor.import_path`
adapters. Dungeness supplies `DUNGENESS_TASK` (instruction, `/workspace/repo`, `models`
profiles with gateway `base_url`, request model, API protocol, and execution
limits—never real credentials), while OpenRSI's in-container `launch.py` hydrates
`OPENRSI_TASK` and `OPENRSI_MODELS` before invoking your entrypoint.

All processes in a Harbor trial share one container, gateway allowlist, and
spending/concurrency envelope. The command runner captures merged stdout/stderr (up to
64 MiB with `.coverage.json`), forwards `SIGTERM`/`SIGINT` to the process group
(escalating to `SIGKILL` after 5 seconds), and kills remaining process-group children on
exit; container teardown bounds detached processes. In standalone Dungeness descriptors,
an optional `execution.resume_entrypoint` supports exit-code-`75` continuations within
the same sandbox under `runtime.continuation` limits (not durable host-failure
recovery).

<a id="versioned-problem-and-knowledge-base-endpoints"></a>
<a id="task-document"></a>

## Task document and versioned resource endpoints

`GET http://gateway:8080/task` (response limit 256 KiB, signed by `X-Task-SHA256`)
returns:

- `schema_version: 1`, `run_id`, `problem` (`id` and content-addressed `version`),
  and—for versioned packages—`slug`, `release`, and `description_url`;
- `title`, `statement`, `repository` (`url`, `commit`), `candidate_paths`, `metric`,
  `initialization.mode` (`scaffold` for ECDSA), and `evaluation.command` (`evaluate`);
- `knowledge_base` (`id`, `count`, `sha256`, `url`) and `attachments` (up to 64
  immutable entries, max 32 MiB per file and 256 MiB total, binding each `name`,
  `media_type`, `bytes`, `sha256`, and route `paths`).

Before starting user code, `launch.py` fetches `/task`, verifies its canonical SHA-256,
`problem` identity, and `candidate_paths`, prepends the server-assigned `statement` and
library notice to `OPENRSI_TASK.instruction`, embeds `problem_document`, and exports
`OPENRSI_PROBLEM_URL`. Missing or mismatched `/task` responses abort startup rather than
falling back to user-authored instructions; historical run packages without
`problem_service` retain their original embedded instructions.

For ECDSA release `v1` (slug `ecdsa-fail`; experimental single-paper `v0` is retired for
new runs while historical results keep their original identities), the read-only gateway
also serves:

| URL path on `http://gateway:8080` | Response |
| --- | --- |
| `/ecdsa-fail/v1/description` | Run-independent JSON statement, `problem_id`, `release`, `content_sha256` (immutable package hash covering statement, execution config, and library binding, distinct from per-run `X-Task-SHA256`), evaluation contract, and library link |
| `/ecdsa-fail/v1/knowledge-base` | JSON catalog with a `resources` array (`v1` bundles eight pinned papers with license/attribution metadata) |
| `/ecdsa-fail/v1/resources/<resource-id>` | Hash- and size-verified resource bytes with declared `Content-Type`, `X-Content-SHA256`, `Content-Disposition`, and `X-Content-Type-Options: nosniff` |

Read `OPENRSI_DESCRIPTION_URL`, `OPENRSI_PROBLEM_RELEASE`, and
`OPENRSI_KNOWLEDGE_BASE_URL` rather than hardcoding paths. Unversioned
`/ecdsa-fail/{description,knowledge-base,resources/<resource-id>}` aliases resolve
strictly to the run's assigned release (never a mutable global "latest"); other releases
and unknown IDs return `404`. Each catalog entry provides `id` (no filename extension
required), `title`, `kind`, `media_type`, `filename`, `bytes`, `sha256`, and versioned
`url`—inspect `media_type` rather than assuming PDF. Legacy
`/task/files/knowledge-base.json` (`papers` array) and `/task/files/<filename>` routes
remain available for compatibility. Published release tags are immutable: any change to
instructions, resources, or execution contract requires a new release tag and hashes.

## Reference prices for declared models

Models in `pricing.json` and the shared model registry use their pinned comparison
schedules. When a declared model is absent from the local schedule, `remote submit`
calls authenticated `POST /pricing/quote` (before sending any model credential) to
resolve rates from the
[OpenRouter models catalog](https://openrouter.ai/docs/api/api-reference/models/get-models):

- **Identity resolution and quote lifetime:** OpenRouter IDs resolve directly; direct
  `openai`, `openai-chatgpt`, and `anthropic` names resolve under their catalog author,
  while ambiguous names or opaque subscription aliases without a verified mapping fail
  before inference. Quotes are stored by content hash with selected rates, catalog
  hash/provenance, issue/expiry timestamps (1-hour TTL), and normalization policy.
  Accepted runs keep their original pricing snapshot permanently; the client retains its
  pending operation key and quote across uncertain network failures and requests a fresh
  quote only after HTTP `410` explicitly confirms the expired operation was never
  accepted.
- **Normalization rules:** Catalog USD-per-token rates convert to reference credits per
  1M tokens (not a claim about subscription plan consumption). Missing cache rates
  normalize to the input rate. One prompt-length tier (`long_context`) is supported,
  applied to the whole request strictly above `threshold_input_tokens` (inclusive of
  cached input). Nonzero `internal_reasoning` rates must equal the completion rate at
  every tier because reasoning tokens are included in output usage and billed once;
  differing reasoning rates, unknown nonzero charges, paid server tools, multimodal
  blocks, and model fallbacks are rejected (listed image/audio rates are excluded under
  text-only enforcement, and optional web-search pricing is excluded only on
  inference-only routes). Agent-executed function tools remain enabled, and
  solver-supplied prices or upstream URLs are never accepted.
- **Inference-only OpenRouter assertion:** OpenRouter account-level plugins ("Prevent
  overrides") can force server tools even when requests omit them. Disable default
  plugins and server tools in the OpenRouter workspace owning the key, then pass
  `TESTBED_OPENROUTER_INFERENCE_ONLY=1` in the environment of `openrsi-space local run`
  (forwarded to the gateway as `DUNGENESS_OPENROUTER_INFERENCE_ONLY`; hosted runs use
  the operator's assertion for the platform account). Without it, OpenRouter inference
  fails closed before dispatch.

## Parallel accounting and evaluation

Every process and model in a run shares one gateway spending ledger and concurrency
envelope:

- **Model concurrency and request lifetime:** Runs default to **4** simultaneous
  upstream model requests (`model_access.max_parallel_requests` in `1..16`), a FIFO wait
  queue of **16** requests waiting up to **30 seconds** (`model_queue_full` /
  `model_concurrency_limit`, HTTP `429`, `Retry-After: 1`; disconnected waiters are
  dropped without charge), and **24** max active non-health gateway HTTP requests
  (`gateway_capacity`). Admitted calls share a **3,600-second** monotonic request
  deadline (30-second connect timeout, no shorter quiet-reasoning read cutoff); if the
  client disconnects from a stream, the gateway continues draining upstream within the
  deadline to settle final usage.
- **Actual-spend admission and output bounds:** Under `actual-spend-admission-v1`, the
  gateway admits requests against actual settled spending (`normalized_usd`, plus
  provider-reported `billed_usd` on OpenRouter) rather than per-call dollar holds.
  OpenRSI compiles runs with `bounded_requests: true` and a **65,536-token** per-request
  output ceiling: omitted output limits default to at most **16,384** tokens, and
  oversized explicit limits fail before dispatch (`output_token_limit`). Conservative
  in-flight token holds (`bounded-token-admission-v1`) apply only when a finite
  `max_model_tokens` cap is configured.
- **Zero-token rejections vs. unsettled usage:** Pre-generation rejections settle at
  zero tokens only when they match the route's validated `error_contract` (`legacy`
  routes settle complete JSON HTTP `400` `invalid_request_error`; `anthropic`,
  `claude-subscription`, `amazon-bedrock-claude`, and `amazon-bedrock-runtime` also
  settle confirmed JSON HTTP `429` rate-limit/quota errors; HTTP `422` is never
  automatically free). All rejection bases remain in the ledger. Successful responses
  missing usage, unsettled interrupted streams, and unrecognized error bodies block
  further model admissions.
- **Budget cutoff and in-flight overshoot:** Once settled spending reaches the run cap,
  no new model requests start; already-admitted in-flight calls finish and their full
  cost is recorded. Because admission is not a hard provider billing cap, parallel
  in-flight calls can overshoot the budget. Under validity policy v3
  (`ecdsa-trusted-checkpoints-v3`), OpenRSI accepts in-flight overshoot only when
  canonical gateway admission events prove every charged call started before settled
  spending reached the cap—costs are never clipped (see
  [scoring and budget views](funding-and-scoring.md#scoring-and-budget-views) for
  $10/$20/$50/$100/Best curve projection).
- **Gateway-mediated stateless evaluation:** `evaluate [--json] PATH` posts raw file
  bytes or a directory TAR archive (default 16 MiB limit, 32 MiB ceiling) to the gateway
  (`DEV_SCORER_URL=http://gateway:8080/evaluator`, `/evaluator/score`; `run-status`
  queries `/status` and `/evaluator/status`). Under `gateway-mediated-evaluator-v1`, the
  gateway enforces the submission cap (`DUNGENESS_MAX_SUBMISSIONS`, default 200) and a
  dedicated evaluation queue (`1..16` parallel slots, default `1`, plus up to `16`
  queued waiters—independent of model-request slots), forwards opaque bytes to the
  stateless `dev-scorer` sidecar (`stateless-evaluator-v1`) on `problem_internal` (no
  `usage/` mount, event token, or egress), hash-verifies and atomically persists passing
  UTF-8 candidate snapshots (`<= 8 MiB`, `<= 2,000` files) under
  `usage/passing-candidates/<sha256>.json`, and logs ordered `evaluation.completed`
  events. For ECDSA (`benchmark-sh`), each request unpacks into an isolated temporary
  build directory under a distinct unprivileged UID/GID (`2 GiB` physical-memory budget
  per slot) and returns `status`, `score`, `avg_toffoli`, `peak_qubits`,
  `source_sha256`, `candidate_sha256`, `evaluation_id`, `run_id`,
  `submissions_remaining`, and optional `note`, `detail`, or `screening_findings`. A
  sidecar HTTP `400` refunds the submission slot; `502` and `504` consume the slot and
  record `error` or `timeout`.

## Research tracks and runtime resources

A problem or research track may declare an optional `runtime` object with:

- `workspace`: `cpus` (`1..1024`), `memory_mib` (`64..1048576`), `storage_mib`
  (`256..1048576`), mapped onto the Dungeness task's `resources.agent` (`cpus`,
  `memory_mb`, `storage_mb`).
- `evaluation`: `max_parallel_evaluations` (`1..64`) and
  `max_parallel_model_requests` (`1..64`, mapped onto
  `model_access.max_parallel_requests`).
- `vm_tier`: `standard`, `large`, `compute-large`, or `memory-large` (used by
  the hosted verifier for worker placement).

Omitted fields inherit the problem's own values. Locally, pass
`--track-file track.json` or `--runtime-file runtime.json` to `openrsi-space
local run`; remotely, pass `--track ID` to `openrsi-space remote submit`.

`runtime.evaluation.max_parallel_evaluations` takes effect by writing a per-run
copy of the problem's budget policy (`budget-policy.yaml`) beside the generated
task with `evaluation.max_parallel` set and pointing `task.policies.budget` at
it (never modifying the problem's policy file). Values above `1` require a
Dungeness runtime declaring `gateway-mediated-evaluator-v1` and a problem with a
development evaluator; preparation fails closed otherwise.

For local `openrsi-problem-v1` package runs, `openrsi-space local run
HARNESS_DIR --problem-dir PATH` delegates directly to `dungeness run-package`
(requiring `package-runner-v1`, plus `package-interactive-eval-v1` when
`--interactive-evaluation` is set), supports `--gateway-image`,
`--evaluator-image`, `--openrsi-problems`, and `--offline`, and records
`evidence: "local-development"` (`local_evidence_eligible: true` only when a
live run completes with settled model exchanges matching a funded package in
`/public/problems`; offline or incomplete runs remain `false`).
