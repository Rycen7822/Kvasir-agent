# Mode: Breadth Exploration (`workflow_mode: "breadth_exploration"`)

Develop several distinct research ideas for one problem, organize them by mechanism, and deliver an `IdeaPortfolio` index linking separate `IdeaCard` files. **IDEATION ONLY — NO code implementation, NO experiments, NO measured performance claims.**

> Attribution: Informed by [AIM: Agentic Idea Management for Automated Research](https://arxiv.org/abs/2609.38445). Ideation-only adaptation; literature and reviewer rankings are provisional judgments, NOT measured experimental gains.

## 1. Artifact Types & Checkpoint Fields

- **Artifact types**: `IdeaCard` (individual mechanism), `PriorArtEvidence` (Reader), `MetaReview` (Reviewer), `IdeaPortfolio` (evolving direction map & final index).
- **Checkpoint fields**: `phase`, `round_index`, `next_action`, `next_inputs`, `pending_receipts`, `idea_pool_artifact_id` (latest collected `IdeaPortfolio` map), `selected_candidate_artifact_ids` (collected `IdeaCard` IDs). Keep full grouping, ranks, and rationale in files, not checkpoint prose. Counters are explicit values.

## 2. Parent Decision Flow

- **STEP 1 — Frame**: State the research question, constraints, existing inputs, and finite budget (2–3 rounds and 3–5 final cards are examples, NOT fixed quotas). Pick genuinely different initial directions — NEVER fill quotas with paraphrases. Save `ResearchGoal` when useful.
- **STEP 2 — Generate** *(parallel native assignments allowed; parent owns concurrency & agent reuse)*:
  Assign [Breadth Ideator](../roles/breadth-ideator.md) ONE focused task (`new direction`, `refine mechanism`, `cross-pollinate` citing exact source idea files, or `objection-guided revision`) → collect one `IdeaCard` per delivery. NEVER broadcast the entire pool to every worker.
- **STEP 3 — Organize**: Group the pool by mechanism, assumption, or method inside an `IdeaPortfolio` file (`idea_pool_artifact_id`). Split, merge, or rename groups ONLY when it changes a research decision.
- **STEP 4 — Independent review**: Assign [Breadth Reviewer](../roles/breadth-reviewer.md) to examine representative/shortlisted cards and closest prior work (and [Reader](../roles/reader.md) for focused source questions). Do NOT require a separate reviewer/reader for every draft or citation.
- **STEP 5 — Compare, select & allocate next round**:
  - Order directions and candidates with explicit reasons (mechanism clarity, difference from close work, feasibility, unresolved assumptions; ties allowed). Distinguish documented conflicts from unknowns. Keep distinct uncertain alternatives; NO score auto-accepts a candidate.
  - Choose BOTH a direction-level action (exploit vs. explore) and a candidate-level action (refine vs. diversify), then loop back to **STEP 2** until budget is spent, useful directions are covered, or another round would only rephrase existing mechanisms. *(Low reviewer confidence alone does NOT force repeated searches or mandatory revision loops.)*
- **STEP 6 — Deliver / Stop**:
  - Assign [Portfolio Writer](../roles/portfolio-writer.md) to assemble the final `IdeaPortfolio` linking each selected `IdeaCard`'s durable absolute path.
  - Collect and read all selected files; wait for or cancel pending native workers.
  - **Completed**: Finish with `{"status": "completed", "final_artifact_id": "<collected IdeaPortfolio id>", "selected_candidate_artifact_ids": ["<collected IdeaCard id>"]}` (all files must exist and be nonempty; >=1 selected idea; no fixed size, no `ResearchProposal`, no gate). Confirm `is_terminal` is `true`.
  - **Stopped**: Finish with `{"status": "stopped", "stop_reason": "budget_exhausted"}` (optional stage-file `final_artifact_id`; stopping without a final file is allowed).

## 3. Hard Invariants

- Never implement candidate methods, execute experiments, invent measurements, or add an implementation/acceptance gate.
- Material revisions get fresh files and IDs (optional `evolves_from`/`cites` links); old files remain readable.
- Unverified hypotheses, tentative preferences, and unresolved novelty/feasibility questions are valid in a completed portfolio; completion establishes file delivery ONLY.
