# Ponder-Forge

FrontierAgent Apodex 1.1 **high/max** team strategies (default: `max`) paired with durable SQLite state and complete-file delivery for native host agents. Ponder supplies strategy and research state; the host runs models.

## Entrypoints

- **Pi native tool**: `/skill:delphi-ponder-forge` → `ka_delphi` (`workflow: "ponder_forge"`)
- **Unified CLI**: `python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi ponder-forge <command>`
- **Direct CLI**: `python3 /absolute/plugin/root/delphi/ponder-forge/cli.py <command>` *(defaults to `<cwd>/.kvasir/delphi`; overridden by `DELPHI_HOME` or `--state-dir`)*

## Strategy Tiers & When to Choose

Choose `ponder_forge` over `idea_spark` (ideation/review only) and `gestalt_work` (peer cooperative building) when you need to **solve one hard, complex problem** via structured decomposition, independent workers, conflict arbitration, and independent final verification.

| `effort` | Choose When | Workflow Obligations |
| --- | --- | --- |
| **`max`** *(default)* | High-stakes, ambiguous, proof-heavy, or contentious problems where false confidence is costly and claims need independent disproof and re-derivation. | Exact `high` workflow **plus** all 5 upstream skeptic rules: 2–3 independent axes per nontrivial sub-question, reinvesting in weakest/unresolved/disconfirming evidence, `>=2`-agent corroboration + `local_verifier` arbitration on conflict, dedicated disproof wave, and full `final_verifier` re-derivation with different queries. |
| **`high`** | Tighter token/time budget or a complex problem that decomposes into cleaner, lower-controversy sub-tasks where a single independent `final_verifier` pass is sufficient. | Complete 6-step FrontierAgent base workflow: understand/decompose, assign complementary roles, fill gaps, verbatim-merge atoms, independent `final_verifier`, revise and submit. |

- The `<team_effort>` tag is appended last; `team_effort` does NOT set the model's own reasoning effort.
- **Profiles**: Optional domain hints ONLY — never fixed team rosters.

## Quickstart & Lifecycle (CLI)

```sh
python3 /path/to/ponder-forge/cli.py start --goal "Your complex question"
python3 /path/to/ponder-forge/cli.py start --goal "Your complex question" --team-effort high
python3 /path/to/ponder-forge/cli.py plan --run-id RUN_ID
```

Flow: `start` → `plan` (read coordinator policy once, then submit task board) → `delegations` (prepare) → `[HOST]` native launch → `delegations --started` → `[HOST]` wait → `submit-report` → optional `verify --mode local` → `verify --mode final` → `gate` → `finalize` (or `finalize --partial --reason "..."`).

- Task-board resolutions (`open` | `in_progress` | `resolved` | `cancelled`) are tracked separately from assignment execution.
- Normal `finalize` requires all board questions `resolved` or `cancelled`; interrupted work saves an explicit partial result via `--partial --reason`.
- CLI never certifies scientific claims or runs its own agent harness.

## Source & License Attribution

Core prompt templates and `render_team_effort` in `frontier_prompts.py` come unchanged from [ApodexAI/FrontierAgent](https://github.com/ApodexAI/FrontierAgent) (commit `179709fee18ae8506ac77bc724b3cea0ac1e0dbf`, `workflows/agent_team/prompts.py`, [Apache-2.0](licenses/FrontierAgent-APACHE-2.0.txt)). `strategy.py` adapts tool entrypoints, native final replies, supplied paths, conditional async execution, and maps source prose `blocked` to the actual 4-state `cancelled` task-board status. No upstream AgentOS, model runtime, or async bus is copied.

## References & Offline Verification

- Native host contract: [../HOSTS.md](../HOSTS.md)
- Detailed CLI skill & JSON templates: [ponder-forge-usage/SKILL.md](resources/skills/ponder-forge-usage/SKILL.md)

```sh
pytest -q tests
python3 scripts/run_mini_benchmark.py --output /tmp/ponder-offline/summary.json
```

*(The mini script exercises offline fixtures and CLI state transitions only, not model research quality.)*
