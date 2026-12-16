# Idea-Spark

Shared SQLite ledger, typed artifacts, checkpoints, advisory Stage-1 bloat telemetry, and complete-file handovers for research ideation and review via `ka_delphi`. Native host tools execute assignments; the parent owns scientific decisions. See [../HOSTS.md](../HOSTS.md).

## 1. Workflow Modes & Selection Rules

`workflow_mode` is fixed when a room is opened (switching modes requires opening a new room and passing prior files as inputs). **Do NOT rely on the API default (`open_discussion`) when the user is asking for new ideas or a proposal.**

| Mode | Choose When (Input & Goal) | Do NOT Choose When | Deliverable |
| --- | --- | --- | --- |
| `open_discussion` *(API default if omitted)* | You **already have ONE concrete idea or draft proposal** and want independent red-team review (`PriorArtBreaker`, `FeasibilityBreaker`, `SkepticalAC`, `ExperimentPlanner`), non-bloating rebuttal, re-review, and a formal terminal verdict (`accepted` / `rejected` / `needs_more_evidence`). | You only have a research problem/topic and need to invent new directions or build a method from scratch. | Audited review/rebuttal ledger + parent-recorded `GateDecision`. |
| `breadth_exploration` | You have a **research problem or open design space** (no committed single route yet) and want **concise math-free orthogonal `IdeaCard`s** via low-anchoring dual-track ideation (Track A subtractive lineage + Track B blind/cross-domain leap), neutralized screening + swap-consistent pairwise bottom-50% discard, and 3-tier triage before committing. | You already committed to one mechanism and want one complete paper-ready method proposal; or you want code/experiments executed. | Slim mechanism-clustered `IdeaPortfolio` (`Tier 1` selected / `Tier 2` uncertain / `Tier 3` eliminated + `Distilled Lessons`) + concise Stage-1 `IdeaCard` files (NO code/experiments). |
| `deep_exploration` | You have a **problem axis** (or **one locked Stage-1 `IdeaCard`** from `breadth_exploration`) and want to **drill deep into ONE sourced mechanism `C<n>`** (`GapFinder` age-banded lineage → `Innovator` → `Reviewer`/audit → fixed-mechanism `ProposalWriter` → 4-pillar `ProposalAuditor`) into a concrete, self-contained proposal. | You want to survey/compare multiple competing directions first (use `breadth_exploration`), or merely review/gate an already-written idea (use `open_discussion`). | One audited fixed-mechanism `ResearchProposal` (NO code/experiments). |

**Decision order & chaining**:
1. Existing concrete idea to stress-test / rebut / accept-or-reject → **`open_discussion`**.
2. Open problem needing multiple distinct directions to compare → **`breadth_exploration`**.
3. Problem axis (or one chosen direction) needing one deep, audited methodological proposal → **`deep_exploration`**.
4. **Ambiguous ideation request** (no existing idea given, unclear whether user wants breadth vs. one deep proposal): ask briefly before opening, or chain explicitly across rooms: **`breadth_exploration` → lock 1 `Tier 1` `IdeaCard` → new room in `deep_exploration` (or `open_discussion`)**.

## 1.5 Stage Decoupling, Anti-Bloat Discipline & Role-Stratified Reasoning

- **Stage-1 `IdeaCard` vs. Stage-2 `ResearchProposal`**:
  - Stage-1 `IdeaCard`s stay **concise and math-free** (Core 4 sections ≤ 450–500 words, 0 display equations, ONE core mechanism, Naive-Baseline 3-Branch Audit, 1-variable falsification MVE, `signature_terms[]` + cross-community `alias_terms[]`). `files collect` surfaces advisory `bloat_metrics` (`word_count`, `display_equation_count`, `warnings`) without hard-rejecting receipts.
  - Stage-2 `ResearchProposal` freezes the locked core mechanism and resource ceiling, uses equations/pseudocode ONLY where removing central ambiguity, tracks `Additions Relative to Original IdeaCard`, and bans additive math patches for `regime` edge cases (`impossibility` blocks; `parameter` never blocks; broken core mechanisms regenerate fresh via `structural_requirement`).
