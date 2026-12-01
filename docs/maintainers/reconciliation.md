# Shared client and experimental Mac execution

The manager, local Docker runs, harness contracts, problem discovery and source
registration are shared client features. Mac proof submission is an optional
execution method, exposed by the verifier under `/experimental/mac/`. The
`openrsi-space mac` command and Mac verification UI remain available and explicitly
experimental; they delegate execution and proof transport to Enchantment.

The configured verifier origin stays unchanged. Update its experimental router
before updating the Enchantment host. Older hosts can use the server's temporary
`/v1` compatibility aliases against the same stored challenges and results.
This client does not choose a different server or retry submissions automatically.
Enabling an experimental endpoint does not approve a runtime or problem release.

## Source ownership

Author problems in `Layr-Labs/openrsi-problems`: new contributions normally begin
in `beta/<id>/` with its authoring skill and source PR. The manager preserves an
existing registered folder even if new-import defaults change.

`src/openrsi_space/compatibility-data/ecdsa-legacy-v1` is a generated, frozen
snapshot for existing CLI/verifier contracts. Its `SOURCE.json` binds the source
revision and file hashes. It is not a second authoring location and must not
refresh automatically with the signed problem catalog.

## Reconciled baseline

The client repositories have separate Git histories. This reconciliation ports
production behavior from `3860f0b194afcce7d3c3455cfddfdc222bf7ab7b` onto dev
`16e4c880d8f734758f3dc54e2dc4341d94a6b50b`:

- Preserve Google/Vertex and xAI access boundaries, provider retirement, model
  pricing and supported `none` reasoning settings.
- Preserve settled provider-error evidence alongside successful model exchanges.
- Keep the production Dungeness default pin and dev's explicit revision support.
- Retain production regression tests and dev's manager, stock harness, problem
  project and installed-package checks.

Deployments still select their own server, runtime pins and funding configuration.
The production client retains its benchmark workflow endpoint and historical
`verification.json`; these environment-specific files are not copied from dev.
Reconciling source does not deploy services, publish problems or enable Mac
attestation. Run `make check` before proposing either repository update.
