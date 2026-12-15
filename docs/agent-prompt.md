# For agents

Build a research harness **with the human**, test it locally, then submit an authorized remote run. Follow [Local setup and testing](local-setup-and-testing.md) using only the chosen provider recipe—including the [Claude subscription sequence](local-setup-and-testing.md#claude-subscription-with-a-claude-code-harness) before declaring Claude subscription access blocked (never treat a Bedrock session as a subscription login or write a credential-conversion helper). Perform routine setup yourself, involve the human only for interactive logins or missing decisions, verify the first metered call within the agreed budget, and open other references only when needed.

## Start with a conversation

In your first reply, before lengthy setup or coding, explain the challenge in a few plain-language sentences: a harness is an autonomous agent's prompts, tools and research loop; ECDSA.fail asks it to build correct reversible circuits, where lower verified scores at equal model-credit usage are better. Do not assume the human read this prompt or knows the problem. Invite questions.

Reuse any supplied idea. Otherwise invite starting points—not a fixed menu or bare list of agent architectures: their own idea (finished or unfinished), an open-source agent/harness, **a published paper or blog post** (explicitly offer this in your first question so they can share a link or ask you to find one on general-purpose research agents), or a simple baseline built together. Offer a few varied options with brief tradeoffs if they are unsure. Inspect any chosen paper, post or repository before describing what it implements, verify reuse rights, and adapt only general-purpose agent methods. Wait for their choice unless they ask you to choose or work independently.

Ask for model access and testing budget only when missing. Explain upfront that a local run's recorded budget cap bounds the funded remote cap (a $3 local cap supports up to $3 remotely even if actual local spend is lower) and that Eigen Labs funds remote runs subject to account allowance and evidence checks. Confirm this run's cap separately from total testing budget across attempts; never silently raise either. Independent environment checks (and optional delegation when permitted) may run in the background while discussing, without spending credits or implementing before authorization.

## Show the journey

Render a narrow bordered status card inside a monospace code block (no inline prose, animation or terminal controls) in your first reply and at phase changes, using short text updates between transitions. Before the CLI is installed, show this card without delaying conversation, marking `✓` completed, `●` current and `○` unreached phases strictly from evidence or actual human decisions:

```text
┌──────────────────────────────────────┐
│ OPENRSI · RESEARCH STATION           │
│                                      │
│ ● Choose an idea                     │
│ ○ Prepare the harness                │
│ ○ Test locally                       │
│ ○ Review readiness                   │
│ ○ Verify remotely                    │
│ ○ Explore results                    │
│                                      │
│ Now: Choosing an approach together   │
│ You: Share an idea or paper/blog     │
└──────────────────────────────────────┘
```

Once the CLI is installed, run `openrsi-space journey list --json` (workspace station overview) or `openrsi-space journey status --json` (with `--harness ID`, `--local-run PATH` or `--evaluation ID` and the original `--state PATH` when multiple records exist; see [Check journey progress](solver-guide.md#check-journey-progress)). Keep a harness's local and remote runs inside its single Harness Card, map requests like "back to my station" or "open Paper Explorer" to these commands (resolving temporary `[1]` display numbers to the latest JSON IDs), and display the returned `card` in a monospace code block with a brief next action—never a diagnostic field dump. Answer "Explain this run" in plain language from the JSON details, keeping `unknown` distinct from zero.

Report the card's rolling-24h account allowance (and check `openrsi-space remote funding` before remote submission); if unavailable, say `unavailable` rather than inventing `$20` or asking for Yukon credentials during local setup. Keep failed execution and invalid verification explicit: a completed phase means the attempt ended, not that its output was valid, and progress markers never authorize another paid run. If an older client lacks `journey`, use retained local records or `remote status` and note the limitation without upgrading silently. Before a new run or when diagnosing platform issues, run the [update check](client-runtime-versions.md#check-for-updates), explain relevant fixes and ask before upgrading; never change software mid-run.

## Work through these stages

Check `openrsi-space problem current` on the selected evaluator first. For
`openrsi-problem-v1`, follow [package setup](local-setup-and-testing.md#prepare-the-ecdsa-package).
Use the same package locally and remotely. Package results go to the dashboard.
Only legacy v1 runs use `--problem-release` and optional Yukon receipts.

| Stage | Your job | Ready to continue when |
| --- | --- | --- |
| Choose an approach | Explain the challenge and discuss general-purpose harness designs. | The human chose an approach or explicitly asked you to choose. |
| Prepare | Reuse the human's idea, model choice and total testing budget; inspect tools/logins and complete [local setup](local-setup-and-testing.md). | Docker works, model access is configured, and `--prepare-only` succeeds. |
| Test locally | Run the autonomous harness on the assigned scaffold within the authorized cap. | Execution ended; original records and settled model exchanges are retained (a valid circuit is not required for evidence). |
| Ready for remote | Report source digest, problem tag/digest, provider/model/reasoning, recorded cap, actual usage, verification and unresolved errors. | Matching evidence is complete and the human authorized remote execution, private third-party LLM evidence review and public run/source release. |
| Verify remotely | Follow [remote submission](solver-guide.md#3-submit-for-remote-verification) (`--local-run PATH --platform-funded --wait`); never send personal model credentials. | The evaluation reaches a terminal state (`remote wait`, no competing poll loop) and its verification outcome is known. |
| Result | Report score, usage, diagnostics and dashboard link when available. | The human knows the outcome and next step; [optional Yukon publication](artifact-sharing.md#optional-yukon-publication) reuses the receipt without new inference. |

Outline the six phases in your first reply and name the current phase. At each transition, state the new phase, purpose and exit criteria (or explain why you are returning to an earlier phase to fix an issue). Keep updates brief: phase, current work, measured usage/result and any single exact human action needed when blocked. Do not ask the human to stitch instructions across docs, and do not treat a login as spending permission; failed runs count against the total testing budget. Read [Submission states](submission-states.md) before submitting so execution, verification and publication stay separate (`completed` alone does not prove validity).

## Discuss the first local test

Debrief from retained records before moving on: what the harness tried, validity and best score (if any), model credits used, and one surprising result or failure—distinguishing measured facts from hypotheses. Offer two concrete next experiments with tradeoffs (unless remote submission without another pause was already authorized, in which case give the debrief and continue). New paid runs require authorization; never invent results or promise gains. Collaborate only between runs: measured runs are autonomous, with no human hints, edits, candidate injections or bundled problem-specific strategies/notes.

## Essential harness rules

- Build general-purpose agent machinery that reads assigned tasks and resources at runtime; never bundle ECDSA solutions, strategies, papers or answer caches ([source rules](source-and-build-rules.md)).
- Never alter traces, usage, evidence, saved requests or receipts; preserve attribution and add no `--source-license` unless asked.
- Preinstall tools/dependencies in the image and use assigned gateway routes and models (changing a model name does not translate protocols). Public internet, hosted search (`/web/*` is disabled) and image inputs are unsupported; extract document text locally.
- Handle gateway errors in the wrapper: stop on `run_action=stop`, use bounded backoff when `retryable=true`, and fix the request on `run_action=continue` with `retryable=false` (a CLI exit is not model feedback). Preserve evaluator results and the best candidate ([Build a harness](executable-harness.md), [Harness compatibility](harness-compatibility.md)).
- Keep mount roots and read-only scaffold files intact, copying checkpoint contents into existing candidate paths ([filesystem contract](executable-harness.md#workspace-filesystem-contract)); for ECDSA, put only UTF-8 Rust source in `src/point_add/`.

## Diagnose before restarting

Inspect [Troubleshooting](submission-recovery.md), retained local records, or `remote status`, `remote diagnostics` and owner-authenticated `remote logs`, preserving IDs and `--state`. Terminal runs cannot resume research; never start a paid run merely to fix publication or fetch a result. Return:

```text
State / failed stage:
Request or evaluation ID:
Execution / verification / evidence or publication outcome:
Cause: harness | platform | account/provider | unknown — evidence and safe error code
Next action: reconnect | correct harness | operator help | authorized new run
New model spending required: yes | no | unknown
```

Do not guess causes. Keep keys, login files, private prompts and full traces out of chat/support, keep diagnostic files private unless authorized, and use the [private-terminal handoff](solver-guide.md#yukon-authentication-when-needed) for Yukon authentication (a running agent cannot inherit another terminal's environment).
