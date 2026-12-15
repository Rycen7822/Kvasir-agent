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
   - New cycle: call `ka_research_cycle(project=..., action="start", goal=..., rounds=4, minutes=60, launches=8)`.
   - Resume paused/interrupted cycle: call `ka_research_cycle(project=..., action="resume", cycle_id=...)` and inspect returned `requests`, `incumbent`, and `ledger_path` before launching anything new; never silently rerun an interrupted experiment.
   - Check status anytime: `ka_research_cycle(project=..., action="status", cycle_id=...)`.
2. **Prepare Round (Reconstruct Observation)**:
   - Call `ka_research_cycle(project=..., action="prepare_round", cycle_id=...)`. If `budget_exhausted` is true, stop and report the saved `report.md`.
   - Record the returned `observation_path`, `ledger_path`, `assessment_path`, `work_order_path`, `artifact_path`, `result_path`, `request_key_prefix`, `incumbent`, and any `stagnation_warning`.
3. **Read-Only Critique & Evidence Selection**:
   - Invoke `research` subagent on `observation_path` to check stagnation/proxy risks, select up to 8 key original evidence files (`## Selected Evidence`), and return one advisory assessment; write it to `assessment_path`. Read only the cited evidence snippets needed for the decision.
4. **Decide (Execute or Finish)**:
   - Decide whether to run one bounded investigation or finish.
   - If finishing, call `ka_research_cycle(project=..., action="finish", cycle_id=..., summary=..., incumbent=...)` and present `report_path`.
   - Otherwise write the complete work order to `work_order_path` using [work-order.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/work-order.md) (stating `direction_id`, `intent`, competing hypotheses separated, preserved design invariants, proxy vs gold conditions, boundary/OOD checks when applicable, finite budget/stopping condition, and requested artifacts).
5. **Execute Fresh Investigation**:
   - Launch a fresh Executor subagent with `work_order_path`, `artifact_path`, `request_key_prefix`, current `incumbent`, and [investigation-result.md](file://{{KVASIR_SOURCE_ROOT}}/docs/research/templates/investigation-result.md).
   - Executor uses `ka_experiment` (never detached background bash jobs) with `idempotency_key` prefixed by `request_key_prefix`, respects `remaining_launches`, queries `ka_research_status` until terminal or budget stop, and writes `artifact_path`. If writing fails, the parent saves the full reply to `artifact_path`.
6. **Record Round & Update Ledger / Incumbent**:
   - Call `ka_research_cycle(project=..., action="record_round", cycle_id=..., summary=..., direction=..., intent=..., outcome=..., metric=..., incumbent=..., assessment_path=..., work_order_path=..., artifact_path=..., request_keys=[...], run_ids=[...])` (include `incumbent` ONLY when verified evidence improves over the prior incumbent under comparable conditions).
   - Repeat from step 2 until finished, paused (`action="pause"`), stopped (`action="stop"` — cancels tracked runs via `ka_experiment`), or budget-limited.

## Experimental discipline

Keep execution completion, hypothesis support, and candidate improvement separate; distinguish iterative proxy signals from held-out gold confirmation; guard against proxy shortcuts, invariant violations, boundary/OOD overfitting, and local-search stagnation. Preserve negative/divergent results as valid outcomes. Delphi remains a separate workflow (pause/finish and hand off by file paths if branching multi-agent exploration is needed).
