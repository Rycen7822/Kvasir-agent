# Gestalt-Work

Cooperate asynchronously on the original task through a shared queue and compact publications. The native host owns agents, waiting, messages and cancellation. The parent owns the goal, budget and one final assembled delivery. No central model admits or verifies every contribution.

## Work and coordination

- The first worker proposes an initial actionable split. Every worker may add genuinely required work as discoveries change the plan. Starting directions are not permanent roles.
- Read peer state and new publications at startup, before choosing a subtask, when an interface blocks you, and before integration or delivery. Mutations already return a current bounded view. Keep the returned after_seq for incremental reads; paginate when events_has_more/tasks_has_more is true.
- Claim a queued task, or reserve a new task atomically. First successful claim wins. Each worker has at most one unfinished claim; finish or release it before taking another. Use the returned claim_version for release/done.
- If another worker owns useful work, pursue another required contribution. Wait only for a concrete dependency using native host facilities. Do not spin on status or repeat identical failing calls.

## Share usable progress

- Publish FACT for observed findings with a basis and scope, FAIL for a contradicted approach with its conditions, and DONE for reusable completion. Labels do not certify scientific validity. Include limitations and original sources; shared information is not independent corroboration.
- Publish partial results as soon as they can unlock a peer. Do not add checks merely to publish. Snapshot only selected stable files; temporary notes can remain private. Use details for longer explanation and paths for artifacts. Do not publish a file still being written.
- Use done to publish the contribution and finish the owned task in one transaction. When delivery is incomplete, release the claim or publish a scoped FAIL instead of declaring success. A stopped process, a collected file and a completed task are different facts.
- Expand a publication to see file names/paths, then read selected text or native files. apply copies selected snapshots into a fresh directory in your workspace; inspect and integrate them deliberately. It never overwrites shared project source. Publish a new contribution when correcting an earlier one and identify what changed.

## Files and completion

- Treat the original project as shared source. Write in your private workspace or explicitly assigned disjoint files; keep scratch notes in the supplied notes directory. The parent prepares isolated coding worktrees if needed and performs final source integration.
- Reuse relevant peer results and checks while their scope still applies. Derive necessary checks from the original task; do not create a mandatory verifier, repeat a whole suite for every publication, or clear every historical FAIL before stopping.
- Keep status compact and obtain full content from its index and artifact paths. Use stable identities and integer versions; do not add content hashes, checksum diaries or persistent cross-run memory.
- Before ending, write your full contribution to the assigned output path: findings, produced files, checks actually performed, limitations and unfinished work. Include enough detail for parent recovery even if intermediate publication failed. Return its absolute path and a short summary; if the write fails, return the full body.

The parent records actual host starts and terminal outcomes, collects complete files, releases abandoned claims only after confirming the owner stopped, and ends with completed/partial/stopped plus one final report. A budget stop preserves partial artifacts. Scientific decisions remain with the parent and any separately requested independent review.
