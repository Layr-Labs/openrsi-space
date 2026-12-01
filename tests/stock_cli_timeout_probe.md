# Packaged CLI timeout regression

`stock_cli_timeout_probe.py` runs real pinned CLIs against synthetic native
Responses/Messages endpoints. It reads the shipped `agent.py` configuration;
there are no model credentials or paid requests. Docker network access is disabled.

Prepare the stock harnesses through the manager, then build their generated
`harness/stock-codex/v2` and `harness/stock-claude-code/v2` directories into
`openrsi-stock-codex:test` and `openrsi-stock-claude-code:test` images. These
directories include the copied `dungeness_client.py` required by each Dockerfile.

From the checkout root, use a fresh output directory:

```sh
output=$(mktemp -d)
for cli in codex claude; do
  family=stock-codex
  if [ "$cli" = claude ]; then family=stock-claude-code; fi
  for case in baseline delayed-headers delayed-body short-client-timeout direct-short-idle gateway-stop partial-stream gateway-retry deadline; do
    docker run --rm --network none --read-only --cap-drop ALL \
      --security-opt no-new-privileges --tmpfs /tmp \
      -v "$PWD/tests/stock_cli_timeout_probe.py:/audit/probe.py:ro" \
      -v "$PWD/src/openrsi_space/integrations/dungeness/stock_adapter.py:/audit/stock_adapter.py:ro" \
      -v "$PWD/harness/$family/agent.py:/audit/agent.py:ro" \
      -v "$output:/output" --entrypoint python \
      "openrsi-$family:test" /audit/probe.py "$cli" --case "$case" || exit 1
  done
done
```

Each case writes a report, CLI log and adapter diagnostics. Assertions require one
generation, except the explicit settled/retryable gateway rejection, where only
the adapter retries. Slow-header and slow-body cases wait 70 seconds.
Short-timeout cases deliberately override one client timeout to one second; the
client may fail, but must not replay inference. Direct-stream tests bypass the
adapter to exercise Codex's stream-idle retry control. Deadline tests mirror
the run supervisor stopping the CLI and let the fixture finish recording the
already dispatched request.
