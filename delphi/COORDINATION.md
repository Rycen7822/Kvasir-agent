# Shared Native Coordination & File Handoffs (`COORDINATION.md`)

Optional shared operations on `ka_delphi` across `idea_spark`, `ponder_forge`, and `gestalt_work`. Load this contract **ONLY** when using `coordination_templates`. Workflow policies, task boards, and independent verification rules remain authoritative.

## 1. Tool Call Envelope & Hard Invariants

- **Mutations**: `[TOOL: ka_delphi]` `action="update"`, `project`, `workflow`, scope ID (`room_id` for `idea_spark`, `run_id` for `ponder_forge`/`gestalt_work`), fresh `request_id` (reuse exact ID + input ONLY on retry), and `input_path` pointing to an operation JSON with `op`.
- **Incremental status**: `[TOOL: ka_delphi]` `action="status"`, `project`, `workflow`, scope ID, optional `limit` (default 20, max 50), and `input_path` pointing to `{"coordination": true, "after_seq": 0}`.
- **Execution boundary**: Delphi NEVER dispatches models, waits, or sends messages — native host tools do. Storage lives under `<ABS_PROJECT>/.kvasir/delphi/mcp/coordination.sqlite3`.
- **Distinct facts**: `prepared`, `file_exists`, and `collected` are separate facts.
- **Peer-message isolation**: In `ponder_forge` and in `idea_spark` (`deep_exploration`/`breadth_exploration`), peer messaging (`from_delivery_id != "parent"`) is **rejected** unless BOTH endpoints have `phase` in `{discussion, synthesis, revision, integration}` AND neither is `independent_locked`. Ponder `local_verifier` and `final_verifier` are ALWAYS `independent_locked`.
- **Custom roles**: Pass `role_path` (absolute UTF-8 file <= 32,000 chars). NEVER pass internal `role_text`.

## 2. Operation Schemas (`action="update"`, `input_path` JSON)

| `op` | Required Fields | Optional Fields | Constraints & Limits |
| --- | --- | --- | --- |
| `batch_prepare` | `op`, `items` | — | 1–20 items with distinct short ASCII `id` and `agent_id`, `task` (<=16,000 chars); optional `title`, `role`, `role_path`, `inputs` (<=20), `phase` (default `independent`), `round_id`, `artifact_type` (Idea-Spark default `MetaReview`), `task_ids` (Ponder <=20). Does NOT increase host concurrency or Gestalt `worker_count`. |
| `record_delivery` | `op`, `delivery_id`, `status` | `host_agent_id` | `status`: `started`\|`ended`\|`failed`\|`cancelled`\|`not_started`. `started` **requires** `host_agent_id`; terminal statuses **forbid** `host_agent_id`. |
| `followup` | `op`, `delivery_id`, `task` | `phase` (default `revision`), `inputs`, `title` | Precondition: previous `delivery_id` is terminal (`ended`/`failed`/`cancelled`) **and** `collected=true`. Auto-appends previous `file_path` to `inputs`, preserves frozen `role_template_path` and verifier `independent_locked`. |
| `message` | `op`, `to_delivery_id`, `message` | `from_delivery_id` (default `"parent"`), `input_paths` (<=20) | `message` <= 4,000 chars (full reports travel via `input_paths`). Subject to peer-message isolation above. |
| `record_message` | `op`, `handoff_id`, `status` | — | `status`: `queued`\|`delivered`\|`failed` from actual host receipt (`queued` != recipient read). |
| `recover_delivery` | `op`, `delivery_id`, `reply_path` | — | Precondition: `delivery_id` is terminal (`ended`/`failed`/`cancelled`, NOT `running`/`prepared`/`not_started`). Writes `file_path` ONLY if absent, then runs component `collect`. |

### Valid JSON Templates

Batch prepare:
```json
{
  "op": "batch_prepare",
  "items": [
    {"id": "sources", "agent_id": "reader", "task": "Read the original sources", "inputs": []},
    {"id": "review", "agent_id": "reviewer", "task": "Check the assumptions independently", "inputs": []}
  ]
}
```

Record native start (omit `host_agent_id` for `ended`/`failed`/`cancelled`/`not_started`):
```json
{"op": "record_delivery", "delivery_id": "DELIVERY_ID", "status": "started", "host_agent_id": "ACTUAL_NATIVE_ID"}
```

