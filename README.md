# Kvasir-agent

<p align="center">
  <strong>Research plugin for Pi &amp; Antigravity (AGY)</strong><br />
  Bounded Actor–Critic experiment loops, Delphi multi-agent workflows, managed evidence records, literature discovery MCPs, and local academic PDF parsing — without a standalone harness or model training.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/release-v0.4.0-blue" alt="Release v0.4.0" />
  <img src="https://img.shields.io/badge/hosts-Pi%20%7C%20Antigravity%20(AGY)-6f42c1" alt="Hosts: Pi and Antigravity (AGY)" />
  <img src="https://img.shields.io/badge/python-%E2%89%A53.10-3776ab" alt="Python >=3.10" />
  <img src="https://img.shields.io/badge/node-%E2%89%A522.19%20(Pi)-339933" alt="Node.js >=22.19 (Pi)" />
  <img src="https://img.shields.io/badge/platform-Linux%20%7C%20WSL2-informational" alt="Platform: Linux | WSL2" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" /></a>
</p>

<p align="center">
  <a href="README.zh-CN.md">中文</a> ·
  <a href="#install-with-an-agent-recommended">Quick Install</a> ·
  <a href="#choosing-the-right-workflow--mode">Workflow Routing</a> ·
  <a href="docs/INSTALL.md">Install (Pi)</a> ·
  <a href="docs/INSTALL_AGY.md">Install (Antigravity)</a> ·
  <a href="docs/USAGE.md">Usage</a> ·
  <a href="docs/TOOLS.md">Tools</a> ·
  <a href="docs/RESEARCH_CYCLE.md">Research Loop</a>
</p>

---

## Why Kvasir-agent?

Most autonomous research frameworks force a heavy custom agent loop, opaque state, or model-specific wrappers. **Kvasir-agent** takes the opposite approach: your host (**Pi** or **Antigravity**) keeps full ownership of the interactive agent, models, files, and native subagent delegation, while Kvasir supplies a disciplined, host-agnostic research engine:

- **Bounded Research Loop (`research-cycle`)** — Explicitly started Actor–Critic–Executor experiment iterations with protected original-scope `incumbent` vs. `diagnostic_lead`, cross-round `ledger.md`, read-only Git diff summaries, anti-scope-narrowing guardrails (opt-in frozen target contracts, pivot/supplement caps, cross-cycle `negative_result` recall), deterministic `meta_review_notice` triggers, optional `clean_reset` + pure-numeric `stretch_target` clean-artifact resets against exploration collapse, and hands-off AGY `run_workflow` automation (`cycle_workflow.{wf,py}`) alongside Pi's native loop.
- **Delphi Multi-Agent Workflows (`ka_delphi`)** — File-backed, host-native multi-agent rooms (accepting inline `input` JSON or `input_path`, with stdlib-only AGY `run_workflow` automation across all three workflows) across three specialized engines:
  - **Idea-Spark**: Stage-decoupled, anti-bloat ideation and review with role-stratified reasoning (`low`–`medium` Readers → `medium`/`high` dual-track ideation & screening → `xhigh` deep proposals & terminal audits) and advisory Stage-1 `bloat_metrics`: `breadth_exploration` (low-anchoring Track A subtractive lineage + Track B blind/cross-domain leaps producing concise math-free `IdeaCard`s, neutralized single-pass screening + swap-consistent `A↔B` bottom-50% discard, slim 3-tier `IdeaPortfolio`), `deep_exploration` (age-banded lineage `GapFinder` → locked Stage-1 `IdeaCard` → fixed-mechanism 4-pillar audited `ResearchProposal`), and `open_discussion` (red-team review, non-bloating rebuttal & `GateDecision`), strictly ideation-only.
  - **Ponder-Forge**: Decompose hard analytical, mathematical, design, or coding problems with independent evidence workers, adversarial review/disproof (`effort="max"` default or `"high"`), conflict adjudication, and `final_verifier`-gated synthesis.
  - **Gestalt-Work**: Three explicit autonomous peer modes — `mode="async_collaboration"` *(default, `worker_count=2` or `4`)* for lightweight/mid-size parallel builds with parent integration; **`mode="hard"`** *(default `4` slots, `2..8`, zero-LLM-parent multi-generation relay)* with deterministic placeholder-evidence verification, cross-boundary `SUGGESTION`/`resolve_suggestion`, `BLOCKED` vs. `FAIL`, live parent `directive`/`set_phase` controls + piggyback `alerts`, local locked `integration.git` fast-forward merges, a concurrent Two-Gate plateau referee watchdog, and per-generation ephemeral home/OAuth isolation; and **`mode="relay_climb"`** *(`1..8` slots, zero-LLM-parent, zero-peer-chat clean-code relay swarm)* for scalar objective numeric optimization with host-isolated `relay-eval` & mid-leg promotion, exact byte-level `exact_keep_digest` + read-only `relay/base/` integrity, multi-tier numeric stretch targets, Top-M structural diversity pool, Nelson Tapering, diff-aware Two-Gate plateau resets, and experimental opt-in `swarm_mode="selective"` (coupled `t=0` slot charters + read-only `migrant_ref/` dual-code synthesis, provisional pending `ON-MVE`; automated via top-level AGY `run_workflow` with `WaitMsBeforeAsync=0`, and Pi CLI parity via `subagent-pi`).
