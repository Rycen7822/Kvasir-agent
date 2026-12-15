---
name: research-cycle
description: Advance a bounded sequential research task in Antigravity using Kvasir's MIRA and AI-Scientist-v3 workflow with fresh Executor subagents, read-only Critic curation, cross-round incumbent ledger, managed experiments, and durable file handovers.
---

# Kvasir Research Cycle (Antigravity)

Use this skill for an explicitly requested sustained, bounded investigation (defaults: 4 rounds, 60 minutes, 8 distinct managed experiment launch requests). The target project must already have initialized Kvasir research state (`Kvasir-agent/research.yaml`). Ordinary chat never starts a cycle automatically.

Cycle state is persisted via `ka_research_cycle` on MCP server `kvasir-agent_core` under `<project>/Kvasir-agent/research/cycles/c_ID/`, keeping the same v1 layout (`state.json`, `task.md`, `ledger.md`, `rounds/NNNN/{observation,assessment,work-order,artifact,result}.md`, `report.md`) as Pi.

## Roles in Antigravity

Read the role policies on demand before starting:
- Actor policy: [actor.md](file://{{KVASIR_SOURCE_ROOT}}/policies/actor.md)
- Critic policy: [critic.md](file://{{KVASIR_SOURCE_ROOT}}/policies/critic.md)
- Executor policy: [executor.md](file://{{KVASIR_SOURCE_ROOT}}/policies/executor.md)

Map Kvasir's three roles to Antigravity native primitives:
1. **Actor (Main Agent)**: Owns `ka_research_cycle` state transitions, writes each round's `work-order.md` (or calls `finish`), protects the recorded `incumbent`, and does not silently edit experiment code or launch runs directly from the outer loop. Base each decision on the reconstructed `observation_path`, `ledger_path`, `assessment_path`, and actual run receipts rather than replaying stale chat history.
2. **Critic / Evidence Curator (Read-Only Subagent)**: Launch a fresh `research` subagent via `invoke_subagent(TypeName="research", Role="Research Critic", ...)` with the read-only critic policy, `observation_path` (which already contains `task.md`, `ledger.md`, read-only Git summary, and run receipts), and project paths. Save its concise advisory assessment (including `## Selected Evidence`) to `assessment_path`. The critic advises without an approval gate.
3. **Executor (Fresh Subagent per Round)**: Define a worker type once via `define_subagent` (with `EnableWriteTools: true`, `EnableMCPTools: true`, and the executor policy) or invoke a fresh `self` subagent via `invoke_subagent` for each investigation. Pass the exact `work_order_path`, `artifact_path`, `project`, current `incumbent`, remaining launch budget, and `request_key_prefix` (e.g. `c_ID-r0001-`). Wait via reactive wakeup; do not poll.

## Step-by-step loop

1. **Start or Resume**:
   - New cycle: call `ka_research_cycle(project=..., action="start", goal=..., rounds=4, minutes=60, launches=8)`. Pass optional frozen `contract` (`primary_prediction`, `strongest_comparator`, `success_criterion`, `falsification_criterion`, `pivot_policy`, `max_pivots`, `max_supplements_per_direction`, `backup_directions`) **ONLY when the user explicitly requests freezing a target contract in natural language** — never auto-create one without user request. Inspect any recalled `known_negative_results` before designing Round 1.
   - Resume paused/interrupted cycle: call `ka_research_cycle(project=..., action="resume", cycle_id=...)` and inspect returned `requests`, `incumbent`, `pivots_used`, `supplements_by_direction`, and `ledger_path` before launching anything new (`resume` never resets budget or pivot/supplement counts); never silently rerun an interrupted experiment.
   - Check status anytime: `ka_research_cycle(project=..., action="status", cycle_id=...)`.
2. **Prepare Round (Reconstruct Observation)**:
   - Call `ka_research_cycle(project=..., action="prepare_round", cycle_id=...)`. If `budget_exhausted` is true, stop and report the saved `report.md`.
   - Record the returned `observation_path` (which embeds any frozen `contract`, recalled project `negative_result` memory, and any `meta_review_notice`), `ledger_path`, `assessment_path`, `work_order_path`, `artifact_path`, `result_path`, `request_key_prefix`, `incumbent`, `diagnostic_leads`, `remaining_pivots`, `stagnation_warning`, and `meta_review_notice`.
3. **Read-Only Critique & Evidence Selection**:
   - Invoke `research` subagent on `observation_path` to run Claim Drift, `So what / Why this`, Opportunity-Cost (`Would you still pursue?`), Novelty Calibration / Exploration-Collapse / Validation-Overfitting & Inference-Bloat, and stagnation/proxy-risk checks, select up to 8 key original evidence files (`## Selected Evidence`), and return one advisory assessment; write it to `assessment_path`. Read only the cited evidence snippets needed for the decision.
4. **Decide (Execute or Finish)**:
   - Decide whether to run one bounded investigation (`continue`, decisive `supplement` <=1/direction, fair-falsification `pivot` within `max_pivots`/`pivot_policy`) or finish (`stop_inconclusive` / `stop_refuted` / completed). When `meta_review_notice` fires (budget >=50% used or >=2 consecutive `refine_incumbent` rounds), explicitly check for exploration collapse, unacted-on insights from failed runs, untried Tier-1 structural hypotheses, or revisiting literature before authorizing another incremental tweak.
   - If finishing, include a concise **Scientific / Ecological Validity & Provenance** note (why the final method is domain-grounded beyond proxy metrics, with literature and `file:line` references) in `summary`; optionally run an on-demand read-only `research` subagent audit using [trajectory-audit.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/trajectory-audit.md) when requested by the user or before finalizing high-stakes claims; then call `ka_research_cycle(project=..., action="finish", cycle_id=..., summary=..., scope_status=..., incumbent=..., diagnostic_lead=...)` and present `report_path`.
   - Otherwise write the complete work order to `work_order_path` using [work-order.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/work-order.md) (stating `direction_id`, `intent`, `decision`, `scope_status`, `intervention_tier`: `structural | engineering_tweak`, competing hypotheses + pre-registered `If supported / If refuted` branches, preserved design invariants, proxy vs gold and single-model vs ensemble comparison conditions, boundary/OOD checks when applicable, finite budget/stopping condition, and requested artifacts).
5. **Execute Fresh Investigation**:
   - Launch a fresh Executor subagent with `work_order_path`, `artifact_path`, `request_key_prefix`, current `incumbent`, and [investigation-result.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/investigation-result.md).
   - Executor uses `ka_experiment` (never detached background bash jobs) with `idempotency_key` prefixed by `request_key_prefix`, respects `remaining_launches`, queries `ka_research_status` until terminal or budget stop, and writes `artifact_path`. If writing fails, the parent saves the full reply to `artifact_path`.
6. **Record Round & Update Ledger / Incumbent**:
   - Call `ka_research_cycle(project=..., action="record_round", cycle_id=..., summary=..., direction=..., intent=..., decision=..., scope_status=..., outcome=..., metric=..., incumbent=..., diagnostic_lead=..., assessment_path=..., work_order_path=..., artifact_path=..., request_keys=[...], run_ids=[...])` (include `incumbent` ONLY for verified original-scope improvement; record `narrowed_diagnostic` / `secondary_only` findings via `diagnostic_lead`). When a direction is fairly refuted or pivoted away from, register a `ka_evidence` `negative_result` record so future cycles recall it.
   - Repeat from step 2 until finished, paused (`action="pause"`), stopped (`action="stop"` — cancels tracked runs via `ka_experiment`), or budget-limited.

## Experimental discipline

Keep execution completion, hypothesis support, and candidate improvement separate; distinguish iterative proxy signals from held-out gold confirmation and standalone single-model performance from ensembles/inference multipliers; guard against claim drift / vacuous scope narrowing, novelty miscalibration, exploration collapse, validation-set blending overfitting, direction relabeling, proxy shortcuts, invariant violations, and boundary/OOD overfitting. Run quantitative smoke tests on substantial changes and triage failures (`fixable_engineering` | `implementation_pivot` | `principled_abandon`). Narrowed or diagnostic claims require a new falsifiable prediction and independent validation runs (`independent_validation_run_ids`). Preserve negative/divergent results as valid outcomes. Delphi remains a separate workflow (pause/finish and hand off by file paths if branching multi-agent exploration is needed).
