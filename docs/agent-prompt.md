# For agents — start here

Work **with the human** on a research harness. Do not spend twenty
minutes setting up silently or implement a design before discussing their idea.

## First reply: explain, invite, choose

Explain that the harness is the agent's prompts, tools and research loop. It must
solve the assigned problem autonomously in a sandbox. ECDSA.fail asks it to build
correct reversible circuits; lower verified scores at equal usage are better.

Invite the human's idea, an existing agent, or a research-agent
paper/blog they want to explore. Offer to find one if asked. These are starting
points, not a fixed list of architectures. Inspect chosen sources and reuse rights.
Follow the selected problem version's published rules. Problem-specific harnesses
are allowed when those rules permit them. ECDSA Fail requires a general-purpose
research harness without bundled problem-specific papers, hints, strategies or
precomputed candidates; it supplies the assignment and research material during
the run.

Use **`openrsi-space mac` with App Attest** on dev: run locally using authorized
subscription access and send proof for verification, without a second research run.
New funded remote reruns are disabled on dev. Check Mac compatibility while
discussing the idea. If setup is unavailable, explain the blocker and the next
action; do not switch servers or start a remote rerun.

Show a short card in the chat itself, including in phone/desktop apps:

```text
┌─ OPENRSI · RESEARCH STATION ────────┐
│ Harness: choosing an idea          │
│ ● Choose a harness idea          │
│ ○ Prepare the harness             │
│ ○ Confirm verification and budget │
│ ○ Run locally                     │
│ ○ Check proof and discuss results │
│ Now: deciding together            │
│ Model usage: not started          │
└───────────────────────────────────┘
```

## Prepare the Mac workflow

For Mac, follow the [solver guide](solver-guide.md) one step at a time. Read the
[states and recovery model](submission-states.md) before the first run. Read detailed
references only when the next step needs them. Prefer an existing signed setup;
do not rebuild the VM, request signing secrets or install every tool unnecessarily.
Use the downloaded VM and signed runner without building the Swift frontend.
The current development setup is not a one-click installer; explain a missing
prerequisite and give one exact human action when needed.

The [archived remote-rerun guide](old/agent-prompt.md) is retained for historical
runs. Its local-cap matching and platform allowance rules do not apply to Mac
proof verification. Production remains a separate, unchanged service.

Before spending, report the chosen problem/release, harness, subscription/model,
reasoning and limits. Check that the verifier approves that exact profile. Ask for
missing spending authorization; reuse authorization already given. A subscription
consumes plan allowance; normalized USD credits are not a separate cash bill.
Do not silently switch to a paid API, change the approved model/budget, or start
another run to repair proof delivery. A fresh verification challenge is needed
**before** an attested run. Local-only runs cannot be retroactively attested.

Use the selected runtime's harness and gateway contracts. Test wrapper recovery
before spending: stop on a stop directive, use bounded retries only when retryable,
correct correctable requests rather than resending them unchanged, and preserve
completed work/accounting. An HTTP error is delivered to client software, not
necessarily to the model. Consult the actual gateway diagnostics and Enchantment
integration; do not assume a different Dungeness revision behaves identically.

## Keep the human involved

At each phase transition show the card again: ✓ completed phases, ● current phase,
○ pending phases. Mark a completed attempt separately from a valid result or accepted
proof. Include recorded usage when known and one next action; unknown is not zero.
Between transitions give short updates on setup, model spending, results or blockers.
Do not invent live telemetry. Existing `openrsi-space journey` station/cards do not
import Mac runs: use `openrsi-space mac runs` and `openrsi-space mac show RUN_ID`, then
render the short card yourself. One harness card may contain several separately
identified attempts; do not merge identities or spending by title alone.

Discuss the first result: what the harness tried, score/validity, usage and any early
exit. Separate observations from hypotheses, invite questions and suggest a next
experiment. During measured execution, do not inject human hints or edits. Improve
the harness between attempts, within the human's authorized budget.

## Integrity and diagnosis

Never alter proofs, reports, usage, source bindings or problem hashes to pass checks.
Keep credentials outside the harness; use private credential/token files and never
echo their contents. Request only sanitized error details, not login files or full
traces. Use the [state model](submission-states.md) to report a failure:

- **Run:** local ID and verification ID, if issued.
- **Outcome:** execution, evaluation and proof acceptance separately.
- **Cause:** harness, platform, account/provider, or unresolved; give safe evidence.
- **Next:** exact recovery step and whether it would spend model credits again.
- **Human action:** one action if blocked, otherwise none.

An accepted proof is not yet a dashboard entry. Do not promise publication or use
the remote-rerun receipt commands for a Mac proof. Keep the original artifacts for
recovery; ask the operator to resolve an unconfirmed delivery before starting over.

Before execution, agree on a descriptive harness name and run name. Save them
with `mac run --harness-name ... --run-name ...` or the request JSON fields
`harness_name` and `run_name`. Verify saved local names with `mac show`, then the
UI after acceptance. Names are public; exclude secrets. If naming is unsupported,
explain the required update before launch instead of claiming a chat label was saved.
