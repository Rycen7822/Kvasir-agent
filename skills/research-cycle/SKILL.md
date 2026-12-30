---
name: research-cycle
description: Advance a bounded research task in Pi with fresh decision contexts, advisory critique, managed experiments and file handovers.
---

# Research Cycle (Pi)

## 1. Routing & Setup
- **Use** ONLY for explicitly requested sustained, bounded investigation (never auto-started). Clear next steps → native tools; Delphi is separate.
- **Defaults**: Needs initialized Kvasir state. Defaults: `4` rounds, `60`m, `8` launches, `max_pivots=1`, `max_supplements_per_direction=1`. Fixed Actor/Critic models; policies load in-cycle.

## 2. Hard Invariants
- **Contracts (opt-in ONLY)**: Default=no contract. Freeze (`--contract`, `--max-pivots`, `--max-supplements`, `--pivot-policy`) ONLY if asked — NEVER auto-create. `--pivot-policy`: `allow_alternatives`|`fixed_method`|`replication`. Caps persist across `resume`.
- **Incumbent, co-evolution & anti-collapse**: Separate confirmed original-scope `incumbent` (`confirmation_run_ids` opt; never directly from `replayed` runs), unconfirmed `screening_lead`, and narrowed `diagnostic_lead`; NEVER promote `narrowed_diagnostic`/`secondary_only` as `incumbent`. Never relabel `direction`, dress Tier-2 tweaks as Tier-1, or promote greedy val blending. Periodically run `intent="challenge_probe"` and cheap mechanism probes before sweeps; prefer surgical edits for local bugs.
- **Clean-artifact reset**: On stagnation/collapse, pass `clean_reset: true` (+ opt pure-numeric `stretch_target <=160` chars, zero prose) to stage stripped `rounds/NNNN/clean-work` while keeping compact `negative_result` tombstones.
- **Methodology & epistemic hygiene**: Separate completion, support, and improvement; guard validation-reuse contamination, verify estimand/quantifier order, keep censored/timed-out/failed runs in denominator, separate search vs eval compute, treat honest `inconclusive` as valid, and log refuted directions as `negative_result` via [research records](../../docs/RESEARCH_RECORDS.md) (inspect via `ka_evidence` `check`). Smoke-test substantial edits & triage (`fixable_engineering|implementation_pivot|principled_abandon`).

## 3. Commands & `ka_research_step`

|Interface|Syntax / Action|Rules & Fields|
|---|---|---|
|`/research start`|`[--rounds N --minutes N --launches N]` `[contract flags]` `GOAL`|Start cycle (contract opt-in ONLY).|
|`/research status`|`[ID]`|Active cycle or saved `ID`.|
|`/research pause`|—|Stop after current step.|
|`/research resume`|`ID`|Keep budget/caps; check saved runs first.|
|`/research stop`|—|Cancel cycle & clean up owned runs.|
|`ka_research_step`|`action="execute"`|Req:`work_order`; opt:`direction,intent(incl. challenge_probe),decision,scope_status,prev_outcome(incl. inconclusive),incumbent(opt confirmation_run_ids),screening_lead,diagnostic_lead,clean_reset,stretch_target`.|
|`ka_research_step`|`action="finish"`|Req:`summary` (honest result + scientific validity w/ literature & `file:line`); opt:`scope_status,incumbent,diagnostic_lead`. Writes `report.md` + `claim-map.json`.|

## 4. Execution Flow (`[EXT]`=Pi ext, `[CRITIC]`=read-only, `[ACTOR]`=main, `[EXEC]`=fresh worker)
1. **Start/Resume**: `/research start ...` or `/research resume ID`.
2. **Reconstruct (`[EXT]`)**: Builds `ledger.md` (stagnation + `meta_review_notice`, incl. unchallenged-incumbent `challenge_probe` prompt), recalls `negative_result`, gathers Git diff, rebuilds fresh context.
3. **Critique (`[CRITIC]`)**: One advisory critique: Claim Drift, `So what/Why this`, opportunity-cost, novelty/collapse, empirical methodology hygiene (val-reuse, estimand, censoring, compute split, `inconclusive`/`challenge_probe`) + `Selected Evidence`.
4. **Decide (`[ACTOR]`→`ka_research_step`)**:
   - `execute`: `work_order` (`direction_id,intent,decision,scope_status,intervention_tier`, competing hypotheses + `If supported/If refuted`, invariants, mechanism probe before sweep, proxy vs gold & single vs ensemble, budget/stop, artifacts); use `challenge_probe` or `clean_reset: true` when triggered.
   - `finish`: honest `summary`→saves `report.md` + `claim-map.json` (verifiable via `ka_evidence` `target:"claim_map"`).
5. **Execute & Save (`[EXEC]`→`[EXT]`)**: Fresh executor runs the work order; parent saves handover, receipts, reports.

## 5. Templates
- [work-order](../../docs/research/templates/work-order.md) · [handover](../../docs/research/templates/investigation-result.md) · opt [trajectory-audit](../../docs/research/templates/trajectory-audit.md).
