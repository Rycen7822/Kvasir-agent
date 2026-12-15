# Delphi

Multi-agent research strategies and durable project-local state inside Kvasir-agent, exposed via the native `ka_delphi` tool and fallback CLI. Delphi is separate from the daily `/research` loop.

## Workflow Selection

| Workflow | Pi Skill | Doc | When to Use |
| --- | --- | --- | --- |
| `idea_spark` | `/skill:delphi-idea-spark` | [idea-spark/README.md](idea-spark/README.md) | Open idea review/gate, deep `ResearchProposal` development, or AIM-style `IdeaPortfolio` + `IdeaCard` ideation (no experiments) |
| `ponder_forge` | `/skill:delphi-ponder-forge` | [ponder-forge/README.md](ponder-forge/README.md) | Complex problem solving with FrontierAgent `high`/`max` strategies (default `max`), task-board gating, conflict arbitration, and independent final verification |
| `gestalt_work` | `/skill:delphi-gestalt-work` | [gestalt-work/README.md](gestalt-work/README.md) | DeLM v3-style asynchronous cooperation (2 or 4 workers) with atomic task claims, early partial publications (`FACT`/`FAIL`/`DONE`), and parent integration |

## Architecture Boundaries

- **State directory**: `<ABS_PROJECT>/.kvasir/delphi` — parent and all workers MUST use the exact same directory.
- **Delphi owns**: Strategy prompts, SQLite ledgers, input templates, and durable file receipts. Delphi NEVER runs models or installs a separate agent harness.
- **Native host owns**: Model execution, delegation, waiting, messaging, concurrency, and cancellation.
- **Parent owns**: Research decisions, board/gate/checkpoint state, budget, and final delivery.
- **Scratch space**: Keep temporary work and migration notes under top-level `<ABS_PROJECT>/.work/`. *(Component Hermes metadata/registration is retired.)*

## Shared Contracts & CLI Entrypoint

- Native host contract, complete-file delivery, recovery, and CLI fallback: [HOSTS.md](HOSTS.md)
- Optional batch, follow-up, message, recovery, and incremental-event handoffs: [COORDINATION.md](COORDINATION.md)

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark config show
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge start --goal "Research question"
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi gestalt-work call --json-file /absolute/project/call.json
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi call --json-file /absolute/project/full-tool-arguments.json
```

## Testing

- Component engine suites: run `pytest` inside each component directory.
- Unified `ka_delphi` bridge: run the root Kvasir-agent API test suite.
