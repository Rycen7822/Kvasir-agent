# Kvasir-agent for Pi & Antigravity (AGY)

[中文](README.zh-CN.md) · [Install (Pi)](docs/INSTALL.md) · [Install (Antigravity)](docs/INSTALL_AGY.md) · [Usage](docs/USAGE.md) · [Tools](docs/TOOLS.md) · [Research loop](docs/RESEARCH_CYCLE.md)

A research plugin for **Pi** and **Antigravity (AGY)**: four ordinary domain tools, optional workflow skills, managed experiment records, Delphi multi-agent workflows, read-only literature discovery MCPs, and an explicitly started bounded research cycle. The host (Pi or Antigravity) owns the interactive agent, models, files, and native subagent delegation; Python provides the shared research, experiment, and Delphi engine without a standalone harness or policy training.

| Tool | Purpose |
| --- | --- |
| `ka_research_status` | Read bounded project/run state without writes |
| `ka_experiment` | Run/stop managed experiments with identity, environment, seeds, metrics, artifacts, timeout and cleanup |
| `ka_evidence` | Check relevant evidence or import external results with unverified provenance |
| `ka_delphi` | Idea-Spark's three modes, Ponder-Forge's complete high/max strategies, and Gestalt-Work cooperation |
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

## Usage & Workflow Overview

Installation never initializes research state or edits `AGENTS.md` / global instructions. Explicitly create project evidence state through [manual maintenance](docs/ADMIN_CLI.md) (`bash scripts/init_project.sh /absolute/project`) when you want managed experiments or research cycles. Delphi's explicit `open` action creates its own ledger under `<project>/.kvasir/delphi`.

- **Pi**: Use `/skill:kvasir-agent`, `/skill:research-cycle`, `/skill:research-search`, `/skill:docling`, `/skill:delphi-idea-spark`, `/skill:delphi-ponder-forge`, or `/skill:delphi-gestalt-work`, and start bounded loops with `/research start [--rounds N --minutes N --launches N] GOAL`.
- **Antigravity (AGY)**: Activates the matching skills from `.agents/skills/` (`kvasir-agent`, `research-cycle`, `research-search`, `docling`, `delphi-idea-spark`, `delphi-ponder-forge`, `delphi-gestalt-work`) backed by `kvasir-agent_core` MCP tools and native AGY subagents (`invoke_subagent`, `define_subagent`, `send_message`, reactive wakeup, `manage_subagents`).

The bounded research loop uses MIRA-inspired context reconstruction (with a compact cross-round `ledger.md`, protected `incumbent`, read-only Git diff summaries, and stagnation warnings), one advisory read-only Critic emitting an explicit `Selected Evidence` manifest, and fresh per-round Executors. Work orders combine MIRA failure-mode guardrails (discriminating costly tests, preserved design invariants, boundary/OOD checks, surgical late-stage repair) with AI-Scientist-v3 discipline (separating completion, hypothesis support, and improvement; separating proxy vs gold comparisons; preserving negative results). Actor/Critic use the selected model without training. The loop is separate from Delphi.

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

The research loop additionally references [MIRA](https://arxiv.org/abs/2610.02525) and [The Agentic Scientist / AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3). Their model-training and standalone orchestration machinery are not included.
