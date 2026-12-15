# Pi native tools

The Pi extension registers four ordinary domain tools. `/research start` temporarily activates `ka_research_step` and `read` for the main Actor; the fresh Executor receives the four domain tools and file/code tools. Stopping or finishing restores the previous tool set. Delphi keeps one aggregated entrypoint.

| Tool | Required inputs | Behavior |
| --- | --- | --- |
| `ka_research_status` | project | Read project state; optional run_id selects a run. No filesystem writes. |
| `ka_experiment` | project, action; run: spec_path, idempotency_key; stop: run_id | Validate and start a managed process, or stop its recorded instance and preserve terminal facts. |
| `ka_evidence` | project, action, spec_path | check: save an evidence report; import: preserve external artifacts and unverified provenance. |
| `ka_delphi` | project, workflow, action; action-specific identity and file arguments | Prepare native research, collect complete files and query bounded Delphi state. |

`action` is required and has no default. Experiment actions are `run` and `stop`; evidence actions are `check` and `import`. The public schema is flat; the local API checks action-specific required and unused fields before opening project services. Stop calls omit `spec_path` and `idempotency_key`; run calls omit `run_id`. Both evidence actions use `spec_path`, pointing to the existing CheckSpec or import manifest respectively. File formats and saved state are unchanged.

`project` is an explicit absolute directory. Evidence specifications are project-contained; contracts and examples are in [EVIDENCE_SPECS.md](EVIDENCE_SPECS.md). Missing evidence state returns a short error without creating directories. Delphi open explicitly creates its own workflow state under `<project>/.kvasir/delphi`; other calls require an existing room/run. Old method names are rejected without dispatching to legacy handlers. Routine files, plans, literature, logs and research prose use Pi native tools.

## Delphi

Use `workflow=idea_spark` with open/status/prepare/collect/update/finish. Set `mode` explicitly by input and goal (never leave the API default `open_discussion` for new ideation): `open_discussion` to red-team, rebut, re-review, and gate an existing concrete idea; `breadth_exploration` to diverge across multiple orthogonal directions from a problem into a 3-tier `IdeaPortfolio` + `IdeaCard`s (no implementation/experiments); `deep_exploration` to develop one problem axis or chosen direction into a single audited `ResearchProposal` (no experiments). Use `workflow=ponder_forge` with open/status/plan/prepare/record/collect/update/verify/finish. Ponder open defaults to `effort=max`; high retains the complete high strategy. Mode is checked by the selected engine, so additional supported research modes reuse the tool.

Open requires goal and request_id. Prepare and verify also require request_id; new allocations get new IDs, retries reuse the original ID and input. Allocation reservations preserve identities across interrupted responses; changed inputs are rejected. Open returns instruction_path, editable input_templates and a complete next_call. Read the selected controller once. Prepare returns complete worker instructions, input/output/scratch paths and receipt identity; the tool does not create native agents.

Use native launch/wait/follow-up/cancellation tools. For Ponder, record a confirmed start with task_id, status=started and host_agent_id; record confirmed cancellation with status=cancelled. Workers deliver complete UTF-8 reports and return paths; writing failure returns the complete body for parent recovery. Collect uses receipt_paths; Ponder also accepts task_id + file_path with optional metadata input_path/status. Each batch entry gets its own result. Different reviewer identities retain identical prose independently; no content hash is used.

Update uses a JSON file containing a checkpoint and optionally messages, links, needs, need_updates, artifact_statuses or gates. These are explicit ledger batches, each scoped to the existing room. Open discussion finishes through its parent gate template; deep exploration completes with a registered ResearchProposal file. Breadth exploration completes with an IdeaPortfolio index and selected_candidate_artifact_ids referencing collected IdeaCard files; idea_pool_artifact_id and round_index optionally identify the current pool map and round. Both exploration modes can stop with a reason, retaining unverified hypotheses. Ponder plan uses the board template, verify prepares native final/local verification, and finish saves the full Markdown file_path. Partial finish uses status=partial and an input_path JSON reason. Collection does not decide scientific validity or resolve board questions.

