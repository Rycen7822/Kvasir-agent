# One-Sided Verification Policy for Idea-Spark

Shared epistemic policy adapted from OSVerify's one-sided verification framework (`arXiv:2610.18089` and Policy 2.5 / partial-progress / AI-ML correctness contracts) for ideation-only research review under limited human expert capacity.

## 1. Operating Point & Sketch / Partial-Progress Standard

- **One-sided objective**: Filter out demonstrably flawed, redundant, or prior-art-subsumed ideas while keeping **false rejections of rare valid sparks low** (`False Reject > Missed Reject`).
- **Ideation sketch standard**: An `IdeaCard` is an early research sketch (analogous to OSVerify `partial` / `FirstProof-Eval` mode), NOT a finished publication.
  - Explicit open hypotheses, deferred formal proofs, unexecuted experiments, and clearly labeled provisional assumptions are **NOT defects** solely because they remain unproved.
  - Missing exposition, lack of experimental numbers, or a request for extra baselines/ablations alone is **NOT evidence** that the proposed mechanism fails.
  - Passing review means *ready for human judgment or next stage*, NEVER *certified scientifically valid*.
- **Separate correctness from research taste**: Apply strict one-sided verification to mechanism coherence, assumption consistency, transfer mapping, prior-art collision, and proposal correctness. Keep novelty preference, significance, and portfolio ranking explicitly labeled as **provisional preference**.

## 2. Four-Gate Atomic Objection Discipline (For Proposers / Reviewers)

Each objection MUST be **one independently checkable allegation against one target** and pass all 4 gates before emission:

1. **As-written anchor**: Quote the exact passage/claim in the immutable `IdeaCard` / `ResearchProposal` (or cite both conflicting passages for an internal contradiction, or `"whole idea"` ONLY at whole-artifact scope). Challenge what is actually written, with the same assumptions, scope, and quantifiers.
2. **Independent failure check**: Explain concretely why the challenged claim, mapping, inference, or novelty assertion fails under the stated setup — never merely assert "unproven" or "suspicious".
3. **Impact chain**: Trace how the issue breaks a load-bearing component (core mechanism, object-to-object mapping, transfer condition, central novelty claim, or required evaluation target). Omit issues confined to optional commentary or phrasing.
4. **Stage-appropriate repair filter**: At `IdeaCard` stage, do not flag details deferred to `ProposalWriter` or downstream experiments. Flag load-bearing flaws whose fix requires changing an assumption, mechanism, mapping, or core claim.

- **Anti-relabeling**: If a challenged allegation fails during validation, mark it `not_real`; NEVER silently swap in a different defect and call the original allegation `confirmed`.
- **Whole-scope boundary**: Global incompleteness objections (`missing required goal obligation`) belong to whole-artifact scope ONLY — never treat content outside a focused pillar/section as missing from the full document.

## 3. Four-Dimensional Orthogonal Adjudication

Treat every proposed objection as an **untrusted hypothesis**. Actively try to disprove it against the full original inputs and primary literature before confirming. Record 4 separate dimensions:

1. **`assessment` (Realness)**:
   - `confirmed`: Concrete evidence establishes the exact alleged defect.
   - `not_real`: Misread, strawman, refuted by full context/sources, or an optional improvement/experiment demand. Release **no** feedback.
   - `unresolved`: Cannot be confirmed or refuted from accessible evidence (e.g., paywalled paper or empirical hypothesis). Permit **only** cautious `clarification_request` / `OpenNeed` — NEVER `reject`.
2. **`impact`**: `blocking` (undermines core mechanism, central novelty claim, or indispensable evidence) | `nonblocking` (local/secondary) | `unknown`.
3. **`supported_local_repair` (3 mandatory criteria)**:
   A confirmed `blocking` defect routes to **`revise`** (NOT `reject`) when a concrete local repair satisfies ALL three:
   - States a concrete, justified correction under the stated assumptions;
   - Preserves the original `ResearchGoal` domain, constraints, and core mechanism route (narrowing the claim is a `RegimeTransition` option, NOT a verified repair of the original claim);
   - Reconnects affected downstream mappings/claims without inventing an unrelated method.
   - Keep `assessment=confirmed` and accurate `impact`, set `route_rejection_supported=false`. Neither inability to find a repair nor speculation about a fix establishes rejection or repairability.
