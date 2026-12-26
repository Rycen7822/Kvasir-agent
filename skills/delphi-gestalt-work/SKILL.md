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
- **Integrity**: `request_id` (fresh=new; reuse=retry); <=1 claim/worker; `release`/`done` need `claim_version`; claim `ready` only; `apply`→fresh dir. `hard` rejects placeholder evidence (`done`/`SUGGESTION`), folds duplicate `FACT`/`FAIL` echoes, injects `Known Coverage Manifest` + pre-rebase `contention_alerts`, allows active `status` `search` & `FACT`/`BLOCKED` `supersedes`/`retract` (`FAIL`/`DONE` immutable), and supports supervisor-drained `op="recruit"`. `relay_climb` verifies ONLY `keep_files` on clean base & wipes leg scratch.
- **Facts**: Record `started|ended|failed|cancelled|not_started` from outcomes (silence!=terminal); all terminal/`not_started` before `finish`; labels/collect!=approval.

## 3. Entry, Hands-Off Automation & Live Controls (`project`, `workflow: "gestalt_work"`)
- **`open`** *(req `goal`, `request_id`; opt `mode`, inline `input` `<=256 KiB` or `input_path`; omit `run_id`)*:
  - `async_collaboration`: `worker_count` (`2`\|`4`).
  - `hard`: `worker_count` (`2..8`), `starting_workers` (`1..worker_count`), `max_total_workers`, `stagger_seconds`, `quick_retire_seconds`, `workspace_mode` (`git`\|`files`), `verify_cmd`, `reviewer_on_landing`, `referee_*`, `plateau_threshold`, `worker_home_isolation`.
  - `relay_climb`: req `keep_files`, `eval_cmd`, `direction`; opt `unit`, `worker_count` (`1..8`), `max_total_workers`, `swarm_mode` (`greedy`\|`isolated`\|`selective`), `hint_first_leg`, `targets`, `nelson_taper`, `taper_after_waves`, `taper_width`, `diversity_top_m`, `referee_*`, `promotion_gate` (`{confirm_runs, min_se_multiple, prior_spread, se_floor, must_not_regress_gates}` — decoupled `screening_lead`→fresh confirmation).
- **AGY top-level default (hands-off for all 3 modes)**: `open` → **top-level host conversation** only (never swarm worker): `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` (opt `model`/`worker_tasks` in `Args`) → end turn. `async_collaboration` returns collected deliverables for Main Agent code integration & `finish`; `hard`/`relay_climb` run full multi-gen/relay fleets.
- **Live fleet controls**: `status` (`git_progress`/`relay_progress` + CLI `git-status`/`relay-status`); `update` with `op="directive"` (`priority`: `normal`\|`urgent`); `update` with `op="set_phase"` (`exploring`\|`landing`\|`paused`\|`stopping`).
- **Pi / AGY manual mode**: after `open`, **MUST read** `instruction_path` and [manual-flow.md](references/manual-flow.md) **in parallel** before calling manual `prepare`, `record`, `update` (typed ops), `collect`, or `finish` (Pi `hard`/`relay_climb`: `subagent-pi` + CLI).

## 4. Refs
- **Manual flow & typed ops**: [manual-flow.md](references/manual-flow.md) · `delphi/gestalt-work/README.md`.
- **Coord**: [COORDINATION.md](../../delphi/COORDINATION.md) (`batch_prepare,followup,record_delivery,message,recover_delivery`).
- **CLI**: `cli_command`(`call,merge,git-status,worktree,relay-stage,relay-eval,relay-harvest,relay-status`) · [HOSTS.md](../../delphi/HOSTS.md).
