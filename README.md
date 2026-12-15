# Kvasir-agent for Pi & Antigravity (AGY)

[中文](README.zh-CN.md) · [Install (Pi)](docs/INSTALL.md) · [Install (Antigravity)](docs/INSTALL_AGY.md) · [Usage](docs/USAGE.md) · [Tools](docs/TOOLS.md) · [Research loop](docs/RESEARCH_CYCLE.md)

A research plugin for **Pi** and **Antigravity (AGY)**: four ordinary domain tools, optional workflow skills, managed experiment records, Delphi multi-agent workflows, read-only literature discovery MCPs, and an explicitly started bounded research cycle. The host (Pi or Antigravity) owns the interactive agent, models, files, and native subagent delegation; Python provides the shared research, experiment, and Delphi engine without a standalone harness or policy training.

| Tool | Purpose |
| --- | --- |
| `ka_research_status` | Read bounded project/run state without writes |
| `ka_experiment` | Run/stop managed experiments with identity, environment, seeds, metrics, artifacts, timeout and cleanup |
| `ka_evidence` | Check relevant evidence or import external results with unverified provenance |
| `ka_delphi` | Multi-agent workflows: Idea-Spark (`open_discussion` / `breadth_exploration` / `deep_exploration`), Ponder-Forge (`high` / `max`), Gestalt-Work (`2` / `4` workers) |
| `ka_research_step` *(Pi)* / `ka_research_cycle` *(AGY)* | Bounded sequential research cycle execution/state; inactive unless explicitly started |

Both hosts also ship optional read-only literature discovery registrations for **Hugging Face Hub**, **Papers with Code**, and **alphaXiv**.

---

## Install with an Agent (Recommended)

Open your research project in **Pi** or **Antigravity (AGY)** and paste the matching prompt below. Each prompt points the agent directly to the repository's install runbook so it can clone (if needed), install, and verify automatically.

### Prompt for Pi

```text
Install Kvasir-agent for Pi in my current research project. Read `docs/INSTALL.md` from https://github.com/Rycen7822/Kvasir-agent (specifically the "Agent Install Runbook" section), follow every step to install and verify with `scripts/doctor.py`, ask me whether to also set up the optional isolated Docling `uv` environment for local PDF reading (`skills/docling/scripts/setup_env.sh`), and do NOT auto-initialize `Kvasir-agent/research.yaml` unless I explicitly ask.
```

### Prompt for Antigravity (AGY)

```text
Install Kvasir-agent for Antigravity (AGY) in my current research project. Read `docs/INSTALL_AGY.md` from https://github.com/Rycen7822/Kvasir-agent (specifically the "Agent Install Runbook" section), follow every step to install the plugin bundle and `.agents/` skills and run the MCP smoke checks, ask me whether to also set up the optional isolated Docling `uv` environment (`--setup-docling` / `skills/docling/scripts/setup_env.sh`), and do NOT auto-initialize `Kvasir-agent/research.yaml` or hand-edit `~/.gemini/config/config.json` unless I explicitly ask.
```

---

## Manual Installation

### Pi (native TypeScript extension + skills)

Requires Pi 1.3.0+, Node.js 22.19+, Linux/WSL2, Python 3.10+. See [docs/INSTALL.md](docs/INSTALL.md) for full details and remote MCP authentication.

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_pi.sh /absolute/existing/research-project
cd /absolute/existing/research-project
pi
```

### Antigravity / AGY (stdio MCP plugin + AGY skills)

Requires Antigravity, Linux/WSL2, Python 3.10+. See [docs/INSTALL_AGY.md](docs/INSTALL_AGY.md) for `--global-skills`, `--python`, `--skip-alphaxiv`, `--no-remote-mcp`, and `ALPHAXIV_API_KEY`/`HF_TOKEN` options.

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_agy.sh /absolute/existing/research-project
```

