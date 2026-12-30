"""Save the coordinator's complete answer, claim map, and honest partial outcomes."""
from __future__ import annotations
import json
from pathlib import Path
try:
    from .claims import build_claim_map, evaluate_claim_trust
    from .gates import evaluate_gate
    from .planner import require_active_run
except ImportError:
    from claims import build_claim_map, evaluate_claim_trust
    from gates import evaluate_gate
    from planner import require_active_run


def saved_final_report(store, run: dict) -> dict | None:
    if run["status"] not in {"completed", "partial"} or not run.get("final_report_md"):
        return None
    directory = store.run_dir(run["run_id"])
    names = ("final.md", "claim-map.json", "claims.json", "task_board.json",
             "reports.json", "graph.json", "verdicts.json", "pool_status.json")
    return {"run_id": run["run_id"], "status": "final" if run["status"] == "completed" else "partial",
            "final_report_md": run["final_report_md"], "idempotent": True,
            "artifact_paths": {name: str(directory / name) for name in names if (directory / name).exists()}}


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
    run = store.get_run(run_id)
    if not run:
        raise ValueError(f"unknown run_id: {run_id}")
    saved = saved_final_report(store, run)
    if saved:
        return saved
    require_active_run(store, run_id)
    if not isinstance(draft, str) or not draft.strip():
        raise ValueError("finalize requires a complete, nonempty draft")
    if partial and not reason.strip():
        raise ValueError("partial completion requires a reason")
    trust = evaluate_claim_trust(store, run_id)
    gate = evaluate_gate(store, run_id, draft=draft, trust=trust)
    if not partial and not gate["pass"]:
        details = ", ".join(gate["blockers"])
        raise ValueError(
            f"completion gate failed ({details}); resolve board questions, clear claim/verdict blockers, or save --partial"
        )
    if partial:
        draft += f"\n\n## Partial result\nReason: {reason}\n"
        if gate["pending_tasks"]:
            draft += "\nUnresolved questions:\n" + "\n".join(f"- {x['description']} ({x['resolution']})" for x in gate["pending_tasks"]) + "\n"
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
    )
    directory.mkdir(parents=True, exist_ok=True)
    artifacts = {
        "final.md": draft,
        "claim-map.json": json.dumps(claim_map_doc, ensure_ascii=False, indent=2),
        "task_board.json": json.dumps(gate["task_board"], ensure_ascii=False, indent=2),
        "reports.json": json.dumps(store.list_rows("reports", run_id), ensure_ascii=False, indent=2),
    }
    if trust["claims"]:
        artifacts["claims.json"] = json.dumps(trust["claims"], ensure_ascii=False, indent=2)
    for name, content in artifacts.items():
        (directory / name).write_text(content, encoding="utf-8")
    store.update_final_report(run_id, draft, status="partial" if partial else "completed")
    store.append_event(run_id, "run_finalized", {"partial": partial, "reason": reason, "claims": len(claim_map_doc["claims"])})
    return {"run_id": run_id, "status": "partial" if partial else "final", "final_report_md": draft,
            "claim_map_path": str(directory / "claim-map.json"),
            "artifact_paths": {name: str(directory / name) for name in artifacts}}
