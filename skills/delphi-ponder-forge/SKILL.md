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

## 3. Entry & Execution Paths (`project`, `workflow: "ponder_forge"`)
- **Open / Status**:
  - `open`: req `goal`, `request_id`; opt `effort` (`max`|`high`), inline `input` (`<=256 KiB`) or `input_path` (`profile`, `constraints`, `budget`). Omit `run_id`. Returns `run_id`, `instruction_path`, `workflow_script_path`, `workflow_args`.
  - `status`: req `run_id`; opt `task_id`, `limit` (1..50), `input`/`input_path`. Omit `request_id`; returns `task_board`, `claims_summary`, `echo_summary`.
- **AGY top-level default (hands-off)**: after `open`, launch `run_workflow(ScriptPath=opened["workflow_script_path"], Args={**opened["workflow_args"], ...}, WaitMsBeforeAsync=0)` **strictly from top-level host conversation** (never from a swarm worker), then end turn. Main Agent passes fuzzy/tier choices in `Args`: `model_tiers`, `max_waves`, `max_verify_rounds`, `enable_stage2_check_report`. Workflow automates `plan`, waves, `collect`, `register_claims`, `local_verify`, `final_verifier`/Stage-2 `check_report`, gate routing (`presentation` vs `research`), and `finish` (`claim_map_verification`).
- **Pi / AGY manual mode**: after `open`, **MUST read** `instruction_path` (`controller.md`) and [manual-flow.md](references/manual-flow.md) **in parallel** before calling `plan`, `prepare`, `record`, `collect`, `verify`, `update`, or `finish`.

## 4. Refs & Extensions
- **Manual flow & full action table**: [manual-flow.md](references/manual-flow.md).
- **Coordination**: Load [COORDINATION.md](../../delphi/COORDINATION.md) ONLY for peer handoffs/messaging (verifiers forbid peer exchange).
- **CLI**: [HOSTS.md](../../delphi/HOSTS.md).
