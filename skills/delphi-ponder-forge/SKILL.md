---
name: delphi-ponder-forge
description: Solve complex research, coding, design, analysis, or math problems with FrontierAgent high/max strategies, task-board gating, and independent verification via ka_delphi.
---

# Ponder-Forge (`workflow: "ponder_forge"`)

## 1. Routing & Effort Selection
- **Use** to solve ONE complex problem via decomposition, independent workers, conflict arbitration, and verification. *(Ideation/review→`delphi-idea-spark`; peer builds→`delphi-gestalt-work`.)*
- **Choose `effort` (`open`)**:
  - `max` *(default)*: **High-stakes/ambiguous/proof-heavy/contentious problems** → 6-step strategy + 5 skeptic rules (2–3 independent axes/sub-question, reinvest in weak claims, >=2 corroboration + `local_verifier`, disproof wave, full `final_verifier` re-derivation).
  - `high`: **Tighter budget/latency or cleaner low-controversy decomposition** → 6-step base workflow + single independent `final_verifier`.

## 2. Hard Invariants
- **Ownership**: `ka_delphi`=strategy/board/templates/receipts ONLY. **Host**=launch/reuse/wait/cancel/limits. **Parent**=`ka_delphi` writes, board resolutions, decisions. **Workers**=write UTF-8 reports to `file_path` (scratch:`scratch_path`); NEVER call Delphi tools or spawn teams.
- **Idempotency**: Omit unused fields; fresh `request_id` per new `open`/`prepare`/`verify`/`update`; reuse ONLY on retry (never redispatch running agent). Follow `next_call`/templates. `collect`!=resolution/certification.
- **`controller.md` labels**: `add_task`, `collect_reports`, `submit_report`, `/outputs`, `/workspace` are conceptual — use `ka_delphi`, host tools, and project paths.

## 3. `ka_delphi` Actions (`project`, `workflow:"ponder_forge"`, `action`)

|`action`|Required|Optional|Rules|
|---|---|---|---|
|`open`|`goal`,`request_id`|`effort`,`input_path`|Omit `run_id`. JSON: `profile`/`constraints`/`budget`.|
|`status`|`run_id`|`task_id`,`limit`(1..50),`input_path`|Omit `request_id`.|
|`plan`|`run_id`,`input_path`|—|**Omit `request_id`**. JSON: `{"tasks":[...]}`.|
|`prepare`|`run_id`,`input_path`,`request_id`|—|1–20 tasks; 1/`agent`/batch; `<attach agent="NAME"/>`.|
|`record`|`run_id`,`task_id`,`status`|`host_agent_id`|`started` **needs** `host_agent_id`; `cancelled` **forbids** it. Omit `request_id`.|
|`collect`|`run_id`+(`receipt_paths` OR `task_id`+`file_path`)|`input_path`,`status`,`request_id`|`receipt_paths` **excludes** `task_id`/`file_path`/`input_path`/`status`.|
|`verify`|`run_id`,`input_path`,`request_id`|—|`final`:`draft_path`; `local`:`conflict`+`report_ids`(>=2 assignments).|
|`finish`|`run_id`,`file_path`|`status`,`input_path`|`completed` **forbids** `input_path` & needs no `open`/`in_progress` board items; `partial` **needs** `{"reason":"..."}`.|
|`update`|`run_id`,`input_path`,`request_id`|—|Coordination ops ONLY (Sec 5).|

## 4. Execution Flow (`[DELPHI]`=`ka_delphi`)
1. **Open**: `[DELPHI]` `open`(`effort`, new `request_id`). `[FILE]` Read `instruction_path`(`controller.md`) once.
2. **Plan**: `[DECIDE]` Decompose (don't solve). `[FILE]` Edit `plan` template (`open`|`in_progress`|`resolved`|`cancelled`). `[DELPHI]` `plan` (**omit `request_id`**).
3. **Loop** *(while any board item `open`/`in_progress`)*:
   - `[FILE]` Edit `prepare` template→`[DELPHI]` `prepare` (new `request_id`).
   - `[HOST]` Launch/reuse by `agent` role w/ full `instructions`,`file_path`,`scratch_path`.
   - `[DELPHI]` **After confirmed launch**, `record`(`started`,`host_agent_id`).
   - `[HOST]` Wait via host. Cancel→`record(cancelled)`. Write fail→`[FILE]` save reply to `file_path`.
   - `[DELPHI]` `collect`(`receipt_paths`).
   - `[DECIDE]` Gap→reuse `agent`; conflict→`verify(local)`; `max` weak claim→axes/disproof; settled/dead→`plan`(`resolved`/`cancelled`+`notes`); budget stop→Step 5 (`partial`).
4. **Verify** *(until `CONFIRMED`)*: `[FILE]` Verbatim-merge `<DRAFT_PATH>`→`verify(final, draft_path)`→Step 3. Revise or loop if flawed.
5. **Close**: `[HOST]` Stop unneeded agents & record cancellations. `[DELPHI]` `finish`(`completed`, omit `input_path`; or `partial`+`{"reason":"..."}`).

## 5. Extensions
- **Coordination**: Default to Steps 1–5; load [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for `batch_prepare`/`followup`/`record_delivery`/`message`/`record_message`/`recover_delivery`/incremental `status` (reviews/verifiers forbid peer exchange).
- **CLI fallback**: [HOSTS.md](../../delphi/HOSTS.md).
