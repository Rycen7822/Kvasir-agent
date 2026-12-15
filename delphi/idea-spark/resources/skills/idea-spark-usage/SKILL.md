---
name: idea-spark-usage
description: Run open_discussion, deep_exploration, or breadth_exploration via Idea-Spark's SQLite ledger, native agents, and durable file delivery.
version: 0.3.0
license: MIT
---

# Idea-Spark Usage (Role & Mode Router)

Shared SQLite ledger + complete-file delivery. The host owns models, tools, and native agent lifetimes; the parent owns research decisions and checkpoints. For Pi native tool calls, use `/skill:delphi-idea-spark` (`ka_delphi`). For CLI fallback, resolve the absolute prefix from [HOSTS.md](../../../../HOSTS.md):
`python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark`

## 1. Role Routing — Choose EXACTLY ONE Lane First

| Who You Are | Load These References ONLY |
| --- | --- |
| **`[PARENT-ONLY]` Parent / orchestrator** | Load [parent-controller.md](references/parent-controller.md), select ONE mode below, and load ONLY that mode doc (plus [verification-policy.md](references/verification-policy.md) for high-stakes review/audit). |
| **`[SUBAGENT-ONLY]` Subagent / worker** | Load [subagent-contract.md](references/subagent-contract.md) and ONLY the single assigned role reference (plus [verification-policy.md](references/verification-policy.md) for review/audit roles). Do NOT load parent docs. |
| **`[PARENT-ONLY]` Human handoff deliverable** | Load [handoff-report.md](references/handoff-report.md) on demand. |
| **CLI / dashboard / enum lookup** | Load [cli-dashboard.md](references/cli-dashboard.md) on demand. |

## 2. `[PARENT-ONLY]` Mode Selection

| `workflow_mode` | Purpose | Load |
| --- | --- | --- |
| `open_discussion` *(default & legacy rooms)* | Independent review, rebuttal, re-review, and recorded terminal gate for an existing idea | [open-discussion.md](references/modes/open-discussion.md) |
| `deep_exploration` | Find a methodological gap, develop one sourced candidate `C<n>`, review/revise, write `ResearchProposal` (no experiments) | [deep-exploration.md](references/modes/deep-exploration.md) |
| `breadth_exploration` | Generate, organize, review, and select an `IdeaPortfolio` + `IdeaCard` files (ideation ONLY — no implementation/experiments) | [breadth-exploration.md](references/modes/breadth-exploration.md) |

- Mode is stored per room (`idea_spark_room_create` accepts `workflow_mode`; read via `idea_spark_room_status`). To switch modes, create a new room and pass prior files with origin references.
- **Resuming a room (`[PARENT-ONLY]`)**: Read room status, `workflow_state`, `pending_receipts`, and `next_inputs`; save phase/candidate/next_action via `workflow checkpoint` before launching new work.

## 3. Hard Boundary: `[PARENT-ONLY]` vs `[SUBAGENT-ONLY]`

- **`[PARENT-ONLY]`**: Create rooms, prepare deliveries, launch/wait/cancel native workers, collect receipts, read full files, record links/needs/checkpoints, and close/finish the room.
- **`[SUBAGENT-ONLY]`**: Read assigned inputs, execute ONE assigned task in ONE phase, keep scratch notes in `.work`, write the complete UTF-8 Markdown file to `file_path`, and return its absolute path (or full body on write failure). NEVER change active candidates, edit checkpoints, record gates, or spawn agents.
- **Shared invariants**: Delivery/registration != scientific validity. Revisions and independent reviewers ALWAYS receive fresh files and identities; re-collecting a receipt never repeats research. Exploration modes finish as `completed` or `stopped` without a terminal gate.
