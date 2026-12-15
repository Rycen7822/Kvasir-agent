# Gestalt-Work

DeLM v3-style asynchronous cooperation for research investigation, reproduction, prototypes, and artifact production via `ka_delphi`. Native host owns execution and cancellation; parent owns goal, budget, and one assembled delivery.

Design reference: [DeLM v3](https://arxiv.org/abs/2606.10662v3) and [research implementation](https://github.com/yuzhenmao/DeLM).

## 1. When to Choose, Layout & Core Configuration

- **Choose `gestalt_work` when**: The task is a **parallelizable investigation, reproduction, prototype, or multi-artifact build** where peer workers benefit from dynamically claiming tasks (`depends_on` DAG) and sharing early `FACT`/`FAIL`/`DONE` snapshots while the parent integrates one final deliverable.
- **Do NOT choose when**: You need blind independent review/ideation (`idea_spark`) or adversarial multi-axis verification without peer draft exchange (`ponder_forge`).
- **Choosing `worker_count`** (`mode: "async_collaboration"`):
  - **`2`** *(default)*: Most cooperative reproductions, code/analysis splits, or tightly coupled builds.
  - **`4`** *(pass `input_path` JSON `{"worker_count": 4}` on `open`)*: Large workstreams that partition cleanly into 4+ loosely coupled modules or reading/build tracks.
- **Tool invocation**: `/skill:delphi-gestalt-work` (Pi) / `delphi-gestalt-work` (AGY) via `ka_delphi` (`workflow: "gestalt_work"`).
- **Directories**:
  - State: `<project>/.kvasir/delphi/gestalt-work`
  - Worker private workspace & notes: `<project>/.work/gestalt-work/<run>/<worker>`
- **Idempotency**: ALL mutating actions (`open`, `prepare`, `record`, `update`, `collect`, `finish`) require `request_id` (fresh for new intent; exact reuse for uncertain retries; retries preserve the first saved file version).
- **Immutable snapshots & safe imports**: Publications snapshot selected finished files (including binaries) preserving relative layouts; `apply` always copies into a fresh private directory and NEVER overwrites project source or existing worker edits.

## 2. Parent Flow Summary

1. `[TOOL: ka_delphi]` `action="open"` → `[FILE]` read `instruction_path` (`policy.md`) once → `action="prepare"` for each worker slot (distinct ASCII `agent_id != "parent"`).
2. `[HOST]` Launch workers with complete `instructions` and `cli_command` → `[TOOL: ka_delphi]` `action="record"` (`status="started"`, `host_agent_id`) or `status="not_started"` (omit `host_agent_id`).
3. `[HOST]` Workers coordinate directly through bounded `status` and typed `update` operations. Use native host waiting/messaging only for concrete dependencies.
4. `[TOOL: ka_delphi]` Record observed terminal outcomes (`ended` | `failed` | `cancelled`; omit `host_agent_id`; silence/elapsed time != terminal). Release abandoned claims ONLY after confirming owner terminal.
5. `[FILE]` On write failure, save the full native reply to `file_path` before collecting → `[TOOL: ka_delphi]` `action="collect"` (`receipt_paths`; retry same list + `request_id` for previously missing files).
6. `[GATE]` Confirm every prepared worker is terminal or `not_started` → integrate shared-source changes and write one UTF-8 final report → `[TOOL: ka_delphi]` `action="finish"` (`completed` | `partial` | `stopped`; `partial`/`stopped` require `{"reason":"..."}`).

## 3. Typed Update Operations (`action="update"`, `input_path` JSON)

| `op` | Required | Optional | Behavior & Limits |
| --- | --- | --- | --- |
| `create` | `op`, `title` | `agent_id`, `description`, `output_scope`, `depends_on` | Add work; exact normalized `title` identifies the same task. |
| `reserve` | `op`, `agent_id`, `title` | `description`, `output_scope`, `depends_on` | Atomically create & claim ready task, or return completed result. |
| `batch` | `op`, `items` (1..100 `{id,title,...}`) | `agent_id` | Create tasks & resolve intra-batch `depends_on` IDs in one transaction. |
| `dependencies` | `op`, `task_id`, `depends_on` | `agent_id` | Parent edits prerequisites of a queued task; cycles & foreign tasks rejected. |
| `claim` | `op`, `agent_id`, `task_id` | — | Atomic first-claimant-wins; <=1 unfinished claim/worker; requires `ready=true`. |
| `release` | `op`, `agent_id`, `task_id`, `claim_version` | — | Owner releases claim; parent may release ONLY after terminal owner observation. |
| `note` | `op`, `agent_id`, `kind` (`FACT`\|`FAIL`\|`DONE`), `summary` | `task_id`, `details`, `paths`, `limitations` | Publish early snapshot; labels != scientific approval. |
| `done` | `op`, `agent_id`, `task_id`, `claim_version`, `summary` | `details`, `paths`, `limitations` | Publish `DONE` and complete owned task in one transaction. |
| `apply` | `op`, `agent_id`, `publication_id` | `paths` | Copy selected snapshot files into a fresh private imports directory. |

**Field limits**: `title <= 200`, `description <= 8,000`, `summary <= 1,600`, `details <= 100,000`, `limitations <= 2,000` chars; `paths`/`output_scope`/`depends_on` <= 20 distinct nonempty strings.

Batch dependency example:
```json
{
  "op": "batch",
  "items": [
    {"id": "read", "title": "Read sources"},
    {"id": "write", "title": "Write synthesis", "depends_on": ["read"]}
  ]
}
```

## 4. Status, Cursors & Publication Expansion (`action="status"`)

- **Default bounded view** *(omit `input_path`; pass `run_id` and `limit` default 20, max 50)*: Recent events, active-first worker list (`worker_history_count` / `workers_has_more` describe full worker history), task views with `depends_on` / `ready` / `missing_inputs` and `ready_task_ids`, plus full derived history at `index_path` (SQLite is authoritative; no SHA256 identifiers or repeated file-integrity checks are used).
- **Incremental read cursor** *(never sleeps; repeating cursor is non-destructive; paginate while `events_has_more` or `tasks_has_more` is `true`)*:
  ```json
  {"after_seq": 0, "task_offset": 0}
  ```
- **Publication metadata & selective text expansion** *(combined text budget <= 32 KiB; `"@details"` selects publication commentary without colliding with `details.md`; read binaries/large files via native tools or `apply`)*:
  ```json
  {"publication_id": "PUBLICATION_ID", "paths": ["@details"], "offset": 0, "max_bytes": 8192}
  ```

## 5. Shared Coordination & CLI Fallback

- Optional batch worker prep, saved-role follow-ups (new worker identity in a freed slot), targeted native messages, and missing-file recovery: [../COORDINATION.md](../COORDINATION.md). *(Shared `{"coordination":true,"after_seq":0}` cursor is separate from Gestalt's `{"after_seq","task_offset"}` cursor.)*
- CLI fallback (edit prepared `call.json` with complete tool arguments and a fresh `request_id`):

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file /absolute/project/call.json
```
