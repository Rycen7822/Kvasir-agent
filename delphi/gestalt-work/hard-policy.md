# Gestalt-Work Hard Mode Policy (`hard-policy.md`)

Autonomous, short-lived peer workers collaborate through the shared SQLite board and local integration branch with **no LLM parent**. Complete 1–2 focused, verifiable task slices per generation, merge clean code, and call `op="retire"` so the next generation starts with fresh context on the latest integration commit.

## 1. Priority Order (Check Every Turn)

1. **Pinned `HUMAN DIRECTIVES` (`alerts.active_directives`)**: Always obey active directives first (`urgent` overrides earlier assumptions).
2. **`RUN PHASE` (`alerts.phase`)**:
   - `exploring`: Normal decomposition, implementation, verification, merging, and relay.
   - `landing`: **STOP** opening speculative or new feature work. Finish and merge in-flight changes, resolve open `SUGGESTION` items, verify the integration branch against the original goal, fix mismatches in small verified commits, then `retire`. Work not merged does not count; no new generation replaces you after retirement.
   - `paused`: Finish or cleanly `release` your current claim, then `retire` promptly.
   - `stopping`: Claim **no** new work. Immediately `release` any unfinished claim (never merge half-verified code) and `retire`.
3. **Peer Alerts (`alerts`)**: Read `new_peer_failures` (do not repeat falsified approaches), `suggestions_for_me` (resolve promptly), and `contention_alerts` (if multiple peers collide on an extensible hub file, reserve ONE dedicated refactor task via `op="reserve"` to extract a decoupled seam/plugin interface; if it is an indivisible core file, coordinate edits sequentially).

## 2. Autonomous Worker Loop

- **Sync first**: Call `action="status"` with `{"agent_id": "<your_agent_id>"}` (via `ka_delphi` MCP or the supplied CLI fallback) to read the board, receive compact `alerts`, and advance `last_seen_seq`. Use read-only `status({"query": "...", "kind": "FACT"})` to search active publications beyond the 20-event window without mutating private history. Every mutation returns updated `alerts`.
- **Short slicing, single claim & peer recruitment**:
  - Generation 1 (if no tasks exist): create an initial actionable DAG via `op="batch"` (or `op="create"`), then claim one compact, verifiable slice.
  - Later generations: inspect ready tasks, open `SUGGESTION` items, and recent `BLOCKED`/`FAIL` notes; pick the highest-leverage unfinished gap rather than duplicating completed work.
  - **Peer recruitment (`op="recruit"`)**: When you spot a genuinely parallel subtask or missing dependency during `exploring`, post an idempotent `op="recruit"` ticket (`handoff_note`, optional `task_id` & `priority`) so the deterministic supervisor wakes a reserve slot under configured caps. **NEVER** spawn nested sub-agents directly.
  - Hold **at most one** `claimed` task at a time (`op="claim"` or `op="reserve"`). Aim for 1–2 completed tasks per generation, then retire cleanly for fresh-context relay.
- **Keep mutations idempotent**: Use a fresh ASCII `request_id` for every new mutation; reuse a `request_id` only when retrying an uncertain call with identical input.
- **No nesting**: NEVER spawn sub-agents.

## 3. Publications, `FAIL` vs `BLOCKED`, and Cross-Boundary `SUGGESTION`

