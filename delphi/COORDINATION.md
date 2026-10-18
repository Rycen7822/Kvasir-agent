# Native coordination and file handoffs

These operations use the existing `ka_delphi` tool for all three workflows. They prepare instructions and save observed facts; Codex, Pi or Hermes owns agent execution, waiting, messages and cancellation. Read the selected workflow policy first. Ponder's complete high/max strategies and independent verification remain authoritative.

Open returns `coordination_templates` alongside the selected mode's templates. Use a template only when its operation is needed. Shared mutations use `action=update`, the existing room_id/run_id, input_path and request_id. New intent needs a new request ID; uncertain retries keep the original ID and input. Operations never dispatch a model.

## Batch preparation and collection

The `batch_prepare` input is a manifest of one to twenty focused contributions:

```json
{
  "op": "batch_prepare",
  "items": [
    {"id": "sources", "agent_id": "reader", "task": "Read the original sources", "inputs": []},
    {"id": "review", "agent_id": "reviewer", "task": "Check the assumptions independently", "inputs": []}
  ]
}
```

Item IDs and agent IDs are short ASCII identities. Optional fields include title, role, role_path, phase, round_id, artifact_type and task_ids. Idea-Spark uses artifact_type (default MetaReview) and its existing role/phase metadata. Ponder uses task_ids for its question board; the parent selects the assignments under the high/max policy. Gestalt uses its configured two/four worker slots. Batch size does not increase host concurrency or the Gestalt worker count.

The result contains compact delivery descriptors, manifest_path, instruction_path per worker and a collect_call. Read each instruction file in full before launching through native tools. Save actual start identities, wait through the host and then invoke collect_call. Existing collection accepts receipt_paths in one call, returns per-entry outcomes and preserves successful imports when another file is missing. Never launch again merely because preparation was retried. A partial prepare can be retried with the same request ID; successful entries retain their identities and saved roles. When more entries become ready, the returned collect_call gets a fresh collection identity for the expanded list; do not reuse the earlier smaller batch's request ID.

## Roles and focused followups

A prepared contribution has a delivery_id, frozen role_template_path and complete instruction_path. Optional role_path reads a UTF-8 file at an absolute path. Default roles are saved too. The role snapshot is local to that contribution; it does not install a global persona or copy an agent's conversation memory. Changing preparation input requires a new request ID.

`record_delivery` saves the native lifecycle for any workflow:

```json
{"op":"record_delivery","delivery_id":"DELIVERY_ID","status":"started","host_agent_id":"ACTUAL_NATIVE_ID"}
```

After an observed terminal outcome, send a new update with status ended, failed or cancelled and omit host_agent_id. Use not_started only if launch never created an agent. Prepared, file existence and imported content remain separate facts. Ponder/Gestalt also update their existing component lifecycle where supported. Ordinary component record calls remain usable. Legacy file collection does not require new enrollment.

After a contribution is terminal and collected, prepare a focused supplement:

```json
{"op":"followup","delivery_id":"DELIVERY_ID","task":"Resolve the remaining assumption","phase":"revision","inputs":[]}
```

The result has a new delivery identity and new output file, reuses the saved role and includes the previous file as input. suggested_host_agent_id lets the parent use native followup on the existing agent when supported; otherwise spawn with the full instructions and supplied input files. No new result overwrites the old contribution. Gestalt uses a free worker slot with a new logical worker identity; the old worker remains terminal. Verifier followups retain their verifier role and independent boundary.

## Targeted native messages

Use `message` with to_delivery_id, message, optional from_delivery_id (default parent) and input_paths. The result returns handoff_id, message_path, target_host_agent_id and native_operation. Send through the host's actual message tool when the target is running; otherwise relay from the parent or prepare a followup for a terminal contribution. Preparation is not proof of delivery. Record the actual host receipt with `record_message`, handoff_id and status queued/delivered/failed. A queued receipt is not proof that the recipient read the message.

Open discussion and Gestalt allow peer requests. Ponder and Idea-Spark deep/breadth exploration reject peer exchange unless both contributions explicitly belong to discussion, synthesis, revision or integration. Ponder final/local verifiers remain independent in every phase. Parent messages remain available for focused task instructions and original materials; the parent preserves the selected policy's independence. Short messages are limited to 4,000 characters; complete reports travel by file paths. There is no new messaging server or automatic broadcast.

## Delivery recovery

Status returns recovery_action for enrolled contributions: wait_native, confirm_native_outcome, never_started, collect_file, save_full_reply_or_partial_finish or already_collected. These describe the next action from recorded native state and actual file presence; they do not claim scientific approval.

When an observed terminal attempt did not write its file, save the complete native reply to a UTF-8 file and use:

```json
{"op":"recover_delivery","delivery_id":"DELIVERY_ID","reply_path":"/absolute/full-native-reply.md"}
```

Recovery writes the prepared output only if absent, then uses the existing component importer. An existing output remains intact. A running attempt cannot be recovered this way. If the full reply was lost, the parent can request a focused retry or finish partial/stopped under the selected mode's existing contract; this feature imposes no new evidence or integrity gate.

## Incremental status

Normal status includes a compact coordination snapshot and an index_path containing all enrolled delivery metadata. For changes only, use an input file `{"coordination":true,"after_seq":0}` with action=status and limit (default twenty, maximum fifty). Keep the returned coordination.after_seq; continue while has_more is true. Repeating the same cursor returns the same events without consuming them. Events contain delivery/native/message facts or workflow result_path references; full replies and report bodies stay on disk.

Gestalt's existing task/publication cursor remains separate: `{"after_seq":0,"task_offset":0}` queries its original store, while the coordination flag selects the shared handoff cursor. Task readiness is present in its regular task view. Status never sleeps or waits for a dependency.

Delivery metadata and cursors are scoped by workflow and room/run under `<project>/.kvasir/delphi/mcp`. They do not form a generic research memory or replace each mode's task board. Old component data stays readable; legacy deliveries enter the shared index when prepared through the current bridge. No automatic historical backfill or hash check is required.

## Common CLI fallback

Write the complete ka_delphi arguments to a JSON file, then call the same bridge without an MCP connection:

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file /absolute/project/call.json
```

This form supports all three workflows and honors the explicit state directory. Existing component CLIs remain available. It supplies no native agent tools; use the host's actual launch, followup, message and cancellation capabilities.
