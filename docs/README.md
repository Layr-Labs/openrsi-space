# OpenRSI documentation

Start with local Docker development in the manager or the
[local/remote CLI guide](old/solver-guide.md). Remote admission depends on the
configured server. The Mac attestation guides describe an **optional experimental**
execution method; they are not prerequisites for importing or testing problems.

| Need | Guide |
| --- | --- |
| Give my coding agent the task | [For agents](agent-prompt.md) |
| Prepare and run on my Mac | [Solver guide](solver-guide.md) |
| Manage setup, problems, harnesses and runs in the browser | [Local dashboard](../tools/local-dashboard/README.md) |
| Understand progress or recover | [States and recovery](submission-states.md) |
| Understand the trust and execution boundaries | [Architecture](architecture.md) |
| Inspect a historical remote rerun | [Archived workflow](old/README.md) |

## Which documentation applies?

The current guides describe Enchantment: a signed problem package, measured local
execution, and server verification of its proof. App setup and the harness interface
are maintained in [Enchantment](https://github.com/Layr-Labs/enchantment/tree/main/docs).

`old/` preserves the local-evidence → remote-rerun workflow for existing clients.
Whether a server admits new remote runs is deployment configuration.
Its funding, provider-equivalence, Dungeness setup, station/card commands and
publication instructions apply to that route. Short forwarding pages preserve
existing links; they are not additional setup material to read.

Follow the selected problem version's published rules; the general-purpose harness
requirement applies to ECDSA Fail, not every problem. Preserve authentic evidence,
obtain spending authorization, and keep credentials out of harnesses and shared
diagnostics. Read each runtime's actual harness contract; the two interfaces are
not interchangeable.

[Client development](maintainers/development.md) ·
[Remote-rerun API](maintainers/remote-api.md)