Status defaults to 20 entries, at most 50, and returns current facts, complete-file paths and history indexes. Large report bodies and full policies stay on disk. Init, configuration, maintenance and dashboard launch remain manual CLI operations; see [HOSTS.md](../delphi/HOSTS.md). Existing CLI workflows remain available.

All workflows also support update input operations batch_prepare, followup, record_delivery, message, record_message and recover_delivery; these require request_id and return file/identity receipts. Open returns coordination_templates on demand. Batch preparation returns a compact manifest and instruction paths; native hosts execute it. Status input `{"coordination":true,"after_seq":0}` reads repeatable incremental handoff events. See [coordination contracts](../delphi/COORDINATION.md) for field meanings, independent review boundaries and complete-reply recovery. No tools or public schema fields were added.

### Gestalt-Work

Use `workflow=gestalt_work` with open/prepare/record/status/update/collect/finish. Open defaults to mode=async_collaboration and two workers; optional input_path JSON `{"worker_count":4}` selects four. Every mutation requires request_id. Prepare takes run_id + agent_id, returns complete DeLM-style instructions, private workspace, templates and complete-file receipts. Workers can create/reserve/claim/release tasks and publish note/done through typed update input files. One unfinished claim per worker; done atomically saves its publication and completion, using the current claim_version.

Record actual started with host_agent_id, then ended/failed/cancelled, or not_started for a launch that never created an agent. Status immediately returns a limited view; optional input_path supplies after_seq/task_offset or publication_id/paths/offset/max_bytes for expansion. Apply copies publication snapshots into a new private directory, not project source. Native host facilities handle waiting, messages and cancellation.

The parent collects receipt_paths after actual completion. A batch retry preserves successful contributions and can collect files previously missing; changed lists require new IDs. Different authors retain identical content independently. Finish saves one full file_path with completed/partial/stopped; partial/stopped use an input_path reason. Confirm terminal/not_started outcomes before finishing; no mandatory scientific approval gate is added. See [Gestalt-Work contracts](../delphi/gestalt-work/README.md).

Gestalt create/reserve accept optional depends_on task IDs. Task batch inputs resolve logical item IDs atomically; dependencies updates are parent-owned and require a queued task. Cycles, self references and foreign/missing tasks are rejected. Task views expose ready/missing_inputs and ready_task_ids; claim/reserve reject unfinished dependencies. Existing databases receive an additive dependency table, leaving original tasks ready by default.

## Research decision tool

`ka_research_step` is inactive during ordinary chat. During an explicitly started cycle, use `action=execute` with `work_order` (plus optional `direction`, `intent`, and `incumbent` promotion), or `action=finish` with `summary`. Each execute saves the work order before opening a fresh Pi SDK session and saves the full reply, artifact path, cross-round `ledger.md` entry, and actual run receipts before advancing. At each boundary, the read-only Critic receives the ledger, protected incumbent, and read-only Git diff summary, and returns an advisory assessment plus a `## Selected Evidence` manifest without approving scientific claims. On Antigravity, `ka_research_cycle` persists the same v1 layout (`state.json`, `ledger.md`, reconstructed `observation.md`, `report.md`). See [RESEARCH_CYCLE.md](RESEARCH_CYCLE.md).

Native results contain text and `details` with a bounded business receipt. Errors are normal Pi tool errors. Complete requests, artifacts and reports stay on disk. Only status is annotated read-only. A process start receipt is not evidence of success; inspect terminal state and referenced reports. Invalid arguments and unknown tools do not write project state.

`python3 scripts/doctor.py` checks native resources and lists the four domain tools. `scripts/ka_backend.py` is a private one-request JSON stdin/stdout bridge, not a server or a generic shell dispatcher.
