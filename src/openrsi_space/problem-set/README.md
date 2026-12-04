# Problem set

Problem content is maintained in
[openrsi-problems](https://github.com/Layr-Labs/openrsi-problems), not this directory.
[`problem-sources.json`](../problem-sources.json) pins the repository commit,
source directory and checksum. Package builds download and verify those sources;
wheels and source distributions include them for offline use.

`ecdsa-fail/` is generated, ignored by Git and must not be edited here.
The selected canonical revision matches all 40 files of the existing ECDSA `v1`
contract byte-for-byte, including its statement, evaluators, scaffold and eight
licensed papers. Runtime paths and submission identities remain unchanged.
Discovery through `problem sync` does not override this build pin.

Run `python src/openrsi_space/build_backend.py` to prepare content when working directly from
source without installing the package. Shared loading and preparation code lives
in [`../challenge/`](../challenge).
