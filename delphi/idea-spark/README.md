# Idea-Spark

Idea-Spark provides typed artifact debate rooms through a shared SQLite ledger: ML research idea review, deterministic Markdown exports, gate records, open needs, and an optional localhost dashboard. Native agents execute the discussion. Codex uses the [Delphi CLI and host contract](../HOSTS.md); existing Hermes plugin registration and `delegate_task` remain supported.

This repository now maintains one implementation directly at the project root. There are no version-split subdirectories: default operation is CLI-first, and direct Hermes tools are available only through explicit tool-mode.

## What Idea-Spark is

Idea-Spark is a storage/export plugin named `idea-spark`. Its Python package and optional Hermes toolset are `idea_spark`. It records rooms, participants, messages, typed artifacts, artifact links, gate records, open needs, and deterministic Markdown exports.

The coordination model uses a shared ledger. A parent creates a room, seeds initial artifacts, launches native agents, collects complete files, records the selected mode's outcome and exports a report from ledger state. Open discussion closes through a gate; deep exploration delivers a proposal; breadth exploration delivers a portfolio of ideas.

## What it is not

Idea-Spark is not a chat transcript summarizer, scheduler, ranking engine, vector database, or autonomous web/file/terminal executor. The plugin handlers operate on the SQLite ledger, plugin config, and Markdown export payloads. Role agents receive external toolsets through parent-controlled `delegate_task` calls, not through this plugin.

The optional realtime dashboard is a local management viewer over the same ledger. It is started explicitly from the CLI/Python module and is not launched by Hermes tool handlers.

## Project layout

```text
idea-spark/
├── README.md
├── pyproject.toml
├── config.default.json
├── __init__.py                 # Hermes plugin entry point
├── plugin.yaml                 # Hermes plugin manifest
├── cli.py / tools.py / store.py
├── resources/                  # bundled skill and references
├── migrations/                 # SQLite schema migrations
├── tests/                      # pytest suite
└── examples/                   # prompt/templates/sample export fixtures
```

No generated caches, local experiment dumps, or version snapshots belong in the tracked project tree.

## Default CLI-first mode

When the plugin loads with no extra config, it registers only:

- the bundled skill `idea-spark:idea-spark-usage`;
- the plugin CLI command `hermes idea-spark`.

It does **not** register the 14 `idea_spark_*` tools by default. This keeps ordinary Hermes sessions cheaper and avoids adding the Idea-Spark tool schemas to every context.

Default CLI operations dispatch the same ledger handlers that tool-mode uses. In a copy-installed Hermes plugin deployment, use the plugin subcommand:

```bash
hermes idea-spark config show
hermes idea-spark call idea_spark_room_create --json-file /tmp/room.json
hermes idea-spark call idea_spark_artifact_create --json-file /tmp/artifact.json
hermes idea-spark call idea_spark_room_export --json-file /tmp/export.json
```

Use JSON files for substantive payloads. Room artifacts often contain multiline Markdown, tables, and quotes, so `--json-file` is safer than shell-escaping long inline arguments. `--stdin` is available when another process writes one JSON object to standard input.

When the package is installed from this source tree as a Python project, the standalone console script `idea-spark` exposes the same subcommands; Hermes plugin installs should rely on `hermes idea-spark ...`.

## Explicit tool-mode

Tool-mode is still supported for narrow high-throughput child agents, but it must be explicitly enabled with the profile-scoped plugin config file:

```text
$HERMES_HOME/idea-spark/config.json
```

Enable it with the CLI:

```bash
hermes idea-spark config set-tools true
```

Equivalent file content:

```json
{
  "tools": {
    "enabled": true
  }
}
```

After changing tool-mode, start a fresh Hermes process or session reset before expecting tool registration changes. Existing sessions do not gain or lose tools mid-context. `platform_toolsets` entries alone are not enough: the plugin must also see `tools.enabled=true` in its own config before it calls `ctx.register_tool(...)`.

Disable explicit tool-mode again with:

```bash
hermes idea-spark config set-tools false
```

## Tool list

These are the only public operation names. In default CLI-first mode they are used as `hermes idea-spark call <operation> --json-file payload.json`; in explicit tool-mode they can appear as Hermes tools under the `idea_spark` toolset.

