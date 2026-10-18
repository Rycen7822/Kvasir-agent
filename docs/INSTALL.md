# Install for Pi

Requires Pi 1.3.0 or newer, Node.js 22.19+, Linux, Python 3.10+, PyYAML and jsonschema. Python retains the existing process identity and file-lock implementation; Windows native execution is not supported. Run Python dependency installation with the interpreter selected by `KVASIR_PYTHON` (default `python3`).

## Existing checkout

```sh
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_pi.sh /absolute/existing/research-project
cd /absolute/existing/research-project
pi
```

The installer uses `pi install -l --approve` (trusting project-local files for that explicit command) to register this checkout in that project's `.pi/settings.json`. It removes only the project's previous `kvasir-agent` MCP registration if one exists. Other servers and global host settings are preserved. `scripts/install.sh` delegates to the same installer. Pi loads the thin `extensions/kvasir.ts` entry and the root `skills/` directory. SDK packages are supplied by Pi at runtime; `npm ci` is for development checks.

Open a new Pi process after installation or update. Four domain tools are available normally; the research decision tool is inactive until `/research start`. Use `/skill:kvasir-agent`, `/skill:research-cycle`, `/skill:delphi-idea-spark`, `/skill:delphi-ponder-forge` or `/skill:delphi-gestalt-work` as needed. Delphi uses the native delegation capability installed in the host; this package does not install another agent harness.

## Project creation and old installations

Installation creates no evidence project, starts no research, and adds no AGENTS.md or global prompt. Create evidence state explicitly using the [manual command](ADMIN_CLI.md), then use `/research start` if a bounded research loop is desired. Delphi's explicit open operation can create its own separate workflow ledger.

Codex plugin and MCP server entrypoints have been removed. Uninstall the old Codex plugin through Codex's plugin manager. For a previous global Pi MCP installation, explicitly run `pi mcp remove kvasir-agent`; the project installer does not edit global settings. The four tool names, existing experiment identities and Delphi data stay the same. See [migration](TOOL_MIGRATION.md).

## Development

```sh
python3 -m pip install -e '.[dev]'
npm ci
npm run check
npm test
python3 -m pytest -q tests
python3 scripts/doctor.py
```
