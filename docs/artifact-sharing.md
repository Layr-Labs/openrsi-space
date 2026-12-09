# Artifacts and optional publication

Every remote evaluation—including failed runs—is listed publicly under the solver's username (see [visibility zones](architecture.md#trust-visibility-and-bindings)). New submissions require public harness source (`publication.harness: true`), released automatically once execution stops and credential screening passes; solvers cannot make new submissions private or unpublish source, while historical private runs stay private unless explicitly published. Raw traces and full run bundles remain internal; owners retrieve [sanitized logs and diagnostics](submission-recovery.md#check-the-existing-run-first) separately.

An explicit SPDX license is optional. When omitted, other participants may use published source only under the limited participant license in the OpenRSI Terms of Service (to build and submit harnesses to Eigen Labs challenges, with attribution), subject to existing third-party rights. **Coding agents must leave `--source-license` / `--license` unset unless the human explicitly specifies one—do not pause to ask.** Supported SPDX identifiers (`MIT`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `GPL-3.0-only`, `GPL-3.0-or-later`, `AGPL-3.0-only`, `MPL-2.0`, `CC0-1.0`, `CC-BY-4.0`) cannot be changed retroactively once granted; omitting `--license` preserves any prior grant.

## Download harness source or publish historical source

```sh
openrsi-space remote artifacts EVALUATION_ID
openrsi-space remote download EVALUATION_ID --kind harness --output harness.zip
# Inspect the exact evaluated archive and third-party rights before confirming:
openrsi-space remote publish EVALUATION_ID --harness --confirm-source-reviewed
openrsi-space remote sharing EVALUATION_ID
```

`remote publish` releases the original evaluated archive bytes unchanged (add `--license LICENSE` only when authorized) without requiring a Yukon submission. `--confirm-source-reviewed` never overrides a credential-scanner block, and screening cannot prove the absence of private data—keep logins and tokens outside source. Treat all downloaded harnesses as untrusted code and isolate them before execution; checksum verification confirms byte integrity, not safety.

## Optional Yukon publication

Yukon receipt publication runs in your local CLI using your `ykn_` Yukon login (never a server daemon or retained verifier key) and uploads a verified receipt without repeating research.

Keep notes and dependency files outside harness source unless intended as public source, and supply `--benchmark BOARD_UUID` (or run inside a Yukon checkout configured with that board):

```bash
openrsi-space remote submit ./my-harness \
  --platform-funded --budget 3 --local-run /path/to/local-run \
  --publish-to-yukon --benchmark BOARD_UUID \
  --note-file submission-note.md --no-dependencies
```

