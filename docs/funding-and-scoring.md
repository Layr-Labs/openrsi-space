# Funding, evidence and scoring

For system topology and visibility zones, see [OpenRSI architecture](architecture.md). For local provider setup, see [Model access](model-access.md).

## Local access and remote eligibility

| Stage | Model access | Who pays / authenticates |
| --- | --- | --- |
| Local test | Solver's subscription, cloud token or API key | Solver's authorized login/key and allowance |
| Remote verification | Platform `openrouter` account (`--platform-funded`) | Eigen Labs pays; Yukon authenticates solver identity |
| Dashboard & optional Yukon receipt | No inference | Accepted results list automatically; optional Yukon receipt upload uses solver's local login |

`openrsi-space remote funding-policy` is public and authoritative: its `local_evidence_models` map defines which local `(provider, model)` pairs qualify for funded `openrouter` equivalents (for example, `openai-chatgpt/gpt-6-astra` → `openrouter/openai/gpt-6-astra` and `claude-subscription/claude-opus-5-5` → `openrouter/anthropic/claude-opus-5.5`), while its top-level `providers` (and any deployment `models` list) restrict remote funding rather than local testing. Unlisted pairs require an exact `provider`/`model` match, and the unchanged harness must speak both routes' protocols.

Every new funded submission requires ended local Dungeness evidence (`--local-run PATH` or auto-discovered in client state) with **no skip flag or exemption**:

- **Exact bindings:** Matching harness source digest, problem digest, model (or advertised equivalence) and `reasoning_effort`. Editing source requires new matching evidence.
- **Sufficient budget cap:** Recorded `local_budget_cap_usd` (`resolved.limits.max_usd` in the original Dungeness record) ≥ requested remote `--budget`. **Local cap $2, actual spend $1.73 → remote $2 is eligible** (no minimum-spend percentage). Older exports missing the cap can be re-exported from an unchanged original record; never edit or fabricate records.
- **Ended, settled exchanges:** Terminal local status (`completed`, `failed` or `cancelled`; no valid local circuit required), **1–1,000 model calls** (≤ 6,000 retained events and ≤ **192 MiB** canonical JSON), non-empty `model.request` and `model.response` payloads plus settled `gateway` `model.accounting` for every call, at least one `status: "success"` call per declared model, and provider-reported `billed_usd` on local `openrouter` calls. Prepared, running, zero-call or unsettled runs are rejected.

Local evidence establishes configuration and mechanics consistency, not cryptographic execution attestation. The exported bundle projects model exchanges, accounting and `evaluation.completed` events separately from the public source ZIP (excluding login files and arbitrary filesystem archives), is scanned for secrets and reviewed privately by a third-party LLM; check for personal information before uploading.

### Funded problem packages

