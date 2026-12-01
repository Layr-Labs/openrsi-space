---
name: verify-openrsi-workbench
description: Run the local OpenRSI Workspace checks and prove they detect seeded faults. Use after changes to launch, problems, harnesses, comparison, verification, account, System, or help.
---

# Verify the OpenRSI workbench

## Launch

Run from a clean checkout. Use Python 3.11 or later, Node 22 or later, npm, uv, and Chromium. Prepare the locked Node dependencies and warm the uv cache before running the loop.

```sh
npm ci --offline
UV_OFFLINE=1 make check
```

Use a machine with the dependencies already cached. The loop uses a private copy of the uv cache and reads the installed Node dependencies.

## Doctor

Verification isolates `GIT_CONFIG_GLOBAL`. Files ignored only by your global Git config count as dirty.

Set `OPENRSI_CHROME_PATH` to the installed Chrome or Chromium executable. Set `OPENRSI_VERIFY_PROBLEM_CACHE` to the local `problems/` directory with both signed starter snapshots. Each snapshot needs `package.tar` and `download.json`. Set `OPENRSI_VERIFY_PROBLEM_TOOLS` to a clean local openrsi-problems checkout at the manager's pinned revision.

Select a Docker context or set `DOCKER_HOST` to a local Unix socket. Use an engine that can mount directories under your home directory and already has the Echo 42 harness base image.
Set `OPENRSI_VERIFY_WORKSPACE_ROOT` if Docker mounts a different scratch directory. The default is `~/.cache/openrsi-workbench-verify`.

```sh
docker version
docker image inspect "$(awk 'NR == 1 { print $2 }' harness/return-42/Dockerfile)"
```

## Drive

```sh
make verify
make verify PROVE=1
```

- Run `make verify` for the Python and Node checks, six Chromium fixtures, and the real Docker run. The main suite runs once.
- Run `make verify PROVE=1` for a clean baseline and one isolated checkout per fault. Each fault runs only its expected leg. The leg must exit nonzero and emit the named assertion.
- Each leg has a 600-second timeout. Set `OPENRSI_VERIFY_LEG_TIMEOUT` to change it.
- The Python suite may skip only the real Dungeness compilation test by default. Set `OPENRSI_VERIFY_ALLOWED_PYTHON_SKIPS` to a space-separated list of fully qualified test names. Set it to an empty value to disallow skips.
- Verification runs on this machine share a lock in the default scratch directory, even when they use different scratch paths.
- Use the [feature map](features/README.md) for the coverage and limits of each check.

## Evidence

- Read `.verify/evidence.json` for the latest status, pins, commands, test counts, times, fault results, and reasons legs did not finish.
- The loop uses the Node spec reporter and records it in the tool pins.
- The evidence names skipped Python tests. The wrapper reads Node test names from the suite files. Update the counts in `NODE_SUITES` when the suite adds or removes tests.
- Find the sanitized logs and Docker recovery screenshot in `.verify/verify/` or `.verify/prove/`. A failed Docker leg also saves the manager log and available run records. The next run of that mode replaces its logs.
- On a green run, save the single `PASS Workspace` line with the evidence.
- For one browser fixture, use `node --test --test-name-pattern '<case>' tools/local-dashboard/verify-workbench.cjs`.

## Cleanup

- A timeout or interrupt gives the leg up to 50 seconds to exit before forceful termination. The Docker leg cancels active runs, closes its manager and browser, and waits for workers.
- The Docker leg fails if a container mounts its workspace or a harness image tag survives. The wrapper also checks for and removes survivors after every Docker leg.
- The wrapper removes the scratch checkout and workspace after the leg exits. It reports scratch directories left by killed runs and leaves them for inspection.
- Check `cleanup_errors` in the evidence. Keep `.verify/` for review.
