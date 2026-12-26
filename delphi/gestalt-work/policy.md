# Gestalt-Work Worker & Cooperation Policy (`policy.md`)

Asynchronous cooperation through a shared task queue and compact publications. The native host owns agents, waiting, messages, and cancellation. The parent owns the goal, budget, and one final assembled delivery. No central model approves every contribution.

## 1. Worker Execution Loop

- **STEP 1 — Sync peer state**
  - `[TOOL: ka_delphi]` *(or supplied CLI fallback)* Read `action="status"` at startup, before choosing a subtask, when blocked by an interface, and before integration/delivery.
  - Keep the returned `after_seq` for incremental reads (`{"after_seq": N, "task_offset": 0}`); paginate while `events_has_more` or `tasks_has_more` is `true`. Mutations already return a bounded view.

- **STEP 2 — Propose & claim work**
  - The first worker proposes an initial actionable split (`op="create"` or `op="batch"`). Every worker may add newly discovered required work; starting directions are NOT permanent roles.
  - `[TOOL: ka_delphi]` Claim a ready queued task (`op="claim"`) or atomically create-and-claim (`op="reserve"`). First claim wins.
  - **Claim limit**: Hold AT MOST ONE unfinished claim at a time; finish (`done`) or release (`release`) it using its exact `claim_version` before taking another.
  - If another worker owns useful work, take another required task. Wait via native host tools ONLY for a concrete blocking dependency — NEVER spin-poll `status` or repeat identical failing calls.

- **STEP 3 — Work privately & share usable progress early**
  - `[FILE]` Treat the original project as shared source: write in your private `workspace` (or explicitly assigned disjoint files) and keep temporary notes in `scratch`. NEVER overwrite shared project source directly.
  - Reuse relevant peer publications via `status` expansion (`{"publication_id":"..."}`) or `op="apply"` (copies snapshots into a fresh private directory; inspect and integrate deliberately).
  - `[TOOL: ka_delphi]` Publish usable partial findings EARLY via `op="note"` (`FACT` or `FAIL`) whenever they can unlock a peer — do NOT add extra checks merely to publish. Snapshot ONLY finished, stable files (never files still being written).

- **STEP 4 — Close the claimed task honestly**
  - **Completed**: `[TOOL: ka_delphi]` Use `op="done"` (`task_id`, `claim_version`, `summary`, optional `details`/`paths`/`limitations`) to publish `DONE` and complete the task in one transaction.
  - **Incomplete / failed approach**: NEVER call `done` — publish a scoped `FAIL` note if useful, and call `op="release"` with the current `claim_version`.

- **STEP 5 — Deliver complete final file before ending**
  - `[FILE]` Write your complete contribution to the assigned `file_path`: findings, produced files, checks actually performed, limitations, and unfinished work (self-contained for parent recovery even if intermediate updates failed).
  - Return the absolute `file_path` and a short summary. If writing fails, return the **complete body** in your final reply.

## 2. Publication & Evidence Rules

- **Kinds**: `FACT` = scoped observation with basis and applicability; `FAIL` = contradicted approach under stated conditions; `DONE` = reusable completion.
- **No false certification**: Labels (`FACT`/`FAIL`/`DONE`), a stopped process, a collected file, and a completed task are distinct facts — NONE is scientific approval. Peer-shared information is NOT independent corroboration.
- **Corrections & active curation**: Search active publications via `status({"query": "...", "kind": "FACT"})`. For outdated `FACT` or cleared `BLOCKED` notes, pass `supersedes="<pub_id>"` on `op="note"` or call `op="retract"` to update active views while keeping immutable audit history. **`FAIL` and `DONE` notes are permanent immutable tombstones** — publish a new scoped `FACT` citing the earlier `publication_id` when conditions change.
- **Right-sized verification**: Derive necessary checks from the original task; do NOT invent a mandatory verifier, rerun whole suites per publication, or clear every historical `FAIL` before stopping.
- **No bloat**: Use stable IDs and integer versions — no content hashes, checksum diaries, cross-run memory, or nested agent spawning.

## 3. Parent Responsibilities

- Record observed native starts and terminal outcomes (`started` / `ended` / `failed` / `cancelled` / `not_started`).
- Release abandoned claims ONLY after confirming the owning worker stopped.
- Prepare isolated coding worktrees if needed and perform all final edits/integration into shared project source.
- Collect complete worker files and finish with `completed` / `partial` / `stopped` + one final report (budget stops preserve partial artifacts; scientific decisions stay with the parent or a separate independent review).
