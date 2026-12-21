# Mode: Breadth Exploration (`workflow_mode: "breadth_exploration"`)

Develop several concise, high-taste, orthogonal Stage-1 `IdeaCard`s for one problem, organize them by mechanism, screen out bloated/scooped/obvious drafts without echo chambers, and deliver a clean `IdeaPortfolio` linking separate `IdeaCard` files. **IDEATION ONLY — NO code implementation, NO experiments, NO measured performance claims.**

> Attribution: Informed by [AIM](https://arxiv.org/abs/2609.38445), [BVSR](https://github.com/zou-group/BVSR), [TasteGap](https://github.com/ziyuuc/TasteGap), [ResearchStudio-Idea](https://github.com/microsoft/ResearchStudio), and [Second Opinions or Echoes](https://github.com/yuxiangwei0808/llm-review-panels). Ideation-only adaptation; literature and reviewer rankings are provisional judgments, NOT measured experimental gains.

## 1. Artifact Types, Checkpoint Fields & Reasoning Tiers

- **Artifact types**: `IdeaCard` (concise math-free single mechanism), `PriorArtEvidence` (Reader), `MetaReview` (single-pass screening / pairwise discard), `ObjectionValidation` / `FeedbackAudit` *(ONLY on explicit parent escalation for disputed shortlisted cards)*, `IdeaPortfolio` (evolving direction map & final index).
- **Checkpoint fields**: `phase`, `round_index`, `next_action`, `next_inputs`, `pending_receipts`, `idea_pool_artifact_id` (latest collected `IdeaPortfolio` map), and disjoint one-sided tier lists: `selected_candidate_artifact_ids` (Tier 1: ready for human deep-dive), `uncertain_candidate_artifact_ids` (Tier 2: promising sparks needing a targeted check), `eliminated_candidate_artifact_ids` (Tier 3: eliminated cards), plus optional `coverage_complete`, `termination_reason`, `audit_blocked_artifact_ids`. Keep full grouping, ranks, and rationale in files, not checkpoint prose. Counters are explicit values.
- **Verification standard**: Follow [verification-policy.md](../verification-policy.md) — Stage-1 math-free conciseness (Core 4 ≤ 450–500 words, 0 display equations), Parsimony `0–3`, single-primitive dual-channel scoop, Naive-Baseline depth guard, and non-bloating subtractive polish.
- **Role-stratified reasoning tiers** *(set via host thinking control such as Pi `pi_spawn_agent(thinking=...)`; see [parent-controller.md](../parent-controller.md) Section 1.5)*:
  - `Reader` / `PortfolioWriter`: **`low`–`medium`**
  - `BreadthIdeator` **Track B** (blind / cross-domain leap / Bit-Flip): **`medium`** *(or `low` — preserves taste entropy and avoids long-CoT bridge/synthesis collapse)*
  - `BreadthIdeator` **Track A** (subtractive lineage + Naive-Baseline audit): **`high`** *(constrained by strict ≤ 500-word, 0-display-equation Stage-1 contract)*
  - `GapFinder` / `BreadthReviewer` (neutralized screening + swap-consistent pairwise discard): **`high`** *(lightweight first-pass screening may use `medium`; reserve `xhigh` for explicit high-stakes escalations or downstream `deep_exploration`)*

## 2. Parent Decision Flow

- **STEP 1 — Frame & Anti-Obvious Setup**:
  - State the research question, `What Stays Fixed` compute/resource constraints, and finite budget. Save `ResearchGoal` when useful.
  - **STEP 1.5 (Optional **"10 Obvious Follow-Ups"** Negative Blacklist)**: From the seed problem/papers alone, list 10 obvious next-step extensions/tweaks. Reject any candidate matching this blacklist unless it passes a counter-intuitive-minimalism bar with explicit evidence.
- **STEP 2 — Low-Anchoring Dual-Track Generation** *(flat parallel blind generation; NEVER dump 20–30 paper summaries or 8-trap checklists into `BreadthIdeator`)*:
  - Split initial ideation across **Two Low-Anchoring Tracks** (and across distinct model families when the host supports it):
    - **Track A (`Subtractive Lineage`, `high`)**: Feed ONLY **5–7 proximal role-typed papers** (`Direct Predecessor`, `Gap & Motivation`, `Inspiration`, `Methodological Ingredient`, recent ~3y) + a compact **Age-Banded Method-Lineage Tree** highlighting **Subtractive Gaps** (shared inherited assumptions to remove). Dispatch isolated `Reader` (`low`–`medium`) ONLY after committing to ONE sharp gap.
    - **Track B (`Blind / Cross-Domain Leap`, `medium`)**: Feed a **1-sentence low-bit structural problem abstraction** (stripping baseline names and subfield jargon) + explicit cross-domain search across **≥ 3 external subfields**, **Bit-Flip (`spark`) assumption inversion** (*Bit → Flip → 4–6 word Spark*), and/or **Structured Axis Perturbation** (perturb one explicit problem/regime/estimand axis). Require every Stage-1 `IdeaCard` to include a compact **Paired Hard-Case / Diagnostic Challenge** (baseline-breaking regime + self-breaking adversarial hard case) inside Core 3.
  - **Operation & Contribution Diversification**:
    - Cap `Bridge / Synthesis / integrate / unify` slots at **at most 1 per batch**.
    - Explicitly assign slots to **`replace`**, **`decouple`**, **`subtractive removal`**, and **non-`"method"` contributions** (`diagnostic`, `empirical_analysis`, `subtractive_simplification`, `theory`).
    - Generate **≥ 5 distinct candidates** (or parallel batches of single-pass `K = 3` orthogonal sets) targeting **~5–8 top-level conceptual branches** (no single branch > 60% of budget), explicitly pushing past candidate #1.
  - Pass each parallel worker an explicit `already_claimed` list, a negative manifest of **`already_covered_sources`** (canonical arXiv IDs / DOIs / URLs from room `status.covered_sources` so parallel `Reader` / Track A workers skip already-read mainstream papers and hunt uncovered blind spots / cross-community aliases / counterexamples), and for `new direction`, a compact 1-line-per-cluster **Cluster Overview** — NOT full card prose. Prefer 1-round delta disclosure over multi-round free-text chatter. Inspect advisory `bloat_metrics` on `collect` (word count, equations, `has_hard_case_signal`).
- **STEP 3 — Organize (Constrained Mechanism Clustering & Distilled Lessons)**:
  Group the full pool into `K` mutually exclusive mechanism clusters (typically `2..6`; `K_max` is a hard cap, NOT a quota) inside an `IdeaPortfolio` working map (`idea_pool_artifact_id`):
  - **Full mutually-exclusive coverage**: every `IdeaCard` MUST appear in **exactly ONE** cluster; every cluster is non-empty; **NO catch-all `Misc/Other` bucket**.
  - **Mechanism-first, lineage-agnostic grouping**: cluster each card by the **mechanism actually written** in the card, NOT by dispatch label or `parent_id`.
  - Record per-cluster coverage counts (`n_ideas`, `n_reviewed`, Tier 1/2/3 breakdown) and maintain a compact **Distilled Lessons** list (`lesson_id`, verified constraint / dead-end / reusable insight, source `artifact_id` — ONLY from verified files).
- **STEP 4 — Fast Neutralized Screening & Swap-Consistent Pairwise Discard (NO 3-Stage Echo Chamber)**:
  - Shuffle candidate order before passing cards to [Breadth Reviewer](../roles/breadth-reviewer.md) (`high` or `medium`); reviewer evaluates under a strict **Information Firewall** (frozen cards & primary sources only, never worker scratchpads) after **neutral anonymization** (stripping coined acronyms, hype, and invented numbers) with **NO inter-reviewer discussion rounds**, checking Parsimony, single-primitive scoop, Naive-Baseline depth, and Paired Hard-Case diagnostic concreteness.
  - **Layer-1 Hard-Floor Elimination (`Tier 3`)**: Eliminate immediately on: (a) dual-channel single-primitive exact scoop (`L5` / verified subsumption), (b) `Parsimony = 0` ad-hoc external wrapper stacking or `Composed` A+B stitching without a new structural lever, or (c) confirmed structural **`impossibility`** (NEVER block on `parameter` choices; route `regime` edge cases to limitations/falsification arms).
  - **Swap-Consistent Pairwise (`A↔B`) Bottom-50% Discard**: Among Layer-1 survivors, run pairwise comparison checking both presentation orders (`A vs B` and `B vs A`) to discard the bottom ~50% while preserving distinct `Tier 2` sparks blocked only on `unresolved` evidence. Keep specialist blind-spot critiques explicitly labeled as **non-binding diagnostic flags for human review**.
  - **Optional escalated audit ONLY**: Dispatch `ObjectionValidator` → `FeedbackAuditor` (`xhigh`) ONLY if the parent faces a genuinely disputed elimination on a top shortlisted card (NOT as a default loop across the breadth pool).
- **STEP 5 — Bucket, Bounded Subtractive Polish (Max 1 Pass) & Next-Round Dispatch**:
  - Organize candidates into 3 disjoint one-sided tiers (rankings remain provisional priorities ONLY and NEVER auto-eliminate `Tier 2` sparks):
    1. **Tier 1 (`selected_candidate_artifact_ids`) — Ready for Human Deep-Dive**: Passes Layer-1 & pairwise cut; crisp single mechanism; retained `regime` limits explicit.
    2. **Tier 2 (`uncertain_candidate_artifact_ids`) — Uncertain / Needs Targeted Check**: Coherent distinct spark blocked on 1–2 `unresolved` literature/empirical questions.
    3. **Tier 3 (`eliminated_candidate_artifact_ids`) — Eliminations**: Failed Layer-1 hard floor or confirmed `route_obstruction` (preserved with `structural_requirement` to prevent rediscovery).
  - **Bounded Polish (AT MOST 1 pass on shortlisted Tier-1 cards, subtractive / equivalent-swap ONLY)**:
    - Zero net increase in external models, auxiliary losses, or parameters; compute ceiling & falsification MVE stay locked; every added/edited piece must pass the **Component Removal Test** (`PRUNE` if core claims are unchanged).
    - **NEVER repair a broken core mechanism in place**: emit `structural_requirement` (refuted proposition + salvage ONLY) and regenerate fresh in **STEP 2** or `abandon`.
  - **Two-Stage Anti-Collapse Dispatch** *(when another round is warranted)*:
    - *Stage 1 (Cluster-level blind Dense Rank)* + *Stage 2 (Within-cluster Dense Rank)* (`[1,2,2,3]` ties allowed, no skipped ranks).
    - Assign `(cluster_idx, cluster_action: exploit|explore, candidate_action: exploit|explore)` BEFORE choosing specific cards; except on a closing polish pass, do NOT assign every slot to one cluster or label every slot `exploit`. `candidate_action = explore` explicitly avoids the rank-1 card. Stop once useful orthogonal branches are covered or another round would only rephrase existing mechanisms.
- **STEP 6 — Deliver / Stop**:
  - Assign [Portfolio Writer](../roles/portfolio-writer.md) (`low`–`medium`) to assemble a slim, human-scannable final `IdeaPortfolio` linking each tiered `IdeaCard`'s durable absolute path (keeping raw collision/review logs in linked files so audit prose never buries the ideas).
  - Collect and read all selected files; wait for or cancel pending native workers.
  - **Completed**: Finish with `{"status": "completed", "final_artifact_id": "<collected IdeaPortfolio id>", "selected_candidate_artifact_ids": ["<Tier 1 IdeaCard id>"], "uncertain_candidate_artifact_ids": [...], "eliminated_candidate_artifact_ids": [...], "coverage_complete": true|false, "termination_reason": "..."}` (all referenced files exist and are nonempty; `>=1` Tier 1 idea; tier lists disjoint; no `ResearchProposal`, no gate). Confirm `is_terminal` is `true`.
  - **Stopped**: Finish with `{"status": "stopped", "stop_reason": "budget_exhausted", "coverage_complete": false, "termination_reason": "budget_exhausted"}` (optional stage-file `final_artifact_id`).

## 3. Hard Invariants

- Never implement candidate methods, execute experiments, invent measurements, or add an implementation/acceptance gate.
- Material revisions get fresh files and IDs (`evolves_from`/`cites`); old files remain readable.
- Unverified hypotheses, tentative preferences, and unresolved novelty/feasibility questions are valid in a completed portfolio; completion establishes file delivery ONLY.
