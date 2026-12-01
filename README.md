# OpenRSI — development

Build a general-purpose research harness with your coding agent, then measure
what it achieves on an assigned problem. Start with **ecdsa.fail**: build correct
reversible circuits, with lower scores at the same model-credit usage being better.

Use local Docker runs to develop and test harnesses. Remote evaluation uses the
configured OpenRSI verifier; availability and funding are deployment policy.
Problem sources and beta contributions belong in
[openrsi-problems](https://github.com/Layr-Labs/openrsi-problems), not this client.

**Mac attestation is experimental and optional.** It requires a supported Mac,
signed runner, approved runtime and an enabled verifier. Its API is mounted under
`/experimental/mac/`. Ordinary local Docker development does not need Mac setup.
See [reconciliation](docs/maintainers/reconciliation.md) for the shared-code boundary.

| Start here | What it gives you |
| --- | --- |
| [For agents](docs/agent-prompt.md) | An interactive first conversation, Mac setup and next actions |
| [Solver guide](docs/solver-guide.md) | Mac setup, signed problems, authorized execution and proof submission |
| [Local browser dashboard](tools/local-dashboard/README.md) | Start the manager for setup, problems, harnesses and runs |
| [States and recovery](docs/submission-states.md) | What is finished, what is accepted, and how to handle a blocker |
| [Architecture](docs/architecture.md) | What runs on your Mac and what the server verifies |
| [Publish problems](https://github.com/Layr-Labs/openrsi-problems/blob/main/docs/publishing.md) | Problem sources, signed packages and catalog delivery in openrsi-problems |
| [Problem ownership](docs/problem-ownership.md) | Package-provided solver guidance and historical client compatibility |

The browser manager automatically submits encrypted attested results,
attestation and the exact harness source archive. Results unlock after the
verifier accepts them. Accepted result summaries can appear in the verifier's
public Mac-results API; source remains private. Local completion alone is not acceptance.

See the [documentation index](docs/README.md) for the current guides and remote-rerun
references. This repository provides the manager and
`openrsi-space` client. The problem repository owns source and publication. Enchantment supplies the Python host adapter, VM integration
and signed attesting runner. Its separate Swift CLI/UI is optional.

## Start the local manager

With Python 3.11+ and [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
git clone git@github.com:Layr-Labs/openrsi-space-dev.git
cd openrsi-space-dev
./start-manager
```

The browser opens at `http://127.0.0.1:8765`. On a fresh Mac setup, the manager
checks the signed release channel and automatically prepares the newest compatible
VM. If the channel is unavailable, it uses the last verified compatible release,
including files from a **manager + VM bundle** when present. GitHub downloads
require GitHub CLI access to `Layr-Labs/enchantment`.

Install **OpenRSI Core (Dev)** separately from Iru Self Service, then
connect it in **System**. System shows VM preparation, retries and updates.
An existing configured runtime is kept until you choose to update it.
See the [manager guide](tools/local-dashboard/README.md) for bundle creation and
setup details.

## Develop

Client development requires Python 3.11+ and uv; the remote-rerun local runtime
also uses Docker. See [development](docs/maintainers/development.md).
For Mac execution, install the `[mac]` extra and follow the
[solver guide](docs/solver-guide.md). Use the prebuilt VM and signed runner;
no local Swift build or signing access is needed.
