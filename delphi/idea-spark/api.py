"""Idea-Spark file operations on the shared local Delphi API."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import uuid

from delphi.api import check_fields, next_call, templates, text, worker_delivery, write_json
from .file_delivery import canonicalize_source, collect_files, prepare_file, room_covered_sources, source_fingerprint
from .schemas import ARTIFACT_TYPES
from .store import IdeaSparkStore
from . import tools
from .workflow import BREADTH_EXPLORATION, DEEP_EXPLORATION, MODE_REFERENCES, OPEN_DISCUSSION, WORKFLOW_MODES, save_checkpoint, workflow_mode

_REFERENCES = Path(__file__).parent / "resources/skills/idea-spark-usage/references"
_ROLE_FILES = {
    DEEP_EXPLORATION: {"gapfinder": "gap-finder.md", "innovator": "innovator.md", "reviewer": "reviewer.md",
                       "proposalwriter": "proposal-writer.md"},
    BREADTH_EXPLORATION: {"ideator": "breadth-ideator.md", "innovator": "breadth-ideator.md",
                          "reviewer": "breadth-reviewer.md", "portfoliowriter": "portfolio-writer.md"},
}
_SHARED_ROLE_FILES = {
    "objectionvalidator": "objection-validator.md",
    "feedbackauditor": "feedback-auditor.md",
    "proposalauditor": "proposal-auditor.md",
    "reader": "reader.md",
}
_VISIBLE_CHECKPOINT_KEYS = {
    "phase", "candidate_label", "next_action", "revision_count", "pending_receipts", "next_inputs",
    "active_gap_artifact_id", "active_candidate_artifact_id", "final_artifact_id", "stop_reason",
    "idea_pool_artifact_id", "round_index", "selected_candidate_artifact_ids",
    "uncertain_candidate_artifact_ids", "eliminated_candidate_artifact_ids",
    "coverage_complete", "termination_reason", "audit_blocked_artifact_ids",
}
_RELATIVE_DOC_LINKS = ("verification-policy.md", "parent-controller.md", "handoff-report.md")
_NO_AUTO_COVERED_ROLES = frozenset({
    "portfoliowriter",
    "proposalwriter",
    "proposalauditor",
    "objectionvalidator",
    "feedbackauditor",
    "gatekeeper",
    "breadthreviewer",
})


def _resolve_reference_links(content: str) -> str:
    resolved = content.replace("../roles/", str(_REFERENCES / "roles") + "/")
    for name in _RELATIVE_DOC_LINKS:
        resolved = resolved.replace(f"../{name}", str(_REFERENCES / name))
    return resolved
_BREADTH_BOUNDARY = (
    "Workflow: breadth_exploration. Produce research ideas and literature/review files only. "
    "Do not implement candidate methods, run experiments or claim measured performance. "
    "Rankings are provisional judgments; keep assumptions and unanswered questions explicit. "
    "Use the assigned task budget; unresolved uncertainty is allowed in a completed delivery."
)


def _call(handler, payload: dict) -> dict:
    result = json.loads(handler(payload))
    if not result.get("success"):
        raise ValueError(result.get("error", "Idea-Spark operation failed"))
    return result


def _room(room_id: str) -> dict:
    db = IdeaSparkStore().db_path
    if not db.exists():
        raise ValueError("No Idea-Spark state; use action=open")
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("select * from rooms where room_id=?", (room_id,)).fetchone()
    if not row:
        raise ValueError("unknown room_id")
    return dict(row)


def validate(args: dict, payload: dict) -> None:
    action = args["action"]
    if action == "open":
        text(args["goal"], "goal")
        args.setdefault("mode", OPEN_DISCUSSION)
        workflow_mode({"workflow_mode": args["mode"]})
        check_fields(payload, {"title", "expected_agents", "framing"})
        if "title" in payload:
            text(payload["title"], "title")
        if "expected_agents" in payload and (not isinstance(payload["expected_agents"], list)
                or any(not isinstance(x, str) or not x.strip() for x in payload["expected_agents"])):
            raise ValueError("expected_agents must be a list of nonempty names")
        if "framing" in payload and not isinstance(payload["framing"], dict):
            raise ValueError("framing must be an object")
        return
    room = _room(args["room_id"])
    if action == "prepare":
        if room["status"] in {"gated", "completed", "stopped"}:
            raise ValueError("room is closed; create another room for new work")
        check_fields(
            payload,
            {"task", "title", "artifact_type", "inputs", "phase", "round_id", "summary",
             "role_path", "role_text", "already_covered_sources", "auto_covered_sources"},
            {"task", "title", "artifact_type"},
        )
        for key in ("task", "title", "artifact_type"):
            text(payload[key], key)
        if payload["artifact_type"] not in ARTIFACT_TYPES:
            raise ValueError("unsupported artifact_type")
        if not isinstance(payload.get("inputs", []), list) or any(not isinstance(x, str) for x in payload.get("inputs", [])):
            raise ValueError("inputs must be a list of file paths")
        if "already_covered_sources" in payload and (
            not isinstance(payload["already_covered_sources"], list)
            or any(not isinstance(x, str) or not x.strip() for x in payload["already_covered_sources"])
        ):
            raise ValueError("already_covered_sources must be a list of nonempty strings")
        if "auto_covered_sources" in payload and not isinstance(payload["auto_covered_sources"], bool):
            raise ValueError("auto_covered_sources must be a boolean")
        for key in ("phase", "round_id", "summary"):
            if key in payload and not isinstance(payload[key], str):
                raise ValueError(f"{key} must be text")


def _directory(room_id: str) -> Path:
    return IdeaSparkStore().db_path.parent / "rooms" / room_id


def _contracts(room_id: str, mode: str) -> dict:
    finish = ({"gate_type": "overall", "decision": "needs_more_evidence", "rationale": "Parent decision",
               "input_artifact_ids": [], "created_by": "parent"}
              if mode == OPEN_DISCUSSION else {"status": "stopped", "stop_reason": "Parent stop reason"})
    prepare = {"task": "Focused research task", "title": "Complete report", "artifact_type": "MetaReview",
               "inputs": [], "phase": "review", "round_id": "r1"}
    if mode == BREADTH_EXPLORATION:
        prepare.update(task="Develop one distinct research mechanism for the assigned direction; ideas only, no experiments",
                       title="Candidate idea", artifact_type="IdeaCard", phase="ideate")
    return templates(_directory(room_id), {
        "prepare": prepare,
        "update": {"checkpoint": {"phase": "review", "next_action": "Parent's next decision"}},
        "finish": finish,
    })


def _room_artifacts(room_id: str) -> list[dict]:
    db = IdeaSparkStore().db_path
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(x) for x in conn.execute(
            "select artifact_id, artifact_type, producer_agent, title, file_path, status from artifacts "
            "where room_id=? order by rowid desc", (room_id,))]


def _status(args: dict) -> dict:
    room = _room(args["room_id"])
    metadata = json.loads(room["metadata_json"])
    mode = workflow_mode(metadata)
    limit = args.get("limit", 20)
    db = IdeaSparkStore().db_path
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        artifacts = [dict(x) for x in conn.execute(
            "select artifact_id, artifact_type, producer_agent, title, file_path, status from artifacts "
            "where room_id=? order by rowid desc", (args["room_id"],))]
        counts = {name: conn.execute(f"select count(*) from {name} where room_id=?", (args["room_id"],)).fetchone()[0]
                  for name in ("artifacts", "messages", "gates", "open_needs")}
        gate = conn.execute("select gate_id, gate_type, decision from gates where room_id=? order by rowid desc limit 1",
                            (args["room_id"],)).fetchone()
    index = _directory(args["room_id"]) / "artifact-index.json"
    write_json(index, artifacts)
    state = metadata.get("workflow_state", {})
    visible = {
        key: (value[:200] if isinstance(value, str) else value[:limit] if isinstance(value, list) else value)
        for key, value in state.items()
        if key in _VISIBLE_CHECKPOINT_KEYS
    }
    selected = [{**item, "title": (item["title"] or "")[:160], "producer_agent": item["producer_agent"][:160]}
                for item in artifacts[:limit]]
    final = next((x["file_path"] for x in artifacts if x["artifact_id"] == state.get("final_artifact_id")), None)
    covered = room_covered_sources(artifacts, limit=limit)
    return {"room_id": args["room_id"], "mode": mode, "status": room["status"], "checkpoint": visible,
            "counts": counts, "artifacts": selected, "has_more": len(artifacts) > limit,
            "covered_sources": covered["items"], "covered_sources_count": covered["total"],
            "artifact_index_path": str(index), "database_path": str(db), "final_file_path": final,
            "latest_gate": dict(gate) if gate else None,
            "is_terminal": room["status"] in {"gated", "completed", "stopped"}}


def dispatch(args: dict, payload: dict, identities: dict) -> dict:
    action = args["action"]
    if action == "open":
        room_id = identities["room_id"]
        store = IdeaSparkStore()
        store.initialize()
        with store.connect() as conn:
            exists = conn.execute("select 1 from rooms where room_id=?", (room_id,)).fetchone()
        if not exists:
            _call(tools.idea_spark_room_create, {"room_id": room_id, "title": payload.get("title", args["goal"][:120]),
                  "topic": args["goal"], "workflow_mode": args["mode"], "metadata": payload})
        bound = {**args, "room_id": room_id}
        paths = _contracts(room_id, args["mode"])
        policy = _directory(room_id) / "controller.md"
        policy_text = _resolve_reference_links(
            (_REFERENCES / "modes" / MODE_REFERENCES[args["mode"]]).read_text(encoding="utf-8")
        ).replace("`idea_spark_gate_record`", "`ka_delphi(action=finish)`")
        policy.write_text(policy_text
                          + "\n\n# Pi tool operations\nUse ka_delphi with workflow=idea_spark. "
                          "Prepare complete files, launch/wait through native host tools, collect receipt_paths, "
                          "then update parent checkpoints. Finish uses the supplied mode-specific input template. "
                          "Open discussion's gate_record is performed by action=finish. "
                          "Read the complete selected policy and referenced role instructions. "
                          "Parent decisions and native completion are separate; finite budgets permit stopping.\n",
                          encoding="utf-8")
        worker = {"agent_id": "ideator-1", "role": "Ideator"} if args["mode"] == BREADTH_EXPLORATION else {"agent_id": "reviewer-1"}
        return {"room_id": room_id, "mode": args["mode"], "status": "open", "supported_modes": list(WORKFLOW_MODES), "default_mode": OPEN_DISCUSSION,
                "instruction_path": str(policy), "input_templates": paths,
                "workflow_script_path": str(Path(__file__).resolve().with_name("ideaspark_workflow.wf")),
                "workflow_args": {
                    "kvasir_root": str(Path(__file__).resolve().parents[2]),
                    "project": str(Path(args["project"]).resolve()),
                    "room_id": room_id,
                    "mode": args["mode"],
                },
                "instruction": "Read instruction_path, edit the prepare template, then use next_call. Read only selected role references.",
                "next_call": next_call(bound, "prepare", **worker, input_path=paths["prepare"], request_id="req_" + uuid.uuid4().hex)}
    if action == "status":
        return _status(args)
    mode = workflow_mode(json.loads(_room(args["room_id"])["metadata_json"]))
    if action == "prepare":
        receipt = prepare_file(SimpleNamespace(room_id=args["room_id"], agent_id=args["agent_id"],
            title=payload["title"], artifact_type=payload["artifact_type"], role=args.get("role", ""),
            phase=payload.get("phase", ""), round_id=payload.get("round_id", ""), summary=payload.get("summary", "")),
            artifact_id=identities["artifact_id"])
        inputs = [str(Path(x).expanduser().resolve()) for x in payload.get("inputs", [])]
        instructions = f"Role: {args.get('role', args['agent_id'])}\nTask: {payload['task']}\nInput files: {json.dumps(inputs)}"
        role_key = args.get("role", "").lower().replace(" ", "").replace("_", "").replace("-", "")
        role_template = payload.get("role_text", f"Role: {args.get('role', args['agent_id'])}")
        role_file = _ROLE_FILES.get(mode, {}).get(role_key) or _SHARED_ROLE_FILES.get(role_key)
        if role_file and not payload.get("role_text"):
            role_template = _resolve_reference_links((_REFERENCES / "roles" / role_file).read_text(encoding="utf-8"))
        if mode == BREADTH_EXPLORATION and not role_template.startswith(_BREADTH_BOUNDARY):
            role_template = _BREADTH_BOUNDARY + "\n\n" + role_template
        instructions = role_template + "\n\n" + instructions
        exclude_auto = role_key in _NO_AUTO_COVERED_ROLES or (mode == BREADTH_EXPLORATION and role_key == "reviewer")
        if "already_covered_sources" in payload:
            raw_covered = payload.get("already_covered_sources") or []
        elif payload.get("auto_covered_sources", True) and not exclude_auto:
            raw_covered = [item["source"] for item in room_covered_sources(_room_artifacts(args["room_id"]), limit=30)["items"]]
        else:
            raw_covered = []
        canon_covered = list(dict.fromkeys(
            canon for raw in raw_covered
            for canon in (canonicalize_source(raw),) if canon
        ))[:30]
        covered_manifest = [
            {"source": canon, "fingerprint": source_fingerprint(canon)}
            for canon in canon_covered
        ]
        if covered_manifest:
            lines = [
                "\n\n# Already-Covered Sources (Negative Manifest — Skip & Hunt Uncovered Blind Spots)",
                "The room has already covered these canonical sources:",
                *(f"- [{item['fingerprint']}] {item['source']}" for item in covered_manifest),
                "Rule: Do NOT re-read or re-summarize these already-covered sources unless refuting a specific "
                "claim. Prioritize uncovered literature, cross-community alias work, and counterexamples.",
            ]
            instructions += "\n".join(lines)
        scratch = Path(args["project"]) / ".work/delphi" / receipt["artifact_id"]
        result = {"room_id": args["room_id"], "artifact_id": receipt["artifact_id"], "receipt_path": receipt["receipt_path"],
                  "agent_id": args["agent_id"], "role_template": role_template,
                  "file_path": receipt["file_path"], "scratch_path": str(scratch), "input_paths": inputs,
                  "instructions": worker_delivery(instructions, Path(receipt["file_path"]), scratch),
                  "execution_owner": "native_host", "input_templates": _contracts(args["room_id"], mode),
                  "next_call": next_call(args, "collect", receipt_paths=[receipt["receipt_path"]])}
        if covered_manifest:
            result["already_covered_sources"] = covered_manifest
        return result
    if action == "collect":
        results = []
        for name in args["receipt_paths"]:
            try:
                receipt = json.loads(Path(name).read_text(encoding="utf-8"))
                if receipt.get("room_id") != args["room_id"]:
                    raise ValueError("receipt belongs to another room")
                item = collect_files([name])["deliveries"][0]
                results.append({**item, "file_path": receipt.get("file_path")})
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                results.append({"receipt_path": name, "success": False, "error": str(exc)[:240]})
        return {"ok": all(x.get("success") for x in results), "room_id": args["room_id"], "deliveries": results,
                "next_call": next_call(args, "update", input_path=_contracts(args["room_id"], mode)["update"])}
    if action == "update":
        operations = {"messages": tools.idea_spark_message_post, "links": tools.idea_spark_artifact_link,
                      "needs": tools.idea_spark_need_create, "need_updates": tools.idea_spark_need_update,
                      "artifact_statuses": tools.idea_spark_artifact_status_update, "gates": tools.idea_spark_gate_record}
        check_fields(payload, {"checkpoint", *operations})
        for name in operations:
            if name in payload and (not isinstance(payload[name], list) or any(not isinstance(x, dict) for x in payload[name])):
                raise ValueError(f"{name} must be a list of objects")
            if any(x.get("room_id", args["room_id"]) != args["room_id"] for x in payload.get(name, [])):
                raise ValueError("update cannot address a different room")
        results = []
        for name, handler in operations.items():
            for item in payload.get(name, []):
                results.append({"kind": name, **json.loads(handler({**item, "room_id": args["room_id"]}))})
        if "checkpoint" in payload:
            results.append({"kind": "checkpoint", **save_checkpoint(args["room_id"], payload["checkpoint"])})
        return {"ok": all(x.get("success") for x in results), "room_id": args["room_id"], "updates": results,
                "next_call": next_call(args, "status")}
    if action == "finish":
        if mode == OPEN_DISCUSSION:
            check_fields(payload, {"gate_type", "decision", "rationale", "input_artifact_ids", "score", "status_updates",
                                   "created_by", "decided_by", "metadata"}, {"gate_type", "decision", "rationale"})
            if _room(args["room_id"])["status"] == "gated":
                with IdeaSparkStore().connect() as conn:
                    gate = conn.execute("select * from gates where room_id=? order by rowid desc limit 1",
                                        (args["room_id"],)).fetchone()
                if not gate or any(payload[key] != gate[key] for key in ("gate_type", "decision", "rationale")):
                    raise ValueError("room already finished with a different gate; create a new room")
                result = {"success": True, "gate_id": gate["gate_id"], "room_status": "gated", "idempotent": True}
            else:
                result = _call(tools.idea_spark_gate_record, {**payload, "room_id": args["room_id"], "close_room": True})
        else:
            if payload.get("status") not in {"completed", "stopped"}:
                raise ValueError("finish requires completed or stopped")
            result = save_checkpoint(args["room_id"], payload)
        exported = _call(tools.idea_spark_room_export, {"room_id": args["room_id"]})
        path = _directory(args["room_id"]) / "handoff.md"
        path.write_text(exported["markdown"], encoding="utf-8")
        return {**result, "room_id": args["room_id"], "handoff_path": str(path), "next_call": next_call(args, "status")}
    raise ValueError("unsupported Idea-Spark action")
