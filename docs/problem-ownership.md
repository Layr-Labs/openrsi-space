# Problem source ownership

Author problems in
[openrsi-problems](https://github.com/Layr-Labs/openrsi-problems).
This manager consumes the signed catalog and downloaded packages.

New packages can supply plain-text solver guidance and resource links in
`problem/authoring.json`. Enchantment verifies the archive before reading that
file, then exposes it as `authoring` in its catalog API. The dashboard uses the
selected package's data both in the Problems tab and in the coding-agent
handoff. No problem ID switch is needed for new author requirements.

`tools/local-dashboard/problem-guides.json` is a generated compatibility export
for existing signed packages that lack this file. Its source commit and file
hashes point into `openrsi-problems`; do not edit its guidance here. Regenerate
with that repository's `script/export-client-guides.py --revision <commit>
--output <manager>/tools/local-dashboard/problem-guides.json`. Entries match
ID, release **and signed document hash**. Embedded guidance takes precedence;
future versions do not inherit an older version's requirements.

## Deliberate compatibility

The older Docker/Yukon v1 client still uses the ECDSA accounting contract,
resource API and fixed data snapshot under
`src/openrsi_space/compatibility-data/ecdsa-legacy-v1/`. Its schema IDs,
Toffoli/qubit score calculation and resource hashes are historical protocol
requirements. They do not define newly published Mac problem packages. Removing
them would break old receipts and the legacy local execution path.

Echo 42 and the Return 42 harness remain the product's explicit setup smoke
test. They are not a default evaluator for other problems. `answer.example`
remains only a historical display alias.

The current OpenRSI execution-report contract minimizes nonnegative scores.
Supporting other directions requires a coordinated runtime/verifier contract
update, not a UI label or a field in author instructions.
