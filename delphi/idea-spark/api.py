"""Idea-Spark file operations on the shared local Delphi API."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import uuid

from delphi.api import check_fields, next_call, templates, text, worker_delivery, write_json
from .file_delivery import canonicalize_source, collect_files, prepare_file, room_covered_sources, source_fingerprint
from .schemas import ARTIFACT_TYPES
from .store import IdeaSparkStore, validate_room_id, with_retry
from . import tools
from .workflow import BREADTH_EXPLORATION, DEEP_EXPLORATION, MODE_REFERENCES, OPEN_DISCUSSION, TERMINAL_STATUSES, WORKFLOW_MODES, save_checkpoint, workflow_mode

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
    "reviewer",
    "priorartbreaker",
    "feasibilitybreaker",
    "skepticalac",
    "experimentplanner",
    "adjudicator",
    "breadthadjudicator",
})
_REVIEW_PHASES = frozenset({"review", "re_review", "stage1_review", "stage1_rereview"})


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


@contextmanager
def _ro_connect() -> Iterator[sqlite3.Connection]:
    with ExitStack() as stack:
        try:
            conn = stack.enter_context(IdeaSparkStore().connect_readonly())
        except FileNotFoundError as exc:
            raise ValueError("No Idea-Spark state; use action=open") from exc
        yield conn


def _atomic_write_text(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _summarize_errors(items: list[dict], label: str) -> str:
    errs = [str(x.get("error") or "failed") for x in items if not x.get("success")]
    return "; ".join(errs)[:400] or f"{label} failed"


def _room(room_id: str) -> dict:
    def run() -> dict:
        with _ro_connect() as conn:
            row = conn.execute("select * from rooms where room_id=?", (room_id,)).fetchone()
        if not row:
            raise ValueError("unknown room_id")
        return dict(row)

    return with_retry(run)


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
        if room["status"] in TERMINAL_STATUSES:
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
    validate_room_id(room_id)
    rooms_root = (IdeaSparkStore().db_path.resolve().parent / "rooms").resolve()
    target = (rooms_root / room_id).resolve()
    if target.parent != rooms_root:
        raise ValueError("invalid room_id directory")
    return target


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


def _room_artifacts(room_id: str, conn: sqlite3.Connection | None = None) -> list[dict]:
    query = (
        "select artifact_id, artifact_type, producer_agent, title, file_path, status from artifacts "
        "where room_id=? order by rowid desc"
    )
    if conn is not None:
        return [dict(x) for x in conn.execute(query, (room_id,))]

    def run() -> list[dict]:
        with _ro_connect() as ro_conn:
            return [dict(x) for x in ro_conn.execute(query, (room_id,))]

    return with_retry(run)


def _status(args: dict) -> dict:
    room = _room(args["room_id"])
    metadata = json.loads(room["metadata_json"])
    mode = workflow_mode(metadata)
    limit = max(1, min(int(args.get("limit", 20)), 200))
    db = IdeaSparkStore().db_path.resolve()

    def read_state() -> tuple[list[dict], dict[str, int], dict | None]:
        with _ro_connect() as conn:
            artifacts = _room_artifacts(args["room_id"], conn=conn)
            counts = {name: conn.execute(f"select count(*) from {name} where room_id=?", (args["room_id"],)).fetchone()[0]
                      for name in ("artifacts", "messages", "gates", "open_needs")}
            gate = conn.execute("select gate_id, gate_type, decision from gates where room_id=? order by rowid desc limit 1",
                                (args["room_id"],)).fetchone()
            return artifacts, counts, dict(gate) if gate else None

    artifacts, counts, latest_gate = with_retry(read_state)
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
            "latest_gate": latest_gate,
            "is_terminal": room["status"] in TERMINAL_STATUSES}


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
        _atomic_write_text(
            policy,
            policy_text
            + "\n\n# Pi tool operations\nUse ka_delphi with workflow=idea_spark. "
            "Prepare complete files, launch/wait through native host tools, collect receipt_paths, "
            "then update parent checkpoints. Finish uses the supplied mode-specific input template. "
            "Open discussion's gate_record is performed by action=finish. "
            "Read the complete selected policy and referenced role instructions. "
            "Parent decisions and native completion are separate; finite budgets permit stopping.\n",
        )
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
        exclude_auto = (
            role_key in _NO_AUTO_COVERED_ROLES
            or role_key.endswith(("reviewer", "auditor", "validator", "breaker"))
            or payload.get("phase") in _REVIEW_PHASES
            or payload.get("artifact_type") == "MetaReview"
        )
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
                if not isinstance(receipt, dict):
                    raise ValueError("unsupported delivery receipt")
                if receipt.get("room_id") != args["room_id"]:
                    raise ValueError("receipt belongs to another room")
                results.append(collect_files([name])["deliveries"][0])
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                results.append({"receipt_path": name, "success": False, "error": str(exc)[:240]})
        ok_flag = all(x.get("success") for x in results)
        return {
            "ok": ok_flag,
            **({} if ok_flag else {"error": _summarize_errors(results, "collect")}),
            "room_id": args["room_id"],
            "deliveries": results,
            "next_call": next_call(args, "update", input_path=_contracts(args["room_id"], mode)["update"]),
        }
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
        if any(x.get("close_room") for x in payload.get("gates", [])):
            raise ValueError("use action=finish to close a room")
        if isinstance(payload.get("checkpoint"), dict) and payload["checkpoint"].get("status") in TERMINAL_STATUSES:
            raise ValueError("use action=finish to close a room")

        def run_update() -> dict:
            store = IdeaSparkStore()
            store.initialize()
            with store.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                room_row = conn.execute("select status from rooms where room_id = ?", (args["room_id"],)).fetchone()
                if room_row is None:
                    raise ValueError("unknown room_id")
                is_terminal = room_row["status"] in TERMINAL_STATUSES
                if is_terminal and (any(payload.get(name) for name in operations) or "checkpoint" not in payload):
                    raise ValueError("room is already terminal; start another room")
                results = []
                for name, handler in operations.items():
                    for item in payload.get(name, []):
                        results.append({"kind": name, **json.loads(handler({**item, "room_id": args["room_id"]}, conn=conn))})
                if "checkpoint" in payload:
                    try:
                        results.append({"kind": "checkpoint", **save_checkpoint(args["room_id"], payload["checkpoint"], conn=conn)})
                    except ValueError as exc:
                        if is_terminal:
                            raise
                        results.append({"kind": "checkpoint", "success": False, "error": str(exc)})
                ok_flag = all(x.get("success") for x in results)
                if not ok_flag:
                    conn.rollback()
                    return {
                        "ok": False,
                        "error": _summarize_errors(results, "update"),
                        "room_id": args["room_id"],
                        "updates": results,
                        "next_call": next_call(args, "status"),
                    }
                return {
                    "ok": True,
                    "room_id": args["room_id"],
                    "updates": results,
                    "next_call": next_call(args, "status"),
                }

        return with_retry(run_update)
    if action == "finish":
        if mode == OPEN_DISCUSSION:
            check_fields(payload, {"gate_type", "decision", "rationale", "input_artifact_ids", "score", "status_updates",
                                   "created_by", "decided_by", "metadata"}, {"gate_type", "decision", "rationale"})
            result = _call(tools.idea_spark_gate_record, {**payload, "room_id": args["room_id"], "close_room": True})
        else:
            if payload.get("status") not in {"completed", "stopped"}:
                raise ValueError("finish requires completed or stopped")
            result = save_checkpoint(args["room_id"], payload)
        path = _directory(args["room_id"]) / "handoff.md"
        if not result.get("idempotent") or not path.exists():
            exported = _call(tools.idea_spark_room_export, {"room_id": args["room_id"]})
            _atomic_write_text(path, exported["markdown"])
        return {**result, "room_id": args["room_id"], "handoff_path": str(path), "next_call": next_call(args, "status")}
    raise ValueError("unsupported Idea-Spark action")
