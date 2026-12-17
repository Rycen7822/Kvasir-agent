#!/usr/bin/env bash
set -euo pipefail

# Bootstrap or update the isolated virtual environment inside the paper-draw skill directory.
# Scripts and dependencies stay strictly local to this skill (never installed globally).
# Usage: bash skills/paper-draw/scripts/setup_env.sh [TARGET_VENV_DIR]
skill_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
venv_dir="${1:-${PAPER_DRAW_ENV:-$skill_dir/.venv}}"
req_file="$skill_dir/env_template/requirements.txt"

if command -v uv >/dev/null 2>&1; then
  uv venv "$venv_dir" --allow-existing
  uv pip install --python "$venv_dir/bin/python" -r "$req_file"
else
  python3 -m venv "$venv_dir"
  "$venv_dir/bin/pip" install --upgrade pip
  "$venv_dir/bin/pip" install -r "$req_file"
fi

chrome_bin="${CHROME:-}"
if [[ -z "$chrome_bin" ]]; then
  for cand in google-chrome google-chrome-stable chromium chromium-browser chrome microsoft-edge \
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    "/Applications/Chromium.app/Contents/MacOS/Chromium"; do
    if command -v "$cand" >/dev/null 2>&1 || [[ -x "$cand" ]]; then
      chrome_bin="$cand"
      break
    fi
  done
fi

latex_bin=""
for cand in tectonic latexmk; do
  if command -v "$cand" >/dev/null 2>&1; then
    latex_bin="$cand"
    break
  fi
done

printf 'paper-draw isolated env ready: %s\n' "$venv_dir/bin/python"
printf '  chrome/chromium: %s\n' "${chrome_bin:-MISSING (install Chrome/Chromium or set CHROME=/path/to/chrome)}"
printf '  latex compiler : %s\n' "${latex_bin:-MISSING (install tectonic or latexmk for tables and onpage previews)}"
