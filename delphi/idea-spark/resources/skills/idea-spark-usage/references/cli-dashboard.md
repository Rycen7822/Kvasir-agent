# CLI, Dashboard & Ledger Reference

Load ONLY for exact Idea-Spark CLI mechanics, valid schema enums, checkpoint JSON payloads, or local dashboard handling.
Prefix (`idea-spark` below): `python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark` (see [HOSTS.md](../../../../../HOSTS.md)).

## 1. CLI Commands & Exhaustive Public Operations

Use `--json-file` for substantive multiline Markdown payloads (`--stdin` is also supported); check exact fields with `schema`:

```sh
idea-spark schema <OPERATION>
idea-spark call <OPERATION> --json-file payload.json
idea-spark workflow checkpoint --room-id ROOM --json-file .work/checkpoint.json
idea-spark files prepare --room-id ROOM --agent-id ID --role ROLE --round-id r1 --phase review --type MetaReview --title "..."
idea-spark files collect /absolute/receipt-a.json /absolute/receipt-b.json
```

- **Allowed public operations** *(NEVER invent private operations like `need_read`)*:
  `idea_spark_room_create`, `idea_spark_room_join`, `idea_spark_room_status`, `idea_spark_room_export`,
  `idea_spark_message_post`, `idea_spark_message_read`, `idea_spark_round_wait`,
  `idea_spark_artifact_create`, `idea_spark_artifact_read`, `idea_spark_artifact_link`, `idea_spark_artifact_status_update`,
  `idea_spark_gate_record`, `idea_spark_need_create`, `idea_spark_need_update`.
- **Round wait (`idea_spark_round_wait`)**: Always pass finite `timeout_s`. Pass `phase` for a strict barrier, omit `phase` or pass `"*"` for a whole-round barrier, or pass `phases: [...]` for multiple labels. On timeout, continue with partial state and record missing agents explicitly.

## 2. Valid Enums (Aligned with `schemas.py`)

- **Artifact types**:
  `ResearchGoal`, `GapAnalysis`, `ResearchProposal`, `IdeaCard`, `IdeaPortfolio`, `EvaluationRubric`, `AtomicClaim`, `Assumption`, `PriorArtEvidence`, `EvidenceLink`, `NoveltyObjection`, `FeasibilityObjection`, `ReviewerRisk`, `Rebuttal`, `RevisionPlan`, `ExperimentPlan`, `StressTest`, `BenchmarkRequirement`, `ScoreCard`, `GateDecision`, `OpenNeed`, `RegimeTransition`, `MetaReview`, `ObjectionValidation`, `FeedbackAudit`, `ProposalAudit`
- **Artifact statuses**: `proposed`, `accepted`, `rejected`, `superseded`, `retracted`, `stale`
- **Gate decisions**: `accepted`, `rejected`, `superseded`, `retracted`, `needs_more_evidence`
- **Artifact link relations**: `supports`, `contradicts`, `critiques`, `rebuts`, `supersedes`, `evolves_from`, `requires`, `assumes`, `cites`, `compares_against`, `fails_under`, `passes_gate`, `rejected_by_gate`, `introduced_by_transition`, `transported_from_prior_schema`, `decomposes`, `validates`, `audits`, `aliases`
- **Checkpoint `termination_reason` values**: `all_scopes_reviewed`, `audited_rejection`, `budget_exhausted`, `review_inconclusive`, `execution_incomplete`

## 3. Room Create & Checkpoint JSON Payloads

Create room (`workflow_mode`: `open_discussion` *(default/legacy)* | `deep_exploration` | `breadth_exploration`):
```json
{"title": "Mechanism exploration", "topic": "Research problem and challenge", "workflow_mode": "deep_exploration"}
```

Intermediate checkpoint (`idea-spark workflow checkpoint --room-id ROOM --json-file .work/checkpoint.json`):
```json
{
  "phase": "review",
  "candidate_label": "C2",
  "next_action": "review_candidate",
  "revision_count": 1,
  "pending_receipts": ["/absolute/project/receipt.json"]
}
```
*(Optional registered artifact pointers & audit state: `active_gap_artifact_id`, `active_candidate_artifact_id`, `idea_pool_artifact_id`, `selected_candidate_artifact_ids`, `uncertain_candidate_artifact_ids`, `eliminated_candidate_artifact_ids`, `audit_blocked_artifact_ids`, `coverage_complete`, `termination_reason`, `round_index`, `next_inputs`.)*

Terminal checkpoints *(idempotent on retry; terminal status cannot be reopened, though bookkeeping pointers may be updated)*:
- **Deep completed** *(requires nonempty registered `ResearchProposal`; unverified hypotheses allowed)*:
  ```json
  {"status": "completed", "final_artifact_id": "<collected ResearchProposal id>"}
  ```
- **Breadth completed** *(requires nonempty registered `IdeaPortfolio` + >=1 nonempty `IdeaCard`; no experiments or gate)*:
  ```json
  {"status": "completed", "final_artifact_id": "<collected IdeaPortfolio id>", "selected_candidate_artifact_ids": ["<collected IdeaCard id>"]}
  ```
- **Deep / Breadth stopped** *(optional `final_artifact_id` for a stage file; stopping before any output is allowed)*:
  ```json
  {"status": "stopped", "stop_reason": "budget_exhausted"}
  ```
- **Open discussion**: Closes via `idea_spark_gate_record` with `"close_room": true` (or `ka_delphi(action="finish")`). Exploration gates may use `"close_room": false`. `idea_spark_room_status` (`room_status`) returns `workflow_mode`, `workflow_state`, `is_terminal`, and `final_artifact_id`.

## 4. Realtime Dashboard & Safety Boundaries

```sh
DELPHI_HOME=/absolute/project/.kvasir/delphi python3 /absolute/plugin/root/delphi/idea-spark/dashboard.py --host 127.0.0.1 --port 8765
```

- **Dashboard URL rule**: Surface `room_url` ONLY after reachability is verified (`"check_dashboard": true` returns `dashboard_checked`, `dashboard_reachable`, `dashboard_snapshot_url`, or `dashboard_warning`; pass `"dashboard_base_url"` for a non-default port); otherwise explicitly label it unverified.
- **Monitor only**: Localhost-only dashboard displays rooms, joined subagents, missing expected agents, messages, artifacts, gate decisions, and open needs; it never launches agents or edits research contributions.
- **Ledger boundary**: CLI/ledger tools never execute research tools for workers. `idea_spark_artifact_create` accepts either inline `content` or a readable nonempty `file_path` (plus optional stable `artifact_id`). No content hashes are computed; identical content from different assignments keeps distinct identities.
