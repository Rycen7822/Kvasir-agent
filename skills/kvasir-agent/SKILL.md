---
name: kvasir-agent
description: Run research experiments and inspect project-local evidence with Kvasir-agent.
---

# Research Evidence (`kvasir-agent`)

## 1. Routing & Ownership
- **Use** these 3 tools when the next experiment/evidence step is clear. *(Sustained loop→`research-cycle`; multi-agent→`delphi-idea-spark`/`delphi-ponder-forge`/`delphi-gestalt-work`.)*
- **Host & project**: Pi owns reasoning, literature, edits, code, tests, Git, and coordination. Pass `project` as the absolute research dir (NEVER plugin install dir); `spec_path` resolves inside `project`.

## 2. Hard Invariants
- **Strict action args**: Supply `action` on `ka_experiment`/`ka_evidence` and **omit the other action's params** (`run` forbids `run_id`; `stop` forbids `spec_path`/`idempotency_key`). Tools return bounded summaries + paths.
- **Idempotency & run safety**: Use a stable `idempotency_key` per `RunSpec` — repeating returns saved snapshots even after separate docs change; rerun deliberately with a **new** key. Start receipt != completion; poll after work. On interruption, report uncertainty — NEVER auto-launch a replacement.
- **Epistemic boundaries**: Recorded != scientifically validated; missing stays unknown. Preserve uncertainty/negative findings via native edits; do NOT repeat checks or rerun successful runs just to clear labels.

## 3. Tools & Actions (`project` required on all)

|Tool|`action`|Required|Optional / Forbidden|Behavior|
|---|---|---|---|---|
|`ka_research_status`|—|`project`|Opt:`run_id`|Read saved project/run state without writes.|
|`ka_experiment`|`run`|`project`,`action`,`spec_path`,`idempotency_key`|**Forbids** `run_id`|Validate `RunSpec` and start managed run (same key reuses saved run).|
|`ka_experiment`|`stop`|`project`,`action`,`run_id`|**Forbids** `spec_path`,`idempotency_key`|Stop recorded run and preserve terminal facts.|
|`ka_evidence`|`check`|`project`,`action`,`spec_path`|—|Inspect via `CheckSpec` (`environment|run|claim|import|comparison|research|claim_map|leakage_audit`); `claim_map` verifies embedded SHA-256 receipts; `leakage_audit` checks `keep_hash_exact`-bound static/null controls.|
|`ka_evidence`|`import`|`project`,`action`,`spec_path`|—|Preserve external results marked `external_unverified`.|

## 4. Execution & Evidence Flow (`[FILE]`=native edit, `[TOOL]`=Kvasir tool, `[DECIDE]`=interpretation)
1. **Prepare Spec (`[FILE]`)**: Read [file contracts](../../docs/EVIDENCE_SPECS.md) and load ONLY the matching schema/example. Environment declares evaluator/dataset paths & metric; experiments reference a completed baseline with matching settings; no user hashes needed.
2. **Launch & Runtime (`[TOOL]`)**: Call `ka_experiment(action="run", spec_path, idempotency_key)`. Subprocess gets `KVASIR_RUN_DIR`, `KVASIR_RUN_ID`, `KVASIR_SEED`; wrapper logs, parses metric, and computes diagnostic `apparatus_digest` over declared `protected_files`.
   - **RunSpec v2 opt-ins**: `clean_overlay: {enabled, keep_files, base_ref?, static_audit?}` runs in a throwaway tree (`keep_hash_exact`, `clean_overlay_verified`, diff-scoped leakage scan); `result_origin: {kind:"replayed", source_run_id}` mounts upstream artifacts read-only at `KVASIR_REPLAY_SOURCE_DIR` (screening only); `null_control` stages train-only target shuffles at `KVASIR_NULL_CONTROL_TRAIN_CSV`.
   - **Batch runs**: [ka_batch_experiment.py](../../scripts/ka_batch_experiment.py) (`--project`, `--manifest`, opt `comparison_spec_path`) runs, polls, & checks multi-seed queues.
3. **Observe & Check (`[TOOL]`→`[DECIDE]`)**: Poll `ka_research_status` (or `ka_experiment(action="stop")`); run `ka_evidence(action="check"|"import")` as needed. Comparisons surface `promotion_diagnostics`, `apparatus_diagnostics`, opt `effort_diagnostics`, `censoring`, `validation_reuse_warning`, `cost_separation`, and opt `evaluation_mode: "paired_replay_screening"`; `claim_map`/`leakage_audit` verify receipt/overlay hashes. Keep labels separate:
   - `completed`: exit 0 (NOT byte integrity or scientific validity; metric issues don't rewrite exit).
   - `evidence_status=recorded`: metric & outputs saved (not scientific certification).
   - `derivation_status=partial`: downstream derivation incomplete.
   - `external_unverified`: imported artifact with unverified origin.

## 5. Extensions & Records
- Load [research records](../../docs/RESEARCH_RECORDS.md) ONLY when logging sources, ideas, candidates, or saved-version reviews. Use the project research index for history.
