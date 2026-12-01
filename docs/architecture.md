# Architecture — attested local execution

```text
Human + coding agent → research harness
openrsi-space mac → Enchantment Python host → signed packages → measured local VM
Mac VM → harness + model gateway + publisher evaluation → report and proof
Review retained result → Enchantment Python host → authenticated dev verifier → acceptance
```

The Python host obtains a fresh verifier challenge before execution. Enchantment uses
dsmack for the measured VM, Apple/Guest Attest evidence and runtime isolation. The
VM runs the submitted harness, meters model calls and evaluates its candidate.
The hosted verifier checks the evidence against approved identities and exact
inputs, retains the account-owned result and enforces replay protection. It does
not repeat the research execution using the organizer's OpenRouter account.

| Component | Responsibility |
| --- | --- |
| `openrsi-space-dev` | User-facing Mac CLI and dashboard, signed catalog consumption, historical remote-run inspection and onboarding |
| `openrsi-problems` | Problem statements, resources, evaluator adapters and signed-release publishing |
| Enchantment | Python host API, package validation, VM execution, report/proof submission and local history |
| dsmack + approved VM | Measured execution and Apple/Guest Attest evidence |
| Dev verifier | Yukon dev authentication, challenges, approved profiles, proof validation and retained acceptances |
| Public Mac-results API | Accepted result summaries; excludes proof material and source bytes |

The signed `OpenRSIRunner.app` launches the VM and produces Apple attestation.
It is separate from the optional Swift frontend, which is not required. Host
configuration points to a compatible Enchantment checkout and existing assets;
updating this Python client path does not rebuild or re-sign either artifact.

Signed packages bind a problem release, resources and evaluator image to the
publisher. The runtime policy hash identifies the approved execution configuration;
it is not a credential or a run result. New problem packages do not inherently
require a new VM, but the verifier must approve the corresponding execution inputs.
Never treat a freshly downloaded public key as trusted without the approved app
configuration.

Problem statements, scaffolds, research evaluators and final build/score adapters
live in [openrsi-problems](https://github.com/Layr-Labs/openrsi-problems).
Its [publishing workflow](https://github.com/Layr-Labs/openrsi-problems/blob/main/docs/publishing.md)
prepares and signs inputs for the catalog. Enchantment consumes the resulting
packages through its generic interface. Solvers do not clone the problem-source
repository; existing signed catalog entries and approvals remain valid.

The older v1 CLI retains a generated snapshot under
`src/openrsi_space/compatibility-data/ecdsa-legacy-v1/` so offline clients and
historical receipts keep their exact inputs. Its `SOURCE.json` identifies the
source commit and file hashes. This snapshot is frozen compatibility data;
new problem authoring and publishing happen in `openrsi-problems`.

Model credentials remain with local trusted execution components and outside the
harness. Proof requests do not upload model login files or the entire workspace.
The browser manager retains attested results until the user chooses **Review and
submit**. That action sends the proof, report, manifest and exact harness ZIP;
the verifier stores the source privately and exposes accepted result summaries.
The local workspace and execution records remain sensitive; attestation is not
permission to publish them. Proof acceptance establishes the checked execution
under the approved policy, not a claim that every possible misuse was detected.

See [states and recovery](submission-states.md) for the lifecycle and
[Enchantment's architecture](https://github.com/Layr-Labs/enchantment/blob/main/docs/README.md)
for implementation boundaries.

## Historical remote-rerun workflow

New funded remote reruns are disabled on dev. Existing records retain the
[remote-rerun architecture](old/architecture.md):

```text
Local test/evidence → OpenRSI admission → fresh remote execution
→ independent verification → automatic dashboard → optional Yukon publication
```

That separate production route uses the `openrsi-space` CLI, Dungeness, platform funding and the
recorded-local-cap rule. Its station/card commands and publication receipts are
separate from Enchantment's proof records. Production behavior is unchanged.
