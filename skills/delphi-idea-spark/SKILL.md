---
name: delphi-idea-spark
description: Review an existing research idea, develop one ResearchProposal, or explore an AIM-style IdeaPortfolio via Delphi's shared SQLite ledger, file delivery, and native agents.
---

# Idea-Spark (`workflow: "idea_spark"`)

## 1. Routing & Modes
- **Use** for idea critique, depth-first proposal development, or breadth-first idea portfolios. *(Verifier-gated solving → `delphi-ponder-forge`; peer task claims → `delphi-gestalt-work`.)*
- **`mode` (`open`, fixed per room — open a new room to switch)**:
  - `open_discussion` *(default)*: Independent review (`r1`), rebuttal (`r2`), re-review (`r3`), parent terminal gate (`r4` via `finish`).
  - `deep_exploration`: `GapFinder` → `Innovator` (`C<n>`) → `Reviewer` → `ProposalWriter` → `ResearchProposal` (no experiments).
  - `breadth_exploration`: AIM-style ideation ONLY (NO code/experiments) → `IdeaPortfolio` + selected `IdeaCard` files.

## 2. Hard Invariants
- **Ownership**: `ka_delphi` owns ledger, artifacts, checkpoints, receipts, export ONLY (never launches/waits/cancels agents). **Host** owns execution & model limits. **Parent** owns `prepare`/`collect`/`update`, decisions, `finish`. **Workers** write complete UTF-8 Markdown to `file_path` (scratch in `scratch_path`); NEVER call ledger tools or close rooms.
- **Args & idempotency**: Always use `room_id` (NEVER `run_id`); omit unused fields. Fresh `request_id` per new `open`/`prepare` (and coordination `update`); exact reuse ONLY on retry. Follow `next_call` & templates.
- **Delivery != validity**: `collect` registers delivery ONLY, never scientific approval. Exploration reviews exclude peer exchange; revisions ALWAYS allocate a fresh `prepare` delivery.

## 3. `ka_delphi` Actions (`project`, `workflow:"idea_spark"`, `action`)

|`action`|Required|Optional|`input_path` JSON & Rules|
|---|---|---|---|
|`open`|`goal`,`request_id`|`mode`,`input_path`|Opt: `title`,`expected_agents`,`framing`. Omit `room_id`.|
|`status`|`room_id`|`limit`(1..50),`input_path`|Omit for snapshot; or `{"coordination":true,"after_seq":0}`.|
|`prepare`|`room_id`,`agent_id`,`input_path`,`request_id`|`role`|Req:`task`,`title`,`artifact_type`; opt:`inputs`,`phase`,`round_id`,`summary`,`role_path`. Rejects closed rooms.|
|`collect`|`room_id`,`receipt_paths`|`request_id`|Imports each receipt independently (`deliveries[]`).|
|`update`|`room_id`,`input_path`|`request_id`|Ledger keys: `checkpoint`,`messages`,`links`,`needs`,`need_updates`,`artifact_statuses`,`gates`. *(Coord `op` needs `request_id`.)*|
|`finish`|`room_id`,`input_path`|—|Mode JSON (Step 3). Closes room & exports `handoff.md`.|

## 4. Execution Flow (`[DELPHI]` = `ka_delphi`)
1. **Open / Resume**: `[DELPHI]` `open` (`goal`, `mode`, new `request_id`), or `status` (`room_id`). `[FILE]` Read `instruction_path` (`controller.md`) once; load ONLY assigned role docs.
2. **Phase Loop** *(until ready to finish or budget spent)*:
   - `[FILE]` Edit `input_templates.prepare` → `[DELPHI]` `prepare` (`room_id`, `agent_id`, opt `role`, new `request_id`).
   - `[HOST]` Run worker(s) with full `instructions`, `input_paths`, `file_path`, `scratch_path`; wait via host tool. Write fail → `[FILE]` save full reply to `file_path`.
   - `[DELPHI]` `collect` (`room_id`, `receipt_paths`).
   - `[DECIDE]` Read full files → `[FILE]` edit `input_templates.update` (`checkpoint`, opt `links`/`needs`/`messages`) → `[DELPHI]` `update`.
3. **Finish**: `[HOST]` Account for/cancel pending workers. `[FILE]` Write mode payload to `input_templates.finish` → `[DELPHI]` `finish`:
   - `open_discussion` *(omit `close_room`; bridge sets it)*: `{"gate_type":"overall","decision":"accepted|rejected|needs_more_evidence|superseded|retracted","rationale":"...","input_artifact_ids":[...]}`
   - `deep_exploration`: `{"status":"completed","final_artifact_id":"<ResearchProposal id>"}`
   - `breadth_exploration`: `{"status":"completed","final_artifact_id":"<IdeaPortfolio id>","selected_candidate_artifact_ids":["<IdeaCard id>"]}`
   - `deep`/`breadth` stop: `{"status":"stopped","stop_reason":"budget_exhausted"}` *(opt `final_artifact_id`)*.

## 5. Extensions
- **Coordination (`coordination_templates`)**: Stay on Steps 1–3 by default. Load [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for `batch_prepare`, `followup`, `record_delivery`, `message`/`record_message`, `recover_delivery`, or incremental `status`.
- **CLI / dashboard**: [HOSTS.md](../../delphi/HOSTS.md).
