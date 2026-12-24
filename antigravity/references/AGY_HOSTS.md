# Antigravity Host Contract for Kvasir Delphi

Delphi supplies discussion/research state, policies, templates, and durable file receipts under `<project>/.kvasir/delphi`. Antigravity owns models, subagent lifetimes, tool access, concurrency, reactive waiting, messaging, and cancellation.

## 1. Antigravity Tool Mappings

| Delphi Host Operation | Antigravity Native Tool |
| --- | --- |
| Call Delphi ledger (`[DELPHI]`) | `call_mcp_tool(ServerName="kvasir-agent_core", ToolName="ka_delphi", Arguments=...)` *(supports inline `input` object <=256 KiB or `input_path`, mutually exclusive)* |
| Define custom worker role (optional) | `define_subagent(Name=..., Description=..., SystemPrompt=..., EnableWriteTools=..., EnableMCPTools=...)` |
| Launch a worker (`[AGY]`) | `invoke_subagent(TypeName="self" \| "research" \| <custom>, Role=..., Prompt=..., Model="inherit")` |
| Launch hands-off workflow (`research-cycle` / Delphi) | `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` *(top-level host conversation only; see Section 4)* |
| Bind `host_agent_id` | Store the `conversationId` returned by `invoke_subagent` (or deterministic `wf:...` handles inside `hard`/`relay_climb` workflows) |
| Serial follow-up or targeted message | `send_message(Recipient=<conversationId>, Message=...)` |
| Wait for workers | Stop calling tools and let Antigravity reactive wakeup deliver subagent or workflow completions (**never poll in a loop**) |
| List or cancel workers | `manage_subagents(Action="list" \| "kill", ConversationIds=[...])` |

## 2. Universal Hard Rules