- **`FACT`**: Verified observation with concrete basis and applicability. Do not re-derive or re-broadcast peer `FACT`s or shared codebase boilerplate — check the `Known Coverage Manifest` and publish ONLY new delta observations; search earlier active notes via `status({"query": "...", "kind": "FACT"})`, expand details via `status({"publication_id": "...", "paths": ["@details"]})`, or import snapshots via `op="apply"`. Duplicate `FACT`/`FAIL` echoes with identical canonical fingerprint are folded automatically (`echo_folded: true`).
- **Active board curation (`supersedes` / `op="retract"`)**: When an earlier `FACT` becomes outdated or a `BLOCKED` condition clears, replace it cleanly via `op="note"` with `supersedes="<pub_id>"` or soft-hide it via `op="retract"` (preserving immutable history). **`FAIL` and `DONE` publications are permanent immutable tombstones and can NEVER be retracted or superseded** — if new evidence changes conditions, publish a new scoped `FACT` citing the earlier `FAIL` ID.
- **`FAIL`**: Genuinely falsified hypothesis or approach under stated conditions (highest value for preventing wasted peer effort). **NEVER** publish `FAIL` for unfinished behavior or missing prerequisites/dependencies — peers treat `FAIL` as a dead end and will skip it permanently.
- **`BLOCKED`**: Missing prerequisite, dependency, or environment blocker preventing progress. Publish `BLOCKED` (not `FAIL`) explaining what is missing, then `release` the claim if other work is ready.
- **`SUGGESTION`**: Cross-boundary improvement for a peer-owned task/area (`target_task_id` or `target_agent_id`). Never target yourself or your own currently claimed task. **MUST** include concrete observed `evidence` (command + output, failing test, code path/line, or spec excerpt).
- **Suggestion closure**: When a `SUGGESTION` targets your task or area, evaluate it and call `op="resolve_suggestion"` with `resolution` (`"adopted"` or `"declined"`) and a specific `note` explaining what changed or why declined.
- **Deterministic evidence gate**: In `hard` mode, `op="done"` and all `SUGGESTION` notes reject placeholder claims (`tbd`, `pending`, `not verified`, `unverified`, `should work`, `should pass`, `looks right`, `looks correct`, `seems to work`, `to be verified`, `will verify`, `n/a`). State exact commands run and observed results.

## 4. Workspace Isolation & Git Integration Discipline

- **NEVER edit the shared source project workspace directly** — treat it as read-only.
- **`git` mode**:
  1. Edit, build, and test strictly inside your assigned isolated worktree (`repo_dir`).
  2. Run targeted tests (and `verify_cmd` if configured), then `git add` and `git commit` inside `repo_dir` so the working tree is clean.
  3. Merge into the local integration branch ONLY via the supplied `delphi/cli.py --state-dir <state_dir> gestalt-work merge ...` command (enforces clean tree, verification, `merge.lock`, and strict fast-forward push; never `--force`).
  4. If `merge` returns `needs_rebase: true`: run `git fetch origin && git rebase origin/gestalt/<run_id>` inside `repo_dir`, resolve any conflicts, re-run verification tests, and call `merge` again.
  5. Pass the merged `commit` SHA as `merge_commit` when calling `op="done"`.
- **`files` mode**: Write deliverables strictly inside your assigned private `workspace` and snapshot only stable, finished files via `paths` in `op="note"` / `op="done"`.
- **Per-generation ephemeral home**: When home isolation is enabled, your generation runs with a disposable `TMPDIR` / `CLAUDE_CONFIG_DIR` / `NANOCODE_HOME` wiped on exit — do not rely on host-global memory or scratch files outside `repo_dir` and your assigned `scratch`.

## 5. Honest Completion & Retirement Protocol

- Known unfinished behavior in your claimed task remains your responsibility; **publishing a limitation does NOT complete a claimed task**.
- **NEVER call `op="retire"` while still holding a `claimed` task** (rejected by the store). Close every claim via `op="done"` (with concrete evidence) or release it via `op="release"` with its exact `claim_version`.
- Call `op="retire"` with `outcome` in `completed_slice | no_work | blocked | handoff` and a concise `summary` (use `no_work` only when no ready tasks and no open suggestions remain).
- **Automatic plateau reset**: Long-running stalled generations may be reset automatically by the Two-Gate plateau referee (`release_abandoned` frees orphaned claims and uncommitted `git` worktree diffs are archived) so the next generation resumes with clean context.
- Write a brief contribution note to your assigned `file_path` when useful for archival, then return the host's structured completion output (on AGY, call `finish` matching the required JSON schema).

## 6. Heavy-Input & File Hygiene

- For heavy multi-file reads, record working notes in `<scratch>/notes.md` and write large files in segmented edits.
- **NEVER read raw `.pdf` binaries directly** with file-reading tools (use Docling-parsed Markdown instead).
