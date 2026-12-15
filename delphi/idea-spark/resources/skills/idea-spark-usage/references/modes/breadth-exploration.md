# Mode: Breadth Exploration (`workflow_mode: "breadth_exploration"`)

Develop several distinct research ideas for one problem, organize them by mechanism, and deliver an `IdeaPortfolio` index linking separate `IdeaCard` files. **IDEATION ONLY — NO code implementation, NO experiments, NO measured performance claims.**

> Attribution: Informed by [AIM: Agentic Idea Management for Automated Research](https://arxiv.org/abs/2609.38445). Ideation-only adaptation; literature and reviewer rankings are provisional judgments, NOT measured experimental gains.

## 1. Artifact Types & Checkpoint Fields

- **Artifact types**: `IdeaCard` (individual mechanism), `PriorArtEvidence` (Reader), `MetaReview` (Reviewer), `ObjectionValidation` / `FeedbackAudit` (on-demand elimination/revision audit), `IdeaPortfolio` (evolving direction map & final index).
- **Checkpoint fields**: `phase`, `round_index`, `next_action`, `next_inputs`, `pending_receipts`, `idea_pool_artifact_id` (latest collected `IdeaPortfolio` map), and disjoint one-sided tier lists: `selected_candidate_artifact_ids` (Tier 1: ready for human deep-dive), `uncertain_candidate_artifact_ids` (Tier 2: promising sparks needing a targeted check), `eliminated_candidate_artifact_ids` (Tier 3: audited eliminations), plus optional `coverage_complete`, `termination_reason`, `audit_blocked_artifact_ids`. Keep full grouping, ranks, and rationale in files, not checkpoint prose. Counters are explicit values.
- **Verification standard**: Follow [verification-policy.md](../verification-policy.md) — one-sided filtering under limited human review capacity (`False Reject > Missed Reject`; protect uncertain coherent sparks from premature pruning while filtering demonstrably broken/subsumed ideas).

## 2. Parent Decision Flow

- **STEP 1 — Frame**: State the research question, constraints, existing inputs, and finite budget (2–3 rounds and 3–5 final cards are examples, NOT fixed quotas). Pick genuinely different initial directions — NEVER fill quotas with paraphrases. Save `ResearchGoal` when useful.
- **STEP 2 — Generate** *(parallel native assignments allowed; parent owns concurrency & agent reuse)*:
  Assign [Breadth Ideator](../roles/breadth-ideator.md) ONE focused task (`new direction`, `refine mechanism`, `cross-pollinate` citing exact source idea files, or `objection-guided revision`) → collect one `IdeaCard` per delivery. NEVER broadcast the entire pool to every worker.
- **STEP 3 — Organize**: Group the pool by mechanism, assumption, or method inside an `IdeaPortfolio` file (`idea_pool_artifact_id`). Split, merge, or rename groups ONLY when it changes a research decision.
- **STEP 4 — Independent review (+ on-demand elimination audit)**:
  - Assign [Breadth Reviewer](../roles/breadth-reviewer.md) to examine representative/shortlisted cards and closest prior work (and [Reader](../roles/reader.md) for focused source questions). Do NOT require a separate reviewer/reader for every draft or citation.
  - **On-demand validation & audit**: Before eliminating a shortlisted or distinct candidate (`Tier 3`) — or triggering a core mechanism revision — dispatch [Objection Validator](../roles/objection-validator.md) (`ObjectionValidation`, link `validates`) → [Feedback Auditor](../roles/feedback-auditor.md) (`FeedbackAudit`, link `audits`) on the proposed blocking objection.
    - Confirmed `route_obstruction` with `route_rejection_upheld=true` → move card to `eliminated_candidate_artifact_ids` (audited early-stop on further refinement of that card).
    - `unresolved` dependency or unproven route obstruction → keep card out of Tier 3; place in `uncertain_candidate_artifact_ids` (`Tier 2`) with the exact single discriminating question to resolve.
    - `not_real` objection → discard the objection silently to protect low FNR.
- **STEP 5 — Compare, bucket & allocate next round**:
  - Prioritize draining pending audits/validations before spawning more ideation (`Audit > Validate > Dedup > Ideate`).
  - Organize candidates into 3 disjoint one-sided tiers with explicit reasons (mechanism clarity, difference from close work, feasibility, unresolved assumptions; ties allowed; rankings remain provisional preferences ONLY):
    1. **Tier 1 (`selected_candidate_artifact_ids`) — Ready for Human Deep-Dive**: No confirmed blocking route obstruction; retained local revisions/assumptions explicit.
    2. **Tier 2 (`uncertain_candidate_artifact_ids`) — Uncertain / Needs Targeted Check**: Coherent distinct spark blocked on 1–2 `unresolved` literature/empirical questions (protected from premature elimination).
    3. **Tier 3 (`eliminated_candidate_artifact_ids`) — Audited Eliminations**: Confirmed `route_obstruction` (exact prior-art subsumption or core contradiction) preserved to prevent repeated rediscovery.
  - Choose BOTH a direction-level action (exploit vs. explore) and a candidate-level action (refine vs. diversify), then loop back to **STEP 2** until budget is spent, useful directions are covered, or another round would only rephrase existing mechanisms. *(Low reviewer confidence alone does NOT force repeated searches or mandatory revision loops.)*
- **STEP 6 — Deliver / Stop**:
  - Assign [Portfolio Writer](../roles/portfolio-writer.md) to assemble the final `IdeaPortfolio` linking each tiered `IdeaCard`'s durable absolute path.
  - Collect and read all selected files; wait for or cancel pending native workers.
  - **Completed**: Finish with `{"status": "completed", "final_artifact_id": "<collected IdeaPortfolio id>", "selected_candidate_artifact_ids": ["<Tier 1 IdeaCard id>"], "uncertain_candidate_artifact_ids": [...], "eliminated_candidate_artifact_ids": [...], "coverage_complete": true|false, "termination_reason": "..."}` (all referenced files must exist and be nonempty; `>=1` selected Tier 1 idea; tier lists must be disjoint; no fixed size, no `ResearchProposal`, no gate). Confirm `is_terminal` is `true`.
  - **Stopped**: Finish with `{"status": "stopped", "stop_reason": "budget_exhausted", "coverage_complete": false, "termination_reason": "budget_exhausted"}` (optional stage-file `final_artifact_id`; stopping without a final file is allowed).

## 3. Hard Invariants

- Never implement candidate methods, execute experiments, invent measurements, or add an implementation/acceptance gate.
- Material revisions get fresh files and IDs (optional `evolves_from`/`cites` links); old files remain readable.
- Unverified hypotheses, tentative preferences, and unresolved novelty/feasibility questions are valid in a completed portfolio; completion establishes file delivery ONLY.
