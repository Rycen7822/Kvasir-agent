"""Prepare model-selected work for the host's native agent runtime."""
from __future__ import annotations
import json
import re

try:
    from .claims import _is_verifier_role, held_sources_manifest, sha256_text
    from .planner import plan_run, require_active_run, task_board
    from .strategy import worker_prompt
except ImportError:
    from claims import _is_verifier_role, held_sources_manifest, sha256_text
    from planner import plan_run, require_active_run, task_board
    from strategy import worker_prompt

ATTACH = re.compile(r'<attach\s+agent=[\"\']([^\"\']+)[\"\']\s*/>')


def report_content(report: dict) -> str:
    raw = json.loads(report.get("raw_json") or "{}")
    return raw.get("content") or report["summary"]


def _attach_reports(store, run_id: str, prompt: str, *, conn=None) -> tuple[str, list[dict]]:
    tasks = {x["task_id"]: x for x in store.list_rows("agent_tasks", run_id, conn=conn)}
    latest = {}
    for report in store.list_rows("reports", run_id, conn=conn):
        task = tasks.get(report["task_id"])
        if task:
            name = json.loads(task["raw_json"] or "{}").get("agent", task["role"])
            latest[name] = report
    frozen: list[dict] = []

    def replace(match):
        name = match.group(1)
        if name not in latest:
            raise ValueError(f"no returned report for attachment agent: {name}")
        rep = latest[name]
        body = report_content(rep)
        digest = sha256_text(body)
        rep_raw = json.loads(rep.get("raw_json") or "{}")
        frozen.append({
            "agent": name,
            "report_id": rep["report_id"],
            "task_id": rep["task_id"],
            "content_sha256": digest,
            "evidence_kind": rep_raw.get("evidence_kind"),
        })
        return f"\n--- Full report from {name} (report_id={rep['report_id']}, sha256={digest[:16]}) ---\n{body}\n--- End report ---\n"

    return ATTACH.sub(replace, prompt), frozen


def _format_held_sources_manifest(held: list[dict]) -> str:
    lines = [
        "\n\n# Already-Held Sources Manifest (Back-Channel — Delta-Only Disclosure)",
        "The coordinator already holds evidence from the following canonical primary origins:",
    ]
    for item in held:
        lines.append(f"- [{item['fingerprint']}] {item['origin']} (held by {item['report_count']} report(s))")
    lines.append(
        "Rule: Do NOT repeat or re-summarize findings already established by these held origins. "
        "Report ONLY missing/unheld primary origins, independent derivations/computations, "
        "or direct counterexamples / finer-grained atoms that contradict or extend a held origin."
    )
    return "\n".join(lines) + "\n"