4. **`route_obstruction` (Required for `reject`)**:
   - Required to justify abandoning the current mechanism route (`reject`): concrete evidence of a fundamental obstruction (exact prior-art subsumption of the core mechanism, falsified indispensable assumption, or logical/mathematical contradiction) that local changes cannot resolve while preserving the route.
   - In `open_discussion` rebuttals: narrowing the claim is a scope change (`RegimeTransition`), not a verified repair of the original claim; proposing a future experiment does not establish that the experiment will succeed.
5. **Vacuous Narrowing (`scope-deflated`) vs. User-Directed Iteration**:
   - Distinguish **user-directed reframing** (the user explicitly narrows or redirects `ResearchGoal` during rapid ideation — always allowed, zero extra contract bureaucracy) from **silent agent scope-deflation** (facing a `route_obstruction`, an author piles restrictive caveats onto a proposal or rebuttal to shrink it into an unobjectionable edge case while presenting the defect as repaired).
   - When silent scope-deflation occurs, mark the finding **`scope-deflated`** instead of treating the route as cleanly repaired, and surface the explicit decision to the human (accept the narrower problem explicitly, or revisit alternative `IdeaCard` candidates from the pool). Do NOT auto-generate downstream experiment contracts during ideation unless the user explicitly asks.

## 4. Feedback as a Separate Object & Exact-Text Audit

A diagnosis can be true while its proposed revision is wrong or scope-mutating. Separate every feedback bundle into distinct IDed items by `kind`:
- `diagnosis` (what evidence actually establishes; distinguish false claim, invalid inference, prior-art collision, and missing support)
- `repair_request` (concrete obligation to resolve; does not claim it is solvable)
- `repair_suggestion` (optional concrete fix; must state if it narrows or changes scope)
- `clarification_request` (only for `unresolved` items; preserves uncertainty)

Before releasing audited feedback to drive `reject`, core `revise`, or final gates, `FeedbackAuditor` checks **every candidate text verbatim** on 5 boolean gates:
1. `grounded_in_source` — matches immutable inputs and verified primary sources;
2. `addresses_validated_issue` — targets the validated issue only, adding no unrelated demands;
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

## 6. Literature Access Receipts vs. Dependency Verification & Coverage Hygiene

- **Access receipt != dependency verdict**: Record retrieval failures honestly (`metadata_only`, `access_denied`, `access_challenge`, `timeout`, `unreadable_image`, `code_unavailable`). An inaccessible paper or abstract-only page NEVER proves either a candidate defect OR novelty clearance — record `dependency_status: unresolved` (`OpenNeed`).
- **Two-step citation check**: (1) Verify the exact statement, definitions, and hypotheses in the primary source (not titles/snippets); (2) separately verify the candidate's specialization or transfer deduction.
- **Coverage & execution hygiene**: Record `coverage_complete` (`true` | `false`) and `termination_reason` (`all_scopes_reviewed` | `audited_rejection` | `budget_exhausted` | `review_inconclusive` | `execution_incomplete`) in room checkpoints when applicable. Unfinished searches, worker failures, or `audit_blocked_artifact_ids` NEVER authorize a clean `accepted` gate or clean `READY_FOR_HUMAN` handoff.

## 7. On-Demand Verification Trigger (Default Budget Policy)

Run independent `ObjectionValidator` → `FeedbackAuditor` **on demand at high-stakes transitions**, NOT on every rough early draft:
- **Always trigger** before: (a) `reject` / abandoning a candidate route in `deep_exploration` or eliminating a shortlisted card in `breadth_exploration`; (b) a core `revise` that alters the mechanism or problem scope; (c) Step 6.5 `ProposalAudit` on `ResearchProposal` before `deep_exploration` completion; (d) `open_discussion` blocking objections that would drive an `accepted`/`rejected` gate.
- **Optional / skip** for rough initial brainstorming drafts or minor non-blocking suggestions where parent inspection suffices.
