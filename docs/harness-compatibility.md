# Pair the harness with its model access

Choosing `--provider` and `--model` selects routing, credentials, and reference
pricing—it does not translate the wire requests emitted by your agent framework. Pair
your framework version, API adapter, provider protocol, exact model ID, and credential
route before running paid inference. A working login or price quote alone does not prove
your harness can run.

## Compatibility and readiness workflow

1. **Audit every model client:** Inspect the main loop and all auxiliary clients (title
   generation, summarization, compaction, subagents) to confirm which protocol each
   speaks (`openai-responses`, `openai-completions`, `anthropic-messages`, or
   `google-genai`). Check `dungeness providers` in the selected runtime,
   [local model access and funded eligibility](model-access.md#funded-remote-verification),
   and `openrsi-space remote funding-policy` so your local route matches the target
   funded model (or an advertised local equivalent) with identical reasoning settings.
   Solvers cannot supply custom upstream URLs or provider profiles.
2. **Bind strictly to assigned gateway routes:** Read endpoints, protocol labels
   (`models[].api`), and request model names from `OPENRSI_TASK` / `DUNGENESS_TASK` so
   the exact same harness runs locally and on funded `openrouter`. Package any required
   request/response adapter inside the harness, and disable provider-hosted tools (web
   search, hosted shell, MCP, file search) and unmetered fallback clients.
3. **Keep credentials outside the harness:** Local runs stage personal logins or keys
   privately on your machine; funded remote runs use `--platform-funded` with no
   personal model credentials, and the container always authenticates to the gateway
   with the `testbed` placeholder. See
   [evidence and funding eligibility](funding-and-scoring.md#local-access-and-remote-eligibility).
4. **Verify offline against a strict mock, then run locally:** Run
   `openrsi-space harness smoke` for packaging, then exercise main and helper
   requests—including tool definitions, named `tool_choice`, tool results, streaming
   completion barriers, usage reporting, and gateway error recovery—against a strict
   schema validator (`tools/validate-model-request.py` or `validate_generation` in
   Dungeness) that rejects unknown fields. Finally, complete an authorized
   [local Dungeness run](local-setup-and-testing.md) with a recorded budget cap covering
   your target remote cap; `harness smoke` or mock tests alone neither test live
   provider behavior nor satisfy the local-evidence requirement.
5. **Report readiness accurately:** Record the tested framework version,
   provider/model/access route, exercised API operations, and any untested boundary.
   Live compatibility runs consume model allowance and require explicit user
   authorization for a finite budget (reusing prior authorization when already granted);
   never claim a verified research run from a build or mock test alone.

<a id="example-helper-requests-using-a-different-api"></a>

## Protocol adaptation and gateway recovery checks

- **Auxiliary-client protocol mismatches:** Main and helper clients must match the
  route's schema. For example, OpenAI Responses places `name`, `description`, and
  `parameters` alongside `type` and uses flat function selection, whereas Chat
  Completions nests them under `function`
  (`tool_choice: {"type": "function", "function": {"name": "..."}}`). If an auxiliary
  title or compaction helper emits the wrong envelope, adapt both requests and responses
  or route it to a declared compatible operation.
- **Gateway limits and unsupported probes:** OpenRSI enables `bounded_requests: true`
  (65,536-token per-request output ceiling; set `CLAUDE_CODE_MAX_OUTPUT_TOKENS=64000`
  and `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` for Claude Code). Anthropic
  `messages/count_tokens` probes are rejected before admission with
  `model_operation_unsupported` (`run_action: continue`, `upstream_request_sent: false`)
  without consuming request slots or blocking inference—your wrapper must continue
  cleanly when token counting is rejected.
- **Wrapper-level error recovery:** Disable blind SDK transport/stream retries so a
  single wrapper layer interprets structured gateway fields (`run_action`, `retryable`,
  `code`, `action`) per the
  [wrapper recovery table](executable-harness.md#handle-errors-without-losing-progress)
  and
  [Dungeness error handling](https://github.com/Layr-Labs/dungeness/blob/main/docs/error-handling.md).
  Only route-contract pre-generation rejections settle at zero tokens; missing usage,
  interrupted streams without final usage, and ambiguous provider errors leave
  accounting unsettled and block further admissions (see
  [parallel accounting](runtime-reference.md#parallel-accounting-and-evaluation)). Never
  fabricate usage receipts or strip signed/encrypted reasoning history to work around a
  rejection.
- **Credential-filename packaging guard:** Before reading file contents, harness
  packaging rejects common credential filenames and directories (including `.aws`,
  `.ssh`, `.codex`, `.claude`, `.azure`, `.kube`, `.netrc`, `.git-credentials`,
  `.npmrc`, `.pypirc`, `auth.json`, `credentials.json`,
  `application_default_credentials.json`, `token.txt`, `tokens.json`, `id_rsa`, and
  `id_ed25519`). Keep logins outside the harness source directory and pass them via CLI
  credential flags; the hosted verifier also screens file contents independently.
