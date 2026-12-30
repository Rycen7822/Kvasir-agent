"""Completion gate: task board + service-derived claim trust + verification routing."""
from __future__ import annotations
try:
    from .claims import SUBSTANTIVE_EVIDENCE_KINDS, evaluate_claim_trust, sha256_text
    from .planner import task_board
except ImportError:
    from claims import SUBSTANTIVE_EVIDENCE_KINDS, evaluate_claim_trust, sha256_text
    from planner import task_board


def evaluate_gate(store, run_id: str, *, draft: str | None = None, trust: dict | None = None, conn=None) -> dict:
    if not store.get_run(run_id, conn=conn):
        raise ValueError(f"unknown run_id: {run_id}")
    board = task_board(store, run_id, conn=conn)
    pending = [x for x in board if x["resolution"] not in {"resolved", "cancelled"}]
    trust = trust if trust is not None else evaluate_claim_trust(store, run_id, conn=conn)

    blockers: list[str] = []
    if pending:
        blockers.append(f"pending_board_tasks:{len(pending)}")
    if trust["open_challenges"]:
        blockers.append(f"open_challenges:{len(trust['open_challenges'])}")
    blocked_claims = [
        c["claim_id"] for c in trust["claims"]
        if c.get("active", True) and c["current_trust"] in {"revoked", "suspended", "stale_dependency"}
    ]
    if blocked_claims:
        blockers.append(f"blocked_claims:{','.join(blocked_claims)}")
    if trust["needs_research_repair"]:
        blockers.append("needs_research_repair")

    latest_final = trust["latest_final_verdict"]
    latest_conf = trust["latest_confirmation"]
    conf_overturn = bool(latest_conf and latest_conf.get("confirmation_status") == "needs_correction")
    effective_verdict = latest_conf.get("verdict") if conf_overturn else (latest_final.get("verdict") if latest_final else None)
    effective_repair = latest_conf.get("repair_kind") if conf_overturn else (latest_final.get("repair_kind") if latest_final else None)
    honest_inconclusive = bool(
        latest_final
        and effective_verdict == "inconclusive"
        and effective_repair == "none"
    )
    if not honest_inconclusive:
        unverified_claims = [
            c["claim_id"] for c in trust["claims"]
            if c.get("active", True) and c["current_trust"] == "unverified" and c.get("evidence_kind") in SUBSTANTIVE_EVIDENCE_KINDS
        ]
        if unverified_claims:
            blockers.append(f"unverified_claims:{','.join(unverified_claims)}")
    if latest_final:
        if effective_verdict == "revise":
            prefix = "check_report_revise" if conf_overturn else "final_verdict_revise"
            blockers.append(f"{prefix}:{effective_repair}")
        elif effective_verdict == "inconclusive" and effective_repair == "research":
            blockers.append("inconclusive_needs_research")
        elif conf_overturn and effective_verdict not in {"pass", "inconclusive"}:
            blockers.append("check_report_needs_correction")
        if draft is not None:
            draft_sha = sha256_text(draft)
            final_sha = latest_final.get("draft_sha256")
            conf_sha = latest_conf.get("draft_sha256") if conf_overturn else None
            if (final_sha and draft_sha != final_sha) or (conf_sha and draft_sha != conf_sha):
                blockers.append("draft_changed_after_verification")

    return {
        "run_id": run_id,
        "pass": not blockers,
        "blockers": blockers,
        "pending_tasks": pending,
        "task_board": board,
        "claim_counts": trust["claim_counts"],
        "open_challenges": trust["open_challenges"],
        "stale_board_task_ids": trust["stale_board_task_ids"],
        "needs_research_repair": trust["needs_research_repair"],
        "latest_final_verdict": latest_final,
        "latest_confirmation": latest_conf,
        "scope": "task board, service-derived claim trust, and recorded verifier verdicts",
    }
