# Kvasir-agent for Pi

[中文](README.zh-CN.md) · [Install](docs/INSTALL.md) · [Usage](docs/USAGE.md) · [Tools](docs/TOOLS.md) · [Research loop](docs/RESEARCH_CYCLE.md)

A Pi-native research plugin: four ordinary domain tools, five optional skills, managed experiment records and an explicitly started sequential research loop. Pi owns the interactive agent; the plugin adds research methods and durable handovers, without a standalone harness or policy training.

| Tool | Purpose |
| --- | --- |
| `ka_research_status` | Read bounded project/run state without writes |
| `ka_experiment` | Run/stop managed experiments with identity, environment, seeds, metrics, artifacts, timeout and cleanup |
| `ka_evidence` | Check relevant evidence or import external results with unverified provenance |
| `ka_delphi` | Idea-Spark's three modes, Ponder's complete high/max strategies and Gestalt-Work cooperation |
| `ka_research_step` | Execute one fresh investigation or finish; inactive outside an explicitly started research cycle |

`/research start [--rounds N --minutes N --launches N] GOAL` uses MIRA-inspired context reconstruction, one advisory read-only Critic and fresh Pi SDK execution. AI-Scientist-v3-inspired work orders separate completion, hypothesis support and improvement; preserve comparison conditions and negative results; and support limited confirmation or analysis of a fixed candidate. Actor/Critic use the selected model without training. The loop is separate from Delphi.

## Start

Follow [installation](docs/INSTALL.md), explicitly create project state through [manual maintenance](docs/ADMIN_CLI.md), then open Pi. Installation does not initialize research state or change global instructions. Init has no model tool and its manual stays outside automatic skill discovery.

Use `/skill:kvasir-agent` for experiments, `/skill:research-cycle` for the research method, and `/skill:delphi-idea-spark`, `/skill:delphi-ponder-forge` or `/skill:delphi-gestalt-work` for Delphi. Delphi uses the host's installed delegation facilities and collects complete files. Read [file contracts](docs/EVIDENCE_SPECS.md), [research records](docs/RESEARCH_RECORDS.md) and [migration notes](docs/TOOL_MIGRATION.md) when needed.

Experiment wrappers continue recording after a calling request ends. Ordinary research does not require content hashes or repeated byte checks. Scientific validity stays distinct from process completion. The package layout follows [metis-pi](https://github.com/Rycen7822/metis-pi): root npm package, thin extension entry, TypeScript modules and optional skills; Python preserves the existing research/Delphi engine. Codex and MCP entrypoints are retired.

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