- **Managed Experiments, Lifecycle Hooks & Batch CLIs (`ka_experiment`, `ka_evidence`, `ka_research_status`)** — Durable run identity, environment/seed/config/metric/artifact recording, optional RunSpec v2 `clean_overlay` verification in a throwaway clean tree + `TMPDIR` (`clean_overlay_verified`), timeout & process-tree cleanup, external unverified imports, strict separation between process exit and scientific validity, millisecond-level lifecycle hooks blocking raw `.pdf` reads (AGY `hooks.json` + Pi `tool_call`) and enforcing AGY cycle launch locks, plus sequential batch CLIs (`scripts/ka_batch_experiment.py`, `skills/docling/scripts/batch_read_papers.py`).
- **Literature Discovery & Local PDF Parsing (`research-search`, `docling`)** — Built-in read-only MCP integrations for **Hugging Face Hub**, **Papers with Code**, and **alphaXiv**, plus an optional isolated `uv` **Docling** skill (with WSL2 GPU driver support) for structured Markdown, `TableFormer` tables, LaTeX formulas, and extracted figure PNGs.

```mermaid
flowchart LR
  Host["Host Runtime<br/>Pi (TS Extensions) · Antigravity (stdio MCP)"]
  Skills["Declarative Skills (8)<br/>research-cycle · kvasir-agent · research-search · docling<br/>paper-draw (manual) · delphi-{idea-spark,ponder-forge,gestalt-work}"]
  MCPs["Read-Only Literature MCPs<br/>Hugging Face · Papers with Code · alphaXiv"]
  Engine["Shared Python Engine<br/>Research Cycle · Experiment &amp; Evidence Store · Delphi"]
  Docling["Optional Isolated uv Env<br/>Docling PDF / Formula / Figure Parser"]

  Host --> Skills
  Host --> MCPs
  Host --> Engine
  Skills -. "PDFs &amp; docs" .-> Docling
```

---

## Tool Surface

| Tool | Purpose |
| --- | --- |
| `ka_research_status` | Read bounded project/run state without writes |
| `ka_experiment` | Run/stop managed experiments with identity, environment, seeds, metrics, artifacts, optional `clean_overlay` verification, timeout, and cleanup |
| `ka_evidence` | Check relevant evidence or import external results with `external_unverified` provenance |
| `ka_delphi` | Multi-agent workflows: Idea-Spark (`open_discussion` / `breadth_exploration` / `deep_exploration`), Ponder-Forge (`high` / `max`), Gestalt-Work (`async_collaboration` 2/4 workers; `hard` 2..8-slot multi-gen relay + locked Git + Two-Gate referee; `relay_climb` 1..8-slot scalar optimization relay-swarm) |
| `ka_research_step` *(Pi)* / `ka_research_cycle` *(AGY)* | Bounded sequential research cycle execution/state; inactive unless explicitly started |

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

