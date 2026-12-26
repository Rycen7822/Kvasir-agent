# Gestalt-Work

Asynchronous peer cooperation and autonomous clean-code optimization swarms via `ka_delphi`. Supports three explicit modes:

- **`mode="async_collaboration"`** *(default)*: DeLM v3-style cooperation (`worker_count=2` or `4`) where peers dynamically claim tasks and publish immutable snapshots while the parent integrates one final deliverable.
- **`mode="hard"`**: Zero-LLM-parent autonomous multi-generation relay (`worker_count=2..8`, default `4`) with deterministic evidence verification, cross-boundary `SUGGESTION` governance, live parent `directive`/`set_phase` steering, local locked Git rolling integration (`integration.git`), a concurrent Two-Gate plateau referee watchdog, and per-generation ephemeral home isolation.
- **`mode="relay_climb"`**: Zero-LLM-parent, zero-peer-chat clean-code relay swarm (`worker_count=1..8`, default `4`) for scalar objective numeric optimization and autoresearch climbs, with host-isolated `relay-eval` & mid-leg promotion, exact byte-level digest integrity (`exact_keep_digest` + read-only `relay/base/`), stateless multi-tier numeric stretch targets, a Top-M structural diversity pool, Nelson Tapering, a diff-aware Two-Gate plateau referee, and an experimental zero-knob opt-in `swarm_mode="selective"` (coupled `t=0` slot charters + read-only `migrant_ref/` dual-code synthesis, provisional pending `ON-MVE`).

