# Workspace golden path

Run one local Docker batch of three Echo 42 v1 attempts through the installed
Workspace manager and the pinned Dungeness gateway. The model replies come
from a local TLS fixture.

## Launch

Run from the repository root on the macOS host. These paths show one local
setup. Use the socket, signed cache, and source clones on your machine.

```sh
export DOCKER_HOST="unix://$HOME/.colima/openrsi-golden/docker.sock"
export OPENRSI_VERIFY_PROBLEM_CACHE="$HOME/.local/share/yukon/openrsi/workbench/live.WvOU4I/workspace/problems"
export OPENRSI_GOLDEN_SOURCES="$HOME/.local/share/yukon/openrsi/build/src"
make golden
```

## Doctor

Doctor checks the prerequisites first. It reports the first missing
prerequisite in one line before golden installs the manager or launches a run.

- The signed cache must contain `download.json` and `package.tar` for both
  snapshots in [pins.json](pins.json). Golden copies the cache entries.
- The sources directory must contain local clones named `dungeness`,
  `openrsi-problems`, `openrsi-space`, `openrsi-space-verifier-dev`, and
  `enchantment`, with the pinned trees in [pins.json](pins.json) complete
  locally. Older history in a partial clone may have missing blobs.
  Golden reads these clones and extracts the source archives into scratch.
- The host needs Python 3.11+, Git, uv, OpenSSL with `-addext`, and the macOS
  `sandbox-exec` tool. The uv cache needs the pinned Python and setuptools
  versions, plus the dependencies for `uv run --offline --locked --extra mac`.
- Docker must use a local Unix socket and have the pinned ARM64 Python image
  from [pins.json](pins.json). Doctor attempts a short container run on the
  default bridge. If Docker reports a missing `docker0` device, select a daemon
  with a working bridge. Docker may need Docker Hub or PyPI for the pinned
  gateway build inputs when its build cache is cold.
- Commit or restore tracked edits outside `script/golden`. Golden installs the
  product tree from `git archive HEAD`.

## Drive

`make golden` checks installation, cached packages, a three-run batch, its
results table, and the source and package pins. Each stage explains its result.

`make golden PROVE=1` first runs the same baseline. It then tests a wrong
consumer digest, a corrupted archive, and a harness edit after freezing.
It also tests a zero-call harness, a wrong fixture answer, and a changed
gateway pin. Each fault must fail at its assigned stage with its expected
message.

## Evidence

Read `.verify/golden/evidence.json` for the last invocation. It records stage
outcomes, the actual Docker socket and source commits, the bind write probe,
package digests, the signature verification key, and the frozen harness hash.
It includes the Workspace read view and the score,
settled spend, and wall time for each run. In proof mode it also records each
fault and cleanup. A Doctor failure records its diagnostic there. `dirty: true`
means Golden used uncommitted or untracked files under `script/golden`. An
invocation that cannot acquire the lock leaves evidence alone.

Golden tests and records the current Workspace HEAD. It checks the source
commits it builds or reads, and the gateway and tools pins Workspace declares.
Stage 7 also prints known findings from prior work that this run does not
check. Evidence records them as `known_findings`.

## Cleanup

Golden stops its manager and workers. It removes its scratch trees and labeled
Docker resources. It keeps the signed Echo evaluator as a reusable cache
image and lists it with the Python base in evidence. A cleanup failure fails
the command and names the affected resource.

## Gotchas

- The reference harness uses a pinned local base instead of the stock
  harnesses' remote `ADD` steps.
- The scratch gateway points its OpenAI route at a loopback TLS provider and
  adds the fixture certificate to certifi.
- Golden pre-creates the venv, installs cached pinned setuptools, and disables
  build isolation. It probes the README launcher with `--help`. It launches
  the manager with `--mac-only --no-runtime-setup --problem-tools --port 0`.
- The host sandbox allows all loopback ports because the manager selects an
  ephemeral port with `--port 0`. It also permits other local listeners. The
  outbound test to `192.0.2.1:443` measures TCP denial under this profile.
  The sandbox detects accidents. It is not a security boundary because the
  process can use the Docker socket, loopback services, and system DNS.
- With a cold Docker cache, fetch the pinned gateway base from Docker Hub
  before running Golden. The gateway build fetches uncached pinned
  requirements from PyPI.
- The Docker adapter on `PATH` changes the calls Workspace sends to Docker.
  Golden does not exercise those calls byte-for-byte.
- The adapter gives each case one gateway tag and builds it once. The batch
  shares that image. This can hide concurrent writes to the product's tag.
- It adds ownership labels to image builds and to container and network
  creation. Stage 3 checks for leftover containers, networks, and harness
  images before Golden removes its labeled resources.
- It adds `--pull never` to container creation. This bypasses registry pulls
  and can hide pull failures or image changes between runs.
- It forces non-gateway builds to use `--network none`. This bypasses the
  default build network and can hide failures specific to that network.
- It replaces the gateway entry point with the fixture launcher, which runs
  `/app/gateway.py` as `__main__`. This bypasses direct gateway startup and
  can hide failures on that path.
- Doctor tries to write a usage record to a host-created `0700` bind mount
  as the host user. It sets the directory mode first, as the gateway does.
  If either step is denied, the adapter runs the gateway as the bind
  owner and reports the masked Workspace defect. If the write succeeds,
  the adapter leaves the gateway's `--user` as Workspace supplied it.
- The settled spend is the gateway's normalized cost for the fixture. The
  fixture makes no paid model calls.
- Golden skips stages 5 and 6. This path ends at the local Workspace read view.
  It does not prove that a local run becomes an official receipt or a rendered
  board row. Golden hands the product local gateway and tools checkouts, so
  the product's own fetch of those pins remains untested.
- The relaunch install route remains open for Duy and Bowen.
