---
name: delphi-gestalt-work
description: "Peer builds & climbs via ka_delphi: async_collaboration (2|4), hard (2..8, locked Git), or relay_climb (1..8, scalar climbs)."
---

# Gestalt-Work (`workflow: "gestalt_work"`)

## 1. Modes
*(Blind review/disproof→`delphi-idea-spark`/`delphi-ponder-forge`.)*
- **`async_collaboration`** *(default, 2|4)*: coupled peer investigation/builds w/ parent integration.
- **`hard`** *(2..8 slots, multi-gen relay, locked Git, Two-Gate plateau referee, ephemeral home isolation)*: verifiable engineering/repro builds, no LLM parent *(weak verify: `reviewer_on_landing:true`/ponder-forge)*.
- **`relay_climb`** *(1..8 slots, zero peer chat, clean code-only baton, host-isolated `relay-eval`+mid-leg promotion, multi-tier stretch hints, Top-M diversity, Nelson tapering, Two-Gate referee; exp. `selective` w/ t=0 charters+`migrant_ref/`)*: scalar climbs, no LLM parent.

## 2. Invariants
- **Ownership**: `ka_delphi`=ledger/claims/snapshots/directives; **Host**=launch/wait/msg/cancel; **Main**=`open`/steers (`async`:`prepare,record,collect`,integrate,`finish`; `hard`/`relay_climb`:workflow relays); **Workers**=isolated dir only (no project edits/nesting).
- **Integrity**: `request_id` (fresh=new; reuse=retry); <=1 claim/worker; `release`/`done` need `claim_version`; claim `ready` only; `apply`→fresh dir. `hard` rejects placeholder evidence (`done`/`SUGGESTION`), folds duplicate `FACT`/`FAIL` echoes (`echo_folded`), & injects a `Known Coverage Manifest`. `relay_climb` verifies ONLY self-contained `keep_files` on clean base & wipes leg scratch.
- **Facts**: Record `started|ended|failed|cancelled|not_started` from outcomes (silence!=terminal); all terminal/`not_started` before `finish`; labels/collect!=approval.

## 3. `ka_delphi` (`project,workflow:"gestalt_work"`; `run_id`!=`open`; mutations need `request_id`; `P`=`input`\|`input_path`)

|Action|Args|Rules & JSON `P`|
|---|---|---|
|`open`|`goal`;*`mode`,P*|`async_collaboration`:`worker_count(2\|4)`. `hard`:`worker_count(2..8),max_total_workers,stagger_seconds,quick_retire_seconds,workspace_mode(git\|files),verify_cmd,reviewer_on_landing,referee_enabled,referee_interval_seconds,plateau_threshold,worker_home_isolation`. `relay_climb`:req `keep_files,eval_cmd,direction`; opt `unit,worker_count(1..8),max_total_workers,swarm_mode(greedy|isolated|selective),hint_first_leg,targets,nelson_taper,taper_after_waves,taper_width,diversity_top_m,referee_*`.|
|`prepare`|`agent_id`;*P*|ASCII `agent_id!=parent`; opt `followup_of,task,role_path`.|
|`record`|`agent_id,status`;*`host_agent_id`*|`started` needs `host_agent_id`; terminal forbids it.|
|`status`|*`limit(1..50)`,P*|View(`git`/`relay_progress`); `{after_seq,task_offset,agent_id}`:cursor+`alerts`; `{publication_id,paths:["@details"]}`:expand; `{coordination:true,after_seq}`:handoffs.|
|`update`|P;*`limit`*|Typed or coord op.|
|`collect`|`receipt_paths`;*`limit`*|Per-entry; retry list+`request_id` if missing.|
|`finish`|`file_path`;*`status`,P,`limit`*|`completed|partial|stopped` (`reason` if non-`completed`).|

**Typed ops** *(templates:`prepare`; limits:`delphi/gestalt-work/README.md`)*:
`create, reserve, batch(depends_on), dependencies, claim, release(claim_version), release_abandoned(parent)`, `note(FACT|FAIL|BLOCKED|SUGGESTION|DONE, target_task_id/evidence), resolve_suggestion(adopted|declined), done(claim_version, merge_commit), apply, retire(completed_slice|no_work|blocked|handoff)`, `directive(parent), set_phase(parent:exploring|landing|paused|stopping)`.

## 4. Flows
- **`async_collaboration`**: `open`→AGY `run_workflow` (below) OR manual `policy.md`→`prepare`→launch(`instructions`+`cli_command`)→`record(started+host_agent_id|not_started)`→terminal(no `host_agent_id`), `release_abandoned` (write fail→`file_path`)→all terminal/`not_started`→`collect`→Main integrates & `finish`.
- **`hard` & `relay_climb` (AGY hands-off)**: `open`→**top-level host conversation** only (never swarm worker): `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)`→end turn (Pi:`subagent-pi`+CLI). Controls: `status`+`git-status`/`relay-status`; `directive`; `set_phase(landing|paused|stopping)`.

## 5. Refs
- **Coord**: [COORDINATION.md](../../delphi/COORDINATION.md) (`batch_prepare,followup,record_delivery,message,recover_delivery`).
- **CLI**: `cli_command`(`call,merge,git-status,worktree,relay-eval,relay-status`) · [HOSTS.md](../../delphi/HOSTS.md).
