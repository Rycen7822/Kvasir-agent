"""Host-neutral entry point for Delphi's existing component CLIs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Delphi native-host CLI")
    parser.add_argument("--state-dir", required=True,
                        help="Shared absolute project state directory; pass it to every worker.")
    parser.add_argument("component", choices=("idea-spark", "ponder-forge", "gestalt-work", "call"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    state = Path(args.state_dir).expanduser().resolve()
    env = os.environ.copy()
    env["DELPHI_HOME"] = str(state)
    if args.component == "call":
        call = argparse.ArgumentParser(description="Same arguments as ka_delphi for any workflow")
        call.add_argument("--json-file", required=True)
        request = call.parse_args(args.args)
        repo_root = str(Path(__file__).resolve().parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from delphi.api import dispatch_checked
        prev_delphi_home = os.environ.get("DELPHI_HOME")
        os.environ["DELPHI_HOME"] = str(state)
        try:
            result = dispatch_checked(json.loads(Path(request.json_file).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
            result = {"ok": False, "error_type": "invalid_input", "error": str(exc)[:400]}
        finally:
            if prev_delphi_home is None:
                os.environ.pop("DELPHI_HOME", None)
            else:
                os.environ["DELPHI_HOME"] = prev_delphi_home
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] and result.get("success", True) else 1
    component = Path(__file__).resolve().parent / args.component / "cli.py"
    # Replace this bridge: isolate imports and preserve stdin/inherited payload FDs.
    os.execve(sys.executable, [sys.executable, str(component), *args.args], env)


if __name__ == "__main__":
    raise SystemExit(main())
