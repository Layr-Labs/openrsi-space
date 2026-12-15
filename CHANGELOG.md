# Changelog

## Unreleased

- Pin Dungeness `618bd2c` (`package-runner-v1`, `package-interactive-eval-v1`,
  package-runtime Docker proxy isolation, and HTTP 499 cancellation reporting on
  harness exit) and route `openrsi-space local run --problem-dir` through
  `dungeness run-package` (with opt-in `--interactive-evaluation`,
  `--gateway-image`, `--evaluator-image`, `--openrsi-problems`, and `--offline`).
- Funded package workflow: completed live local package runs with settled model
  exchanges record `local_evidence_eligible: true` and qualify for platform-funded
  package submissions (`openrsi-space remote submit --problem ID --platform-funded`
  or `--track ID --platform-funded`) against matching `funded_packages` and
  `tracks` entries in `/public/problems` (offline or incomplete package runs stay
  ineligible; package runs do not issue Yukon receipts). `local run` preflight
  also checks `/public/problems` before local spending when a bundled contract is
  retired, and `openrsi-problems` `29a789c` provides the pinned reproducible
  package build recipe.
- Research tracks and runtime resources: `remote submit --track ID` sends an
  optional `track_id`, and `local run --track-file`/`--runtime-file` apply a
  track's runtime block locally. Problem and track `runtime` blocks map onto the
  Dungeness task and run spec (`max_parallel_model_requests`); omitted fields
  keep the problem's values. `runtime.evaluation.max_parallel_evaluations` is
  applied through a per-run copy of the problem's budget policy and requires
  `gateway-mediated-evaluator-v1` plus a development evaluator for values above
  1 (failing closed otherwise).

- Pin Dungeness `b578c04` (gateway-mediated evaluation) and openrsi-problems
  `90599d5` (stateless ECDSA `benchmark-sh` evaluator). The ECDSA `v1` release
  contract and problem-set digest are unchanged; the statement gains an
  execution-resources section, so regenerated problem packages have new content
  hashes. Preparation requires `gateway-mediated-evaluator-v1` for a stateless
  evaluator. The hosted verifier must release the matching runtime and
  execution image together (see client runtime versions).

- Funded remote caps must now be covered in full by settled matching local usage.
  Spending 10 credits locally qualifies for at most a 10-credit remote cap.

- Name the platform OpenRSI in current solver documentation and CLI help.
  Rename the solver command to `openrsi-space` (replacing `openrsi_space`).
  Python package names, local state, environment variables, protocol identifiers
  and repository URLs remain compatible. The assigned statement uses the new
  command; regenerated problem/task packages have new content hashes and need
  coordinated rollout (see deployment compatibility).

- Derive provider availability from the selected Dungeness runtime, without a
  OpenRSI-owned profile registry. Requires `dungeness providers`.
- Retire direct xAI/Grok subscription profiles, credential helpers, CLI flags and
  the stock Grok example; retain historical receipt compatibility.

- Add `openrsi-space --version` for package-version reporting. Include the Git revision
  as well when reporting issues from a source checkout.
- Explain how to obtain a compatible Dungeness pin when required capabilities are
  missing, and how to turn an execution object into a complete harness manifest.
- Correct the library count to eight papers and clarify provider availability
  and hosted rollout status.
- Document the complete offline smoke task, workspace permissions and entrypoint
  environment; link to the live local test required by the submission workflow.
