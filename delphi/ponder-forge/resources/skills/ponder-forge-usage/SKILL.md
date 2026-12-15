---
name: ponder-forge-usage
description: Run FrontierAgent high/max strategies via the Ponder-Forge CLI with native host agents and durable SQLite/report state.
---

# Ponder-Forge CLI Usage

Use for complex research, coding, design, analysis, or math problems via CLI (for Pi native calls, use `/skill:delphi-ponder-forge` + `ka_delphi`). Read [HOSTS.md](../../../../HOSTS.md) first.

Below, `ponder` abbreviates the common CLI (for a source checkout, resolve it from this skill's actual location):
```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge
```

## 1. Strategy Levels & When to Choose

Choose `ponder_forge` over `idea_spark` (ideation/review only) and `gestalt_work` (peer cooperative building) when solving **one complex problem** requiring decomposition, independent workers, conflict arbitration, and independent final verification.

| `--team-effort` | Choose When | Workflow Obligations |
| --- | --- | --- |
| **`max`** *(default)* | High-stakes, ambiguous, proof-heavy, or contentious problems where false confidence is costly and claims need disproof and re-derivation. | Base `high` workflow **plus** all 5 upstream obligations: (1) 2–3 independent axes per nontrivial sub-question; (2) reinvest in weak, unresolved, or disconfirming evidence; (3) >=2 independent agents corroborate load-bearing facts + `local_verifier` on conflict; (4) dedicated disproof wave; (5) `final_verifier` re-derivation with different queries checking every atom before repair and re-verification. |
| **`high`** | Tighter token/time budget or a problem that decomposes cleanly into lower-controversy sub-tasks where one independent `final_verifier` pass suffices. | Base 6-step FrontierAgent workflow — understand/decompose, assign complementary roles, review reports & fill gaps, verbatim-merge atoms, independent `final_verifier`, revise and submit. |

- `team_effort` does NOT change the model's own reasoning effort; profiles are context labels ONLY, never fixed team rosters.

## 2. Step-by-Step CLI Flow

- **STEP 1 — Start run** *(default `max`; batch limit defaults to 20, override via `--budget '{"delegate_batch_size":10}'`)*
  ```sh
  ponder start --goal "Your complex question"
  # Or for high effort:
  ponder start --goal "Your complex question" --team-effort high
  ```

- **STEP 2 — Read coordinator policy once** *(keep in coordinator; use `ponder status --run-id R` for short updates)*
  ```sh
  ponder plan --run-id R
  ```

- **STEP 3 — Submit / update question-driven Task Board**
  - `[FILE]` Write `board.json` (`resolution`: `open` | `in_progress` | `resolved` | `cancelled`; update existing items by returned `id`; `owners` appends unless `"replace_owners": true`; record cancellation reasons in `notes`):
    ```json
    {
      "tasks": [
        {"description": "Question to resolve", "owners": [], "resolution": "open"}
      ]
    }
    ```
  - `[CLI]` Run:
    ```sh
    ponder plan --run-id R --file board.json
    ```

- **STEP 4 — Prepare scoped assignments** *(1–20 tasks; 1 task per `agent` name per batch; `<attach agent="method_a"/>` in `prompt` embeds that agent's latest report from this run — missing agent is an error)*
  - `[FILE]` Write `assignments.json`:
    ```json
    {
      "tasks": [
        {
          "agent": "method_a",
          "system_prompt": "Independent literature researcher",
          "prompt": "Specific work",
          "task_ids": ["board-id"]
        }
      ]
    }
    ```
  - `[CLI]` Run:
    ```sh
    ponder delegations --run-id R --file assignments.json
    ```
  - *(Running `ponder delegations --run-id R` without `--file` lists queued tasks. Never redispatch a task already running on the host.)*

- **STEP 5 — Launch on native host & record confirmed start**
  - `[HOST]` Pass each assignment's `system_prompt` and `prompt` together to the host's native agent tool (`system_prompt` is role text, NOT a host API system-message override). Reuse the existing host agent for serial follow-ups. Workers return full final text and NEVER spawn teams or edit Ponder state.
  - `[CLI]` Record launch **only after** confirmed start:
    ```sh
    ponder delegations --run-id R --started TASK_ID --host-agent-id HOST_ID
    ```

- **STEP 6 — Wait on native host & submit complete report**
  - `[HOST]` Wait/collect via native host tools.
  - `[FILE]` Write `report.json` (preserve all citations, numbers, caveats, and negative results; optional `status`: `finished` *(default)* | `partial` | `failed` | `cancelled`; optional `confidence`: `0..1`):
    ```json
    {"run_id": "R", "task_id": "TASK_ID", "content": "Full returned report"}
    ```
  - `[CLI]` Submit and inspect:
    ```sh
    ponder submit-report --file report.json
    ponder status --run-id R --reports
    ```
  - *(Submitting a report does NOT automatically resolve its board question.)*

- **STEP 7 — Arbitrate conflicts (when >=2 independent reports disagree)**
  - `[FILE]` Write `conflict.json` (`report_ids` must come from >=2 distinct assignments):
    ```json
    {"conflict": "Specific disagreement", "report_ids": ["report-a", "report-b"]}
    ```
  - `[CLI]` Prepare local verifier, then execute through Steps 5–6:
    ```sh
    ponder verify --run-id R --mode local --file conflict.json
    ```

- **STEP 8 — Independent Final Verification**
  - `[FILE]` Write the **complete** proposed answer to `draft.md`.
  - `[CLI]` Prepare final verifier, execute through Steps 5–6, and repair/re-verify any flaws per policy:
    ```sh
    ponder verify --run-id R --mode final --file draft.md
    ```

- **STEP 9 — Cancel unneeded host agents, check gate, and finalize**
  - `[HOST]` Stop unneeded native work first, then record confirmed cancellations:
    ```sh
    ponder delegations --run-id R --cancelled TASK_ID
    ```
  - `[CLI]` Check unresolved board questions (`gate` does NOT certify scientific validity) and finalize:
    ```sh
    ponder gate --run-id R
    ponder finalize --run-id R --file draft.md
    # Or on observed interruption / budget exhaustion (retains unresolved questions in final.md):
    ponder finalize --run-id R --file draft.md --partial --reason "Observed reason"
    ```

## 3. Lifecycle & Persistence Rules

- `reconcile` is diagnostic ONLY — never infers dead processes from age or auto-retries.
- Completed/partial runs are closed to new work; repeating `finalize` returns the saved result idempotently. Start a new run for follow-up work.
- Final outputs: `final.md`, `task_board.json`, `reports.json`. No claim/evidence JSON schema, content hashes, or claim certificates are required.
