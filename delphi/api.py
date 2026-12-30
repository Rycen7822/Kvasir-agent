"""Small file/state bridge for native hosts, never a model or agent runner."""
from __future__ import annotations

import fcntl
import importlib
from contextlib import closing, nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

if __package__ in (None, ""):
    _repo_root = str(Path(__file__).resolve().parent.parent)
    if not sys.path or sys.path[0] != _repo_root:
        sys.path.insert(0, _repo_root)

from delphi._workflow_base import atomic_write_json  # noqa: E402


_MAX_INLINE_INPUT_BYTES = 256 * 1024


def read_input(args: dict) -> dict:
    has_inline = "input" in args
    has_path = bool(args.get("input_path"))
    if has_inline and has_path:
        raise ValueError("input and input_path are mutually exclusive")
    if has_inline:
        value = args["input"]
        if not isinstance(value, dict):
            raise ValueError("input must be a JSON object")
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > _MAX_INLINE_INPUT_BYTES:
            raise ValueError("inline input exceeds 256 KiB; use input_path")
        return value
    if not has_path:
        return {}
    value = json.loads(Path(args["input_path"]).expanduser().read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("input_path must contain a JSON object")
    return value


def check_fields(data: dict, allowed: set, required: set = frozenset()) -> None:
    if data.keys() - allowed or required - data.keys():
        raise ValueError(f"Input fields: {', '.join(sorted(allowed))}; required: {', '.join(sorted(required))}")


def text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value


def write_json(path: Path, value) -> None:
    atomic_write_json(path, value)


def templates(directory: Path, examples: dict) -> dict:
    paths = {}
    for action, value in examples.items():
        path = directory / "inputs" / f"{action}.json"
        if not path.exists():
            write_json(path, value)
        paths[action] = str(path)
    return paths


def next_call(args: dict, action: str, **fields) -> dict:
    identity = {key: args[key] for key in ("room_id", "run_id") if key in args}
    return {"name": "ka_delphi", "arguments": {
        "project": args["project"], "workflow": args["workflow"], "action": action,
        **identity, **fields}}


def worker_delivery(instructions: str, output: Path, scratch: Path) -> str:
    scratch.mkdir(parents=True, exist_ok=True)
    return (instructions + f"\n\n# Complete-file delivery\n"
            f"Write the complete research report to {output}. Keep temporary notes in {scratch}. "
            "Read supplied input files in full when needed. For multi-file or large inputs, log per-source "
            f"key findings to {scratch / 'notes.md'} while reading, build {output} in segmented edits "
            "(re-checking notes and sources), and re-read the completed file before finishing so compaction "
            "cannot drop details. NEVER call a file-reading tool directly on raw .pdf binaries (line ranges "
            "do not slice PDFs and multi-MB attachments can overflow context/summarization budgets); read "
            "Docling-parsed Markdown (e.g., docling/paper.md, tables/*.md) or parse via the docling skill first. "
            "Return the absolute output path and a brief summary. "
            "If writing fails, return the complete body. The parent collects and updates state; "
            "use native host tools for research, not Delphi ledger tools. Do not launch more agents.")


def allocated(args: dict, payload: dict, execute) -> dict:
    """Commit reservation before effects; interrupted calls recover the same identities."""
    directory = Path(os.environ["DELPHI_HOME"]) / "mcp"
    directory.mkdir(parents=True, exist_ok=True)
    scope = args.get("room_id", args.get("run_id", ""))
    key = (args["workflow"], args["action"], scope, args["request_id"])
    normalized_args = {k: v for k, v in args.items() if k not in {"input_path", "input"}}
    signature = json.dumps({"arguments": normalized_args, "input": payload}, sort_keys=True, ensure_ascii=False)
    legacy_signature = json.dumps({"arguments": args, "input": payload}, sort_keys=True, ensure_ascii=False)
    with (directory / "allocations.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(sqlite3.connect(directory / "allocations.sqlite3", timeout=30.0)) as conn:
            conn.execute("""create table if not exists allocations (
                workflow text, action text, scope text, request_id text, input_json text,
                identities_json text, result_json text,
                primary key(workflow, action, scope, request_id))""")
            row = conn.execute("select input_json, identities_json, result_json from allocations "
                               "where workflow=? and action=? and scope=? and request_id=?", key).fetchone()
            if row:
                if row[0] not in {signature, legacy_signature}:
                    raise ValueError("request_id already belongs to a different allocation input; use a new request_id")
                identities = json.loads(row[1])
                if row[2]:
                    return {**json.loads(row[2]), "idempotent": True,
                            "retry_note": "Same allocation. Confirm native agent state before dispatching again."}
            else:
                count = len(payload.get("tasks", [])) if args["action"] == "prepare" and args["workflow"] == "ponder_forge" else 1
                identities = {"room_id": "room_" + uuid.uuid4().hex,
                              "run_id": "run_" + uuid.uuid4().hex,
                              "artifact_id": "artifact_" + uuid.uuid4().hex,
                              "task_ids": ["task_" + uuid.uuid4().hex for _ in range(count)],
                              "verdict_id": "pf_verdict_" + uuid.uuid4().hex[:12],
                              "challenge_id": "pf_challenge_" + uuid.uuid4().hex[:12]}
                conn.execute("insert into allocations values(?,?,?,?,?,?,NULL)",
                             (*key, signature, json.dumps(identities)))
                conn.commit()
            result = execute(identities)
            if result.get("ok", True) and result.get("success", True):
                conn.execute("update allocations set result_json=? "
                             "where workflow=? and action=? and scope=? and request_id=?",
                             (json.dumps(result, ensure_ascii=False), *key))
                conn.commit()
            return result


def dispatch_call(args: dict) -> dict:
    from delphi import coordination

    payload = read_input(args)
    component = {"idea_spark": "idea-spark", "ponder_forge": "ponder-forge",
                 "gestalt_work": "gestalt-work"}[args["workflow"]]
    adapter = importlib.import_module(f"delphi.{component}.api")
    if args["action"] == "update" and payload.get("op") in coordination.OPERATIONS:
        adapter.validate({**args, "action": "status"}, {})
        result = coordination.execute(args, payload, dispatch_call)
        return {"ok": True, "workflow": args["workflow"], **result}
    if args["action"] == "status" and payload.get("coordination") is True:
        check_fields(payload, {"coordination", "after_seq"})
        adapter.validate(args, {})
        return {"ok": True, "workflow": args["workflow"],
                "coordination": coordination.Handoffs(args).status(payload.get("after_seq"), args.get("limit", 20))}
    payload = coordination.role_input(args, payload)
    adapter.validate(args, payload)
    with coordination.native_guard(args) if args["action"] == "record" else nullcontext():
        if (args["workflow"] != "gestalt_work" and args["action"] in {"open", "prepare", "verify"}) or (
            args["workflow"] in {"idea_spark", "ponder_forge"} and args["action"] == "update" and args.get("request_id")
        ):
            result = allocated(args, payload, lambda ids: adapter.dispatch(args, payload, ids))
        else:
            result = adapter.dispatch(args, payload, {})
        result = coordination.capture(args, payload, result)
    if args["action"] == "open":
        bound = {**args, **{key: result[key] for key in ("room_id", "run_id") if key in result}}
        result["coordination_templates"] = coordination.contracts(bound)
    elif args["action"] == "status":
        result["coordination"] = coordination.Handoffs(args).status(None, args.get("limit", 20))
    return {"ok": True, "workflow": args["workflow"], **result}


def dispatch_checked(args: dict) -> dict:
    from jsonschema import Draft202012Validator
    from kvasir_agent.api import definition
    from kvasir_agent.services.delphi import validate_arguments

    error = next(Draft202012Validator(definition("ka_delphi")["inputSchema"]).iter_errors(args), None)
    if error:
        raise ValueError(f"Invalid tool arguments ({error.validator})")
    return dispatch_call({**args, "project": str(validate_arguments(args))})


def main() -> None:
    try:
        print(json.dumps(dispatch_call(json.load(sys.stdin)), ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error_type": "invalid_input", "error": str(exc)[:400]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
