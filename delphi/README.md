# Delphi

Delphi is maintained within Kvasir-agent; its original Git history is preserved here. It provides research strategies/state through the Pi native `ka_delphi` tool and necessary CLI, separate from the daily `/research` loop.

| Workflow | Purpose | Pi skill |
| --- | --- | --- |
| [Idea-Spark](idea-spark/README.md) | Open discussion, deep proposal development, breadth idea portfolios | `/skill:delphi-idea-spark` |
| [Ponder-Forge](ponder-forge/README.md) | Complete FrontierAgent high/max strategies, default max | `/skill:delphi-ponder-forge` |
| [Gestalt-Work](gestalt-work/README.md) | DeLM-style asynchronous claims, early sharing and artifact cooperation | `/skill:delphi-gestalt-work` |

Read the [Pi contract](HOSTS.md) for native delegation, complete-file delivery, recovery and CLI fallback; [coordination](COORDINATION.md) describes batch/followup/message/event contracts. Pi and its installed agent tools own execution; Delphi does not run models or install a standalone harness. Component Hermes metadata/registration has been retired.

```sh
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark config show
python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge start --goal "Research question"
```

Keep the same state directory in the parent and workers. Temporary work and migration notes belong in the top-level `.work/`. Component engine tests run from their component directory; the root API suite exercises the unified entrypoint.