Design references: [DeLM v3](https://arxiv.org/abs/2606.10662v3) ([implementation](https://github.com/yuzhenmao/DeLM)) for atomic claims/partial publications, decentralized multi-generation peer governance for `mode="hard"`, Paradigm *Swarm Scaling Laws* / `nanoclimb` for clean-code relay, multi-tier stretch targets, Two-Gate plateau resets, and ephemeral credential isolation, and [Polyphonic Agents](https://arxiv.org/abs/2612.30761) for experimental `swarm_mode="selective"` (`t=0` methodological charters + read-only `migrant_ref/` synthesis). *(Top-M structural diversity rotation and Nelson Tapering are Kvasir-original heuristics rather than upstream NanoClimb algorithms.)*

## 1. Mode Selection, Suitability & Configuration

### Choosing `async_collaboration` vs. `hard` vs. `relay_climb`

| Mode | Best Fit | Orchestration & Delivery |
| --- | --- | --- |
| **`async_collaboration`** *(default)* | Lightweight or mid-size parallelizable investigation, reproduction, prototype, or coupled build (`worker_count=2` default; `4` ONLY for 4+ loosely coupled modules/tracks). | Parent prepares/records/collects workers and integrates one final deliverable (`policy.md`). |
| **`hard`** | Larger verifiable coding, reproduction, or engineering builds where work decomposes into compact verifiable slices across multiple short-lived worker generations (`worker_count=2..8`, default `4`). | **No LLM parent.** Deterministic background relay manages slots/generations (`hard-policy.md`), Two-Gate plateau referee watchdog, and ephemeral home isolation; workers merge verified commits into `gestalt/<run_id>` on local `integration.git` and retire cleanly. |
| **`relay_climb`** | Scalar objective numeric optimization or autoresearch climbs with a deterministic evaluation command (`eval_cmd`) and explicit submission file(s) (`keep_files`) (`worker_count=1..8`, default `4`). | **No LLM parent, zero peer chat.** Clean code-only baton (`relay-policy.md`), host-isolated `relay-eval` with immediate mid-leg global promotion to `.work/gestalt-work/<run_id>/relay/best/`, Top-M diversity pool, Nelson Tapering, Two-Gate referee, and `relay_final.md`. |

- **Suitability boundary**: `mode="hard"` excels on tasks with **strong objective verification** (unit/integration tests, build/type checks, reproducible metrics); for weak-verification or subjective open tasks, enable `"reviewer_on_landing": true` or use `delphi-ponder-forge`. Choose `mode="relay_climb"` whenever progress is governed by one scalar numeric metric (`minimize` | `maximize`) over explicit self-contained `keep_files`.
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
  "reviewer_on_landing": false,
  "referee_enabled": true,
  "referee_interval_seconds": 720,
  "plateau_threshold": 80,
  "worker_home_isolation": true
}
```

- `worker_count`: integer `2..8` (default `4`) — maximum concurrent active slots.
- `starting_workers`: integer `1..worker_count` (default `worker_count`) — initial base slots that relay on ready tasks; when `< worker_count`, reserve slots (`slot > starting_workers`) stay parked at zero cost until an active peer submits an idempotent `op="recruit"` ticket (`handoff_note`, optional `task_id` & `priority`), which `hard_workflow.py` drains deterministically within caps.
- `max_total_workers`: integer `worker_count..32` (default `min(32, worker_count * 4)`) — total multi-generation worker budget across the run.
- `stagger_seconds`: integer `0..120` (default `20`) — cold-start slot stagger ramp (`slot_idx > 1` delays `(slot_idx - 1) * stagger_seconds`).
- `quick_retire_seconds`: integer `0..1800` (default `300`) — retained for config compatibility; `hard_workflow.py` uses demand-gated slot parking (`actionable_demand` + `board_seq` wake-up) so idle slots park while peers work instead of permanently closing mid-run, and exit cleanly at fleet quiescence when no active peers or actionable work remain.
- `workspace_mode`: `"git"` or `"files"` (default auto-detect: `"git"` if `<project>` is a Git repository with a resolvable `HEAD` commit, else `"files"`; explicit `"git"` fails closed with zero filesystem side effects if `<project>` is not a valid Git repo with `HEAD`).
- `verify_cmd`: optional shell command string (`<= 500` chars), run via `bash -lc` inside each worker worktree before locked merges (and re-run under lock if `origin/gestalt/<run_id>` advanced).
- `reviewer_on_landing`: boolean (default `false`) — run an optional read-only independent reviewer after all worker slots close.
- `referee_enabled`: boolean (default `true`) — enable the concurrent Two-Gate qualitative plateau referee watchdog (`referee.py`).
- `referee_interval_seconds`: integer `0..3600` (default `720`; `0` disables watchdog checks) — base wall-clock interval between plateau referee evaluations.
- `plateau_threshold`: integer `0..100` (default `80`) — minimum `plateau_score` required together with `decision == "RESET"` to trigger a clean generation reset.
- `worker_home_isolation`: boolean (default `true`) — stage a disposable per-generation ephemeral home/TMPDIR with OAuth-safe read-only credentials (`isolation.py`).

`open(mode="hard")` returns `run_id`, `mode`, `phase` (`"exploring"`), `worker_count`, `config`, `instruction_path` (`hard-policy.md`), `workflow_script_path` (`delphi/gestalt-work/hard_workflow.wf`, which loads the standard `compileall`-clean `delphi/gestalt-work/hard_workflow.py` module via `importlib`), `workflow_args` (`kvasir_root`, `project`, `run_id`), plus `integration_repo`, `integration_branch` (`gestalt/<run_id>`), and `base_commit` when `workspace_mode="git"`.

#### `mode="hard"` Two-Gate Plateau Referee & Ephemeral Home Isolation

- **Two-Gate Plateau Referee Watchdog (`referee.py`)**: Runs concurrently alongside each active worker generation when `referee_enabled=true` and `referee_interval_seconds > 0`. All activity/progress snippets passed to the referee are budget-redacted (USD amounts like `$12.50` and `cost_usd`/`remaining_usd`/`budget.reached` tokens are stripped). The referee evaluates two strict gates with a strong `CONTINUE` bias: **Gate 1** (past initial codebase inspection and build/test calibration) and **Gate 2** (locked into repetitive failed retries, tiny speculative edits on a frozen broken approach, or idle spinning without merged commits or completed tasks). A reset fires **strictly** when `decision == "RESET"` AND `plateau_score >= plateau_threshold` (malformed outputs fail closed to `CONTINUE`).
- **Mechanical Stall Headroom**: Rather than inflating the qualitative `80` score bar after stalls, consecutive stalled generations per slot scale the first referee check wall-clock floor monotonically by `base_interval * (1.0 + 0.5 * min(consecutive_stalls, 4))` (`1.0x..3.0x`, tracking `+10%` headroom steps up to `0.40`). When a reset triggers, the workflow cancels the stuck generation cleanly, releases abandoned claims (`release_abandoned`), archives uncommitted worktree diffs (`archives/<agent_id>.patch`), logs checks to `runs/<run_id>/workers/<agent_id>/referee_events.jsonl` (summarized as `referee_resets` in `hard_final.md`), and rotates to a fresh next generation.
- **Per-Generation Ephemeral Home & OAuth-Safe Isolation (`isolation.py`)**: When `worker_home_isolation=true`, each generation stages a disposable `.work/gestalt-work/<run_id>/homes/<agent_id>/{tmp,claude_config,nanocode_home}` (`TMPDIR`/`TMP`/`TEMP`, `CLAUDE_CONFIG_DIR`, `NANOCODE_HOME`, `GIT_CEILING_DIRECTORIES`). Only safe credential files are copied as independent `0444` regular files (never symlinks); single-use OAuth `refreshToken`/`refresh_token` fields are stripped whenever an `accessToken`/`access_token` is present to prevent concurrent rotation races, while `gates.sqlite`, `memory`, `AGENTS.md`, `CLAUDE.md`, `history`, and `session` files are excluded. The ephemeral home is forcibly removed on generation exit.
- **Asymmetric Active Board View, Pre-Rebase Contention Alerts & Effort Accounting**: `publications` keeps `FAIL`/`DONE` as strictly immutable tombstones while allowing `FACT`/`BLOCKED` soft curation via `supersedes` on `op="note"`, `op="retract"`, and KV-cache-safe read-only `status({"query": ..., "kind": ...})`. On `needs_rebase`, `git_integration.py` runs a zero-lock post-lock three-way probe before rebase erases conflict traces; repeated multi-peer overlaps surface auto-clearing `contention_alerts` nudging peers to extract decoupled extension seams via `op="reserve"`. `index.json` and `hard_final.md` also emit deterministic `effort_summary` slot accounting (working vs. parked idle hours, coarse rework upper-bound proxy, net retired work, conflict rate/fix time, and `verify_failed` count).

### `open(mode="relay_climb")` Configuration & Architecture (`input_path` JSON)

`open(mode="relay_climb")` stages an immutable clean `base/` snapshot of `<project>` (via `git archive` or clean tree copy), verifies the baseline score deterministically by running `eval_cmd` inside a clean overlay, seeds `best/` and `candidates/<baseline_hash>/`, and returns `run_id`, `mode`, `phase`, `worker_count`, `config`, `instruction_path` (`relay-policy.md`), `workflow_script_path` (`delphi/gestalt-work/relay_workflow.wf`, which loads stdlib-only `delphi/gestalt-work/relay_workflow.py`), `workflow_args`, `baseline_score`, `relay_dir`, and `best_dir`.

| Field | Required | Type / Range | Default | Purpose |
| --- | --- | --- | --- | --- |
| `keep_files` | Yes | `1..50` distinct relative file paths | — | Self-contained submission files (regular non-symlink files inside `<project>`, outside excluded dirs). |
| `eval_cmd` | Yes | non-empty string (`<= 1000` chars) | — | Deterministic evaluator command executed inside a clean overlay; prints numeric score to stdout (`kvasir_score=`, `score=`, JSON `{"score":...}`, or final finite number). |
| `direction` | Yes | `"minimize"` \| `"maximize"` | — | Objective optimization direction (strict improvement requires delta `> 1e-9`). |
| `unit` | No | string (`<= 40` chars) | `""` | Optional metric display unit (e.g. `"ms"`, `"val_bpb"`). |
| `worker_count` | No | int `1..8` | `4` | Initial concurrent swarm slots. |
| `max_total_workers` | No | int `worker_count..64` | `min(32, worker_count * 4)` | Total worker legs across all slots and waves. |
| `swarm_mode` | No | `"greedy"` \| `"isolated"` \| `"selective"` | `"greedy"` | `"greedy"` shares global breakthroughs & Top-M diversity pool across slots; `"isolated"` runs independent per-slot islands seeded from immutable `base/`; `"selective"` *(experimental, requires `worker_count >= 2`, provisional pending `ON-MVE`)* couples one-shot `t=0` slot charters with read-only `migrant_ref/` dual-code combine waves (`Relay Hint` auto-OFF). |
| `hint_first_leg` | No | boolean | `false` | When `false`, leg 0 starts unhinted; when `true`, applies target/stretch hints from leg 0. |
| `targets` | No | list of `<= 20` finite numbers | `[]` | Optional strictly monotone milestone rungs in `direction`. |
| `eval_timeout_seconds` | No | int `1..3600` | `300` | Per-evaluation wall-clock timeout (process group reaped on timeout). |
| `referee_enabled` | No | boolean | `true` | Enable concurrent Two-Gate qualitative plateau referee watchdog. |
| `referee_interval_seconds` | No | int `0..3600` | `720` | Base interval between referee checks (`0` disables). |
| `plateau_threshold` | No | int `0..100` | `80` | Minimum `plateau_score` with `decision == "RESET"` to reset a leg. |
| `nelson_taper` | No | boolean | `true` | Enable Nelson Tapering (wide early waves → narrow late polishing) in `"greedy"` mode. |
| `taper_after_waves` | No | int `1..10` | `2` | Early plastic wave count before tapering and global incumbent convergence. |
| `taper_width` | No | int `1..worker_count` | `1` | Remaining active slot count after tapering (`slot_idx > taper_width` retire cleanly as `nelson_tapered`). |
| `diversity_top_m` | No | int `1..4` | `2` | Number of top structurally distinct candidates (`keep_hash`) rotated across slots during early plastic waves (`wave <= taper_after_waves`). |
| `stagger_seconds` | No | int `0..120` | `5` | Cold-start stagger delay per slot (`(slot_idx - 1) * stagger_seconds`). |

#### `mode="relay_climb"` Core Invariants & Mechanisms

- **Clean-Code Baton & Integrity Invariants**: Zero peer chat and zero narrative handover prose pass between legs — only verified `keep_files` survive. `open()` writes `relay/base/` bottom-up read-only (`0o444`/`0o555`, skipping symlinks) and records a 64-hex raw-byte `baseline_exact_digest`. Each leg stages into ephemeral `.work/gestalt-work/<run_id>/relay/legs/<agent_id>/{work,home}` (plus an immutable `host-legs/<agent_id>/seed_snapshot/` and optional read-only `migrant_ref/` on `selective` combine legs), and `relay-harvest` deduplicates unverified edits via 64-hex `exact_keep_digest` (so Python indentation edits are never silently skipped) and completely wipes `legs/<agent_id>` and `seed_snapshot/` in `finally`.
- **Host-Isolated `relay-eval` & Mid-Leg Promotion**: Workers invoke `relay-eval` early and after every promising candidate. The host copies ONLY `keep_files` from the leg's `work/` (or optional `--candidate`) onto a throwaway clean copy of `base/` with isolated `TMPDIR` and stripped `GIT_*` env vars, computes both 16-hex whitespace-collapsed `keep_hash` and 64-hex exact raw-byte `exact_keep_digest` on the isolated verify copy, executes `eval_cmd`, checkpoints leg improvements under `host-legs/<agent_id>/best_candidate`, atomically upserts into SQLite (`relay_evals`, `relay_candidates`) under `relay.lock`, gates `candidates/<keep_hash>/` writes so worse colliding candidates never overwrite winning snapshots, and immediately promotes global breakthroughs into `.work/gestalt-work/<run_id>/relay/best/`.
- **Diff-Aware Two-Gate Referee (`referee_enabled=true` default)**: Because relay legs have no per-leg turn, USD, or wall-clock cap, the concurrent Two-Gate plateau referee is the sole circuit breaker against prolonged local sweeps. On each check, the watchdog passes a budget-redacted, line-preserving unified code diff (`seed_snapshot -> best_candidate` and live `work_dir` edits + edit age) alongside strict running-best `[NEW BEST]` eval telemetry (and `[COMBINE_LEG]` context during `selective` combines).
- **Multi-Tier Pure-Numeric Stretch Targets (`greedy` / `isolated`)**: Unhinted on Wave-1 baseline legs (unless `hint_first_leg=true`), milestone rungs from `targets`, or stateless dynamic stretch hints cycling `medium` / `bold` / `tight` across slots/waves (stepping down on consecutive stalls, with zero algorithmic prose and overflow-safe deterministic `2%`/`5%`/`9%` fallback). Automatically disabled inside `swarm_mode="selective"` (while still honoring explicit user `targets`).
- **Top-M Anti-Crowding-Out Diversity Pool & Nelson Tapering (Kvasir Heuristics)**: Candidates are deduplicated structurally by 16-hex `keep_hash`. In `"greedy"` mode with `diversity_top_m > 1`, slots rotate across `top_candidates[:diversity_top_m]` during `wave <= taper_after_waves` (or across all waves when `nelson_taper=false`). When `nelson_taper=true`, once `wave > taper_after_waves` and the incumbent has improved over baseline, excess slots (`slot_idx > taper_width`) retire cleanly (`nelson_tapered`).
- **Experimental `swarm_mode="selective"` *(provisional pending `ON-MVE`, requires `worker_count >= 2`, 0 extra `open()` knobs)***: Generates one-shot `t=0` orthogonal `(representation, construction, improvement)` slot charters persisted at `relay/slot_charters.json` (falling back safely to `isolated_no_migration` if charter generation fails), maintains immutable content-addressed `islands/slot-XX/snapshots/{exact_keep_digest}/` + atomic `meta.json` under an in-process `asyncio.Lock`, and after 1 warmup wave runs deterministic zero-LLM `rule_combine` waves mounting the slot's local best read-only at `migrant_ref/` while seeding `work_dir` from the best unseen stronger peer. Combine legs update the slot's island strictly when beating both parents (`leg_best` strictly beats `starting_score` AND `leg_best_exact_digest != peer_exact_digest`).
- **Operational Routing (`budget depth × latent basin rarity`, NOT domain labels)**:
  - Shallow budget (`<= 4` waves/slot, e.g., default `W=4, max_total_workers=16`) or abundant strong basins (`> 50%` seed hit rate) → `swarm_mode="greedy", nelson_taper=true`.
  - Moderate budget (`>= 4–6` waves/slot) with Wave-1 crowding-out risk → `swarm_mode="greedy", nelson_taper=false, diversity_top_m=3..4` or `swarm_mode="isolated"`.
  - Deep budget (`>= 5–6` waves/slot, e.g., `W=4, max_total_workers>=24`) AND rare basins needing orthogonal component fusion (`<= 20%` unguided hit rate) → experimental opt-in `swarm_mode="selective"` (`worker_count >= 2`).
- **Safe Manual Copy-Back (Non-Destructive)**: `<project>` is NEVER modified during a run. When all slots exit, the workflow writes `.kvasir/delphi/gestalt-work/runs/<run_id>/relay_final.md` with score trajectory, Top-M table, per-leg telemetry, selective charter/combine summary (when applicable), referee audit, and exact `cp` commands from `.work/gestalt-work/<run_id>/relay/best/<rel>` to `<project>/<rel>`.

### Layout, Idempotency & Legacy Compatibility

- **Tool invocation**: `/skill:delphi-gestalt-work` (Pi) / `delphi-gestalt-work` (AGY) via `ka_delphi` (`workflow: "gestalt_work"`).
- **State directory**: `<project>/.kvasir/delphi/gestalt-work/` (`state.sqlite3`, `runs/<run_id>/index.json`, `runs/<run_id>/hard_final.md` or `relay_final.md`, `runs/<run_id>/workers/<agent_id>/...`). Legacy SQLite databases auto-migrate idempotently (`relay_evals`, `relay_candidates`, `workers.metadata_json`) on write and normalize safely on read-only `status`.
- **Ephemeral work, Git & Relay directory**: `<project>/.work/gestalt-work/<run_id>/`:
  - `integration.git/` — local bare integration repo (`refs/heads/gestalt/<run_id>`, `refs/gestalt/base`, `merge.lock`) (`hard` + `git`)
  - `worktrees/<agent_id>/` & `archives/<agent_id>.patch` — per-generation isolated clones and rescued uncommitted diffs (`hard` + `git`)
  - `homes/<agent_id>/` — ephemeral per-generation `TMPDIR`/credential home wiped on exit (`hard` with `worker_home_isolation=true`)
  - `relay/{base,best,candidates,legs,host-legs,relay.lock}` — clean base snapshot, global best `keep_files`, Top-M snapshots, ephemeral leg sandboxes (wiped on harvest), and host leg checkpoints/audit logs (`relay_climb`)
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

### B. `mode="hard"` & `mode="relay_climb"` (Zero-LLM-Parent Hands-Off Fleets)

- **Antigravity (AGY)**:
  1. Call `ka_delphi(action="open", workflow="gestalt_work", mode="hard"|"relay_climb", goal=..., request_id=..., input_path=...)`.
  2. From the **top-level host conversation** (**NEVER** from inside a swarm worker, where `run_workflow` with `agent(type_name="self")` is disallowed), call:
     `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)`
     (`opened["workflow_script_path"]` points to `hard_workflow.wf` or `relay_workflow.wf`, which load the stdlib-only `hard_workflow.py` / `relay_workflow.py` supervisors and run all slots via `asyncio.gather(..., return_exceptions=True)`).
  3. **End your turn immediately** — the main conversation stays completely free to chat with the user while the deterministic fleet runs in the background. On completion, the workflow writes `hard_final.md` (with merge instructions) or `relay_final.md` (with safe copy-back commands from `relay/best/`) and wakes the main conversation.
- **Main-session live controls during `hard` or `relay_climb` runs**:
  - **Check progress**: `ka_delphi(action="status", run_id=...)` (returns `git_progress` in `hard` or `relay_progress` in `relay_climb`) + `delphi/cli.py --state-dir <project>/.kvasir/delphi gestalt-work git-status` (`hard`) or `relay-status` (`relay_climb`)
  - **Steer / inject human directive**: `ka_delphi(action="update", run_id=..., request_id=..., input_path=...)` with `{"op": "directive", "body": "...", "priority": "urgent"}` (pinned to every worker's `alerts` in `hard` and next-leg prompt in `relay_climb`)
  - **Trigger graceful landing** *(stops spawning new generations/legs; lets in-flight work finish)*: `ka_delphi(action="update", ...)` with `{"op": "set_phase", "phase": "landing", "reason": "..."}`
  - **Pause / Emergency stop**: `ka_delphi(action="update", ...)` with `{"op": "set_phase", "phase": "paused"|"stopping", "reason": "..."}`
- **Pi host parity**: Pi shares 100% of the same SQLite ledger (`store.py`, `api.py`, `verifier.py`), local Git engine (`git_integration.py`), relay engine (`relay_eval.py`, `relay_engine.py`), and CLI subcommands (`cli.py`), substituting `subagent-pi` (`pi_spawn_agent` + `pi_wait_agent_background`) for AGY's automated `run_workflow`. *(AGY automates `relay_climb` including `selective` chartering/combine scheduling via `relay_workflow.py`; Pi operators invoke `relay-stage [--migrant-ref-dir ...]` and `relay-harvest` manually via CLI when driving custom loops.)*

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
| `directive` | `op` + (`body` or `directive_id`+update) | `agent_id` (`"parent"`), `priority` (`normal`\|`urgent`), `directive_id`, `status` (`active`\|`resolved`) | Parent-only pinned human guidance surfaced in `status` and every worker's piggyback `alerts` (`hard`) or leg prompt (`relay_climb`). |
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

- **Default bounded view** *(omit `input_path`; pass `run_id` and `limit` default 20, max 50)*: Recent events, active-first worker list (`worker_history_count` / `workers_has_more`), task views (`depends_on`, `ready`, `missing_inputs`, `ready_task_ids`), `mode`, `phase`, `config`, `active_directives`, `open_suggestions`, `stale_claims` (`claimed` > 20 min without newer actor activity), `generation_stats` (`worker_count`, `active_slots`, `total_prepared`, `max_total_workers`, `completed_tasks`, `open_tasks`, `merged_commits`), `git_progress` (when `hard` + `workspace_mode="git"`), `relay_progress` (when `relay_climb`: `baseline_score`, `incumbent_score`, `incumbent_agent_id`, `incumbent_hash`, `eval_count`, `top_candidates`, `pool_consecutive_stalls`, `best_dir`), plus full derived history at `index_path`.
- **Incremental read cursor + worker `alerts`** *(never sleeps; repeating cursor is non-destructive; paginate while `events_has_more` or `tasks_has_more` is `true`)*:
  ```json
  {"after_seq": 0, "task_offset": 0, "agent_id": "s1-g1"}
  ```
- **Piggyback `alerts`**: Whenever a worker passes `"agent_id"` on `status` OR invokes any worker `update` op, the response includes a compact `alerts` block (`phase`, pinned `active_directives`, `new_peer_failures` <=300 chars since the worker's last cursor, `suggestions_for_me` <=300 chars, `ready_task_ids`, `open_suggestion_count`) and monotonically advances `workers.last_seen_seq`.
- **Publication metadata & selective text expansion** *(combined text budget <= 32 KiB; `"@details"` selects publication commentary without colliding with `details.md`; read binaries/large files via native tools or `apply`)*:
  ```json
  {"publication_id": "PUBLICATION_ID", "paths": ["@details"], "offset": 0, "max_bytes": 8192}
  ```

## 5. Local Locked Git, Relay-Climb & Shared Coordination CLI Subcommands

- Optional batch worker prep, saved-role follow-ups (new worker identity in a freed slot), targeted native messages, and missing-file recovery: [../COORDINATION.md](../COORDINATION.md). *(Shared `{"coordination":true,"after_seq":0}` cursor is separate from Gestalt's `{"after_seq","task_offset"}` cursor.)*
- **CLI subcommands** (`delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work ...`, exit `0` on `ok: true`, `1` on failure):

```sh
# 1. Dispatch any ka_delphi gestalt_work JSON call (fallback when MCP is unavailable)
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file /absolute/project/call.json

