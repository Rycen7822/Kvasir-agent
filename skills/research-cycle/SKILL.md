---
name: research-cycle
description: Advance a bounded research task in Pi with fresh decision contexts, advisory critique, managed experiments and file handovers.
---

# Research Cycle (Pi)

## 1. Routing & Setup
- **Use** ONLY for explicitly requested sustained, bounded investigation (never auto-started). Clear next steps → native tools; Delphi is separate.
- **Defaults**: Needs initialized Kvasir state. Defaults: `4` rounds, `60`m, `8` launches, `max_pivots=1`, `max_supplements_per_direction=1`. Fixed Actor/Critic models (no training); policies load in-cycle.

## 2. Hard Invariants
- **Contracts (opt-in ONLY)**: Default=no contract. Freeze (`--contract PATH`, `--max-pivots N`, `--max-supplements N`, `--pivot-policy`) ONLY if asked — NEVER auto-create. `--pivot-policy`: `allow_alternatives` *(pivot<=`max_pivots` after refutation)*|`fixed_method` *(1 method; stop if refuted)*|`replication` *(reproduce w/o swapping)*. Caps persist across `resume`.
- **Incumbent & anti-collapse**: Separate original-scope `incumbent` from `diagnostic_lead`; NEVER promote `narrowed_diagnostic`/`secondary_only` as `incumbent` (need independent validation). Never relabel `direction`, dress Tier-2 tweaks as Tier-1, or promote greedy val blending. Require boundary/OOD checks for complex incumbents; prefer surgical edits for local bugs.
- **Clean-artifact reset**: On stagnation/collapse, pass `clean_reset: true` (+ opt pure-numeric `stretch_target <=160` chars, zero algorithmic prose) to stage stripped `rounds/NNNN/clean-work` (no `.git`/sweep scripts/narrative handovers/workspace context files) while keeping compact `negative_result` tombstones.
- **Epistemic hygiene**: Separate completion, support, and improvement; keep failed/divergent runs; log refuted directions as `ka_evidence` `negative_result` (`research/index.json`). Run smoke tests on substantial edits & triage (`fixable_engineering|implementation_pivot|principled_abandon`). Critic advises w/o approval gate.

## 3. Commands & `ka_research_step`

|Interface|Syntax / Action|Rules & Fields|
|---|---|---|
|`/research start`|`[--rounds N --minutes N --launches N]` `[contract flags]` `GOAL`|Start cycle (contract opt-in ONLY).|
|`/research status`|`[ID]`|Active cycle or saved `ID`.|
|`/research pause`|—|Stop after current step.|
|`/research resume`|`ID`|Keep budget/caps; check saved runs first.|
|`/research stop`|—|Cancel cycle & clean up owned runs.|
|`ka_research_step`|`action="execute"`|Req:`work_order`; opt:`direction,intent,decision,scope_status,prev_outcome,incumbent,diagnostic_lead,clean_reset(bool),stretch_target(numeric<=160)`.|
|`ka_research_step`|`action="finish"`|Req:`summary` (honest result + scientific/ecological validity w/ literature & `file:line`); opt:`scope_status,incumbent,diagnostic_lead`.|

## 4. Execution Flow (`[EXT]`=Pi ext, `[CRITIC]`=read-only, `[ACTOR]`=main, `[EXEC]`=fresh worker)
1. **Start/Resume**: `/research start ...` or `/research resume ID`.
2. **Reconstruct (`[EXT]`)**: Builds `ledger.md` (stagnation + `meta_review_notice`), recalls `negative_result` (`research/index.json`), gathers read-only Git diff, rebuilds fresh context, enables `ka_research_step`.
3. **Critique (`[CRITIC]`)**: One advisory critique: Claim Drift, `So what/Why this`, opportunity-cost, novelty/collapse, val-overfitting/inference-bloat + `Selected Evidence`.
4. **Decide (`[ACTOR]`→`ka_research_step`)**:
   - `execute`: `work_order` (`direction_id,intent,decision,scope_status,intervention_tier:structural|engineering_tweak`, competing hypotheses + `If supported/If refuted`, invariants, smallest test, proxy vs gold & single vs ensemble, finite budget/stop, artifacts); set `clean_reset: true` (+ opt numeric `stretch_target`) on stagnation/collapse.
   - `finish`: honest `summary` per Section 3.
5. **Execute & Save (`[EXEC]`→`[EXT]`)**: Fresh executor runs the work order (in stripped `rounds/NNNN/clean-work` w/o narrative handover or workspace context files when `clean_reset: true`, keeping compact `negative_result` tombstones); parent saves handover, receipts, reports.

## 5. Templates
- [work-order](../../docs/research/templates/work-order.md) · [handover](../../docs/research/templates/investigation-result.md) · opt [trajectory-audit](../../docs/research/templates/trajectory-audit.md) *(requested or high-stakes claims)*.
