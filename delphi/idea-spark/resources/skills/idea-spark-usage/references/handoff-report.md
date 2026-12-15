# Standalone Handoff Report Reference (`[PARENT-ONLY]`)

Use after a terminal outcome (`gated`, `completed`, or `stopped`) when a researcher-facing standalone Markdown deliverable is needed.

## 1. Ledger Export vs. Handoff Report

- **`idea_spark_room_export`**: Deterministic operational history and file index — NOT automatically a human handoff report.
- **Standalone handoff report**: Self-contained scientific Markdown that a reader can understand WITHOUT the room, chat history, or internal IDs. Always open by explicitly declaring what it is: an *assessed idea*, a *complete untested proposal*, a *portfolio of untested ideas*, or a *stage report stopped by budget/reason*.

## 2. Required Sections by Mode & Outcome

| Mode & Outcome | Required Content |
| --- | --- |
| `open_discussion` | Idea, criticism, validation/audit status, rebuttal, re-review, actual gate & rationale, coverage/unresolved dependencies table (`coverage_complete`, `audit_blocked_artifact_ids`), retained claims, prior art, risks, experiment requirements, next actions. |
| `deep_exploration` (`completed`) | Based on collected `ResearchProposal` + `ProposalAudit`: problem/challenge, gap/nearest work, source mechanism & mapping, method, falsifiable predictions, experiment plan, assumptions, limitations, coverage/unresolved dependencies summary, references, next steps. |
| `deep_exploration` (`stopped`) | Completed research, abandoned directions (with audited `route_obstruction` rationale when applicable), unverified questions, coverage status, and observed `stop_reason` / `termination_reason`. |
| `breadth_exploration` | Based on collected `IdeaPortfolio` + tiered `IdeaCard` files: review coverage summary, direction map, **Tier 1 (Ready for Human Deep-Dive)**, **Tier 2 (Uncertain / Needs Targeted Check)** with 1–2 discriminating questions, **Tier 3 (Audited Eliminations)**, concrete mechanisms & differences, provisional selection reasons, source links, unresolved assumptions, and each card's durable absolute path. *(Ideation ONLY — reviewer agreement != experimental validation; never add implementation requirements or fabricated results.)* |

## 3. File Placement & Pre-Delivery Verification

1. `[FILE]` Preserve the registered proposal/portfolio/stage file intact and report its absolute path to the user.
2. `[FILE]` Write copies for outside readers to a durable user-visible project path (NEVER only under `.work/`). Put internal file paths and ledger IDs in an optional internal appendix.
3. `[GATE]` Read the actual final file, audit/coverage state (`coverage_complete`, `termination_reason`, `audit_blocked_artifact_ids`), and room checkpoint before reporting completion; disclose incomplete coverage or unresolved literature dependencies explicitly and label unverified assumptions and planned experiments honestly. A status snippet alone never replaces the full file.
