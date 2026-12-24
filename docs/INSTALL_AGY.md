# Install for Antigravity (AGY)

Requires Antigravity (AGY), Linux (or WSL2), Python 3.10+, `PyYAML`, and `jsonschema`. Windows native execution is not supported because the Python experiment engine uses POSIX process-group identity and file locking.

Antigravity support ships two parts from `antigravity/`:
1. **AGY MCP Plugin (`~/.gemini/config/plugins/kvasir-agent/` by default)**:
   - `kvasir-agent_core` (stdio MCP server `bin/kvasir_mcp.py` + `bin/cycle_store.py` + `bin/cycle_workflow.{wf,py}`): exposes `ka_research_status`, `ka_experiment`, `ka_evidence`, `ka_delphi`, and `ka_research_cycle` (plus top-level `run_workflow` automation for `research-cycle`, `delphi-idea-spark`, `delphi-ponder-forge`, and `delphi-gestalt-work`).
   - **Lifecycle hooks (`hooks.json` + `bin/kvasir_hook.py`, enabled by default; disable with `--no-hooks`)**: millisecond-level `PreToolUse` guards blocking raw `.pdf` `read_file` calls (with Docling `paper.md` hints), invalid `kvasir-agent_core` `project` paths, and out-of-policy `ka_experiment(action="run")` launches during active cycles, plus a one-shot `Stop` reminder for uncollected Delphi deliverables or unmanaged active cycles.
   - `kvasir-agent_huggingface`: read-only Hugging Face Hub (`https://huggingface.co/mcp?bouquet=files`).
   - `kvasir-agent_paperswithcode`: read-only Papers with Code (`https://paperswithcode.co/mcp`).
   - `kvasir-agent_alphaxiv`: read-only alphaXiv (`https://api.alphaxiv.org/mcp/v1`, mutating tools disabled via `disabledTools`).
