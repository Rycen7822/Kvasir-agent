# Pi Native Host Contract (`ka_delphi` & CLI Fallback)

## 1. Responsibility Split

- **Delphi (`ka_delphi` / CLI)** owns: strategy prompts (`instruction_path`), project-bound SQLite state (`<ABS_PROJECT>/.kvasir/delphi`), input templates, durable output/receipt paths, and idempotent allocation storage (retained under `.kvasir/delphi/mcp/` for recoverability). Never runs models or installs hooks/extra harnesses.
- **Pi & native host tools** own: model execution, user model restrictions, agent launch/reuse, waiting, messaging, concurrency, and cancellation.
- **Parent** owns: all scientific decisions, task-board/gate/checkpoint updates, and file collection after observed native completion.

## 2. Universal Hard Rules

1. **Project path**: Pass `project` as an existing absolute research project directory (NEVER the plugin installation directory).
2. **No assumed execution**: A prepared assignment, elapsed time, or wait timeout NEVER proves that an agent started or finished.
3. **`system_prompt` field**: Role text to include with the worker assignment — NOT a Pi API system-prompt override.
4. **Idempotency (`request_id`)**: Use a fresh `request_id` for new allocations and all Gestalt mutations; reuse exact `request_id` + input ONLY on uncertain retries. Never auto-redispatch an already-running host agent.
5. **No raw PDF reads & heavy-input scratch discipline**: Workers MUST NEVER call file-reading tools directly on raw `.pdf` binaries (line ranges do not slice PDFs and large PDFs can overflow context/summarization budgets — read Docling-parsed Markdown or parse via `docling` first). On heavy multi-file assignments, pass `scratch_path` explicitly and instruct workers to log per-source notes to `<scratch_path>/notes.md` while reading, build `file_path` in segmented edits, and re-read `file_path` before finishing.

## 3. Complete-File Worker Delivery Protocol (All Workflows)

1. `[TOOL: ka_delphi]` Open returns `room_id` (Idea-Spark) or `run_id` (Ponder/Gestalt), `instruction_path`, `input_templates`, and `next_call`. Read `instruction_path` in full once, edit returned templates, and follow `next_call` to prepare assignments.
2. `[HOST]` Launch (or reuse) a native worker using the host's real tool signature and user model limits. Pass complete `instructions`, `input_paths`, preallocated `file_path`, and isolated `scratch_path`.
   - `idea_spark` and `ponder_forge` workers need **no** Delphi ledger tool.
   - `gestalt_work` workers also receive `input_templates` and the exact `cli_command` fallback.
3. `[TOOL: ka_delphi]` Record confirmed start (`action="record"` in Ponder/Gestalt, or `op="record_delivery"` in shared coordination).
4. `[HOST]` Wait via the host's actual wait/notification mechanism until an observed terminal outcome.
5. `[FILE]` **Write-failure recovery**: If the worker completed but failed to write `file_path`, save its full native reply body to `file_path` before collecting (do not rerun research to recover a write error).
6. `[TOOL: ka_delphi]` Collect durable `receipt_paths` in the parent after observed completion.

## 4. Workflow-Specific Host Rules

| Workflow | Host & Lifecycle Specifics |
| --- | --- |
| `ponder_forge` | Record confirmed starts via `action="record"` (`task_id`, `status="started"`, `host_agent_id`); confirmed cancellations via `status="cancelled"` (omit `host_agent_id`). Reuse the same native agent for serial follow-ups by logical role name when supported. Keep full FrontierAgent `high`/`max` strategies intact. |
| `idea_spark` | Set `mode` explicitly by input/goal (never rely on API default `open_discussion` for new ideation): `open_discussion` (red-team/rebut/gate an existing concrete idea), `breadth_exploration` (diverge & compare multiple orthogonal directions into a 3-tier `IdeaPortfolio` + `IdeaCard`s; no code/experiments), `deep_exploration` (drill one gap/direction into one audited `ResearchProposal`; no experiments). Exploration reviews stay independent (no peer exchange). Registration != scientific approval. |
| `gestalt_work` | Supports `async_collaboration` *(default: 2 workers, or 4 via `{"worker_count":4}`, launched with complementary initial directions and the complete goal; workers hold <=1 unfinished claim, publish partial results early, and import snapshots into fresh private dirs; parent integrates shared source)*, `hard` *(2..8-slot zero-LLM-parent multi-gen relay + locked Git)*, and `relay_climb` *(1..8-slot scalar optimization relay-swarm; Pi uses `subagent-pi` + `relay-stage`/`relay-harvest` CLI)*. Record real `started`/`ended`/`failed`/`cancelled`/`not_started` outcomes; confirm all prepared workers are terminal/`not_started` before `finish`. See [gestalt-work/README.md](gestalt-work/README.md). |

## 5. Optional Shared Coordination

Use `coordination_templates` (returned by `open`) ONLY when you need batch manifests, frozen roles, focused follow-ups, targeted native messages, missing-file recovery, or incremental handoff status. See [COORDINATION.md](COORDINATION.md). Bind actual host IDs via `record_delivery` before `followup` or `recover_delivery`.

## 6. CLI Fallback & Maintenance

Resolve `<PLUGIN_ROOT>` from the installed skill path (distinct from `<ABS_PROJECT>`). Explicit `--state-dir` ALWAYS overrides legacy environment variables (`DELPHI_HOME`, etc.).

```sh
# 1. Unified ka_delphi bridge fallback (all 3 workflows; put complete tool JSON arguments in the file)
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file /absolute/project/full-tool-arguments.json

# 2. Component maintenance & direct CLIs
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark call OPERATION --json-file payload.json
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark schema OPERATION
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge start --goal "..."
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge COMMAND --help
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file /absolute/project/call.json
```

Configuration, maintenance, and dashboard launch remain in CLI. Codex and Hermes registrations are retired; for Antigravity (AGY) stdio MCP and native subagent mappings, see [antigravity/references/AGY_HOSTS.md](../antigravity/references/AGY_HOSTS.md) and [docs/INSTALL_AGY.md](../docs/INSTALL_AGY.md). Component Python modules remain internal engines and CLI implementations only.
