#!/usr/bin/env bash
set -euo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_bin="${KVASIR_PYTHON:-python3}"
exec "$python_bin" "$script_dir/install_agy.py" "$@"