By default, `install_agy.sh` installs the MCP plugin bundle into `~/.gemini/config/plugins/kvasir-agent/` (mode `0600` on `mcp_config.json`, preserving existing auth headers on updates) and renders the 7 AGY skills plus `AGY_HOSTS.md` into `<project>/.agents/`. Pass `--global-skills` instead of a project path to bundle skills inside the global plugin directory, and `--setup-docling` if you also want to bootstrap Docling's isolated `uv` environment.

### Optional: Docling Local PDF Reader Environment (Pi & AGY)

If you use the `docling` skill for local academic PDF/document parsing, create its isolated `uv` environment once (requires `uv`; keeps Python 3.12 + PyTorch separate from your project env):

```sh
bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh
```

Defaults to `~/.cache/kvasir-agent/docling-env` (or pass `/absolute/project/.agents/envs/docling` for a project-local env). Core Kvasir tools and Delphi do not require Docling.

---

## Choosing the Right Workflow & Mode

| Need / Input State | Skill (`Pi` `/skill:...` or `AGY`) | Explicit Mode / Setting | Deliverable |
| --- | --- | --- | --- |
| **Sustained iterative experiments** on a codebase/benchmark (bounded rounds, managed runs, incumbent tracking) | `research-cycle` | Pi `/research start ...` or AGY `ka_research_cycle` (opt-in frozen `contract` ONLY when explicitly requested) | Verified `incumbent`, cross-round `ledger.md`, run receipts, `report.md` |
| **Single managed run or evidence check** when next step is already clear | `kvasir-agent` | `ka_experiment` (`run`/`stop`), `ka_evidence` (`check`/`import`), `ka_research_status` | Run record, check report, or `external_unverified` import |
| **Already have 1 concrete idea/draft** → want red-team review, rebuttal, re-review & accept/reject verdict | `delphi-idea-spark` | `mode="open_discussion"` *(API default — NEVER use for new ideation)* | Audited review/rebuttal ledger + `GateDecision` |
| **Open problem (no locked route)** → want multiple orthogonal directions compared before committing | `delphi-idea-spark` | `mode="breadth_exploration"` *(no code/experiments)* | Mechanism-clustered 3-tier `IdeaPortfolio` + `IdeaCard`s |
| **1 gap axis or chosen direction** (e.g., 1 Tier-1 `IdeaCard`) → want ONE complete, audited proposal | `delphi-idea-spark` | `mode="deep_exploration"` *(no experiments)* | One 4-pillar audited `ResearchProposal` |
| **Solve 1 hard complex problem** (math, design, analysis, coding) with decomposition & independent verification | `delphi-ponder-forge` | `effort="max"` *(default, high-stakes/disproof)* or `"high"` *(tighter budget)* | Verified merged answer (`final_verifier` gated) |
| **Parallelizable reproduction / build** where peers dynamically claim tasks & share early snapshots | `delphi-gestalt-work` | `worker_count=2` *(default)* or `4` *(4+ loosely coupled tracks)* | One parent-integrated deliverable + publication snapshots |
| **Literature / benchmark / model discovery** (2×2 orthogonal survey before reading baseline code) | `research-search` | Read-only `alphaxiv`, `paperswithcode`, `huggingface` MCPs | Cited papers, repos, benchmarks, and de-risking notes |
| **Local PDF / scanned paper / formula / figure parsing** | `docling` | Isolated `uv` env (`read_paper.py` fast skim or deep read) | `paper.md`, `tables/*.csv`, `figures/*.png`, `metadata.json` |

*(Idea-Spark modes are fixed per room — chain across rooms when moving from breadth to depth: `breadth_exploration` → pick 1 Tier-1 `IdeaCard` → open a new `deep_exploration` or `open_discussion` room. See [delphi/README.md](delphi/README.md) and [delphi/idea-spark/README.md](delphi/idea-spark/README.md).)*

## Usage & Workflow Overview

