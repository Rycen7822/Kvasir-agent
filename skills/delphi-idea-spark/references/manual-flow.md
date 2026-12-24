# Idea-Spark Manual Execution Reference (`ka_delphi`)

Load this reference in parallel with `instruction_path` after `open` whenever running `idea_spark` manually (Pi sessions, non-top-level AGY contexts such as inside a swarm worker, or single-step manual debugging). Mode selection, Stage-1/Stage-2 anti-bloat contracts, firewall/anti-echo rules, reasoning tiers, and idempotency invariants remain in [SKILL.md](../SKILL.md).

## 1. Complete `ka_delphi` Action Table (`project`, `workflow: "idea_spark"`, `action`)

All actions that accept a JSON payload accept **either** an inline `input` JSON object (`<= 256 KiB`) **or** an `input_path` file path (mutually exclusive).

| `action` | Required | Optional | JSON Payload (`input` or `input_path`) & Return Notes |
| --- | --- | --- | --- |
| `open` | `goal`, `request_id` | `mode`, `input` / `input_path` | Optional payload: `title`, `expected_agents`, `framing`. Returns `room_id`, `instruction_path`, `input_templates`, `workflow_script_path`, `workflow_args`, `next_call`. |
| `status` | `room_id` | `limit` (1..50), `input` / `input_path` | Returns room snapshot + `covered_sources`, or pass `{"coordination": true, "after_seq": 0}` for incremental handoff events. |
| `prepare` | `room_id`, `agent_id`, `input` / `input_path`, `request_id` | `role` | Required payload: `task`, `title`, `artifact_type`. Optional: `inputs`, `already_covered_sources`, `auto_covered_sources` (default `true` for non-audit/non-blind-review roles), `phase`, `round_id`, `summary`, `role_path`. |
| `collect` | `room_id`, `receipt_paths` | `request_id` | Imports durable worker files (`deliveries[]`; Stage-1 `IdeaCard` deliveries include advisory `bloat_metrics`). |
| `update` | `room_id`, `input` / `input_path` | `request_id` | Any subset of `checkpoint`, `messages`, `links`, `needs`, `need_updates`, `artifact_statuses`, `gates` (or shared coordination `op` from [COORDINATION.md](../../../delphi/COORDINATION.md)). |
| `finish` | `room_id`, `input` / `input_path` | — | Mode-specific terminal JSON (Section 2 below); exports `handoff.md`. |

## 2. Step-by-Step Manual Flow

1. **Open / Resume**:
   - Call `open` (`goal`, explicit `mode`, fresh `request_id`) or `status` (`room_id`).
   - Read `instruction_path` (`controller.md` / selected mode reference) and only the needed role docs.
2. **Dispatch & Collect Loop**:
   - Call `prepare` (passing inline `input` or `input_path`, fresh `request_id`; non-audit roles automatically inherit `covered_sources` unless `auto_covered_sources: false` or `already_covered_sources` is provided).
   - `[HOST]` Launch worker with full `instructions`, `input_paths`, preallocated `file_path`, isolated `scratch_path`, and the role-appropriate reasoning tier (`Pi` `thinking` or `AGY` `Model`), then wait via native host wait/wakeup.
   - **Write-failure recovery**: if a completed worker failed to write `file_path`, save its complete native reply to `file_path` BEFORE calling `collect` (do not rerun research to recover a write error).
   - Call `collect` with `receipt_paths`, inspect advisory `bloat_metrics` on `IdeaCard` deliveries, read complete files, and call `update` (`checkpoint`, `links`, `needs`, etc.).
3. **Finish**:
   - Stop or wait for all outstanding native workers, then call `finish` with the mode-specific payload:
     - **`open_discussion`** *(do NOT pass `close_room`; `ka_delphi` closes the room automatically)*:
       ```json
       {"gate_type": "overall", "decision": "accepted|rejected|needs_more_evidence|superseded|retracted", "rationale": "...", "input_artifact_ids": ["..."]}
       ```
     - **`deep_exploration`**:
       ```json
       {"status": "completed", "final_artifact_id": "<ResearchProposal id>"}
       ```
     - **`breadth_exploration`** *(optional disjoint `uncertain_candidate_artifact_ids`, `eliminated_candidate_artifact_ids`)*:
       ```json
       {"status": "completed", "final_artifact_id": "<IdeaPortfolio id>", "selected_candidate_artifact_ids": ["<Tier 1 IdeaCard id>"]}
       ```
     - **Budget stop / early stop** (`deep_exploration` or `breadth_exploration`):
       ```json
       {"status": "stopped", "stop_reason": "budget_exhausted"}
       ```
   - Confirm `is_terminal: true` (or `has_terminal_gate: true` for `open_discussion`) and report `handoff_path`.
