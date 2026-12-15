# Install for Pi

Requires Pi 1.3.0 or newer, Node.js 22.19+, Linux (or WSL2), Python 3.10+, PyYAML and jsonschema. Python retains the existing process identity and file-lock implementation; Windows native execution is not supported. Run Python dependency installation with the interpreter selected by `KVASIR_PYTHON` (default `python3`).

For **Antigravity (AGY)** installation instead of Pi, see [INSTALL_AGY.md](INSTALL_AGY.md).

---

## Agent Install Runbook

Follow these exact steps when a user asks you to install or update Kvasir-agent for Pi:

1. **Locate or clone the repository to a permanent directory** (do **not** use `/tmp`, because Pi registers a project-local link to this checkout):
   - If the user already has a local `Kvasir-agent` checkout, use that absolute path as `<KVASIR_SOURCE_ROOT>`.
   - Otherwise ask where to place it (or default to a permanent local path such as `~/Kvasir-agent`) and run:
     ```sh
     git clone https://github.com/Rycen7822/Kvasir-agent.git <KVASIR_SOURCE_ROOT>
     ```
2. **Verify prerequisites** (`pi`, Node.js 22.19+, Python 3.10+ with `PyYAML` and `jsonschema`):
   ```sh
   command -v pi && node -v
   python3 -c 'import sys, yaml, jsonschema; assert sys.version_info >= (3, 10)'
   ```
   If Python dependencies are missing, install into the interpreter selected by `KVASIR_PYTHON` (default `python3`):
   ```sh
   python3 -m pip install -e <KVASIR_SOURCE_ROOT>
   ```
3. **Register the Pi package in the target research project** (`<ABS_PROJECT>` must be an existing absolute directory):
   ```sh
   bash <KVASIR_SOURCE_ROOT>/scripts/install_pi.sh <ABS_PROJECT>
   ```
4. **Verify package health** (read-only; creates no project state):
   ```sh
   python3 <KVASIR_SOURCE_ROOT>/scripts/doctor.py
   ```
   Confirm `"ok": true` and all 4 domain tools (`ka_research_status`, `ka_experiment`, `ka_evidence`, `ka_delphi`) with `"problems": []`.