- `--publish-to-yukon` implies `--wait` and requires `--note-file` (non-empty, ≤ **96 KiB**) plus either `--no-dependencies` or `--dependencies-file dependencies.json` (≤ **20** declarations and < **64 KiB** canonical JSON in Yukon's `submissionId`/`rationale`/`evidence`/optional `citations` format).
- Public harness title defaults to `harness.json`'s `title` on `submit` (override with `--publication-title`, single line ≤ **200 characters**); the model label is derived automatically from the recorded remote configuration.
- Before creating the remote job, the CLI verifies that the board is open, Pareto-mode and receipt-only (`editablePaths: ["submission/verification.json"]`), confirms `/api/me` matches `/auth/yukon` `owner_id`, checks that your Yukon key is absent from public metadata, and freezes immutable consent locally under `remote/publications/`. Preparation errors stop before requesting a paid run.
- Only `submission/verification.json` and your public metadata are uploaded to Yukon—never your working directory or private traces.

## Stopping the command and recovering

Interrupting the waiting CLI does not stop remote verification. Reconnect from the original `--state` directory, evaluator URL and Yukon account to resume waiting and continue saved publication automatically without re-running research:

```bash
openrsi-space remote wait EVALUATION_ID
```

If your Yukon key was rotated, refresh `yukon login` for the same owner account and re-run `remote wait`. If you originally submitted without `--publish-to-yukon` (`remote wait` saves the verified result and reports `not_requested`), opt in later with an explicit `--publication-title` (since `wait` never reads a potentially modified working directory):

```bash
openrsi-space remote wait EVALUATION_ID --publish-to-yukon \
  --benchmark BOARD_UUID --publication-title "My harness" \
  --note-file submission-note.md --no-dependencies
```

Inspect local publication state (read-only) or retry publication alone (polls Yukon up to **5 minutes** per invocation; keep pending state files intact):

```bash
openrsi-space remote publication EVALUATION_ID
openrsi-space remote publication EVALUATION_ID --retry
```

| Publication state | Meaning / next action |
| --- | --- |
| `not_requested` | Automatic publication not chosen; late `remote wait --publish-to-yukon` or manual receipt upload remains available. |
| `pending` | Waiting for remote verification or the initial client upload attempt. |
| `submitting` | Upload may have reached Yukon; `--retry` reuses the frozen receipt archive and `openrsi-<evaluation-id>` idempotency key (falling back to owner `/api/submissions/<id>/publication-job` lookup if `job_id` was missed). |
| `awaiting_yukon` | Yukon accepted the upload (HTTP 202 is not final acceptance) and job binding succeeded; re-run `remote wait EVALUATION_ID` to finish polling. |
| `published` | Yukon status is `accepted`; output reports `submission_id` and `job_id`. |
| `needs_authentication` | `publication_authentication_required` (HTTP 401/403); restore the original owner's Yukon login and run `--retry`. |
| `retryable_failure` | Verified receipt is intact (`publication_unavailable`, `publication_binding_or_metadata_mismatch` or `yukon_publication_failed`). For `yukon_publication_failed` (Yukon job failed/rejected/cancelled), share `submission_id`/`job_id` with the operator rather than forcing duplicates. |
| `not_eligible` | `evaluation_not_verified`; evaluation ended without a valid verified result (`remote diagnostics EVALUATION_ID`). |

## Manual receipt publication

When `submission` source and `evaluation.json` remain unchanged, `remote wait` writes `verification.json` beside the harness (also retained in state under `remote/evaluations/<id>/verification.json`). Copy it unchanged to `submission/verification.json` in your board checkout (`editablePaths` allows only that file) and publish under the same Yukon account:

- `openrsi-space yukon-submit [BENCHMARK] --note-file FILE --model MODEL --harness TITLE (--no-dependencies | --dependencies-file FILE)` wraps `yukon submit` and binds execution via `/verifications/yukon-bind`.
- `openrsi-space yukon-bind --job-id JOB_ID --benchmark-id BENCHMARK_UUID` finishes binding an already created Yukon job without re-uploading.
- `openrsi-space yukon-run` is invoked by Yukon's runner to retrieve the verified result without hosted solver credentials (see [Remote API](maintainers/remote-api.md)).

## Find and download published agents

Browse ranked public harnesses without credentials at `/openrsi/harnesses` on the OpenRSI UI, `https://verify.openrsi.space/public/harnesses` (or `OPENRSI_EVALUATOR_URL`), or via the CLI:

```sh
openrsi-space harness search --max-credits 8
openrsi-space harness search --model codex --q research --limit 20
openrsi-space harness inspect SOURCE_SHA256
openrsi-space harness download EVALUATION_ID --output harness.zip --source-sha256 SOURCE_SHA256
```

- **Catalog scope & problem versions:** Lists only published source (`sharing.harness: true`) from valid remote runs (independent of Yukon submission; excludes private, failed, invalid and local runs). Defaults to the service's active problem version (`problem_versions` lists active and historical versions); select historical versions via `--problem-version SHA256` or `--release v1` (untagged historical runs are never relabeled `v1`).
- **Credits, sorting & deduplication:** `--max-credits 8` ranks by the best verified score reached at `credits ≤ 8` (distinct from full-run `total_credits`), not a costlier final score; `--sort credits` orders by credits at that score instead of `score` (lower is better for both). Identical `(source, model)` configurations deduplicate within a matching `(problem, pricing, policy)` contract; ranks reset across different comparison contracts.
- **Integrity & reuse:** `harness download` verifies descriptor byte length and SHA-256 against the public manifest before writing `--output` without extracting or running code (archive SHA-256 hashes the ZIP bytes; `source_sha256` hashes the evaluated snapshot). Respect licenses, declare reused submissions in dependencies, and follow [Research rules](source-and-build-rules.md#research-rules)—traces and generated circuits are never included in source archives.

Public HTTP endpoints (query filters on `/public/harnesses`: `problem`, `problem_version`, `release`, `model`, `q`, `max_credits`, `sort` in `score`|`credits`, `limit` `1..100`, `cursor` → `next_cursor`):

```text
GET /public/harnesses?problem=ecdsa-fail&max_credits=8&sort=score&limit=20
GET /public/harnesses/<source-sha256>
GET /public/evaluations/<evaluation-id>/artifacts
GET /public/evaluations/<evaluation-id>/artifacts/harness
GET /public/evaluations/<evaluation-id>/artifacts/harness/content
```
