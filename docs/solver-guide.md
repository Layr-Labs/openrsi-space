# Run locally and verify the proof

The dev route uses **`openrsi-space mac`**. It runs your research
harness in a measured Linux VM and submits proof of that execution to OpenRSI.
The server checks the proof; it does not rerun the research agent.

Prefer your existing model subscription. Separately billed API access is optional.
New platform-funded remote reruns are disabled on dev. If your Mac is unsupported,
resolve the setup blocker before execution. Historical remote runs remain
inspectable using the [archived guide](old/solver-guide.md). Production is unchanged.

## Name the harness and each run

Choose a reusable harness name and a descriptive name for each attempt before
execution. With a current client and configured Enchantment host, add
`--harness-name 'Stock Codex Research' --run-name 'ECDSA $2 Memory Profile'`
to `openrsi-space mac run`, alongside the approved problem/model/budget options.
For `--request`, put `harness_name` and `run_name` in the JSON instead; do not mix
request-file settings with CLI flags.

Names are optional for older clients, but recommended for new runs. They are
public user-written labels: 1–120 characters, no surrounding whitespace or
control characters, and no credentials. They do not change the harness digest,
execution inputs, attestation or score. Check `openrsi-space mac show RUN_ID`
for saved names and Submission history after proof acceptance. A chat label or
folder name alone does not name the platform record. If the host or server
cannot save names, stop before execution and update the supported components;
do not silently discard them or repeat research to rename an existing result.

## 1. Choose an idea and check your setup

Work with your coding agent on a harness: prompts, tools and a research loop that
can tackle the selected problems without human intervention.
You can bring an idea, an agent repository, or a paper/blog about research agents.
Follow the selected problem version's published rules. Problem-specific harnesses
are allowed when those rules permit them. ECDSA Fail requires a general-purpose
research harness without bundled problem-specific strategies, papers or
precomputed solutions.

