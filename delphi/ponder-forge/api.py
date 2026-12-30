"""Ponder's full high/max workflow through native assignments and durable files."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from delphi.api import check_fields, next_call, templates, text, worker_delivery, write_json
from .claims import UPDATE_OPS, _task_verifier_mode, dispatch_update, evaluate_claim_trust, parse_verifier_report
from .delegation import prepare_delegations, record_dispatch, report_content
from .planner import plan_run
from .profiles import select_profile
from .renderer import render_final_report
from .report_ingest import ingest_report
from .store import PonderForgeStore
from .strategy import coordinator_prompt, team_effort
from .swarm import normalize_swarm_budget
from .verifier import verify_run


def _store() -> PonderForgeStore:
    return PonderForgeStore()


def _run(run_id: str) -> dict:
    store = _store()
    if not store.db_path.exists():
        raise ValueError("No Ponder state; use action=open")
    run = store.get_run(run_id)
    if not run:
        raise ValueError("unknown run_id")
    return run


def validate(args: dict, payload: dict) -> None:
    action = args["action"]
    if action == "open":
        text(args["goal"], "goal")
        args.setdefault("effort", "max")
        check_fields(payload, {"profile", "constraints", "budget"})
        select_profile(args["goal"], requested=payload.get("profile", "auto"))
        normalize_swarm_budget(payload.get("budget"))
        if not isinstance(payload.get("constraints", ""), str):
            raise ValueError("constraints must be text")
        return
    _run(args["run_id"])
    if action == "prepare":
        check_fields(payload, {"tasks"}, {"tasks"})
        if not isinstance(payload["tasks"], list) or not 1 <= len(payload["tasks"]) <= 20:
            raise ValueError("prepare requires 1 to 20 assignments")
    elif action == "verify":
        check_fields(payload, {"mode", "draft_path", "conflict", "report_ids", "task_ids", "first_report_id"})
        mode = payload.get("mode", "final")
        if mode in {"final", "check_report"}:
            text(payload.get("draft_path"), "draft_path")
            # Reserve the exact frozen draft assigned to this verifier and reject changed-request reuse.
            payload["draft"] = text(Path(payload["draft_path"]).read_text(encoding="utf-8"), "complete draft")
            if mode == "check_report":
                text(payload.get("first_report_id"), "first_report_id")
        elif mode != "local":
            raise ValueError("verification mode must be final, local, or check_report")
    elif action == "update":
        op = payload.get("op")
        if op not in UPDATE_OPS:
            raise ValueError(f"update op must be one of {', '.join(sorted(UPDATE_OPS))}")
    elif action == "record":
        if args["status"] not in {"started", "cancelled"}:
            raise ValueError("record status must be started or cancelled")
        if args["status"] == "started":
            text(args.get("host_agent_id"), "host_agent_id")
        elif "host_agent_id" in args:
            raise ValueError("cancelled record omits host_agent_id")
    elif action == "finish":
        if args.get("status", "completed") not in {"completed", "partial"}:
            raise ValueError("finish status must be completed or partial")
        check_fields(payload, {"reason", "claim_map", "editorial_gaps", "embedded_receipts"})
        if args.get("status") == "partial":
            text(payload.get("reason"), "partial reason")
        elif "reason" in payload:
            raise ValueError("reason is only used for partial finish")
        text(Path(args["file_path"]).read_text(encoding="utf-8"), "complete final draft")


def _contracts(run_id: str) -> dict:
    return templates(_store().run_dir(run_id), {
        "plan": {"tasks": [{"description": "Sub-question", "owners": [], "resolution": "open"}]},
        "prepare": {"tasks": [{"agent": "researcher", "system_prompt": "", "prompt": "Focused work", "task_ids": []}]},
        "verify": {"mode": "final", "draft_path": "/absolute/project/draft.md"},
        "local_verify": {"mode": "local", "conflict": "Specific conflict", "report_ids": []},
        "check_report": {"mode": "check_report", "draft_path": "/absolute/project/draft.md", "first_report_id": "report_id"},
        "register_claims": {"op": "register_claims", "claims": [{"claim_id": "C1", "statement": "Claim text", "evidence_kind": "analytical", "depends_on": [], "evidence_origins": []}]},
        "retire_claims": {"op": "retire_claims", "claim_ids": ["C1"], "reason": "Superseded or retracted"},
        "record_verdict": {"op": "record_verdict", "verifier_mode": "final", "verdict": "pass", "repair_kind": "none", "rationale": "Summary", "findings": [], "confirmed_claim_ids": []},
        "challenge_claim": {"op": "challenge_claim", "claim_id": "C1", "reason": "Concrete counterexample or contradiction"},
        "partial_finish": {"reason": "Observed interruption or budget exhaustion"},
        "collect_metadata": {"status": "finished"},
    })


def _delivery(task_id: str) -> Path:
    return _store().state_dir / "deliveries" / task_id


def _assignments(args: dict, result: dict) -> dict:
    assignments = []
    for item in result["assignments"]:
        directory = _delivery(item["task_id"])
        output, receipt = directory / "result.md", directory / "receipt.json"
        data = {"version": 1, "db_path": str(_store().db_path), "run_id": args["run_id"],
                "task_id": item["task_id"], "report_id": "report_" + item["task_id"],
                "file_path": str(output), "status": "finished"}
        if not receipt.exists():
            write_json(receipt, data)
        scratch = Path(args["project"]) / ".work/delphi" / item["task_id"]
        instructions = worker_delivery(item["system_prompt"] + "\n\n" + item["prompt"], output, scratch)
        entry = {"task_id": item["task_id"], "agent": item["agent"], "task_ids": item["task_ids"],
                 "role_template": item["role_template"],
                 "instructions": instructions, "file_path": str(output), "receipt_path": str(receipt),
                 "scratch_path": str(scratch)}
        if item.get("frozen_attachments") or item.get("frozen_inputs") or item.get("held_sources_manifest"):
            manifest = directory / "frozen-manifest.json"
            if not manifest.exists():
                write_json(manifest, {
                    "run_id": args["run_id"],
                    "task_id": item["task_id"],
                    "frozen_attachments": item.get("frozen_attachments", []),
                    "frozen_inputs": item.get("frozen_inputs", {}),
                    "held_sources_manifest": item.get("held_sources_manifest", []),
                })
            entry["frozen_manifest_path"] = str(manifest)
        assignments.append(entry)
    return {"run_id": args["run_id"], "assignments": assignments, "execution_owner": "native_host",
            "instruction": "Launch with native tools, record only confirmed starts, then wait and collect complete files. A retry does not authorize redispatch.",
            "next_call": next_call(args, "collect", receipt_paths=[x["receipt_path"] for x in assignments])}


def _status(args: dict) -> dict:
    run = _run(args["run_id"])
    store, limit = _store(), args.get("limit", 20)
    with closing(sqlite3.connect(store.db_path.as_uri() + "?mode=ro", uri=True, timeout=30.0)) as conn:
        conn.row_factory = sqlite3.Row
        board = [dict(x) for x in conn.execute("select node_id, status, input_json from workflow_nodes "
                                             "where run_id=? and node_type='research_task'", (args["run_id"],))]
        tasks = [dict(x) for x in conn.execute("select task_id, role, status, hermes_subagent_id as host_agent_id from agent_tasks "
            "where run_id=? order by case when status in ('queued','running') then 0 else 1 end, rowid desc", (args["run_id"],))]
        reports = [dict(x) for x in conn.execute("select report_id, task_id, role, title, confidence from reports "
                                               "where run_id=? order by rowid desc", (args["run_id"],))]
        if args.get("task_id") and not any(x["task_id"] == args["task_id"] for x in tasks):
            raise ValueError("task_id does not belong to this run")
        selected = [x for x in reports if not args.get("task_id") or x["task_id"] == args["task_id"]][:limit]
        for item in selected:
            path = store.state_dir / "reports" / (item["report_id"] + ".md")
            if not path.exists():
                row = conn.execute("select * from reports where report_id=?", (item["report_id"],)).fetchone()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(report_content(dict(row)), encoding="utf-8")
            item["file_path"] = str(path)
            item["title"] = (item["title"] or "")[:160]
            item["role"] = item["role"][:160]
    questions = [{"id": x["node_id"], "resolution": x["status"], **json.loads(x["input_json"])} for x in board]
    trust = evaluate_claim_trust(store, args["run_id"])
    echo = trust.get("echo_metrics", {})
    echo_summary = {
        "total_origin_mentions": echo.get("total_origin_mentions", 0),
        "unique_origin_count": echo.get("unique_origin_count", 0),
        "source_echo_ratio": echo.get("source_echo_ratio", 0.0),
        "duplicate_origin_count": len(echo.get("duplicate_origins") or []),
        "unique_origin_count_single_report": len(echo.get("unique_origins") or []),
        "single_origin_echo_claims": echo.get("single_origin_echo_claims", []),
    }
    history = store.run_dir(args["run_id"]) / "history-index.json"
    write_json(history, {"task_board": questions, "assignments": tasks, "reports": reports,
                         "claims": trust["claims"],
                         "claim_counts": trust["claim_counts"], "open_challenges": trust["open_challenges"],
                         "needs_research_repair": trust["needs_research_repair"], "echo_summary": echo_summary})
    visible_tasks = [x for x in tasks if not args.get("task_id") or x["task_id"] == args["task_id"]]
    counts = {status: sum(x["status"] == status for x in tasks) for status in {x["status"] for x in tasks}}
    batch_limit = json.loads(run.get("budget_json") or "{}").get("delegate_batch_size", 20)
    return {"run_id": args["run_id"], "status": run["status"], "effort": team_effort(run),
            "delegate_batch_size": batch_limit if isinstance(batch_limit, int) and not isinstance(batch_limit, bool) else 20,
            "task_counts": counts,
            "task_board": [{**x, "description": x["description"][:200], "notes": x.get("notes", "")[:200],
                            "owners": [name[:160] for name in x.get("owners", [])[:limit]]} for x in questions[:limit]],
            "assignments": [{**x, "role": x["role"][:160], "host_agent_id": (x["host_agent_id"] or "")[:1024] or None}
                            for x in visible_tasks[:limit]], "reports": selected,
            "claims_summary": {
                "claim_counts": trust["claim_counts"],
                "open_challenges_count": len(trust["open_challenges"]),
                "stale_board_task_ids": trust["stale_board_task_ids"],
                "needs_research_repair": trust["needs_research_repair"],
                "latest_final_verdict": (
                    {"verdict_id": trust["latest_final_verdict"]["verdict_id"],
                     "verdict": trust["latest_final_verdict"]["verdict"],
                     "repair_kind": trust["latest_final_verdict"]["repair_kind"]}
                    if trust["latest_final_verdict"] else None
                ),
                "latest_confirmation": trust["latest_confirmation"],
            },
            "echo_summary": echo_summary,
            "has_more": max(len(questions), len(visible_tasks), len(reports)) > limit,
            "history_index_path": str(history), "database_path": str(store.db_path),
            "final_file_path": str(store.run_dir(args["run_id"]) / "final.md") if run.get("final_report_md") else None}


def _verify_claim_map(project: str, claim_map_path: str | None) -> dict:
    project_root = Path(project).resolve()
    if not (project_root / "Kvasir-agent" / "research.yaml").is_file():
        return {"checked": False, "reason": "kvasir_not_initialized"}
    if not claim_map_path:
        return {"checked": False, "reason": "claim_map_missing"}
    resolved_map = Path(claim_map_path).resolve()
    try:
        resolved_map.relative_to(project_root)
    except ValueError:
        return {"checked": False, "reason": "claim_map_outside_project"}
    from kvasir_agent.services.evidence import EvidenceService
    svc = EvidenceService(str(project_root))
    result = svc.verify_claim_map_file(str(resolved_map))
    if not result.get("ok") and result.get("issues") == ["invalid_claim_map"]:
        try:
            doc = json.loads(resolved_map.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return result
        if isinstance(doc, dict) and doc.get("claims") == []:
            issues: list[str] = []
            rel, expected = doc.get("deliverable_path"), doc.get("deliverable_sha256")
            if rel is not None or expected is not None:
                if not isinstance(rel, str) or not isinstance(expected, str) or len(expected) != 64:
                    issues.append("deliverable_receipt_invalid")
                else:
                    target = (project_root / rel).resolve()
                    try:
                        target.relative_to(project_root)
                    except ValueError:
                        issues.append("deliverable_missing")
                    else:
                        if not target.is_file():
                            issues.append("deliverable_missing")
                        elif hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                            issues.append("deliverable_hash_mismatch")
            from kvasir_agent.services.evidence import EvidenceError
            for idx, item in enumerate(doc.get("embedded_receipts") or []):
                if not isinstance(item, dict):
                    issues.append(f"embedded_receipts[{idx}]:bare_passed_label_without_evidence")
                elif isinstance(item.get("run_id"), str) and item["run_id"].strip():
                    rid = item["run_id"].strip()
                    try:
                        issues.extend(f"embedded_receipts[{idx}]:{rid}:{x}" for x in svc._verify_run_receipt(svc.state.read_run(rid)))
                    except EvidenceError as exc:
                        issues.append(f"embedded_receipts[{idx}]:{rid}:{exc.kind}")
                elif not item.get("verdict_id") and not item.get("sha256"):
                    issues.append(f"embedded_receipts[{idx}]:bare_passed_label_without_evidence")
            return {"checked": True, "ok": not issues, "issues": sorted(set(issues))}
    return result


def _collect(args: dict, payload: dict) -> dict:
    check_fields(payload, {"status", "title", "confidence", "evidence_kind", "outcome", "origins"})
    store = _store()
    if args.get("receipt_paths"):
        deliveries = []
        for name in args["receipt_paths"]:
            try:
                receipt = json.loads(Path(name).read_text(encoding="utf-8"))
                if receipt.get("version") != 1 or receipt.get("db_path") != str(store.db_path) or receipt.get("run_id") != args["run_id"]:
                    raise ValueError("receipt belongs to another project/run or has an unsupported version")
                data = {**{key: value for key, value in args.items() if key != "receipt_paths"},
                        "task_id": receipt["task_id"], "file_path": receipt["file_path"]}
                meta = {key: receipt[key] for key in ("status", "title", "confidence", "evidence_kind", "outcome") if key in receipt}
                result = _collect(data, meta)
                deliveries.append({"receipt_path": name, **result})
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                deliveries.append({"receipt_path": name, "ok": False, "error": str(exc)[:240]})
        return {"ok": all(x.get("ok", True) for x in deliveries), "run_id": args["run_id"], "deliveries": deliveries}
    content = text(Path(args["file_path"]).read_text(encoding="utf-8"), "complete report")
    result = ingest_report(store, {**payload, "run_id": args["run_id"], "task_id": args["task_id"],
        "report_id": "report_" + args["task_id"], "status": args.get("status", payload.get("status", "finished")), "content": content})
    path = store.state_dir / "reports" / (result["report_id"] + ".md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    out = {"ok": True, **result, "file_path": str(path), "next_call": next_call(args, "status")}
    task = store.get_task(args["task_id"])
    vmode = _task_verifier_mode(task)
    if vmode is not None:
        out["parsed_verdict_suggestion"] = parse_verifier_report(content, mode=vmode)
    return out


def dispatch(args: dict, payload: dict, identities: dict) -> dict:
    store, action = _store(), args["action"]
    if action == "open":
        store.initialize()
        run = store.get_run(identities["run_id"])
        if not run:
            run = store.create_run(args["goal"], select_profile(args["goal"], requested=payload.get("profile", "auto")),
                budget=normalize_swarm_budget(payload.get("budget")).as_dict(),
                config={"constraints": payload.get("constraints", ""), "team_effort": args["effort"]}, run_id=identities["run_id"])
        bound = {**args, "run_id": run["run_id"]}
        policy = store.run_dir(run["run_id"]) / "controller.md"
        policy.parent.mkdir(parents=True, exist_ok=True)
        policy.write_text(coordinator_prompt(run, tool_project=args["project"]), encoding="utf-8")
        paths = _contracts(run["run_id"])
        effort = team_effort(run)
        return {"run_id": run["run_id"], "status": run["status"], "effort": effort, "profile": run["profile"],
                "instruction_path": str(policy), "input_templates": paths,
                "workflow_script_path": str(Path(__file__).resolve().with_name("ponder_workflow.wf")),
                "workflow_args": {
                    "kvasir_root": str(Path(__file__).resolve().parents[2]),
                    "project": str(Path(args["project"]).resolve()),
                    "run_id": run["run_id"],
                    "effort": effort,
                },
                "instruction": "Read the complete controller policy once, then edit the plan template and use next_call.",
                "next_call": next_call(bound, "plan", input_path=paths["plan"])}
    if action == "status":
        return _status(args)
    if action == "plan":
        check_fields(payload, {"tasks"}, {"tasks"})
        result = plan_run(store, args["run_id"], payload)
        path = store.run_dir(args["run_id"]) / "task-board.json"
        write_json(path, result["task_board"])
        return {"run_id": args["run_id"], "task_board": result["task_board"][:20], "task_board_path": str(path),
                "next_call": next_call(args, "prepare", input_path=_contracts(args["run_id"])["prepare"], request_id="req_" + uuid.uuid4().hex)}
    if action == "prepare":
        return _assignments(args, prepare_delegations(store, args["run_id"], payload, allocation_ids=identities["task_ids"]))
    if action == "record":
        return record_dispatch(store, args["run_id"], args["task_id"], host_agent_id=args.get("host_agent_id"), cancelled=args["status"] == "cancelled")
    if action == "collect":
        return _collect(args, payload)
    if action == "update":
        effective_payload = dict(payload)
        if effective_payload.get("op") == "challenge_claim" and "challenge_id" not in effective_payload and identities.get("challenge_id"):
            effective_payload["challenge_id"] = identities["challenge_id"]
        elif effective_payload.get("op") == "record_verdict" and "verdict_id" not in effective_payload and identities.get("verdict_id"):
            effective_payload["verdict_id"] = identities["verdict_id"]
        result = dispatch_update(store, args["run_id"], effective_payload)
        claims_path = store.run_dir(args["run_id"]) / "claims.json"
        write_json(claims_path, result.get("claims", []))
        return {**{k: v for k, v in result.items() if k != "claims"}, "claims_path": str(claims_path)}
    if action == "verify":
        spec = dict(payload)
        if spec.get("mode", "final") in {"final", "check_report"}:
            spec.pop("draft_path")
        return _assignments(args, verify_run(store, args["run_id"], spec, allocation_ids=identities["task_ids"]))
    if action == "finish":
        result = render_final_report(
            store,
            args["run_id"],
            Path(args["file_path"]).read_text(encoding="utf-8"),
            partial=args.get("status") == "partial",
            reason=payload.get("reason", ""),
            claim_map=payload.get("claim_map"),
            editorial_gaps=payload.get("editorial_gaps"),
            embedded_receipts=payload.get("embedded_receipts"),
            project=args["project"],
        )
        claim_map_path = result.get("claim_map_path") or (result.get("artifact_paths") or {}).get("claim-map.json")
        return {
            **{key: value for key, value in result.items() if key != "final_report_md"},
            "claim_map_verification": _verify_claim_map(args["project"], claim_map_path),
        }
    raise ValueError("unsupported Ponder action")