1. **Project path**: Pass `project` as an existing absolute research project directory (for example `/absolute/project/path`) — NEVER a plugin or source install directory.
2. **Role text vs. system policy**: Delphi's `system_prompt` field is role text passed inside the worker `Prompt` or `define_subagent` `SystemPrompt`, never an override of Antigravity safety/system policies.
3. **Observed facts only**: A prepared assignment, elapsed time, or wakeup timeout never proves launch or completion. Bind actual observed starts (`conversationId`) and terminal outcomes via `action="record"` (Ponder/Gestalt) or `op="record_delivery"` (shared coordination).
4. **Idempotency**: Use a fresh `request_id` for every new allocation and every Gestalt mutation; reuse exact `request_id` + input ONLY on uncertain retries, and never redispatch an already-running subagent.
5. **Independent review boundary**: Independent first-round reviews (Idea-Spark `deep_exploration`/`breadth_exploration`) and Ponder verifiers (`local_verifier`, `final_verifier`) MUST run in fresh `invoke_subagent` workers without peer `send_message` exchange.
6. **Write-failure recovery**: If a finished subagent failed to write its assigned `file_path`, save its full reply text to `file_path` using `write_file` BEFORE calling `collect` (do not rerun research to recover a write error).
7. **No raw PDF `read_file` calls**: NEVER call `read_file` directly on raw `.pdf` files (`StartLine`/`EndLine` do NOT slice binary PDFs — the full multi-MB PDF attaches as multimodal media and can crash context summarization with `no messages fit within the context token budget`). Always read Docling-parsed Markdown (`docling/paper.md`, `tables/*.md`) or parse first via `docling`; use `read_file` visually only on extracted `figures/*.png` or `pages/*.png`.
8. **Heavy-input scratch notes & segmented delivery**: Always pass the preallocated `scratch_path` in `invoke_subagent` prompts (and reinforce this rule in custom `define_subagent` `SystemPrompt`s). When a worker reads multiple large artifacts or papers, require it to log per-source notes to `<scratch_path>/notes.md` while reading, write `file_path` in segmented edits, and re-read `file_path` before finishing instead of piling 15+ large reads into context for a one-shot write.
9. **Role-stratified reasoning on AGY**: Native Antigravity `invoke_subagent` exposes `Model` (`inherit` / `flash` / `pro` etc.) rather than a per-call `thinking` parameter (unlike Pi's `pi_spawn_agent(thinking=...)`). When running Idea-Spark on AGY, do NOT pass unsupported thinking flags; keep lightweight extraction/assembly roles (`Reader`, `PortfolioWriter`) concise, use `Model="inherit"` (or role-appropriate tier when requested) for ideation/deep audits, and rely strictly on the Stage-1 math-free concise `IdeaCard` cap and advisory `bloat_metrics` on `collect`.
10. **Inline `input` payload on `ka_delphi`**: All `ka_delphi` actions that accept `input_path` also accept an inline JSON object via `input` (mutually exclusive with `input_path`, serialized size `<= 256 KiB`), eliminating one-off temp JSON files while preserving `input_path` and CLI compatibility.
11. **Physical lifecycle hooks (`hooks.json` + `bin/kvasir_hook.py`)**: Installed by default with `install_agy.sh` (disable with `--no-hooks`):
    - `PreToolUse(read_file)`: denies raw `.pdf` reads and points to existing `.work/docling/**/<stem>/paper.md` or `skills/docling/scripts/read_paper.py`.
    - `PreToolUse(call_mcp_tool)`: for `kvasir-agent_core`, denies non-absolute/missing/plugin/source `project` paths and enforces active `research-cycle` `ka_experiment(action="run")` prefix (`<cycle_id>-`), single-concurrency, and `maxLaunches` budget locks.
    - `Stop`: on `NO_TOOL_CALL` with `continuationActive=false`, issues at most one debounced continuation nudge if an uncollected Delphi deliverable or unmanaged (`workflow_managed=false`) active cycle in `deciding` phase was left hanging.

## 3. Complete-File Worker Protocol (AGY)

1. `[DELPHI]` Prepare assignment(s) (`open` → read `instruction_path` once via `read_file` → edit `input_templates` → `prepare`/`verify`).
2. `[AGY]` Launch worker(s) with `invoke_subagent` (passing complete `instructions`, `input_paths`, `file_path`, `scratch_path`; for Gestalt-Work `async_collaboration` use `TypeName="self"` or a custom subagent with `EnableWriteTools=true`, `EnableMCPTools=true`, plus the supplied `cli_command`).
   - `idea_spark` and `ponder_forge` workers need **no** Delphi ledger tool.
3. `[DELPHI]` Immediately record confirmed launch with `host_agent_id=<conversationId>` (`action="record"` or `op="record_delivery"`).
4. `[AGY]` End your turn (stop calling tools) to wait via Antigravity reactive wakeup; never poll in a loop.
5. `[FILE]` On write failure, save the worker's full reply to `file_path` via `write_file`.
6. `[DELPHI]` Collect `receipt_paths` after observed completion.

## 4. Unified `run_workflow` Automation Entrypoints (AGY Top-Level Only)

Every hands-off workflow script below is **stdlib-only**, launched **strictly from the top-level host conversation** (`run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` — Antigravity rejects `agent(type_name="self")` from inside a swarm worker), and keeps the main chat free for monitoring or steering. Main Agent still owns mode/budget/contract/tier choices and irreversible main-repo merges.

| Workflow | Open / Start Tool | Entrypoint (`.wf` / `.py`) | Key Optional `Args` Overrides | Ownership & Stop Boundary |
| --- | --- | --- | --- | --- |
| `research-cycle` | `ka_research_cycle(action="start"\|"resume")` | `antigravity/plugin/bin/cycle_workflow.{wf,py}` | `model_overrides`, `allow_auto_negative_result`, `run_poll_seconds` | Automates Critic→Actor→`stage_clean_reset`→Executor→run poll→`record_round`→`finish` (`claim_map_verification`); steer via `status`/`pause`/`stop`. |
| `delphi-idea-spark` | `ka_delphi(workflow="idea_spark", action="open")` | `delphi/idea-spark/ideaspark_workflow.{wf,py}` | `model_tiers`, `seed_idea_path`, `reviewers`, `auto_close_gate`, `seeds`, `candidate_count`, `stage` (`gap`\|`stage1`\|`stage2`\|`full`) | `open_discussion` & `breadth_exploration` run end-to-end (`bloat_metrics` retry + swap-consistent `Order X`/`Order Y`); `deep_exploration` defaults to staged `gap`→`stage1`→`stage2` confirmation. |
| `delphi-ponder-forge` | `ka_delphi(workflow="ponder_forge", action="open")` | `delphi/ponder-forge/ponder_workflow.{wf,py}` | `model_tiers`, `max_waves`, `max_verify_rounds`, `enable_stage2_check_report` | Controller-in-loop waves (`plan`/`prepare`/`collect`/`register_claims`/`local_verify`) + `final_verifier` / Stage-2 `check_report` gate → `finish` (`claim_map_verification`). |
| `delphi-gestalt-work` (`async_collaboration`) | `ka_delphi(workflow="gestalt_work", action="open", mode="async_collaboration")` | `delphi/gestalt-work/async_workflow.{wf,py}` | `model`, `worker_tasks` | Runs `prepare` → `parallel()` workers → `record` + write-failure fallback + `release_abandoned` + `collect`; returns structured deliverables handoff to Main Agent for code integration & `finish`. |
| `delphi-gestalt-work` (`hard` / `relay_climb`) | `ka_delphi(workflow="gestalt_work", action="open", mode="hard"\|"relay_climb")` | `delphi/gestalt-work/{hard,relay}_workflow.{wf,py}` | `model` | Multi-gen fleet (`hard`: locked Git + Two-Gate referee + `hard_final.md`; `relay_climb`: clean-code relay + `relay-eval` + `relay_final.md`); steer via `status`, `directive`, `set_phase`. |

### Gestalt-Work `mode="hard"` & `mode="relay_climb"` Live Fleet Controls

Use `mode="hard"` (`2..8` slots, default `4`, zero LLM parent) for larger verifiable coding, reproduction, or engineering builds, or `mode="relay_climb"` (`1..8` slots, default `4`, zero LLM parent, zero peer chat) for scalar objective numeric optimization / autoresearch climbs (instead of parent-integrated `async_collaboration`). For weak-verification or subjective open tasks, enable `"reviewer_on_landing": true` in `hard` or use `ponder_forge`.

1. **Open**: Call `ka_delphi(project=..., workflow="gestalt_work", action="open", mode="hard"|"relay_climb", goal=..., request_id=..., input=...|input_path=...)` (exact option schemas and `budget depth × basin rarity` routing for `greedy` / `isolated` / experimental `selective` are defined in [gestalt-work/README.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/gestalt-work/README.md)). `relay_climb` deterministically stages read-only `base/` and verifies the baseline score.
2. **Top-level launch**: Call `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` from the top-level chat and immediately end your turn.
3. **Live main-session controls while the fleet runs**:
   - **Check progress**: `ka_delphi(action="status", run_id=...)` (`git_progress` in `hard`, `relay_progress` in `relay_climb`) + `delphi/cli.py ... gestalt-work git-status` (`hard`) or `relay-status` (`relay_climb`)
   - **Steer / inject directive**: `ka_delphi(action="update", ...)` with `op="directive"` (`priority`: `normal` | `urgent`; surfaced automatically in worker `alerts` in `hard` or next-leg prompts in `relay_climb`)
   - **Trigger graceful landing**: `ka_delphi(action="update", ...)` with `op="set_phase"`, `phase="landing"` (stops spawning new generations/legs so in-flight work finishes cleanly)
   - **Pause / Emergency stop**: `ka_delphi(action="update", ...)` with `op="set_phase"`, `phase="paused"` | `"stopping"`
4. **Runtime paths, delivery & Pi parity**:
   - **`hard`** (`hard_workflow.wf` / `hard_workflow.py`): Isolated clones under `.work/gestalt-work/<run_id>/worktrees/<agent_id>`, rescued diffs under `archives/<agent_id>.patch`, disposable ephemeral home/TMPDIR (`worker_home_isolation=true`), concurrent Two-Gate plateau referee (`referee.py`), and final report `hard_final.md` (with merge commands).
   - **`relay_climb`** (`relay_workflow.wf` / `relay_workflow.py`): Ephemeral leg sandboxes under `.work/gestalt-work/<run_id>/relay/legs/<agent_id>/{work,home}` (wiped on `relay-harvest`), global best under `relay/best/`, diff-aware Two-Gate plateau referee, and final report `relay_final.md` (with non-destructive `cp` commands; `<project>` stays untouched).
   - **Pi parity**: Pi shares the same SQLite ledger, verifier, `git_integration.py`, `relay_eval.py`, and CLI subcommands via `subagent-pi` (AGY automates `relay_climb` / `selective` scheduling via `run_workflow`; Pi operators invoke `relay-stage [--migrant-ref-dir ...]` and `relay-harvest` via CLI).

*(For `ka_research_cycle` bounded sequential loops and `clean_reset=true` on AGY, see [research-cycle/SKILL.md](file://{{KVASIR_SOURCE_ROOT}}/antigravity/skills/research-cycle/SKILL.md).)*

## 5. CLI Fallback and Maintenance

When `ka_delphi` is unavailable (for example, inside a worker running shell commands directly) or when running Gestalt-Work Git or Relay-Climb operations, use the upstream Kvasir CLI with the explicit project state directory:

```bash
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark call OPERATION --json-file payload.json
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge start --goal "..."
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file call.json
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work merge --project /absolute/project --run-id RUN_ID --agent-id s1-g1 --repo-dir /absolute/project/.work/gestalt-work/RUN_ID/worktrees/s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work git-status --project /absolute/project --run-id RUN_ID
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work worktree create --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work worktree cleanup --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-eval --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-status --project /absolute/project --run-id RUN_ID
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-stage --project /absolute/project --run-id RUN_ID --agent-id s1-g1 [--migrant-ref-dir /path/to/local_best]
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-harvest --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file full-tool-arguments.json
```

See upstream [HOSTS.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/HOSTS.md), [COORDINATION.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/COORDINATION.md), and [gestalt-work/README.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/gestalt-work/README.md) for complete schemas.
