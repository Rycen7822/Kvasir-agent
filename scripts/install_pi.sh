#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || "$1" != /* || ! -d "$1" ]]; then
  echo 'Usage: bash scripts/install_pi.sh /absolute/existing/project' >&2
  exit 2
fi
plugin_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
python_bin="${KVASIR_PYTHON:-python3}"
"$python_bin" -c 'import jsonschema, yaml'
command -v pi >/dev/null
cd -- "$1"
# The explicit installer invocation authorizes this project-local package write.
pi install "$plugin_dir" -l --approve
# Pi owns settings writes. Retire only this project's former server registration.
if [[ -f .pi/mcp.json ]]; then
  has_old="$("$python_bin" -c 'import json; print("yes" if "kvasir-agent" in json.load(open(".pi/mcp.json")).get("mcpServers", {}) else "no")')"
  if [[ "$has_old" == yes ]]; then
    pi mcp remove kvasir-agent -l
  fi
fi
printf 'Open a new Pi process in %s to load Kvasir-agent. Research state is created only by explicit maintenance.\n' "$PWD"
