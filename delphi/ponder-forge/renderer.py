"""Save the coordinator's complete answer, claim map, and honest partial outcomes."""
from __future__ import annotations
import importlib.util
import json
from pathlib import Path
import sys
try:
    from .claims import build_claim_map, evaluate_claim_trust, sha256_text
    from .gates import evaluate_gate
    from .planner import require_active_run, task_board
except ImportError:
    from claims import build_claim_map, evaluate_claim_trust, sha256_text
    from gates import evaluate_gate
    from planner import require_active_run, task_board

try:
    from delphi._workflow_base import atomic_write_text
except ImportError:
    _wf_mod = sys.modules.get("_delphi_workflow_base")
    if _wf_mod is None:
        _wf_spec = importlib.util.spec_from_file_location(
            "_delphi_workflow_base", Path(__file__).resolve().parents[1] / "_workflow_base.py"
        )
        if _wf_spec is None or _wf_spec.loader is None:
            raise RuntimeError("Unable to load delphi/_workflow_base.py")
        _wf_mod = importlib.util.module_from_spec(_wf_spec)
        sys.modules["_delphi_workflow_base"] = _wf_mod
        _wf_spec.loader.exec_module(_wf_mod)
    atomic_write_text = _wf_mod.atomic_write_text


def _format_partial_draft(draft: str, reason: str, pending_tasks: list[dict]) -> str:
    rendered = draft + f"\n\n## Partial result\nReason: {reason}\n"
    if pending_tasks:
        rendered += "\nUnresolved questions:\n" + "\n".join(f"- {x['description']} ({x['resolution']})" for x in pending_tasks) + "\n"
    return rendered


def saved_final_report(store, run: dict) -> dict | None:
    if run["status"] not in {"completed", "partial"} or not run.get("final_report_md"):
        return None
    directory = store.run_dir(run["run_id"])
    names = ("final.md", "claim-map.json", "claims.json", "task_board.json",
             "reports.json", "graph.json", "verdicts.json", "pool_status.json")
    return {"run_id": run["run_id"], "status": "final" if run["status"] == "completed" else "partial",
            "final_report_md": run["final_report_md"], "idempotent": True,
            "artifact_paths": {name: str(directory / name) for name in names if (directory / name).exists()}}


def _verify_saved_final_match(store, conn, run: dict, draft: str, *, partial: bool, reason: str) -> None:
    expected_status = "partial" if partial else "completed"
    if run["status"] != expected_status:
        raise ValueError(f"run is already closed as {run['status']}; cannot re-finalize as {expected_status}")
    fin_row = conn.execute(
        "select payload_json from events where run_id = ? and event_type = 'run_finalized' order by rowid desc limit 1",
        (run["run_id"],),
    ).fetchone()
    fin_payload = json.loads(fin_row["payload_json"] or "{}") if fin_row else {}
    saved_md = run["final_report_md"]
    if expected_status == "partial":
        if "reason" in fin_payload:
            if fin_payload["reason"] != reason:
                raise ValueError("run is already finalized with a different partial reason")
        elif f"\n\n## Partial result\nReason: {reason}\n" not in saved_md:
            raise ValueError("run is already finalized with a different partial reason")
        if "input_draft_sha256" in fin_payload:
            if sha256_text(draft) != fin_payload["input_draft_sha256"] and draft != saved_md:
                raise ValueError("run is already finalized with a different draft")
        else:
            pending = [x for x in task_board(store, run["run_id"], conn=conn) if x["resolution"] not in {"resolved", "cancelled"}]
            if draft != saved_md and _format_partial_draft(draft, reason, pending) != saved_md:
                raise ValueError("run is already finalized with a different draft")
    elif draft != saved_md:
        raise ValueError("run is already finalized with a different draft")


def render_final_report(
    store,
    run_id: str,
    draft: str,
    *,
    partial: bool = False,
    reason: str = "",
    claim_map: list[dict] | None = None,
    editorial_gaps: list[str] | None = None,
    embedded_receipts: list[dict] | None = None,
    project: str | Path | None = None,
) -> dict:
    if not isinstance(draft, str) or not draft.strip():
        raise ValueError("finalize requires a complete, nonempty draft")
    if partial and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError("partial completion requires a reason")
    if not partial and reason:
        raise ValueError("reason is only used for partial finish")

    with store.connect(immediate=True) as conn:
        run = store.get_run(run_id, conn=conn)
        if not run:
            raise ValueError(f"unknown run_id: {run_id}")
        saved = saved_final_report(store, run)
        if saved:
            _verify_saved_final_match(store, conn, run, draft, partial=partial, reason=reason)
            return saved
        require_active_run(store, run_id, conn=conn)
        trust = evaluate_claim_trust(store, run_id, conn=conn)
        gate = evaluate_gate(store, run_id, draft=draft, trust=trust, conn=conn)
        if not partial and not gate["pass"]:
            details = ", ".join(gate["blockers"])
            raise ValueError(
                f"completion gate failed ({details}); resolve board questions, clear claim/verdict blockers, or save --partial"
            )
        raw_draft = draft
        if partial:
            draft = _format_partial_draft(draft, reason, gate["pending_tasks"])
        directory = store.run_dir(run_id)
        final_path = (directory / "final.md").resolve()
        deliverable_path = str(final_path)
        if project is not None:
            try:
                deliverable_path = final_path.relative_to(Path(project).expanduser().resolve()).as_posix()
            except ValueError:
                deliverable_path = str(final_path)
        claim_map_doc = build_claim_map(
            store,
            run_id,
            draft,
            caller_claim_map=claim_map,
            editorial_gaps=editorial_gaps,
            embedded_receipts=embedded_receipts,
            trust=trust,
            deliverable_path=deliverable_path,
            allow_untrusted=partial,
            project=project,
            conn=conn,
        )
        artifacts = {
            "final.md": draft,
            "claim-map.json": json.dumps(claim_map_doc, ensure_ascii=False, indent=2),
            "task_board.json": json.dumps(gate["task_board"], ensure_ascii=False, indent=2),
            "reports.json": json.dumps(store.list_rows("reports", run_id, conn=conn), ensure_ascii=False, indent=2),
        }
        if trust["claims"]:
            artifacts["claims.json"] = json.dumps(trust["claims"], ensure_ascii=False, indent=2)
        store.update_final_report(run_id, draft, status="partial" if partial else "completed", conn=conn)
        store.append_event(
            run_id,
            "run_finalized",
            {
                "partial": partial,
                "reason": reason,
                "claims": len(claim_map_doc["claims"]),
                "input_draft_sha256": sha256_text(raw_draft),
            },
            conn=conn,
        )
        for name, content in artifacts.items():
            atomic_write_text(directory / name, content)
    return {"run_id": run_id, "status": "partial" if partial else "final", "final_report_md": draft,
            "claim_map_path": str(directory / "claim-map.json"),
            "artifact_paths": {name: str(directory / name) for name in artifacts}}
