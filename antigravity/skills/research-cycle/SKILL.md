---
name: research-cycle
description: Advance a bounded sequential research task in Antigravity using Kvasir's MIRA and AI-Scientist-v3 workflow with fresh Executor subagents, read-only Critic curation, cross-round incumbent ledger, managed experiments, and durable file handovers.
---

# Research Cycle (Antigravity)

## 1. Routing, Storage & Roles
- **Use** ONLY for an explicitly requested sustained, bounded investigation (ordinary chat never starts a cycle). Precondition: initialized Kvasir research state (`Kvasir-agent/research.yaml`). Defaults: `4` rounds, `60` min, `8` distinct managed experiment launch requests. Delphi remains a separate workflow (pause/finish and hand off by file paths for branching multi-agent exploration).
- **State layout**: Managed by `ka_research_cycle` on MCP server `kvasir-agent_core` under `<project>/Kvasir-agent/research/cycles/c_ID/`, matching Pi v1 (`state.json`, `task.md`, `ledger.md`, `rounds/NNNN/{observation,assessment,work-order,artifact,result}.md`, `report.md`).
- **Roles (read policy docs on demand before starting)**:
  - **`[ACTOR]` Main Agent** ([actor.md](file://{{KVASIR_SOURCE_ROOT}}/policies/actor.md)): Owns `ka_research_cycle` transitions, writes `work-order.md` or calls `finish`, protects `incumbent`, and does NOT silently edit experiment code or launch runs from the outer loop. Decide from `observation_path`, `ledger_path`, `assessment_path`, and run receipts (not stale chat history).
  - **`[CRITIC]` Read-Only Subagent** ([critic.md](file://{{KVASIR_SOURCE_ROOT}}/policies/critic.md)): Fresh `invoke_subagent(TypeName="research", Role="Research Critic", ...)` on `observation_path` (includes `task.md`, `ledger.md`, read-only Git summary, run receipts) + project paths; writes concise advisory assessment (incl. `## Selected Evidence`) to `assessment_path`; no approval gate.
  - **`[EXEC]` Fresh Subagent per Round** ([executor.md](file://{{KVASIR_SOURCE_ROOT}}/policies/executor.md)): Define once via `define_subagent` (`EnableWriteTools: true`, `EnableMCPTools: true`, executor policy) or fresh `invoke_subagent(TypeName="self", ...)`; pass `work_order_path`, `artifact_path`, `project`, current `incumbent`, remaining launch budget, and `request_key_prefix` (e.g. `c_ID-r0001-`). Wait via reactive wakeup; never poll.

## 2. Hard Invariants
- **Contract modes (opt-in ONLY) & resume safety**: Default is **no contract** (rapid flexible iteration). Pass frozen `contract` (`primary_prediction`, `strongest_comparator`, `success_criterion`, `falsification_criterion`, `pivot_policy`, `max_pivots`, `max_supplements_per_direction`, `backup_directions`) ONLY when the user explicitly requests freezing a target contract in natural language — NEVER auto-create one. Choose `pivot_policy`: `allow_alternatives` *(default when contract enabled: pivot within `max_pivots` to backup/alternative methods after fair refutation)* | `fixed_method` *(stay on 1 method; blocks auto-pivot — stop honestly if refuted)* | `replication` *(reproduce/verify an existing method without swapping methods)*. `resume` never resets budget or pivot/supplement counts; inspect `requests`, `incumbent`, `pivots_used`, `supplements_by_direction`, and `ledger_path` first; never silently rerun an interrupted experiment.
- **Incumbent, scope & anti-collapse**: Pass `incumbent` ONLY for verified original-scope improvement; record `narrowed_diagnostic`/`secondary_only` findings via `diagnostic_lead` (narrowed/diagnostic claims require a new falsifiable prediction + `independent_validation_run_ids`). Guard against claim drift / vacuous scope narrowing, novelty miscalibration, exploration collapse, validation-set blending overfitting, direction relabeling, proxy shortcuts, invariant violations, and boundary/OOD overfitting. Keep execution completion, hypothesis support, and candidate improvement separate; distinguish iterative proxy signals from held-out gold confirmation and standalone single-model performance from ensembles/inference multipliers; preserve negative/divergent results as valid outcomes.
- **Execution hygiene**: `[EXEC]` MUST use `ka_experiment` (never detached background bash jobs) with `idempotency_key` prefixed by `request_key_prefix`, respect `remaining_launches`, query `ka_research_status` until terminal or budget stop, run quantitative smoke tests on substantial changes, and triage failures (`fixable_engineering`|`implementation_pivot`|`principled_abandon`).

## 3. `ka_research_cycle` Actions (`project`, `action` on `kvasir-agent_core`)

|`action`|Required|Optional|Behavior & Key Returns|
|---|---|---|---|
|`start`|`goal`|`rounds`(4),`minutes`(60),`launches`(8),`contract`|Creates cycle; returns `known_negative_results`. `contract` user-requested ONLY.|
|`resume`|`cycle_id`|—|Resumes within original budget/caps; returns `requests`,`incumbent`,`pivots_used`,`supplements_by_direction`,`ledger_path`.|
|`status`|—|`cycle_id`|Read cycle state anytime (omit `cycle_id` to list).|
|`prepare_round`|`cycle_id`|—|Builds `observation_path` (embeds `contract`, recalled `negative_result`, `meta_review_notice`); returns paths, `request_key_prefix`, `incumbent`, `diagnostic_leads`, `remaining_pivots`, `stagnation_warning`, `meta_review_notice`, `budget_exhausted`.|
|`record_round`|`cycle_id`,`summary`|`direction`,`intent`,`decision`,`scope_status`,`outcome`,`metric`,`incumbent`,`diagnostic_lead`,`assessment_path`,`work_order_path`,`artifact_path`,`request_keys`,`run_ids`|Appends `ledger.md`; updates original-scope `incumbent` or `diagnostic_lead`.|
|`pause`|`cycle_id`|`reason`|Pauses cycle cleanly between rounds.|
|`stop`|`cycle_id`|`reason`|Stops cycle and cancels tracked runs via `ka_experiment`.|
|`finish`|`cycle_id`,`summary`|`scope_status`,`incumbent`,`diagnostic_lead`|Finalizes cycle and writes `report_path`.|

## 4. Execution Flow (`[CYCLE]`=`ka_research_cycle`, `[FILE]`=local file)
1. **Start/Resume**: `[CYCLE]` `start` (inspect `known_negative_results` before Round 1) or `resume` (inspect saved state before launching).
2. **Prepare**: `[CYCLE]` `prepare_round`. If `budget_exhausted` → stop & report saved `report.md`. Record returned paths, prefix, and warnings.
3. **Critique**: `[CRITIC]` Run fresh `research` subagent on `observation_path` (Claim Drift, `So what / Why this`, Opportunity-Cost `Would you still pursue?`, Novelty Calibration / Exploration-Collapse / Validation-Overfitting & Inference-Bloat, stagnation/proxy checks, up to 8 `## Selected Evidence` files) → `[FILE]` save to `assessment_path`; read only cited snippets needed.
4. **Decide (`[ACTOR]`)**:
   - When `meta_review_notice` fires (`budget >=50%` or `>=2` consecutive `refine_incumbent` rounds), explicitly check exploration collapse, unacted-on insights from failed runs, untried Tier-1 structural hypotheses, or revisiting literature before another incremental tweak.
   - **Finish** (`stop_inconclusive`/`stop_refuted`/completed): include **Scientific / Ecological Validity & Provenance** note (domain grounding beyond proxy metrics + literature & `file:line`) in `summary`; optionally run read-only `[CRITIC]` using [trajectory-audit.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/trajectory-audit.md) when requested or before high-stakes claims → `[CYCLE]` `finish` → report `report_path`.
   - **Execute** (`continue`, decisive `supplement` `<=1`/direction, fair-falsification `pivot` within `max_pivots`/`pivot_policy`): `[FILE]` write `work_order_path` using [work-order.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/work-order.md) (`direction_id`, `intent`, `decision`, `scope_status`, `intervention_tier`: `structural|engineering_tweak`, competing hypotheses + pre-registered `If supported / If refuted` branches, preserved design invariants, proxy vs gold & single-model vs ensemble conditions, boundary/OOD checks, finite budget/stopping condition, requested artifacts).
5. **Execute**: `[EXEC]` Launch fresh subagent with `work_order_path`, `artifact_path`, `request_key_prefix`, `incumbent`, remaining launch budget, and [investigation-result.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/investigation-result.md). Write fail → `[FILE]` parent saves full reply to `artifact_path`.
6. **Record & Loop**: `[CYCLE]` `record_round`. When a direction is fairly refuted or pivoted away from, register a `ka_evidence` `negative_result` record for cross-cycle recall. Loop to Step 2 until finished, paused, stopped, or budget-limited.
