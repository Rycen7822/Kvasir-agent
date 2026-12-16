# Verification, Parsimony & Anti-Bloat Policy for Idea-Spark

Shared epistemic policy combining one-sided verification (`False Reject > Missed Reject` for valid early sparks) with strict **parsimony, anti-stitching, non-bloating repair, and dual-channel prior-art discipline**.

## 1. Operating Point & Sketch / Partial-Progress Standard

- **One-sided objective**: Filter out demonstrably flawed, prior-art-subsumed, or ad-hoc wrapper-stacked ideas while keeping **false rejections of rare valid sparks low** (`False Reject > Missed Reject`).
- **Ideation sketch standard**: A Stage-1 `IdeaCard` is a concise early research sketch, NOT a finished paper or implementation blueprint.
  - Explicit open hypotheses, deferred formal proofs, unexecuted experiments, and clearly labeled provisional assumptions are **NOT defects** solely because they remain unproved.
  - Missing exposition, lack of experimental numbers, or a request for extra baselines/ablations alone is **NOT evidence** that the proposed mechanism fails.
  - Passing review means *ready for human judgment or next stage*, NEVER *certified scientifically valid*.
- **Separate structural defects from taste preference**: Apply hard filtering ONLY to structural `impossibility`, exact single-primitive prior-art collision, and `Parsimony = 0` ad-hoc wrapper/module stacking. Keep relative novelty taste and portfolio priority explicitly labeled as **provisional preference**.

## 1.5 Ideation Parsimony, Anti-Stitching, Neutralization & Depth Floor

- **Parsimony Rubric (`0–3`)**:
  - `3` — *Single unified primitive*: one clean mechanism replaces separate components or explains the failure directly.
  - `2` — *Coordinated core*: a few tightly coupled steps/subroutines all serving **ONE central mechanism** (NOT an ad-hoc external wrapper stack).
  - `1` — *Bloated / patched*: unnecessary auxiliary losses, fallback branches, or extra parameters tacked onto the core idea.
  - `0` — *Kitchen-sink / wrapper stack*: ad-hoc multi-stage pipeline, stacked frozen models/controllers wrapping an unchanged core model, or `Composed` A+B stitching with no new structural lever → **Layer-1 hard reject / abandon** unless modifying the core is shown impossible.
- **Novelty Calibration (`Tuned / Composed / Modified / Invented`) & Stitching Cap**:
  - Combining known mechanisms/ingredients without a genuinely new primitive, reduction, encoding, or structural insight is capped at `Composed` (never Tier-1 structural novelty).
  - **Anti-stitching & anti-math-superiority guardrails**:
    - A composite pipeline stitching multiple existing components is **NOT** novel merely because no single retrieved paper has all N pieces together.
    - Do **NOT** assume a new model architecture or heavy mathematical formalism is superior to a diagnostic, empirical analysis, subtractive simplification, or clean theory contribution.
    - Do **NOT** reward length, equation density, Greek parameter count, coined acronyms, or component count; an elaborate design or invented test bed never makes an obvious idea less obvious.
- **Pre-Review Neutral Anonymization**: Before scoring or comparing `IdeaCard`s, strip coined acronyms, hype/promotional framing (`"first"`, `"paradigm-shifting"`, `"unified framework"`), epistemic boosters, and invented quantitative claims, and judge only the neutralized mechanism. Never penalize concise scope or calibrated uncertainty.
- **Depth Floor (Anti-Shallow-Incrementalism)**: Every `IdeaCard` must pass the **Naive-Baseline 3-Branch Audit** (state the simplest runnable version in 1 sentence and justify honestly why naive fails on an observation-model/structural premise beyond textbook tools, OR mark honest incremental, OR establish counter-intuitive minimalism with evidence of community disbelief) + ONE **Hook** shape (`Surprising empirical reveal` | `Structural reframe` | `Counter-intuitive minimalism`).
- **Retired audit bureaucracy**: Do NOT add corpus-wide reject-lesson checklists, formulaic anti-pattern sign-offs, or companion attestations; enforce ONLY Parsimony/wrapper stacking, single-primitive dual-channel collision, and structural `impossibility`.

## 2. Four-Gate Atomic Objection Discipline (For Proposers / Reviewers)

Each objection MUST be **one independently checkable allegation against one target** and pass all 4 gates before emission:

1. **As-written anchor**: Quote the exact passage/claim in the immutable `IdeaCard` / `ResearchProposal` (or cite both conflicting passages for an internal contradiction, or `"whole idea"` ONLY at whole-artifact scope). Challenge what is actually written, with the same assumptions, scope, and quantifiers.
2. **Independent failure check**: Explain concretely why the challenged claim, mapping, inference, or novelty assertion fails under the stated setup — never merely assert "unproven" or "suspicious".
3. **Impact chain**: Trace how the issue breaks a load-bearing component (core mechanism, object-to-object mapping, transfer condition, central novelty claim, or required evaluation target). Omit issues confined to optional commentary or phrasing.
4. **Stage-appropriate repair filter**: At Stage-1 `IdeaCard`, do NOT flag implementation details reserved for `ProposalWriter`, missing formulas, or untuned hyperparameters. Flag only load-bearing flaws whose fix changes an assumption, core mechanism, mapping, or core claim.