Requires Pi 1.3.0+, Node.js 22.19+, Linux/WSL2, Python 3.10+. See [docs/INSTALL.md](docs/INSTALL.md) for full details and remote MCP authentication (`HF_TOKEN`, `ALPHAXIV_API_KEY` / `~/.pi/agent/auth.json`).

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_pi.sh /absolute/existing/research-project
cd /absolute/existing/research-project
pi
```

### Antigravity / AGY (stdio MCP plugin + AGY skills)

Requires Antigravity, Linux/WSL2, Python 3.10+. See [docs/INSTALL_AGY.md](docs/INSTALL_AGY.md) for `--global-skills`, `--python`, `--no-hooks`, `--skip-alphaxiv`, `--no-remote-mcp`, and `ALPHAXIV_API_KEY`/`HF_TOKEN` options.

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_agy.sh /absolute/existing/research-project
```

By default, `install_agy.sh` installs the MCP plugin bundle and lifecycle hooks (`hooks.json` + `bin/kvasir_hook.py`, disable via `--no-hooks`) into `~/.gemini/config/plugins/kvasir-agent/` (mode `0600` on `mcp_config.json`, preserving existing auth headers on updates) and renders the 8 AGY skills (including self-contained manual-only `paper-draw` with its scripts strictly under `.agents/skills/paper-draw/scripts/`) plus `AGY_HOSTS.md` into `<project>/.agents/` directly from the single-source root `skills/`. Pass `--global-skills` instead of a project path to bundle skills inside the global plugin directory, and `--setup-docling` if you also want to bootstrap Docling's isolated `uv` environment.

### Optional: Docling Local PDF Reader Environment (Pi & AGY)

If you use the `docling` skill for local academic PDF/document parsing, create its isolated `uv` environment once (requires `uv`; keeps Python 3.12 + PyTorch separate from your project env and includes WSL2 CUDA driver preloading):

```sh
bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh
```

Defaults to `~/.cache/kvasir-agent/docling-env` (or pass `/absolute/project/.agents/envs/docling` for a project-local env). Core Kvasir tools and Delphi do not require Docling.

---

## Choosing the Right Workflow & Mode

