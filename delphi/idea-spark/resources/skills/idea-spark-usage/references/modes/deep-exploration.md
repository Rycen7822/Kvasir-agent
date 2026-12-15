# Mode: Deep Exploration (`workflow_mode: "deep_exploration"`)

Develop a methodological `ResearchProposal` depth-first on ONE active candidate (`C<n>`) from `problem_definition`, challenge, and practical constraints (no experiments executed).

> Attribution: Role division and research loop adapted from [IdeaScientist](https://github.com/jiarui-liu/IdeaScientist) ([arXiv 2610.04074](https://arxiv.org/abs/2610.04074)). Upstream material is CC BY-NC 4.0 (preserve license and attribution on direct reuse).

## 1. Artifact Pipeline & Checkpoint Fields

- **Pipeline**: `ResearchGoal` → `GapAnalysis` → `IdeaCard` (`C<n>`) → `MetaReview` → `ResearchProposal` (plus `PriorArtEvidence` for Reader).
- **Checkpoint fields**: `phase`, `active_gap_artifact_id`, `active_candidate_artifact_id`, `candidate_label`, `next_action`, `next_inputs`, `revision_count`, `pending_receipts`. Use `round_id="C<n>"` for candidate deliveries. Parent-written `phase` is authoritative even if a Reader finishes later.

## 2. Parent Decision Flow

- **STEP 1 — Frame**: Save `ResearchGoal`. Choose a central challenge axis, a finite task budget, and a revision allowance (2–3 revisions is a stop-loss guideline, not a rigid rule); record assumptions and resource limits.
- **STEP 2 — Find gaps**: Assign [Gap Finder](../roles/gap-finder.md) one axis → collect `GapAnalysis` → parent selects ONE concrete gap. *(Explore extra axes only when they can change the decision.)*
- **STEP 3 — Form / revise candidate**: Assign [Innovator](../roles/innovator.md) the selected gap, a fresh `C<n>` label, and relevant inputs → collect one `IdeaCard`.
- **STEP 4 — Independent review**: Assign [Reviewer](../roles/reviewer.md) the full `IdeaCard` and `GapAnalysis` → collect `MetaReview`.
- **STEP 5 — Branch on Reviewer recommendation** *(parent owns decision; NO score auto-dispatches or auto-accepts)*:
  - **`survive`** *(or explicit parent decision to proceed while retaining reviewer objections)* → go to **STEP 6**.
  - **`revise`** → name ONE weakest dimension, allocate a fresh `C<n+1>` file/label, optionally link `evolves_from`, and return to **STEP 3**. *(Stop a direction when revisions add no substance or the mechanism is fundamentally broken.)*
  - **`reject`** → leave the rejected candidate intact, record why it was abandoned, pick another gap (return to **STEP 3**) or stop (**STEP 7b**).
- **STEP 6 — Write proposal**: Assign [Proposal Writer](../roles/proposal-writer.md) the gap, candidate, review, and retained objections → collect `ResearchProposal`.
  - If writing exposes a critical mapping/mechanism failure → return to **STEP 3** (`Innovator`).
  - If writing exposes a critical prior-art omission → return to **STEP 2** (`GapFinder`).
- **STEP 7 — Deliver / Stop**:
  - `[HOST]` Wait for or cancel all outstanding native workers and collect usable outputs.
  - **7a (`completed`)**: Finish with `{"status": "completed", "final_artifact_id": "<ResearchProposal id>"}`, then export/handoff.
  - **7b (`stopped`)**: If time or viable directions run out, optionally collect a stage `MetaReview` and finish with `{"status": "stopped", "stop_reason": "..."}`. *(Bookkeeping can be supplemented after stopping without reopening research.)*

## 3. Parent-Mediated Reader Pattern

- Research roles use native tools for short reads (do NOT force a Reader round trip for every citation).
- When long full-text, figures, or independent verification can change a decision, the role delivers progress + a **Reading requests** section (exact source/path/URL + focused questions). That progress file is NOT a completed stage.
- Parent dispatches [Reader](../roles/reader.md) (parallel for independent readings; reuse earlier digests when applicable), collects `PriorArtEvidence` files, and re-dispatches the requesting role with a **fresh** output receipt and the digest paths. Readers never spawn agents.

## 4. Epistemic Rules

- Read enough to settle load-bearing issues (source mechanism, closest prior method, mapping, transfer condition); keep remaining uncertainties explicit.
- Label predictions and planned experiments honestly — a completed proposal may contain unverified hypotheses. Budget exhaustion produces a stage report, NEVER an invented gate or fabricated experiment result.
