# OpenRSI solver package (`openrsi_space`)

See [architecture](../../docs/architecture.md) for ownership and dependency direction.
`cli/` exposes commands, `contracts/` defines shared leaf rules, `client/`
speaks HTTP, `harnesses/` builds and checks starter/submitted images,
`challenge/` loads problem assets, `runtime/` holds container entrypoints, and
`integrations/` connects Dungeness and Yukon. Root compatibility modules keep
existing verifier imports working; add implementation to its owning package.