5. **Optional — set up the isolated Docling `uv` environment** (required only if the user wants `/skill:docling` for local PDF/document parsing):
   - Do **not** install `docling` into the project's main Python environment or Kvasir's own Python environment.
   - Check if `<ABS_PROJECT>/.agents/envs/docling` already exists; otherwise use `${KVASIR_DOCLING_ENV:-$HOME/.cache/kvasir-agent/docling-env}` (shared across projects, keeping git repos clean).
   - If the user asked for Docling setup (or confirm first if they didn't mention it, since it downloads PyTorch + Docling ~2–3 GB), verify `command -v uv` and run:
     ```sh
     bash <KVASIR_SOURCE_ROOT>/skills/docling/scripts/setup_env.sh <DOCLING_ENV>
     uv run --project <DOCLING_ENV> docling --version
     uv run --project <DOCLING_ENV> python <KVASIR_SOURCE_ROOT>/skills/docling/scripts/read_paper.py --help
     ```
6. **Respect the initialization boundary & hand back**:
   - Do **not** run `scripts/init_project.sh` or create `<ABS_PROJECT>/Kvasir-agent/research.yaml` unless the user explicitly asks to initialize research state.
   - Do **not** modify `AGENTS.md` or global Pi settings.
   - Remind the user to open a new Pi process in `<ABS_PROJECT>` so Pi loads the registered extensions and skills.

---

## Existing checkout

```sh
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_pi.sh /absolute/existing/research-project
cd /absolute/existing/research-project
pi
```

The installer uses `pi install -l --approve` (trusting project-local files for that explicit command) to register this checkout in that project's `.pi/settings.json`. It removes only the project's previous `kvasir-agent` MCP registration if one exists. Other servers and global host settings are preserved. `scripts/install.sh` delegates to the same installer. Pi loads the thin `extensions/kvasir.ts` entry and the root `skills/` directory. SDK packages are supplied by Pi at runtime; `npm ci` is for development checks.

Open a new Pi process after installation or update. Four domain tools are available normally; the research decision tool is inactive until `/research start`. Use `/skill:kvasir-agent`, `/skill:research-cycle`, `/skill:research-search`, `/skill:docling`, `/skill:delphi-idea-spark`, `/skill:delphi-ponder-forge` or `/skill:delphi-gestalt-work` as needed. Delphi uses the native delegation capability installed in the host; this package does not install another agent harness.

## Hugging Face MCP

The package registers the official `https://huggingface.co/mcp?bouquet=files` server with deferred exposure. Metis/Pi supplies MCP, `tool_search` and `codemode` in the main session; research executors load the same registration explicitly while critics remain read-only. The `files` preset supports anonymous public reads with rate limits. Set `HF_TOKEN` in the environment before starting Pi for authenticated Hub reads; KV does not write the token to disk or start a local server.

The registration is shipped as `mcp/huggingface.ts`, so normal package installation and `pi update --extensions` update it together with KV. For a project-local installation, run `pi update --extensions --approve` so Pi includes the trusted local package. Open a new Pi process after updating. No install script edits `mcp.json` or OAuth credentials. A user or project `mcp.json` entry named `huggingface` takes precedence, allowing an explicit OAuth or tool-selection policy without being overwritten by KV updates.

## Papers with Code MCP

The package also registers `https://paperswithcode.co/mcp` as `paperswithcode` with deferred exposure. It provides anonymous read-only access to papers, implementations, tasks, methods, conferences, organizations, frameworks and benchmarks; no token is required. It follows the same package install/update lifecycle and main-session/executor discovery model as Hugging Face, while critics remain read-only.

## alphaXiv MCP

The package registers `https://api.alphaxiv.org/mcp/v1` as `alphaxiv`. Unlike the other research servers, alphaXiv requires authentication. Set `ALPHAXIV_API_KEY` before starting Pi for headless or SDK worker use, or use the client's interactive OAuth flow. You can instead merge a literal key into `~/.pi/agent/auth.json`; the environment variable takes precedence:

```json
{
  "alphaxiv": { "type": "api_key", "key": "<your-key>" }
}
```

Keep this file private and do not commit it. KV reads but never writes the key. Only the documented read-only research, researcher, library and notes tools are exposed through deferred discovery; follow, library mutation, metadata editing, upload and publishing tools stay hidden by default. Package updates and user `mcp.json` overrides follow the same lifecycle as the other MCP registrations.

## Docling Local Environment (Optional)

`/skill:docling` parses local academic PDFs and office/web documents into Markdown, tables, LaTeX formulas, and extracted figures. Because Docling requires Python 3.12 and PyTorch, it runs in a **separate isolated `uv` environment** rather than Kvasir's main Python environment (and includes `sitecustomize.py` to keep WSL2 NVIDIA driver libraries consistent on newer GPUs).

```sh
# Requires uv (https://docs.astral.sh/uv/); defaults to ~/.cache/kvasir-agent/docling-env
bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh

# Or install into a specific project-local env directory:
bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh /absolute/project/.agents/envs/docling

# Verify
uv run --project ~/.cache/kvasir-agent/docling-env docling --version
```

Skip this step if you do not need local PDF parsing; core Kvasir tools and Delphi do not require Docling.

## Project creation and old installations

Installation creates no evidence project, starts no research, and adds no AGENTS.md or global prompt. Create evidence state explicitly using the [manual command](ADMIN_CLI.md), then use `/research start` if a bounded research loop is desired. Delphi's explicit open operation can create its own separate workflow ledger.

The retired Codex plugin and legacy Pi MCP server entrypoints have been removed. Uninstall the old Codex plugin through Codex's plugin manager. For a previous global Pi MCP installation, explicitly run `pi mcp remove kvasir-agent`; the project installer does not edit global settings. (Antigravity uses its own dedicated plugin adapter in `antigravity/`; see [INSTALL_AGY.md](INSTALL_AGY.md).) The four core tool names, existing experiment identities and Delphi data stay the same. See [migration](TOOL_MIGRATION.md).

## Development

```sh
python3 -m pip install -e '.[dev]'
npm ci
npm run check
npm test
python3 -m pytest -q tests
python3 scripts/doctor.py
```