- `idea_spark_room_create`
- `idea_spark_room_join`
- `idea_spark_room_status`
- `idea_spark_message_post`
- `idea_spark_message_read`
- `idea_spark_round_wait`
- `idea_spark_artifact_create`
- `idea_spark_artifact_read`
- `idea_spark_artifact_link`
- `idea_spark_artifact_status_update`
- `idea_spark_gate_record`
- `idea_spark_need_create`
- `idea_spark_need_update`
- `idea_spark_room_export`

Only these public tool/operation names are supported.

## Data model

Core entities:

- Rooms hold the review topic, protocol metadata, and expected agents.
- Participants record child agent presence.
- Messages store concise round/phase transcript entries and linked artifact IDs.
- Artifacts store IdeaCards, IdeaPortfolio direction maps and indexes, proposals, typed scientific claims, objections, rebuttals, risks, experiment plans, gate decisions, and schema transitions.
- Artifact links store provenance and lifecycle relations such as `supports`, `rebuts`, `supersedes`, and `decomposes`.
- Gates store explicit accept/reject/supersede/retract/needs-more-evidence decisions.
- Open needs store unresolved evidence requests with pressure scores. In `idea_spark_room_status`, `counts.open_needs` means unresolved needs (`open` + `claimed`) and `counts.total_needs` means all need rows.

Open discussion records its final gate through `idea_spark_gate_record`. Deep and breadth exploration finish through the workflow checkpoint with their collected files; completion does not establish scientific acceptance or experimental success.

## Install

From this source tree:

```bash
cd /path/to/idea-spark
mkdir -p "$HERMES_HOME/plugins/idea_spark"
rsync -a --exclude tests --exclude examples --exclude .git --exclude .pytest_cache ./ "$HERMES_HOME/plugins/idea_spark/"
hermes plugins enable idea-spark
```

This is a copy install: later edits in the source tree do not affect the active Hermes plugin until the install command is run again.

Default storage path:

```text
$HERMES_HOME/idea-spark/idea_spark.sqlite3
```

Default config path:

```text
$HERMES_HOME/idea-spark/config.json
```

Environment overrides:

```text
IDEA_SPARK_DB=/absolute/path/to/idea_spark.sqlite3
IDEA_SPARK_EXPORT_DIR=/absolute/path/for/future/file_exports
```

## Enable and restart

Enable the plugin:

```bash
hermes plugins enable idea-spark
```

After enabling, start a fresh Hermes process or session reset before expecting the bundled skill/CLI to appear in that session. Existing sessions do not gain newly enabled plugin surfaces mid-context.

The plugin registers a bundled usage skill. In a fresh session, load it explicitly when you need the protocol:

```python
skill_view(name="idea-spark:idea-spark-usage")
```

Plugin-bundled skills are qualified-only and may not appear in the flat skills list.

## CLI quick smoke test

Create payload files and call the CLI from `/path/to/idea-spark`:

```bash
cat > /tmp/is_room.json <<'JSON'
{"room_id":"smoke-room","title":"Smoke room","topic":"CLI-first Idea-Spark smoke","created_by":"parent"}
JSON
hermes idea-spark call idea_spark_room_create --json-file /tmp/is_room.json
# Copy the returned room_url to the user only after the dashboard is started/verified; pass dashboard_base_url and check_dashboard=true when you want dashboard_reachable/dashboard_warning in the CLI response.

cat > /tmp/is_artifact.json <<'JSON'
{"room_id":"smoke-room","type":"ResearchGoal","title":"Smoke goal","content":"Prove CLI dispatch works.","created_by":"parent"}
JSON
hermes idea-spark call idea_spark_artifact_create --json-file /tmp/is_artifact.json

cat > /tmp/is_export.json <<'JSON'
{"room_id":"smoke-room","format":"markdown"}
JSON
hermes idea-spark call idea_spark_room_export --json-file /tmp/is_export.json
```

The export must return Markdown with the fixed report sections.

## Realtime browser dashboard

Start the local management dashboard from this source tree:

```bash
cd /path/to/idea-spark
python3 dashboard.py --host 127.0.0.1 --port 8765
```

Open:

```text
http://127.0.0.1:8765/
```

A room-specific URL is:

```text
http://127.0.0.1:8765/room/<room_id>
```

Operational rule: every successful `idea_spark_room_create` response includes `room_url`, and the parent should give that concrete link to the user only after starting or verifying the dashboard server. If the dashboard is running on another port, pass `dashboard_base_url` so `room_url` points at the actual live room; pass `check_dashboard=true` to get `dashboard_checked`, `dashboard_reachable`, and either `dashboard_snapshot_url` or `dashboard_warning`. Do not imply that an unverified URL is openable.