- **Role-stratified reasoning tiers** *(do NOT run every role at one reasoning level)*:
  - `Reader` / `PortfolioWriter`: **`low`–`medium`**
  - Stage-1 ideation (`BreadthIdeator` / `Innovator`): **Track B `medium`** (high-entropy blind/cross-domain leap) + **Track A `high`** (subtractive lineage & Naive-Baseline audit)
  - `GapFinder` / `BreadthReviewer` / Stage-1 `Reviewer` / `r1` review: **`high`** *(lightweight breadth screening may use `medium`)*
  - Stage-2 deep-dive & terminal audits (`ProposalWriter`, `ProposalAuditor`, `ObjectionValidator`, `FeedbackAuditor`, `r3`/`r4` gates): **`xhigh`** *(degrade to `high` if unsupported by model/host)*

## 2. Native Usage & File Delivery Contract

1. Start via `/skill:delphi-idea-spark` (`ka_delphi`, `workflow: "idea_spark"`, `action: "open"`).
2. Read ONLY the returned `instruction_path` (selected mode policy) and the role references you actually assign.
3. Parent prepares durable `file_path` + `receipt_path`; workers write complete UTF-8 Markdown files (scratch notes in `.work`) and return the absolute path (or full body on write failure).
4. Parent collects `receipt_paths` ONLY after observed native completion. Identical prose from independent reviewers stays separate (no content-hash deduplication). Revisions allocate fresh paths/receipts. Delivery != scientific validity.

## 3. CLI Entrypoints & Local Ledger Handlers

```sh
# Prefix (always pass explicit --state-dir shared by parent and workers):
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark call idea_spark_room_create --json-file room.json
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark schema idea_spark_room_create

# Direct file delivery helpers:
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark files prepare \
  --room-id ROOM --agent-id reviewer-r1 --role PriorArtBreaker --round-id r1 --phase review --type PriorArtEvidence --title "Prior art review"
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark files collect /absolute/receipt-a.json /absolute/receipt-b.json
```

*(Use `--json-file` for multiline Markdown payloads; `--stdin` is also supported. Direct CLI defaults to `<cwd>/.kvasir/delphi`, overridable via `DELPHI_HOME`, `IDEA_SPARK_DB`, `IDEA_SPARK_EXPORT_DIR`. Hermes registration is retired.)*

| Local Ledger Handlers (`idea-spark call <OP>`) | Purpose |
| --- | --- |
| `idea_spark_room_create`, `idea_spark_room_join`, `idea_spark_room_status`, `idea_spark_room_export` | Room lifecycle, status, and Markdown export |
| `idea_spark_message_post`, `idea_spark_message_read`, `idea_spark_round_wait` | Messages and finite ledger arrival barriers |
| `idea_spark_artifact_create`, `idea_spark_artifact_read`, `idea_spark_artifact_link`, `idea_spark_artifact_status_update` | Typed artifacts, relations, and status updates |
| `idea_spark_gate_record`, `idea_spark_need_create`, `idea_spark_need_update` | Parent gate decisions and open needs |

## 4. Realtime Local Management Dashboard (Optional Monitor)

Start the local management dashboard explicitly:

```sh
DELPHI_HOME=/absolute/project/.kvasir/delphi python3 dashboard.py --host 127.0.0.1 --port 8765
```

- Open `http://127.0.0.1:8765/` or `/room/<room_id>`. Surface `room_url` ONLY after verifying reachability (`check_dashboard: true` / `dashboard_base_url` on room create).
- The sidebar selects rooms or subagents; EventSource/SSE updates preserve history position; the EN/中文 switch stores its preference in browser local storage; artifacts expand full files on demand.
- Status is read-only; room deletion is a separate explicit local operation guarded by `room_delete_enabled` + `confirm=<room_id>`. The dashboard NEVER launches agents or edits research contributions.

## 5. Development & Testing

Run `python3 -m pytest -q tests` from `delphi/idea-spark/`; root API tests cover unified `ka_delphi` dispatch. Keep temporary checks in root `.work/`.
