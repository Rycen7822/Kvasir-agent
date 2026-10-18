---
name: delphi-gestalt-work
description: Cooperatively investigate, reproduce or build research artifacts with DeLM-style task claims and early sharing through native agents.
---

# Gestalt-Work

Use `ka_delphi` with `workflow=gestalt_work`, the absolute research `project`, `action=open`, the user's `goal` and a fresh `request_id`. Default is two workers; an optional input_path JSON `{"worker_count":4}` selects four. Read the returned instruction_path once. Prepare the configured workers with distinct agent_id values, then launch using the actual native host agent tools and the user's model restrictions. Pass complete instructions and the supplied CLI fallback to each worker.

Workers may create, claim/reserve and release tasks, publish FACT/FAIL/DONE, and read/expand/import peer contributions. Use the supplied input templates through update/status. Claims are atomic, one unfinished claim per worker; done requires its current claim_version. New mutations need fresh request_id values, uncertain retries keep the same input and identity. Status is immediate and bounded; use after_seq and pagination for incremental reads. Native host tools handle waiting and messages.

Optional depends_on and batch task definitions expose ready/missing_inputs; claim only ready work. Returned coordination_templates also support batch worker manifests, saved roles, focused followups in freed slots, targeted native messages and full-reply recovery. Bind actual starts/terminal outcomes with record_delivery; followup preserves the previous file. Shared handoff status uses the coordination flag and a separate cursor. Load the [coordination contract](../../delphi/COORDINATION.md) only when needed.

Record real native starts and terminal outcomes; prepared or elapsed time does not prove execution. Workers keep notes and private work files, write complete contributions to assigned paths and return them. On write failure preserve the full native reply at the output path. Collect receipt_paths after observed completion. Resolve abandoned ownership only after the owner stopped. Finish with one full report file, or partial/stopped with an input_path reason. Collection and task completion are not scientific approval.

The parent owns budget, native cancellation and final integration. Imports enter a fresh private directory, never overwrite project source. Independent first-round reviews stay in Ponder/Idea-Spark. No hooks, new model runner, content hashes or compulsory evidence gate are required. Use the exact returned CLI command when the native tool is unavailable; see the [host contract](../../delphi/HOSTS.md).
