---
name: delphi-gestalt-work
description: Cooperatively investigate, reproduce, or build research artifacts with 2 or 4 asynchronous native workers using DeLM-style atomic task claims and early partial publications via ka_delphi.
---

# Gestalt-Work (`workflow: "gestalt_work"`)

## 1. Routing & Worker Selection
- **Use** for parallelizable investigation, reproduction, or builds where peers claim tasks, publish early `FACT`/`FAIL`/`DONE` snapshots, and parent integrates 1 deliverable. *(NO blind review/adversarial verification → `delphi-idea-spark`/`delphi-ponder-forge`.)*
- **`open` (`mode:"async_collaboration"`) — `worker_count`**: **`2`** *(default)* for coupled builds/repros; **`4`** (`{"worker_count":4}`) ONLY for 4+ loosely coupled tracks.

## 2. Hard Invariants
- **Ownership**: `ka_delphi`=queue/claims/snapshots/receipts; **Host**=launch/wait/message/cancel/limits; **Parent**=goal/budget/`prepare`/`record`/`collect`/abandoned-claim release/integration/`finish`; **Workers**=`status`/`update`(or CLI) in private workspace/scratch, NEVER overwrite project source/spawn agents.
- **Mutations/claims**: `open`/`prepare`/`record`/`update`/`collect`/`finish` ALL need `request_id` (fresh=new intent; reuse=retry only). <=1 active claim/worker; `release`/`done` need `claim_version`; `depends_on`→`ready`/`missing_inputs` (claim ready only). `apply`→fresh private dir.
- **Observed facts**: Record `started`/`ended`/`failed`/`cancelled`/`not_started` from real host outcomes (silence!=terminal). Confirm all workers terminal/`not_started` before `finish`. Labels/collect!=scientific approval.

## 3. `ka_delphi` Actions (`project`, `workflow:"gestalt_work"`, `action`)

|`action`|Required|Optional|Rules & `input_path` JSON|
|---|---|---|---|
|`open`|`goal`,`request_id`|`mode`,`input_path`|Opt:`{"worker_count":2\|4}`. Omit `run_id`.|
|`prepare`|`run_id`,`agent_id`,`request_id`|`input_path`|ASCII `agent_id`(`!="parent"`). Opt:`followup_of`,`task`,`role_path`.|
|`record`|`run_id`,`agent_id`,`status`,`request_id`|`host_agent_id`|`started` **needs** `host_agent_id`; terminal statuses **forbid** it.|
|`status`|`run_id`|`limit`(1..50),`input_path`|Omit:view; `{"after_seq":0,"task_offset":0}`:cursor; `{"publication_id":"...","paths":["@details"]}`:expand; `{"coordination":true,"after_seq":0}`:handoffs.|
|`update`|`run_id`,`input_path`,`request_id`|`limit`|Typed op JSON (below) OR coordination op.|
|`collect`|`run_id`,`receipt_paths`,`request_id`|`limit`|Per-entry results; retry same list+`request_id` for missing files.|
|`finish`|`run_id`,`file_path`,`request_id`|`status`,`input_path`,`limit`|`completed`*(default)*\|`partial`\|`stopped`. `partial`/`stopped` **need** `{"reason":"..."}`.|

**Typed `update` ops** *(templates from `prepare`; limits in `delphi/gestalt-work/README.md`)*:
`create`(`title`), `reserve`(`agent_id`,`title`), `batch`(`items[]`+`depends_on`), `dependencies`(`task_id`,`depends_on`), `claim`(`agent_id`,`task_id`), `release`(`agent_id`,`task_id`,`claim_version`), `note`(`agent_id`,`kind:FACT|FAIL|DONE`,`summary`), `done`(`agent_id`,`task_id`,`claim_version`,`summary`), `apply`(`agent_id`,`publication_id`).

## 4. Parent Flow (`[DELPHI]`=`ka_delphi`)
1. **Open**: `[DELPHI]` `open`(`goal`, new `request_id`, opt `{"worker_count":4}`). `[FILE]` Read `instruction_path`(`policy.md`) once.
2. **Prepare**: `[DELPHI]` `prepare`/slot (`agent_id`=`worker-1`,`worker-2`,...) + new `request_id`.
3. **Launch/Record**: `[HOST]` Launch w/ full `instructions`+`cli_command`. `[DELPHI]` `record`(`started`+`host_agent_id`, or `not_started` without).
4. **Observe**: `[HOST]` Workers use `status`/`update`; wait/message only for real deps. `[DELPHI]` Record `ended`/`failed`/`cancelled` (**omit `host_agent_id`**). Release abandoned claims ONLY after owner terminal. Write fail→`[FILE]` save reply to `file_path`.
5. **Collect/Finish**: `[GATE]` All workers terminal/`not_started`. `[DELPHI]` `collect`(`receipt_paths`). `[FILE]` Integrate & write `<FINAL_PATH>`. `[DELPHI]` `finish`(`file_path`,`status`, opt `{"reason":"..."}`).

## 5. Extensions
- **Coordination**: Load [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for `batch_prepare`/`followup` (new worker in freed slot)/`record_delivery`/`message`/`record_message`/`recover_delivery`/shared `status` (separate cursor).
- **CLI fallback**: `cli_command` or [HOSTS.md](../../delphi/HOSTS.md).