The dashboard fills the desktop browser viewport with a dark chat layout, a bounded-width sidebar and a flexible conversation pane: select a room in the left sidebar for the combined room timeline, or select an agent for its recorded messages and artifacts. Search rooms and agents in the sidebar, and search the active conversation at the bottom. Interface text, supporting labels and message text use 16px, with 18px conversation headings and larger controls. Artifact details and room summaries expand on demand. The latest view follows incoming records; reading an earlier page keeps the current position. The dashboard reads the same SQLite ledger as the CLI and optional Hermes tools. It shows rooms, joined subagents, missing expected agents, messages, artifacts, gate records, and open needs. Room pages use `EventSource` / SSE for near-real-time updates and fall back to browser polling if SSE is unavailable. The top-right `EN` / `中文` switch changes the dashboard UI language in-place and stores the preference in browser local storage; room titles and agent-authored content are left unchanged. Status views are read-only; local room deletion is available only through the explicit room management path guarded by `room_delete_enabled` and a `confirm=<room_id>` query.

Dashboard safety boundary:

- Localhost bind by default: `127.0.0.1`.
- The dashboard does not edit messages, artifacts, gates, open needs, or participant rows directly.
- GET/HEAD/OPTIONS are available for monitoring; DELETE is limited to `/api/rooms/<room_id>?confirm=<room_id>` for local room cleanup.
- No npm build, external web service, authentication layer, or remote hosting is included in this MVP.

Use `IDEA_SPARK_DB=/absolute/path/to/idea_spark.sqlite3` or `--db /absolute/path/to/idea_spark.sqlite3` when monitoring a non-default ledger.

## Parent protocol

Use `$kvasir-agent:delphi-idea-spark` and specify open discussion, deep exploration or breadth exploration. Select the mode before loading role instructions. Codex/Pi use `ka_delphi` or the absolute common CLI from [HOSTS.md](../HOSTS.md); Hermes can use its registered CLI.

| Workflow mode | Purpose | Process |
| --- | --- | --- |
| `open_discussion` (default, including legacy rooms) | Discuss and assess an existing idea | `r0/seed` → `r1/review` → `r2/rebuttal` → `r3/re-review` → `r4/gate` → `final/handoff` |
| `deep_exploration` | Develop a methodological research proposal | One challenge axis → gap → mechanism candidate → review → revision/pivot → proposal |
| `breadth_exploration` | Produce several distinct ideas using AIM-inspired direction management | Generate → organize by mechanism → review/rank → refine/combine/explore → IdeaPortfolio + IdeaCards |

1. Create a room with the chosen workflow_mode. Include dashboard_base_url / check_dashboard=true when presenting a live dashboard link.
2. Seed research inputs and load only the chosen workflow and current role. Use the host's native agents; Hermes CLI-first workers use `toolsets=["terminal", "file", "skills"]`. Notes and temporary payloads belong in .work.
3. Prepare a delivery per assignment, save its receipt in the parent checkpoint, then launch. After native completion collect the files and read their full content. Recover a failed write from the full reply before repeating research.
4. Save phase, active candidate, next action, pending receipts and actual budget through workflow checkpoint. Resume from idea_spark_room_status and those files; read instructions when needed.
5. Open discussion continues its review/rebuttal/re-review/gate contract. A message-only gate is not final; the parent records `idea_spark_gate_record(close_room=true)` and confirms has_terminal_gate=true.
6. Deep exploration uses GapFinder, Innovator, Reviewer, Reader and ProposalWriter. The parent dispatches Reader work. Each revision gets a fresh candidate/file; reviewers recommend survive/revise/reject, and the parent decides the next action.
7. A deep proposal closes with status=completed and its registered ResearchProposal file; budget exhaustion or no viable direction closes with status=stopped, a reason and available stage files. Unverified hypotheses remain explicit. Confirm is_terminal=true; no acceptance gate is required.
8. Breadth exploration produces ideas only. The parent groups candidates, provisionally ranks directions and ideas, and allocates finite follow-up work; no implementation or experiments are required. Complete with a registered IdeaPortfolio file and selected_candidate_artifact_ids pointing to nonempty IdeaCard files, or stop with a reason. Keep the pool map and comparison rationale in files, with idea_pool_artifact_id and round_index in the checkpoint when useful.
9. Export the ledger as a process/file index. Write a self-contained researcher handoff when needed, preserving a durable project path.

