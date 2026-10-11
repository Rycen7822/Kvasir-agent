"""Explicit fallback to the same Gestalt-Work contracts, without host hooks."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from delphi.mcp import dispatch_checked  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gestalt-Work: same operations as ka_delphi")
    parser.add_argument("command", choices=("call",))
    parser.add_argument("--json-file", required=True, help="Complete ka_delphi arguments, including absolute project")
    args = parser.parse_args(argv)
    try:
        data = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("workflow") != "gestalt_work":
            raise ValueError("Use workflow=gestalt_work")
        result = dispatch_checked(data)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        result = {"ok": False, "error_type": "invalid_input", "error": str(exc)[:400]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
