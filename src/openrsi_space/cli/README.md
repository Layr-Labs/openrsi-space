# CLI

`parser.py` defines command arguments. `commands.py` dispatches to the client,
harness tools and integrations. `openrsi_space.cli:main` remains the installed entrypoint;
keep protocol and execution logic in their owning modules.

Problem sources come directly from `Layr-Labs/openrsi-problems`:

```sh
openrsi-space problem sync
openrsi-space problem list
openrsi-space problem sync --include-beta
openrsi-space problem pull consensus-fast-full --output ./consensus-fast
openrsi-space problem list --server
```

Sync discovers stable sources under `problems/` by default. Add `--include-beta`
to also discover `beta/`. It resolves `--ref` (default `main`) to an exact commit
and preserves earlier source snapshots. It downloads inert source; it does not build evaluators, run models or
approve remote execution. Pull creates an editable copy and reports the matching
authoring tools checkout. Existing output directories are never overwritten.

`list` and `show` use the synced local inventory. Before the first sync, `list`
shows the installed legacy ECDSA contract with a sync instruction. `list --server`
queries `/public/problems`: `problems` contains executable contracts and optional
`sources` records repository discovery/preparation status. Only a listed executable
contract can be submitted remotely. The legacy ECDSA `clone`, `setup`, `check` and
`current` commands retain their existing meanings.
