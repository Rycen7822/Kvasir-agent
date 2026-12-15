"""Small, explicit contracts for DeLM-style cooperation on ka_delphi."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import uuid

from delphi.api import check_fields, next_call, templates, text
from .store import GestaltStore


POLICY = Path(__file__).with_name("policy.md")
_OPERATIONS = {
    "create": ({"op", "title"}, {"agent_id", "description", "output_scope", "depends_on"}),
    "reserve": ({"op", "agent_id", "title"}, {"description", "output_scope", "depends_on"}),
    "batch": ({"op", "items"}, {"agent_id"}),
    "dependencies": ({"op", "task_id", "depends_on"}, {"agent_id"}),
    "claim": ({"op", "agent_id", "task_id"}, set()),
    "release": ({"op", "agent_id", "task_id", "claim_version"}, set()),
    "note": ({"op", "agent_id", "kind", "summary"}, {"task_id", "details", "paths", "limitations"}),
    "done": ({"op", "agent_id", "task_id", "claim_version", "summary"}, {"details", "paths", "limitations"}),
    "apply": ({"op", "agent_id", "publication_id"}, {"paths"}),
}


def _identifier(value, label: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError(f"{label} must be a short ASCII identity")


def _integer(value, label: str, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be an integer from {low} to {high}")


def _strings(value, label: str, count: int = 20, size: int = 1024) -> None:
    if (not isinstance(value, list) or len(value) > count or
            any(not isinstance(item, str) or not item.strip() or len(item) > size for item in value) or
            len(value) != len(set(value))):
        raise ValueError(f"{label} must contain at most {count} distinct nonempty strings")


def validate(args: dict, payload: dict) -> None:
    action = args["action"]
    if action == "open":
        text(args["goal"], "goal")
        if args.get("mode", "async_collaboration") != "async_collaboration":
            raise ValueError("Gestalt-Work supports mode=async_collaboration")
        check_fields(payload, {"worker_count"})
        if type(payload.get("worker_count", 2)) is not int or payload.get("worker_count", 2) not in {2, 4}:
            raise ValueError("worker_count must be 2 or 4")
        return
    store = GestaltStore(args["project"])
    store.run(args["run_id"])
    if "agent_id" in args:
        _identifier(args["agent_id"], "agent_id")
        if args["agent_id"] == "parent":
            raise ValueError("parent is reserved; use an execution worker identity")
    if action == "prepare":
        check_fields(payload, {"followup_of", "task", "role_path", "role_text"})
        if "followup_of" in payload:
            _identifier(payload["followup_of"], "followup_of")
        for key in ("task", "role_path"):
            if key in payload:
                text(payload[key], key)
    elif action == "record":
        check_fields(payload, set())
        if args["status"] not in {"started", "ended", "failed", "cancelled", "not_started"}:
            raise ValueError("Record started/ended/failed/cancelled/not_started from actual host outcomes")
        if args["status"] == "started":
            text(args.get("host_agent_id"), "host_agent_id")
        elif "host_agent_id" in args:
            raise ValueError("Terminal record uses the already bound host identity")
    elif action == "status":
        if "publication_id" in payload:
            check_fields(payload, {"publication_id", "paths", "offset", "max_bytes"})
            _identifier(payload["publication_id"], "publication_id")
            if "paths" in payload:
                _strings(payload["paths"], "paths")
            _integer(payload.get("offset", 0), "offset", 0, 2**63 - 1)
            _integer(payload.get("max_bytes", 8192), "max_bytes", 1, 32768)
        else:
            check_fields(payload, {"after_seq", "task_offset"})
            for key in payload:
                _integer(payload[key], key, 0, 2**63 - 1)
    elif action == "update":
        operation = payload.get("op")
        if operation not in _OPERATIONS:
            raise ValueError("Update op: " + ", ".join(_OPERATIONS))
        required, optional = _OPERATIONS[operation]
        check_fields(payload, required | optional, required)
        if operation == "batch":
            items = payload["items"]
            if not isinstance(items, list) or not 1 <= len(items) <= 100:
                raise ValueError("Task batch requires 1 to 100 items")
            names = set()
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("Each task batch item must be an object")
                check_fields(item, {"id", "title", "description", "output_scope", "depends_on"}, {"id", "title"})
                _identifier(item["id"], "item id")
                if item["id"] in names:
                    raise ValueError("Batch item ids must be distinct")
                names.add(item["id"])
                validate(args, {"op": "create", **{key: value for key, value in item.items() if key != "id"}})
        for key in ("agent_id", "task_id", "publication_id"):
            if key in payload:
                _identifier(payload[key], key)
        if "claim_version" in payload:
            _integer(payload["claim_version"], "claim_version", 1, 2**63 - 1)
        for key, bound in (("title", 200), ("description", 8000), ("summary", 1600),
                           ("details", 100000), ("limitations", 2000)):
            if key in payload and (not isinstance(payload[key], str) or len(payload[key]) > bound):
                raise ValueError(f"{key} must be text of at most {bound} characters")
        for key in ("title", "summary"):
            if key in payload:
                text(payload[key], key)
        if "kind" in payload and payload["kind"] not in {"FACT", "FAIL", "DONE"}:
            raise ValueError("Publication kind is FACT, FAIL or DONE")
        for key in ("paths", "output_scope", "depends_on"):
            if key in payload:
                _strings(payload[key], key)
        if operation == "done":
            payload["kind"] = "DONE"
    elif action == "collect":
        check_fields(payload, set())
    elif action == "finish":
        check_fields(payload, {"reason"})
        if args.get("status", "completed") not in {"completed", "partial", "stopped"}:
            raise ValueError("Finish status is completed, partial or stopped")
        if args.get("status", "completed") != "completed":
            text(payload.get("reason"), "reason")


def _contracts(store: GestaltStore, run_id: str, agent_id: str) -> dict:
    base = {"agent_id": agent_id}
    return templates(store.directory(run_id) / "workers" / agent_id, {
        "create": {"op": "create", **base, "title": "Required work", "description": "Scope and deliverable", "output_scope": []},
        "reserve": {"op": "reserve", **base, "title": "Required work", "description": "Scope and deliverable", "output_scope": []},
        "claim": {"op": "claim", **base, "task_id": "TASK_ID"},
        "batch": {"op": "batch", "items": [{"id": "source", "title": "Prepare inputs"},
                  {"id": "analysis", "title": "Analyze inputs", "depends_on": ["source"]}]},
        "dependencies": {"op": "dependencies", "task_id": "TASK_ID", "depends_on": []},
        "release": {"op": "release", **base, "task_id": "TASK_ID", "claim_version": 1},
        "note": {"op": "note", **base, "kind": "FACT", "summary": "Useful finding, basis and applicability", "limitations": "", "paths": []},
        "done": {"op": "done", **base, "task_id": "TASK_ID", "claim_version": 1, "summary": "Reusable completed contribution", "paths": []},
        "apply": {"op": "apply", **base, "publication_id": "PUBLICATION_ID"},
        "read": {"after_seq": 0, "task_offset": 0},
        "expand": {"publication_id": "PUBLICATION_ID", "paths": [], "offset": 0, "max_bytes": 8192},
    })


def _instructions(args: dict, worker: dict, inputs: dict) -> str:
    run = GestaltStore(args["project"]).run(args["run_id"])
    directions = (["Split the original task into actionable work; create tasks, then claim one.",
                   "Investigate environment/input assumptions while the initial split appears; then claim required work."]
                  if run["worker_count"] == 2 else [
                      "Make the initial actionable task split, then claim one task.",
                      "Investigate environment, inputs and reproducibility assumptions.",
                      "Identify reusable components and interfaces; publish useful contracts early.",
                      "Investigate a concrete design uncertainty that can unlock implementation."])
    call = {"project": args["project"], "workflow": "gestalt_work", "run_id": args["run_id"],
            "action": "update", "request_id": "NEW_REQUEST_ID", "input_path": inputs["note"]}
    return (f"# Gestalt-Work: {worker['agent_id']}\n\nOriginal task:\n{run['goal']}\n\n"
            + POLICY.read_text(encoding="utf-8")
            + f"\nInitial direction: {directions[worker['ordinal'] - 1]} This is a starting direction, not a permanent role.\n"
            + f"\nShared source project: {args['project']}\nPrivate workspace: {worker['workspace']}\n"
            + f"Scratch notes: {worker['scratch']}\nComplete contribution: {worker['file_path']}\n"
            + f"\nNative tool mutation example: {json.dumps(call, ensure_ascii=False)}\n"
            + f"Input templates directory: {Path(inputs['note']).parent}\n"
            + f"Template files: {', '.join(Path(path).name for path in inputs.values())}\n"
            + "Use status on the same project/workflow/run. For incremental reads or expansion, use the read/expand template as input_path. "
            "For update choose and edit the matching template. Give every new mutation a fresh request_id; reuse it only for an uncertain retry of that exact input. "
            "Fallback call JSON and exact CLI command are supplied separately. Do not launch more agents. "
            f"For heavy multi-file reads, log working notes to {Path(worker['scratch']) / 'notes.md'} and write "
            "deliverables in segmented edits; NEVER read raw .pdf binaries directly with file-reading tools "
            "(use Docling-parsed Markdown instead). "
            "Return the absolute complete-contribution path and a brief summary. If writing fails, return the complete body for parent collection.\n")


def _collect(store: GestaltStore, args: dict) -> dict:
    store.reserve_collection(args["run_id"], args["request_id"], args["receipt_paths"])
    deliveries = []
    for name in args["receipt_paths"]:
        try:
            receipt = json.loads(Path(name).read_text(encoding="utf-8"))
            if (not isinstance(receipt, dict) or receipt.get("version") != 1 or
                    receipt.get("workflow") != "gestalt_work" or receipt.get("project") != str(store.project) or
                    receipt.get("run_id") != args["run_id"]):
                raise ValueError("Receipt belongs to another project or run")
            worker = store.worker(args["run_id"], receipt["agent_id"])
            if Path(name).resolve() != Path(worker["receipt_path"]) or receipt.get("file_path") != worker["file_path"]:
                raise ValueError("Receipt does not match the prepared file identity")
            result = store.collect(args["run_id"], args["request_id"] + ":" + receipt["agent_id"], receipt["agent_id"])
            deliveries.append({"success": True, "agent_id": receipt["agent_id"], "receipt_path": name, **result})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            deliveries.append({"success": False, "receipt_path": name, "error": str(exc)[:300]})
    return {"success": all(item["success"] for item in deliveries), "deliveries": deliveries}


def dispatch(args: dict, payload: dict, identities: dict) -> dict:
    store, action = GestaltStore(args["project"]), args["action"]
    if action == "open":
        opened = store.open(args["request_id"], args["goal"], payload.get("worker_count", 2))
        call_args = {**args, "run_id": opened["run_id"]}
        return {**opened, "mode": "async_collaboration", "instruction_path": str(POLICY),
                "next_call": next_call(call_args, "prepare", agent_id="worker-1", request_id="prepare_worker_1")}
    run_id = args["run_id"]
    if action == "prepare":
        worker = store.prepare(run_id, args["request_id"], args["agent_id"], payload.get("followup_of"),
                               definition=payload)
        inputs = _contracts(store, run_id, args["agent_id"])
        cli_input = Path(worker["receipt_path"]).with_name("call.json")
        if not cli_input.exists():
            from delphi.api import write_json
            write_json(cli_input, {"project": args["project"], "workflow": "gestalt_work", "run_id": run_id,
                                  "action": "update", "request_id": uuid.uuid4().hex, "input_path": inputs["note"]})
        root = Path(__file__).resolve().parents[1]
        command = [sys.executable, str(root / "cli.py"), "--state-dir", str(store.root.parent),
                   "gestalt-work", "call", "--json-file", str(cli_input)]
        instructions = (_instructions(args, worker, inputs)
                        + f"\nCLI fallback argv: {json.dumps(command)}. Edit {cli_input} with the same tool arguments, including a fresh request_id for new changes.\n")
        if payload.get("task"):
            instructions += "\nCurrent focused contribution: " + payload["task"] + "\n"
        role_template = payload.get("role_text", POLICY.read_text(encoding="utf-8"))
        if payload.get("role_text"):
            instructions = role_template + "\n\n" + instructions
        return {**worker, "input_templates": inputs, "instructions": instructions,
                "role_template": role_template,
                "cli_call_path": str(cli_input), "cli_command": command,
                "view": store.status(run_id),
                "retry_note": "Same prepared worker on retries; confirm native state before dispatching again.",
                "next_call": next_call(args, "record", agent_id=args["agent_id"], status="started",
                                       host_agent_id="ACTUAL_NATIVE_AGENT_ID", request_id=uuid.uuid4().hex)}
    if action == "status":
        if "publication_id" in payload:
            return store.expand(run_id, **payload)
        return store.status(run_id, limit=args.get("limit", 20), **payload)
    if action == "record":
        result = store.record(run_id, args["request_id"], args["agent_id"], args["status"], args.get("host_agent_id"))
    elif action == "update":
        if payload["op"] in {"note", "done"}:
            result = store.publish(run_id, args["request_id"], payload)
        elif payload["op"] == "apply":
            result = store.apply(run_id, args["request_id"], payload)
        else:
            result = store.task_action(run_id, args["request_id"], payload)
    elif action == "collect":
        result = _collect(store, args)
    elif action == "finish":
        result = store.finish(run_id, args["request_id"], args["file_path"], args.get("status", "completed"), payload.get("reason", ""))
    else:
        raise ValueError("Unsupported Gestalt-Work action")
    return {**result, "view": store.status(run_id, limit=args.get("limit", 20))}
