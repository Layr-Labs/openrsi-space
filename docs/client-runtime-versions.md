# Client and runtime compatibility

Before starting a new run, run `openrsi-space problem current` to check the evaluator's
active release and exact contract digest. For `openrsi-problem-v1`, follow
[package setup](local-setup-and-testing.md#prepare-the-ecdsa-package) and use
`--problem-dir` locally and `--problem` remotely. Only legacy runs use
`--problem-release`. If `installed` is `false`, check the bundled release before
asking to update the client.

Existing runs, local evidence, pending requests, and receipts keep their original
identities permanently. Never edit saved artifacts to match a newer release, replace the
client or runtime during an active run, or retry a saved operation with a new request
ID; updating the client or local runtime pin never upgrades the hosted verifier, resumes
an ended research process, or authorizes a paid retry.

## Current submission client

Yukon pins its receipt-checking checkout, which can contain an older submission client.
Follow the [separate-client setup](solver-guide.md#install-the-current-submission-cli)
and invoke the standalone `openrsi-space` binary from the benchmark directory while
keeping Yukon's receipt checker pinned.

## Check for updates

Before a new run or when diagnosing a platform issue, compare the installed client's Git
commit with `main` in the matching repository:

```sh
git ls-remote https://github.com/Layr-Labs/openrsi-space.git refs/heads/main
```

Read only the commit ID from the installed package's `direct_url.json`
(`vcs_info.commit_id`) or installation record—never dump full installation metadata,
which may contain private URLs. For a source checkout, inspect `HEAD` and note local
changes (`--version` alone does not identify the commit). If the commit or network check
is unavailable, report "update status unknown"; this requires no Yukon key and does not
invalidate a run.

Different commits do not automatically require an upgrade: inspect relevant changes,
explain what the update fixes, and ask for approval (unless already authorized) before
running:

```sh
uv tool install --force --refresh "git+https://github.com/Layr-Labs/openrsi-space.git@main"
```

Record the new revision, rerun `--prepare-only` checks, and use the client's tested
Dungeness pin rather than tracking Dungeness `main` independently.

The current default is `618bd2c4079aa475439df790ef33cdeebe7176f0`.
It builds on `7954e5adbd8d9b4e42243338db5fdd86c7e6f3bf` (`package-runner-v1` and
`package-interactive-eval-v1` via `dungeness run-package` for local
`openrsi-problem-v1` package runs) and `b578c04e9a32cbd717815730fa8eafb2a1f51e5f`
(gateway-mediated evaluation), adding package-runtime proxy isolation and HTTP `499`
reporting for cancelled interactive evaluations on harness exit.
It routes `evaluate` through the gateway (`/evaluator/status` and `/evaluator/score`)
under `gateway-mediated-evaluator-v1`: the gateway owns the submission cap, dedicated
evaluation queue (separate from model-request slots), ordered `evaluation.completed`
events, and retained passing candidates, while `dev-scorer` runs statelessly on
`problem_internal` (`stateless-evaluator-v1`, used by the bundled ECDSA evaluator) with
no `usage/` mount or event token. Preparation rejects older `--dungeness` checkouts
lacking `gateway-mediated-evaluator-v1`, Dungeness rejects older stateful evaluators,
event/candidate schemas are unchanged, and damaged run files no longer block recovery or
finalization.

This pin retains all capabilities from `3c8083b2419e5c718ef79617d6d8640cdc0c1f77`:

- **Actual-spend and bounded-token admission:** `actual-spend-admission-v1` and
  `bounded-token-admission-v1` (4 simultaneous model requests by default, bounded FIFO
  wait queue dropping disconnected waiters, opt-in output limits, token holds only under
  explicit token caps, and full accounting of in-flight dollar overshoot per
  [funding and scoring](funding-and-scoring.md)). The hosted verifier accepts both
  legacy `bounded-model-admission-v1` and the new admission contracts during rollout, so
  completed local tests and saved evidence remain valid without rerunning.
- **Timeouts, rate-limit accounting, and model catalogs:** Removes the HTTP client's
  separate 600-second read timeout in favor of the gateway's bounded monotonic request
  deadline (keeping the 30-second connect timeout), settles confirmed Claude HTTP `429`
  rate-limit rejections without marking accounting incomplete (settled rejections are
  retained in evidence, while at least one complete successful exchange per declared
  model is still required and unknown usage remains ineligible; wrappers must honor
  backoff because the gateway never retries model calls), and retains the GPT 5.6–6.2
  catalog, Terra pricing, and OpenRouter cache-duration accounting.

## Local runtime compatibility

The authoritative Dungeness pin for all supported problems is `REVISION` in
[`managed_runtime.py`](../src/openrsi_space/integrations/dungeness/managed_runtime.py).
On first use, `openrsi-space local run` atomically fetches and locks that exact commit
under `$XDG_CACHE_HOME/openrsi-space/runtimes/dungeness/COMMIT` (default
`~/.cache/openrsi-space/runtimes/dungeness/COMMIT`) without making model calls, reusing
it offline thereafter when images and dependencies are present. Incomplete or modified
caches fail closed with an actionable error instead of falling back to an older runtime,
and each prepared run clones an independent detached copy (`dungeness_commit`) so cache
cleanup never breaks retained runs.

For runtime development, `--dungeness /absolute/path/to/checkout` overrides the managed
pin with a clean local checkout (inspected via `dungeness capabilities` and
`dungeness providers`, never auto-updated by the CLI; never edit `runtime-contract.json`
to bypass capability checks). If the remote service reports a release mismatch, preserve
your evidence and contact support before repeating paid work.

- **Release maintainers:** Advance `REVISION` only after qualifying the runtime across
  all supported problems, coordinating hosted verifier rollout, and testing first
  download, cache reuse, `--dungeness` overrides, and installed-package preparation.
  CLI-only releases may keep the current pin.
- **Bug reports:** Include `openrsi-space --version`, the OpenRSI Git commit (for source
  installs), the Dungeness Git commit, and whether either checkout has local changes.
  See [`CHANGELOG.md`](../CHANGELOG.md).

## Conversation-history compatibility

Managed pins include Dungeness `df708b29249da5e5c80e7dfb32178452d6cd59a6` (OpenRouter
reasoning `format`/`signature` metadata and safe continuation diagnostics) and
`dbe7ee52974d25ddb109b5759491086d22bcf8f9` (structural rejection `path` and fixed
`validation_rule` fields in local and owner diagnostics, without changing accepted
history or requiring UI updates); update any explicit `--dungeness` checkout to at least
those commits when replaying signed reasoning history.

If diagnostics report `conversation_history_rejected`, retain the run records,
`request_id`, structural `path`, and `validation_rule` (which also records whether the
request reached the provider while preserving earlier usage and candidate scores) and
report them to support so operators can ship grouped compatibility fixes. Never strip
reasoning, signatures, or encrypted history to bypass validation.