# 2. Hard mode Git: create or archive/clean an isolated per-generation worker clone
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work worktree create --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work worktree cleanup --project /absolute/project --run-id RUN_ID --agent-id s1-g1

# 3. Hard mode Git: verify and fast-forward merge worker commits into integration.git under fcntl.flock(LOCK_EX)
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work merge --project /absolute/project --run-id RUN_ID --agent-id s1-g1 --repo-dir /absolute/project/.work/gestalt-work/RUN_ID/worktrees/s1-g1 --task-id TASK_ID

# 4. Hard mode Git: read-only integration branch progress summary
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work git-status --project /absolute/project --run-id RUN_ID

# 5. Relay-Climb: host-isolated clean-overlay candidate evaluation & mid-leg promotion
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-eval --project /absolute/project --run-id RUN_ID --agent-id s1-g1 [--candidate /path/to/candidate]

# 6. Relay-Climb: read-only score progression & Top-M candidate summary
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-status --project /absolute/project --run-id RUN_ID

# 7. Relay-Climb (supervisor/Pi): stage an isolated leg sandbox (opt. read-only migrant_ref/) or harvest & wipe
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-stage --project /absolute/project --run-id RUN_ID --agent-id s1-g1 [--seed-dir /path/to/seed --seed-score 1.23 --migrant-ref-dir /path/to/local_best]
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-harvest --project /absolute/project --run-id RUN_ID --agent-id s1-g1 [--seed-hash HASH --starting-score 1.23 --stop-reason completed]
```

`merge` enforces a clean worktree, commits ahead of `origin/gestalt/<run_id>`, optional pre-lock `verify_cmd` execution (`--verify-cmd` / run config, `--verify-timeout` default 300s), exclusive `integration.git/merge.lock` locking, strict `merge-base --is-ancestor` fast-forward checks (returning `needs_rebase: true` with an exact `git fetch && git rebase` retry hint when behind), under-lock re-verification if remote head moved, non-force push (`receive.denyNonFastForwards=true`, hooks bypassed via `core.hooksPath=/dev/null`), and best-effort SQLite `code_merged` event logging — with zero mutations to `<project>`.
