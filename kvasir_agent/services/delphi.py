"""Project-bound Delphi calls; each component executes in an isolated process."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

_FIELDS = {
    "idea_spark": {
        "open": ({"goal", "request_id"}, {"mode", "input_path"}),
        "status": ({"room_id"}, {"limit", "input_path"}),
        "prepare": ({"room_id", "agent_id", "input_path", "request_id"}, {"role"}),
        "collect": ({"room_id", "receipt_paths"}, {"request_id"}),
        "update": ({"room_id", "input_path"}, {"request_id"}),
        "finish": ({"room_id", "input_path"}, set()),
    },
    "ponder_forge": {
        "open": ({"goal", "request_id"}, {"effort", "input_path"}),
        "status": ({"run_id"}, {"task_id", "limit", "input_path"}),
        "update": ({"run_id", "input_path", "request_id"}, set()),
        "plan": ({"run_id", "input_path"}, set()),
        "prepare": ({"run_id", "input_path", "request_id"}, set()),
        "record": ({"run_id", "task_id", "status"}, {"host_agent_id"}),
        "collect": ({"run_id"}, {"task_id", "file_path", "receipt_paths", "input_path", "status", "request_id"}),
        "verify": ({"run_id", "input_path", "request_id"}, set()),
        "finish": ({"run_id", "file_path"}, {"status", "input_path"}),
    },
    "gestalt_work": {
        "open": ({"goal", "request_id"}, {"mode", "input_path"}),
        "status": ({"run_id"}, {"limit", "input_path"}),
        "prepare": ({"run_id", "agent_id", "request_id"}, {"input_path"}),
        "record": ({"run_id", "agent_id", "status", "request_id"}, {"host_agent_id"}),
        "update": ({"run_id", "input_path", "request_id"}, {"limit"}),
        "collect": ({"run_id", "receipt_paths", "request_id"}, {"limit"}),
        "finish": ({"run_id", "file_path", "request_id"}, {"status", "input_path", "limit"}),
    },
}


def validate_arguments(args: dict) -> Path:
    workflow, action = args["workflow"], args["action"]
    if action not in _FIELDS[workflow]:
        raise ValueError(f"{workflow} supports: {', '.join(_FIELDS[workflow])}.")
    required, optional = _FIELDS[workflow][action]
    missing = required - args.keys()
    extra = args.keys() - required - optional - {"project", "workflow", "action"}
    if missing or extra:
        raise ValueError(f"Required: {', '.join(sorted(required))}. Unused: {', '.join(sorted(extra))}.")
    if action == "collect" and workflow == "ponder_forge":
        batch = "receipt_paths" in args
        if (batch and set(args) & {"task_id", "file_path", "input_path", "status"}) or (
            not batch and not {"task_id", "file_path"}.issubset(args)
        ):
            raise ValueError("Collect requires receipt_paths, or task_id + file_path with optional metadata input_path/status.")
    project = Path(args["project"]).expanduser()
    if not project.is_absolute() or not project.is_dir():
        raise ValueError("project must be an existing absolute directory.")
    return project.resolve()


def call_delphi(args: dict) -> dict:
    try:
        project = validate_arguments(args)
    except ValueError as exc:
        return {"ok": False, "error_type": "invalid_arguments", "error": str(exc)}
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "DELPHI_HOME": str(project / ".kvasir" / "delphi"),
           "PYTHONPATH": str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""),
           "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run([sys.executable, "-m", "delphi.mcp"],
                              input=json.dumps({**args, "project": str(project)}),
                              cwd=project, env=env, capture_output=True, text=True, timeout=60)
        if proc.returncode:
            return {"ok": False, "error_type": "state_error", "error": "Delphi worker bridge failed; inspect project state before retrying."}
        return json.loads(proc.stdout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error_type": "timeout", "error": "State operation timed out. Query status and reuse the same allocation request_id."}
