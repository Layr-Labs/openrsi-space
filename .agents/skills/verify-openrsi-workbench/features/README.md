# Workbench verification cases

Run the full [verification skill](../SKILL.md) before handing over a change. Use the fast suite for contract branches, Chromium for rendered decisions, and Docker for backed local execution. A green fixture does not certify the hardware or an external service.

| Case | Open the workbench at | Evidence to check |
| --- | --- | --- |
| F01 First run | Workspace | Start with an empty workspace and no account. Fill the offline settings and verify zero launch requests. Run once and reopen the exact saved score 1 with zero calls and spend. The Docker loop exercises this route. |
| F02 Problem release | Problems | Prepare the exact selected release and preserve its identity when switching versions. The browser fixtures cover the selection handoff. The problems tests cover download, sort, search, archive, and restore. |
| F03 Harness version | Harnesses | Prepare two saved versions without execution. Retain the parent after a rejected registration and keep prior outcomes tied to their recorded source. Check the harness selection fixture and the registry tests. |
| F04 Limits and repeats | Workspace → Advanced settings | Verify model access, offline zero cost, and the repeat label before launch. The browser fixture checks label validation. The Docker loop checks a two-attempt request and labels. The existing model and launch tests cover configured profiles and limits. |
| F05 Progress and recovery | Workspace → In progress or Run history | Check status and saved outcomes. Replay a lost response in the same page and require the original attempts. Check that a failed Docker probe gives the observed next action after reload. The queue tests cover terminal and uncertain states. |
| F06 Comparison | Workspace → Compare harnesses | Stay on one release. Keep tied scores and scored zero distinct from unknown or sealed data. Check coverage, cost, and recorded source differences in the chart tests and the rendered comparison fixture. Treat changed run conditions as evidence for interpretation. |
| F07 Problem authoring | Problems or More → Create problem | See the current draft and earlier-source evidence. The authoring and registry tests exercise revision identity, check failures, registration, and stale evidence. A real authoring trial needs its own local evaluator fixture. |
| F08 Mac verification | Workspace → Attested Mac run and Mac verification | Check the consent review and the blocker. Close it and observe zero writes. Use the attested and Yukon tests for sealed results, retained retry, account approval, and expiry. A live pass needs a compatible enrolled Mac and an accepted receipt. |
| F09 System and help | System and Quickstart | Show the action blocked by each prerequisite. Confirm the local route works with Mac setup unavailable. Check old help links, setup state, and runtime updates with browser and System fixtures. |
| F10 Public references | Workspace and the public guide | The browser fixture checks that the public guide opens separately. Keep score-time credits and total credits from the public result distinct from local spend. A live public handoff needs the exact external record and a return to the same local context. |

## Existing test files

- `tools/local-dashboard/test-*.cjs` and `tests/test_dashboard*.py` cover manager behavior, UI state, access, and route contracts.
- `tests/test_workspace_local.py`, `tests/test_workspace_bootstrap.py`, and `tests/test_draft_local_run.py` cover worker, starter, registry, and local draft behavior with controlled dependencies.
- `tests/test_problem_projects.py`, `tests/test_problem_releases.py`, `tests/test_runtime_setup.py`, and `tests/test_runtime_updates.py` cover revision and setup contracts.
- `tests/test_publication_consent.py` and `tests/test_yukon_submit.py` cover explicit publication and receipt association with service fixtures.

## Gotchas

| Real failure | Why it is missed |
|---|---|
| Publisher connection or TLS certificate fails | The verifier checks the cached archives locally and skips downloads. |
| Docker dies after the first probe during load, build, run, or score | The induced failure raises `DockerProbeError` at the initial probe. |
| The manager fails to load the evaluator into a cold Docker store | `make verify` preloads the evaluator before the product calls `load_evaluator`. |
| Raw socket path or JSON shown in Diagnostics | The check reads the saved run detail card. It leaves Diagnostics closed. |
| Duplicate attempts when the page reloads before the reply | Retry runs in the same page after both attempts finish |
| Manager restart or Stop during a live run | Restart only after all runs end; cancel never pressed |
| Any model-backed run: gateway, credentials, budget stop, spend | Offline only |
| Default manager mode and a configured Mac | Loop uses --mac-only --no-runtime-setup |
| GitHub is unavailable at startup | The wrapper supplies a non-HTTPS runtime channel. The `select_release` startup check and the `update` runtime check reject it before connecting. |
| Manager Docker context resolution without `DOCKER_HOST` | The verifier resolves the local socket and passes it to the manager. |
| Attested run, sign-in, submission, receipts | Only the blocked dialog is checked |
| Problem sync or download, harness registration, authoring checks | Fixtures answer no write except launch |
| Other server response changes | Browser fixtures use hand-written `--mac-only` payloads. The live launch check covers the first receipt and same-page retry. |
| Docker without cached images, on an x86-64 host, or at desktop width | The Docker loop uses cached images and a mobile viewport. It has been qualified on arm64. |
| Compilation with a real Dungeness checkout | The wrapper drops `OPENRSI_DUNGENESS` from the child environment, so `test_public_local_package_compiles_with_real_dungeness` in `tests/test_local.py` always skips under `make verify`. |
| Default BuildKit behavior | The wrapper uses `DOCKER_BUILDKIT=0` so the build can use its cached base image without a registry metadata lookup. |
| A fault changes shared Node dependencies | The scratch checkout symlinks the real `node_modules`. The loop treats it as read-only by convention. |

## Seeded faults

| Fault | Limit of the proof |
|---|---|
| Saved score drift | The saved top-level score must agree with the evaluator score. |
| Wrong computed score | The saved best score must be 1. A constant score of 1 across offline Echo 42 attempts would pass. |
| Leaked Docker container | The Docker leg checks bind mounts under its disposable workspace. It catches an omitted removal after a real local harness run. |
| Leaked harness image | The Docker leg checks image tags recorded in its own harness build logs. |
| Reused attempt | The Python check covers identical settings with different request IDs and a retry of the same request ID. It uses simulated worker startup. |
| Missing Docker recovery code | The recovery check covers a failed initial Docker probe. Later Docker failures are outside this check. |
| Renamed launch receipt field | The Docker check covers the live first receipt, its visible launch status, and the retry receipt. |
| Corrupt signed archive | The worker flips one byte in a new staging copy after the pre-check. The pinned validator in the problem tools checkout rejects the changed digest. |
| Missing repeat-label gate | The Chromium fixture requires the launch button to stay blocked with a blank repeat label. |