def prepare_delegations(
    store,
    run_id: str,
    payload: dict | None = None,
    *,
    allocation_ids: list[str] | None = None,
    expand_attachments: bool = True,
    _allow_verifier_fields: bool = False,
) -> dict:
    with store.connect(immediate=payload is not None) as conn:
        run = require_active_run(store, run_id, conn=conn)
        limit = json.loads(run.get("budget_json") or "{}").get("delegate_batch_size", 20)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
            raise ValueError("invalid saved delegate_batch_size")
        selected = None
        if payload is not None:
            items = payload.get("tasks")
            if not isinstance(items, list) or not 1 <= len(items) <= limit:
                raise ValueError(f"assignments must contain 1 to {limit} tasks")
            if allocation_ids is not None and (len(allocation_ids) != len(items) or len(set(allocation_ids)) != len(items)):
                raise ValueError("allocation identities must match the assignment batch")
            board = {x["id"]: x for x in task_board(store, run_id, conn=conn)}
            held_manifest = held_sources_manifest(store, run_id, conn=conn)
            normalized, names = [], set()
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("each assignment must be an object")
                if not _allow_verifier_fields and ("verifier_mode" in item or "frozen_inputs" in item):
                    raise ValueError("verifier_mode and frozen_inputs are internal to verify_run")
                name, prompt, role = item.get("agent"), item.get("prompt"), item.get("system_prompt", "")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("assignment requires an agent name")
                name = name.strip()
                if name in names:
                    raise ValueError("assign one task per agent per batch; follow up serially")
                names.add(name)
                if not isinstance(prompt, str) or not prompt.strip() or not isinstance(role, str):
                    raise ValueError("assignment requires prompt text and an optional system_prompt")
                ids = item.get("task_ids", [])
                if not isinstance(ids, list) or any(not isinstance(x, str) or x not in board for x in ids):
                    raise ValueError("assignment task_ids must belong to this run's board")
                frozen_inputs = item.get("frozen_inputs")
                if frozen_inputs is not None and not isinstance(frozen_inputs, dict):
                    raise ValueError("frozen_inputs must be a JSON object")
                verifier_mode = item.get("verifier_mode")
                if verifier_mode is not None and verifier_mode not in {"final", "local", "check_report"}:
                    raise ValueError("verifier_mode must be final, local, or check_report")
                is_verifier = verifier_mode is not None or _is_verifier_role(name)
                if expand_attachments and not is_verifier:
                    prompt, frozen_attachments = _attach_reports(store, run_id, prompt, conn=conn)
                else:
                    frozen_attachments = []
                task_held = held_manifest if (held_manifest and not is_verifier) else []
                if task_held:
                    prompt += _format_held_sources_manifest(task_held)
                normalized.append((name, prompt, role, list(dict.fromkeys(ids)), frozen_attachments, frozen_inputs, verifier_mode, task_held))
            selected = []
            for index, (name, prompt, role, ids, frozen_attachments, frozen_inputs, verifier_mode, task_held) in enumerate(normalized):
                task_id = allocation_ids[index] if allocation_ids else None
                task = store.get_task(task_id, conn=conn) if task_id else None
                raw = {"agent": name, "system_prompt": role, "task_ids": ids}
                if frozen_attachments:
                    raw["frozen_attachments"] = frozen_attachments
                if frozen_inputs:
                    raw["frozen_inputs"] = frozen_inputs
                if verifier_mode is not None:
                    raw["verifier_mode"] = verifier_mode
                if task:
                    existing_raw = {k: v for k, v in json.loads(task["raw_json"] or "{}").items() if k != "held_sources_manifest"}
                    if task["run_id"] != run_id or existing_raw != raw:
                        raise ValueError("allocation identity belongs to a different assignment")
                else:
                    if task_held:
                        raw["held_sources_manifest"] = [
                            {"origin": x["origin"], "fingerprint": x["fingerprint"], "report_count": x["report_count"]}
                            for x in task_held
                        ]
                    task = store.create_task(run_id, name, prompt, context=worker_prompt(name, role, verifier_mode=verifier_mode)
                            + f"\n# Current assignment\nOriginal question: {run['user_goal']}\n"
                            + f"Constraints: {json.loads(run.get('config_json') or '{}').get('constraints', '')}\n",
                        raw=raw, task_id=task_id, conn=conn)
                selected.append(task)
            updates = [{"id": tid, "owners": [name]} for name, _, _, ids, _, _, _, _ in normalized for tid in ids]
            if updates:
                plan_run(store, run_id, {"tasks": updates}, conn=conn)
        queued = [x for x in store.list_rows("agent_tasks", run_id, conn=conn)
                  if x["status"] == "queued" and json.loads(x["raw_json"] or "{}").get("agent")]
        selected = selected if selected is not None else queued[:limit]
    assignments = []
    for task in selected:
        raw = json.loads(task["raw_json"] or "{}")
        name = raw.get("agent", task["role"])
        context = task["context"]
        entry = {"task_id": task["task_id"], "agent": name, "prompt": task["goal"],
                 "system_prompt": context, "role_template": raw.get("system_prompt") or "",
                 "task_ids": raw.get("task_ids", [])}
        if raw.get("frozen_attachments"):
            entry["frozen_attachments"] = raw["frozen_attachments"]
        if raw.get("frozen_inputs"):
            entry["frozen_inputs"] = raw["frozen_inputs"]
        if raw.get("held_sources_manifest"):
            entry["held_sources_manifest"] = raw["held_sources_manifest"]
        assignments.append(entry)
    return {"run_id": run_id, "assignments": assignments,
            "execution_owner": "native_host",
            "remaining_queued_tasks": max(0, len(queued) - len(selected)),
            "instruction": "Pass each assignment's full system_prompt and prompt together to the native host agent. "
                "Use the actual delegation tool exposed by the Pi installation. "
                "Reuse a host agent for serial follow-ups. Record actual launches with delegations --started, "
                "then collect full replies and submit-report. Preparation alone is not a launch receipt; "
                "do not redispatch a task already running on the host."}


def record_dispatch(store, run_id: str, task_id: str, *, host_agent_id: str | None = None,
                    cancelled: bool = False) -> dict:
    with store.connect(immediate=True) as conn:
        require_active_run(store, run_id, conn=conn)
        task = store.get_task(task_id, conn=conn)
        if not task or task["run_id"] != run_id:
            raise ValueError("assignment task_id does not belong to this run")
        if cancelled:
            if task["status"] not in {"queued", "running", "cancelled"}:
                raise ValueError("cannot cancel a returned assignment")
            store.update_task_status(task_id, "cancelled", conn=conn)
        else:
            if not json.loads(task["raw_json"] or "{}").get("agent"):
                raise ValueError("legacy assignment cannot be relaunched; create a new scoped assignment")
            if not host_agent_id or not host_agent_id.strip():
                raise ValueError("recording a launch requires --host-agent-id")
            if task["status"] not in {"queued", "running"}:
                raise ValueError("cannot launch a returned assignment")
            existing = task.get("hermes_subagent_id")
            if existing and existing != host_agent_id:
                raise ValueError("assignment already bound to a different host agent")
            store.update_task_binding(task_id, subagent_id=host_agent_id, conn=conn)
        recorded = store.get_task(task_id, conn=conn)
    return {"run_id": run_id, "task_id": task_id, "agent": recorded["role"],
            "status": recorded["status"], "host_agent_id": recorded["hermes_subagent_id"]}
