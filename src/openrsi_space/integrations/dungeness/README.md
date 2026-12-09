# Dungeness integration

`local.py` coordinates local runs; `agent.py` installs the executable harness;
`managed_runtime.py` owns the tested default revision and atomic download cache;
explicit `--dungeness` checkouts remain user-managed. `runtime_contract.py` checks required capabilities (`legacy.py` recognizes older
pins); `providers.py` queries route availability through the runtime CLI;
`diagnostics.py` summarizes local outcomes without echoing raw model or log
bodies. Assigned challenge resources are assembled in `challenge/`.
