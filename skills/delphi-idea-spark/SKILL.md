---
name: delphi-idea-spark
description: Review ideas, build one fixed-mechanism ResearchProposal, or explore concise math-free IdeaCards via Delphi's SQLite ledger and native agents.
---

# Idea-Spark (`workflow: "idea_spark"`)

## 1. Mode Selection *(fixed per room; new room to switch)*
- **Use** for ideation/review/proposals. *(Solving→`delphi-ponder-forge`; peer builds→`delphi-gestalt-work`.)*
- **Pick `mode` explicitly** *(never default to `open_discussion` for new ideation)*:
  - `open_discussion` *(default)*: **Existing draft**→red-team, origin-dedup/lone-origin spotlight, rebuttal, re-review & `GateDecision`.
  - `breadth_exploration`: **Open problem**→dual-track math-free `IdeaCard`s (Track A lineage + Track B cross-domain/Bit-Flip/axis perturbation)→firewall screen + `A↔B` bottom-50% discard→3-tier `IdeaPortfolio` *(no code/exp)*.
  - `deep_exploration`: **1 gap/locked `IdeaCard`**→`GapFinder`→`Innovator` `C<n>`→`Reviewer`/audit→fixed-mechanism `ProposalWriter`→`ProposalAuditor`→`ResearchProposal` *(no exp)*.
- **Chain**: Ask if ambiguous, or chain `breadth_exploration`→Tier-1 `IdeaCard`→`deep_exploration`/`open_discussion`.

## 2. Invariants, Anti-Bloat & Tiers
- **Ownership**: `ka_delphi`=ledger/files/checkpoints/export/`bloat_metrics`/`covered_sources`; **Host**=run/wait/thinking; **Parent**=`open`/decisions/tiers (and manual `prepare`/`collect`/`update`/`finish`); **Workers**=write MD (`file_path`,`scratch_path`), never call ledger.
- **Stage-1 vs. 2**: Stage-1 `IdeaCard`=**Core 4 ≤500w, 0 display eqs, 1 mechanism, Naive-Baseline Audit, Paired Hard-Case, `signature_terms[]`+`alias_terms[]`** (uncapped `Grounding`). Stage-2 `ResearchProposal`=**frozen mechanism**, math only for ambiguity, additions ledger, hard-case suite & methodology hygiene.
- **Firewall, anti-echo & repair**: Reviewers obey **Information Firewall** (frozen files/sources; never `.work/delphi/`). Collapse shared-origin `r1` echoes→weight 1 & spotlight lone-origin objections (`r2`/`r4`); `prepare` auto-injects `covered_sources` (non-audit; opt `auto_covered_sources:false`) & prefer 1-round delta reads. Block only on `impossibility`/scoop/`Parsimony=0`; `parameter` never blocks; `regime`→limits. Polish ≤1 subtractive pass (`PRUNE`); broken core→regen (`structural_requirement`). Skip 3-stage audits in `breadth_exploration`; `ObjectionValidator`→`FeedbackAuditor` (`xhigh`) on key gates.
- **Tiers** *(Pi `thinking`, `xhigh`→`high`; AGY `Model`/`model_tiers`)*: `Reader`/`PortfolioWriter`=`low`–`medium` · Stage-1=Track B `medium`+Track A `high` · `GapFinder`/`BreadthReviewer`/`r1`=`high` · Stage-2/`ObjectionValidator`/`FeedbackAuditor`/`r3`–`r4`=`xhigh`.
- **Idempotency**: Fresh `request_id` per new `open`/`prepare`/coord `update` (reuse on retry); fresh `prepare`/revision.

## 3. Entry & Execution Paths (`project`, `workflow: "idea_spark"`)
- **Open / Status**:
  - `open`: req `goal`, `request_id`; opt `mode`, inline `input` (`<=256 KiB`) or `input_path` (`title`, `expected_agents`, `framing`). Returns `room_id`, `instruction_path`, `workflow_script_path`, `workflow_args`.
  - `status`: req `room_id`; opt `limit` (1..50), `input`/`input_path` (`{"coordination":true,"after_seq":0}`). Returns snapshot + `covered_sources`.
- **AGY top-level default (hands-off)**: after `open`, launch `run_workflow(ScriptPath=opened["workflow_script_path"], Args={**opened["workflow_args"], ...}, WaitMsBeforeAsync=0)` **strictly from top-level host conversation** (never from a swarm worker), then end turn. Main Agent passes fuzzy/tier choices in `Args`: `model_tiers`, `seed_idea_path`/`reviewers`/`auto_close_gate` (`open_discussion`), `seeds`/`candidate_count`/`max_polish_cards`/`reviewer_count` (`breadth_exploration`), or `stage` (`gap` *(default)*|`stage1`|`stage2`|`full`) + `selected_gap_artifact_id`/`locked_ideacard_artifact_id` (`deep_exploration`).
- **Pi / AGY manual mode**: after `open`, **MUST read** `instruction_path` and [manual-flow.md](references/manual-flow.md) **in parallel** before calling `prepare`, `collect`, `update`, or `finish`.

## 4. Refs
- [manual-flow.md](references/manual-flow.md) · [COORDINATION.md](../../delphi/COORDINATION.md) · [HOSTS.md](../../delphi/HOSTS.md).
