"""Prepare Frontier's whole-answer verification, local arbitration, and Stage-2 report checking."""
from __future__ import annotations
import json
try:
    from .claims import _report_verifier_mode, partition_report_origins, sha256_text
    from .planner import require_active_run
    from .delegation import prepare_delegations, report_content
except ImportError:
    from claims import _report_verifier_mode, partition_report_origins, sha256_text
    from planner import require_active_run
    from delegation import prepare_delegations, report_content


def verify_run(store, run_id: str, args: dict, *, allocation_ids: list[str] | None = None) -> dict:
    run = require_active_run(store, run_id)
    mode = args.get("mode", "final")
    if mode == "final":
        draft = args.get("draft")
        if not isinstance(draft, str) or not draft.strip():
            raise ValueError("final verifier requires the complete draft")
        name = "final_verifier"
        draft_sha = sha256_text(draft)
        frozen_inputs = {"mode": "final", "draft_sha256": draft_sha}
        prompt = (
            f"Original question:\n{run['user_goal']}\n\n"
            f"Frozen draft SHA-256: {draft_sha}\n\n"
            f"Complete proposed answer:\n{draft}"
        )
    elif mode == "local":
        conflict, ids = args.get("conflict"), args.get("report_ids")
        if not isinstance(conflict, str) or not conflict.strip():
            raise ValueError("local verifier requires a specific conflict")
        if not isinstance(ids, list) or any(not isinstance(x, str) or not x.strip() for x in ids):
            raise ValueError("local verifier report_ids must be a list of nonempty strings")
        ids = list(dict.fromkeys(x.strip() for x in ids))
        if len(ids) < 2:
            raise ValueError("local verifier requires at least two different report_ids")
        reports = [store.get_report(x) for x in ids]
        if any(not x or x["run_id"] != run_id for x in reports):
            raise ValueError("local verifier reports must belong to this run")
        producers = {x["task_id"] for x in reports}
        if len(producers) < 2:
            raise ValueError("local verifier requires reports from different assignments")
        name = "local_verifier"
        report_hashes = {}
        _, _, shared_origins, unique_origins = partition_report_origins(reports)
        prompt = f"Original question:\n{run['user_goal']}\n\nConflict to resolve from sources:\n{conflict}\n"
        if shared_origins or unique_origins:
            lines = ["\n# Origin Independence Breakdown (Anti-Echo)"]
            if shared_origins:
                lines.append("Shared origins repeated across reports (count each as ONE origin, NEVER N independent votes):")
                lines.extend(
                    f"- [{item['fingerprint']}] {item['origin']} (repeated in {', '.join(item['report_ids'])})"
                    for item in shared_origins
                )
            if unique_origins:
                lines.append("Unique-origin evidence cited by a single report (spotlight — do NOT let repeated shared claims drown out lone-origin evidence):")
                lines.extend(
                    f"- [{item['fingerprint']}] {item['origin']} (unique to {item['report_id']})"
                    for item in unique_origins
                )
            prompt += "\n".join(lines) + "\n"
        for report in reports:
            body = report_content(report)
            digest = sha256_text(body)
            report_hashes[report["report_id"]] = digest
            prompt += f"\nFull report {report['report_id']} ({report['role']}, sha256={digest[:16]}):\n{body}\n"
        frozen_inputs = {
            "mode": "local",
            "report_hashes": report_hashes,
            "origin_breakdown": {"shared_origins": shared_origins, "unique_origins": unique_origins},
        }
    elif mode == "check_report":
        draft = args.get("draft")
        first_report_id = args.get("first_report_id")
        if not isinstance(draft, str) or not draft.strip():
            raise ValueError("check_report requires the complete frozen draft")
        if not isinstance(first_report_id, str) or not first_report_id.strip():
            raise ValueError("check_report requires first_report_id naming a Stage-1 verifier report")
        first_report = store.get_report(first_report_id)
        if not first_report or first_report["run_id"] != run_id:
            raise ValueError("first_report_id must belong to this run")
        first_task = store.get_task(first_report["task_id"]) if first_report.get("task_id") else None
        if _report_verifier_mode(first_report, {first_task["task_id"]: first_task} if first_task else None) != "final":
            raise ValueError("first_report_id must reference a final Stage-1 verifier report")
        name = "report_checker"
        draft_sha = sha256_text(draft)
        first_raw = json.loads(first_task.get("raw_json") or "{}") if first_task else {}
        first_frozen = first_raw.get("frozen_inputs")
        first_draft_sha = first_frozen.get("draft_sha256") if isinstance(first_frozen, dict) else None
        if first_draft_sha and first_draft_sha != draft_sha:
            raise ValueError("check_report draft does not match Stage-1 verifier's frozen draft")
        first_body = report_content(first_report)
        first_sha = sha256_text(first_body)
        frozen_inputs = {
            "mode": "check_report",
            "draft_sha256": draft_sha,
            "first_report_id": first_report_id,
            "first_report_sha256": first_sha,
            "first_verifier_task_id": first_report["task_id"],
        }
        prompt = (
            f"Original question:\n{run['user_goal']}\n\n"
            f"Frozen draft SHA-256: {draft_sha}\n"
            f"Stage-1 verifier report ({first_report_id}, sha256={first_sha[:16]}):\n{first_body}\n\n"
            f"Complete frozen proposed answer:\n{draft}"
        )
    else:
        raise ValueError("verification mode must be final, local, or check_report")
    return prepare_delegations(
        store,
        run_id,
        {"tasks": [{"agent": name, "prompt": prompt,
                    "system_prompt": "", "task_ids": args.get("task_ids", []),
                    "frozen_inputs": frozen_inputs, "verifier_mode": mode}]},
        allocation_ids=allocation_ids,
        expand_attachments=False,
        _allow_verifier_fields=True,
    )
