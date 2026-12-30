# Research Cycle Manual Fallback (Antigravity)

Load this reference **only** when running `research-cycle` manually in Antigravity (non-top-level contexts such as inside a swarm worker where `run_workflow` is unavailable, or explicit single-step manual debugging). In top-level AGY sessions, use the automated `run_workflow` path in [SKILL.md](../skills/research-cycle/SKILL.md) instead.

All routing rules, budget defaults, opt-in frozen contract semantics, incumbent/scope/methodology invariants, `clean_reset` isolation rules, and execution hygiene from [SKILL.md](../skills/research-cycle/SKILL.md) remain authoritative.

## 1. Manual Roles & Subagent Wiring

Load full policy files before Round 1 or when defining/spawning subagents:

- **`[ACTOR]` Main Agent** ([actor.md](../../policies/actor.md)): Owns `ka_research_cycle` transitions, writes `work-order.md` or calls `finish`, protects `incumbent`, and does NOT silently edit experiment code or launch runs from the outer loop. Decide from `observation_path`, `ledger_path`, `assessment_path`, and run receipts (not stale chat history).
- **`[CRITIC]` Read-Only Subagent** ([critic.md](../../policies/critic.md)): Launch fresh `invoke_subagent(TypeName="research", Role="Research Critic", ...)` on `observation_path` (`task.md`, `ledger.md`, read-only Git summary, run receipts) + project paths; saves concise advisory assessment (including up to 8 `## Selected Evidence` files) to `assessment_path`; no approval gate.
- **`[EXEC]` Fresh Subagent per Round** ([executor.md](../../policies/executor.md)): Define once via `define_subagent` (`EnableWriteTools: true`, `EnableMCPTools: true`, executor policy) or launch fresh `invoke_subagent(TypeName="self", ...)`; pass `work_order_path`, `artifact_path`, `project`, current `incumbent`, remaining launch budget, `request_key_prefix` (e.g., `c_ID-r0001-`), and [investigation-result.md](../../docs/research/templates/investigation-result.md). Wait via reactive wakeup; never poll. On write failure, parent saves full reply to `artifact_path`.

## 2. Internal & Manual `ka_research_cycle` Actions

*(On MCP server `kvasir-agent_core`, always pass `project` and `action`; full schemas/enums are enforced by the tool definition.)*

| `action` | Required | Key Behavior & Return Contracts |
| --- | --- | --- |
| `prepare_round` | `cycle_id` | Opt `clean_reset`, `stretch_target`. Builds `observation_path` (embeds `contract`, recalled `negative_result`, `meta_review_notice`); returns paths (`round_dir`, `observation_path`, `assessment_path`, `work_order_path`, `artifact_path`, `result_path`), `request_key_prefix`, `incumbent`, `diagnostic_leads`, `remaining_pivots`, `stagnation_warning`, `meta_review_notice`, `budget_exhausted` (plus `clean_work_dir`, `clean_brief_path`, `clean_snapshot_method` when `clean_reset=true`). |
| `stage_clean_reset` | `cycle_id` | Opt `stretch_target`. Stages `rounds/NNNN/{clean-work/,clean-brief.md}` mid-round after Actor decides `clean_reset=true` and before Executor launches. |
| `record_round` | `cycle_id`, `summary` | Appends `ledger.md` (annotates `[clean_reset]` + `stretch_target` when mirrored); updates original-scope `incumbent` or `diagnostic_lead`; records `direction`, `intent` (incl. `challenge_probe`), `decision`, `scope_status`, `outcome` (incl. `inconclusive`), `metric`, paths (`artifact_path`, `assessment_path`, `work_order_path`), `request_keys`, `run_ids`. |
| `set_workflow_managed` | `cycle_id`, `workflow_managed` | Marks whether background `cycle_workflow` owns the loop (used by `Stop` hook to avoid duplicate nudges). |

## 3. Step-by-Step Manual Execution Flow (`[CYCLE]`=`ka_research_cycle`, `[FILE]`=local file)

1. **Start/Resume**: `[CYCLE]` `start` (inspect `known_negative_results` before Round 1) or `resume` (inspect saved `requests`, `incumbent`, `pivots_used`, `supplements_by_direction`, and `ledger_path` before launching; never silently rerun an interrupted experiment).
2. **Prepare**: `[CYCLE]` `prepare_round` (with `clean_reset=true` + optional pure-numeric `stretch_target <=160` chars when resetting ahead of Critic/Actor, or call `stage_clean_reset` mid-round after Actor decides). If `budget_exhausted` → stop and report saved `report.md`.
3. **Critique**: `[CRITIC]` Run fresh `research` subagent on `observation_path` covering Claim Drift, `So what / Why this`, Opportunity-Cost (`Would you still pursue?`), Novelty Calibration / Exploration-Collapse / Validation-Overfitting & Inference-Bloat, Empirical Methodology Hygiene, stagnation/proxy checks, and up to 8 `## Selected Evidence` files → `[FILE]` save to `assessment_path`; read only cited snippets needed.
4. **Decide (`[ACTOR]`)**:
   - When `meta_review_notice` or `stagnation_warning` fires (`budget >=50%`, `>=2` consecutive `refine_incumbent` rounds, or incumbent unchallenged `>=2` rounds), explicitly check exploration collapse, unacted-on insights from failed runs, untried Tier-1 structural hypotheses, `challenge_probe`, or `clean_reset=true` before another incremental tweak.
   - **Finish** (`stop_inconclusive` / `stop_refuted` / completed): include **Scientific / Ecological Validity & Provenance** note (domain grounding beyond proxy metrics + literature & `file:line`) in `summary`; optionally run read-only `[CRITIC]` using [trajectory-audit.md](../../docs/research/templates/trajectory-audit.md) when requested or before high-stakes claims → `[CYCLE]` `finish` → report `report_path`, `claim_map_path`, and `claim_map_verification`.
   - **Execute** (`continue`, decisive `supplement <=1`/direction, fair-falsification `pivot` within `max_pivots`/`pivot_policy`): `[FILE]` write `work_order_path` using [work-order.md](../../docs/research/templates/work-order.md) (`direction_id`, `intent`, `decision`, `scope_status`, `intervention_tier`: `structural|engineering_tweak`, competing hypotheses + pre-registered `If supported / If refuted` branches, preserved design invariants, proxy vs gold & single-model vs ensemble conditions, boundary/OOD checks, finite budget/stopping condition, requested artifacts).
5. **Execute**: `[EXEC]` Launch fresh subagent using the Section 1 handoff bundle (and `clean_reset=true` isolation rules: work strictly inside `clean_work_dir` from `clean_brief_path` with no prior handover narrative when resetting); save full reply to `artifact_path` on write failure.
6. **Record & Loop**: `[CYCLE]` `record_round` (mirror `clean_reset`/`stretch_target` when used), register `negative_result` on fair refutation/pivot via `scripts/ka_admin.py research-register --project <project> --spec-path <spec>` (use `ka_evidence(action="check")` only for inspection), and loop to Step 2 until finished, paused, stopped, or budget-limited.
