# Build a harness

Your harness packages the agent's code, prompts, tools, and autonomous research loop.
It receives an assigned problem inside Dungeness and works from the supplied scaffold
without human input. For local access setup and remote submission, start with
[Quickstart](solver-guide.md) and [Local setup](local-setup-and-testing.md).

## Create and package

```sh
openrsi-space harness create my-agent --title "My Research Agent" --output ./my-harness
openrsi-space harness build ./my-harness
```

Use `--from EXISTING_DIR` with `harness create` to derive a new `openrsi-exec-v1`
harness from an existing package (retired bundled-agent manifests remain readable for
historical inspection only and must be migrated to `openrsi-exec-v1`).

The `execution` block belongs inside the complete `harness.json`, never in a standalone
manifest:

```json
{
  "schema_version": 1,
  "kind": "harness",
  "id": "my-agent",
  "title": "My Agent",
  "execution": {
    "interface": "openrsi-exec-v1",
    "dockerfile": "Dockerfile",
    "entrypoint": ["python3", "/opt/harness/agent.py"]
  }
}
```

- **Image and entrypoint:** Replace `agent.py` with your research loop; the starter
  makes no model calls and leaves the blank scaffold unchanged, so it cannot produce a
  valid circuit or score. The starter Dockerfile copies the source bundle into
  `/opt/harness/` (`evaluation.json` and `verification.json` are excluded from build
  snapshots; configure model, provider, and budget separately via
  [runtime configuration](runtime-reference.md)).
- **Launcher wrapper and `PATH`:** OpenRSI wraps your built image (`USER root`),
  verifies that `python3` and `bash` are installed (required by the platform launcher
  and Dungeness helpers; your solver itself can use any language), replaces
  `ENTRYPOINT`/`CMD`, and runs `execution.entrypoint` as an argument list in
  `/workspace/repo` without a login shell. Dockerfile `ENV` values are inherited, while
  host tools and shell profiles are not—set an explicit Dockerfile `ENV PATH=...` or use
  absolute executable paths, and debug missing commands inside the built image rather
  than a host shell.
- **General-purpose source only:** Executable packages cannot select a host agent or
  Python import adapter. Package general-purpose agent, retrieval, and tool code in any
  layout your framework needs; do not include ECDSA-specific papers, notes, strategies,
  circuits, or answer caches, and never embed credentials in source or images (`testbed`
  is a public gateway placeholder). Review
  [source and build rules](source-and-build-rules.md) and
  [harness compatibility](harness-compatibility.md) before packaging.

<a id="run-against-the-assigned-task"></a>
<a id="sandbox-and-workspace"></a>

## Runtime environment and evaluation

At startup, the OpenRSI launcher validates the assigned task service (when configured),
checks agent-side compiler availability, writes the resolved task JSON, and sets:

- `OPENRSI_TASK`: path to the JSON task file containing `schema_version`, `problem`,
  `harness`, `workspace` (`/workspace/repo`), `candidate_paths`, `instruction`, `model`,
  `models`, `model_provider`, `reasoning_effort`, `gateway`, `budget`,
  `remaining_seconds`, `readonly_workspace_paths`, plus `problem_document` (on
  problem-service runs) and `local_toolchain` (when the workspace pins Rust).