- **Anti-relabeling**: If a challenged allegation fails during validation, mark it `not_real`; NEVER silently swap in a different defect and call the original allegation `confirmed`.
- **Whole-scope boundary**: Global incompleteness objections (`missing required goal obligation`) belong to whole-artifact scope ONLY — never treat content outside a focused pillar/section as missing from the full document.

## 3. Defect Triage, Orthogonal Adjudication & Non-Bloating Repair

Treat every proposed objection as an **untrusted hypothesis**. Actively try to disprove it against the full original inputs and primary literature before confirming.

### 3.1 Three-Way Technical Defect Triage (`impossibility` vs. `regime` vs. `parameter`)

Classify every technical issue before deciding whether it blocks or triggers revision:
- **`impossibility` (blocking)**: The proposed procedure cannot compute, identify, or hold for **any** admissible variable assignment under the stated setup (logical/mathematical contradiction, fatal leakage, or exact core-mechanism collision).
- **`regime` (non-blocking)**: Edge cases or boundary regimes where assumptions weaken → record honestly in **limitations / falsification arms**; **NEVER** demand additive math patches, fallback branches, or extra regularizers to plug edge cases.
- **`parameter` (never blocking)**: Specific window sizes, thresholds, weights, or layer counts are the experimenter's job → candidate states **named variables with selection rules**, NEVER invented magic constants.

### 3.2 Four-Dimensional Orthogonal Adjudication

Record 4 separate dimensions:
1. **`assessment` (Realness)**:
   - `confirmed`: Concrete evidence establishes the exact alleged defect.
   - `not_real`: Misread, strawman, refuted by full context/sources, a `parameter` nitpick, or an optional improvement/experiment demand. Release **no** feedback.
   - `unresolved`: Cannot be confirmed or refuted from accessible evidence (e.g., paywalled paper or empirical hypothesis). Permit **only** cautious `clarification_request` / `OpenNeed` — NEVER `reject`.
2. **`impact`**: `blocking` (undermines core mechanism, central novelty claim, or indispensable evidence — requires `impossibility`, exact core-primitive scoop, or `Parsimony = 0`) | `nonblocking` (local/secondary/`regime`) | `unknown`.
3. **`supported_local_repair` (Bounded Subtractive / Equivalent-Swap Repair — max 1 pass at `IdeaCard` stage)**:
   A confirmed defect routes to **`revise`** ONLY when a bounded fix satisfies ALL four:
   - States a concrete, justified correction under the stated assumptions;
   - Preserves the original `ResearchGoal` domain, compute/resource ceiling, falsification target, and **core mechanism route** (narrowing the claim is a `RegimeTransition` option, NOT a verified repair of the original claim);
   - **Zero-bloat / subtractive-first discipline**: introduces **zero net increase** in external models, auxiliary losses, or chained wrapper stages, and passes the **Component Removal Test** (*if removing an added/modified component leaves core claims unchanged, `PRUNE` it rather than defending it*);
   - Reconnects affected downstream claims without inventing an unrelated method.
   - **NO in-place repair of broken core mechanisms**: If fixing a `blocking` defect requires adding an external module/model or redesigning the core mechanism itself, **do NOT repair in place** — set `route_rejection_supported=true`, emit a **`structural_requirement`** (*refuted proposition + salvageable insight ONLY — never an auditor-prescribed replacement design*), and regenerate fresh or `abandon`.
4. **`route_obstruction` (Required for `reject` / `abandon`)**:
   - Required to justify abandoning the current route: concrete evidence of a fundamental obstruction (exact single-primitive prior-art collision, structural `impossibility`, falsified indispensable assumption, or `Parsimony = 0` wrapper stack) that subtractive/equivalent-swap local changes cannot resolve.
   - In `open_discussion` rebuttals: narrowing the claim is a scope change (`RegimeTransition`), NOT a verified repair; proposing a future experiment is a plan, NOT proof that it succeeds.
5. **Vacuous Narrowing (`scope-deflated`) vs. User-Directed Iteration**:
   - Distinguish **user-directed reframing** (always allowed, zero extra contract bureaucracy) from **silent agent scope-deflation** (piling restrictive caveats onto a card or rebuttal to dodge a `route_obstruction` while calling it repaired). Mark silent scope-deflation **`scope-deflated`** and surface the decision to the human.

## 4. Feedback as a Separate Object & Exact-Text Audit

