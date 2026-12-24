# Ponder-Forge Manual Execution Reference (`ka_delphi`)

Load this reference in parallel with `instruction_path` (`controller.md`) after `open` whenever running `ponder_forge` manually (Pi sessions, non-top-level AGY contexts such as inside a swarm worker, or single-step manual debugging). Effort selection, claim-trust gating, Information Firewall, anti-echo rules, and idempotency invariants remain in [SKILL.md](../SKILL.md).

## 1. Complete `ka_delphi` Action Table (`project`, `workflow: "ponder_forge"`, `action`)

All actions that accept a JSON payload accept **either** an inline `input` JSON object (`<= 256 KiB`) **or** an `input_path` file path (mutually exclusive).

| `action` | Required | Optional | Rules & Return Notes |
| --- | --- | --- | --- |
| `open` | `goal`, `request_id` | `effort`, `input` / `input_path` | Omit `run_id`. Payload JSON: `profile`, `constraints`, `budget`. Returns `run_id`, `instruction_path`, `input_templates`, `workflow_script_path`, `workflow_args`, `next_call`. |
| `status` | `run_id` | `task_id`, `limit` (1..50), `input` / `input_path` | Omit `request_id`; returns bounded `task_board`, `assignments`, `reports`, `claims_summary`, `echo_summary` (or `{"coordination": true, "after_seq": 0}`). |
| `plan` | `run_id`, `input` / `input_path` | — | **Omit `request_id`**. Payload JSON: `{"tasks": [{"description": "...", "owners": [], "resolution": "open|in_progress|resolved|cancelled", "id": "<existing optional>"}]}`. |
| `prepare` | `run_id`, `input` / `input_path`, `request_id` | — | 1–20 tasks; at most 1 assignment per logical `agent` per batch; expands `<attach agent="..."/>` and injects `Already-Held Sources Manifest` → writes `frozen-manifest.json`. |
| `record` | `run_id`, `task_id`, `status` | `host_agent_id` | `status="started"` requires `host_agent_id`; `status="cancelled"` forbids `host_agent_id`. Omit `request_id`. |
| `collect` | `run_id` + (`receipt_paths` OR `task_id` + `file_path`) | `input` / `input_path`, `status`, `request_id` | Optional metadata: `evidence_kind`, `outcome`, `origins` (auto-extracts canonical origins); verifier reports automatically attach read-only `parsed_verdict_suggestion`. |
| `verify` | `run_id`, `input` / `input_path`, `request_id` | — | `mode="final"`: `draft_path`; `mode="local"`: `conflict` + `report_ids` (>=2 distinct assignments, auto-injects anti-echo origin breakdown); `mode="check_report"`: `draft_path` + `first_report_id`. |
| `update` | `run_id`, `input` / `input_path`, `request_id` | — | `op`: `register_claims` *(opt `evidence_origins`, `supporting_report_ids`)* \| `record_verdict` \| `challenge_claim` \| `resolve_challenge` (or shared coordination `op`). |
| `finish` | `run_id`, `file_path` | `status`, `input` / `input_path` | Writes `final.md` + `claim-map.json` *(with `echo_metrics` and `claim_map_verification`)*. `status="completed"` checks completion gates; `status="partial"` requires payload `{"reason": "..."}`. |

## 2. Step-by-Step Manual Execution Flow (`[DELPHI]`=`ka_delphi`)

1. **Open**: Call `open` (`effort`: `max` or `high`, fresh `request_id`). Read `instruction_path` (`controller.md`) once.
2. **Plan**: Decompose the problem into sub-questions → call `plan` via inline `input` (or edited `plan` template; omit `request_id`).
3. **Research Loop** *(while task board has `open` or `in_progress` items)*:
   - Call `prepare` (fresh `request_id`) → launch or reuse native host agents by logical `agent` role name → immediately call `record(status="started", host_agent_id=...)` after confirmed launch.
   - Wait via native host wait/wakeup → on write failure, save full native reply to `file_path` first → call `collect` with `receipt_paths`.
   - Optionally register claims (`update` `op="register_claims"`), challenge contradicted claims (`op="challenge_claim"`), or run `verify(mode="local")` on conflicting reports → update settled board items via `plan`.
4. **Verify**:
   - Merge complete draft to `<DRAFT_PATH>` → call `verify(mode="final", draft_path=...)` → run fresh independent `final_verifier` (no peer exchange) → `collect` (inspect `parsed_verdict_suggestion`) → call `update(op="record_verdict", ...)`.
   - On `max` effort, optionally run Stage-2 `verify(mode="check_report", draft_path=..., first_report_id=...)` → `collect` → `update(op="record_verdict", ...)`.
   - **Routing**: `repair_kind="research"` requires new worker research (NEVER prose-patch the draft silently); `repair_kind="presentation"` allows fixing draft wording/citations and re-verifying.
5. **Close**:
   - Stop unneeded native agents → call `finish` (`status="completed"` or `status="partial"` + `reason`); writes `final.md` + `claim-map.json` (rejects bare `"passed"` labels) and returns `claim_map_verification`.
