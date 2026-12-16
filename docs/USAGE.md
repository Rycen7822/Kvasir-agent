# Research workflow

Kvasir-agent is a Pi plugin with four native domain tools, seven optional skills (including `/skill:research-search` for read-only literature discovery and `/skill:docling` for isolated PDF/document parsing) and an explicitly started research loop. Pi supplies reasoning, file editing, literature work, coding and native agent coordination. The Python backend retains managed experiments and Delphi state; no MCP connection is required for the core tools.

For one experiment, read [file contracts](EVIDENCE_SPECS.md), prepare the matching specifications, then call `ka_experiment` with `action=run`, `project`, `spec_path` and a stable `idempotency_key`. A start receipt is not completion. Use `ka_research_status` with the exact run ID; the independent wrapper saves metrics/logs and terminal facts after the calling request ends. Stop with `action=stop` and `run_id`, omitting run-only fields.

Use `ka_evidence(action=check)` for a relevant decision rather than repeatedly checking until labels clear. Imports use `action=import` and preserve external/unverified origin. See [research records](RESEARCH_RECORDS.md) for papers, ideas, history and negative findings.

For sustained iterative experiments, explicitly enter `/research start --rounds 4 --minutes 60 --launches 8 GOAL` (default: no frozen contract for rapid iteration; pass `--contract` / `--pivot-policy allow_alternatives|fixed_method|replication` ONLY when the user explicitly requests freezing a target contract). The main Actor chooses bounded work, a read-only Critic advises once, and a fresh Executor delivers complete files. `/research pause`, `/research stop` and `/research resume ID` control the lifecycle. See [research cycle](RESEARCH_CYCLE.md) for context reconstruction, budgets, `meta_review_notice`, and experimental methods.

For Delphi, choose the workflow and explicit mode from the task shape (never rely on Idea-Spark's API default `open_discussion` for new ideation):
- `/skill:delphi-idea-spark` (ideation/review only, no experiments; role-stratified reasoning `low/medium` → `medium/high` → `xhigh`): `open_discussion` to red-team, non-bloatingly rebut, and gate an **existing concrete idea**; `breadth_exploration` to diverge via low-anchoring dual tracks into **concise math-free Stage-1 `IdeaCard`s** and a slim 3-tier `IdeaPortfolio`; `deep_exploration` to build **one fixed-mechanism audited `ResearchProposal`** from a gap axis or locked Stage-1 `IdeaCard`.
- `/skill:delphi-ponder-forge` (solve 1 complex problem with verification): `effort=max` *(default)* for high-stakes/ambiguous/proof-heavy problems needing disproof & corroboration; `high` for tighter budgets or cleaner low-controversy decompositions.
- `/skill:delphi-gestalt-work` (parallelizable peer build/reproduction, not blind review): `worker_count=2` *(default)* for typical coupled builds; `4` for 4+ loosely coupled modules.

Follow returned policies/templates, prepare with `ka_delphi`, launch/wait/cancel using the host's actual agent tools, and collect complete files. The research loop does not run through Delphi. See [native tools](TOOLS.md#delphi) and [Delphi overview](../delphi/README.md).
