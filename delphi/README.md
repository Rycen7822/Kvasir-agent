# Delphi

Multi-agent research strategies and durable project-local state inside Kvasir-agent, exposed via the native `ka_delphi` tool and fallback CLI. Delphi is separate from the daily `/research` loop.

## Workflow & Mode Selection

Choose the workflow from the shape of the task first, then pick its explicit mode/effort (do NOT rely on `idea_spark`'s API default `open_discussion` when generating new ideas or proposals):

| Workflow | Skill (`Pi` / `AGY`) | Choose When (Input & Goal) | Do NOT Choose When | Doc |
| --- | --- | --- | --- | --- |
| `idea_spark` | `delphi-idea-spark` | Ideation, red-team idea review, or building a methodological `ResearchProposal` (**no code/experiments**). | You need to solve/prove/build an answer directly (`ponder_forge`) or cooperatively edit/reproduce artifacts (`gestalt_work`). | [idea-spark/README.md](idea-spark/README.md) |
| `ponder_forge` | `delphi-ponder-forge` | One complex research, math, design, coding, or analysis problem needing decomposition, independent workers, conflict arbitration, and final verification. | You only want idea review/ideation (`idea_spark`) or free-form peer task claiming across workers (`gestalt_work`). | [ponder-forge/README.md](ponder-forge/README.md) |
| `gestalt_work` | `delphi-gestalt-work` | Parallelizable investigation, reproduction, prototype, or artifact production where 2 or 4 peer workers dynamically claim tasks and share early `FACT`/`FAIL`/`DONE` snapshots. | You require independent blind review or adversarial verification (workers must not exchange drafts — use `idea_spark` or `ponder_forge`). | [gestalt-work/README.md](gestalt-work/README.md) |

### Sub-Mode Quick Guide

- **`idea_spark` (`mode`, fixed per room — open a new room to switch)**:
  - **`open_discussion`** *(API default — NEVER use for new ideation)*: You **already have 1 concrete idea/draft** and want independent red-team review, rebuttal, re-review, and a formal terminal `GateDecision`.
  - **`breadth_exploration`**: You have an **open problem without a locked route** and want **multiple orthogonal mechanisms** clustered by mechanism and triaged into 3 tiers (`IdeaPortfolio` + `IdeaCard`s, no code/experiments).
  - **`deep_exploration`**: You have **1 problem axis or 1 chosen direction** (e.g. a Tier-1 `IdeaCard` from `breadth_exploration`) and want **ONE audited `ResearchProposal`** (`GapFinder` → `Innovator` → `Reviewer`/audit → `ProposalWriter` → `ProposalAuditor`, no experiments).
  - *Ambiguous ideation?* Ask briefly, or chain rooms: `breadth_exploration` → pick 1 Tier-1 `IdeaCard` → open a new `deep_exploration` (or `open_discussion`) room.
- **`ponder_forge` (`effort`)**: **`max`** *(default)* for high-stakes/ambiguous/controversial problems needing multi-axis corroboration, disproof waves, `local_verifier`, and full `final_verifier` re-derivation; **`high`** when budget/latency is tighter and sub-questions decompose cleanly with lower verification risk.
- **`gestalt_work` (`worker_count`)**: **`2`** *(default)* for typical cooperative builds/reproductions; **`4`** (`{"worker_count": 4}`) when work splits cleanly into 4+ loosely coupled modules/tracks.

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
