---
name: delphi-gestalt-work
description: Cooperative peer builds/repros via ka_delphi: async_collaboration (2|4) or hands-off hard mode (2..8 slots, locked Git).
---

# Gestalt-Work (`workflow: "gestalt_work"`)

## 1. Modes
*(No blind review/adversarial verification → `delphi-idea-spark`/`delphi-ponder-forge`.)*
- **`mode="async_collaboration"`** *(default; `worker_count`: `2` or `4`)*: lightweight/mid-size parallel investigation or coupled builds w/ parent integration.
- **`mode="hard"`** *(default `4` slots, `2..8`, multi-gen relay + local locked Git)*: larger verifiable coding/repro/engineering builds, NO LLM parent. *(Weak verification: `reviewer_on_landing:true` or `delphi-ponder-forge`.)*

## 2. Invariants
- **Ownership**: `ka_delphi`=queue/claims/snapshots/receipts/directives; **Host**=launch/wait/msg/cancel; **Parent/Main**=`open`/steers (`async_collaboration`:`prepare`/`record`/`collect`/integrate/`finish`; `hard`:workflow relays slots); **Workers**=`status`/`update`/CLI in worktree/private dir; never edit project source/spawn agents.
- **Mutations**: Need `request_id` (fresh=new; reuse=retry). <=1 claim/worker; `release`/`done` need `claim_version`; claim `ready` only; `apply`→fresh dir. `hard` blocks placeholder evidence on `done`/`SUGGESTION` (`SUGGESTION` requires concrete evidence).
- **Observed facts**: Record `started`/`ended`/`failed`/`cancelled`/`not_started` from real outcomes (silence!=terminal). All terminal/`not_started` before `finish`. Labels/collect!=approval.

## 3. `ka_delphi` (`project`,`workflow:"gestalt_work"`; `run_id` except `open`; mutations need `request_id`)

|Action|Args|Rules & `input_path`|
|---|---|---|
|`open`|`goal`;*`mode`,`input_path`*|`async_collaboration`:`worker_count`(2\|4); `hard`:`worker_count`(2..8),`max_total_workers`,`stagger_seconds`,`quick_retire_seconds`,`workspace_mode`(git\|files),`verify_cmd`,`reviewer_on_landing`.|
|`prepare`|`agent_id`;*`input_path`*|ASCII `agent_id`!=`parent`; opt `followup_of`,`task`,`role_path`.|
|`record`|`agent_id`,`status`;*`host_agent_id`*|`started` needs `host_agent_id`; terminal forbids it.|
|`status`|*`limit`(1..50),`input_path`*|View; `{after_seq,task_offset,agent_id}`:cursor+`alerts`; `{publication_id,paths:["@details"]}`:expand; `{coordination:true,after_seq}`:handoffs.|
|`update`|`input_path`;*`limit`*|Typed op (below) or coordination op.|
|`collect`|`receipt_paths`;*`limit`*|Per-entry; retry same list+`request_id` if missing.|
|`finish`|`file_path`;*`status`,`input_path`,`limit`*|`completed`/`partial`/`stopped` (non-`completed` needs `reason`).|

**Typed ops** *(templates:`prepare`; limits:`delphi/gestalt-work/README.md`)*:
`create`, `reserve`, `batch`(depends_on), `dependencies`, `claim`, `release`(claim_version), `release_abandoned`(parent), `note`(FACT|FAIL|BLOCKED|SUGGESTION|DONE, opt target_task_id/evidence), `resolve_suggestion`(adopted|declined), `done`(claim_version, opt merge_commit), `apply`, `retire`(completed_slice|no_work|blocked|handoff), `directive`(parent), `set_phase`(parent:exploring|landing|paused|stopping).

## 4. Flows
- **`async_collaboration`**: `open`→read `instruction_path`(`policy.md`)→`prepare`/slot→launch(`instructions`+`cli_command`)→`record`(`started`+`host_agent_id`\|`not_started`)→`record` terminal(no `host_agent_id`), release abandoned only after terminal owner (write fail→save to `file_path`)→all terminal/`not_started`→`collect`→integrate & `finish`.
- **`hard` (AGY hands-off)**: `open(mode="hard")` (`instruction_path`=`hard-policy.md`)→from **top-level host conversation** (never swarm worker), run `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)`→end turn (main chat stays free; Pi:`subagent-pi`+CLI/Git). **Main-session controls**:
  - Progress: `ka_delphi(action="status")` + `delphi/cli.py ... gestalt-work git-status`
  - Steer: `ka_delphi(action="update", op="directive")`
  - Land: `ka_delphi(action="update", op="set_phase", phase="landing")`
  - Stop: `ka_delphi(action="update", op="set_phase", phase="stopping")`

## 5. Refs
- **Coord**: [COORDINATION.md](../../delphi/COORDINATION.md) (`batch_prepare`/`followup`/`record_delivery`/`message`/`recover_delivery`/shared `status`).
- **CLI/Git**: `cli_command`(`call`/`merge`/`git-status`/`worktree`) or [HOSTS.md](../../delphi/HOSTS.md).