| Need / Input State | Skill (`Pi` `/skill:...` or `AGY`) | Explicit Mode / Setting | Deliverable |
| --- | --- | --- | --- |
| **Sustained iterative experiments** on a codebase/benchmark (bounded rounds, managed runs, incumbent tracking, clean-artifact resets) | `research-cycle` | Pi `/research start ...` or AGY `ka_research_cycle` (opt-in frozen `contract`; optional `clean_reset` + numeric `stretch_target` on stagnation) | Verified `incumbent`, cross-round `ledger.md`, run receipts, `report.md` |
| **Single managed run or evidence check** when next step is already clear | `kvasir-agent` | `ka_experiment` (`run`/`stop`, opt RunSpec v2 `clean_overlay`), `ka_evidence` (`check`/`import`), `ka_research_status` | Run record (`clean_overlay_verified`), check report, or `external_unverified` import |
| **Already have 1 concrete idea/draft** → want red-team review, rebuttal, re-review & accept/reject verdict | `delphi-idea-spark` | `mode="open_discussion"` *(API default — NEVER use for new ideation)* | Audited review/rebuttal ledger + `GateDecision` |
| **Open problem (no locked route)** → want multiple orthogonal directions compared before committing | `delphi-idea-spark` | `mode="breadth_exploration"` *(no code/experiments; Track B `medium` + Track A/review `high`)* | Slim 3-tier `IdeaPortfolio` + concise math-free `IdeaCard`s |
| **1 gap axis or chosen direction** (e.g., 1 Tier-1 `IdeaCard`) → want ONE complete, audited proposal | `delphi-idea-spark` | `mode="deep_exploration"` *(no experiments; Stage-2 & audits `xhigh`)* | One fixed-mechanism 4-pillar audited `ResearchProposal` |
| **Solve 1 hard complex problem** (math, design, analysis, coding) with decomposition & independent verification | `delphi-ponder-forge` | `effort="max"` *(default, high-stakes/disproof)* or `"high"` *(tighter budget)* | Verified merged answer (`final_verifier` gated) |
| **Lightweight/mid-size parallel reproduction or coupled build** where peers dynamically claim tasks & share early snapshots | `delphi-gestalt-work` | `mode="async_collaboration"` *(default; `worker_count=2` or `4`)* | One parent-integrated deliverable + publication snapshots |
| **Larger verifiable coding / reproduction / engineering build** (zero LLM parent; hands-off multi-gen fleet) | `delphi-gestalt-work` | `mode="hard"` *(default `4` slots, `2..8`; `verify_cmd`, Two-Gate plateau referee, `worker_home_isolation`, opt `reviewer_on_landing: true`; launch AGY `run_workflow` from top-level chat; Pi uses `subagent-pi`)* | Rolling `gestalt/<run_id>` Git branch (`integration.git`) + `hard_final.md` (live `status`/`git-status`, `directive`, `set_phase`) |
| **Scalar objective numeric optimization / autoresearch climbs** (zero LLM parent, zero peer chat, clean code-only baton) | `delphi-gestalt-work` | `mode="relay_climb"` *(`1..8` slots; route by budget depth × basin rarity: `greedy` default, `isolated`, or experimental `selective` w/ `t=0` charters + `migrant_ref/`; diff-aware Two-Gate referee; AGY `run_workflow` from top-level chat; Pi CLI via `subagent-pi`)* | Verified global best in `.work/gestalt-work/<run_id>/relay/best/` + `relay_final.md` (safe manual copy-back; live `status`/`relay-status`, `directive`, `set_phase`) |
| **Literature / benchmark / model discovery** (2×2 orthogonal survey before reading baseline code) | `research-search` | Read-only `alphaxiv`, `paperswithcode`, `huggingface` MCPs | Cited papers, repos, benchmarks, and de-risking notes |
| **Local PDF / scanned paper / formula / figure parsing** | `docling` | Isolated `uv` env (`read_paper.py` fast skim or deep read) | `paper.md`, `tables/*.csv`, `figures/*.png`, `metadata.json` |
| **LaTeX paper figures & tables** (Figure 1, experiment plots, tables, appendix) | `paper-draw` *(manual-only)* | Explicit `/paper-draw` (AGY) or `/skill:paper-draw` (Pi); skill-local `.venv` + Chrome + `tectonic`/`latexmk` | Vector PDFs, LaTeX tables, `display-plan.md`, installed floats & `layout.png` |

*(Idea-Spark modes are fixed per room — chain across rooms when moving from breadth to depth: `breadth_exploration` → pick 1 Tier-1 `IdeaCard` → open a new `deep_exploration` or `open_discussion` room. Gestalt-Work `mode="hard"` works best on tasks with strong objective verification; for weak-verification open tasks enable `reviewer_on_landing: true` or use `delphi-ponder-forge`. See [delphi/README.md](delphi/README.md), [delphi/idea-spark/README.md](delphi/idea-spark/README.md), and [delphi/gestalt-work/README.md](delphi/gestalt-work/README.md).)*

---

## Design Principles & Safety Boundaries

- **Explicit Initialization Only**: Installation never creates `Kvasir-agent/research.yaml`, starts a research loop, or modifies `AGENTS.md` / global host instructions. Initialize project evidence state explicitly via [manual maintenance](docs/ADMIN_CLI.md) (`bash scripts/init_project.sh /absolute/project`). Delphi's explicit `open` action manages its own isolated ledger under `<project>/.kvasir/delphi`.
- **Host-Native Delegation**: Pi uses `/skill:...` + `/research start [--rounds N --minutes N --launches N] GOAL` with fresh SDK executor sessions; Antigravity uses `.agents/skills/` + `kvasir-agent_core` MCP tools with native AGY subagents (`invoke_subagent`, `define_subagent`, `send_message`, reactive wakeup). Actor and Critic use your selected model directly with zero policy training.
- **Process Exit ≠ Scientific Validity**: Experiment wrappers continue recording after a calling turn ends; scientific claims require explicit metrics, evidence records, and provenance (`file:line` / verified run receipts).
- **Research Loop vs. Delphi**: The bounded research cycle and Delphi workflows are strictly separate so experiment governance stays lightweight and ideation stays clean of fabricated runs.

