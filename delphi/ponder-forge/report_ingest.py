"""Retain complete worker replies without imposing a scientific claim schema."""
from __future__ import annotations
import json
import math

try:
    from .claims import EVIDENCE_KINDS, extract_origins_from_text, origin_fingerprint, unique_canonical_origins
    from .store import json_dumps, new_id, now_iso, validate_safe_id
    from .delegation import report_content
except ImportError:
    from claims import EVIDENCE_KINDS, extract_origins_from_text, origin_fingerprint, unique_canonical_origins
    from store import json_dumps, new_id, now_iso, validate_safe_id
    from delegation import report_content

REPORT_OUTCOMES = frozenset({"supported", "refuted", "inconclusive", "not_tested"})


def ingest_report(store, payload: dict) -> dict:
    run_id = validate_safe_id(payload.get("run_id"), "run_id")
    task_id = validate_safe_id(payload.get("task_id"), "task_id")
    content = payload.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("report requires the full content text")
    status = payload.get("status", "finished")
    if status not in {"finished", "partial", "failed", "cancelled"}:
        raise ValueError("report status must be finished, partial, failed or cancelled")
    confidence = payload.get("confidence")
    if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        raise ValueError("confidence must be between 0 and 1")
    report_id = payload.get("report_id")
    if report_id is not None:
        report_id = validate_safe_id(report_id, "report_id")
    title = payload.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError("report title must be text")
    evidence_kind = payload.get("evidence_kind")
    if evidence_kind is not None and evidence_kind not in EVIDENCE_KINDS:
        raise ValueError(f"evidence_kind must be one of {', '.join(sorted(EVIDENCE_KINDS))}")
    outcome = payload.get("outcome")
    if outcome is not None and outcome not in REPORT_OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(sorted(REPORT_OUTCOMES))}")
    raw_origins = payload.get("origins")
    if raw_origins is not None and (
        not isinstance(raw_origins, list) or any(not isinstance(o, str) or not o.strip() for o in raw_origins)
    ):
        raise ValueError("origins must be a list of nonempty strings")
    extracted_origins = unique_canonical_origins([*(raw_origins or []), *extract_origins_from_text(content)])
    origin_fingerprints = {o: origin_fingerprint(o) for o in extracted_origins}
    event = None
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = conn.execute("select * from runs where run_id = ?", (run_id,)).fetchone()
        if not run:
            raise ValueError(f"unknown run_id: {run_id}")
        if run["status"] in {"completed", "partial"}:
            raise ValueError("run is closed; start a new run for follow-up work")
        task = conn.execute("select * from agent_tasks where task_id = ?", (task_id,)).fetchone() if isinstance(task_id, str) else None
        if not task or task["run_id"] != run_id:
            raise ValueError("report task_id does not belong to this run")
        existing = conn.execute("select * from reports where report_id = ?", (report_id,)).fetchone() if report_id else None
        if existing and (existing["run_id"] != run_id or existing["task_id"] != task_id
                         or report_content(dict(existing)) != content
                         or json.loads(existing["raw_json"] or "{}").get("status", "finished") != status):
            raise ValueError("report_id already belongs to different content or work")
        # Older callers have no report ID. Keep their retry behavior scoped to this task.
        if not report_id:
            existing = next((row for row in conn.execute("select * from reports where task_id = ? order by rowid desc", (task_id,))
                if report_content(dict(row)) == content
                and json.loads(row["raw_json"] or "{}").get("status", "finished") == status), None)
        if existing:
            report_id = existing["report_id"]
            # Repair records saved by the former split transaction. An old report
            # must never overwrite a newer terminal task result.
            if task["status"] in {"queued", "running"}:
                conn.execute("update agent_tasks set status = ?, error = NULL, finished_at = ? where task_id = ?",
                             (status, now_iso(), task_id))
            result = {"run_id": run_id, "report_id": report_id, "task_id": task_id, "idempotent": True}
        else:
            report_id = report_id or new_id("report")
            saved_title = title or task["goal"][:120]
            timestamp = now_iso()
            stored_payload = {**payload, "status": status}
            task_raw = json.loads(task["raw_json"] or "{}")
            if task_raw.get("verifier_mode"):
                stored_payload["verifier_mode"] = task_raw["verifier_mode"]
            if extracted_origins:
                stored_payload["extracted_origins"] = extracted_origins
                stored_payload["origin_fingerprints"] = origin_fingerprints
            conn.execute(
                """insert into reports(report_id, run_id, task_id, role, title, summary,
                   confidence, status, created_at, raw_json) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (report_id, run_id, task_id, task["role"], saved_title, content, confidence,
                 "submitted", timestamp, json_dumps(stored_payload)),
            )
            event = {"event_id": new_id("event"), "run_id": run_id, "task_id": task_id,
                "session_id": None, "event_type": "report_created", "actor": "system",
                "payload_json": json_dumps({"role": task["role"], "title": saved_title, "report_id": report_id}),
                "created_at": timestamp}
            conn.execute(
                """insert into events(event_id, run_id, task_id, session_id, event_type, actor, payload_json, created_at)
                   values (?, ?, ?, ?, ?, ?, ?, ?)""", tuple(event.values()),
            )
            conn.execute("update agent_tasks set status = ?, error = NULL, finished_at = ? where task_id = ?",
                         (status, timestamp, task_id))
            result = {"run_id": run_id, "report_id": report_id, "task_id": task_id}
        result["status"] = conn.execute("select status from agent_tasks where task_id = ?", (task_id,)).fetchone()[0]
        if evidence_kind is not None:
            result["evidence_kind"] = evidence_kind
        if outcome is not None:
            result["outcome"] = outcome
        if extracted_origins:
            result["extracted_origins"] = extracted_origins
    if event:
        try:
            store._append_jsonl(run_id, {**event, "payload": json.loads(event["payload_json"])})
        except OSError as exc:
            # SQLite remains authoritative; a projection failure must not undo delivery.
            result["event_log_warning"] = str(exc)
    return result
