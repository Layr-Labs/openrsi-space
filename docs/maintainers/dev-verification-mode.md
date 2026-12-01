# Dev verification mode

As of 2026-11-16, the dev service accepts new Mac attested executions only.
Production continues to support funded remote reruns.

This uses existing verifier controls; it does not remove legacy commands or data:

- Set `platform_funding.enabled` to `false` in dev's service authentication config.
  Keep personal remote model access disabled (`model_policy.enabled: false`).
- Call `JobStore.maintenance(True)` on the dev service state to prevent any new
  legacy evaluation job. This gate applies to `JobStore.create`; Mac challenge
  issuance and proof acceptance use the separate attested-execution store.
- Reload the dev service after changing authentication configuration. Check for
  active remote jobs first and let them finish before restarting.

Verify `/public/funding-policy` reports `enabled: false`, `/healthz` and `/readyz`
are healthy, and `/public/mac-runs` remains readable. Check new legacy job admission
is rejected without adding a job. Preserve existing authentication, problem
packages, approvals, challenges and accepted proofs. Do not pause or alter Mac
attestation configuration. No Mac app or VM rebuild is required.

For rollback, restore the prior funding flag and maintenance setting through the
same interfaces, then reload the service. Do not restore an old database: doing so
would discard newer challenges, proof counters or accepted results. Scope all
operations to dev; these settings are not a production release instruction.
