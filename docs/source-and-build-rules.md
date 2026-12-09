# Harness source and build requirements

Use this reference to package reproducible, reviewable harness source. For failures and recovery, see [Troubleshooting](submission-recovery.md).

## Source package limits

By default, the hosted verifier enforces two separate source-package limits (neither is a Docker-image or model-context limit), plus the bundle snapshot format's **2,000-file** ceiling:

- **Expanded submitted source:** **8 MiB (8,388,608 bytes)**, excluding generated `catalyst-snapshot.json` metadata and automatically ignored paths (`.git`, `.openrsi`, `.catalyst`, `.venv`, `__pycache__`, `.DS_Store`, `.env*`, `evaluation.json`, `verification.json`).
- **Uploaded ZIP archive:** **8 MiB (8,388,608 bytes)**.

Keep private local-run evidence out of the public harness ZIP; it is uploaded separately (see [local evidence limits](funding-and-scoring.md#local-access-and-remote-eligibility)). Credential-like filenames or directories (`.aws`, `.ssh`, `.codex`, `.claude`, `auth.json`, `credentials.json`, `token.txt`, SSH keys, etc.) stop local packaging immediately before archive creation; the verifier also screens file contents, so renaming secrets never makes them safe.

Inspect live operator limits (`GET /public/submission-policy`) and measure a local directory without uploading source, reading credentials or starting an evaluation:

```sh
openrsi-space remote limits
openrsi-space remote limits ./my-harness
```

Older deployments may omit `/public/submission-policy` (confirm limits with the operator). Local preparation checks the 8 MiB defaults, and server admission enforces its configured expanded-source limit before creating a job (returning HTTP `413`, code `source_package_too_large`, field `source.expanded_bytes`, and numeric `current`/`limit` bytes).

Include `harness.json` (or `--entrypoint` / `--dockerfile`), your research loop, prompts/config, `Dockerfile`, lockfiles and required third-party license notices. Strip unused UI assets, tests, examples, caches, generated artifacts and unrelated vendored code. Keep source as inspectable text: do not compress, encode, bundle opaque binaries or shift task-specific logic into dependencies to evade review. Fitting byte limits or passing local Dungeness runs does not guarantee screening approval—review can still fail if required material exceeds review capacity (`owner` diagnostics identify the review phase, and review budgets are separate from your `--budget` model cap, so raising `--budget` will not fix review capacity). Retain the request or evaluation ID when contacting support instead of resubmitting unchanged source.

Descriptor-based POSIX capture (`O_NOFOLLOW`) rejects symlinks, special files and concurrent writes during packaging; resolve symlinked workspace ancestors beforehand and stop active writers before retrying.

## Build requirements

Hosted builds execute standard, multi-stage `Dockerfile` recipes (including compiled code and `apt`, `pip`/`uv`, `npm`, `Cargo` and `git` installs from allowed hosts) inside an isolated builder—no OpenRSI download manifest, offline bundle or per-binary approval is needed. Pin base-image digests and dependency lockfiles/hashes for reproducibility.

Pins identify bytes rather than rule compliance: review may inspect both submitted source and the built image (with inherent coverage limits on compiled packages), and approval applies only to that submission without guaranteeing third-party code safety or candidate validity. Standard build-network, resource and timeout limits apply, and updating the client CLI never activates an unrolled-out server policy.

## Dependency downloads during builds

Query the hosted builder's live allowlist (`GET /public/build-policy`) without credentials or uploads:

```sh
openrsi-space remote build-policy
```

The response reports `version`, `digest`, `operator_override`, `enabled_profiles` and `rules` (`host` plus `include_subdomains`; `false` permits only that exact hostname). Defaults cover common OS/container/Git registries, Python, Node.js/npm/NodeSource and Rust toolchains/crates, though operators may narrow them. Local build success does not prove hosted network permission, and runtime research containers have **no general internet access**.

Blocked or failed build fetches may surface proxy observations (`BUILD_DEPENDENCY_HOST_BLOCKED`, `BUILD_DEPENDENCY_ADDRESS_BLOCKED`, `BUILD_DEPENDENCY_PORT_BLOCKED`, `BUILD_DEPENDENCY_DNS_FAILED` or `BUILD_DEPENDENCY_CONNECT_FAILED`) with the hostname and evaluation ID; no research model calls start on a failed build. Switch to an allowed source or share the diagnostic and evaluation ID with the operator.

## Research rules

Harnesses must be **general-purpose autonomous agents** that derive candidates during the metered run:

- **Prohibited in source, prompts, knowledge files, build steps or dependencies:** Existing ECDSA GitHub or leaderboard solutions (including memorized or disguised copies), ECDSA-specific papers/links, dossiers, notes, circuit strategies, optimization hints, precomputed tables, candidate circuits or prior baselines—even if authored by the solver.
- **Permitted:** General-purpose agent loops, compilers, retrieval/indexing tools, framework libraries, and incidental problem names, metadata or interface paths carrying no solution knowledge.
- **Trusted runtime inputs:** Every run receives the problem statement, blank scaffold, neutral SDK and pinned **eight-paper library** from the internal task service (see [Runtime reference](runtime-reference.md#versioned-problem-and-knowledge-base-endpoints)), which the agent may read, index and build upon during metered execution without violating the submitted-material rule.

Screening checks both submitted packages and generated candidates before or after inference; incurred model charges still count, and rejected runs or candidates cannot score. An inconclusive or rejected review is not an accusation of misconduct—inspect the returned reason and source location via `openrsi-space remote status EVALUATION_ID` or `remote wait EVALUATION_ID`, retain the request/evaluation ID when reporting suspected false positives, and never obfuscate code to evade checks. Every scored candidate still requires independent circuit verification.