---

## Repository Layout

```text
Kvasir-agent/
├── extensions/ & mcp/ & src/   # Pi native TypeScript extension & deferred research MCPs
├── antigravity/                # Antigravity stdio MCP plugin adapter & AGY-only overlays
├── kvasir_agent/               # Shared Python research, experiment & evidence engine
├── delphi/                     # Multi-agent engines: idea-spark, ponder-forge, gestalt-work
├── skills/                     # Single-source declarative skills (shared by Pi & packaged for AGY)
├── scripts/                    # Installers (install_pi.sh, install_agy.sh), doctor.py, ka_admin.py
├── docs/                       # Install runbooks, tool contracts, evidence specs, research templates
└── manual/                     # Out-of-discovery manual initialization guide
```

---

## Documentation

- **Setup**: [Install (Pi)](docs/INSTALL.md) · [Install (Antigravity)](docs/INSTALL_AGY.md) · [Manual Init & Maintenance](docs/ADMIN_CLI.md) · [Migration Notes](docs/TOOL_MIGRATION.md)
- **Workflows**: [Usage Guide](docs/USAGE.md) · [Tools Reference](docs/TOOLS.md) · [Bounded Research Cycle](docs/RESEARCH_CYCLE.md) · [Delphi Overview](delphi/README.md) · [Delphi Host Mapping](delphi/HOSTS.md)
- **Contracts**: [Evidence File Specs](docs/EVIDENCE_SPECS.md) · [Research Records](docs/RESEARCH_RECORDS.md)

---

## Foundation and References

This project is primarily a secondary development and research plugin adaptation based on [DeepScientist](https://github.com/ResearAI/DeepScientist), with its Pi package layout following [metis-pi](https://github.com/Rycen7822/metis-pi). The `Kvasir-agent` naming refers to this plugin adaptation layer rather than a claim of an independent upstream origin.

The research loop, guardrails, and Delphi workflows also draw inspiration from:

- **Bounded Research Loop & Anti-Collapse Discipline**: [MIRA](https://arxiv.org/abs/2610.02525), [Auto-claude-code-research-in-sleep (ARIS)](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep), [Agent4Sci](https://arxiv.org/abs/2610.28763), [The Agentic Scientist / AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3), [Polyphonic Agents](https://arxiv.org/abs/2612.30761)
- **Ideation, Research Taste, Anti-Bloat & One-Sided Verification**: [OSVerify](https://arxiv.org/abs/2610.18089), [AIM](https://arxiv.org/abs/2609.38445), [ResearchStudio-Idea](https://github.com/microsoft/ResearchStudio), [IdeaScientist](https://github.com/jiarui-liu/IdeaScientist), [InsightPro](https://github.com/Einsia/InsightPro), [BVSR](https://github.com/zou-group/BVSR), [TasteGap](https://github.com/ziyuuc/TasteGap), [Old Ideas, Novel Problems](https://github.com/allenai/novelty-eval), [Second Opinions or Echoes](https://github.com/yuxiangwei0808/llm-review-panels)
- **Autonomous Research Ecosystem**: [autoresearch](https://github.com/karpathy/autoresearch), [EvoScientist](https://github.com/EvoScientist/EvoScientist), [ai-researcher](https://github.com/hkuds/ai-researcher), [AI-Scientist-v2](https://github.com/SakanaAI/AI-Scientist-v2), [AgentLaboratory](https://github.com/SamuelSchmidgall/AgentLaboratory), [ml-intern](https://github.com/huggingface/ml-intern), [PaperDraw](https://github.com/xzx34/PaperDraw)

*(Model-training pipelines and standalone orchestration harnesses from upstream papers are intentionally excluded.)*

---

## License

This repository is licensed under the **MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`)** — see [LICENSE](LICENSE). Bundled or adapted third-party components retain their respective upstream licenses and attribution notices (see [skills/paper-draw/NOTICE](skills/paper-draw/NOTICE), [skills/docling/SKILL.md](skills/docling/SKILL.md), and [delphi/ponder-forge/licenses/](delphi/ponder-forge/licenses/)).
