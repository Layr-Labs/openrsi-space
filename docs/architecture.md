# OpenRSI architecture

OpenRSI evaluates autonomous research harnesses on assigned problems. Solvers
build and control their own harness, test locally using their authorized model
access, and submit for a fresh, platform-funded remote run whose verified
results are compared by progress per model credit used.

This page is the system and package map. Detailed schemas, setup recipes,
scoring policies, and recovery steps live in the linked documents.

## End-to-end flow

```mermaid
flowchart LR
    Agent["Solver / Coding Agent"]
    CLI["openrsi-space CLI"]
    LocalD["Managed Local Dungeness"]
    Verifier["openrsi-space-verifier\n(admission, screening, isolated run, clean verifier)"]
    Dashboard["OpenRSI Dashboard\n(automatic result)"]
    Yukon["Yukon\n(identity & optional receipt)"]

    Agent -->|"harness source + local creds"| CLI
    CLI -->|"local run"| LocalD
    LocalD -->|"local evidence bundle"| CLI
    CLI -->|"public source ZIP + private local evidence"| Verifier
    Yukon -.->|"auth session (POST /auth/yukon)"| Verifier
    Verifier -->|"accepted verified result"| Dashboard
    Verifier -.->|"optional receipt publication"| Yukon
```

Local tests establish mechanics and produce a private local-evidence bundle
whose recorded `local_budget_cap_usd` must cover the requested remote spending
cap (actual local spending may be lower). Remote submission uploads the public
harness source archive and private local evidence to the verifier, which screens
inputs, runs a fresh isolated Dungeness execution using Eigen Labs' funded
OpenRouter access, independently verifies the candidate, and publishes accepted
results to the dashboard automatically. Publishing a receipt to Yukon is
optional and retrieves the retained result without repeating research.

## Components and boundaries

| Component | Responsibility | Reference |
| --- | --- | --- |
| Solver's coding agent | Builds and tests the harness locally; reports readiness and diagnoses failures. | [For agents](agent-prompt.md), [Local setup](local-setup-and-testing.md) |
| Submitted harness | Runs autonomously inside Dungeness (`dungeness-command-v1`) from the supplied scaffold using assigned resources and gateway routes. | [Build a harness](executable-harness.md), [Harness compatibility](harness-compatibility.md) |
| OpenRSI CLI | Manages the pinned local Dungeness runtime, packages source and local evidence, submits runs, and monitors progress. | [Quickstart](solver-guide.md), [Harness configuration](runtime-reference.md) |
| Dungeness | Executes the harness in isolated containers, mediates native model access and stateless evaluation, and records canonical usage/events. | [Runtime compatibility](client-runtime-versions.md) |
| Verifier | Authenticates via Yukon, screens source and local evidence, manages isolated remote runs, verifies results, and issues receipts. | [Remote API](maintainers/remote-api.md), [Submission states](submission-states.md) |
| Yukon | Provides account identity, hosts the dashboard UI, and optionally records a published receipt (`submission/verification.json`). | [Artifacts and publication](artifact-sharing.md) |

## Repositories

| Repository | Contents |
| --- | --- |
| `openrsi-space` | Solver CLI, shared contracts, challenge preparation, Dungeness/Yukon integrations, and solver docs. |
| `dungeness` | Containerized execution, gateway mediation, usage accounting, and clean verification runtime. |
| `openrsi-problems` | Canonical problem statements, resources, scaffolds, and evaluators (pinned by [`src/openrsi_space/problem-sources.json`](../src/openrsi_space/problem-sources.json)). |
| `openrsi-space-verifier` | Private hosted verification service, admission screening, and operator tools. |
| `yukon` | Account identity, receipt publication, and web UI. |

Use the current standalone `openrsi-space` client while keeping any Yukon
receipt-checking checkout pinned. Updating the client does not deploy the hosted
verifier service; see [runtime compatibility](client-runtime-versions.md).

## Package ownership and dependency direction

Inside `src/openrsi_space/`, shared contracts form a pure leaf layer with no
client, CLI, execution, `subprocess`, or `urllib.request` imports (enforced by
`tests/test_module_boundaries.py`), allowing `openrsi-space-verifier` to import
contracts directly without pulling in client or local-execution machinery:

```mermaid
flowchart TD
    CLI["cli/ (argument parsing & command dispatch)"]
    Layers["client/ · harnesses/ · challenge/ · integrations/{dungeness,yukon}/"]
    Runtime["runtime/ (container entrypoints copied into runs)"]
    Contracts["contracts/ + common.py\n(schemas, model registry, accounting, bindings — zero upward imports)"]

    CLI --> Layers
    Layers --> Contracts
    Layers --> Runtime
```

- `cli/` coordinates commands across `client/`, `harnesses/`, `challenge/`, and
  `integrations/`.
- `integrations/dungeness/` manages local Dungeness runs, credential staging,
  and capability checks; `integrations/yukon/` handles Yukon authentication and
  receipt submission.
- Legacy root modules (`remote`, `tiers`, `problems`, `local`, `receipts`, etc.)
  forward to their owning packages without business logic to keep older verifier
  imports working.

See [development ownership](maintainers/development.md#ownership) for the full
directory map and build-time `problem-set/` materialization rules.

## Trust, visibility, and bindings

- **Three visibility zones:**
  - *Public harness source ZIP* — published automatically after the run stops
    and credential screening passes (`publication.harness: true`).
  - *Private local evidence & credentials* — local model credentials stay
    outside source and evidence (remote funded runs receive no personal keys);
    private local evidence is screened for secrets and reviewed by a third-party
    LLM, and run traces remain internal.
  - *Owner-only live progress & diagnostics* — pending status exposes provisional
    progress from Dungeness's gateway summary plus recognized structured
    `openrsi.diagnostic` events without raw prompts, source, or credentials.
- **Independent failure domains:** Verification, source publication, and
  optional Yukon receipt publication can fail independently; see
  [submission states](submission-states.md) and
  [troubleshooting](submission-recovery.md).
- **Cryptographic bindings:** Verified results bind immutable digests for
  source, evaluation configuration, problem set, policies, pricing schedule, and
  execution image (`verification.json`). A source digest identifies bytes, not
  safe code or an authenticated historical local bill; see
  [funding and scoring](funding-and-scoring.md) and
  [artifacts and publication](artifact-sharing.md).

## ECDSA assignment and upstream provenance

The canonical problem statement pinned in
[`src/openrsi_space/problem-sources.json`](../src/openrsi_space/problem-sources.json)
(from `Layr-Labs/openrsi-problems`) and the server-assigned task are
authoritative. New research starts from a blank point-addition scaffold and
neutral SDK, with the library supplied at runtime; there is no valid starter
score. The verifier checks 9,024 shots, clean ancillas, phase behavior, and
forward/reverse identity, minimizing average executed Toffoli gates × peak
qubits.

The release manifest pins execution to
[`62ae3d00d1e01d7bc640b5163cfea8dabffd8392`](https://github.com/Layr-Labs/ecdsafail-challenge/tree/62ae3d00d1e01d7bc640b5163cfea8dabffd8392)
(an earlier documentation comparison used
[`4b2ec52fc55da796aa8f5ef851290297e8706424`](https://github.com/Layr-Labs/ecdsafail-challenge/tree/4b2ec52fc55da796aa8f5ef851290297e8706424)
on 2026-10-14 without changing execution). Use the assigned workspace and
`evaluate` rather than upstream `main`, and follow
[candidate and source rules](source-and-build-rules.md) even where upstream
permits broader reuse. `problem current` discovers the active release; retained
runs preserve their original identities.
