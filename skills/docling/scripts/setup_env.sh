#!/usr/bin/env bash
set -euo pipefail

# Bootstrap or update the isolated uv environment for the Docling skill
# without polluting the main project environment or the Kvasir-agent git checkout.
# Usage: bash skills/docling/scripts/setup_env.sh [TARGET_ENV_DIR]
skill_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
env_dir="${1:-${KVASIR_DOCLING_ENV:-$HOME/.cache/kvasir-agent/docling-env}}"

command -v uv >/dev/null || {
  echo "Error: 'uv' is required to create the isolated Docling environment (https://docs.astral.sh/uv/)." >&2
  exit 2
}

mkdir -p "$env_dir"
cp "$skill_dir/env_template/pyproject.toml" "$env_dir/pyproject.toml"
cp "$skill_dir/env_template/sitecustomize.py" "$env_dir/sitecustomize.py"
uv sync --project "$env_dir"
printf 'Docling isolated uv environment ready at: %s\n' "$env_dir"