Installation never initializes research state or edits `AGENTS.md` / global instructions. Explicitly create project evidence state through [manual maintenance](docs/ADMIN_CLI.md) (`bash scripts/init_project.sh /absolute/project`) when you want managed experiments or research cycles. Delphi's explicit `open` action creates its own ledger under `<project>/.kvasir/delphi`.

- **Pi**: Use `/skill:kvasir-agent`, `/skill:research-cycle`, `/skill:research-search`, `/skill:docling`, `/skill:delphi-idea-spark`, `/skill:delphi-ponder-forge`, or `/skill:delphi-gestalt-work`, and start bounded loops with `/research start [--rounds N --minutes N --launches N] GOAL`.
- **Antigravity (AGY)**: Activates the matching skills from `.agents/skills/` backed by `kvasir-agent_core` MCP tools and native AGY subagents (`invoke_subagent`, `define_subagent`, `send_message`, reactive wakeup, `manage_subagents`).

The bounded research loop combines MIRA-inspired context reconstruction (`ledger.md`, protected original-scope `incumbent` vs. `diagnostic_lead`, read-only Git diff summaries, stagnation warnings, and deterministic `meta_review_notice` for exploration collapse / budget midpoints), ARIS anti-scope-narrowing guardrails (opt-in frozen target contracts, pivot/supplement caps, and cross-cycle `negative_result` recall), Agent4Sci discipline (Tier-1 vs. Tier-2 calibration, quantitative smoke tests, 3-way failure triage, validation-overfitting guards, and optional on-demand `trajectory-audit.md`), and AI-Scientist-v3 execution/hypothesis/improvement separation. Idea-Spark pairs OSVerify one-sided verification (`False Reject > Missed Reject`, 4-pillar `ProposalAudit`, 3-tier buckets) with AIM constrained mechanism clustering, two-stage Dense Rank, anti-collapse dispatch, audited `Distilled Lessons`, and `idea_mismatch` alignment. Actor/Critic use the selected model without training. The loop is separate from Delphi.

Experiment wrappers continue recording after a calling request ends. Ordinary research does not require content hashes or repeated byte checks. Scientific validity stays distinct from process completion. Read [file contracts](docs/EVIDENCE_SPECS.md), [research records](docs/RESEARCH_RECORDS.md), and [migration notes](docs/TOOL_MIGRATION.md) when needed.

The Pi package layout follows [metis-pi](https://github.com/Rycen7822/metis-pi): root npm package, thin extension entry, TypeScript modules, and optional skills; `antigravity/` adds the Antigravity MCP plugin adapter and AGY-only overlays, while `scripts/install_agy.sh` packages the shared skills directly from `skills/` at install time without duplicating them in the repository. Python preserves the shared research and Delphi engine. Legacy Codex entrypoints are retired.

## Foundation and References

This project is primarily a secondary development and research plugin development based on [DeepScientist](https://github.com/ResearAI/DeepScientist). The `Kvasir-agent` naming in this repository refers to this plugin adaptation layer rather than a claim of an independent upstream origin.

The design and implementation also reference or draw inspiration from:

- [Auto-claude-code-research-in-sleep](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep)
- [autoresearch](https://github.com/karpathy/autoresearch)
- [EvoScientist](https://github.com/EvoScientist/EvoScientist)
- [ai-researcher](https://github.com/hkuds/ai-researcher)
- [AI-Scientist-v2](https://github.com/SakanaAI/AI-Scientist-v2)
- [AgentLaboratory](https://github.com/SamuelSchmidgall/AgentLaboratory)
- [ml-intern](https://github.com/huggingface/ml-intern)

The research loop and Idea-Spark additionally reference [MIRA](https://arxiv.org/abs/2610.02525), [The Agentic Scientist / AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3), [OSVerify](https://arxiv.org/abs/2610.18089), [Agent4Sci](https://arxiv.org/abs/2610.28763), and [AIM](https://arxiv.org/abs/2609.38445). Their model-training and standalone orchestration machinery are not included.
