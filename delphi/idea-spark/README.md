# Idea-Spark

Shared SQLite ledger, typed artifacts, checkpoints, and complete-file handovers for research ideation and review via `ka_delphi`. Native host tools execute assignments; the parent owns scientific decisions. See [../HOSTS.md](../HOSTS.md).

## 1. Workflow Modes

| Mode | Purpose & Deliverable |
| --- | --- |
| `open_discussion` *(default)* | Independent review, rebuttal, re-review, and parent-recorded terminal gate for an existing idea |
| `deep_exploration` | Sourced mechanism candidate, focused review/revision loop, and one `ResearchProposal` (no experiments) |
| `breadth_exploration` | AIM-style `IdeaPortfolio` index + selected `IdeaCard` files (ideas only; NO implementation or experiments) |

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
