#!/usr/bin/env python3
"""Check the Pi package and Python engine without initializing project state."""
import json
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def main():
    problems, names = [], []
    try:
        from kvasir_agent.api import tools_list_payload
        names = [item["name"] for item in tools_list_payload()["tools"]]
        package = json.loads((ROOT / "package.json").read_text())
        for relative in package["pi"]["extensions"]:
            if not (ROOT / relative).is_file():
                problems.append(f"Missing extension: {relative}")
    except (ImportError, OSError, ValueError, KeyError) as exc:
        problems.append(str(exc)[:240])
    print(json.dumps({"ok": not problems, "tools": names, "problems": problems,
                      "entrypoint": "extensions/kvasir.ts", "maintenance_entrypoint": "scripts/ka_admin.py"}))
    return int(bool(problems))

if __name__ == "__main__":
    raise SystemExit(main())