2. **AGY-Packaged Skills & Host Contract** (`<project>/.agents/` by default, or bundled inside the plugin directory with `--global-skills`):
   - `references/AGY_HOSTS.md` — Antigravity native subagent & MCP tool contract for Delphi.
   - **Packaged directly from root `skills/`** (single source of truth; `install_agy.py` rewrites links and injects the AGY host binding block at install time — no duplicate copies in git):
     - `skills/kvasir-agent/SKILL.md` — managed experiments and evidence checks.
     - `skills/research-search/SKILL.md` — read-only literature search across alphaXiv, Papers with Code, and Hugging Face MCP servers.
     - `skills/docling/SKILL.md` — academic paper PDF & document reader in an isolated `uv` environment (`bash skills/docling/scripts/setup_env.sh` on demand).
     - `skills/paper-draw/` *(manual-only `/paper-draw`, `disable-model-invocation: true`)* — self-contained multi-artist workflow for LaTeX paper figures & tables; all deterministic scripts (`scripts/`), guides (`references/`), and fonts/reference pool (`assets/`) are installed strictly inside `<project>/.agents/skills/paper-draw/` (never globally). Bootstrap its local venv on demand via `bash <project>/.agents/skills/paper-draw/scripts/setup_env.sh`.
     - `skills/delphi-idea-spark/SKILL.md`, `skills/delphi-ponder-forge/SKILL.md`, `skills/delphi-gestalt-work/SKILL.md` — Delphi workflows bound to Antigravity `call_mcp_tool`, `invoke_subagent`, `define_subagent`, `send_message`, reactive wakeup, and `manage_subagents`.
   - **AGY-specific skill (`antigravity/skills/`)**:
     - `skills/research-cycle/SKILL.md` — bounded sequential research cycle mapped to `ka_research_cycle` + fresh `research`/`self` subagents (differs from Pi's `/research` slash commands + `ka_research_step`).

---

## Agent Install Runbook

Follow these exact steps when a user asks you to install or update Kvasir-agent for Antigravity:

1. **Locate or clone the repository to a permanent directory** (do **not** use `/tmp`, because `mcp_config.json` sets `KVASIR_SOURCE_ROOT` to this checkout):
   - If the user already has a local `Kvasir-agent` checkout, use that absolute path as `<KVASIR_SOURCE_ROOT>`.
   - Otherwise ask where to place it (or default to a permanent local path such as `~/Kvasir-agent`) and run:
     ```sh
     git clone https://github.com/Rycen7822/Kvasir-agent.git <KVASIR_SOURCE_ROOT>
     ```
2. **Verify Python 3.10+ and install dependencies** using the target interpreter (`KVASIR_PYTHON`, default `python3`):
   ```sh
   python3 -c 'import sys, yaml, jsonschema; assert sys.version_info >= (3, 10)'
   ```
   If missing, install into that interpreter:
   ```sh
   python3 -m pip install -e <KVASIR_SOURCE_ROOT>
   ```
3. **Determine target scope and optional credentials**:
   - **Default (recommended, project-scoped skills)**: use the user's active research project absolute path as `<ABS_PROJECT>`. Skills are written to `<ABS_PROJECT>/.agents/skills/` and `<ABS_PROJECT>/.agents/references/AGY_HOSTS.md` without touching unrelated skills.
   - **Global skills (optional)**: pass `--global-skills` instead of `<ABS_PROJECT>` if the user wants all 8 Kvasir skills enabled globally inside `~/.gemini/config/plugins/kvasir-agent/`.
   - **Plugin-only update (optional)**: pass `--plugin-only` to refresh only the MCP plugin bundle.
   - **Optional auth tokens**: if the user provides `ALPHAXIV_API_KEY` or `HF_TOKEN` in the environment, `install_agy.sh` writes `Authorization: Bearer ...` into `mcp_config.json` (mode `0600`). Re-running the installer automatically preserves existing `headers` in `mcp_config.json`. Never invent, log, or commit tokens.
   - **Offline / minimal MCP / hooks (optional)**: pass `--skip-alphaxiv` or `--no-remote-mcp` to restrict remote MCP servers, or `--no-hooks` to skip installing `hooks.json` (and remove an existing one).
   - **Verify & optionally set up the isolated Docling `uv` environment** (required only if the user wants the `docling` skill for local PDF/document parsing):
     - Never install `docling` into the project's main Python env or Kvasir's Python env.
     - Target env path: reuse `<ABS_PROJECT>/.agents/envs/docling` if it already exists; otherwise use `${KVASIR_DOCLING_ENV:-$HOME/.cache/kvasir-agent/docling-env}` (or `--docling-env <PATH>`).
     - Because Docling pulls Python 3.12 + PyTorch (~2–3 GB), either pass `--setup-docling` when the user requested Docling setup, or ask the user before running `bash <KVASIR_SOURCE_ROOT>/skills/docling/scripts/setup_env.sh <DOCLING_ENV>`.
4. **Run the installer**:
   ```sh
   # Project-local skills (recommended)
   bash <KVASIR_SOURCE_ROOT>/scripts/install_agy.sh <ABS_PROJECT>

   # Same, plus create/update the isolated Docling uv environment (requires `uv`)
   bash <KVASIR_SOURCE_ROOT>/scripts/install_agy.sh --setup-docling <ABS_PROJECT>

   # Or global plugin skills (no project path needed)
   bash <KVASIR_SOURCE_ROOT>/scripts/install_agy.sh --global-skills
   ```
   Pass `--python /path/to/python` (or set `KVASIR_PYTHON=/path/to/python`) if `PyYAML`/`jsonschema` live in a virtual or conda environment.
5. **Verify the installation**:
   - Confirm `install_agy.sh` exited `0` and its built-in smoke check verified all 5 core tools (`ka_research_status`, `ka_experiment`, `ka_evidence`, `ka_delphi`, `ka_research_cycle`).
   - Confirm `~/.gemini/config/plugins/kvasir-agent/mcp_config.json` exists with mode `0600` and contains the resolved `KVASIR_SOURCE_ROOT`.
   - Confirm rendered skills and `AGY_HOSTS.md` contain no unrendered `{{KVASIR_SOURCE_ROOT}}` or `<SKILL_DIR>` placeholders.
   - If Docling was set up (or `<ABS_PROJECT>/.agents/envs/docling` already exists), verify it with:
     ```sh
     uv run --project <DOCLING_ENV> docling --version
     uv run --project <DOCLING_ENV> python <KVASIR_SOURCE_ROOT>/skills/docling/scripts/read_paper.py --help
     ```
   - **Never** hand-edit `~/.gemini/config/config.json`. Tell the user they can check or toggle the plugin at `[kvasir-agent](customization://kvasir-agent)` (keyed on the install directory name).
6. **Respect the initialization boundary**:
   - Do **not** run `scripts/init_project.sh` or create `<ABS_PROJECT>/Kvasir-agent/research.yaml` during installation unless the user explicitly asks to initialize research/experiment state.
   - Do **not** modify `AGENTS.md` or `GEMINI.md`.
   - Report the installed plugin path, skill paths, configured MCP servers, verified tool list, and remind the user that a new turn/session will pick up the updated skills and MCP tools.

---

## Manual Quick Install

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .

# Recommended: global MCP plugin + project-local skills in <project>/.agents/
bash scripts/install_agy.sh /absolute/existing/research-project

# Optional: also bootstrap the isolated Docling uv environment (requires `uv`, Python 3.12 + PyTorch)
bash scripts/install_agy.sh --setup-docling /absolute/existing/research-project
```

## Docling Local Environment (Optional)

The `docling` skill uses a **dedicated isolated `uv` environment** (Python 3.12 + `docling` + WSL2 NVIDIA `sitecustomize.py` preload hook) so heavy PDF/PyTorch dependencies never conflict with your research project or Kvasir's core Python environment.

- Pass `--setup-docling` (and optionally `--docling-env /path/to/env`) to `scripts/install_agy.sh`, **or** set it up anytime later via:
  ```sh
  # Default shared location: ~/.cache/kvasir-agent/docling-env (reuses <project>/.agents/envs/docling if present)
  bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh
  uv run --project ~/.cache/kvasir-agent/docling-env docling --version
  ```
- Skip this step if you do not need local PDF/document parsing.

To use a specific Python environment (e.g., conda or `.venv`):

```sh
KVASIR_PYTHON=/path/to/env/bin/python bash scripts/install_agy.sh /absolute/existing/research-project
```

Preview planned writes without touching disk:

```sh
bash scripts/install_agy.sh --dry-run /absolute/existing/research-project
```

---

## Authentication for Remote Research MCP Servers

- **Hugging Face (`kvasir-agent_huggingface`)**: Works anonymously with public rate limits. Export `HF_TOKEN` before running `scripts/install_agy.sh` to add an authenticated `Bearer` header.
- **Papers with Code (`kvasir-agent_paperswithcode`)**: Anonymous read-only access; no token required.
- **alphaXiv (`kvasir-agent_alphaxiv`)**: Requires authentication. Export `ALPHAXIV_API_KEY` before running `scripts/install_agy.sh` (or pass `--skip-alphaxiv` to omit it). Mutating alphaXiv tools stay hidden via `disabledTools`.
- Credentials are written only to `~/.gemini/config/plugins/kvasir-agent/mcp_config.json` with mode `0600` and are never written inside any project repository.

## Updating

Pull the latest `Kvasir-agent` commit and re-run `scripts/install_agy.sh` with the same target:

```sh
cd /absolute/Kvasir-agent
git pull
bash scripts/install_agy.sh /absolute/existing/research-project
```

Re-running updates `plugin.json`, `hooks.json` (unless `--no-hooks`), `bin/{kvasir_mcp.py,cycle_store.py,cycle_workflow.wf,cycle_workflow.py,kvasir_hook.py}`, and the 8 Kvasir skills + `AGY_HOSTS.md` while preserving existing `headers` in `mcp_config.json`, unrelated `.agents/skills/*`, local `paper-draw/.venv` & custom pool PNGs, and existing `<project>/Kvasir-agent/` or `<project>/.kvasir/` data.

## Explicit Project Initialization

Installation never creates research state. When you are ready to run managed experiments (`ka_experiment`), evidence checks (`ka_evidence`), or research cycles (`ka_research_cycle`), explicitly initialize the project once:

```sh
bash /absolute/Kvasir-agent/scripts/init_project.sh /absolute/existing/research-project
```

Delphi workflows (`ka_delphi`) can open their own separate ledger under `<project>/.kvasir/delphi` without running `init_project.sh`. See [ADMIN_CLI.md](ADMIN_CLI.md) for maintenance and migration commands.

## Uninstalling

1. Remove or disable the plugin in Antigravity Customizations (`customization://kvasir-agent`), or remove `~/.gemini/config/plugins/kvasir-agent`.
2. If you used project-local skills, remove `<project>/.agents/references/AGY_HOSTS.md` and the 8 Kvasir skill folders under `<project>/.agents/skills/` (`kvasir-agent`, `research-cycle`, `research-search`, `docling`, `paper-draw`, `delphi-idea-spark`, `delphi-ponder-forge`, `delphi-gestalt-work`).
3. Existing `<project>/Kvasir-agent/` and `<project>/.kvasir/` research data are left intact.
