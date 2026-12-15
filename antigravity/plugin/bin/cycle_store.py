"""Bounded research cycle state store compatible with Kvasir v1 cycle files."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator

from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError

CYCLE_ID_RE = re.compile(r"^c_[a-f0-9]{16}$")
VALID_STATUSES = {"active", "paused", "stopped", "completed", "limited", "interrupted"}
VALID_PHASES = {"preparing", "deciding", "executing", "ready"}
_PATH_PROP = {"type": "string", "minLength": 1, "maxLength": 1024}

CYCLE_TOOL_DEFINITION: dict[str, Any] = {
    "name": "ka_research_cycle",
    "description": (
        "Manage bounded Kvasir research cycle state under <project>/Kvasir-agent/research/cycles/c_ID/. "
        "Actions: start (requires goal), status, prepare_round, record_round, pause, resume, stop, finish (requires summary). "
        "Requires initialized Kvasir research state; never auto-initializes or launches models itself."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "project": {**_PATH_PROP, "description": "Absolute research project directory."},
            "action": {"type": "string", "enum": ["start", "status", "prepare_round", "record_round", "pause", "resume", "stop", "finish"]},
            "cycle_id": {"type": "string", "pattern": "^c_[a-f0-9]{16}$", "description": "Cycle ID (required except start and listing status)."},
            "goal": {"type": "string", "minLength": 1, "maxLength": 50000, "description": "Explicit research goal and constraints (action=start)."},
            "rounds": {"type": "integer", "minimum": 1, "maximum": 100, "default": 4},
            "minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "default": 60},
            "launches": {"type": "integer", "minimum": 1, "maximum": 200, "default": 8},
            "summary": {"type": "string", "minLength": 1, "maxLength": 100000, "description": "Round summary (record_round) or final report (finish)."},
            "reason": {"type": "string", "minLength": 1, "maxLength": 4000, "description": "Optional reason for stop or pause."},
            "request_keys": {"type": "array", "maxItems": 100, "items": {"type": "string", "minLength": 1, "maxLength": 120}, "description": "Managed experiment idempotency keys prefixed with cycle_id-."},
            "run_ids": {"type": "array", "maxItems": 100, "items": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,80}$"}, "description": "Managed experiment run_ids observed in this round."},
            "artifact_path": _PATH_PROP,
            "assessment_path": _PATH_PROP,
            "work_order_path": _PATH_PROP,
        },
        "required": ["project", "action"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
}
_VALIDATOR = Draft202012Validator(CYCLE_TOOL_DEFINITION["inputSchema"])


def _now_ms() -> int:
    return int(time.time() * 1000)


def _is_exhausted(state: dict[str, Any]) -> bool:
    return int(state["round"]) >= int(state["maxRounds"]) or _now_ms() >= int(state["deadline"])


def _safe_path(root: Path, relative: str) -> Path:
    root_resolved = root.resolve()
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or "\\" in relative:
        raise EvidenceError("invalid_path", "Invalid research cycle path.")
    target = (root_resolved / rel).resolve()
    if target == root_resolved or not target.is_relative_to(root_resolved):
        raise EvidenceError("invalid_path", "Research cycle path escapes root.")
    cursor = root_resolved / rel
    while cursor != root_resolved:
        if cursor.is_symlink():
            raise EvidenceError("invalid_path", "Research cycle paths cannot be symlinks.")
        parent = cursor.parent
        if parent == cursor:
            raise EvidenceError("invalid_path", "Research cycle path escapes root.")
        cursor = parent
    return target


def _atomic_write(target: Path, content: str) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _cycles_root(project: str) -> tuple[Path, Path]:
    EvidenceService(project).ready()
    canonical = Path(project).resolve()
    return canonical, _safe_path(canonical, "Kvasir-agent/research/cycles")


def _load_cycle(project: str, cycle_id: str) -> tuple[Path, dict[str, Any]]:
    if not CYCLE_ID_RE.fullmatch(cycle_id):
        raise EvidenceError("invalid_arguments", "Invalid research cycle_id.")
    canonical, _ = _cycles_root(project)
    directory = _safe_path(canonical, f"Kvasir-agent/research/cycles/{cycle_id}")
    state_path = _safe_path(directory, "state.json")
    if not state_path.is_file():
        raise EvidenceError("not_found", f"Research cycle {cycle_id} does not exist.")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or state.get("version") != 1
        or state.get("id") != cycle_id
        or state.get("project") != str(canonical)
        or state.get("status") not in VALID_STATUSES
        or state.get("phase") not in VALID_PHASES
    ):
        raise EvidenceError("state_error", "Invalid research cycle state.json.")
    return directory, state


def _save_state(directory: Path, state: dict[str, Any]) -> None:
    _atomic_write(_safe_path(directory, "state.json"), json.dumps(state, indent=2, ensure_ascii=False) + "\n")


def _lookup_requests(project: str, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    service = EvidenceService(project)
    by_key: dict[str, str] = {}
    runs_dir = service.state.path("runs")
    if runs_dir.is_dir():
        for run_file in runs_dir.glob("*/run.json"):
            try:
                rec = service.state.read_run(run_file.parent.name)
            except Exception:
                continue
            key, rid = rec.get("idempotency_key"), rec.get("run_id")
            if isinstance(key, str) and isinstance(rid, str):
                by_key[key] = rid
    receipts: list[dict[str, Any]] = []
    for item in requests:
        key = item.get("key")
        run_id = item.get("runId") or (by_key.get(key) if isinstance(key, str) else None)
        entry: dict[str, Any] = {"key": key, "run_id": run_id}
        if isinstance(run_id, str):
            try:
                st = service.status(run_id)
                if st.get("ok"):
                    run_info = st.get("run", {})
                    entry["run_status"] = run_info.get("status") or st.get("status")
                    entry["evidence_status"] = run_info.get("evidence_status")
            except Exception:
                pass
        receipts.append(entry)
    return receipts


def _format_receipt_lines(heading: str, receipts: list[dict[str, Any]]) -> list[str]:
    if not receipts:
        return []
    return [
        "",
        f"## {heading}",
        "",
        *(
            f"- key=`{r.get('key')}` run_id=`{r.get('run_id')}` "
            f"status=`{r.get('run_status')}` evidence=`{r.get('evidence_status')}`"
            for r in receipts
        ),
    ]


def _budget_view(state: dict[str, Any], directory: Path) -> dict[str, Any]:
    remaining_ms = max(0, int(state["deadline"]) - _now_ms())
    remaining_rounds = max(0, int(state["maxRounds"]) - int(state["round"]))
    return {
        "cycle_id": state["id"],
        "status": state["status"],
        "phase": state["phase"],
        "round": state["round"],
        "max_rounds": state["maxRounds"],
        "remaining_rounds": remaining_rounds,
        "launches": state["launches"],
        "max_launches": state["maxLaunches"],
        "remaining_launches": max(0, int(state["maxLaunches"]) - int(state["launches"])),
        "remaining_ms": remaining_ms,
        "pause_requested": bool(state.get("pauseRequested", False)),
        "exhausted": remaining_rounds <= 0 or remaining_ms <= 0,
        "directory": str(directory),
        "task_path": str(directory / "task.md"),
        "result": state.get("result"),
        "error": state.get("error"),
    }


def _ok_view(state: dict[str, Any], directory: Path, **extra: Any) -> dict[str, Any]:
    return {"ok": True, **_budget_view(state, directory), **extra}


def _action_start(project: str, args: dict[str, Any]) -> dict[str, Any]:
    goal = (args.get("goal") or "").strip()
    if not goal:
        raise EvidenceError("invalid_arguments", "action=start requires a non-empty goal.")
    canonical, cycles_dir = _cycles_root(project)
    cycles_dir.mkdir(parents=True, exist_ok=True)
    cycle_id = f"c_{uuid4().hex[:16]}"
    directory = _safe_path(canonical, f"Kvasir-agent/research/cycles/{cycle_id}")
    directory.mkdir(parents=True, exist_ok=False)
    state: dict[str, Any] = {
        "version": 1,
        "id": cycle_id,
        "project": str(canonical),
        "goal": goal,
        "status": "active",
        "phase": "ready",
        "round": 0,
        "maxRounds": int(args.get("rounds", 4)),
        "deadline": _now_ms() + int(args.get("minutes", 60)) * 60_000,
        "maxLaunches": int(args.get("launches", 8)),
        "launches": 0,
        "requests": [],
        "previousTools": [],
        "pauseRequested": False,
    }
    _atomic_write(_safe_path(directory, "task.md"), goal + "\n")
    _save_state(directory, state)
    return _ok_view(state, directory)


def _action_status(project: str, args: dict[str, Any]) -> dict[str, Any]:
    cycle_id = args.get("cycle_id")
    if not cycle_id:
        _, cycles_dir = _cycles_root(project)
        items: list[dict[str, Any]] = []
        if cycles_dir.is_dir():
            for child in sorted(cycles_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                sp = child / "state.json"
                if not child.is_dir() or not CYCLE_ID_RE.fullmatch(child.name) or not sp.is_file():
                    continue
                try:
                    items.append(_budget_view(json.loads(sp.read_text(encoding="utf-8")), child))
                except Exception:
                    continue
                if len(items) >= 20:
                    break
        return {"ok": True, "cycles": items}
    directory, state = _load_cycle(project, cycle_id)
    return _ok_view(state, directory, goal=state["goal"], requests=_lookup_requests(project, state.get("requests", [])))


def _action_prepare_round(directory: Path, state: dict[str, Any]) -> dict[str, Any]:
    cycle_id = state["id"]
    if state["status"] != "active":
        raise EvidenceError("invalid_state", f"Cycle {cycle_id} is {state['status']}, not active.")
    if _is_exhausted(state):
        state["status"], state["phase"] = "limited", "ready"
        report = _safe_path(directory, "report.md")
        if not report.exists():
            _atomic_write(report, f"# Research Cycle {cycle_id}\n\nStopped: round or time budget exhausted.\n")
        state["result"] = "report.md"
        _save_state(directory, state)
        return _ok_view(state, directory, budget_exhausted=True)
    state["round"] = int(state["round"]) + 1
    state["phase"] = "deciding"
    round_tag = f"{state['round']:04d}"
    round_dir = _safe_path(directory, f"rounds/{round_tag}")
    round_dir.mkdir(parents=True, exist_ok=True)
    _save_state(directory, state)
    return _ok_view(
        state,
        directory,
        round_dir=str(round_dir),
        assessment_path=str(round_dir / "assessment.md"),
        work_order_path=str(round_dir / "work-order.md"),
        artifact_path=str(round_dir / "artifact.md"),
        result_path=str(round_dir / "result.md"),
        request_key_prefix=f"{cycle_id}-r{round_tag}-",
    )


def _action_record_round(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    if state["round"] <= 0:
        raise EvidenceError("invalid_state", "Call prepare_round before record_round.")
    cycle_id = state["id"]
    existing = {item["key"]: dict(item) for item in state.get("requests", []) if isinstance(item, dict) and item.get("key")}
    for key in args.get("request_keys") or []:
        if not key.startswith(f"{cycle_id}-"):
            raise EvidenceError("invalid_arguments", f"request_key must start with '{cycle_id}-'.")
        existing.setdefault(key, {"key": key})
    run_ids = args.get("run_ids") or []
    if run_ids:
        service = EvidenceService(project)
        for rid in run_ids:
            matched_key = None
            try:
                k = service.state.read_run(rid).get("idempotency_key")
                if isinstance(k, str) and k.startswith(f"{cycle_id}-"):
                    matched_key = k
            except Exception:
                pass
            key = matched_key or f"{cycle_id}-run-{rid}"
            existing.setdefault(key, {"key": key})["runId"] = rid
    state["requests"] = list(existing.values())
    state["launches"] = len(state["requests"])
    round_tag = f"{state['round']:04d}"
    receipts = _lookup_requests(project, state["requests"])
    lines = [f"# Round {round_tag} Result", ""]
    if args.get("summary"):
        lines.extend([args["summary"].strip(), ""])
    for label, field in (("Assessment", "assessment_path"), ("Work Order", "work_order_path"), ("Artifact", "artifact_path")):
        if args.get(field):
            lines.append(f"- {label}: `{args[field]}`")
    lines.extend(_format_receipt_lines("Tracked Managed Runs", receipts))
    result_rel = f"rounds/{round_tag}/result.md"
    result_path = _atomic_write(_safe_path(directory, result_rel), "\n".join(lines).rstrip() + "\n")
    state["result"], state["phase"] = result_rel, "ready"
    if state.get("pauseRequested"):
        state["status"] = "paused"
    elif _is_exhausted(state):
        state["status"] = "limited"
    _save_state(directory, state)
    return _ok_view(state, directory, result_path=str(result_path), requests=receipts)


def _action_pause(directory: Path, state: dict[str, Any]) -> dict[str, Any]:
    if state["status"] not in {"active", "paused"}:
        raise EvidenceError("invalid_state", f"Cannot pause cycle in status {state['status']}.")
    state["pauseRequested"] = True
    if state["phase"] != "executing":
        state["status"] = "paused"
    _save_state(directory, state)
    return _ok_view(state, directory)


def _action_resume(project: str, directory: Path, state: dict[str, Any]) -> dict[str, Any]:
    if state["status"] not in {"paused", "interrupted"}:
        raise EvidenceError("invalid_state", f"Cannot resume cycle in status {state['status']}.")
    if _is_exhausted(state):
        state["status"] = "limited"
        _save_state(directory, state)
        return _ok_view(state, directory, budget_exhausted=True)
    state["status"], state["pauseRequested"], state["phase"] = "active", False, "ready"
    _save_state(directory, state)
    return _ok_view(state, directory, requests=_lookup_requests(project, state.get("requests", [])))


def _action_stop(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    state["status"], state["phase"] = "stopped", "ready"
    if args.get("reason"):
        state["error"] = args["reason"]
    receipts = _lookup_requests(project, state.get("requests", []))
    stop_results: list[dict[str, Any]] = []
    service = EvidenceService(project)
    for item in receipts:
        rid = item.get("run_id")
        if isinstance(rid, str):
            try:
                stop_results.append({"run_id": rid, "result": service.stop(rid)})
            except Exception as exc:
                stop_results.append({"run_id": rid, "error": str(exc)[:200]})
    report = _safe_path(directory, "report.md")
    if not report.exists():
        reason = args.get("reason") or "Stopped by user request."
        _atomic_write(report, f"# Research Cycle {state['id']}\n\nStatus: stopped\n\n{reason}\n")
        state["result"] = "report.md"
    _save_state(directory, state)
    return _ok_view(state, directory, stop_receipts=stop_results)


def _action_finish(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    summary = (args.get("summary") or "").strip()
    if not summary:
        raise EvidenceError("invalid_arguments", "action=finish requires a non-empty summary.")
    state["status"], state["phase"] = "completed", "ready"
    receipts = _lookup_requests(project, state.get("requests", []))
    lines = [f"# Research Cycle {state['id']} Report", "", summary, *_format_receipt_lines("Managed Runs", receipts)]
    report_path = _atomic_write(_safe_path(directory, "report.md"), "\n".join(lines).rstrip() + "\n")
    state["result"] = "report.md"
    _save_state(directory, state)
    return _ok_view(state, directory, report_path=str(report_path), requests=receipts)


def call_research_cycle(args: dict[str, Any]) -> dict[str, Any]:
    error = next(_VALIDATOR.iter_errors(args), None)
    if error:
        return {"ok": False, "error_type": "invalid_arguments", "error": f"Invalid tool arguments ({error.validator})."}

    project, action = args["project"], args["action"]
    try:
        if action == "start":
            return _action_start(project, args)
        if action == "status":
            return _action_status(project, args)
        cycle_id = args.get("cycle_id")
        if not cycle_id:
            raise EvidenceError("invalid_arguments", f"action={action} requires cycle_id.")
        directory, state = _load_cycle(project, cycle_id)
        if action == "prepare_round":
            return _action_prepare_round(directory, state)
        if action == "record_round":
            return _action_record_round(project, directory, state, args)
        if action == "pause":
            return _action_pause(directory, state)
        if action == "resume":
            return _action_resume(project, directory, state)
        if action == "stop":
            return _action_stop(project, directory, state, args)
        if action == "finish":
            return _action_finish(project, directory, state, args)
        raise EvidenceError("invalid_arguments", f"Unsupported action: {action}")
    except EvidenceError as exc:
        return {"ok": False, "error_type": exc.kind, "error": str(exc)[:240]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"ok": False, "error_type": "state_error", "error": str(exc)[:240]}
