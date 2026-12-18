# Gestalt-Work

Asynchronous peer cooperation for research investigation, reproduction, prototypes, and engineering builds via `ka_delphi`. Supports two explicit modes:

- **`mode="async_collaboration"`** *(default)*: DeLM v3-style cooperation (`worker_count=2` or `4`) where peers dynamically claim tasks and publish immutable snapshots while the parent integrates one final deliverable.
- **`mode="hard"`**: Zero-LLM-parent autonomous multi-generation relay (`worker_count=2..8`, default `4`) with deterministic evidence verification, cross-boundary `SUGGESTION` governance, live parent `directive`/`set_phase` steering, and local locked Git rolling integration (`integration.git`).

Design references: [DeLM v3](https://arxiv.org/abs/2606.10662v3) ([implementation](https://github.com/yuzhenmao/DeLM)) for atomic claims/partial publications, and decentralized multi-generation peer governance (short-slice retirement, deterministic evidence gating, quick-retire auto-shrinking, and locked fast-forward rolling merges) for `mode="hard"`.

## 1. Mode Selection, Suitability & Configuration

### Choosing `async_collaboration` vs. `hard`

| Mode | Best Fit | Orchestration & Delivery |
| --- | --- | --- |
| **`async_collaboration`** *(default)* | Lightweight or mid-size parallelizable investigation, reproduction, prototype, or coupled build (`worker_count=2` default; `4` ONLY for 4+ loosely coupled modules/tracks). | Parent prepares/records/collects workers and integrates one final deliverable (`policy.md`). |
| **`hard`** | Larger verifiable coding, reproduction, or engineering builds where work decomposes into compact verifiable slices across multiple short-lived worker generations (`worker_count=2..8`, default `4`). | **No LLM parent.** Deterministic background relay manages slots/generations (`hard-policy.md`); workers merge verified commits directly into `gestalt/<run_id>` on local `integration.git` and retire cleanly. |

- **Suitability boundary**: `mode="hard"` excels on tasks with **strong objective verification** (unit/integration tests, build/type checks, reproducible metrics). For weak-verification or subjective open tasks, enable `"reviewer_on_landing": true` (optional read-only landing reviewer after all worker slots exit) or use `delphi-ponder-forge`.
- **Do NOT choose `gestalt_work` when**: You need blind independent ideation/review (`delphi-idea-spark`) or adversarial multi-axis verification without peer draft exchange (`delphi-ponder-forge`).

### `open(mode="hard")` Configuration (`input_path` JSON, all fields optional)

```json
{
  "worker_count": 4,
  "max_total_workers": 16,
  "stagger_seconds": 20,
  "quick_retire_seconds": 300,
  "workspace_mode": "git",
  "verify_cmd": "pytest -q",
  "reviewer_on_landing": false
}
```

- `worker_count`: integer `2..8` (default `4`) — maximum concurrent active slots.
- `max_total_workers`: integer `worker_count..32` (default `min(32, worker_count * 4)`) — total multi-generation worker budget across the run.
- `stagger_seconds`: integer `0..120` (default `20`) — cold-start slot stagger ramp (`slot_idx > 1` delays `(slot_idx - 1) * stagger_seconds`).
- `quick_retire_seconds`: integer `0..1800` (default `300`) — auto-shrinks a slot (stops spawning new generations) when a generation retires `no_work` with 0 completed tasks faster than this threshold and no ready tasks or open suggestions remain.
- `workspace_mode`: `"git"` or `"files"` (default auto-detect: `"git"` if `<project>` is a Git repository with a resolvable `HEAD` commit, else `"files"`; explicit `"git"` fails closed with zero filesystem side effects if `<project>` is not a valid Git repo with `HEAD`).
- `verify_cmd`: optional shell command string (`<= 500` chars), run via `bash -lc` inside each worker worktree before locked merges (and re-run under lock if `origin/gestalt/<run_id>` advanced).
- `reviewer_on_landing`: boolean (default `false`) — run an optional read-only independent reviewer after all worker slots close.

`open(mode="hard")` returns `run_id`, `mode`, `phase` (`"exploring"`), `worker_count`, `config`, `instruction_path` (`hard-policy.md`), `workflow_script_path` (`delphi/gestalt-work/hard_workflow.wf`, which loads the standard `compileall`-clean `delphi/gestalt-work/hard_workflow.py` module via `importlib`), `workflow_args` (`kvasir_root`, `project`, `run_id`), plus `integration_repo`, `integration_branch` (`gestalt/<run_id>`), and `base_commit` when `workspace_mode="git"`.

### Layout, Idempotency & Legacy Compatibility

- **Tool invocation**: `/skill:delphi-gestalt-work` (Pi) / `delphi-gestalt-work` (AGY) via `ka_delphi` (`workflow: "gestalt_work"`).
- **State directory**: `<project>/.kvasir/delphi/gestalt-work/` (`state.sqlite3`, `runs/<run_id>/index.json`, `runs/<run_id>/hard_final.md`, `runs/<run_id>/workers/<agent_id>/...`). Existing pre-hard SQLite databases auto-migrate idempotently on write (and normalize safely on read-only `status`).
- **Ephemeral work & Git directory**: `<project>/.work/gestalt-work/<run_id>/`:
  - `integration.git/` — local bare integration repo (`refs/heads/gestalt/<run_id>`, `refs/gestalt/base`, `merge.lock`)
  - `worktrees/<agent_id>/` — per-generation isolated clone (created by `worktree create`, archived/removed by `worktree cleanup`)
  - `archives/<agent_id>.patch` — uncommitted diff automatically rescued on cleanup
  - `<agent_id>/{workspace,notes}` — per-worker private workspace and scratch notes
- **Read-only project invariant**: Workers NEVER modify `<project>` directly during a run; `apply` always copies into a fresh private imports directory.
- **Idempotency**: ALL mutating actions (`open`, `prepare`, `record`, `update`, `collect`, `finish`) require `request_id` (fresh for new intent; exact reuse for uncertain retries; retries preserve the first saved file version).

## 2. Execution Flows (AGY & Pi Parity)

### A. `mode="async_collaboration"` (Parent-Integrated Flow)

1. `[TOOL: ka_delphi]` `action="open"` → `[FILE]` read `instruction_path` (`policy.md`) once → `action="prepare"` for each worker slot (distinct ASCII `agent_id != "parent"`).
2. `[HOST]` Launch workers with complete `instructions` and `cli_command` → `[TOOL: ka_delphi]` `action="record"` (`status="started"`, `host_agent_id`) or `status="not_started"` (omit `host_agent_id`).
3. `[HOST]` Workers coordinate directly through bounded `status` and typed `update` operations. Use native host waiting/messaging only for concrete dependencies.
4. `[TOOL: ka_delphi]` Record observed terminal outcomes (`ended` | `failed` | `cancelled`; omit `host_agent_id`; silence/elapsed time != terminal). Release abandoned claims ONLY after confirming owner terminal.
5. `[FILE]` On write failure, save the full native reply to `file_path` before collecting → `[TOOL: ka_delphi]` `action="collect"` (`receipt_paths`; retry same list + `request_id` for previously missing files).
6. `[GATE]` Confirm every prepared worker is terminal or `not_started` → integrate shared-source changes and write one UTF-8 final report → `[TOOL: ka_delphi]` `action="finish"` (`completed` | `partial` | `stopped`; `partial`/`stopped` require `{"reason":"..."}`).

### B. `mode="hard"` (Zero-LLM-Parent Hands-Off Fleet)

- **Antigravity (AGY)**:
  1. Call `ka_delphi(action="open", workflow="gestalt_work", mode="hard", goal=..., request_id=..., input_path=...)`.
  2. From the **top-level host conversation** (**NEVER** from inside a swarm worker, where `run_workflow` with `agent(type_name="self")` is disallowed), call:
     `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)`
     (`opened["workflow_script_path"]` points to `delphi/gestalt-work/hard_workflow.wf`, which loads `delphi/gestalt-work/hard_workflow.py` and runs all slots via `asyncio.gather(..., return_exceptions=True)` with `workspace="inherit"` + isolated per-generation worktrees).
  3. **End your turn immediately** — the main conversation stays completely free to chat with the user while the deterministic fleet runs in the background. When all slots converge, the workflow writes `hard_final.md` and notifies the main conversation with branch/merge instructions.
- **Main-session live controls during a `hard` run**:
  - **Check progress**: `ka_delphi(action="status", run_id=...)` + `delphi/cli.py --state-dir <project>/.kvasir/delphi gestalt-work git-status --project <project> --run-id <run_id>`
  - **Steer / inject human directive**: `ka_delphi(action="update", run_id=..., request_id=..., input_path=...)` with `{"op": "directive", "body": "...", "priority": "urgent"}` (pinned to every worker's next `status`/`update` `alerts`)
  - **Trigger graceful landing** *(stops spawning new generations; lets in-flight work finish & merge)*: `ka_delphi(action="update", ...)` with `{"op": "set_phase", "phase": "landing", "reason": "..."}`
  - **Emergency stop**: `ka_delphi(action="update", ...)` with `{"op": "set_phase", "phase": "stopping", "reason": "..."}`
- **Pi host parity**: Pi shares 100% of the same SQLite ledger (`store.py`, `api.py`, `verifier.py`), local Git engine (`git_integration.py`, `cli.py`), and `hard-policy.md`. Because Pi has no AGY `run_workflow` primitive, Pi drives the same `open(mode="hard")` + `worktree create`/`merge`/`worktree cleanup` lifecycle via `subagent-pi` (`pi_spawn_agent` targeting each generation's worktree + `pi_wait_agent_background` reactive slot refill).

## 3. Typed Update Operations (`action="update"`, `input_path` JSON)

| `op` | Required | Optional | Behavior & Limits |
| --- | --- | --- | --- |
| `create` | `op`, `title` | `agent_id`, `description`, `output_scope`, `depends_on` | Add work; exact normalized `title` identifies the same task. |
| `reserve` | `op`, `agent_id`, `title` | `description`, `output_scope`, `depends_on` | Atomically create & claim ready task, or return completed result. |
| `batch` | `op`, `items` (1..100 `{id,title,...}`) | `agent_id` | Create tasks & resolve intra-batch `depends_on` IDs in one transaction. |
| `dependencies` | `op`, `task_id`, `depends_on` | `agent_id` | Parent edits prerequisites of a queued task; cycles & foreign tasks rejected. |
| `claim` | `op`, `agent_id`, `task_id` | — | Atomic first-claimant-wins; <=1 unfinished claim/worker; requires `ready=true`. |
| `release` | `op`, `agent_id` | `task_id`, `claim_version`, `owner_agent_id` | Owner releases claim (`task_id`+`claim_version`); parent may release after terminal owner observation (or batch by `agent_id="parent"` + `owner_agent_id`). |
| `release_abandoned` | `op` | `agent_id` (`"parent"`), `owner_agent_id`, `task_id` | Parent-only crash/orphan recovery: releases claimed tasks whose owners are confirmed terminal (`ended`\|`failed`\|`cancelled`\|`not_started`). |
| `note` | `op`, `agent_id`, `kind`, `summary` | `task_id`, `details`, `paths`, `limitations`, `target_task_id`, `target_agent_id`, `evidence` | `kind` ∈ `FACT`\|`FAIL`\|`BLOCKED`\|`SUGGESTION`\|`DONE`. Use `BLOCKED` (not `FAIL`) for missing prerequisites/environment blockers. `SUGGESTION` requires concrete non-placeholder evidence and forbids targeting own claimed task or self. |
| `resolve_suggestion` | `op`, `agent_id`, `publication_id`, `resolution`, `note` | — | `resolution` ∈ `adopted`\|`declined`; closes an open `SUGGESTION` with what changed or why declined. |
| `done` | `op`, `agent_id`, `task_id`, `claim_version`, `summary` | `details`, `paths`, `limitations`, `merge_commit` | Publishes `DONE`, completes owned task, records optional `merge_commit`, and increments `workers.tasks_completed`. In `mode="hard"`, checked by deterministic evidence verifier. |
| `apply` | `op`, `agent_id`, `publication_id` | `paths` | Copy selected snapshot files into a fresh private imports directory. |
| `retire` | `op`, `agent_id`, `outcome`, `summary` | — | `outcome` ∈ `completed_slice`\|`no_work`\|`blocked`\|`handoff`. Rejected if worker still holds any `claimed` task (must `done` or `release` first). |
| `directive` | `op` + (`body` or `directive_id`+update) | `agent_id` (`"parent"`), `priority` (`normal`\|`urgent`), `directive_id`, `status` (`active`\|`resolved`) | Parent-only pinned human guidance surfaced in `status` and every worker's piggyback `alerts`. |
| `set_phase` | `op`, `phase` | `agent_id` (`"parent"`), `reason` | Parent-only lifecycle control: `phase` ∈ `exploring`\|`landing`\|`paused`\|`stopping`. |

**Field limits**: `title <= 200`, `description <= 8,000`, `summary <= 1,600`, `details <= 100,000`, `limitations <= 2,000`, `evidence <= 2,000`, `note <= 1,600`, `body <= 2,000`, `reason <= 1,600` chars; `paths`/`output_scope`/`depends_on` <= 20 distinct nonempty strings.

**Deterministic evidence verifier (`verifier.py`)**: Pure-text gate (never runs shell commands) rejecting missing/empty values and placeholder claims (`tbd`, `pending`, `not verified`, `unverified`, `should work`, `should pass`, `looks right`, `looks correct`, `seems to work`, `to be verified`, `will verify`, `n/a`) using prefix and word-boundary matching (without false-positiving on `snake_case` identifiers). Enforced globally on `SUGGESTION` (requiring `evidence` or inline `evidence=`/`evidence:` in `summary`) and in `mode="hard"` on `done`/`DONE`. Labels still never substitute for scientific validity.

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

## 4. Status, Cursors, Piggyback `alerts` & Publication Expansion (`action="status"`)

- **Default bounded view** *(omit `input_path`; pass `run_id` and `limit` default 20, max 50)*: Recent events, active-first worker list (`worker_history_count` / `workers_has_more`), task views (`depends_on`, `ready`, `missing_inputs`, `ready_task_ids`), `mode`, `phase`, `config`, `active_directives`, `open_suggestions`, `stale_claims` (`claimed` > 20 min without newer actor activity), `generation_stats` (`worker_count`, `active_slots`, `total_prepared`, `max_total_workers`, `completed_tasks`, `open_tasks`, `merged_commits`), `git_progress` (when `workspace_mode="git"`), plus full derived history at `index_path`.
- **Incremental read cursor + worker `alerts`** *(never sleeps; repeating cursor is non-destructive; paginate while `events_has_more` or `tasks_has_more` is `true`)*:
  ```json
  {"after_seq": 0, "task_offset": 0, "agent_id": "s1-g1"}
  ```
- **Piggyback `alerts`**: Whenever a worker passes `"agent_id"` on `status` OR invokes any worker `update` op, the response includes a compact `alerts` block (`phase`, pinned `active_directives`, `new_peer_failures` <=300 chars since the worker's last cursor, `suggestions_for_me` <=300 chars, `ready_task_ids`, `open_suggestion_count`) and monotonically advances `workers.last_seen_seq`.
- **Publication metadata & selective text expansion** *(combined text budget <= 32 KiB; `"@details"` selects publication commentary without colliding with `details.md`; read binaries/large files via native tools or `apply`)*:
  ```json
  {"publication_id": "PUBLICATION_ID", "paths": ["@details"], "offset": 0, "max_bytes": 8192}
  ```

## 5. Local Locked Git Integration, Shared Coordination & CLI Subcommands

- Optional batch worker prep, saved-role follow-ups (new worker identity in a freed slot), targeted native messages, and missing-file recovery: [../COORDINATION.md](../COORDINATION.md). *(Shared `{"coordination":true,"after_seq":0}` cursor is separate from Gestalt's `{"after_seq","task_offset"}` cursor.)*
- **CLI subcommands** (`delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work ...`, exit `0` on `ok: true`, `1` on failure):

```sh
# 1. Dispatch any ka_delphi gestalt_work JSON call (fallback when MCP is unavailable)
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file /absolute/project/call.json

# 2. Create or archive/clean an isolated per-generation worker clone
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work worktree create --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work worktree cleanup --project /absolute/project --run-id RUN_ID --agent-id s1-g1

# 3. Verify and fast-forward merge worker commits into integration.git under fcntl.flock(LOCK_EX)
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work merge --project /absolute/project --run-id RUN_ID --agent-id s1-g1 --repo-dir /absolute/project/.work/gestalt-work/RUN_ID/worktrees/s1-g1 --task-id TASK_ID

# 4. Read-only integration branch progress summary (commit count, recent commits, diff --stat)
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work git-status --project /absolute/project --run-id RUN_ID
```

`merge` enforces a clean worktree, commits ahead of `origin/gestalt/<run_id>`, optional pre-lock `verify_cmd` execution (`--verify-cmd` / run config, `--verify-timeout` default 300s), exclusive `integration.git/merge.lock` locking, strict `merge-base --is-ancestor` fast-forward checks (returning `needs_rebase: true` with an exact `git fetch && git rebase` retry hint when behind), under-lock re-verification if remote head moved, non-force push (`receive.denyNonFastForwards=true`, hooks bypassed via `core.hooksPath=/dev/null`), and best-effort SQLite `code_merged` event logging — with zero mutations to `<project>`.
