# Research workflow

Kvasir-agent is a Pi plugin with four native domain tools, seven optional skills (including `/skill:research-search` for read-only literature discovery and `/skill:docling` for isolated PDF/document parsing) and an explicitly started research loop. Pi supplies reasoning, file editing, literature work, coding and native agent coordination. The Python backend retains managed experiments and Delphi state; no MCP connection is required for the core tools.

For one experiment, read [file contracts](EVIDENCE_SPECS.md), prepare the matching specifications, then call `ka_experiment` with `action=run`, `project`, `spec_path` and a stable `idempotency_key`. A start receipt is not completion. Use `ka_research_status` with the exact run ID; the independent wrapper saves metrics/logs and terminal facts after the calling request ends. Stop with `action=stop` and `run_id`, omitting run-only fields.

Use `ka_evidence(action=check)` for a relevant decision rather than repeatedly checking until labels clear. Imports use `action=import` and preserve external/unverified origin. See [research records](RESEARCH_RECORDS.md) for papers, ideas, history and negative findings.

For sustained research, explicitly enter `/research start --rounds 4 --minutes 60 --launches 8 GOAL`. The main Actor chooses bounded work, a read-only Critic advises once, and a fresh Executor delivers complete files. `/research pause`, `/research stop` and `/research resume ID` control the lifecycle. See [research cycle](RESEARCH_CYCLE.md) for context reconstruction, budgets and experimental methods.

For Delphi, use `/skill:delphi-idea-spark`, `/skill:delphi-ponder-forge` or `/skill:delphi-gestalt-work`. Follow returned policies/templates, prepare with `ka_delphi`, launch/wait/cancel using the host's actual agent tools, and collect complete files. Idea-Spark has open/deep/breadth modes; Ponder retains full high/max strategies; Gestalt supports cooperative investigation and early artifact sharing. The research loop does not run through Delphi. See [native tools](TOOLS.md#delphi).
