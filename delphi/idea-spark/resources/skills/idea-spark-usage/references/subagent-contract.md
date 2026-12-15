# Subagent Contract Reference (`[SUBAGENT-ONLY]`)

Use ONLY inside a bounded native child worker. Parent orchestration belongs in `parent-controller.md`.

## 1. Execution Steps

1. `[FILE]` **Read inputs in full**: Read all supplied `input_paths` (including complete files referenced by prior artifacts). Use read-only ledger queries (`idea_spark_room_status`, `idea_spark_message_read`, `idea_spark_artifact_read`) ONLY when extra room context is needed.
2. `[HOST]` **Do ONE assigned task**: Use the host's native file, search, and terminal tools within your assigned role and phase. Keep temporary notes in your assigned `.work` scratch directory.
3. `[FILE]` **Write complete report to `file_path`**: Consolidate ALL substantive content into the preallocated UTF-8 Markdown `file_path` — reasoning, sources, findings, objections, counterexamples, failed attempts, limitations, unresolved needs, proposed next actions, and explicit input artifact IDs/paths.
   - *Deep exploration reading pause*: If a long full-text/figure check is needed, write current progress plus a **Reading requests** section (exact sources + focused questions) and mark your final reply as `needs_reading` (progress != completed stage).
4. `[FILE]` **Verify & return**: Confirm `file_path` is written and readable, then return its absolute path, completion status (`completed` | `needs_reading` | `blocked`), and a brief index, then STOP.
   - **Write-failure fallback**: If writing `file_path` fails, return the **complete substantive body** plus the write error in your final reply so the parent can save it without rerunning research.

## 2. Hard Prohibitions (`NEVER`)

- **NEVER** overwrite a previously delivered file (the parent allocates a fresh path and ID for every revision).
- **NEVER** call `skill_manage`, spawn subagents, manage/close the room, export handoffs, or record gates (`Gatekeeper` only proposes a gate decision + rationale inside its report).
- **NEVER** substitute a short chat summary for a complete file delivery.
- Default workers do **NOT** need to call ledger write tools (`join`, `artifact_create`, `message_post`, `need_update`, `gate_record`).

## 3. Primary Artifact Types by Role

| Role | Primary `artifact_type` |
| --- | --- |
| `PriorArtBreaker` | `PriorArtEvidence` \| `NoveltyObjection` |
| `FeasibilityBreaker` | `FeasibilityObjection` \| `ReviewerRisk` \| `StressTest` |
| `ExperimentPlanner` | `ExperimentPlan` \| `BenchmarkRequirement` |
| `AuthorAdvocate` | `Rebuttal` \| `RevisionPlan` |
| `SchemaSurgeon` | `RevisionPlan` \| `RegimeTransition` |
| `BaselineRepair` | `BenchmarkRequirement` \| `ReviewerRisk` |
| `MetaReviewer` / `SkepticalAC` | `MetaReview` \| `ScoreCard` |
| `ObjectionValidator` *(on-demand)* | `ObjectionValidation` *(links `validates`; follow [verification-policy.md](verification-policy.md))* |
| `FeedbackAuditor` *(on-demand)* | `FeedbackAudit` *(links `audits` / optional `aliases` check; approve/withhold verbatim ONLY)* |
| `ProposalAuditor` *(Step 6.5 / pre-gate)* | `ProposalAudit` *(links `audits`; 4-pillar full-context correctness check)* |
| `Gatekeeper` | `MetaReview` (proposes final gate & scores; parent records `idea_spark_gate_record`) |
| Deep exploration (`roles/*.md`) | `GapFinder` → `GapAnalysis`; `Innovator` → `IdeaCard`; `Reviewer` → `MetaReview`; `Reader` → `PriorArtEvidence`; `ProposalWriter` → `ResearchProposal`; `ProposalAuditor` → `ProposalAudit` |
| Breadth exploration (`roles/*.md`) | `Ideator` → `IdeaCard`; `BreadthReviewer` → `MetaReview`; `Reader` → `PriorArtEvidence`; `PortfolioWriter` → `IdeaPortfolio` |

## 4. Parent-to-Child Prompt Checklist

Parent MUST pass: `room_id`, stable `agent_id`, `role`, `phase`, primary `artifact_type`, exact input artifact IDs & file paths, permitted tools, `.work` scratch directory, preallocated absolute `file_path`, complete-file rule, and full-reply fallback. *(Parent keeps `receipt_path`; worker only needs `file_path`.)*
