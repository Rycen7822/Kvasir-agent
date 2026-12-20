---
name: delphi-idea-spark
description: Review ideas, build one fixed-mechanism ResearchProposal, or explore concise math-free IdeaCards via Delphi's SQLite ledger and native agents.
---

# Idea-Spark (`workflow: "idea_spark"`)

## 1. Mode Selection *(fixed per room; new room to switch)*
- **Use** for ideation/review/proposals. *(Solving→`delphi-ponder-forge`; peer builds→`delphi-gestalt-work`.)*
- **Pick `mode` explicitly** *(NEVER default to `open_discussion` for new ideation)*:
  - `open_discussion` *(default)*: **Existing draft**→red-team, non-bloating rebuttal, re-review & `GateDecision`.
  - `breadth_exploration`: **Open problem**→dual-track math-free `IdeaCard`s (Track A subtractive lineage + Track B cross-domain/Bit-Flip/axis perturbation)→firewall-isolated screen + `A↔B` bottom-50% discard→3-tier `IdeaPortfolio` *(no code/exp)*.
  - `deep_exploration`: **1 gap/locked `IdeaCard`**→`GapFinder`→`Innovator` `C<n>`→`Reviewer`/audit→fixed-mechanism `ProposalWriter`→`ProposalAuditor`→`ResearchProposal` *(no exp)*.
- **Chain**: Ask if ambiguous, or chain `breadth_exploration`→Tier-1 `IdeaCard`→`deep_exploration`/`open_discussion`.

## 2. Invariants, Anti-Bloat & Reasoning Tiers
- **Ownership**: `ka_delphi`=ledger/files/checkpoints/export/`bloat_metrics` (`word_count`,eqs,`has_hard_case_signal`); **Host**=run/wait/thinking; **Parent**=`prepare`/`collect`/`update`/`finish`; **Workers**=write MD to `file_path` (`scratch_path`), never call ledger.
- **Stage-1 vs. Stage-2**: Stage-1 `IdeaCard`=**Core 4 ≤500w, 0 display eqs, 1 mechanism, Naive-Baseline Audit, Paired Hard-Case (baseline+self-breaking), `signature_terms[]`+`alias_terms[]`** (uncapped `Grounding`). Stage-2 `ResearchProposal`=**frozen mechanism**, math only for ambiguity, additions ledger, hard-case suite & methodology hygiene.
- **Firewall & repair**: Reviewers obey **Information Firewall** (frozen files/sources only; never `.work/delphi/`). Block only on `impossibility`/scoop/`Parsimony=0`; `parameter` never blocks; `regime`→limits. Polish ≤1 subtractive pass (`PRUNE`); broken core→regen (`structural_requirement`). Skip 3-stage audits in `breadth_exploration`; `ObjectionValidator`→`FeedbackAuditor` (`xhigh`) on high-stakes gates.
- **Tiers** *(Pi `thinking`, `xhigh`→`high`; AGY `Model`)*: `Reader`/`PortfolioWriter`=`low`–`medium` · Stage-1=Track B `medium`+Track A `high` · `GapFinder`/`BreadthReviewer`/`r1`=`high` *(light `medium`)* · Stage-2 `ProposalWriter`/`ProposalAuditor`/`ObjectionValidator`/`FeedbackAuditor`/`r3`–`r4`=`xhigh`.
- **Idempotency**: Use `room_id`; fresh `request_id` per new `open`/`prepare`/coord `update` (reuse on retry); fresh `prepare` per revision.

## 3. `ka_delphi` Actions (`project`, `workflow:"idea_spark"`, `action`)

|`action`|Required|Optional|`input_path` JSON|
|---|---|---|---|
|`open`|`goal`,`request_id`|`mode`,`input_path`|Opt:`title`,`expected_agents`,`framing`. Set `mode`.|
|`status`|`room_id`|`limit`,`input_path`|Omit:snapshot; or `{"coordination":true,"after_seq":0}`.|
|`prepare`|`room_id`,`agent_id`,`input_path`,`request_id`|`role`|Req:`task`,`title`,`artifact_type`; opt:`inputs`,`phase`,`round_id`,`summary`,`role_path`.|
|`collect`|`room_id`,`receipt_paths`|`request_id`|Per-receipt import (`deliveries[]`; advisory `bloat_metrics`).|
|`update`|`room_id`,`input_path`|`request_id`|Keys:`checkpoint`,`messages`,`links`,`needs`,`need_updates`,`artifact_statuses`,`gates`.|
|`finish`|`room_id`,`input_path`|—|Mode JSON (Sec 4). Closes & exports `handoff.md`.|

## 4. Flow
1. **Open/Resume**: `open`(`goal`,`mode`,`request_id`) or `status`(`room_id`). Read `instruction_path`; load assigned role docs only.
2. **Loop**: `prepare`→`[HOST]` run at role tier (`instructions`,`input_paths`,`file_path`,`scratch_path`) & wait (write fail→save reply)→`collect`→read→`update`.
3. **Finish**: Stop workers; `finish`:
   - `open_discussion` *(no `close_room`)*: `{"gate_type":"overall","decision":"accepted|rejected|needs_more_evidence|superseded|retracted","rationale":"...","input_artifact_ids":[...]}`
   - `deep_exploration`: `{"status":"completed","final_artifact_id":"<ResearchProposal id>"}`
   - `breadth_exploration`: `{"status":"completed","final_artifact_id":"<IdeaPortfolio id>","selected_candidate_artifact_ids":["<IdeaCard id>"]}` *(opt `uncertain_*`/`eliminated_*`)*
   - Stop: `{"status":"stopped","stop_reason":"budget_exhausted"}`.

## 5. Refs
- [COORDINATION.md](../../delphi/COORDINATION.md) · [HOSTS.md](../../delphi/HOSTS.md).
