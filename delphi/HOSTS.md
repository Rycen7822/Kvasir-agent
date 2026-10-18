# Pi host contract

Delphi supplies discussion/research state and strategies. Pi and its installed delegation capability own models, agent lifetimes, tool access, concurrency, waiting and cancellation. Kvasir-agent does not install another agent harness or emulate an unavailable agent tool.

## Native tool and state

Use `ka_delphi` with an absolute research `project`, explicit `workflow=idea_spark|ponder_forge|gestalt_work` and `action`. State is project-bound at `<project>/.kvasir/delphi`. Open selects the workflow; later calls use the returned room_id/run_id. The parent keeps research decisions.

Read the selected instruction_path once, edit returned input templates and follow next_call. Each worker receives complete instructions, input files, durable output/receipt paths and a separate scratch directory. Workers deliver files; the parent collects after observed native completion. Idea-Spark/Ponder workers need no ledger tool. Gestalt workers receive task/publication templates and the exact CLI fallback. New allocations and Gestalt mutations use fresh request_id values; retries preserve identity and input. Existing allocation/handoff storage retains its historical `mcp/` directory name so identities remain recoverable.

Use returned coordination_templates for batch manifests, roles, focused followups, targeted messages, delivery recovery and incremental status; see [coordination](COORDINATION.md). Bind actual agent IDs with record_delivery before followup/recovery. Preparation returns files and targets, then the parent performs native execution and records the observed outcome. Independent review excludes peer exchange. No hooks are installed.

## Agent execution

Use the actual delegation/wait/followup/cancel interfaces exposed by the Pi installation, with their real signatures and the user's model restrictions. A wait response, elapsed time or prepared assignment does not prove completion. Delphi's system_prompt field is role text to include with the assignment, not an override of Pi system instructions.

For Ponder, record a confirmed start using task_id, status=started and host_agent_id. Collect complete files, preserving a full native reply at the preallocated path if writing failed. Reuse the same native agent for sequential work by logical role when supported. Full high/max strategies remain intact.

Idea-Spark selects open_discussion (default), deep_exploration or breadth_exploration. The parent prepares outputs, collects complete terminal contributions and records workflow decisions. Exploration reviews remain independent; registration does not scientifically approve an idea. Breadth delivers an IdeaPortfolio and selected IdeaCards without implementation or experiments.

Gestalt launches two workers by default, optionally four, with complementary initial directions and the complete shared goal. Record real starts/terminal outcomes. Workers may claim one unfinished task and publish usable partial results early; the parent integrates the final artifact. Imports stay in fresh private directories. Confirm terminal/not_started outcomes before finishing.

## CLI fallback and maintenance

Resolve the installed plugin root from the skill path, distinct from the research project. Use one absolute state directory shared by parent and workers:

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark call OPERATION --json-file payload.json
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge start --goal "..."
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file call.json
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file full-tool-arguments.json
```

The explicit state path is authoritative over inherited legacy environment settings. For payload help, use `idea-spark schema OPERATION` or `ponder COMMAND --help`. Configuration, maintenance and dashboard launch stay in CLI. Codex/MCP/Hermes registration is retired; the component Python modules are internal engines and CLI implementations.