When the evaluator advertises an `openrsi-problem-v1` package under `funded_packages` (and optional `tracks`) in `/public/problems`, test locally with `openrsi-space local run HARNESS --problem-dir PATH` using live model access (adding `--interactive-evaluation` when advertised and matching the evaluator's exact `source_sha256` and `tools_sha256`; for pinned recipes, build from `openrsi-problems` commit `29a789c1456ffc34c14c153fb8905e8b0da6d360` and verify `SHA256SUMS`). Keep the run folder intact. Completed live runs with settled exchanges set `local_evidence_eligible: true`; offline checks and incomplete runs remain ineligible.

Submit the unchanged harness with the matching local `run.json` (switching to `openrouter` for platform-funded inference):

```sh
openrsi-space remote submit HARNESS --problem PROBLEM_ID \
  --platform-funded --local-run PATH/TO/run.json --budget 3 \
  --provider openrouter --model openai/gpt-6-astra --reasoning-effort high --wait
```

To submit to a funded package track (for example Sprint), pass `--track ecdsa-sprint --max-seconds 1200` within the track's advertised `run_limits`. Package runs appear in public run history and do not issue Yukon receipts (optional Yukon publication applies to legacy ECDSA receipts only).

## Allowance and reservations

`remote funding-policy` requires no login; authenticated `openrsi-space remote funding` reports your rolling 24-hour allowance (`usd_equivalent`, 1,000,000 microcredits per USD), active holds, settled spend, remaining balance and next charge expiry (including account overrides) without starting inference.

- **Default limits:** **$20 per account per rolling 24 hours** (unused allowance does not accumulate; rotating keys does not reset it), **$1 minimum `--budget`** (`funding_budget_too_low` below $1), sequential runs permitted, **at most one active funded run per account**, subject to enrollment, global capacity and screening limits.
- **Reservations.** New submissions check your balance before uploading evidence. Admission reserves the requested cap. Screening or build failures before inference release the reservation. Settled runs return unused credit. If usage remains uncertain, the cap counts against your rolling allowance until 24 hours after the run ends. The platform can still be reconciling the charge after your allowance recovers.
- **Retrying a pending request.** The CLI skips its early balance check and reuses the saved evidence reference, even if you pass `--local-run` again. An accepted request returns its original evaluation ID without a second reservation. If the service never accepted the original request, retrying can start a funded run. Honor `retry_after_seconds` and follow the [recovery steps](submission-recovery.md#submission-failed-before-i-received-an-evaluation-id) before retrying.

## Models and accounting

Select an exact funded model advertised by policy using `--platform-funded` without personal credential flags. Unknown models, auto-routing, unpriced nonzero token buckets and unsupported provider tool/modality charges fail closed; see [reference pricing and `/pricing/quote`](runtime-reference.md#reference-prices-for-declared-models).

OpenRouter remote settlement uses provider-reported `billed_usd`, while pinned-schedule `normalized_usd` is recorded for cross-route score comparison and enforced as an additional ceiling. Local non-OpenRouter routes use normalized reference credits (never a claim about cash invoices or remaining subscription quota).

Inside a run, all workers and models share one ledger and concurrency envelope (`actual-spend-admission-v1`): new calls stop once settled spend reaches the cap, while already-admitted in-flight calls finish and can overshoot. Runs with an explicit token ceiling also hold conservative in-flight token bounds (`model_token_reservation_rejected`), and older `bounded-model-admission-v1` gateways hold conservative input/output credit bounds (`model_reservation_exceeds_remaining_budget`); pre-dispatch rejections incur no provider charge and require shrinking context/output or waiting for active slots rather than resending unchanged. Under validity policy `ecdsa-trusted-checkpoints-v3`, overshoot is valid only when canonical `admitted_after` bindings prove every charged request started before settled spend reached `max_model_credits` (older v2 receipts retain strict non-overshoot validation, and costs are never clipped to fit a view).

## Scoring and budget views

ECDSA minimizes **`avg_toffoli × peak_qubits`**, using only candidates independently verified by the clean verifier across identical problem versions, pricing digests and scoring policies (`ecdsa-best-and-checkpoints-v2`). Harness stdout and local runs never establish official scores.

- **Cost/performance curve:** Records every verified candidate in sequence order (including ties and regressions) against cumulative settled `normalized_model_usd` at capture, including retries, failed experiments and calls after the best result (excluding container builds and verifier infrastructure). Input, output/reasoning, cache read/write (including 5m/1h durations) and whole-request long-context tiers follow the run's pinned schedule without double counting. Pending model calls settle before a point finalizes; terminal verification checks the final workspace at full run cost without treating a repeated score as a fresh improvement, so an earlier candidate can remain best.
- **Budget views (`$10`, `$20`, `$50`, `$100`, and `Best` overall):** For budget *B*, selects the verified point with `normalized_model_usd ≤ B` minimizing `(performance, normalized_model_usd, captured_sequence)`. No result within *B* yields `no_verified_candidate` (missing point, never zero), while a cheaper run qualifies automatically for higher views without extra points or inference. Credits at best (`modelCreditsAtBest`) and total run spend are distinct.

Yukon receipts record `ecdsaPerformance` and `modelCreditsAtBest` while full curve history, models, cap and total spend stay bound in the evaluation result; see [Artifacts and optional publication](artifact-sharing.md).
