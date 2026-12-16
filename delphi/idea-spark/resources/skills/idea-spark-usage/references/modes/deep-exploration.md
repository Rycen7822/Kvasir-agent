# Mode: Deep Exploration (`workflow_mode: "deep_exploration"`)

Develop a **fixed-mechanism** methodological `ResearchProposal` depth-first on ONE active candidate (`C<n>`) from `problem_definition`, challenge, and practical constraints (no experiments executed).

> Attribution: Role division and research loop adapted from [IdeaScientist](https://github.com/jiarui-liu/IdeaScientist) ([arXiv 2610.04074](https://arxiv.org/abs/2610.04074)), paired with Stage-1/Stage-2 decoupling from [InsightPro](https://github.com/Einsia/InsightPro) and anti-bloat repair discipline from [ResearchStudio-Idea](https://github.com/microsoft/ResearchStudio). Upstream material preserves original licenses and attribution.

## 1. Artifact Pipeline, Checkpoint Fields & Reasoning Tiers

- **Pipeline**: `ResearchGoal` → `GapAnalysis` *(age-banded lineage tree + problem-level subtractive gap)* → Stage-1 concise math-free `IdeaCard` (`C<n>`) → `MetaReview` *(+ on-demand `ObjectionValidation` → `FeedbackAudit`)* → Stage-2 fixed-mechanism `ResearchProposal` → `ProposalAudit` (plus `PriorArtEvidence` for Reader).
- **Checkpoint fields**: `phase`, `active_gap_artifact_id`, `active_candidate_artifact_id`, `candidate_label`, `next_action`, `next_inputs`, `revision_count`, `pending_receipts`, plus optional `coverage_complete`, `termination_reason`, `audit_blocked_artifact_ids`. Use `round_id="C<n>"` for candidate deliveries. Parent-written `phase` is authoritative even if a Reader finishes later.
- **Verification standard**: Follow [verification-policy.md](../verification-policy.md) (`False Reject > Missed Reject`; concise math-free Stage-1 `IdeaCard` + fixed-mechanism Stage-2 `ResearchProposal`; `impossibility` vs. `regime` vs. `parameter` triage).
- **Role-stratified reasoning tiers** *(set via host thinking control such as Pi `pi_spawn_agent(thinking=...)`; degrade `xhigh` → `high` if unsupported; see [parent-controller.md](../parent-controller.md) Section 1.5)*:
  - `Reader`: `low`–`medium`
  - `GapFinder` / Stage-1 `Innovator` / Stage-1 `Reviewer`: **`high`** *(Stage-1 `Innovator` may also use `medium` for an exploratory cross-domain leap before locking a mechanism; Stage-1 card stays strictly ≤ 500 words, 0 display equations)*
  - **Stage-2 deep-dive & terminal audits** (`ProposalWriter` critical derivations, `ProposalAuditor`, `ObjectionValidator`, `FeedbackAuditor`): **`xhigh`** *(allocate maximum reasoning ONLY once a single core mechanism is locked or at high-stakes rejection/proposal gates)*

## 2. Parent Decision Flow

- **STEP 1 — Frame**: Save `ResearchGoal`. Choose a central challenge axis, explicit `What Stays Fixed` resource ceiling, a finite task budget, and a tight Stage-1 revision cap (**at most 1 bounded subtractive polish per candidate**; core mechanism failures regenerate fresh rather than patching in place). *(If entering from a locked Tier-1 `IdeaCard` from `breadth_exploration`, pass it directly and skip to STEP 4 or STEP 6 as appropriate.)*
- **STEP 2 — Find gaps (`high`)**: Assign [Gap Finder](../roles/gap-finder.md) one axis → collect `GapAnalysis` (age-banded lineage tree + `— stakes:` problem-level gaps, NO solutions yet) → parent selects ONE concrete gap. *(Explore extra axes only when they can change the decision.)*
- **STEP 3 — Form / polish / regenerate Stage-1 candidate (`medium`–`high`)**: Assign [Innovator](../roles/innovator.md) the selected gap, a fresh `C<n>` label, and relevant inputs → collect one concise math-free `IdeaCard` (Core 4 sections ≤ 450–500 words, 0 display equations, 1 core mechanism, Naive-Baseline 3-Branch Audit, `signature_terms[]` + `alias_terms[]`). Check advisory `bloat_metrics` if surfaced on `collect`.
- **STEP 4 — Independent review (`high`) + on-demand validation & audit (`xhigh`)**:
  - Assign [Reviewer](../roles/reviewer.md) the full `IdeaCard` and `GapAnalysis` → collect `MetaReview` (neutralized single-primitive dual-channel scoop `L1–L5`, `Parsimony 0–3`, Naive-Baseline check, 1 weakest dimension, 1-sentence strongest objection, `impossibility`/`regime`/`parameter` triage).
  - **On-demand verification (`xhigh`)**: If `Reviewer` recommends `reject` OR a blocking core-mechanism/scope `revise`, dispatch [Objection Validator](../roles/objection-validator.md) (`ObjectionValidation`, link `validates`) → [Feedback Auditor](../roles/feedback-auditor.md) (`FeedbackAudit`, link `audits`) against the full original inputs before branching.
    - If `FeedbackAuditor` upholds `diagnosis` but sets `route_rejection_upheld=false` (or confirms a non-bloating local repair), downgrade `reject` → `revise` without losing the diagnosis.
    - Forward ONLY verbatim approved feedback items to `Innovator` (`audit_blocked` findings go in `audit_blocked_artifact_ids` and cannot authorize rejection or clean pass).
- **STEP 5 — Branch on audited decision** *(parent owns decision; NO score auto-dispatches or auto-accepts)*:
  - **`survive`** *(no confirmed `impossibility`, `Parsimony = 0`, or exact single-primitive scoop; retained `regime` limits/uncertainties explicit as `OpenNeed`)* → lock the Stage-1 `IdeaCard` and go to **STEP 6**.
  - **`revise` (bounded 1-pass subtractive / equivalent-swap polish ONLY)** *(confirmed local defect preserving core mechanism with zero net bloat)* → pass ONLY approved diagnosis + ONE weakest dimension, require Component Removal Test (`PRUNE` non-essential additions), allocate a fresh `C<n+1>` file/label (`evolves_from`), and return to **STEP 3**. **Do NOT loop in-place repairs**: if the core mechanism itself is broken or a second polish would add modules/equations, route to **`reject` / fresh regeneration** instead.
  - **`reject` / regenerate** *(confirmed `impossibility`, exact single-primitive scoop, `Parsimony = 0` wrapper stack, or audited `route_obstruction` with `route_rejection_upheld=true`)* → leave the rejected candidate intact, extract **`structural_requirement`** (refuted proposition + salvage ONLY — never an auditor-prescribed replacement design), and either regenerate a fresh `C<n+1>` on the gap / pick another gap (**STEP 3**) or stop (**STEP 7b**, `termination_reason: "audited_rejection"`).
- **STEP 6 — Write fixed-mechanism proposal (`xhigh`)**: Assign [Proposal Writer](../roles/proposal-writer.md) the gap, locked Stage-1 `IdeaCard`, reviews/audits, and retained `regime`/objections → collect `ResearchProposal` (core mechanism & resource ceiling frozen; formulas ONLY where removing central ambiguity; explicit `Additions Relative to Original IdeaCard`).
  - If writing exposes a core-mechanism `impossibility` or broken mapping → return to **STEP 3** (`Innovator` with `structural_requirement`).
  - If writing exposes a critical prior-art omission → return to **STEP 2** (`GapFinder`).
- **STEP 6.5 — Proposal correctness & anti-bloat audit (`xhigh`)**: Assign [Proposal Auditor](../roles/proposal-auditor.md) the full `ResearchGoal`, `GapAnalysis`, locked Stage-1 `IdeaCard`, retained objections, and `ResearchProposal` → collect `ProposalAudit` (link `audits`) covering all 4 pillars (including fixed-mechanism fidelity & `PRUNE` bloat check).
  - `ready_for_human` *(and `coverage_complete=true`, no `audit_blocked_artifact_ids`)* → proceed to **STEP 7a** with `coverage_complete: true, termination_reason: "all_scopes_reviewed"`.
  - `revise_proposal` → allocate a fresh `ResearchProposal` revision with `ProposalWriter` addressing approved diagnoses and `PRUNE` removals only.
  - `return_to_innovator` → return to **STEP 3** (with `structural_requirement`); `return_to_gap_finder` → return to **STEP 2**.
  - `incomplete` *(unfinished search or inaccessible load-bearing source)* → resolve via `Reader` (`low`–`medium`) or record `coverage_complete: false` explicitly in checkpoint & handoff (never claim clean human readiness).
- **STEP 7 — Deliver / Stop**:
  - `[HOST]` Wait for or cancel all outstanding native workers and collect usable outputs.
  - **7a (`completed`)**: Finish with `{"status": "completed", "final_artifact_id": "<ResearchProposal id>", "coverage_complete": true|false, "termination_reason": "..."}`, then export/handoff.
  - **7b (`stopped`)**: If time or viable directions run out, optionally collect a stage `MetaReview` and finish with `{"status": "stopped", "stop_reason": "...", "coverage_complete": false, "termination_reason": "..."}`. *(Bookkeeping can be supplemented after stopping without reopening research.)*

## 3. Parent-Mediated Reader Pattern

- Research roles use native tools for short reads (do NOT force a Reader round trip for every citation).
- When long full-text, figures, or independent verification can change a decision, the role delivers progress + a **Reading requests** section (exact source/path/URL + focused questions). That progress file is NOT a completed stage.
- Parent dispatches [Reader](../roles/reader.md) at **`low`–`medium`** reasoning (parallel for independent readings; reuse earlier digests when applicable), collects `PriorArtEvidence` files, and re-dispatches the requesting role with a **fresh** output receipt and the digest paths. Readers never spawn agents.

## 4. Epistemic Rules

- Read enough to settle load-bearing issues (source mechanism, dual-channel single-primitive prior art, mapping, transfer condition); keep remaining `regime` boundaries and uncertainties explicit.
- Label predictions and planned experiments honestly — a completed proposal may contain unverified hypotheses. Budget exhaustion produces a stage report, NEVER an invented gate or fabricated experiment result.
