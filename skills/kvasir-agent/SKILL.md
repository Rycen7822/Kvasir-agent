---
name: kvasir-agent
description: Run research experiments and inspect project-local evidence with Kvasir-agent.
---

# Research Evidence (`kvasir-agent`)

## 1. Routing & Ownership
- **Use** these three research tools when the task needs managed experiments or recorded evidence.
- **Native host**: Pi handles research reasoning, literature searches, document editing, code, tests, Git, and task coordination natively.
- **Project scope**: Pass `project` as the absolute research project directory (NEVER a plugin installation directory). `spec_path` resolves within `project`.

## 2. Hard Invariants
- **Strict action args**: Always supply `action` on `ka_experiment` and `ka_evidence`, and **omit parameters belonging to the other action** (`run` forbids `run_id`; `stop` forbids `spec_path`/`idempotency_key`). Tools return bounded summaries and file paths — read only referenced detail relevant to the task.
- **Idempotency & run safety**: Use a stable `idempotency_key` for the same `RunSpec` — repeating it returns the saved run and original snapshots even after separate input documents are edited. Deliberately running again requires a **new** key. A start receipt does NOT prove completion; poll status after useful work or at a reasonable interval. If a wrapper is interrupted, report that uncertainty — NEVER auto-launch a replacement.
- **Epistemic boundaries**: A recorded result is NOT a scientifically validated conclusion; missing evidence stays unknown. Preserve uncertainty and negative findings via native file editing; do NOT repeat checks or rerun successful experiments just to clear labels.

## 3. Tools & Actions (`project` required on all)

| Tool | `action` | Required | Optional / Forbidden | Behavior |
| --- | --- | --- | --- | --- |
| `ka_research_status` | — | `project` | Opt: `run_id` | Read saved project or run state without filesystem changes. |
| `ka_experiment` | `run` | `project`, `action`, `spec_path`, `idempotency_key` | **Forbids** `run_id` | Validate `RunSpec` and start authorized managed run (matching key reuses saved run). |
| `ka_experiment` | `stop` | `project`, `action`, `run_id` | **Forbids** `spec_path`, `idempotency_key` | Stop recorded run and preserve terminal facts. |
| `ka_evidence` | `check` | `project`, `action`, `spec_path` | — | Inspect evidence via `CheckSpec` and save a report (returns report even when evidence is insufficient; claim checks resolve saved metrics & declared seeds). |
| `ka_evidence` | `import` | `project`, `action`, `spec_path` | — | Preserve external results from import manifest marked `external_unverified`. |

## 4. Execution & Evidence Flow (`[FILE]`=native edit, `[TOOL]`=Kvasir tool, `[DECIDE]`=interpretation)
1. **Prepare Spec (`[FILE]`)**: Read [file contracts](../../docs/EVIDENCE_SPECS.md) and load ONLY the matching example/schema. Write JSON specs via ordinary file tools. Environment records declare evaluator/dataset paths and the metric; experiments reference a completed baseline with available metrics and matching declared settings; ordinary records need no hashes.
2. **Launch & Runtime Contract (`[TOOL]`)**: Call `ka_experiment(action="run", spec_path, idempotency_key)`. The subprocess receives `KVASIR_RUN_DIR`, `KVASIR_RUN_ID`, and `KVASIR_SEED` — store declared outputs under `KVASIR_RUN_DIR`. The wrapper writes logs, parses the metric, and records completion after the calling Pi request ends (it does not repeatedly hash inputs or outputs).
3. **Observe & Check (`[TOOL]` → `[DECIDE]`)**: Poll `ka_research_status` (or cancel via `ka_experiment(action="stop")`); run `ka_evidence(action="check"|"import")` as needed. Keep status labels strictly separate:
   - `completed`: process exit succeeded (does NOT prove unchanged bytes or scientific validity; metric issues do not rewrite successful process exit).
   - `evidence_status=recorded`: metric and outputs were recorded (not scientific certification).
   - `derivation_status=partial`: downstream result recording is incomplete.
   - `external_unverified`: imported external artifact with unverified origin.

## 5. Extensions & Records
- Load [research records and templates](../../docs/RESEARCH_RECORDS.md) ONLY when recording sources, ideas, candidates, or a saved-version review. Use the project research index to locate existing material and history; detailed file contracts remain on disk.
