# Mode: Deep Exploration (`workflow_mode: "deep_exploration"`)

Develop a methodological `ResearchProposal` depth-first on ONE active candidate (`C<n>`) from `problem_definition`, challenge, and practical constraints (no experiments executed).

> Attribution: Role division and research loop adapted from [IdeaScientist](https://github.com/jiarui-liu/IdeaScientist) ([arXiv 2610.04074](https://arxiv.org/abs/2610.04074)). Upstream material is CC BY-NC 4.0 (preserve license and attribution on direct reuse).

## 1. Artifact Pipeline & Checkpoint Fields

- **Pipeline**: `ResearchGoal` → `GapAnalysis` → `IdeaCard` (`C<n>`) → `MetaReview` *(+ on-demand `ObjectionValidation` → `FeedbackAudit`)* → `ResearchProposal` → `ProposalAudit` (plus `PriorArtEvidence` for Reader).
- **Checkpoint fields**: `phase`, `active_gap_artifact_id`, `active_candidate_artifact_id`, `candidate_label`, `next_action`, `next_inputs`, `revision_count`, `pending_receipts`, plus optional `coverage_complete`, `termination_reason`, `audit_blocked_artifact_ids`. Use `round_id="C<n>"` for candidate deliveries. Parent-written `phase` is authoritative even if a Reader finishes later.
- **Verification standard**: Follow [verification-policy.md](../verification-policy.md) (`False Reject > Missed Reject`; early-sketch standard for `IdeaCard`, AI/ML correctness standard for `ResearchProposal`).

## 2. Parent Decision Flow

- **STEP 1 — Frame**: Save `ResearchGoal`. Choose a central challenge axis, a finite task budget, and a revision allowance (2–3 revisions is a stop-loss guideline, not a rigid rule); record assumptions and resource limits.
- **STEP 2 — Find gaps**: Assign [Gap Finder](../roles/gap-finder.md) one axis → collect `GapAnalysis` → parent selects ONE concrete gap. *(Explore extra axes only when they can change the decision.)*
- **STEP 3 — Form / revise candidate**: Assign [Innovator](../roles/innovator.md) the selected gap, a fresh `C<n>` label, and relevant inputs → collect one `IdeaCard`.
- **STEP 4 — Independent review (+ on-demand validation & audit)**:
  - Assign [Reviewer](../roles/reviewer.md) the full `IdeaCard` and `GapAnalysis` → collect `MetaReview` (atomic 4-gate objections with separated `diagnosis` / `repair_request` / `repair_suggestion` / `clarification_request`).
  - **On-demand verification**: If `Reviewer` recommends `reject` OR a core-mechanism/scope `revise` (or raises a blocking objection), dispatch [Objection Validator](../roles/objection-validator.md) (`ObjectionValidation`, link `validates`) → [Feedback Auditor](../roles/feedback-auditor.md) (`FeedbackAudit`, link `audits`) against the full original inputs before branching.
    - If `FeedbackAuditor` upholds `diagnosis` but sets `route_rejection_upheld=false` (or confirms a supported local repair), downgrade `reject` → `revise` without losing the diagnosis.
    - Forward ONLY verbatim approved feedback items to `Innovator` (withheld optional suggestions stay excluded; `audit_blocked` findings go in `audit_blocked_artifact_ids` and cannot authorize rejection or clean pass).
- **STEP 5 — Branch on audited decision** *(parent owns decision; NO score auto-dispatches or auto-accepts)*:
  - **`survive`** *(no confirmed blocking defect, or explicit parent decision to proceed while retaining verified objections/uncertainties as `OpenNeed`)* → go to **STEP 6**.
  - **`revise`** *(confirmed local defect or supported local repair preserving the mechanism)* → pass ONLY approved diagnosis + repair target, name ONE weakest dimension, allocate a fresh `C<n+1>` file/label, link `evolves_from`, and return to **STEP 3**. *(Stop a direction when revisions add no substance.)*
  - **`reject`** *(requires confirmed `blocking` defect + audited `route_obstruction` with `route_rejection_upheld=true`)* → leave the rejected candidate intact, record why the route is obstructed (`termination_reason: "audited_rejection"` if stopping), pick another gap (return to **STEP 3**) or stop (**STEP 7b**).
- **STEP 6 — Write proposal**: Assign [Proposal Writer](../roles/proposal-writer.md) the gap, candidate, review/audits, and retained objections → collect `ResearchProposal`.
  - If writing exposes a critical mapping/mechanism failure → return to **STEP 3** (`Innovator`).
  - If writing exposes a critical prior-art omission → return to **STEP 2** (`GapFinder`).
- **STEP 6.5 — Proposal correctness audit**: Assign [Proposal Auditor](../roles/proposal-auditor.md) the full `ResearchGoal`, `GapAnalysis`, `IdeaCard`, retained objections, and `ResearchProposal` → collect `ProposalAudit` (link `audits`) covering all 4 pillars with full context retained.
  - `ready_for_human` *(and `coverage_complete=true`, no `audit_blocked_artifact_ids`)* → proceed to **STEP 7a** with `coverage_complete: true, termination_reason: "all_scopes_reviewed"`.
  - `revise_proposal` → allocate a fresh `ResearchProposal` revision with `ProposalWriter` addressing approved diagnoses only.
  - `return_to_innovator` → return to **STEP 3**; `return_to_gap_finder` → return to **STEP 2**.
  - `incomplete` *(unfinished search or inaccessible load-bearing source)* → resolve via `Reader` or record `coverage_complete: false` explicitly in checkpoint & handoff (never claim clean human readiness).
- **STEP 7 — Deliver / Stop**:
  - `[HOST]` Wait for or cancel all outstanding native workers and collect usable outputs.
  - **7a (`completed`)**: Finish with `{"status": "completed", "final_artifact_id": "<ResearchProposal id>", "coverage_complete": true|false, "termination_reason": "..."}`, then export/handoff.
  - **7b (`stopped`)**: If time or viable directions run out, optionally collect a stage `MetaReview` and finish with `{"status": "stopped", "stop_reason": "...", "coverage_complete": false, "termination_reason": "..."}`. *(Bookkeeping can be supplemented after stopping without reopening research.)*

## 3. Parent-Mediated Reader Pattern

- Research roles use native tools for short reads (do NOT force a Reader round trip for every citation).
- When long full-text, figures, or independent verification can change a decision, the role delivers progress + a **Reading requests** section (exact source/path/URL + focused questions). That progress file is NOT a completed stage.
- Parent dispatches [Reader](../roles/reader.md) (parallel for independent readings; reuse earlier digests when applicable), collects `PriorArtEvidence` files, and re-dispatches the requesting role with a **fresh** output receipt and the digest paths. Readers never spawn agents.

## 4. Epistemic Rules

- Read enough to settle load-bearing issues (source mechanism, closest prior method, mapping, transfer condition); keep remaining uncertainties explicit.
- Label predictions and planned experiments honestly — a completed proposal may contain unverified hypotheses. Budget exhaustion produces a stage report, NEVER an invented gate or fabricated experiment result.
