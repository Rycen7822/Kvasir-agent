---
name: idea-spark-usage
description: Run open_discussion, deep_exploration, or breadth_exploration via Idea-Spark's SQLite ledger, native agents, and durable file delivery.
version: 0.4.0
license: MIT
---

# Idea-Spark Usage (Role & Mode Router)

Shared SQLite ledger + complete-file delivery. The host owns models, reasoning controls, tools, and native agent lifetimes; the parent owns research decisions and checkpoints. For Pi native tool calls, use `/skill:delphi-idea-spark` (`ka_delphi`). For CLI fallback, resolve the absolute prefix from [HOSTS.md](../../../../HOSTS.md):
`python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark`

## 1. Role Routing — Choose EXACTLY ONE Lane First

| Who You Are | Load These References ONLY |
| --- | --- |
| **`[PARENT-ONLY]` Parent / orchestrator** | Load [parent-controller.md](references/parent-controller.md), select ONE mode below, and load ONLY that mode doc (plus [verification-policy.md](references/verification-policy.md) for Parsimony, anti-bloat, and high-stakes audit rules). |
| **`[SUBAGENT-ONLY]` Subagent / worker** | Load [subagent-contract.md](references/subagent-contract.md) and ONLY the single assigned role reference (plus [verification-policy.md](references/verification-policy.md) for review/audit roles). Do NOT load parent docs. |
| **`[PARENT-ONLY]` Human handoff deliverable** | Load [handoff-report.md](references/handoff-report.md) on demand. |
| **CLI / dashboard / enum lookup** | Load [cli-dashboard.md](references/cli-dashboard.md) on demand. |

## 2. `[PARENT-ONLY]` Mode Selection

Select `workflow_mode` explicitly from the user's **input state and target deliverable** before calling `open` — **NEVER silently rely on the `open_discussion` default when generating new ideas or a proposal.**

| `workflow_mode` | Choose When (Input & Goal) | Do NOT Use When | Deliverable & Load |
| --- | --- | --- | --- |
| `open_discussion` *(API default & legacy rooms)* | User **already supplies a concrete idea/draft** and wants independent red-team review, non-bloating rebuttal, re-review, and a terminal accept/reject gate | No concrete idea exists yet (problem-only ideation) | Terminal `GateDecision` · [open-discussion.md](references/modes/open-discussion.md) |
| `breadth_exploration` | User supplies a **problem/topic without a locked direction** and wants **concise math-free orthogonal `IdeaCard`s** (dual-track low-anchoring ideation + neutralized screening & pairwise bottom-50% discard) before committing | Already committed to one mechanism needing a full proposal | Slim `IdeaPortfolio` + concise Stage-1 `IdeaCard` files (ideation ONLY, no code/experiments) · [breadth-exploration.md](references/modes/breadth-exploration.md) |
| `deep_exploration` | User supplies a **problem axis** (or **1 locked Stage-1 `IdeaCard`**) and wants to **develop ONE sourced mechanism `C<n>`** from age-banded gap analysis into a fixed-mechanism audited proposal | Comparing many competing directions first, or only gating an existing draft | One audited fixed-mechanism `ResearchProposal` (no code/experiments) · [deep-exploration.md](references/modes/deep-exploration.md) |

- **Ordered decision rule**: (1) Existing idea to critique/rebut/gate → `open_discussion`; (2) Open problem needing multiple competing directions → `breadth_exploration`; (3) Focused gap/direction needing one complete fixed-mechanism proposal → `deep_exploration`. If ambiguous between breadth and depth, ask briefly before opening (or chain rooms: `breadth_exploration` → lock 1 `Tier 1` `IdeaCard` → open a new `deep_exploration` or `open_discussion` room with prior files).
- **Stage decoupling & role-stratified reasoning** *(details in [parent-controller.md](references/parent-controller.md) Section 1.5)*:
  - Keep **Stage-1 `IdeaCard`s concise & math-free** (Core 4 ≤ 450–500 words, 0 display equations, ONE core mechanism, Naive-Baseline 3-Branch Audit, `signature_terms[]` + `alias_terms[]`); reserve formulas/blueprints strictly for **Stage-2 `deep_exploration` `ResearchProposal`** where they remove central ambiguity.
  - Do NOT lock one reasoning tier across all roles: route `Reader`/`PortfolioWriter` at **`low`–`medium`**, Stage-1 ideation at **Track B `medium` + Track A `high`**, `GapFinder`/`BreadthReviewer`/initial review at **`high`**, and Stage-2 deep-dive (`ProposalWriter`, `ProposalAuditor`, `ObjectionValidator`, `FeedbackAuditor`, terminal gates) at **`xhigh`** (degrade `xhigh` → `high` if host/model lacks it).
- Mode is fixed per room (`idea_spark_room_create` accepts `workflow_mode`; read via `idea_spark_room_status`). Switching modes always creates a new room passing prior files with origin references.
- **Resuming a room (`[PARENT-ONLY]`)**: Read room status, `workflow_state`, `pending_receipts`, and `next_inputs`; save phase/candidate/next_action via `workflow checkpoint` before launching new work.

## 3. Hard Boundary: `[PARENT-ONLY]` vs `[SUBAGENT-ONLY]`

- **`[PARENT-ONLY]`**: Create rooms, prepare deliveries, launch/wait/cancel native workers (setting role-appropriate reasoning tiers when host supports it), collect receipts (inspecting advisory `bloat_metrics` on `IdeaCard`s), read full files, record links/needs/checkpoints, and close/finish the room.
- **`[SUBAGENT-ONLY]`**: Read assigned inputs, execute ONE assigned task in ONE phase, keep scratch notes in `.work`, write the complete UTF-8 Markdown file to `file_path`, and return its absolute path (or full body on write failure). NEVER change active candidates, edit checkpoints, record gates, or spawn agents.
- **Shared invariants**: Delivery/registration != scientific validity. Revisions and independent reviewers ALWAYS receive fresh files and identities; re-collecting a receipt never repeats research. Exploration modes finish as `completed` or `stopped` without a terminal gate.
