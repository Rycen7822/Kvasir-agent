# Mode: Open Discussion (`workflow_mode: "open_discussion"`)

Review an existing research idea through independent criticism, on-demand one-sided objection validation & audit, non-bloating rebuttal, re-review, and a parent-recorded terminal gate. Follow [verification-policy.md](../verification-policy.md) (`False Reject > Missed Reject`; Parsimony & `impossibility`/`regime`/`parameter` triage).

## Role-Stratified Reasoning Tiers

Set via host thinking control when available (e.g., Pi `pi_spawn_agent(thinking=...)`; degrade `xhigh` → `high` if unsupported; see [parent-controller.md](../parent-controller.md) Section 1.5):
- `Reader`: **`low`–`medium`**
- `r1` independent reviewers (`PriorArtBreaker`, `FeasibilityBreaker`, `SkepticalAC`, `ExperimentPlanner`) & `r2` `AuthorAdvocate`: **`high`**
- `r1.5` `ObjectionValidator` / `FeedbackAuditor`, `r3` re-review / `ProposalAuditor`, and `r4` `Gatekeeper` terminal gate: **`xhigh`**

## Round Flow (`r0` → `r4` → `handoff`)

- **`r0 / seed`**: Save `ResearchGoal`, `IdeaCard`, and `EvaluationRubric`; save checkpoint.
- **`r1 / review` (`high`)**: Dispatch relevant independent reviewers (`PriorArtBreaker`, `FeasibilityBreaker`, `SkepticalAC`, `ExperimentPlanner`), evaluating after neutral anonymization (stripping hype/acronyms). Each reviewer checks single-primitive dual-channel prior art (`signature_terms[]` + `alias_terms[]`), `Parsimony (0–3)`, and emits 4-gate atomic objections tagged with defect class (`impossibility` | `regime` | `parameter`) and separated into `diagnosis` / `repair_request` / `repair_suggestion` / `clarification_request`. Never block on `parameter` values or demand additive math patches for `regime` edge cases. Collect complete files and save checkpoint. *(Independent reports stay distinct even when they agree.)*
  - **Optional audited deduplication & on-demand verification (`r1.5`, `xhigh`)**:
    - When multiple `r1` reviewers raise overlapping objections, propose `aliases` links ONLY when target, assumptions, and objection match AND no new counterexample, citation, or supported local repair is lost; audit uncertain links independently (`FeedbackAuditor`). Keep all original artifacts intact.
    - For blocking objections (`impossibility`, exact single-primitive scoop, `Parsimony = 0`) that could drive a `rejected` gate or major pivot, dispatch [Objection Validator](../roles/objection-validator.md) (`ObjectionValidation`, link `validates`) → [Feedback Auditor](../roles/feedback-auditor.md) (`FeedbackAudit`, link `audits`) before `r2` (or before `r4`). Drop `not_real` allegations and `parameter` nitpicks; route `unresolved` items to `OpenNeed`; forward ONLY approved verbatim feedback texts.
- **`r2 / rebuttal` (`high`)**: Dispatch `AuthorAdvocate` and any needed repair role (`SchemaSurgeon`, `BaselineRepair`) to answer specific validated objections with `Rebuttal`, `RevisionPlan`, `ExperimentPlan`, or baseline repairs citing input paths/IDs; collect and save checkpoint.
  - **Anti-spin & anti-bloat rule**: Narrowing or changing the core claim is a scope change (`RegimeTransition`), NOT a verified repair of the original claim; proposing a future experiment is a plan, NOT proof that it succeeds; do NOT answer `regime` edge cases by bolting on unmotivated external models or auxiliary losses (pass the Component Removal Test; document `regime` bounds in limitations/falsification arms instead). If the core mechanism itself is broken (`impossibility`), acknowledge `requires_redesign` rather than patching in place.
- **`r3 / re-review` (`xhigh`)**: Reviewers (and, if a full proposal was revised, optional [Proposal Auditor](../roles/proposal-auditor.md)) inspect revised files, state resolved vs. unresolved issues, verify zero-bloat (`PRUNE` any unjustified defensive additions), separate `supported_local_repair` from `route_obstruction`, and deliver `MetaReview` or `ScoreCard`. Persist important outstanding `OpenNeed` entries; save checkpoint (`coverage_complete`, `audit_blocked_artifact_ids`).
- **`r4 / gate` (`xhigh`)**: `Gatekeeper` delivers its proposed decision in its file. Parent reviews and calls `idea_spark_gate_record` (CLI requires `"close_room": true`; `ka_delphi` sets it automatically and does not accept `close_room` in the finish JSON). Verify `has_terminal_gate` is `true`.
- **`final / handoff`**: Export the ledger and write a standalone handoff report when requested.

## Hard Invariants

- `r1`, `r2`, and `r3` are progress checkpoints ONLY — a message, child summary, or parent synthesis NEVER closes the room.
- **Coverage & audit hygiene**: Unfinished searches, missing critical reviewers, unresolved load-bearing literature dependencies, or `audit_blocked_artifact_ids` NEVER authorize `decision: "accepted"` — record `decision: "needs_more_evidence"` (or `rejected` ONLY on an audited `route_obstruction`) and disclose coverage gaps truthfully.
- Use finite waits and the parent's file recovery policy. If the review budget is exhausted, record a truthful `decision: "needs_more_evidence"` gate instead of looping indefinitely.
- On user stop/interruption, report the interruption as observed; resume later from the room checkpoint.
- The parent alone owns the gate decision and its rationale.
