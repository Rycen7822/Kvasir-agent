# Pi native migration

Kvasir-agent now targets Pi only. The root `package.json` declares its thin extension and skills using the same package layout as metis-pi. Codex manifests, stdio server, MCP installer and generic retired dispatch scripts have been removed. Python remains an internal domain engine and maintenance CLI.

| Previous entry | Current entry |
| --- | --- |
| Codex plugin | Pi project-local package; no Codex compatibility entry |
| Four MCP tools | The same four names and file contracts as Pi native tools |
| Codex `$kvasir-agent:...` skill names | Pi `/skill:NAME`, including the three Delphi skills |
| Pi MCP installation | `scripts/install_pi.sh /absolute/project`, using native `pi install -l` |
| Autonomous research/context packing | Explicit `/research` commands and a temporarily active `ka_research_step` |
| Generic memory/context-pack services | Removed; research files and explicit indexes remain |
| Init, migration, repair and reconcile | Explicit maintenance CLI outside automatic skill discovery |

No evidence/Delphi data migration is required for this transport change. Existing run identities, request keys, file snapshots and wrappers remain valid. The old `.kvasir/delphi/mcp/` ledger directory name is retained to preserve allocation/handoff identities; it is not an active protocol server. Do not delete it during an upgrade.

The project installer removes only the local `kvasir-agent` MCP registration; remove any old global registration explicitly. Uninstall the retired Codex plugin through its host manager. Open a new Pi process after installation. No global instructions are edited.

## Earlier API consolidation

| Earlier responsibility/call | Current owner |
| --- | --- |
| Requirements, memory, literature, analysis and prose | Pi file/research tools and explicit research files |
| `ka_experiment_run` / `ka_experiment_stop` | `ka_experiment(action=run|stop)` |
| `ka_evidence_check` / `ka_evidence_import` | `ka_evidence(action=check|import)`; imports use `spec_path` |
| Experiment identity/environment/config/seed/metric/artifacts | Existing RunSpec and automatic saved run/terminal records |
| Delphi modes and coordination | One `ka_delphi`, complete-file handovers and actual native agent execution |
| Project init and old v2/quest conversion | [Manual maintenance](ADMIN_CLI.md), never implicit |

Retired names are not aliases. Scientific judgment, novelty and interpretation remain the host's responsibility. Checks provide relevant evidence without a compulsory scientific approval gate. Existing historical data is not erased or automatically reinterpreted.
