"""Explicit fallback to the same Gestalt-Work contracts, without host hooks."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from jsonschema import Draft202012Validator  # noqa: E402
from delphi.mcp import check_fields, dispatch_call  # noqa: E402
from kvasir_agent.mcp.public_tools import definition  # noqa: E402
from kvasir_agent.services.delphi import _FIELDS  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gestalt-Work: same operations as ka_delphi")
    parser.add_argument("command", choices=("call",))
    parser.add_argument("--json-file", required=True, help="Complete ka_delphi arguments, including absolute project")
    args = parser.parse_args(argv)
    try:
        data = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
        error = next(Draft202012Validator(definition("ka_delphi")["inputSchema"]).iter_errors(data), None)
        if error:
            raise ValueError(f"Invalid tool arguments ({error.validator})")
        if data["workflow"] != "gestalt_work" or data["action"] not in _FIELDS["gestalt_work"]:
            raise ValueError("Use workflow=gestalt_work and a supported action")
        required, optional = _FIELDS["gestalt_work"][data["action"]]
        check_fields(data, required | optional | {"project", "workflow", "action"},
                     required | {"project", "workflow", "action"})
        project = Path(data["project"]).expanduser()
        if not project.is_absolute() or not project.is_dir():
            raise ValueError("project must be an existing absolute directory")
        data["project"] = str(project.resolve())
        result = dispatch_call(data)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        result = {"ok": False, "error_type": "invalid_input", "error": str(exc)[:400]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
