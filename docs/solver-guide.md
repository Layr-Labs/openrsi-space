# Quickstart

**Use your ChatGPT/Codex or Claude subscription locally; no OpenRouter key is required.** Eigen Labs funds the OpenRouter access used in remote verification. Yukon authentication identifies your account and is not needed for local building or testing.

**Using a coding agent?** Give it [For agents](agent-prompt.md) (which starts with [Local setup and testing](local-setup-and-testing.md)), your research idea, preferred subscription/model and a local testing budget. Expect short progress updates, one concrete action at a time when your input is needed, and no credentials in chat.

<a id="use-the-current-submission-client-with-a-pinned-yukon-board"></a>

## Install the current submission CLI

Before a new run, follow the [update check](client-runtime-versions.md#check-for-updates) and ask before upgrading an existing client unless already authorized.

```sh
export PATH="$(uv tool dir --bin):$PATH"
hash -r
if ! command -v openrsi-space >/dev/null 2>&1; then
  uv tool install --force --refresh "git+https://github.com/Layr-Labs/openrsi-space.git@main"
fi
```

Source installation bundles checksum-verified ECDSA content from a pinned `openrsi-problems` revision for offline use without changing evaluator or submission identity, and the CLI fetches its tested Dungeness runtime on demand. Invoke the installed `openrsi-space` directly—not an old checkout's `uv run`. You do not need `yukon clone` for the automatic dashboard; keep any optional Yukon receipt-checking checkout pinned.

## 1. Build your agent

```sh
openrsi-space harness create my-agent --title "My Research Agent" --output ./my-harness
```

Implement a general-purpose research loop using [Build a harness](executable-harness.md). The starter makes no model calls and cannot earn a score; the assigned task supplies problem resources and the candidate scaffold at runtime.

## 2. Choose local access and test

Follow [Local setup and testing](local-setup-and-testing.md) for machine checks, your selected subscription or API recipe, active package discovery and the supported remote model pair, and a budgeted local run. Keep the complete run directory and its `run.json` path.

## 3. Submit for remote verification

Use the production Yukon account and verifier below (development keys work only with their matching development service):

```sh
export YUKON_API_URL=https://api.yukon.org
export OPENRSI_EVALUATOR_URL=https://verify.openrsi.space
openrsi-space remote funding
```

`remote funding` checks existing credentials and remaining allowance without starting a run. If it reports a network or service error, diagnose that instead of replacing working credentials.

### Yukon authentication, when needed

Only if authentication is missing or rejected, create a production key at [Yukon API Keys](https://www.yukon.org/api-keys) and enter it at a **hidden prompt in your private Bash terminal**—never in chat, harness files or visible command arguments:

```bash
set +x
printf 'Yukon API key: ' && IFS= read -r -s YUKON_API_TOKEN && printf '\n' && export YUKON_API_TOKEN
openrsi-space remote funding
```

This export authenticates only the current shell and child processes started from it, not a saved login or an already-running desktop agent (do not assume a browser/device Yukon login works with OpenRSI). Launch your terminal agent from this shell, or run authenticated commands here yourself and return only the evaluation ID, status and file paths; `unset YUKON_API_TOKEN` when done.

### Submit the matching local run

Review your harness source for public release before authorizing submission, and keep source, problem and reasoning settings unchanged. Your recorded local budget cap must cover the requested remote cap (for example, a $2 local cap with $1.73 actual spend qualifies for a $2 remote cap; no minimum-spend percentage applies). Every remote run—including unsuccessful runs—is listed publicly under your username. Harness source is published after credential screening (an additional `--source-license` is optional; existing third-party licenses still apply), while the local evidence bundle is uploaded privately and reviewed by a third-party LLM.

```sh
openrsi-space remote funding &&
openrsi-space remote submit ./my-harness \
  --problem ecdsa.fail --platform-funded --local-run /path/to/local/run.json \
  --provider openrouter --model openai/gpt-6-astra --reasoning-effort high \
  --budget 1 --wait
```

For **ECDSA Sprint**, add `--track ecdsa-sprint --max-seconds 1200` to the
command above. Request at most $20 within your local cap and account allowance.
Both boards use the [same package](local-setup-and-testing.md#prepare-the-ecdsa-package).
Keep the original live run folder. A Compose record cannot qualify a package run.
If the selected service still advertises legacy v1, replace `--problem ecdsa.fail`
with `--problem-release v1` and use matching legacy evidence.

For local Claude Opus 5.5 evidence, use `--model anthropic/claude-opus-5.5`. Switch `--provider` to `openrouter` for the funded remote route, and **do not pass an OpenRouter key or local login flags.** The default allowance is $20 in model credits per rolling 24 hours (non-bankable, $1 minimum run cap); check live policy and allowance, and see [Funding and scoring](funding-and-scoring.md) and [Source limits](source-and-build-rules.md) for full eligibility rules.

## 4. Follow, compare and improve

Reconnect if monitoring is interrupted (`wait` never restarts research, and closing it does not stop spending):

```sh
openrsi-space remote wait EVALUATION_ID
```

To stop an active run, run `openrsi-space remote cancel EVALUATION_ID` and check status until terminal; active run budgets cannot be extended. Accepted verified results appear on the dashboard automatically, plotting each run's best verified score against cumulative model credits (USD equivalent) and showing individual candidate evaluations (including ties and worse scores) on selection. Lower ECDSA scores are better—compare harnesses at equal spend. Use [Troubleshooting](submission-recovery.md) before spending again after any failure.

<a id="6-optionally-publish-to-yukon"></a>
<a id="6-publish-to-yukon"></a>

## Optional Yukon publication

Package results appear in public run history. Only legacy runs issue Yukon receipts.

See [Artifacts and optional publication](artifact-sharing.md#optional-yukon-publication) to publish an existing verified receipt to Yukon without rerunning research.

## Check journey progress

Inspect a read-only workspace status card from the original workspace (or pass its original `--state` directory):

```bash
openrsi-space journey list
openrsi-space journey status --harness HARNESS_ID
openrsi-space journey status --local-run LOCAL_RUN_PATH --json
openrsi-space --state .openrsi journey status --evaluation EVALUATION_ID --json
```

`journey` never starts, retries or publishes a run. It groups up to 200 workspace records into harness cards by recorded harness identity and source bindings (cards display up to five runs; `--json` retains all run IDs and the rendered `card`). With multiple runs and no selector, `journey status` shows the station overview. Run lists use saved local records without querying every remote evaluation; selecting `--evaluation` refreshes that run live, and every view refreshes the shared rolling-24h account allowance when existing credentials are available (otherwise `unavailable`). Missing values are `unknown`, not zero, and saved local status does not prove a process is still running. Execution, final verification and `local_evidence_precheck` are independent observations (a passed precheck does not guarantee remote eligibility). Discuss pre-run choices directly with your agent, and follow ongoing remote runs with `remote wait` rather than polling.
