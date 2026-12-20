# Antigravity Host Contract for Kvasir Delphi

Delphi supplies discussion/research state, policies, templates, and durable file receipts under `<project>/.kvasir/delphi`. Antigravity owns models, subagent lifetimes, tool access, concurrency, reactive waiting, messaging, and cancellation.

## 1. Antigravity Tool Mappings

| Delphi Host Operation | Antigravity Native Tool |
| --- | --- |
| Call Delphi ledger (`[DELPHI]`) | `call_mcp_tool(ServerName="kvasir-agent_core", ToolName="ka_delphi", Arguments=...)` |
| Define custom worker role (optional) | `define_subagent(Name=..., Description=..., SystemPrompt=..., EnableWriteTools=..., EnableMCPTools=...)` |
| Launch a worker (`[AGY]`) | `invoke_subagent(TypeName="self" \| "research" \| <custom>, Role=..., Prompt=..., Model="inherit")` |
| Launch Gestalt-Work `mode="hard"` or `mode="relay_climb"` fleet | `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` *(top-level conversation only)* |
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

## 3. Complete-File Worker Protocol (AGY)

1. `[DELPHI]` Prepare assignment(s) (`open` → read `instruction_path` once via `read_file` → edit `input_templates` → `prepare`/`verify`).
2. `[AGY]` Launch worker(s) with `invoke_subagent` (passing complete `instructions`, `input_paths`, `file_path`, `scratch_path`; for Gestalt-Work `async_collaboration` use `TypeName="self"` or a custom subagent with `EnableWriteTools=true`, `EnableMCPTools=true`, plus the supplied `cli_command`).
   - `idea_spark` and `ponder_forge` workers need **no** Delphi ledger tool.
3. `[DELPHI]` Immediately record confirmed launch with `host_agent_id=<conversationId>` (`action="record"` or `op="record_delivery"`).
4. `[AGY]` End your turn (stop calling tools) to wait via Antigravity reactive wakeup; never poll in a loop.
5. `[FILE]` On write failure, save the worker's full reply to `file_path` via `write_file`.
6. `[DELPHI]` Collect `receipt_paths` after observed completion.

## 4. Gestalt-Work `mode="hard"` & `mode="relay_climb"` Hands-Off Fleet Protocol (AGY)

Use `mode="hard"` (`2..8` slots, default `4`, zero LLM parent) for larger verifiable coding, reproduction, or engineering builds, or `mode="relay_climb"` (`1..8` slots, default `4`, zero LLM parent, zero peer chat) for scalar objective numeric optimization / autoresearch climbs (instead of parent-integrated `async_collaboration`). For weak-verification or subjective open tasks, enable `"reviewer_on_landing": true` in `hard` or use `ponder_forge`.

1. **Open**:
   - **`hard`**: Call `ka_delphi(project=..., workflow="gestalt_work", action="open", mode="hard", goal=..., request_id=..., input_path=...)` (optional config: `worker_count`, `max_total_workers`, `stagger_seconds`, `quick_retire_seconds`, `workspace_mode`, `verify_cmd`, `reviewer_on_landing`, `referee_enabled`, `referee_interval_seconds`, `plateau_threshold`, `worker_home_isolation`).
   - **`relay_climb`**: Call `ka_delphi(..., action="open", mode="relay_climb", goal=..., request_id=..., input_path=...)` (required: `keep_files`, `eval_cmd`, `direction`; optional: `unit`, `worker_count`, `max_total_workers`, `swarm_mode`, `hint_first_leg`, `targets`, `eval_timeout_seconds`, `nelson_taper`, `taper_after_waves`, `taper_width`, `diversity_top_m`, `stagger_seconds`, `referee_enabled`, `referee_interval_seconds`, `plateau_threshold`). Deterministically stages `base/` and verifies the baseline score.
