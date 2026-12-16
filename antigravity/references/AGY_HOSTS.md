# Antigravity Host Contract for Kvasir Delphi

Delphi supplies discussion/research state, policies, templates, and durable file receipts under `<project>/.kvasir/delphi`. Antigravity owns models, subagent lifetimes, tool access, concurrency, reactive waiting, messaging, and cancellation.

## 1. Antigravity Tool Mappings

| Delphi Host Operation | Antigravity Native Tool |
| --- | --- |
| Call Delphi ledger (`[DELPHI]`) | `call_mcp_tool(ServerName="kvasir-agent_core", ToolName="ka_delphi", Arguments=...)` |
| Define custom worker role (optional) | `define_subagent(Name=..., Description=..., SystemPrompt=..., EnableWriteTools=..., EnableMCPTools=...)` |
| Launch a worker (`[AGY]`) | `invoke_subagent(TypeName="self" \| "research" \| <custom>, Role=..., Prompt=..., Model="inherit")` |
| Bind `host_agent_id` | Store the `conversationId` returned by `invoke_subagent` |
| Serial follow-up or targeted message | `send_message(Recipient=<conversationId>, Message=...)` |
| Wait for workers | Stop calling tools and let Antigravity reactive wakeup deliver subagent replies (**never poll in a loop**) |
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
2. `[AGY]` Launch worker(s) with `invoke_subagent` (passing complete `instructions`, `input_paths`, `file_path`, `scratch_path`; for Gestalt-Work use `TypeName="self"` or a custom subagent with `EnableWriteTools=true`, `EnableMCPTools=true`, plus the supplied `cli_command`).
   - `idea_spark` and `ponder_forge` workers need **no** Delphi ledger tool.
3. `[DELPHI]` Immediately record confirmed launch with `host_agent_id=<conversationId>` (`action="record"` or `op="record_delivery"`).
4. `[AGY]` End your turn (stop calling tools) to wait via Antigravity reactive wakeup; never poll in a loop.
5. `[FILE]` On write failure, save the worker's full reply to `file_path` via `write_file`.
6. `[DELPHI]` Collect `receipt_paths` after observed completion.

## 4. CLI Fallback and Maintenance

When `ka_delphi` is unavailable (for example, inside a worker running shell commands directly), use the upstream Kvasir CLI with the explicit project state directory:

```bash
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark call OPERATION --json-file payload.json
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge start --goal "..."
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file call.json
python3 {{KVASIR_SOURCE_ROOT}}/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file full-tool-arguments.json
```

See upstream [HOSTS.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/HOSTS.md) and [COORDINATION.md](file://{{KVASIR_SOURCE_ROOT}}/delphi/COORDINATION.md) for complete schemas.
