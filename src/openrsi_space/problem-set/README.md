# Problem set

Problem content is maintained in
[openrsi-problems](https://github.com/Layr-Labs/openrsi-problems), not this directory.
[`problem-sources.json`](../problem-sources.json) pins the repository commit,
source directory and checksum. Package builds download and verify those sources;
wheels and source distributions include them for offline use.

`ecdsa-fail/` is generated, ignored by Git and must not be edited here.
The selected canonical revision keeps the ECDSA `v1` release contract
(`releases/v1.json`), scaffold and eight licensed papers byte-for-byte, so the
problem-set digest, runtime paths and submission identities remain unchanged.
It replaces the `benchmark-sh` development evaluator (`serve.py`, `grade.py`)
with the stateless `stateless-evaluator-v1` sidecar, which requires a runtime
declaring `gateway-mediated-evaluator-v1`. It also adds an execution-resources
section to the statement and the public authoring, constraint and presentation
metadata. The statement change gives regenerated problem packages a new content
hash.
Discovery through `problem sync` does not override this build pin.

Run `python src/openrsi_space/build_backend.py` to prepare content when working directly from
source without installing the package. Shared loading and preparation code lives
in [`../challenge/`](../challenge).