2. **Top-level launch requirement**: For both `hard` and `relay_climb`, call `run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` **strictly from the top-level host conversation** — Antigravity rejects `agent(type_name="self")` when `run_workflow` is invoked from inside a swarm worker. Immediately end your turn so the main chat stays free.
3. **Live main-session controls while the fleet runs**:
   - **Check progress**: `ka_delphi(action="status", run_id=...)` (`git_progress` in `hard`, `relay_progress` in `relay_climb`) + `delphi/cli.py ... gestalt-work git-status` (`hard`) or `relay-status` (`relay_climb`)
   - **Steer / inject directive**: `ka_delphi(action="update", ...)` with `op="directive"` (`priority`: `normal` | `urgent`; surfaced automatically in worker `alerts` or next-leg prompts)
   - **Trigger graceful landing**: `ka_delphi(action="update", ...)` with `op="set_phase"`, `phase="landing"` (stops spawning new generations/legs so in-flight work finishes cleanly)
   - **Pause / Emergency stop**: `ka_delphi(action="update", ...)` with `op="set_phase"`, `phase="paused"` | `"stopping"`
4. **Isolation, plateau referee & convergence**:
   - **`hard`** (`hard_workflow.wf` / `hard_workflow.py`): Spawns each generation with `workspace="inherit"` inside its own isolated clone (`.work/gestalt-work/<run_id>/worktrees/<agent_id>`) plus disposable ephemeral home/TMPDIR (`worker_home_isolation=true`, OAuth `refreshToken` stripped, `0444` credentials, memory excluded). A concurrent budget-redacted Two-Gate plateau referee (`referee.py`, `decision=="RESET"` AND `plateau_score >= plateau_threshold`, with mechanical stall headroom) cleanly resets stuck generations, releases abandoned claims, and archives dirty diffs (`archives/<agent_id>.patch`). Writes `hard_final.md` on convergence.
   - **`relay_climb`** (`relay_workflow.wf` / `relay_workflow.py`): Stages each leg into ephemeral `.work/gestalt-work/<run_id>/relay/legs/<agent_id>/{work,home}` with code-only batons (zero peer chat / narrative handovers). Workers run host-isolated `relay-eval` (clean base + `keep_files` overlay) with immediate mid-leg global promotion to `relay/best/`, stateless multi-tier numeric stretch targets, Top-M structural diversity pool during plastic waves, Nelson Tapering, and the Two-Gate plateau referee. `relay-harvest` wipes leg sandboxes completely; writes `relay_final.md` with safe manual copy-back `cp` commands without touching `<project>`.
5. **Pi parity**: Pi runs the exact same SQLite ledger, verifier, `git_integration.py`, `relay_eval.py`, `cli.py`, `hard-policy.md`, and `relay-policy.md`, substituting `subagent-pi` (`pi_spawn_agent` + `pi_wait_agent_background`) for AGY's `run_workflow`.

## 5. `ka_research_cycle` Clean-Artifact Reset (`clean_reset`)

During bounded sequential cycles (`ka_research_cycle` on `kvasir-agent_core`), when `stagnation_warning` or `meta_review_notice` flags exploration collapse, call `prepare_round(cycle_id=..., clean_reset=True, stretch_target=...)` (optional pure-numeric `stretch_target <= 160` chars, zero algorithmic prose). It stages a clean incumbent snapshot at `rounds/NNNN/clean-work` stripped of `.git`, sweep scripts, logs, and workspace context dirs, and writes a stripped `rounds/NNNN/clean-brief.md` omitting prior narrative handovers while preserving compact `negative_result` tombstones. Launch `[EXEC]` strictly inside the returned `clean_work_dir` using `clean_brief_path`, and mirror `clean_reset=True` / `stretch_target` on `record_round`.

## 6. CLI Fallback and Maintenance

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
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-stage --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work relay-harvest --project /absolute/project --run-id RUN_ID --agent-id s1-g1
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file full-tool-arguments.json
```

See upstream [HOSTS.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/HOSTS.md), [COORDINATION.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/COORDINATION.md), and [gestalt-work/README.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/gestalt-work/README.md) for complete schemas.
