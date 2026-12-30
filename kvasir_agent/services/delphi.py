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


_MAX_INLINE_INPUT_BYTES = 256 * 1024


def validate_arguments(args: dict) -> Path:
    workflow, action = args["workflow"], args["action"]
    if action not in _FIELDS[workflow]:
        raise ValueError(f"{workflow} supports: {', '.join(_FIELDS[workflow])}.")
    required, optional = _FIELDS[workflow][action]
    needs_input = "input_path" in required
    accepts_input = needs_input or "input_path" in optional
    effective_required = required - {"input_path"}
    effective_optional = optional | ({"input_path", "input"} if accepts_input else set())
    missing = effective_required - args.keys()
    extra = args.keys() - effective_required - effective_optional - {"project", "workflow", "action"}
    if missing or extra:
        raise ValueError(f"Required: {', '.join(sorted(required))}. Unused: {', '.join(sorted(extra))}.")
    if accepts_input:
        has_path = "input_path" in args
        has_inline = "input" in args
        if has_path and has_inline:
            raise ValueError("input and input_path are mutually exclusive.")
        if needs_input and not (has_path or has_inline):
            raise ValueError(f"Required: {', '.join(sorted(required))} (or input).")
        if has_inline:
            if not isinstance(args["input"], dict):
                raise ValueError("input must be a JSON object.")
            try:
                encoded = json.dumps(args["input"], ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise ValueError("input must be a valid JSON object.") from exc
            if len(encoded) > _MAX_INLINE_INPUT_BYTES:
                raise ValueError("Inline input exceeds 256 KiB; use input_path.")
    if action == "collect" and workflow == "ponder_forge":
        batch = "receipt_paths" in args
        if (batch and set(args) & {"task_id", "file_path", "input_path", "input", "status"}) or (
            not batch and not {"task_id", "file_path"}.issubset(args)
        ):
            raise ValueError("Collect requires receipt_paths, or task_id + file_path with optional metadata input/input_path/status.")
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
    extra_py = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p) != Path(".")]
    env = {**os.environ, "DELPHI_HOME": str(project / ".kvasir" / "delphi"),
           "PYTHONPATH": os.pathsep.join([str(root), *extra_py]),
           "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [sys.executable, *(["-P"] if sys.version_info >= (3, 11) else []), str(root / "delphi" / "api.py")]
    try:
        proc = subprocess.run(cmd,
                              input=json.dumps({**args, "project": str(project)}),
                              cwd=project, env=env, capture_output=True, text=True, timeout=60)
        if proc.returncode:
            return {"ok": False, "error_type": "state_error", "error": "Delphi worker bridge failed; inspect project state before retrying."}
        return json.loads(proc.stdout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error_type": "timeout", "error": "State operation timed out. Query status and reuse the same allocation request_id."}
