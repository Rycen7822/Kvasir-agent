---
name: delphi-ponder-forge
description: Solve complex research, coding, design, analysis, or math problems with FrontierAgent high/max strategies, claim-trust gating, and independent verification via ka_delphi.
---

# Ponder-Forge (`workflow: "ponder_forge"`)

## 1. Routing & Effort Selection
- **Use** to solve ONE complex problem via decomposition, independent workers, conflict arbitration, and verification. *(Ideation→`delphi-idea-spark`; peer builds→`delphi-gestalt-work`.)*
- **Choose `effort` (`open`)**:
  - `max` *(default)*: High-stakes/ambiguous/proof-heavy problems → 6-step strategy + 5 skeptic rules (2–3 axes/sub-question, >=2 corroboration + `local_verifier`, disproof wave, `final_verifier` + optional Stage-2 `check_report`).
  - `high`: Tighter budget or cleaner decomposition → 6-step base workflow + single independent `final_verifier`.

## 2. Hard Invariants
- **Ownership**: `ka_delphi`=strategy/board/claim-trust/templates/receipts ONLY. **Host**=launch/reuse/wait/cancel. **Parent**=`ka_delphi` writes, board resolutions, decisions. **Workers**=write UTF-8 reports to `file_path` (`scratch_path`); NEVER call Delphi tools or spawn teams.
- **Claim trust, firewall & anti-echo**: `current_trust` is **service-derived**; `record` revocations cascade `stale_dependency` & inherit by `support_body_hash`; `application`/`draft` keep valid claims; `empirical` cannot certify `analytical`. Verifiers obey **Information Firewall** (frozen manifests only; never `.work/delphi/`). `repair_kind=research` blocks `pass`/`completed` until new research (or `check_report` overturns); `inconclusive` (`repair_kind=none`) is valid. Follow-up `prepare` injects **`Already-Held Sources Manifest`** (delta-only); count corroboration by **distinct primary origins**, check `echo_summary`, & spotlight lone-origin evidence.
- **Idempotency**: Omit unused fields; fresh `request_id` per new `open`/`prepare`/`verify`/`update` (reuse on retry). `collect`!=resolution. `controller.md` labels (`add_task`, `/outputs`) are conceptual — use `ka_delphi` & project paths.

## 3. `ka_delphi` Actions (`project`, `workflow:"ponder_forge"`, `action`; inline `input` alt to `input_path`)

|`action`|Required|Optional|Rules|
|---|---|---|---|
|`open`|`goal`,`request_id`|`effort`,`input`/`input_path`|Omit `run_id`. JSON: `profile`/`constraints`/`budget`.|
|`status`|`run_id`|`task_id`,`limit`(1..50),payload|Omit `request_id`; includes `claims_summary` & `echo_summary`.|
|`plan`|`run_id`,payload|—|**Omit `request_id`**. JSON: `{"tasks":[...]}`.|
|`prepare`|`run_id`,payload,`request_id`|—|1–20 tasks; 1/`agent`/batch; `<attach>` + held-sources manifest → `frozen-manifest.json`.|
|`record`|`run_id`,`task_id`,`status`|`host_agent_id`|`started` needs `host_agent_id`; `cancelled` forbids it. Omit `request_id`.|
|`collect`|`run_id`+(`receipt_paths` OR `task_id`+`file_path`)|payload,`status`,`request_id`|Opt `evidence_kind`/`outcome`/`origins`; verifier reports add `parsed_verdict_suggestion`.|
|`verify`|`run_id`,payload,`request_id`|—|`final`:`draft_path`; `local`:`conflict`+`report_ids`(>=2, anti-echo); `check_report`:`draft_path`+`first_report_id`.|
|`update`|`run_id`,payload,`request_id`|—|`op`: `register_claims` *(opt `evidence_origins`/`supporting_report_ids`)* \| `record_verdict` \| `challenge_claim` \| `resolve_challenge`.|
|`finish`|`run_id`,`file_path`|`status`,payload|Writes `final.md`+`claim-map.json` *(+`claim_map_verification`)*. `completed` checks gates; `partial` needs `reason`.|

## 4. Execution Flow (`[DELPHI]`=`ka_delphi`)
1. **Open**: `open`(`effort`, new `request_id`). Read `instruction_path` (`controller.md`) once.
2. **Plan**: Decompose → edit `plan` template → `plan` (omit `request_id`).
3. **Loop** *(while board has `open`/`in_progress`)*: `prepare`→launch/reuse by `agent`→`record(started)`→wait→`collect`→opt `update(register_claims|challenge_claim)`→resolve/cancel settled items.
4. **Verify**: Merge `<DRAFT_PATH>`→`verify(final)`→run→`collect`→`update(record_verdict)` (opt `check_report` on `max`). `repair_kind=research`→new worker research (never prose-patch); `presentation`→fix & re-verify.
5. **Close**: Stop unneeded agents→`finish`(`completed` or `partial`+`reason`); emits `claim-map.json` (rejects bare `"passed"`).

## 5. Extensions
- **Coordination**: Load [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for peer handoffs/messaging (verifiers forbid peer exchange).
- **CLI**: [HOSTS.md](../../delphi/HOSTS.md).
