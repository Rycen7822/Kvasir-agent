---
name: research-cycle
description: Advance a bounded research task in Pi with fresh decision contexts, advisory critique, managed experiments and file handovers.
---

# Research cycle

Use this for an explicitly requested sustained investigation. Start with `/research start [--rounds N --minutes N --launches N] GOAL`. Defaults are four investigations, sixty minutes and eight managed experiment launch requests. The current project must already have research state. Installation and ordinary chat do not start a cycle.

The extension builds a compact cross-round ledger (`ledger.md`), tracks the protected `incumbent`, gathers a read-only Git diff summary, obtains one read-only critique with an explicit `Selected Evidence` manifest, rebuilds the main decision context, and enables `ka_research_step`. Choose `action=execute` with a complete `work_order` (plus optional `direction`, `intent`, and `incumbent`), or `action=finish` with an honest `summary`. A fresh executor handles each investigation and the parent saves its full handover and run receipts. Actor/Critic models are fixed; no decision-policy training occurs.

A work order states `direction_id`, `intent`, competing hypotheses separated (for costly runs), preserved design invariants (for structural changes), smallest useful investigation, proxy vs gold comparison conditions, finite budget/stopping condition, and requested artifacts. Require boundary/OOD checks before promoting complex or heuristic incumbents, prefer surgical edits when only localized errors remain, and watch for local-search stagnation across consecutive rounds. Keep execution completion, hypothesis support, and candidate improvement separate; preserve failed/divergent attempts. The critic advises without an approval gate. When useful, use the on-demand [work-order](../../docs/research/templates/work-order.md) and [handover](../../docs/research/templates/investigation-result.md) formats.

Use `/research status` for the active cycle, `/research status ID` for saved state, `/research pause` to stop after the current investigation, `/research stop` to cancel and request cleanup of owned experiments, and `/research resume ID` to continue a paused/interrupted cycle within its original budget. Resume checks saved experiment identities before launching anything. Final and intermediate reports are ordinary files under the project research directory; follow the paths returned by tools.

Use the normal native research tools outside this mode when the next action is already clear. Detailed Actor/Critic/Executor policies are loaded by the extension only during the cycle. Delphi remains a separate workflow.