Breadth exploration adapts the organizing, ordinal selection and two-level explore/exploit ideas from [AIM](https://arxiv.org/abs/2609.38445). It uses literature and independent reviews as provisional guidance; AIM's experimental gains do not transfer automatically to this ideation-only mode. See the [breadth workflow](resources/skills/idea-spark-usage/references/modes/breadth-exploration.md) for the complete policy. Load only the selected mode and role instructions.

Explicit tool-mode parent flow:

- Enable `$HERMES_HOME/idea-spark/config.json` with `tools.enabled=true`.
- Start a fresh Hermes process or session reset.
- Use `toolsets=["idea_spark", "skills"]` only for roles needing the narrow ledger tools.

Use expected_agents for the current assignment group and finite waits. The host owns concurrency and worker termination.

## Child protocol

Default delivery uses native file tools. The parent prepares a durable output path and receipt with `files prepare`, supplies input artifact paths and a `.work` scratch directory, then launches the worker. The worker consolidates all findings, sources, failures, limits and proposed needs into the final file and returns its absolute path. If file writing fails, it returns the full substantive reply for recovery. After native completion the parent runs `files collect`, reads full files, records useful links/needs and makes the next decision for the selected mode. See the file-delivery commands below.

## Failure modes

- Missing expected agents: continue after `idea_spark_round_wait` returns timeout and record missing agents explicitly.
- Duplicate artifacts: `idea_spark_artifact_create` returns the existing artifact ID with `deduplicated=true`.
- Invalid type, relation, status, or gate decision: handlers return JSON with `success=false`.
- SQLite contention: writes use short transactions and bounded retry.
- Toolset absent: use default CLI-first mode, or enable `$HERMES_HOME/idea-spark/config.json` with `tools.enabled=true` and start a fresh Hermes process or session reset.

## Safety boundary

`hermes idea-spark` CLI commands and optional tool handlers operate only on the SQLite ledger, plugin config file, and Markdown export payloads. They do not execute web, terminal, file, shell, subprocess, browser, or network actions on behalf of the review. Role agents receive external toolsets through parent-controlled `delegate_task` calls, not through this plugin.

## Development and tests

Run from `/path/to/idea-spark`:

```bash
python3 -m pytest tests/ -q
```

Focused gates:

```bash
python3 -m pytest tests/test_schema_contract.py tests/test_plugin_registration.py -q
python3 -m pytest tests/test_store_migrations.py -q
python3 -m pytest tests/test_tools_room.py tests/test_export.py -q
python3 -m pytest tests/test_tools_artifacts_gates.py -q
python3 -m pytest tests/test_cli.py tests/test_config.py tests/test_dashboard.py tests/test_examples_contract.py -q
```

## Phase locks

MVP includes the room/message barrier, typed artifact ledger, gates, open needs, fixed Markdown export, protocol examples, default CLI-first operation, explicit config-gated tool-mode, dashboard checks, and plugin discovery checks.

Locked until the ledger/export/dashboard/config gates pass:

- Pairwise tournaments and Elo.
- ArtifactReactor scheduling.
- Vector retrieval or embedding cache.
- Remote or authenticated dashboard hosting.
- Alternate public tool names.

## Native worker file delivery

The default worker contract uses durable files and parent collection. Prepare one output per assignment with the selected absolute shared CLI prefix:

```sh
python3 /absolute/Kvasir-agent/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark files prepare --room-id ROOM --agent-id reviewer-r1 --role PriorArtBreaker --round-id r1 --phase review --type PriorArtEvidence --title "Prior art review"
```

Give the worker the returned `file_path` and a separate `.work` scratch directory. It writes the complete Markdown report and returns the absolute path. If writing fails it returns the complete substantive reply, which the parent saves to the prepared file. Wait for native completion, then register one or more receipts:

```sh
python3 /absolute/Kvasir-agent/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark files collect /absolute/receipt-a.json /absolute/receipt-b.json
```

The collector saves each artifact reference independently, binds the receipt to the selected database and retries by artifact ID. Identical bodies from different reviewers are separate contributions. `idea_spark_artifact_read`, room exports and the dashboard expose absolute file paths; the dashboard expands the complete file on demand. Keep delivered files available and allocate a new receipt/path for revisions. The parent records links, needs and final gates; file delivery does not approve research conclusions. No hooks or additional MCP tools are required.
