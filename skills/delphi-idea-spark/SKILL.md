---
name: delphi-idea-spark
description: Review ideas, build one ResearchProposal, or explore an AIM-style IdeaPortfolio via Delphi's SQLite ledger, file delivery, and native agents.
---

# Idea-Spark (`workflow: "idea_spark"`)

## 1. Routing & Mode Selection *(fixed per room; new room to switch)*
- **Use** for ideation, review, or proposals. *(Solving → `delphi-ponder-forge`; peer claims → `delphi-gestalt-work`.)*
- **Pick `mode` explicitly by input & goal** *(NEVER default to `open_discussion` for new ideation)*:
  - `open_discussion` *(API default)*: **Existing concrete idea/draft** to red-team, rebut, re-review & gate (`r1`→`r1.5` audit→`r2`→`r3`→`r4` `GateDecision`; *not for new ideation*).
  - `breadth_exploration`: **Open problem (no locked route)** needing **multiple orthogonal mechanisms** clustered & triaged → 3-tier `IdeaPortfolio` (`selected`/`uncertain`/`eliminated`) + `IdeaCard`s *(no code/experiments)*.
  - `deep_exploration`: **1 gap axis or chosen direction** needing **ONE audited proposal** (`GapFinder`→`Innovator` `C<n>`→`Reviewer`/audit→`ProposalWriter`→`ProposalAuditor`→`ResearchProposal`; *no experiments*).
- **Unclear / Chaining**: Ambiguous breadth vs. depth → ask briefly or chain rooms (`breadth_exploration`→Tier-1 `IdeaCard`→new `deep_exploration`/`open_discussion`).

## 2. Hard Invariants
- **Ownership**: `ka_delphi`=ledger/files/checkpoints/export; **Host**=run/wait/cancel/limits; **Parent**=`prepare`/`collect`/`update`/decide/`finish`; **Workers**=write full MD to `file_path` (scratch:`scratch_path`), NEVER call ledger/close.
- **Args/idempotency**: Use `room_id` (no `run_id`); omit unused fields; fresh `request_id` per new `open`/`prepare`/coord `update` (reuse ONLY on retry); follow `next_call`/templates.
- **One-sided audit**: `collect`!=validity. Before `reject`/core `revise`/`ResearchProposal` handoff, run `ObjectionValidator`(`validates`)→`FeedbackAuditor`(`audits`, verbatim) or `ProposalAuditor` (`verification-policy.md`): local repair vs `route_obstruction`; inaccessible→`unresolved`; incomplete/audit-blocked never pass clean. No peer exchange in exploration; revisions use fresh `prepare`.

## 3. `ka_delphi` Actions (`project`, `workflow:"idea_spark"`, `action`)

|`action`|Required|Optional|`input_path` JSON & Rules|
|---|---|---|---|
|`open`|`goal`,`request_id`|`mode`,`input_path`|Opt:`title`,`expected_agents`,`framing`. Omit `room_id`; set `mode`.|
|`status`|`room_id`|`limit`(1..50),`input_path`|Omit:snapshot; or `{"coordination":true,"after_seq":0}`.|
|`prepare`|`room_id`,`agent_id`,`input_path`,`request_id`|`role`|Req:`task`,`title`,`artifact_type`; opt:`inputs`,`phase`,`round_id`,`summary`,`role_path`. Open rooms only.|
|`collect`|`room_id`,`receipt_paths`|`request_id`|Per-receipt import (`deliveries[]`).|
|`update`|`room_id`,`input_path`|`request_id`|Keys:`checkpoint`,`messages`,`links`,`needs`,`need_updates`,`artifact_statuses`,`gates`. *(Coord `op` needs `request_id`.)*|
|`finish`|`room_id`,`input_path`|—|Mode JSON (Sec 4). Closes & exports `handoff.md`.|

## 4. Execution Flow (`[DELPHI]`=`ka_delphi`)
1. **Open/Resume**: `[DELPHI]` `open`(`goal`,`mode`,`request_id`) or `status`(`room_id`). Read `instruction_path` once; load ONLY assigned role docs.
2. **Loop** *(until done/budget)*: Edit `prepare` template→`[DELPHI]` `prepare`→`[HOST]` run worker(s) (`instructions`,`input_paths`,`file_path`,`scratch_path`) & wait (write fail→save full reply to `file_path`)→`[DELPHI]` `collect`(`receipt_paths`)→read full files→edit `update` template→`[DELPHI]` `update`.
3. **Finish**: Stop pending workers; fill `finish` template→`[DELPHI]` `finish`:
   - `open_discussion` *(omit `close_room`)*: `{"gate_type":"overall","decision":"accepted|rejected|needs_more_evidence|superseded|retracted","rationale":"...","input_artifact_ids":[...]}`
   - `deep_exploration`: `{"status":"completed","final_artifact_id":"<ResearchProposal id>"}`
   - `breadth_exploration`: `{"status":"completed","final_artifact_id":"<IdeaPortfolio id>","selected_candidate_artifact_ids":["<IdeaCard id>"]}` *(opt `uncertain_*`/`eliminated_*`)*
   - `deep`/`breadth` stop: `{"status":"stopped","stop_reason":"budget_exhausted"}` *(opt `final_artifact_id`)*.

## 5. Extensions
- **Coord**: [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for `batch_prepare`/`followup`/`record_delivery`/`message`/`record_message`/`recover_delivery`/incremental `status`.
- **CLI/dashboard**: [HOSTS.md](../../delphi/HOSTS.md).
