# Stock coding harnesses

The dashboard seeds **Codex Stock** (Codex 0.167.1) and **Claude Code Stock**
(Claude Code 2.1.331) in `<workspace>/harness/<id>/v1`. Select either in
**Create problem → Try a harness**, then choose model access, model, cost and time.
No Mac app or harness import is required. Existing folders are never replaced.

These use the original CLI binaries, a generic task prompt and a shared
OpenRSI adapter. There are no problem-specific solutions or research strategies.
The adapter omits Codex's `client_metadata` session telemetry, which is not
model input and is unsupported by the gateway.
Docker downloads the pinned, checksum-verified CLI on first build and caches it.
The running harness can reach only the Dungeness gateway. Provider credentials
stay in that separate gateway; the CLI receives a placeholder key.

The bootstrap copies `src/openrsi_space/integrations/dungeness/stock_adapter.py`
into each installed harness as `dungeness_client.py`, so each registered version
is self-contained and inspectable. Build the installed folder, not the template.
Codex's Apache license and Claude Code's upstream package notices are retained.

## Error handling

The adapter follows Dungeness's
[gateway recovery contract](https://github.com/Layr-Labs/dungeness/blob/main/docs/gateway-request-policy.md):

- A `stop` instruction wins over retry hints and stops further CLI model calls.
- Explicitly retryable rejections get bounded backoff, respecting `Retry-After`
  and the remaining run time.
- Undispatched output-reservation errors can reduce an explicit output allowance.
  Other correction requests are reported rather than replayed unchanged.
- Transport failures with unknown accounting are not automatically replayed.
- Responses are delivered only after protocol completion; partial tool calls
  are never passed to the CLI. Signed reasoning and conversation data are
  preserved without editing.
- Stop diagnostics are saved in `.openrsi/` without provider keys or request text.
  A nonzero CLI exit still leaves its saved candidate for trusted evaluation.

These local runs currently evaluate the saved candidate after the harness exits;
they do not offer interactive evaluation. The prompt reads this from the task
contract. Neither adapter starts a replacement run or submits results remotely.
