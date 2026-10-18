# Idea-Spark

Idea-Spark is a Delphi workflow in the Kvasir-agent Pi plugin. It maintains typed artifacts, discussion rooms, messages, needs, decisions and file handovers in a shared SQLite ledger. Pi's installed native agent capability executes assignments; the parent interprets results. See the [host contract](../HOSTS.md).

## Modes

| Mode | Deliverable |
| --- | --- |
| `open_discussion` | Independent review, rebuttal, re-review and a recorded gate for an existing idea |
| `deep_exploration` | A sourced mechanism candidate, focused review/revision and a ResearchProposal |
| `breadth_exploration` | An AIM-inspired IdeaPortfolio and selected IdeaCards without implementation or experiments |

Start with `/skill:delphi-idea-spark`, then use `ka_delphi(workflow=idea_spark)`. Open returns instruction paths, input templates and the next call. Read only the selected mode/role references. Parent preparation allocates durable outputs and receipts; workers keep scratch notes and deliver complete files. The parent collects after actual native completion. A completed delivery does not establish scientific validity.

## CLI

Use the complete installed prefix, with an explicit project state directory:

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark call idea_spark_room_create --json-file room.json
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark schema idea_spark_room_create
```

JSON files carry substantive multiline payloads; `--stdin` is also supported. The component console script remains available for maintenance. Direct CLI defaults to `<cwd>/.kvasir/delphi`, and `DELPHI_HOME` selects another explicit root. Use `IDEA_SPARK_DB` and `IDEA_SPARK_EXPORT_DIR` for existing custom locations. Hermes registration and its tool-mode switch have been removed; old config keys do not expose model tools.

The following operation names remain local ledger handlers for CLI use; Pi exposes one aggregated `ka_delphi`:

| Operations | Purpose |
| --- | --- |
| `idea_spark_room_create`, `idea_spark_room_join`, `idea_spark_room_status`, `idea_spark_room_export` | Room state and export |
| `idea_spark_message_post`, `idea_spark_message_read`, `idea_spark_round_wait` | Messages and finite barriers |
| `idea_spark_artifact_create`, `idea_spark_artifact_read`, `idea_spark_artifact_link`, `idea_spark_artifact_status_update` | Typed artifacts and relations |
| `idea_spark_gate_record`, `idea_spark_need_create`, `idea_spark_need_update` | Parent decisions and unresolved needs |

## Realtime browser dashboard

The local management dashboard is started explicitly:

```sh
DELPHI_HOME=/absolute/project/.kvasir/delphi python3 dashboard.py --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/` or `/room/<room_id>`. After room creation, give the returned room_url only after verifying dashboard reachability; a configured URL alone does not prove a live server. Use dashboard_base_url for another port and check_dashboard=true for a reachability result.

The desktop layout fills the viewport. A sidebar selects rooms or subagents; the conversation pane displays messages and expandable artifacts. Body and auxiliary text use 16px, headings 18px. EventSource/SSE updates preserve the current history position. The EN/中文 switch stores its preference in browser local storage. Status is read-only; deletion is a separate explicit local room operation guarded by room_delete_enabled and confirm=<room_id>. The dashboard does not launch agents or edit research contributions.

## Engine development

The Python modules implement ledger/export, workflow state, file collection and the dashboard. Resources hold on-demand role/mode policies. Run `python3 -m pytest -q tests` from this component directory. Root API tests cover unified Delphi dispatch. Temporary investigation/install checks belong in the root `.work/`.

## Native worker file delivery


The default worker contract uses durable files and parent collection. Prepare one output per assignment with the selected absolute shared CLI prefix:

```sh
python3 /absolute/Kvasir-agent/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark files prepare --room-id ROOM --agent-id reviewer-r1 --role PriorArtBreaker --round-id r1 --phase review --type PriorArtEvidence --title "Prior art review"
```

Give the worker the returned `file_path` and a separate `.work` scratch directory. It writes the complete Markdown report and returns the absolute path. If writing fails it returns the complete substantive reply, which the parent saves to the prepared file. Wait for native completion, then register one or more receipts:

```sh
python3 /absolute/Kvasir-agent/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark files collect /absolute/receipt-a.json /absolute/receipt-b.json
```

The collector saves each artifact reference independently, binds the receipt to the selected database and retries by artifact ID. Identical bodies from different reviewers are separate contributions. `idea_spark_artifact_read`, room exports and the dashboard expose absolute file paths; the dashboard expands the complete file on demand. Keep delivered files available and allocate a new receipt/path for revisions. The parent records links, needs and final gates; file delivery does not approve research conclusions. No hooks or additional model tools are required.