Focused follow-up:
```json
{"op": "followup", "delivery_id": "DELIVERY_ID", "task": "Resolve the remaining assumption", "phase": "revision", "inputs": []}
```

Targeted message & receipt:
```json
{"op": "message", "from_delivery_id": "parent", "to_delivery_id": "DELIVERY_ID", "message": "Concrete request", "input_paths": []}
```
```json
{"op": "record_message", "handoff_id": "HANDOFF_ID", "status": "delivered"}
```

Missing-file recovery:
```json
{"op": "recover_delivery", "delivery_id": "DELIVERY_ID", "reply_path": "/absolute/full-native-reply.md"}
```

## 3. Native Lifecycle State Transitions (`record_delivery`)

```text
prepared  --[started + host_agent_id]-->  running   (fails if host_agent_id already has an active running delivery)
prepared  --[not_started]-------------->  not_started
running   --[ended|failed|cancelled]--->  terminal  (MUST omit host_agent_id; terminal cannot restart — use followup)
```

Component mirror behavior: `gestalt_work` mirrors all statuses to component `record`; `ponder_forge` mirrors `started` and `cancelled` (if not yet collected) to component `record`.

## 4. Operational Procedures

- **Batch prepare & collect**:
  1. `[TOOL: ka_delphi]` Run `op="batch_prepare"`. Returns compact delivery descriptors, `manifest_path`, per-worker `instruction_path`, and `collect_call`. On partial item failure, retry with the **same** `request_id` to preserve already-succeeded identities.
  2. `[FILE]` Read each returned `instruction_path` in full before launching.
  3. `[HOST]` Launch prepared items within host limits (never redispatch an already-running item), then `[TOOL: ka_delphi]` record actual `started` and terminal outcomes via `op="record_delivery"`.
  4. `[TOOL: ka_delphi]` Call the returned `collect_call`. If the ready receipt list later expands, use a **fresh** `request_id`.
- **Focused follow-up (`op="followup"`)**:
  - Use returned `suggested_host_agent_id` for native follow-up on the existing host agent when supported; otherwise spawn a new native worker using the returned `instruction_path` and inputs.
  - Never overwrites the previous output file. In `gestalt_work`, creates a new worker identity in a freed slot while the old worker remains terminal.
- **Targeted message (`op="message"` → `op="record_message"`)**:
  - Returns `handoff_id`, `message_path`, `target_host_agent_id`, and `native_operation`.
  - If returned `native_operation` is `send_message`, send via the host's actual message tool to `target_host_agent_id`.
  - If `parent_relay` (target not running), relay from parent or prepare a `followup` for a terminal delivery.
  - Record actual host receipt via `op="record_message"`.
- **Recovery routing (`status` → `delivery.recovery_action`)**:

| `recovery_action` | Next Step |
| --- | --- |
| `already_collected` | Done; no action needed. |
| `wait_native` | Worker is still running; wait via native host tool. |
| `confirm_native_outcome` | Check actual host state and record `started`, `not_started`, or terminal via `record_delivery`. |
| `never_started` | Launch if still needed, or prepare a replacement. |
| `collect_file` | Call `[TOOL: ka_delphi]` `action="collect"` with `receipt_paths`. |
| `save_full_reply_or_partial_finish` | Save complete native reply to a UTF-8 file and run `op="recover_delivery"`; if reply was lost, run a focused retry or finish `partial`/`stopped`. |

## 5. Incremental Status Cursor

1. `[FILE]` Write `{"coordination": true, "after_seq": 0}` to `input_path`.
2. `[TOOL: ka_delphi]` Call `action="status"` with `input_path` and optional `limit` (default 20, max 50). Status never sleeps.
3. `[DECIDE]` Save returned `coordination.after_seq`; repeat while `coordination.has_more` is `true` (re-querying the same cursor is non-destructive). Normal `status` includes `index_path` with all enrolled delivery metadata; incremental events contain delivery/native/message facts or workflow `result_path` references while full bodies stay on disk. *(Separate from Gestalt's `{"after_seq","task_offset"}` cursor.)*

## 6. Common CLI Fallback

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file /absolute/project/call.json
```