A diagnosis can be true while its proposed revision is wrong, bloating, or scope-mutating. Separate every feedback bundle into distinct IDed items by `kind`:
- `diagnosis` (what evidence actually establishes; distinguish `impossibility`, `regime`, prior-art collision, and `Parsimony = 0`)
- `repair_request` (concrete obligation to resolve; does not claim it is solvable)
- `repair_suggestion` (optional concrete non-bloating fix; must state if it narrows or changes scope)
- `clarification_request` (only for `unresolved` items; preserves uncertainty)

Before releasing audited feedback to drive `reject`, core `revise`, or final gates, `FeedbackAuditor` checks **every candidate text verbatim** on 5 boolean gates:
1. `grounded_in_source` — matches immutable inputs and verified primary sources;
2. `addresses_validated_issue` — targets the validated issue only, adding no unrelated or bloating demands;
3. `preserves_problem` — preserves `ResearchGoal` constraints (explicitly labeled scope narrowing is allowed only as an option, never presented as proving the original claim);
4. `scientifically_supported` — technical/empirical/statistical/citation reasoning holds;
5. `uncertainty_calibrated` — cleanly distinguishes established error, open gap, tentative idea, and verified fix.

- **Withhold, never rewrite**: Approve only if all 5 hold; mixed good/bad advice in one item is withheld as a unit. Never introduce unreviewed replacement prose.
- **Bundle gating**: A disputed/uncertain review or withheld `diagnosis` blocks that finding's entire bundle and rejection basis (`audit_blocked_artifact_ids`). Withholding an optional `repair_suggestion` does NOT suppress an approved `diagnosis` or `repair_request`.
- **Independent `route_rejection_upheld`**: Even when a `diagnosis` is upheld, if the `route_obstruction` argument is unsupported, withhold the rejection claim and set `route_rejection_upheld=false` — downgrading `reject` cleanly to `revise` without losing the diagnosis.

## 5. Audited Semantic Deduplication

When multiple reviewers flag overlapping issues (`open_discussion` `r1` or multi-review convergence):
- Keep every original worker file intact.
- Propose an `aliases` link ONLY when two objections target the exact same claim under the same assumptions for the same reason AND the incoming objection adds no material counterexample, citation, downstream impact, or supported local repair that could change adjudication (e.g., flipping `reject` → `revise`).
- Independently audit proposed `aliases` links against raw originals; when uncertain, keep both issues separate.

## 6. Dual-Channel Single-Primitive Prior-Art Check, Access Receipts & Coverage Hygiene

- **Single-primitive dual-channel collision (closing both Frankenstein & lexical blind spots)**:
  - Check prior-art collision on the candidate's **SINGLE core primitive** — NEVER excuse a stitched pipeline because *"no single retrieved paper has all N pieces together"*.
  - Query **two channels**: (1) **`signature_terms[]`** (the candidate's own mechanism terms, recent window) and (2) **cross-community `alias_terms[]`** (*what other fields/communities call the exact same mechanism*, multi-year window).
  - Score collision on **4 atomic axes** (`Problem framing`, `Core mechanism`, `Key insight`, `Application domain`), taking the **worst-case collision level (`L1` distinct → `L5` exact scoop)** across retrieved matches.
- **Access receipt != dependency verdict**: Record retrieval failures honestly (`metadata_only`, `access_denied`, `access_challenge`, `timeout`, `unreadable_image`, `code_unavailable`). An inaccessible paper or abstract-only page NEVER proves either a candidate defect OR novelty clearance — record `dependency_status: unresolved` (`OpenNeed`).
- **Two-step citation check**: (1) Verify the exact statement, definitions, and hypotheses in the primary source (not titles/snippets); (2) separately verify the candidate's specialization or transfer deduction.
- **Coverage & execution hygiene**: Record `coverage_complete` (`true` | `false`) and `termination_reason` (`all_scopes_reviewed` | `audited_rejection` | `budget_exhausted` | `review_inconclusive` | `execution_incomplete`) in room checkpoints when applicable. Unfinished searches, worker failures, or `audit_blocked_artifact_ids` NEVER authorize a clean `accepted` gate or clean `READY_FOR_HUMAN` handoff.

## 7. On-Demand 3-Stage Audit Trigger (Default Budget Policy)

Run heavy `ObjectionValidator` → `FeedbackAuditor` **ONLY at high-stakes gates**, NEVER as a default loop in `breadth_exploration`:
- **Trigger on**: (a) `deep_exploration` Step 6.5 `ProposalAudit` on `ResearchProposal` or audited route abandonment (`reject`); (b) `open_discussion` blocking objections driving an `accepted` / `rejected` terminal gate; (c) an explicit parent escalation on a disputed shortlisted card in `breadth_exploration`.
- **Exclude by default from `breadth_exploration` ideation screening**: Breadth screening uses **pre-review neutralization → single-pass independent screening → swap-consistent pairwise (`A↔B`) bottom-50% discard → at most 1 bounded subtractive polish**, without peer-reviewer discussion rounds or mandatory 3-stage audit loops.
