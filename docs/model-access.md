# Local model access reference

Start with [Local setup](local-setup-and-testing.md) and read only your selected provider section. Funded remote policy lives in [Funding and scoring](funding-and-scoring.md).

<a id="implemented-providers-and-hosted-permission"></a>

## Choose local model access

**Start with your existing model subscription.** ChatGPT/Codex and Claude Code
can use their authorized local logins; no personal OpenRouter key is needed.
Testing consumes the plan's allowance. API access is an optional alternative with
separate provider charges; do not switch to it without the solver's authorization.

| Local access | Provider | Setup |
| --- | --- | --- |
| ChatGPT subscription with Codex | `openai-chatgpt` | [Existing Codex login](#local-chatgpt-subscription-setup) |
| Claude subscription with Claude Code | `claude-subscription` | [Existing Claude login](#claude-subscription-access) |
| Optional, separately billed API access | `openrouter`, `openai`, `anthropic`, `google`, `xai` | Your authorized provider API key |

## Funded remote verification

Subscription local runs **can qualify** for the supported equivalent remote model.
Check `openrsi-space remote funding-policy` before testing; source, problem and
reasoning settings must also match. Local provider labels may differ from remote
labels. Not every locally supported model has an eligible remote equivalent.

`local run` checks the shared model registry, local reference pricing, and the
selected evaluator's public funding policy before building or reading credentials.
No Yukon login is required. An outdated client or server stops preparation with
an actionable message. `--local-only` skips this remote eligibility check for
independent experiments; it does not waive evidence checks at submission.

GPT models use the same exact version locally and remotely: for example,
`openai-chatgpt/gpt-5.6-terra` maps to `openrouter/openai/gpt-5.6-terra`.
The supported GPT catalog is 6.2 Astra/Sol, 6.1 Sol/Terra, 6 Astra/Sol/Luna,
and 5.6 Sol/Terra/Luna. Use Responses for coding tool calls. Subscription
availability depends on your account; a mapping does not grant model access.
Reasoning effort must match exactly. Explicit `none` is supported for 6.1 Terra,
6 Sol/Luna, and 5.6 Sol/Terra/Luna; it is distinct from leaving effort unspecified.
New reference prices include cache writes and the whole-request long-context
rate above 272,000 input tokens. Existing comparison prices are unchanged.

Fable versions are distinct: `claude-fable-5`, `claude-fable-5-1`, and
`claude-fable-5-2` on `claude-subscription` or `anthropic` correspond respectively
to `anthropic/claude-fable-5`, `anthropic/claude-fable-5.1`, and
`anthropic/claude-fable-5.2` on OpenRouter. Reasoning effort must match. Actual
access still depends on your provider account; the registry does not grant access.
The exact IDs follow [Anthropic's model documentation](https://platform.claude.com/docs/en/models/overview).

Sonnet 5.5 and Haiku 5.5 use `claude-sonnet-5-5` and `claude-haiku-5-5`
locally on `claude-subscription` or `anthropic`, mapped to
`anthropic/claude-sonnet-5.5` and `anthropic/claude-haiku-5.5` on OpenRouter.
Haiku's higher reference rates apply to the whole request when inclusive input
exceeds 100,000 tokens; exactly 100,000 still uses the base tier. Both include
separate five-minute and one-hour cache-write rates. Use Anthropic Messages for
duration-priced cache writes so the runtime receives the required usage buckets.
These entries require an updated client and evaluator registry; preparation checks
the evaluator's advertised mappings before local model usage.

### Claude on Bedrock

Use `--provider amazon-bedrock-claude --model us.anthropic.claude-opus-5-5`
with a Dungeness checkout that advertises `amazon-bedrock-claude`.
Pass a Bedrock API key or host-generated short-term token through
`--provider-token-env AWS_BEARER_TOKEN_BEDROCK`. The manager stages it privately
for the gateway. AWS credentials are local-only; remote verification uses the
funded OpenRouter route.

The route uses native Anthropic Messages, including streaming and tool history.
Opus 5/5.5, Sonnet/Haiku 5.5 and Fable 5/5.1/5.2 use the same reference catalog as
the other Claude routes. AWS determines account and regional availability.

Evidence matching derives Bedrock's documented regional profile prefixes from
the known Claude model IDs. For example, both `us.anthropic.claude-opus-5-5`
and `global.anthropic.claude-opus-5-5` identify `anthropic/claude-opus-5.5`.
Model versions and reasoning effort must still match. A custom model ARN or an
unknown endpoint cannot declare itself equivalent. These Claude aliases apply only
to `amazon-bedrock-claude`; the OpenAI-compatible `amazon-bedrock-runtime` route
keeps only its registered models, such as `us.openai.gpt-6-astra`.
This identity rule does not route network traffic. The Dungeness registry
separately pins the endpoint and protocol; the verifier advertises which aliases
it accepts. An older verifier remains unsupported until its policy is updated.

Eigen Labs supplies and pays for remote OpenRouter access. Submit with
`--platform-funded` and the exact supported remote model; do not upload a personal
API key or subscription login. Subscription credentials are used locally only—this
does not mean their local evidence is ineligible. See [funding and evidence rules](funding-and-scoring.md).

The pinned Dungeness runtime defines available providers. The unchanged harness
must support its assigned API protocol, endpoints and placeholder credentials on
both routes; selecting a model does not translate requests. Test that pairing
locally. A successful pricing quote alone does not establish compatibility.

Kimi Code, Moonshot and the former Grok/MiniMax subscription routes are retired.
Historical receipts and results remain readable; reading them does not permit a new run.

## Local ChatGPT subscription setup

Use a compatible Codex harness and the `openai-chatgpt` local provider. Run
`codex login status` to check the active authentication method without printing
the login file. If needed, run `codex login` and select ChatGPT sign-in.
For a headless machine, `codex login --device-auth` is the documented alternative.

OpenRSI reads a file-based Codex login. If your existing login is in an OS
keychain, and your local policy permits file storage, establish a file-based
login explicitly:

```sh
codex -c 'cli_auth_credentials_store="file"' login
```

Use the resulting local `auth.json` with `openrsi-space local run ...
--provider openai-chatgpt --codex-auth-file`. The default path is
`~/.codex/auth.json`; for another `CODEX_HOME`, pass its absolute auth-file path.
Do not print, commit or upload that file. If a managed policy prevents this
storage method, report that integration limitation; do not bypass the policy.
The official [Codex authentication guide](https://developers.openai.com/codex/auth)
describes login methods and credential storage. The
[local guide](local-setup-and-testing.md) covers setup and the budgeted run command.

## Claude subscription access

The `claude-subscription` route uses Anthropic Messages with a temporary bearer
access token. `anthropic` remains the API-key route. The real credential is mounted
only into the trusted gateway; the submitted harness receives a placeholder.

**The `claude-subscription` provider is local-only; its run records can qualify
for the advertised equivalent funded remote model.** For remote submission,
select `openrouter` and its mapped model ID with platform funding. Do not send
subscription credentials to the hosted service or quote a remote subscription
provider. Personal API-key submission is also currently disabled.

### Supply access

For a Claude-only local run, use your existing Claude login automatically as
described below. To explicitly override it or configure an ensemble, create a private JSON file outside the harness directory, with permissions 0600:

```json
{
  "claude-subscription": {
    "access_token": "YOUR_ACCESS_TOKEN",
    "expires_at": "ACTUAL_EXPIRY_AS_ISO_8601_WITH_TIMEZONE"
  }
}
```

Use an access token obtained through your own authorized Claude login and its
actual expiry. Do not supply a refresh token or copy an entire login file. OpenRSI
does not search for Claude credentials or refresh them on the server. Extra fields,
expired tokens and timestamps without a timezone are rejected. The gateway checks
expiry before every inference request, without falling back to an API key.

Select `claude-subscription` and the exact Claude model in the run configuration.
Pass the file using `--provider-access-file /absolute/private/access.json` to
`openrsi-space local run` only.
The client includes pinned local reference prices for every advertised evidence
equivalence, including `claude-opus-5-5`. Update the client if that entry is missing;
you do not need a custom `--pricing` file. The hosted evaluator does not issue
subscription credential quotes. Local subscription usage is measured in USD
equivalent, not cash charges; it can qualify for the corresponding funded model.

### Prepare access from a local Claude Code login

Run `claude auth login` and choose your Claude subscription, then select
`--provider claude-subscription` for the local run. When this is the only provider
and no credential option is supplied, the client imports the saved login itself.
It converts `claudeAiOauth.accessToken` and `expiresAt` into the gateway's temporary
access token and expiry. No helper script, persistent access map, refresh token
transfer, automatic login, or paid authentication probe is involved.

The login stays on your machine. Only temporary access enters the private local
gateway staging; it is cleaned up after execution, including failure. Credentials
are never included in harness source, retained run records or remote submissions.
`--prepare-only` does not read credentials. Missing or expired login fails before
runtime download/build and tells you to run `claude auth login` and retry.

The default login location is used unless `CLAUDE_CONFIG_DIR` selects another one.
The native credential store is used where applicable; `CLAUDE_KEYCHAIN_ITEM` can
select an existing custom entry. An unknown custom store is reported instead of
silently reading another account's login. Explicit `--provider-access-file` inputs
keep their existing behavior and take precedence; ensembles require that map.

A working Bedrock/SSO session is not a Claude subscription login. Follow the
[subscription setup sequence](local-setup-and-testing.md#claude-subscription-with-a-claude-code-harness)
when selecting or repairing access. Successful login parsing is not proof of
provider availability: confirm a response and settled usage in the authorized
local test.

### Pair the harness and route

The harness must use Anthropic Messages at the assigned gateway base URL and send
explicit local conversation/tool history. Read the URL from the task's model
configuration; do not hard-code an external provider URL. The route supports only
the existing bounded inference operations, not OAuth refresh or account APIs.

For a harness containing unmodified Claude Code, configure its `ANTHROPIC_BASE_URL`
from that assigned URL and use `CLAUDE_CODE_OAUTH_TOKEN=testbed` as its placeholder.
Set `CLAUDE_CODE_MAX_OUTPUT_TOKENS=64000` (the gateway default maximum is
65,536 per request). Oversized explicit limits are rejected before generation,
not silently reduced. Also set `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` so the CLI uses its supported
gateway-compatible request format. This disables experimental tool-search and
related beta schema features; it does not rewrite the client or loosen gateway
policy. Unset `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` in the child process so they do
not select another credential mechanism. Claude Code 2.1.311 passed a model-free request/stream check with this configuration.
Test your pinned version locally; account eligibility
and compatibility depend on your provider and pinned CLI version. The gateway
does not insert a Claude Code user-agent or rewrite prompts to impersonate a client.

Accounting uses the provider's reported input/output and cache usage, including
separate five-minute and one-hour cache writes where the quote prices them
differently. Missing duration counts prevent settlement; they do not become
zero-cost usage. The credit
cap is a normalized USD-equivalent reference budget, not a claim that the provider
charged cash or that a particular amount of subscription allowance remains.

### References

Checked 2026-10-27:

- [Anthropic: use the Agent SDK with your Claude plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).
- [Claude Code environment variables](https://code.claude.com/docs/en/env-vars).

The provider determines account eligibility, applicable limits and terms.

### Claude Code recipe and checked versions

Keep this configuration in the harness entrypoint so local and remote source is
unchanged. Read the assigned provider, request model and base URL from the task.
Set `ANTHROPIC_BASE_URL` to that base URL **without appending `/v1/messages`**;
Claude Code appends the Messages path. Use the assigned model with `--model`
and the selected effort with `--effort high` when high was authorized.

| Route | Placeholder inside harness | Model |
| --- | --- | --- |
| Local `claude-subscription` | `CLAUDE_CODE_OAUTH_TOKEN=testbed`; unset other Anthropic auth variables | `claude-opus-5-5` |
| Funded `openrouter` | `ANTHROPIC_AUTH_TOKEN=testbed`; unset `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` | `anthropic/claude-opus-5.5` |

Both routes use `CLAUDE_CODE_MAX_OUTPUT_TOKENS=64000` and
`CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1`. Never put real credentials in this
entrypoint. OpenRouter's gateway route supports `/v1/messages`, including
Anthropic version/beta headers; `api: openai-completions` is its default API
label, not an exclusive list of supported operations. Provider/model selection
does not translate a client's request format.

The 64,000-token output limit above is an example, not a required minimum.
The gateway reserves for the requested maximum plus a conservative input bound.
If it reports `model_reservation_exceeds_remaining_budget` with `retryable: false`,
waiting or repeating the identical request will not help. Reduce the context or
explicit output limit, preserving enough output for the selected reasoning mode,
or save progress and stop. A wrapper that starts fresh sessions should checkpoint
notes before failures and stop when another session cannot make useful progress.

| Claude Code | Evidence | Compatibility notes |
| --- | --- | --- |
| 2.1.311 | Previous model-free request/stream check | Explicit output cap required by bounded gateway policy |
| 2.1.312 | Solver-reported local call after workarounds | Not independently live-validated by the platform |
| 2.1.314 | Reported available by solver | Not platform-tested |

Pin the CLI in the Dockerfile. Do not recursively `chown` the workspace:
`POINT_ADD_SDK.md` and `src/point_add_sdk.rs` are trusted read-only mounts for
this scaffold. Prepare ownership only for writable directories before dropping
privileges. See [executable harnesses](executable-harness.md).

Prices checked against [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing)
and the [OpenRouter catalog](https://openrouter.ai/api/v1/models) on 2026-10-30:
Opus 5.5 reference rates per million tokens are input $4, output $20, cache read
$0.20, five-minute cache write $5 and one-hour cache write $8. Retained runs keep
their recorded schedule. See [Claude Code environment variables](https://code.claude.com/docs/en/env-vars).


## Google and Grok API access

These routes use separately billed API access, not Google or Grok subscription
allowances. ChatGPT and Claude subscriptions remain supported as above.

| Local route | Local model | Private input | Funded remote equivalent |
| --- | --- | --- | --- |
| `google` | `gemini-4-carbon`, `gemini-4-neon`, `gemini-4-argon`, `gemini-4-hydrogen` | Gemini API key | `openrouter/google/<same-model>` |
| `google-vertex` | The same Gemini models | Cloud access token, actual expiry and project ID | The same OpenRouter equivalents |
| `xai` | `grok-4.7` | xAI API key | `openrouter/x-ai/grok-4.7` |

Use your existing private key environment variable with `--provider-token-env NAME`
for `google` or `xai`. For Vertex, use a private `--provider-access-file` outside
harness source, containing `{"google-vertex": {"access_token": "...",
"expires_at": "<actual ISO 8601 expiry>", "project_id": "<your project>"}}`.
Supply only those three fields, never a refresh token or a whole login export.
The token must remain valid for the run; automatic refresh is not implemented.
These credentials are staged only for the local gateway, then removed.

For example, with your Gemini key already in your private shell environment:

```sh
openrsi-space local run ./my-harness --provider google --model gemini-4-carbon \
  --reasoning-effort high --budget 2 --provider-token-env GEMINI_API_KEY
```

The same harness source must support both assigned protocols: Google local runs
use `google-genai` and the native Google SDK; funded OpenRouter runs use the
assigned OpenAI-compatible protocol. Select from `DUNGENESS_TASK.models[].api`,
`base_url` and `request_model`; do not hardcode a provider URL or rewrite source
between local and remote runs. Grok local runs use Responses; the harness must
also support the assigned remote protocol. Keep native signed history intact
within each run. Dungeness does not translate Google calls to OpenRouter.

`local run` checks the selected server's published pairing before building or
spending. If the server has not yet adopted these routes, it stops with a clear
message. Update the client after the server rollout; use `--local-only` only for
an independent experiment. The local cap must cover the requested remote cap;
source, problem and reasoning settings still have to match.

Grok subscription and MiniMax routes are retired for new runs. Retained evidence,
prices and receipts remain readable; no credential or model fallback is applied.
