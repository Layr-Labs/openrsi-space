# Local model access reference

Start with [Local setup](local-setup-and-testing.md) and read only your selected provider section. Remote funding and local-evidence eligibility live in [Funding and scoring](funding-and-scoring.md); gateway protocol schemas live in the [Dungeness request policy](https://github.com/Layr-Labs/dungeness/blob/main/docs/gateway-request-policy.md).

<a id="implemented-providers-and-hosted-permission"></a>

## Choose local model access

**Start with your existing model subscription.** ChatGPT/Codex and Claude Code use their authorized local logins; no personal OpenRouter key is needed, and testing consumes your plan's allowance. Separately billed API or cloud routes are optional; do not switch to them without the solver's authorization.

| Local access | `provider` ID | Credential input |
| --- | --- | --- |
| ChatGPT subscription with Codex | `openai-chatgpt` | `--codex-auth-file` ([setup](#local-chatgpt-subscription-setup)) |
| OpenAI OAuth login for local problem packages | `openai-oauth` | `--openai-oauth LABEL` ([setup](#openai-oauth)) |
| Claude subscription with Claude Code | `claude-subscription` | Saved Claude login automatically, or `--provider-access-file` ([setup](#claude-subscription-access)) |
| Claude on AWS Bedrock (local-only) | `amazon-bedrock-claude` | `--provider-token-env AWS_BEARER_TOKEN_BEDROCK` ([setup](#claude-on-bedrock)) |
| OpenAI on AWS Bedrock (local-only) | `amazon-bedrock-runtime` | `--provider-token-env AWS_BEARER_TOKEN_BEDROCK` (`us.openai.gpt-6-astra` via Responses) |
| Vertex AI Cloud OAuth (local-only) | `google-vertex` | `--provider-access-file` with token, expiry and project ID ([setup](#google-and-grok-api-access)) |
| Separately billed API keys | `openrouter`, `openai`, `anthropic`, `google`, `xai` | `--provider-token-env NAME` (or `--provider-access-file` for ensembles) |

Local credentials are staged privately for the local Dungeness gateway (0600 files in a 0700 temporary directory) and deleted on exit; the harness container receives only the `testbed` placeholder. Subscription, Bedrock and Vertex credentials are local-only, and personal API-key remote submission is currently disabled—remote verification uses Eigen Labs' funded `openrouter` route (`--platform-funded`) without uploading personal keys or logins. Local `openrouter` runs use your own key and require `TESTBED_OPENROUTER_INFERENCE_ONLY=1` after disabling account-default plugins (see [Runtime reference](runtime-reference.md#reference-prices-for-declared-models)).

Kimi Code (`kimi-code`), Moonshot (`moonshot`), Grok subscription (`grok-subscription`) and MiniMax (`minimax-subscription`) are retired for new runs. Historical receipts, prices and evidence remain readable without credential or model fallback.

## Funded remote verification

Local runs on subscription, Bedrock, Vertex or direct API routes **can qualify** as evidence for their mapped `openrouter` model when advertised by `openrsi-space remote funding-policy` and matching all [evidence rules](funding-and-scoring.md#local-access-and-remote-eligibility). Not every locally supported model has an eligible remote equivalent, and registry mappings neither grant account entitlement nor translate wire protocols: the unchanged harness must support the assigned API protocol (`DUNGENESS_TASK.models[].api`, `base_url`, `request_model`) and placeholder auth on both local and remote routes.

Before building or reading credentials, `openrsi-space local run` checks the shared model registry, pinned reference pricing and the evaluator's public `/public/funding-policy` without requiring a Yukon login. An outdated client or unrolled-out server route stops preparation with an actionable message; `--local-only` skips this remote preflight for independent local experiments (it does not waive submission checks), and `--prepare-only` builds and prepares without reading credentials or making model calls.

| Family | Local `provider` / model IDs | Funded `openrouter` equivalent | Protocol & reference-pricing notes |
| --- | --- | --- | --- |
| GPT 5.6–6.2 | `openai-chatgpt` or `openai`: `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6.1-sol`, `gpt-6.1-terra`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`; `amazon-bedrock-runtime`: `us.openai.gpt-6-astra` | `openai/<exact-gpt-id>` (e.g. `openai/gpt-5.6-terra`) | Use Responses for coding tool calls. Reasoning effort must match; explicit `none` is distinct from unspecified and is supported only for `gpt-6.1-terra`, `gpt-6-sol`, `gpt-6-luna`, and `gpt-5.6-sol`/`terra`/`luna`. New reference rates include cache writes and a whole-request long-context tier strictly above 272,000 inclusive input tokens; historical entries (`gpt-5.6-sol`) keep their original comparison schedule. |
| Claude Opus 5 / 5.5 | `claude-subscription` or `anthropic`: `claude-opus-5`, `claude-opus-5-5` (plus [Bedrock profiles](#claude-on-bedrock)) | `anthropic/claude-opus-5`, `anthropic/claude-opus-5.5` | Reasoning effort must match. Opus 5.5 reference rates per MTok (checked against [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) and the [OpenRouter catalog](https://openrouter.ai/api/v1/models), 2026-10-30): input $4, output $20, cache read $0.20, 5m cache write $5, 1h cache write $8. |
| Claude Sonnet / Haiku 5.5 | `claude-subscription` or `anthropic`: `claude-sonnet-5-5`, `claude-haiku-5-5` (plus Bedrock profiles) | `anthropic/claude-sonnet-5.5`, `anthropic/claude-haiku-5.5` | Both include separate 5m and 1h cache-write rates; use Anthropic Messages for duration-priced cache writes so required duration buckets are reported. Haiku 5.5 applies its higher tier to the whole request strictly above 100,000 inclusive input tokens (exactly 100,000 uses base rates). Requires an updated client and evaluator registry. |
| Claude Fable 5 / 5.1 / 5.2 | `claude-subscription` or `anthropic`: `claude-fable-5`, `claude-fable-5-1`, `claude-fable-5-2` (plus Bedrock profiles) | `anthropic/claude-fable-5`, `anthropic/claude-fable-5.1`, `anthropic/claude-fable-5.2` | Distinct versions following [Anthropic model IDs](https://platform.claude.com/docs/en/models/overview); reasoning effort must match. |
| Gemini 4 & Grok 4.7 | `google` / `google-vertex`: `gemini-4-carbon`, `gemini-4-neon`, `gemini-4-argon`, `gemini-4-hydrogen`; `xai`: `grok-4.7` | `google/<same-model>`, `x-ai/grok-4.7` | Separately billed API routes; see [Google and Grok API access](#google-and-grok-api-access). |

### Claude on Bedrock

Use `--provider amazon-bedrock-claude --model us.anthropic.claude-opus-5-5` with a Dungeness runtime that advertises `amazon-bedrock-claude`. Pass a Bedrock API key or host-generated short-term token via `--provider-token-env AWS_BEARER_TOKEN_BEDROCK` (or `--provider-access-file` for ensembles). AWS credentials stay local-only; remote verification uses funded `openrouter`.

The route speaks native Anthropic Messages (including streaming and tool history) and shares the pinned Claude reference catalog for Opus 5/5.5, Sonnet/Haiku 5.5 and Fable 5/5.1/5.2; AWS governs account and regional availability. Evidence matching derives Bedrock's documented profile prefixes (`""`, `global.`, `us.`, `eu.`, `jp.`, `au.`) from known Claude 5+ IDs—for example, `anthropic.claude-opus-5-5`, `us.anthropic.claude-opus-5-5` and `global.anthropic.claude-opus-5-5` all map to `anthropic/claude-opus-5.5` with matching version and reasoning effort. Custom model ARNs and unknown endpoints cannot declare equivalence. These Claude aliases apply only to `amazon-bedrock-claude`; the OpenAI-compatible `amazon-bedrock-runtime` route keeps only its explicitly registered models (`us.openai.gpt-6-astra`). Identity derivation does not route network traffic: Dungeness pins the endpoint and protocol, and an older verifier remains unsupported until its advertised policy includes these aliases.

## OpenAI OAuth

This local route runs one Responses harness on GPT‑6.2 Sol using an OpenAI OAuth account login. It requires a local problem package and a Dungeness checkout that declares the `openai-oauth-v1` capability. Pass that checkout explicitly with `--dungeness`.

```sh
openrsi-space local login-openai --account personal
openrsi-space local run ./my-harness --problem-dir ./my-problem \
  --dungeness ./dungeness --provider openai-oauth --model gpt-6.2-sol \
  --openai-oauth personal --budget 1
```

Use a distinct label for each OpenAI account or workspace. Sign-in requires a local browser. To reconnect an account, run the login command again with its existing label. OpenRSI stores account registrations under `~/.config/openrsi-space/openai-oauth/` with owner-only permissions and refreshes the selected account before a run when needed. The gateway receives only a short-lived bearer token and its expiry. Disconnect the app and review account limits in [OpenAI account usage settings](https://chatgpt.com/settings/usage). See the [OpenAI sign-in guide](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).

If Colima cannot mount the gateway credential file, set `TMPDIR` to an owner-only directory under a host path shared with the VM. Keep it outside the harness, problem package, and run output.

Use the assigned Responses URL, model, and the per-run `OPENAI_API_KEY` injected by Dungeness; the gateway enforces one model request per run, one at a time. Send text messages with `stream: true` and `store: false`. Tools and stored conversations are excluded. Use `--prepare-only` to validate the package without reading a login or calling a model. These runs stay local and are ineligible as evidence for funded verification. The normalized credit limit uses reference prices. Calls use your OpenAI account plan allowance, and an in-flight response can exceed the credit limit. To remove local credentials, delete `~/.config/openrsi-space/openai-oauth/account-<LABEL>.json` (disconnecting the app in OpenAI account settings revokes server-side access). To repair file permissions, set `0700` on `~/.config/openrsi-space/openai-oauth/` and `0600` on each account file.

## Local ChatGPT subscription setup

Use a Responses-compatible Codex harness with `--provider openai-chatgpt`. Check sign-in without printing secrets via `codex login status`, or sign in via `codex login` (`codex login --device-auth` on headless hosts; see the [Codex authentication guide](https://developers.openai.com/codex/auth)).

OpenRSI requires a file-based `auth.json` (`auth_mode: "chatgpt"` with `tokens.access_token`, `tokens.id_token`, `tokens.account_id` and `last_refresh`). If your login lives only in an OS keychain and local policy permits file storage, run:

```sh
codex -c 'cli_auth_credentials_store="file"' login
```

Pass `--codex-auth-file` to `openrsi-space local run` (defaults to `~/.codex/auth.json`; pass an explicit absolute path outside the harness directory for a custom `CODEX_HOME`). Never print, commit or upload `auth.json`, and do not bypass managed storage restrictions. See [Local setup](local-setup-and-testing.md#chatgpt-subscription-with-a-codex-harness) for the full run workflow.

## Claude subscription access

`claude-subscription` uses Anthropic Messages (`https://api.anthropic.com/v1`) with a temporary bearer access token and future expiry; `anthropic` remains the API-key route. Pinned reference prices cover every advertised Claude model (including `claude-opus-5-5`), so no custom `--pricing` file is needed; the hosted verifier never issues subscription credential quotes. Subscription credits measure normalized USD equivalent, not cash billing or remaining plan quota.

### Prepare access from a local Claude Code login

Run `claude auth login`, choose your Claude subscription (a Bedrock/SSO or Console API session is not a subscription login; see [subscription setup](local-setup-and-testing.md#claude-subscription-with-a-claude-code-harness)), and run `openrsi-space local run` with `--provider claude-subscription`. For a single-provider run with no credential flag, the client imports `claudeAiOauth.accessToken` and `expiresAt` automatically without helper scripts, refresh-token copies, automatic re-login or paid probes. Missing or expired logins fail before runtime download or image build.

`CLAUDE_CONFIG_DIR` selects a non-default login directory (default `~/.claude`). On macOS, the native Keychain item (`Claude Code-credentials`) is used unless `CLAUDE_CONFIG_DIR` is set, in which case `CLAUDE_KEYCHAIN_ITEM` or a file fallback is required so another account's default entry is never read silently. Confirm an actual model response and settled gateway usage in your authorized local test; login parsing alone does not prove provider entitlement.

### Explicit access map override and ensembles

To override the saved login or supply multiple providers for an ensemble, create a `0600` JSON file outside the harness directory and pass `--provider-access-file /absolute/private/access.json` to `openrsi-space local run`:

```json
{
  "claude-subscription": {
    "access_token": "YOUR_ACCESS_TOKEN",
    "expires_at": "ACTUAL_EXPIRY_AS_ISO_8601_WITH_TIMEZONE"
  }
}
```

Include only `access_token` and the real future ISO-8601 `expires_at` with timezone—never a refresh token or full login file. Extra fields, shell/env metacharacters, missing timezones or expired timestamps are rejected, and the gateway checks expiry before every request without API-key fallback.

### Claude Code harness recipe and checked versions

Configure the harness entrypoint from the assigned task (`OPENRSI_TASK` / `DUNGENESS_TASK`) so the exact same source runs locally and on funded `openrouter`. Set `ANTHROPIC_BASE_URL` to the assigned `base_url` **without appending `/v1/messages`** (Claude Code appends it), pass `--model` with the assigned request model, and pass `--effort high` when high effort is authorized. The route supports bounded inference only (no OAuth refresh or account APIs), and the gateway never spoofs a Claude Code user-agent or rewrites prompts.

| Route | Placeholder auth inside harness | Example request model |
| --- | --- | --- |
| Local `claude-subscription` | `CLAUDE_CODE_OAUTH_TOKEN=testbed`; unset `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` | `claude-opus-5-5` |
| Funded `openrouter` | `ANTHROPIC_AUTH_TOKEN=testbed`; unset `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` | `anthropic/claude-opus-5.5` |

On both routes, set `CLAUDE_CODE_MAX_OUTPUT_TOKENS=64000` (example within the gateway's 65,536-token default per-request output ceiling when `bounded_requests: true`; oversized explicit limits are rejected before generation, not truncated) and `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` (disables experimental tool-search/beta schemas so requests match gateway policy). OpenRouter's gateway route supports `/v1/messages` with Anthropic version/beta headers even though its default `api` label is `openai-completions`. Missing cache-duration counts on duration-priced models prevent settlement rather than settling at zero cost.

Live dollar admission uses actual settled spending (`actual-spend-admission-v1`), while runs with an explicit token ceiling hold conservative in-flight token bounds (`model_token_reservation_rejected`) and older `bounded-model-admission-v1` gateways hold conservative input + output dollar reservations (`model_reservation_exceeds_remaining_budget`). If a pre-dispatch rejection reports `retryable: false`, repeating the identical request will not help: reduce context or the explicit output limit (keeping headroom for reasoning), or checkpoint notes and stop.

| Claude Code | Evidence | Compatibility notes |
| --- | --- | --- |
| 2.1.311 | Platform model-free request/stream check | Explicit output cap required under bounded gateway policy |
| 2.1.312 | Solver-reported local call after workarounds | Not independently live-validated by the platform |
| 2.1.314 | Solver-reported available | Not platform-tested |

Pin the CLI version in your Dockerfile and prepare ownership only for writable directories—never recursively `chown` read-only scaffold mounts (`POINT_ADD_SDK.md`, `src/point_add_sdk.rs`; see [Build a harness](executable-harness.md#workspace-filesystem-contract)). References (checked 2026-10-27): [Anthropic Agent SDK with Claude plans](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan) and [Claude Code environment variables](https://code.claude.com/docs/en/env-vars).

## Google and Grok API access

Google and Grok routes use separately billed API access; Google and Grok consumer subscriptions are not supported.

| Local route | Local models | Private input | Funded remote equivalent |
| --- | --- | --- | --- |
| `google` | `gemini-4-carbon`, `gemini-4-neon`, `gemini-4-argon`, `gemini-4-hydrogen` | `--provider-token-env GEMINI_API_KEY` | `openrouter/google/<same-model>` |
| `google-vertex` | Same Gemini 4 models | `0600` `--provider-access-file` outside source: `{"google-vertex": {"access_token": "...", "expires_at": "<ISO 8601 with tz>", "project_id": "<project-id-or-number>"}}` (exact 3 fields, no refresh token; must stay valid for the run) | `openrouter/google/<same-model>` |
| `xai` | `grok-4.7` | `--provider-token-env XAI_API_KEY` | `openrouter/x-ai/grok-4.7` |

```sh
openrsi-space local run ./my-harness --provider google --model gemini-4-carbon \
  --reasoning-effort high --budget 2 --provider-token-env GEMINI_API_KEY
```

Keep one unchanged harness that switches on `DUNGENESS_TASK.models[].api`, `base_url` and `request_model`: local `google` / `google-vertex` runs use `google-genai` (native Google `generateContent` / `streamGenerateContent`), local `xai` runs use `openai-responses`, and funded `openrouter` runs use the assigned OpenAI-compatible protocol (`openai-completions` / Responses). Preserve native signed thought/tool history within each run; Dungeness does not translate Google requests to OpenRouter.
