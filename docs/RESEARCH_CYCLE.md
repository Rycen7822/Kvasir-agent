# Bounded research in Pi

The extension uses the active Pi session as the Actor, obtains one advisory Critic assessment in a separate read-only SDK session, and executes each investigation in a fresh SDK session. This is a sequential research workflow inspired by MIRA. Actor and Critic use the selected Pi model and thinking level; there is no training, weight update or learned value function. The loop is independent of Delphi.

## Commands

| Command | Effect |
| --- | --- |
| `/research start [--rounds N --minutes N --launches N] [--contract PATH --max-pivots N --max-supplements N --pivot-policy ...] GOAL` | Explicitly start; defaults: 4 rounds, 60 min, 8 launch requests, no frozen contract (add contract flags ONLY when user explicitly asks) |
| `/research status [ID]` | Inspect current or saved cycle state (includes `stagnation_warning` and `meta_review_notice`) |
| `/research pause` | Finish the current investigation and stop before another decision |
| `/research stop` | Cancel model work and request cleanup of this cycle's managed experiments |
| `/research resume ID` | Explicitly resume a paused/interrupted cycle within the original budget and pivot/supplement counts |

**Choosing contract mode & `pivot_policy`**:
- **Default (no contract)**: Best for rapid exploratory iteration where you want freedom to adjust direction interactively (pivots and supplements are tracked without hard caps, while narrowed-scope incumbent guards remain active); never auto-create a contract without explicit user request.
- **Opt-in frozen contract** (`--contract PATH` / `--pivot-policy ...`): Use when you want hard guardrails against scope-narrowing and runaway method switching:
  - `allow_alternatives` *(default when contract enabled)*: stay on the primary method until fairly refuted, then allow up to `max_pivots` (default `1`) to backup/alternative methods.
  - `fixed_method`: stay strictly on one method (blocks automatic pivots; stop honestly if refuted).
  - `replication`: reproduce/verify an existing method or result without substituting a different method.

Start/resume require Pi to be idle and the project to have existing evidence state. A finished, stopped or budget-limited cycle cannot be resumed. Installation and ordinary chat never start a loop. A failed model call produces a partial handover; the loop does not retry it indefinitely. A missing Actor decision pauses the cycle. Critic failure is advisory and allows an evidence-based decision; file/state failures interrupt and restore the ordinary tool set.

## Context and tools

At start/resume, the request context filter removes earlier conversation history and substitutes the goal, constraints, current incumbent, compact cross-round ledger (`ledger.md`), read-only Git workspace diff summary, bounded prior handover excerpt, actual run receipts, critique, and selected original read snippets. After each investigation, a Pi retain-none compaction checkpoint persists that reconstructed observation and continues the same main session. Pi system instructions and project instructions retain their normal authority. The full conversation remains in the session log; it is not replayed into each decision. New user instructions become part of the saved task. Include all required constraints in the explicit start goal; older conversation is not automatically converted into new instructions.

The main Actor has only `ka_research_step` and `read` during research, so it chooses a bounded work order (with optional `direction`, `intent`, and `incumbent` updates) or finishes. The Critic has read/grep/find/ls and no experiment or write tools, receives a bounded read-only Git change summary from the host, and emits an explicit `## Selected Evidence` file manifest so the outer loop loads those exact excerpts instead of truncating blindly by read order. The Executor has ordinary coding/file tools plus the four domain tools, without recursively loading extensions, skills or another outer loop. The extension restores the main session's previous active tools on pause, stop, completion or interruption.

Critic selection and evaluation are combined in one call. Original excerpts come from actual `read` tool results; the Critic's prose is labeled separately. Reports and full materials remain available by path. Large handovers are excerpted with their full path. This is task-scoped research state, with no general memory injection.

## Experimental method

Work orders state the question, competing explanation/hypothesis, smallest useful investigation, comparison conditions, finite budget and deliverable. Apply AI-Scientist-v3's single-path methods when useful:

1. Save an explicit hypothesis and file deliverable.
2. Separate execution/delivery, hypothesis support and candidate improvement.
3. Adjust the next question from actual results within finite round/time/launch budgets.
4. Save a full handover and rebuild context at the round boundary.
5. Preserve dataset/split, sampling/voting, inference budget and tuning conditions for comparisons; separate iterative **proxy** feedback from held-out **gold** confirmation; require structural/architecture changes to name preserved invariants and pass a small runnable/validity check before full spend.
6. Require costly experiments to name the competing hypotheses they separate; test boundary/OOD behavior before promoting candidates with added free parameters or boundary constants; prefer minimal surgical repair over broad rebuilds when only 1–2 localized errors remain; use limited confirmation or a minimal single-factor control when warranted, then explain a fixed candidate without silently optimizing it.
7. Preserve negative results, failures, divergent seeds, missing data and limitations as valid outcomes; flag local-search stagnation when 2+ consecutive rounds make no original-scope incumbent progress, emit deterministic `meta_review_notice` at `>=2` consecutive `refine_incumbent` rounds or `>=50%` budget midpoint to catch exploration collapse, and run the optional read-only [trajectory audit](research/templates/trajectory-audit.md) only when requested or before finalizing high-stakes claims.

These are decision aids rather than mandatory experiment stages. No mandatory scientific approval gate, repeated evidence-fixing loop or content checksum is introduced. A complete process can refute a hypothesis or fail to improve a candidate.

## Files, recovery and cleanup

Each cycle lives at `<project>/Kvasir-agent/research/cycles/c_ID/`. `state.json` contains the writer-owned control state, budgets, optional `incumbent` anchor, cross-round `ledger` entries, and owned experiment request/run identities; `task.md` contains the goal and user updates; `ledger.md` holds the compact cross-round table of directions, outcomes, metrics, git refs, and current incumbent. Each round saves `work-order.md`, `assessment.md`, `observation.md`, the Executor's `artifact.md`, the parent's `result.md`, and an SDK session log. `report.md` records completion or budget exhaustion (including the final incumbent and ledger when present). The parent retains the complete reply if an artifact is unavailable. No content hashes are used.

A cycle lock prevents two processes from writing the same cycle. Switching, forking or navigating the Pi session interrupts the loop and drains its work before releasing ownership; resumption is explicit. New launch identity is saved before calling the experiment service; retries reuse the same request key and saved run. Resume recovers receipts from all saved requests, including runs older than the project summary's last five, and never silently reruns an interrupted investigation. The original deadline is preserved, including paused time.

Managed experiments retain their independent timeout/process cleanup. `/research stop` requests stop only for owned run IDs; a cancelling receipt is not proof of termination. An abrupt host kill may leave an independent experiment running until its declared timeout; resume first observes existing identities. Ordinary shell/file tools are not an operating-system sandbox, so the policy requires long-running experiments to use `ka_experiment`.