The current Mac development build requires Apple Silicon and the dsmack-supported
macOS 27 runtime, plus configured signed runner/VM assets. It uses a host Python
environment and Docker. Download the approved prebuilt assets and follow the
[release installation instructions](https://github.com/Layr-Labs/enchantment/releases).
The Enchantment Swift CLI/UI, Xcode and company signing keys are not required.
Reuse approved assets; rebuilding changes identities
and may require operator approval. Do not download arbitrary VM images or disable
signature verification to get past setup.

Install the client from its checkout and select an Enchantment checkout that
provides `runner/host.py`:

```sh
uv tool install --from '.[mac]' openrsi-space
openrsi-space mac configure --enchantment /absolute/enchantment \
  --assets /absolute/vm --problem-source /absolute/source.json
```

On a new Mac, enroll the pre-signed runner and configure its local paths:

```sh
openrsi-space mac enroll --app /Applications/OpenRSICoreDev.app \
  --out /absolute/private/new-enrollment
```

On an already enrolled Mac, use `mac use-runner --app /Applications/OpenRSICoreDev.app
--enrollment /absolute/private/existing-enrollment` instead. OpenRSI Core 1.0.2
includes its signed networking helper; configuration uses it without a separate
download. Older releases still fetch the pinned gvproxy helper. Keep one consistent `--state /absolute/state` before
`mac` on every command if using a nondefault state directory.

Yukon login is unnecessary for discussion or public package discovery. Before a
verified run, use a **Yukon dev** account credential in a private token file, outside
the harness. The dev verifier is `https://3.21.93.126`; production keys/endpoints
are not interchangeable. Never share a key publicly, log it or put it in a prompt.
The [verification guide](https://github.com/Layr-Labs/enchantment/blob/main/docs/verification.md#openrsi-dev-service)
describes the existing token-file handoff. No new OpenRSI login is needed.

## 2. Select the signed problem and prepare a harness

The configured publisher source is
`https://3.21.93.126/problem-packages/source.json`. Its catalog and archives are
public HTTPS downloads. Use the approved publisher trust configuration supplied
with the release; fetching a key from a URL alone does not establish trust.

Use the configured client:

```sh
openrsi-space mac sync
openrsi-space mac problems
openrsi-space mac pull ecdsa.fail --release v3
```

`ecdsa.fail/v3` provides interactive research evaluation with the matching VM.
Follow the current catalog and operator-approved profile when a later release becomes available.
Do not silently substitute a release or edit a downloaded manifest.

Follow the [Enchantment harness contract](https://github.com/Layr-Labs/enchantment/blob/main/docs/harnesses.md).
The harness directory contains `harness.json` and a Dockerfile; it is not the
repository root. Reuse general-purpose dependencies, keep credentials and local
records outside it, and read the assigned problem contract. The old Dungeness
command-harness interface is not automatically interchangeable with this one.
Use only evaluation tools advertised by the assigned task. Interactive evaluation
requires a research-enabled package and runtime; do not assume older packages or
harnesses support it.

## 3. Confirm verification and budget before execution

The current dev verifier approves an **exact input profile per task**, including
problem hash, runtime, model/reasoning, token/cost/time limits and approved signed
runner/image. Changing a limit or model needs operator coordination; a smaller
number is not automatically eligible. Report a mismatch before spending.

Enable verification by selecting the dev endpoint and private token file before
starting. Use `mac run` flags or a request JSON prepared
from the current [run contract](https://github.com/Layr-Labs/enchantment/blob/main/docs/host-api.md)
and [model recipe](https://github.com/Layr-Labs/enchantment/blob/main/tools/codex-harness/README.md).
Set the selected catalog `snapshot`, harness path, explicit model and
approved limits, and private credential-file path. Include:

```json
{
  "attestation": {
    "endpoint": "https://3.21.93.126",
    "token_file": "/absolute/private/yukon-dev-token"
  }
}
```

This is a **fragment**, not a complete run request. Use file references rather
than embedding secrets. Selecting a credential file alone does not select its
provider/model. Do not run the stock smoke script expecting proof acceptance:
that script is a separate local test and does not enable verification.

Confirm the human's limits and model access. Then start the prepared request:

```sh
openrsi-space mac run --request /absolute/run-request.json
```

This command can consume model quota. The host obtains and checks a server challenge
before launching the measured execution. A local-only run cannot later acquire
that challenge retroactively. The remote-rerun $20 allowance and local-cap matching
rule do not apply: this path uses your own local model access, without a second
platform-funded research run. Do not start a fallback paid run automatically.

For a separately authorized local smoke test, use `--offline`; the offline
harness must already have its dependencies available in the VM. For example:

```sh
openrsi-space mac run /absolute/offline-harness --problem ecdsa.fail --release v3 \
  --offline --vcpus 1 --memory-mib 8192 --max-tokens 10000 --budget 1 --max-seconds 120
```

For subscription execution, `--codex-auth-file /absolute/private/auth.json` selects
ChatGPT access. `--credentials-file` supplies an explicit API credential map.
Use `--model`, `--provider`, `--reasoning-effort`, `--max-tokens`, `--budget` and
`--max-seconds` to match the approved profile. Add both `--verifier-url` and
`--verifier-token-file` to request remote verification. A request JSON and direct
run flags cannot be mixed. The offline example above is local-only.

## 4. Inspect the result and discuss the next experiment

```sh
openrsi-space mac runs
openrsi-space mac show RUN_ID
```

For an active run, `openrsi-space mac cancel RUN_ID` requests cancellation; inspect the
saved status before assuming shutdown. A stopped monitor is not proof of cancellation.

Check execution, evaluation validity/score, recorded model usage and verification
acceptance separately. `official: true` means this configured verifier accepted the
proof; it does not yet create an OpenRSI dashboard or Yukon publication. Preserve
reports, proof and acceptance files. Review what worked with your coding agent
before authorizing another attempt.

The existing `openrsi-space journey` station/cards track the remote-rerun workflow,
not these Mac runs. Your coding agent can display a short phase card using the
host's records. See [states and recovery](submission-states.md) for unconfirmed
proof delivery or failures; a new research run is not the default recovery action.