- Convenience variables: `OPENRSI_WORKSPACE`, `OPENRSI_MODEL`, `OPENRSI_MODELS` (JSON
  list), and—on problem-service runs—`OPENRSI_PROBLEM_URL`, `OPENRSI_DESCRIPTION_URL`,
  `OPENRSI_PROBLEM_RELEASE`, and `OPENRSI_KNOWLEDGE_BASE_URL` (task-metadata variables
  also expose legacy `CATALYST_*` aliases). When a gateway is assigned,
  `OPENAI_BASE_URL` points to it and `OPENAI_API_KEY` is set to `testbed`. Dungeness
  also provides `DUNGENESS_TASK`, `DUNGENESS_WORKSPACE`,
  `DUNGENESS_AGENT_DEADLINE_EPOCH`, and `DUNGENESS_AGENT_TIMEOUT_SEC`. See
  [Runtime reference](runtime-reference.md#task-document-and-versioned-resource-endpoints)
  for `/task` and knowledge-base schemas.

Follow these execution boundaries during a run:

- **No internet or hosted tools:** Public internet and runtime downloads are disabled.
  Install dependencies during the Docker build and fetch the eight bundled papers from
  `OPENRSI_KNOWLEDGE_BASE_URL`. Hosted web search and image, audio, or document input
  blocks to the model gateway are rejected; extract text from assigned PDFs locally
  before calling the model.
- **Native route protocols:** Route every model call through the gateway endpoints and
  model IDs in `OPENRSI_TASK` (for example, Responses for Codex/ChatGPT, Anthropic
  Messages for Claude Code, native `google-genai` for Google). See
  [local route setup](local-setup-and-testing.md#3-prepare-only-the-selected-local-access-route)
  and [harness compatibility](harness-compatibility.md).
- **Trusted evaluation (`evaluate`) and optional local Rust:** Call
  `evaluate [--json] PATH` to send a candidate file or directory through the gateway
  (`DEV_SCORER_URL=http://gateway:8080/evaluator`) to the stateless evaluator for
  compilation, correctness checks, and scoring (`run-status` reports live model budget,
  evaluation budget, and remaining agent time). The evaluator carries its own pinned
  Rust toolchain (currently `1.93.0` for ECDSA) and crate cache; Rust is not
  preinstalled in the solver container. Before launching your entrypoint, OpenRSI
  reports agent-side `rustc` availability in `local_toolchain` and `instruction`—a
  missing or mismatched compiler never blocks `evaluate`, and an `"available"` check
  does not verify crate dependencies or candidate validity. For optional agent-side
  compilation, install the workspace's pinned Rust `1.93.0` toolchain and dependencies
  in your Dockerfile.
- **Completion:** Write final candidate files under `candidate_paths` and exit `0`. The
  independent clean verifier determines official scores; harness stdout or self-reported
  metrics are never official evidence.

## Handle errors without losing progress

A gateway error response does not automatically recover an exited SDK or CLI subprocess.
Your wrapper must inspect structured gateway diagnostics and preserve work:

| Signal | Wrapper behavior |
| --- | --- |
| `run_action=stop` | Stop model calls safely and preserve the best candidate and accounting. |
| `retryable=true` | Honor `Retry-After` and retry with bounded backoff within remaining budget and time. |
| `run_action=continue`, `retryable=false` | Correct the request or choose a supported alternative; do not resend unchanged. |
| Unknown failure | Preserve evidence and report the safe error and `request_id`; do not blindly restart paid research. |

Collect any candidate evaluations still finishing when a model request fails, and never
overwrite a newer verified best candidate with an older checkpoint. See
[harness compatibility](harness-compatibility.md),
[Dungeness error handling](https://github.com/Layr-Labs/dungeness/blob/main/docs/error-handling.md),
and the
[gateway request policy](https://github.com/Layr-Labs/dungeness/blob/main/docs/gateway-request-policy.md).

<a id="detailed-task-and-smoke-contract"></a>

## Packaging smoke contract

`openrsi-space harness build ./my-harness` prints a build `id`. Exercise the full
container wrapper and entrypoint offline before running with models:

```sh
openrsi-space harness smoke BUILD_ID \
  --workspace ./work/ecdsa --problem ecdsa.fail
```

Smoke tests copy the workspace into `.openrsi/smoke/` (leaving the original untouched)
and run with `--network none`, `--cap-drop ALL`, `no-new-privileges`, 2 CPUs, 2 GiB RAM,
a 256-PID limit, and default `--timeout 120`. Copy preparation excludes `.git`, `.env*`,
`.openrsi`, `.venv`, `__pycache__`, and `.DS_Store`, rejects symlinks, and preserves
directory modes (create runtime directories explicitly and check ownership/permissions
if your wrapper drops privileges from `USER root`).

Without `--problem`, the smoke task JSON is:

```json
{
  "schema_version": 1,
  "problem": {"id": "smoke", "version": null},
  "workspace": "/workspace/repo",
  "candidate_paths": [],
  "instruction": "",
  "gateway": null,
  "model": null,
  "evidence": "smoke",
  "remaining_seconds": 120,
  "readonly_workspace_paths": []
}
```

With `--problem ecdsa.fail`, `problem` holds the problem ID and manifest hash,
`candidate_paths` and `instruction` (set to the problem title) are populated, and
trusted scaffold files are copied from the installed problem and bind-mounted read-only
(`readonly_workspace_paths`). Smoke runs never include `problem_service`, the full
research statement, the library endpoint, a model budget, `models`, or a live
gateway/evaluator. Check `evidence == "smoke"` before initializing live model clients,
and use a [local Dungeness run](local-setup-and-testing.md) to test live task hydration,
`evaluate`, and model calls.

## Workspace filesystem contract

Snapshotting, branching across parallel work directories, and restoring the best
candidate are supported harness patterns, provided filesystem operations respect Docker
bind-mount boundaries and read-only scaffold overlays:

| Operation | Supported approach |
| --- | --- |
| Edit a candidate directory | Create, update, and remove ordinary files inside it (for ECDSA, keep only UTF-8 `.rs` files inside `src/point_add/`; store notes elsewhere). |
| Save a checkpoint | Copy candidate contents to a separate writable work directory. |
| Restore a checkpoint | Copy saved contents back into the existing candidate directory, remove obsolete ordinary files, and verify the restored files. |
| Replace the candidate root via rename or directory swap | Unsupported when the candidate path is a mount root; keep the directory root in place. |
| Update a single-file candidate mount | Write through the existing file rather than replacing its inode with a temp-file rename. |
| Atomic file replacement | Works for ordinary writable files on the same filesystem, never across mount boundaries or over a mounted file. |
| Modify or `chown` trusted scaffold files | Unsupported; preserve `readonly_workspace_paths` (for ECDSA, `POINT_ADD_SDK.md` and `src/point_add_sdk.rs`) and avoid recursive `chown` on `/workspace/repo`. |

Locate outputs via `OPENRSI_TASK.candidate_paths`. Stop background writers while
restoring a candidate, finish the restore before calling `evaluate`, and keep the saved
checkpoint until restoration succeeds so an interrupted directory copy can be retried.
Test checkpoint save/restore against an actual bind mount because `harness smoke` does
not reproduce every live mount boundary.

`EXDEV` ("Invalid cross-device link") indicates a rename across mount boundaries and
`EBUSY` indicates a mount-root target. Inspect the failed path and operation in retained
logs—these are filesystem boundary errors, not cheating or security rejections, and do
not disqualify a snapshot-and-restore architecture.
