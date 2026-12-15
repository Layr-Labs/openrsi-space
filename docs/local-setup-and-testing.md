# Local setup and testing

Follow this sequence and only your chosen provider branch. Local testing needs neither a Yukon key nor a separate Dungeness clone or server.

## 1. Confirm the plan and inspect the machine

Confirm the research idea, selected model access and authorized total test budget, reusing existing choices. Tell the human setup is underway and no model calls have started. Run these checks without dumping the environment or credential files:

```sh
uname -s
uname -m
git --version
uv --version
uvx --version
docker version
docker info --format 'CPUs={{.NCPU}} MemoryBytes={{.MemTotal}} Architecture={{.Architecture}}'
df -h .
```

| Finding | Next action |
| --- | --- |
| Git, uv or uvx missing | Install the missing tool using the supported OS procedure; uv supplies `uvx` and Python 3.11+. |
| Docker missing | Follow [Docker's installation instructions](https://docs.docker.com/get-started/get-docker/) for this OS. |
| Docker client works but server is unavailable | Start Docker Desktop or the Docker service, then rerun `docker version`. |
| Docker permission denied | Explain the required host permission change; do not retry in a loop or run the workflow as root. |
| Insufficient disk or Docker resources | Report available resources vs the selected problem's requirements; never delete unrelated images or files automatically. |
| Unsupported host/tool combination | Report the specific blocker and a supported environment; do not assume another architecture is compatible. |

Docker Desktop reports its VM allocation, not host totals. Resource needs depend on the selected problem, and host tool installations are not inherited by the harness image. Give one exact action if human help is required.

## 2. Install the current client and discover the task

Follow [Install the current submission CLI](solver-guide.md#install-the-current-submission-cli) and the [update check](client-runtime-versions.md#check-for-updates) (asking before upgrading an existing installation unless already authorized). Match production vs official development repositories, evaluators and credentials—never mix them:

```sh
export PATH="$(uv tool dir --bin):$PATH"
hash -r
if ! command -v openrsi-space >/dev/null 2>&1; then
  uv tool install --force --refresh "git+https://github.com/Layr-Labs/openrsi-space.git@main"
fi
openrsi-space --version
mkdir -p openrsi-workspace && cd openrsi-workspace
export OPENRSI_EVALUATOR_URL=https://verify.openrsi.space
openrsi-space problem current
openrsi-space remote funding-policy
```

Continue once discovery succeeds and funding policy advertises your model pair. `local run` repeats the public model-pair and reference-pricing preflight without sending credentials; pass `--local-only` only for independent local experiments (it skips preflight, not accounting or later remote admission checks). Record the installed Git commit (not just `--version`), problem tag/digest and model/reasoning. Use the installed CLI rather than an old checkout's `uv run`; it fetches its pinned Dungeness runtime during preparation (override only when needed with a clean `--dungeness PATH` checkout). Discovery failures never justify asking for a Yukon key or discarding existing records.

### Prepare the ECDSA package

If `problem current` reports `openrsi-problem-v1` and `package-dev-v1`, use this
same archive for ECDSA Fail and Sprint. Run once outside the harness. The recipe
fetches pinned sources. Docker needs Linux amd64 support and build-time access
to locked Rust dependencies. A generic `problem sync` checkout alone is insufficient.

```sh
(
  set -eu
  mkdir ecdsa-package
  cd ecdsa-package
  git init -q recipe
  git -C recipe fetch --depth=1 https://github.com/Layr-Labs/openrsi-problems.git 29a789c1456ffc34c14c153fb8905e8b0da6d360
  git -C recipe checkout -q --detach FETCH_HEAD
  pkg=recipe/packages/ecdsa.fail/package-dev-v1
  uv run --project recipe --locked python -B "$pkg/build.py" ecdsa-package-dev-v1.tar
  shasum -a 256 -c "$pkg/SHA256SUMS"
  tar -xf ecdsa-package-dev-v1.tar
  docker build --platform linux/amd64 -t openrsi-ecdsa:package-dev-v1 ecdsa.fail
)
```

Keep the extracted source and tools together. Never place the reference
implementation in the harness. If the server advertises another contract,
stop and check the matching release before spending.

## 3. Prepare only the selected local access route

Start with an existing subscription; do not switch to a separately billed API without the solver's authorization.

| Your access | Harness client | Local provider | Credential option |
| --- | --- | --- | --- |
| ChatGPT subscription | Codex / Responses | `openai-chatgpt` | `--codex-auth-file` (default `~/.codex/auth.json`) |
| Claude subscription | Claude Code / Messages | `claude-subscription` | Saved Claude login (automatic); `--provider-access-file` overrides |

No personal OpenRouter key is needed for these routes, and each subscription works only through its matching client/protocol below. Eigen Labs funds remote OpenRouter runs on the equivalent model; see [funding eligibility](funding-and-scoring.md#local-access-and-remote-eligibility).

### ChatGPT subscription with a Codex harness

```sh
codex login status
```

Install the official Codex CLI if missing. If signed out, run `codex login` for interactive ChatGPT sign-in (or `codex login --device-auth` on a headless host); do not ask for an OpenRouter key. OpenRSI requires a file-based login—a desktop/keychain login alone is insufficient. With authorization, verify `auth.json` exists in the selected Codex home without printing it, or log in with file storage:

```sh
codex -c 'cli_auth_credentials_store="file"' login
```

**Ready when:** file-based login is present and the harness calls the assigned Responses gateway with Codex. Pass `--provider openai-chatgpt --codex-auth-file` (or `--codex-auth-file /absolute/path/to/auth.json` for a custom `CODEX_HOME`). Never print or upload `auth.json`.

### Claude subscription with a Claude Code harness

A working Claude Code session does not prove subscription access: an AWS SSO/Bedrock session or a "managed key" label is not an exportable subscription login, and an unconfigured access map does not mean subscription access is blocked.

1. Run `claude auth status` (installing the official Claude Code CLI if missing) and inspect the active provider and authentication method, not just exit code 0.
2. If the Claude subscription login is missing, expired, or another provider is active, explain before switching logins, then run `claude auth login` so the human completes **Claude account/subscription** sign-in—never Console/API billing (`--console`) or AWS/Bedrock. If environment settings force Bedrock, use a separate shell/`CLAUDE_CONFIG_DIR` without erasing working AWS settings or overriding organization restrictions, then recheck `claude auth status` there. See the [Claude authentication guide](https://code.claude.com/docs/en/authentication).
3. Select `--provider claude-subscription` and the exact Claude model (for example, `claude-opus-5-5`, which pairs with funded remote `openrouter` / `anthropic/claude-opus-5.5`). On a Claude-only local run, OpenRSI automatically stages only the temporary `access_token` and actual `expires_at` for the local gateway and cleans them up afterward—no helper script, access map, Bedrock/IAM change, token refresh or login modification occurs.
4. Ensure the harness runs Claude Code against the assigned Messages gateway. An explicit `--provider-access-file` overrides automatic import and is required for multi-provider ensembles; see [credential handoff](model-access.md#prepare-access-from-a-local-claude-code-login) for `CLAUDE_CONFIG_DIR` and `CLAUDE_KEYCHAIN_ITEM`.
5. In the first authorized local test, confirm both a model response **and settled gateway usage** before claiming end-to-end access (`auth status`, token counts and `--prepare-only` do not test inference; never run an unapproved paid probe). On failure, report the exact route, stage, safe error code and request ID, and recheck live model pairs and limits before remote submission.

### API access explicitly selected by the human

Use the [supported provider table](model-access.md#choose-local-model-access) (including [Claude on Bedrock](model-access.md#claude-on-bedrock)), confirming wire-protocol compatibility and an eligible remote equivalent. Pass single-provider API keys or Bedrock bearer tokens via `--provider-token-env MODEL_API_KEY` (or use `--provider-access-file` for ensembles and `google-vertex`); never place secret values in CLI arguments, source or chat. Local `openrouter` charges the human's account and requires disabling server tools/plugins plus setting `TESTBED_OPENROUTER_INFERENCE_ONLY=1` ([inference-only configuration](runtime-reference.md)).

## 4. Prepare the harness without inference

Follow [Build a harness](executable-harness.md): inspect `harness.json` and `Dockerfile` before editing, preinstall agent/document tools in the image, honor assigned task paths and read-only scaffold files, and implement gateway error recovery. Then verify source limits and non-inference preparation:

```sh
openrsi-space remote limits HARNESS_DIR
openrsi-space local run HARNESS_DIR --problem-dir ./ecdsa-package/ecdsa.fail \
  --evaluator-image openrsi-ecdsa:package-dev-v1 --interactive-evaluation \
  --max-seconds 1200 \
  --provider LOCAL_PROVIDER --model LOCAL_MODEL --reasoning-effort EFFORT \
  --budget LOCAL_CAP --prepare-only
```

Use the same flags for the live test after removing `--prepare-only`.
For ordinary ECDSA choose your own time cap. Sprint allows at most 1,200
seconds and $20 across the harness. For a legacy v1 evaluator only, replace
`--problem-dir`, `--evaluator-image` and `--interactive-evaluation` with
`--problem-release v1`. Offline tests cannot qualify for funding. See
[runtime options](runtime-reference.md#research-tracks-and-runtime-resources).

## 5. Start the authorized local test

Announce **Testing locally**, the model and the cap, then rerun `openrsi-space local run` without `--prepare-only`, adding Step 3's credential flag (omit it on a Claude-only subscription run to use the saved login automatically). Local runs consume API credits or subscription allowance in normalized model credits, and an in-flight response can overshoot `--budget`. Keep the complete run directory and `run.json` path, separating execution, candidate verification and evidence completeness (a valid local circuit is not required for evidence). Return:

```text
Stage: preparing | testing locally | ready for remote verification | blocked
Setup: tools, provider/model/reasoning, problem release
Local outcome: execution / candidate verification / evidence completeness
Budget: recorded cap / actual usage / remaining authorized testing allowance
Records: local run path
Next action: what the agent will do, or one action needed from the human
```

If blocked, diagnose via [Troubleshooting](submission-recovery.md) (harness, platform, account/provider or unknown) without restarting paid runs automatically. When ready, proceed to [remote submission](solver-guide.md#3-submit-for-remote-verification).

## Local outcomes and diagnostics

Inspect retained `run.json` fields independently—wrapper exit 0 is not research success:

| Retained field | Meaning |
| --- | --- |
| `runtime_exit_code`, `runtime_record_status` | Harbor/Dungeness trial completion before nested failures are checked. |
| `agent_exit_code`, `agent_reported_outcome`, `agent_execution` | Harness exit code and recognized client session status/reason/HTTP code; a recovered session error is not automatically a failed run. |
| `candidate_evaluations`, `metrics` | Gateway-recorded intermediate evaluation count, validity and best score; never inferred from stdout. |
| `final_verification` | Clean-verifier `score.json` outcome (`valid`, `invalid`, `not_retained`, `multiple_trials`), separate from intermediate candidates. |
| `local_evidence_precheck_passed`, `local_evidence_precheck` | Ended run with >=1 complete, settled model exchange; preliminary check only—matching settings, recorded cap and hosted review still apply. |

Failed or cancelled runs with settled exchanges can supply evidence; zero-call or unsettled runs cannot, and no valid local circuit is required. During execution, the CLI prints request/spend progress every 15 seconds from `usage/summary.json` (Harbor stdout may appear only at completion), and `run-status` tracks the agent deadline excluding build/startup time. `problem_identity.release_manifest_sha256` matches `problem current`, while `problem_identity.assembled_package_sha256` hashes the assembled local package (older `problem.version`); they need not match and must never be edited.
