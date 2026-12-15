---
name: delphi-idea-spark
description: Review ideas, build one ResearchProposal, or explore an AIM-style IdeaPortfolio via Delphi's SQLite ledger, file delivery, and native agents.
---

# Idea-Spark (`workflow: "idea_spark"`)

## 1. Routing & Modes
- **Use** for idea review, deep proposals, or breadth portfolios. *(Solving → `delphi-ponder-forge`; peer claims → `delphi-gestalt-work`.)*
- **`mode` (`open`, fixed per room — new room to switch)**:
  - `open_discussion` *(default)*: `r1` review → on-demand `r1.5` validation/audit → `r2` rebuttal → `r3` re-review → `r4` gate (`finish`).
  - `deep_exploration`: `GapFinder` → `Innovator` (`C<n>`) → `Reviewer` *(+ on-demand `ObjectionValidator` → `FeedbackAuditor`)* → `ProposalWriter` → `ProposalAuditor` → `ResearchProposal` (no experiments).
  - `breadth_exploration`: Ideation ONLY (no code/experiments) → 3-tier `IdeaPortfolio` (`selected`/`uncertain`/`eliminated`).

## 2. Hard Invariants
- **Ownership**: `ka_delphi` owns ledger/files/checkpoints/export ONLY (never runs/waits/cancels). **Host** owns execution/limits. **Parent** owns `prepare`/`collect`/`update`, decisions, `finish`. **Workers** write complete Markdown to `file_path` (scratch: `scratch_path`); NEVER call ledger tools or close rooms.
- **Args & idempotency**: Always `room_id` (NEVER `run_id`); omit unused fields. Fresh `request_id` per new `open`/`prepare`/coord `update`; reuse ONLY on retry. Follow `next_call` & templates.
- **One-sided audit & validity**: `collect` != validity. Before `reject`, core `revise`, or `ResearchProposal` handoff, run on-demand `ObjectionValidator` (`validates`) → `FeedbackAuditor` (`audits`, verbatim approve/withhold) or `ProposalAuditor` per `verification-policy.md`: separate local repair from `route_obstruction`; inaccessible sources stay `unresolved`; incomplete/audit-blocked runs never pass clean. No peer exchange in exploration; revisions ALWAYS use fresh `prepare`.

## 3. `ka_delphi` Actions (`project`, `workflow:"idea_spark"`, `action`)

|`action`|Required|Optional|`input_path` JSON & Rules|
|---|---|---|---|
|`open`|`goal`,`request_id`|`mode`,`input_path`|Opt: `title`,`expected_agents`,`framing`. Omit `room_id`.|
|`status`|`room_id`|`limit`(1..50),`input_path`|Omit for snapshot; or `{"coordination":true,"after_seq":0}`.|
|`prepare`|`room_id`,`agent_id`,`input_path`,`request_id`|`role`|Req:`task`,`title`,`artifact_type`; opt:`inputs`,`phase`,`round_id`,`summary`,`role_path`. Rejects closed rooms.|
|`collect`|`room_id`,`receipt_paths`|`request_id`|Imports each receipt independently (`deliveries[]`).|
|`update`|`room_id`,`input_path`|`request_id`|Keys: `checkpoint`,`messages`,`links`,`needs`,`need_updates`,`artifact_statuses`,`gates`. *(Coord `op` needs `request_id`.)*|
|`finish`|`room_id`,`input_path`|—|Mode JSON (Step 3). Closes room & exports `handoff.md`.|

## 4. Execution Flow (`[DELPHI]` = `ka_delphi`)
1. **Open / Resume**: `[DELPHI]` `open` (`goal`,`mode`,`request_id`) or `status` (`room_id`). Read `instruction_path` once; load ONLY assigned role docs.
2. **Phase Loop** *(until done or budget spent)*:
   - Edit `input_templates.prepare` → `[DELPHI]` `prepare` (`room_id`,`agent_id`, opt `role`,`request_id`).
   - `[HOST]` Run worker(s) (`instructions`,`input_paths`,`file_path`,`scratch_path`); wait via host. Write fail → save full reply to `file_path`.
   - `[DELPHI]` `collect` (`room_id`,`receipt_paths`).
   - Read full files → edit `input_templates.update` (`checkpoint`, opt `links`/`needs`/`messages`) → `[DELPHI]` `update`.
3. **Finish**: Clear/cancel pending workers. Write mode JSON to `input_templates.finish` → `[DELPHI]` `finish`:
   - `open_discussion` *(omit `close_room`)*: `{"gate_type":"overall","decision":"accepted|rejected|needs_more_evidence|superseded|retracted","rationale":"...","input_artifact_ids":[...]}`
   - `deep_exploration`: `{"status":"completed","final_artifact_id":"<ResearchProposal id>"}`
   - `breadth_exploration`: `{"status":"completed","final_artifact_id":"<IdeaPortfolio id>","selected_candidate_artifact_ids":["<IdeaCard id>"]}` *(opt `uncertain_*`/`eliminated_*`)*
   - `deep`/`breadth` stop: `{"status":"stopped","stop_reason":"budget_exhausted"}` *(opt `final_artifact_id`)*.

## 5. Extensions
- **Coord**: [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for `batch_prepare`,`followup`,`record_delivery`,`message`/`record_message`,`recover_delivery`, or incremental `status`.
- **CLI / dashboard**: [HOSTS.md](../../delphi/HOSTS.md).
