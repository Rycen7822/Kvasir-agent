---
name: research-cycle
description: Advance a bounded research task in Pi with fresh decision contexts, advisory critique, managed experiments and file handovers.
---

# Research Cycle (Pi)

## 1. Routing & Setup
- **Use** ONLY for an explicitly requested sustained, bounded investigation (never auto-started by chat/install). Clear next steps → native tools; Delphi is separate.
- **Precondition & defaults**: Requires initialized Kvasir research state. Defaults: `4` rounds, `60` min, `8` launch requests, `max_pivots=1`, `max_supplements_per_direction=1`. Fixed Actor/Critic models (no policy training); detailed Actor/Critic/Executor policies load only in-cycle.

## 2. Hard Invariants
- **Opt-in contract**: Pass `--contract PATH`, `--max-pivots N`, `--max-supplements N`, or `--pivot-policy allow_alternatives|fixed_method|replication` ONLY when the user explicitly requests freezing a target contract — NEVER auto-create one. `pivot`/`supplement` limits persist across `resume`.
- **Incumbent, scope & anti-collapse**: Track original-scope `incumbent` separately from `diagnostic_lead`; NEVER promote `narrowed_diagnostic`/`secondary_only` wins as original-target `incumbent` (narrowed support needs independent validation runs). Never relabel `direction` to mask stagnation, dress Tier-2 tweaks as Tier-1 breakthroughs, or promote greedy validation blending. Require boundary/OOD checks before promoting complex incumbents; prefer surgical edits for localized errors.
- **Epistemic & execution hygiene**: Keep execution completion, hypothesis support, and candidate improvement separate; preserve failed/divergent attempts; record refuted directions as `ka_evidence` `negative_result` records (recalled from `research/index.json`). Run quantitative smoke tests on substantial changes & triage failures (`fixable_engineering`|`implementation_pivot`|`principled_abandon`). Critic advises without an approval gate.

## 3. Commands & `ka_research_step`

|Interface|Syntax / Action|Rules & Fields|
|---|---|---|
|`/research start`|`[--rounds N --minutes N --launches N]` `[contract flags]` `GOAL`|Start cycle (contract flags opt-in ONLY).|
|`/research status`|`[ID]`|Active cycle or saved `ID`.|
|`/research pause`|—|Stop after current investigation.|
|`/research resume`|`ID`|Continue w/ original budget/caps; checks saved experiment IDs first.|
|`/research stop`|—|Cancel cycle & request cleanup of owned runs.|
|`ka_research_step`|`action="execute"`|Req:`work_order`; opt:`direction`,`intent`,`decision`,`scope_status`,`prev_outcome`,`incumbent`,`diagnostic_lead`.|
|`ka_research_step`|`action="finish"`|Req:`summary` (honest result + scientific/ecological validity note w/ literature & `file:line` provenance); opt:`scope_status`,`incumbent`,`diagnostic_lead`.|

## 4. Execution Flow (`[EXT]`=Pi ext, `[CRITIC]`=read-only, `[ACTOR]`=main turn, `[EXEC]`=fresh worker)
1. **Start/Resume**: `/research start ...` or `/research resume ID`.
2. **Reconstruct (`[EXT]`)**: Builds cross-round `ledger.md` (stagnation + budget/refine-streak `meta_review_notice`), recalls `negative_result` records from `research/index.json`, gathers read-only Git diff summary, rebuilds fresh decision context, enables `ka_research_step`.
3. **Critique (`[CRITIC]`)**: One read-only advisory critique: Claim Drift, `So what / Why this`, opportunity-cost, novelty calibration, exploration-collapse, validation-overfitting/inference-bloat checks + `Selected Evidence`.
4. **Decide (`[ACTOR]` → `ka_research_step`)**:
   - `execute`: complete `work_order` (`direction_id`, `intent`, `decision`, `scope_status`, `intervention_tier`: `structural|engineering_tweak`, competing hypotheses + pre-registered `If supported / If refuted` branches for costly runs/supplements, preserved design invariants, smallest useful investigation, proxy vs gold & single-model vs ensemble conditions, finite budget/stopping condition, requested artifacts).
   - `finish`: honest `summary` per Section 3.
5. **Execute & Save (`[EXEC]` → `[EXT]`)**: Fresh executor runs the bounded investigation; parent saves full handover, run receipts, and reports under the project research dir (follow tool-returned paths).

## 5. On-Demand Templates
- [work-order](../../docs/research/templates/work-order.md) · [handover](../../docs/research/templates/investigation-result.md) · optional pre-release [trajectory-audit](../../docs/research/templates/trajectory-audit.md) *(only when requested or finalizing high-stakes claims)*.
