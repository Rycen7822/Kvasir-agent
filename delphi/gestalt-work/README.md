# Gestalt-Work

DeLM v3-style asynchronous cooperation for research investigation, reproduction, prototypes and artifact production. It is a Delphi workflow using Pi and its installed native agent capability. The host owns execution and cancellation; the parent owns the goal, budget and one assembled delivery.

Start with `/skill:delphi-gestalt-work`, or `ka_delphi(project=absolute_project, workflow="gestalt_work", action="open", goal=..., request_id=...)`. Default mode is `async_collaboration`, with two execution workers; an optional input file `{"worker_count":4}` selects four. Read the returned policy once and prepare distinct worker identities. All workers receive the original goal and complementary starting directions, then may pursue any required work.

## Parent loop

1. Open and prepare the configured workers. Each prepare returns full instructions, independent workspace/notes paths, an output file, receipt, input templates and an exact CLI fallback.
2. Launch through native host tools using actual signatures and the user's model restrictions. Record each successful start with `agent_id`, `status=started`, `host_agent_id` and `request_id`. The workflow never launches an agent itself.
3. Workers collaborate directly through bounded status and typed update operations. Use native messaging/waiting when an actual dependency requires it. A read never sleeps or advances a server-side seen cursor.
4. Record an observed terminal outcome: `ended`, `failed` or `cancelled`. Use `not_started` only for a prepared worker whose launch never created an agent. Silence and elapsed time are not terminal observations.
5. Collect the returned receipt_paths after actual completion. Workers write complete contributions, including limitations and unfinished work. If a write failed, preserve the full native reply at the assigned file_path before collection. Each batch entry is independent; retry the same list/request_id to pick up previously missing files.
6. Read contributions, integrate the final result and finish with a complete UTF-8 file_path. Status is completed (default), partial or stopped; partial/stopped require an input_path JSON reason. Confirm every prepared worker's terminal/not_started state first. Open claims and FAIL records remain visible and are not compulsory scientific gates.

All mutating actions require request_id. Reuse the same input and identity for uncertain retries, and fresh identities for new intent. Retry preserves the first saved file version; edits require a new publication. Check current native state before launching again from a repeated prepare response.

## Worker operations

Use `action=update` with run_id, request_id and input_path pointing to the matching prepared template. Do not put arbitrary shell commands in the tool arguments.

| op | Input fields | Result |
| --- | --- | --- |
| create | title; optional agent_id, description, output_scope, depends_on | Add required work. Exact normalized titles identify the same definition; distinct work needs a distinct title. |
| reserve | agent_id, title; optional description, output_scope, depends_on | Atomically create and claim ready work, or return its completed result. |
| batch | items with id/title and optional description/output_scope/depends_on; optional agent_id | Create tasks and resolve logical dependency IDs in one transaction. |
| dependencies | task_id, depends_on | Parent changes prerequisites of a queued task; cycles and foreign tasks are rejected. |
| claim | agent_id, task_id | First claimant wins; one unfinished claim per worker. |
| release | agent_id, task_id, claim_version | Owner relinquishes work; parent can release only after a terminal owner observation. |
| note | agent_id, kind, summary; optional task_id, details, paths, limitations | Publish FACT/FAIL/DONE with selected immutable-by-API file copies. |
| done | agent_id, task_id, claim_version, summary; optional details, paths, limitations | Save publication and task completion in one transaction. |
| apply | agent_id, publication_id; optional paths | Copy selected snapshot names into a fresh private imports directory. |

FACT is a scoped observation, FAIL is a failed approach under stated conditions, and DONE is completion metadata. None is scientific approval. Publish useful partial work early; do not add verification merely to publish. Corrections are new publications referring to the earlier one. Use actual original sources and retain the distinction between shared information and independent corroboration.

Dependencies are optional and refer to same-run tasks. Task views include depends_on, ready and missing_inputs; ready_task_ids lists ready queued tasks in the returned page. A task cannot be claimed or reserved until every prerequisite is done. Status returns immediately. Dependencies are configured work order, not an evidence approval condition. Batch example: `{"op":"batch","items":[{"id":"read","title":"Read sources"},{"id":"write","title":"Write synthesis","depends_on":["read"]}]}`. Existing tasks have no dependencies and remain ready.

The parent can also use [shared coordination](../COORDINATION.md) for batch worker preparation, saved-role followups, native message handoffs and missing-file recovery. A followup creates a new worker identity in a freed slot and preserves the old terminal worker and files. Shared delivery cursors and the original task/publication cursor are distinct.

## Read and expand

`action=status` accepts run_id and limit (default 20, maximum 50). With no input it returns a recent bounded view; for incremental events use an input file `{"after_seq":0,"task_offset":0}`. Save the returned after_seq and paginate when events_has_more/tasks_has_more is true. A dropped response can be repeated without losing entries. The separate event/task pagination reflects their different ordering.

For publication metadata use `{"publication_id":"..."}`. For selected text use `{"publication_id":"...","paths":["@details"],"offset":0,"max_bytes":8192}`. The reserved @details selector denotes publication commentary and does not collide with an attached details.md file. Expansion returns available snapshot names, paths and byte offsets; the combined text budget is at most 32 KiB. Read binary or large artifacts with native tools, or apply them into the private workspace. Partial UTF-8 byte chunks can be read directly through the returned file path.

Routine status excludes full report bodies and clips task descriptions/output-scope previews. Worker history is limited by limit, with active workers listed first; worker_history_count/workers_has_more describe the full history. Full worker history, task definitions and publications remain in the derived index at index_path; SQLite is authoritative and retry repairs an index write failure. No SHA256 identifiers or repeated file-integrity checks are used.

## Files and host boundaries

State lives in `<project>/.kvasir/delphi/gestalt-work`, with notes/workspaces in `<project>/.work/gestalt-work/<run>/<worker>`. Publications snapshot selected project/state files, including binary artifacts; stable files must be finished before publication. Workspace/project relative directory layouts are preserved so related source and resource files can be reused together. The API never edits an earlier snapshot. Apply always creates a new destination and never overwrites the original project or existing worker edits. The parent prepares coding worktrees when needed and explicitly integrates source changes.

The CLI fallback uses the same contracts and an explicit state directory. Edit the prepared call.json with complete tool arguments, then use the returned cli_command. For a manual call:

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file /absolute/project/call.json
```

No hooks, independent model runner, Docker setup or automatic cross-run memory is required. This workflow adapts DeLM's queue, early sharing, selective retrieval and peer-state mechanisms; parent assembly replaces the paper benchmark's duplicated full solution per worker. Idea-Spark/Ponder retain their existing independent review and scientific decision workflows. Real installed-host/model behavior is verified separately.

Design reference: [DeLM v3](https://arxiv.org/abs/2606.10662v3) and [research implementation](https://github.com/yuzhenmao/DeLM).
