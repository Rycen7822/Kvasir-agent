# Gestalt-Work Manual Execution Reference (`ka_delphi`)

Load this reference in parallel with `instruction_path` after `open` whenever running `gestalt_work` manually (Pi sessions, non-top-level AGY contexts such as inside a swarm worker, or single-step manual debugging). Mode routing, `open` configuration schemas, ownership/integrity/facts invariants, and AGY hands-off `run_workflow` / live fleet controls remain in [SKILL.md](../SKILL.md).

## 1. Complete `ka_delphi` Manual Actions (`project`, `workflow: "gestalt_work"`, `run_id`)

Every mutation requires a fresh `request_id` (reuse exact `request_id` + input ONLY on uncertain retries). Actions that accept a JSON payload accept **either** an inline `input` JSON object (`<= 256 KiB`) **or** an `input_path` file path (mutually exclusive).

| `action` | Args | Rules & JSON Payload (`input` or `input_path`) |
| --- | --- | --- |
| `prepare` | `agent_id`, `request_id`; *opt `input` / `input_path`* | Short ASCII `agent_id != "parent"`; optional payload: `followup_of`, `task`, `role_path`. Returns `instructions`, `file_path`, `scratch`, `receipt_path`, `input_templates`, `cli_call_path`, `cli_command`. |
| `record` | `agent_id`, `status`, `request_id`; *opt `host_agent_id`* | `status="started"` requires `host_agent_id`; terminal (`ended`/`failed`/`cancelled`/`not_started`) forbids `host_agent_id`. |
| `status` | *opt `limit` (1..50), `input` / `input_path`* | Board view (`git_progress`/`relay_progress`); cursor + `alerts`: `{"after_seq": 0, "task_offset": 0, "agent_id": "..."}`; expand publication: `{"publication_id": "...", "paths": ["@details"]}`; shared handoffs: `{"coordination": true, "after_seq": 0}`. |
| `update` | `input` / `input_path`, `request_id`; *opt `limit`* | Typed Gestalt op (Section 2 below) or shared coordination op ([COORDINATION.md](../../../delphi/COORDINATION.md)). |
| `collect` | `receipt_paths`, `request_id`; *opt `limit`* | Per-entry isolated collection; retry with updated list + fresh `request_id` if a file was missing. |
| `finish` | `file_path`, `request_id`; *opt `status`, `input` / `input_path`, `limit`* | `status`: `completed` \| `partial` \| `stopped` (non-`completed` requires `{"reason": "..."}`). All prepared workers must be terminal/`not_started` first. |

## 2. Typed Ops (`action="update"`, templates from `prepare`; limits in [gestalt-work/README.md](../../../delphi/gestalt-work/README.md))

- **Tasks & claims**: `create`, `reserve`, `batch` *(with `depends_on`)*, `dependencies`, `claim`, `release` *(requires `claim_version`, or `agent_id="parent"` + `owner_agent_id`)*, `release_abandoned` *(parent only)*.
- **Publications & handoffs**: `note` *(`kind`: `FACT` \| `FAIL` \| `BLOCKED` \| `SUGGESTION` \| `DONE`, optional `target_task_id`/`evidence`)*, `resolve_suggestion` *(`adopted` \| `declined`)*, `done` *(`claim_version`, optional `merge_commit`)*, `apply` *(imports snapshot into fresh private dir)*, `retire` *(`completed_slice` \| `no_work` \| `blocked` \| `handoff`)*.
- **Parent fleet controls**: `directive` *(parent; `priority`: `normal` \| `urgent`)*, `set_phase` *(parent; `exploring` \| `landing` \| `paused` \| `stopping`)*.

## 3. Manual Execution Flows

- **`async_collaboration` (manual / Pi)**:
  1. `open` (`mode="async_collaboration"`, `worker_count`: `2` or `4`) → read `policy.md`.
  2. `prepare` each worker → launch native workers passing `instructions` + `cli_command` → `record(status="started", host_agent_id=...)` (or `not_started` if launch failed).
  3. Wait for native terminal outcomes → `record` terminal status (omit `host_agent_id`), call `release_abandoned` for any abandoned claims, and on write failure save the worker's full reply to `file_path` before collecting.
  4. Confirm all prepared workers are terminal/`not_started` → `collect` `receipt_paths` → Main Agent integrates verified changes into the shared project and calls `finish`.
- **`hard` & `relay_climb` (Pi manual orchestration via `subagent-pi` + CLI)**:
  - Use `cli_command` / `delphi/cli.py --state-dir <project>/.kvasir/delphi gestalt-work <subcommand>` (`call`, `merge`, `git-status`, `worktree create|cleanup`, `relay-stage [--migrant-ref-dir ...]`, `relay-eval`, `relay-harvest`, `relay-status`) paired with `subagent-pi` workers.
