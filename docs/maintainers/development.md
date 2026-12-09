# Development

Use Python 3.11+ and `uv`. From the repository root:

```sh
uv sync --locked --group test
make check
```

`make check` (`script/check.py`) materializes pinned problem content, runs `unittest` in
parallel (`OPENRSI_CHECK_JOBS` / `--jobs`), stages tracked `pyproject.toml` and `src/`
without generated problem directories, builds and installs a wheel with locked runtime
dependencies in a fresh virtual environment, and runs `script/check_installed.py` across
the CLI, release catalogs, bundled offline paper PDFs, assets, starter generation, and
legacy module forwarding. It never calls a model, launches Docker, or contacts the hosted
verifier (package installation may fetch build tools and locked dependencies).
`.github/workflows/check.yml` runs `make check` on Python 3.11 and 3.12; `make verify-doctor`
and `make verify` (`PROVE=1` for fault seeding) drive the installed wheel against a
loopback evaluator and record evidence in `.verify/`.

Focused test run:

```sh
uv run --locked --group test python -m unittest discover -s tests -p test_module_boundaries.py -v
```

## Ownership

| Directory | Owns |
| --- | --- |
| `src/openrsi_space/contracts/` | Pure leaf schemas, model registry/equivalences, accounting, source safety, and result bindings |
| `src/openrsi_space/client/` | HTTPS transport, Yukon session exchange, resumable submission state, and catalog downloads |
| `src/openrsi_space/cli/` | Argument parsing and command dispatch |
| `src/openrsi_space/harnesses/` | Starter generation, Docker build, and offline smoke checks |
| `src/openrsi_space/challenge/` | Release loading, asset/paper preparation, and task assembly |
| `src/openrsi_space/problem-set/` | Build-generated content from `Layr-Labs/openrsi-problems`, pinned by `src/openrsi_space/problem-sources.json` |
| `src/openrsi_space/integrations/` | Managed local Dungeness execution/diagnostics and Yukon auth/receipt submission |
| `src/openrsi_space/runtime/` | Container launch and problem-server entrypoints copied into prepared runs |
| `src/openrsi_space/pricing/` | Pinned reference model pricing schedule (`pricing.json`) |
| `tests/` | Public contract, Hypothesis regression, and synthetic fixture suites |
| `script/` | Parallel check runner, installed-wheel check, and loopback end-to-end verifier |

Shared primitives, wire-compatibility constants (`compatibility.py`), credential encoders
(`credentials.py`), and read-only progress/journey formatters stay at package root. See
[package ownership and dependency direction](../architecture.md#package-ownership-and-dependency-direction)
for layer import rules (`tests/test_module_boundaries.py`) and legacy root forwarding
facades: new code must import the owning package and keep compatibility modules free of
business logic.

`src/openrsi_space/build_backend.py` fetches and checksum-verifies the commit in
`src/openrsi_space/problem-sources.json` into `src/openrsi_space/problem-set/` (untracked
in Git). Fresh source builds need Git and access to `Layr-Labs/openrsi-problems`; built
wheels and sdists already bundle the verified files. To update a problem pin: save any
local edits in `openrsi-problems`, remove the generated `problem-set/<destination>`
directory, update the commit and `sha256` in `problem-sources.json`, and run `make check`
(statement or execution-contract edits change submission digests and require matching
verifier support). Keep `build_backend.py` and `problem-sources.json` under `src/` so the
runtime packager's `src/` + `pyproject.toml` export remains self-contained.

## Integration checks

To exercise a real harness, follow [local setup and testing](../local-setup-and-testing.md)
with explicit model, budget-cap, and credential authorization (local runs never issue
official receipts). Public request or receipt contract changes require
backward-compatibility review for retained records and a [`CHANGELOG.md`](../../CHANGELOG.md) entry.

## Public wording

Keep the web UI's “How it works” and “Participate” copy aligned with
[architecture](../architecture.md), [funding and scoring](../funding-and-scoring.md), and
[model access](../model-access.md):

- Solvers submit and control their own harness and compare independently verified results;
  local tests use their authorized access, while enabled platform-funded remote runs
  require private local evidence (recorded budget-cap matching—not a minimum-spend
  rule—and source/evidence size limits) without a personal model key. Describe
  account-facing allowances, not internal fleet capacity.
- For user-funded remote access, explain explicit credential-transfer consent, refresh
  tokens staying local, credential cleanup, and provider-terms responsibility without
  implying funded runs need a personal key; keep provider-specific fields in
  [model access](../model-access.md).
