"""Small, explicit contracts for DeLM-style cooperation on ka_delphi."""
from __future__ import annotations

import importlib
import json
import math
from pathlib import Path
import re
import shlex
import subprocess
import sys
import uuid

from delphi.api import check_fields, next_call, templates, text, write_json
from kvasir_agent.services.clean_overlay import validate_relative_keep_path, verify_regular_keep_files
from .store import GestaltStore, normalize_promotion_gate


POLICY = Path(__file__).with_name("policy.md")
ASYNC_WORKFLOW = Path(__file__).with_name("async_workflow.wf")
HARD_POLICY = Path(__file__).with_name("hard-policy.md")
HARD_WORKFLOW = Path(__file__).with_name("hard_workflow.wf")
RELAY_POLICY = Path(__file__).with_name("relay-policy.md")
RELAY_WORKFLOW = Path(__file__).with_name("relay_workflow.wf")

_OPERATIONS = {
    "create": ({"op", "title"}, {"agent_id", "description", "output_scope", "depends_on"}),
    "reserve": ({"op", "agent_id", "title"}, {"description", "output_scope", "depends_on"}),
    "batch": ({"op", "items"}, {"agent_id"}),
    "dependencies": ({"op", "task_id", "depends_on"}, {"agent_id"}),
    "claim": ({"op", "agent_id", "task_id"}, set()),
    "release": ({"op", "agent_id"}, {"task_id", "claim_version", "owner_agent_id"}),
    "release_abandoned": ({"op"}, {"agent_id", "owner_agent_id", "task_id"}),
    "note": (
        {"op", "agent_id", "kind", "summary"},
        {"task_id", "details", "paths", "limitations", "target_task_id", "target_agent_id", "evidence", "supersedes"},
    ),
    "retract": ({"op", "agent_id", "publication_id"}, {"reason"}),
    "done": (
        {"op", "agent_id", "task_id", "claim_version", "summary"},
        {"details", "paths", "limitations", "merge_commit"},
    ),
    "apply": ({"op", "agent_id", "publication_id"}, {"paths"}),
    "resolve_suggestion": ({"op", "agent_id", "publication_id", "resolution", "note"}, set()),
    "recruit": ({"op", "agent_id", "handoff_note"}, {"task_id", "priority"}),
    "claim_recruit": ({"op", "assigned_agent_id"}, {"agent_id"}),
    "retire": ({"op", "agent_id", "outcome", "summary"}, set()),
    "directive": ({"op"}, {"agent_id", "body", "priority", "directive_id", "status"}),
    "set_phase": ({"op", "phase"}, {"agent_id", "reason"}),
}

_VALID_KINDS = {"FACT", "FAIL", "BLOCKED", "SUGGESTION", "DONE"}
_VALID_PHASES = {"exploring", "landing", "paused", "stopping"}
_VALID_RETIRE_OUTCOMES = {"completed_slice", "no_work", "blocked", "handoff"}


def _load_git_integration():
    target = f"{__package__}.git_integration" if __package__ else "git_integration"
    try:
        return importlib.import_module(".git_integration", __package__)
    except ModuleNotFoundError as exc:
        if exc.name == target:
            return None
        raise


def _load_relay_eval():
    target = f"{__package__}.relay_eval" if __package__ else "relay_eval"
    try:
        return importlib.import_module(".relay_eval", __package__)
    except ModuleNotFoundError as exc:
        if exc.name == target:
            return None
        raise


def _require_git_workspace(project: str) -> None:
    git_mod = _load_git_integration()
    if git_mod is None:
        raise ValueError("workspace_mode='git' requires delphi/gestalt-work/git_integration.py")
    if not git_mod.is_git_repo(project):
        raise ValueError("workspace_mode='git' requires a git repository with a valid HEAD commit")


def _identifier(value, label: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError(f"{label} must be a short ASCII identity")


def _integer(value, label: str, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be an integer from {low} to {high}")


def _strings(value, label: str, count: int = 20, size: int = 1024) -> None:
    if (
        not isinstance(value, list)
        or len(value) > count
        or any(not isinstance(item, str) or not item.strip() or len(item) > size for item in value)
        or len(value) != len(set(value))
    ):
        raise ValueError(f"{label} must contain at most {count} distinct nonempty strings")


def _resolve_hard_config(project: str, payload: dict) -> dict:
    worker_count = payload.get("worker_count", 4)
    ws_mode = payload.get("workspace_mode")
    if ws_mode is None:
        git_mod = _load_git_integration()
        ws_mode = "git" if (git_mod is not None and git_mod.is_git_repo(project)) else "files"
    elif ws_mode == "git":
        _require_git_workspace(project)
    verify_cmd = payload.get("verify_cmd")
    if isinstance(verify_cmd, str):
        verify_cmd = verify_cmd.strip() or None
    resolved = {
        "worker_count": worker_count,
        "max_total_workers": payload.get("max_total_workers", min(32, worker_count * 4)),
        "stagger_seconds": payload.get("stagger_seconds", 20),
        "quick_retire_seconds": payload.get("quick_retire_seconds", 300),
        "workspace_mode": ws_mode,
        "verify_cmd": verify_cmd,
        "reviewer_on_landing": payload.get("reviewer_on_landing", False),
        "referee_enabled": payload.get("referee_enabled", True),
        "referee_interval_seconds": payload.get("referee_interval_seconds", 720),
        "plateau_threshold": payload.get("plateau_threshold", 80),
        "worker_home_isolation": payload.get("worker_home_isolation", True),
    }
    if "starting_workers" in payload:
        resolved["starting_workers"] = payload["starting_workers"]
    return resolved


def _resolve_relay_config(project: str, payload: dict) -> dict:
    worker_count = payload.get("worker_count", 4)
    keep_files = [validate_relative_keep_path(item).as_posix() for item in payload["keep_files"]]
    raw_targets = payload.get("targets", [])
    targets = [float(x) for x in raw_targets] if raw_targets else []
    unit = payload.get("unit", "")
    resolved = {
        "keep_files": keep_files,
        "eval_cmd": payload["eval_cmd"].strip(),
        "direction": payload["direction"],
        "unit": unit.strip() if isinstance(unit, str) else "",
        "worker_count": worker_count,
        "max_total_workers": payload.get("max_total_workers", min(32, worker_count * 4)),
        "swarm_mode": payload.get("swarm_mode", "greedy"),
        "hint_first_leg": payload.get("hint_first_leg", False),
        "targets": targets,
        "eval_timeout_seconds": payload.get("eval_timeout_seconds", 300),
        "referee_enabled": payload.get("referee_enabled", True),
        "referee_interval_seconds": payload.get("referee_interval_seconds", 720),
        "plateau_threshold": payload.get("plateau_threshold", 80),
        "nelson_taper": payload.get("nelson_taper", True),
        "taper_after_waves": payload.get("taper_after_waves", 2),
        "taper_width": payload.get("taper_width", 1),
        "diversity_top_m": payload.get("diversity_top_m", 2),
        "stagger_seconds": payload.get("stagger_seconds", 5),
    }
    promotion_gate = normalize_promotion_gate(payload.get("promotion_gate"))
    if promotion_gate is not None:
        resolved["promotion_gate"] = promotion_gate
    return resolved


def _validate_relay_open_payload(project: str, payload: dict) -> None:
    check_fields(
        payload,
        {
            "keep_files",
            "eval_cmd",
            "direction",
            "unit",
            "worker_count",
            "max_total_workers",
            "swarm_mode",
            "hint_first_leg",
            "targets",
            "eval_timeout_seconds",
            "referee_enabled",
            "referee_interval_seconds",
            "plateau_threshold",
            "nelson_taper",
            "taper_after_waves",
            "taper_width",
            "diversity_top_m",
            "stagger_seconds",
            "promotion_gate",
        },
        {"keep_files", "eval_cmd", "direction"},
    )
    raw_keep = payload["keep_files"]
    if not isinstance(raw_keep, list) or not 1 <= len(raw_keep) <= 50:
        raise ValueError("keep_files must list 1 to 50 relative file paths")
    project_root = Path(project).expanduser().resolve()
    normalized_keep = verify_regular_keep_files(project_root, raw_keep)
    seen_keep: set[str] = set()
    for raw, posix in zip(raw_keep, normalized_keep):
        if posix in seen_keep:
            raise ValueError(f"Duplicate entry in keep_files: {raw!r}")
        seen_keep.add(posix)

    eval_cmd = payload["eval_cmd"]
    if not isinstance(eval_cmd, str) or not eval_cmd.strip() or len(eval_cmd) > 1000:
        raise ValueError("eval_cmd must be nonempty text of at most 1000 characters")

    direction = payload["direction"]
    if direction not in {"minimize", "maximize"}:
        raise ValueError("direction must be minimize or maximize")

    if "unit" in payload and (not isinstance(payload["unit"], str) or len(payload["unit"]) > 40):
        raise ValueError("unit must be text of at most 40 characters")

    worker_count = payload.get("worker_count", 4)
    _integer(worker_count, "worker_count", 1, 8)
    _integer(
        payload.get("max_total_workers", min(32, worker_count * 4)),
        "max_total_workers",
        worker_count,
        64,
    )
    swarm_mode = payload.get("swarm_mode", "greedy")
    if swarm_mode not in {"greedy", "isolated", "selective"}:
        raise ValueError("swarm_mode must be greedy, isolated, or selective")
    if swarm_mode == "selective" and worker_count < 2:
        raise ValueError("swarm_mode='selective' requires worker_count >= 2")
    for bool_key in ("hint_first_leg", "referee_enabled", "nelson_taper"):
        if bool_key in payload and type(payload[bool_key]) is not bool:
            raise ValueError(f"{bool_key} must be a boolean")

    if "targets" in payload and payload["targets"] is not None:
        raw_targets = payload["targets"]
        if not isinstance(raw_targets, list) or len(raw_targets) > 20:
            raise ValueError("targets must be a list of at most 20 finite numbers")
        prev: float | None = None
        for val in raw_targets:
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ValueError("targets must contain only finite numbers")
            num = float(val)
            if prev is not None:
                ok = (num < prev - 1e-9) if direction == "minimize" else (num > prev + 1e-9)
                if not ok:
                    raise ValueError(f"targets must be strictly monotone in direction={direction}")
            prev = num

    _integer(payload.get("eval_timeout_seconds", 300), "eval_timeout_seconds", 1, 3600)
    _integer(payload.get("referee_interval_seconds", 720), "referee_interval_seconds", 0, 3600)
    _integer(payload.get("plateau_threshold", 80), "plateau_threshold", 0, 100)
    _integer(payload.get("taper_after_waves", 2), "taper_after_waves", 1, 10)
    _integer(payload.get("taper_width", 1), "taper_width", 1, worker_count)
    _integer(payload.get("diversity_top_m", 2), "diversity_top_m", 1, 4)
    _integer(payload.get("stagger_seconds", 5), "stagger_seconds", 0, 120)
    normalize_promotion_gate(payload.get("promotion_gate"))


def validate(args: dict, payload: dict) -> None:
    action = args["action"]
    if action == "open":
        text(args["goal"], "goal")
        mode = args.get("mode", "async_collaboration")
        if mode == "async_collaboration":
            check_fields(payload, {"worker_count"})
            if type(payload.get("worker_count", 2)) is not int or payload.get("worker_count", 2) not in {2, 4}:
                raise ValueError("worker_count must be 2 or 4")
            return
        if mode == "hard":
            check_fields(
                payload,
                {
                    "worker_count",
                    "starting_workers",
                    "max_total_workers",
                    "stagger_seconds",
                    "quick_retire_seconds",
                    "workspace_mode",
                    "verify_cmd",
                    "reviewer_on_landing",
                    "referee_enabled",
                    "referee_interval_seconds",
                    "plateau_threshold",
                    "worker_home_isolation",
                },
            )
            worker_count = payload.get("worker_count", 4)
            _integer(worker_count, "worker_count", 2, 8)
            _integer(payload.get("starting_workers", worker_count), "starting_workers", 1, worker_count)
            _integer(
                payload.get("max_total_workers", min(32, worker_count * 4)),
                "max_total_workers",
                worker_count,
                32,
            )
            _integer(payload.get("stagger_seconds", 20), "stagger_seconds", 0, 120)
            _integer(payload.get("quick_retire_seconds", 300), "quick_retire_seconds", 0, 1800)
            if "workspace_mode" in payload:
                ws_mode = payload["workspace_mode"]
                if ws_mode not in {"git", "files"}:
                    raise ValueError("workspace_mode must be git or files")
                if ws_mode == "git":
                    _require_git_workspace(args["project"])
            if "verify_cmd" in payload and payload["verify_cmd"] is not None:
                if not isinstance(payload["verify_cmd"], str) or len(payload["verify_cmd"]) > 500:
                    raise ValueError("verify_cmd must be text of at most 500 characters")
            if "reviewer_on_landing" in payload and type(payload["reviewer_on_landing"]) is not bool:
                raise ValueError("reviewer_on_landing must be a boolean")
            if "referee_enabled" in payload and type(payload["referee_enabled"]) is not bool:
                raise ValueError("referee_enabled must be a boolean")
            _integer(payload.get("referee_interval_seconds", 720), "referee_interval_seconds", 0, 3600)
            _integer(payload.get("plateau_threshold", 80), "plateau_threshold", 0, 100)
            if "worker_home_isolation" in payload and type(payload["worker_home_isolation"]) is not bool:
                raise ValueError("worker_home_isolation must be a boolean")
            return
        if mode == "relay_climb":
            _validate_relay_open_payload(args["project"], payload)
            return
        raise ValueError("Gestalt-Work supports mode=async_collaboration, mode=hard or mode=relay_climb")

    store = GestaltStore(args["project"])
    store.run(args["run_id"])
    if "agent_id" in args:
        _identifier(args["agent_id"], "agent_id")
        if args["agent_id"] == "parent":
            raise ValueError("parent is reserved; use an execution worker identity")
    if action == "prepare":
        check_fields(payload, {"followup_of", "task", "role_path", "role_text"})
        if "followup_of" in payload:
            _identifier(payload["followup_of"], "followup_of")
        for key in ("task", "role_path"):
            if key in payload:
                text(payload[key], key)
    elif action == "record":
        check_fields(payload, set())
        if args["status"] not in {"started", "ended", "failed", "cancelled", "not_started"}:
            raise ValueError("Record started/ended/failed/cancelled/not_started from actual host outcomes")
        if args["status"] == "started":
            text(args.get("host_agent_id"), "host_agent_id")
        elif "host_agent_id" in args:
            raise ValueError("Terminal record uses the already bound host identity")
    elif action == "status":
        if "publication_id" in payload:
            check_fields(payload, {"publication_id", "paths", "offset", "max_bytes"})
            _identifier(payload["publication_id"], "publication_id")
            if "paths" in payload:
                _strings(payload["paths"], "paths")
            _integer(payload.get("offset", 0), "offset", 0, 2**63 - 1)
            _integer(payload.get("max_bytes", 8192), "max_bytes", 1, 32768)
        elif any(k in payload for k in ("query", "kind", "include_inactive")):
            check_fields(payload, {"query", "kind", "include_inactive"})
            if "query" in payload and (not isinstance(payload["query"], str) or len(payload["query"]) > 200):
                raise ValueError("query must be text of at most 200 characters")
            if "kind" in payload and payload["kind"] not in _VALID_KINDS:
                raise ValueError("Publication kind is FACT, FAIL, BLOCKED, SUGGESTION or DONE")
            if "include_inactive" in payload and type(payload["include_inactive"]) is not bool:
                raise ValueError("include_inactive must be a boolean")
        else:
            check_fields(payload, {"after_seq", "task_offset", "agent_id"})
            for key in ("after_seq", "task_offset"):
                if key in payload:
                    _integer(payload[key], key, 0, 2**63 - 1)
            if "agent_id" in payload:
                _identifier(payload["agent_id"], "agent_id")
                if payload["agent_id"] == "parent":
                    raise ValueError("parent is reserved; omit agent_id for parent status")
    elif action == "update":
        operation = payload.get("op")
        if operation not in _OPERATIONS:
            raise ValueError("Update op: " + ", ".join(_OPERATIONS))
        required, optional = _OPERATIONS[operation]
        check_fields(payload, required | optional, required)
        if operation == "batch":
            items = payload["items"]
            if not isinstance(items, list) or not 1 <= len(items) <= 100:
                raise ValueError("Task batch requires 1 to 100 items")
            names = set()
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("Each task batch item must be an object")
                check_fields(item, {"id", "title", "description", "output_scope", "depends_on"}, {"id", "title"})
                _identifier(item["id"], "item id")
                if item["id"] in names:
                    raise ValueError("Batch item ids must be distinct")
                names.add(item["id"])
                validate(args, {"op": "create", **{key: value for key, value in item.items() if key != "id"}})
        for key in (
            "agent_id",
            "task_id",
            "publication_id",
            "supersedes",
            "target_task_id",
            "target_agent_id",
            "owner_agent_id",
            "assigned_agent_id",
            "directive_id",
            "merge_commit",
        ):
            if key in payload:
                _identifier(payload[key], key)
        if "claim_version" in payload:
            _integer(payload["claim_version"], "claim_version", 1, 2**63 - 1)
        for key, bound in (
            ("title", 200),
            ("description", 8000),
            ("summary", 1600),
            ("details", 100000),
            ("limitations", 2000),
            ("evidence", 2000),
            ("note", 1600),
            ("handoff_note", 1600),
            ("body", 2000),
            ("reason", 1600),
        ):
            if key in payload and (not isinstance(payload[key], str) or len(payload[key]) > bound):
                raise ValueError(f"{key} must be text of at most {bound} characters")
        for key in ("title", "summary", "note", "handoff_note", "body"):
            if key in payload:
                text(payload[key], key)
        if "kind" in payload and payload["kind"] not in _VALID_KINDS:
            raise ValueError("Publication kind is FACT, FAIL, BLOCKED, SUGGESTION or DONE")
        for key in ("paths", "output_scope", "depends_on"):
            if key in payload:
                _strings(payload[key], key)
        if operation == "release":
            is_parent_owner_release = (
                payload["agent_id"] == "parent"
                and "owner_agent_id" in payload
                and "task_id" not in payload
                and "claim_version" not in payload
            )
            if not is_parent_owner_release:
                if "owner_agent_id" in payload or "task_id" not in payload or "claim_version" not in payload:
                    raise ValueError(
                        "release requires task_id and claim_version (or agent_id='parent' with owner_agent_id)"
                    )
        elif operation == "release_abandoned":
            if payload.get("agent_id", "parent") != "parent":
                raise ValueError("release_abandoned is restricted to parent")
        elif operation == "claim_recruit":
            if payload.get("agent_id", "parent") != "parent":
                raise ValueError("claim_recruit is restricted to parent")
        elif operation in {"note", "retract", "done", "resolve_suggestion", "recruit", "retire"}:
            if payload["agent_id"] == "parent":
                raise ValueError("parent is reserved; use an execution worker identity")
            if operation == "done":
                payload["kind"] = "DONE"
            elif operation == "resolve_suggestion":
                if payload["resolution"] not in {"adopted", "declined"}:
                    raise ValueError("resolution must be adopted or declined")
            elif operation == "recruit":
                if "priority" in payload and payload["priority"] not in {"normal", "urgent"}:
                    raise ValueError("recruit priority must be normal or urgent")
            elif operation == "retire":
                if payload["outcome"] not in _VALID_RETIRE_OUTCOMES:
                    raise ValueError("retire outcome must be completed_slice, no_work, blocked or handoff")
        elif operation == "directive":
            if payload.get("agent_id", "parent") != "parent":
                raise ValueError("directive is restricted to parent")
            if "priority" in payload and payload["priority"] not in {"normal", "urgent"}:
                raise ValueError("directive priority must be normal or urgent")
            if "status" in payload and payload["status"] not in {"active", "resolved"}:
                raise ValueError("directive status must be active or resolved")
            if "directive_id" not in payload:
                text(payload.get("body"), "body")
            elif not ({"status", "body", "priority"} & payload.keys()):
                raise ValueError("Updating a directive requires status (active|resolved), body, or priority")
        elif operation == "set_phase":
            if payload.get("agent_id", "parent") != "parent":
                raise ValueError("set_phase is restricted to parent")
            if payload["phase"] not in _VALID_PHASES:
                raise ValueError("phase must be exploring, landing, paused or stopping")
    elif action == "collect":
        check_fields(payload, set())
    elif action == "finish":
        check_fields(payload, {"reason"})
        if args.get("status", "completed") not in {"completed", "partial", "stopped"}:
            raise ValueError("Finish status is completed, partial or stopped")
        if args.get("status", "completed") != "completed":
            text(payload.get("reason"), "reason")


def _contracts(store: GestaltStore, run_id: str, agent_id: str, mode: str = "async_collaboration") -> dict:
    base = {"agent_id": agent_id}
    examples = {
        "create": {"op": "create", **base, "title": "Required work", "description": "Scope and deliverable", "output_scope": []},
        "reserve": {"op": "reserve", **base, "title": "Required work", "description": "Scope and deliverable", "output_scope": []},
        "claim": {"op": "claim", **base, "task_id": "TASK_ID"},
        "batch": {
            "op": "batch",
            "items": [
                {"id": "source", "title": "Prepare inputs"},
                {"id": "analysis", "title": "Analyze inputs", "depends_on": ["source"]},
            ],
        },
        "dependencies": {"op": "dependencies", "task_id": "TASK_ID", "depends_on": []},
        "release": {"op": "release", **base, "task_id": "TASK_ID", "claim_version": 1},
        "note": {"op": "note", **base, "kind": "FACT", "summary": "Useful finding, basis and applicability", "limitations": "", "paths": []},
        "done": {"op": "done", **base, "task_id": "TASK_ID", "claim_version": 1, "summary": "Reusable completed contribution", "paths": []},
        "apply": {"op": "apply", **base, "publication_id": "PUBLICATION_ID"},
        "read": {"after_seq": 0, "task_offset": 0, **({"agent_id": agent_id} if mode == "hard" else {})},
        "expand": {"publication_id": "PUBLICATION_ID", "paths": [], "offset": 0, "max_bytes": 8192},
    }
    if mode == "hard":
        examples["suggestion"] = {
            "op": "note",
            **base,
            "kind": "SUGGESTION",
            "target_task_id": "TASK_ID",
            "summary": "Concrete improvement for a peer-owned area",
            "evidence": "Observed command and output proving the issue",
        }
        examples["resolve_suggestion"] = {
            "op": "resolve_suggestion",
            **base,
            "publication_id": "PUBLICATION_ID",
            "resolution": "adopted",
            "note": "Summary of what changed or why declined",
        }
        examples["retract"] = {
            "op": "retract",
            **base,
            "publication_id": "PUBLICATION_ID",
            "reason": "Cleared blocker or superseded FACT (FAIL/DONE are immutable)",
        }
        examples["recruit"] = {
            "op": "recruit",
            **base,
            "handoff_note": "Focused parallel subtask and interface boundary for the new peer",
            "priority": "normal",
        }
        examples["search"] = {"query": "keyword", "kind": "FACT"}
        examples["retire"] = {
            "op": "retire",
            **base,
            "outcome": "completed_slice",
            "summary": "Completed verified slice and released all claims",
        }
    return templates(store.directory(run_id) / "workers" / agent_id, examples)


def _hard_instructions(store: GestaltStore, args: dict, run: dict, worker: dict, inputs: dict) -> str:
    status_view = store.status(args["run_id"])
    phase = status_view.get("phase", "exploring")
    directives = status_view.get("active_directives", [])
    config = status_view.get("config", {})
    generation = worker.get("generation", 1)
    if generation == 1:
        gen_guidance = (
            "Generation 1 guidance: inspect the board first; if no task DAG exists yet, create an initial "
            "actionable task split (op='batch'), then claim one focused, verifiable slice and merge working progress early."
        )
    else:
        gen_guidance = (
            f"Generation {generation} guidance (fresh context): inspect the current board, open SUGGESTION items, "
            "remaining ready tasks, and recent peer FAIL/BLOCKED notes; tackle the highest-leverage unfinished gap "
            "or resolve suggestions rather than repeating completed work."
        )
    if directives:
        directive_lines = "\n".join(
            f"- [{item['priority'].upper()}] ({item['directive_id']}) {item['body']}"
            for item in directives
        )
    else:
        directive_lines = "- (none)"
    phase_hints = {
        "exploring": "Normal exploration and building; keep task slices compact and verified.",
        "landing": "LANDING phase: stop opening speculative work; finish/merge in-flight changes, resolve open suggestions, and verify the integration branch against the original goal.",
        "paused": "PAUSED phase: finish or release your current claim cleanly and retire.",
        "stopping": "STOPPING phase: do not claim new tasks; release any unfinished claim immediately and retire.",
    }
    cli_path = Path(__file__).resolve().parents[1] / "cli.py"
    state_dir = store.root.parent
    ws_mode = config.get("workspace_mode", "files")
    if ws_mode == "git":
        worktree_dir = store.project / ".work/gestalt-work" / args["run_id"] / "worktrees" / worker["agent_id"]
        merge_parts = [
            sys.executable,
            str(cli_path),
            "--state-dir",
            str(state_dir),
            "gestalt-work",
            "merge",
            "--project",
            str(store.project),
            "--run-id",
            args["run_id"],
            "--agent-id",
            worker["agent_id"],
            "--repo-dir",
            str(worktree_dir),
            "--task-id",
            "TASK_ID",
        ]
        if config.get("verify_cmd"):
            merge_parts.extend(["--verify-cmd", config["verify_cmd"]])
        merge_cmd = " ".join(shlex.quote(part) for part in merge_parts)
        workspace_section = (
            f"Workspace mode: git (integration branch: {config.get('integration_branch', 'gestalt/' + args['run_id'])})\n"
            f"Isolated worktree dir: {worktree_dir}\n"
            f"Merge CLI command (after committing inside your worktree): {merge_cmd}\n"
            "If merge returns needs_rebase=true, fetch & rebase onto origin/gestalt/<run_id>, re-verify, and re-run merge.\n"
            "Pass the resulting commit SHA as merge_commit in op='done'. NEVER edit the shared project workspace directly.\n"
        )
    else:
        workspace_section = (
            f"Workspace mode: files\nPrivate workspace: {worker['workspace']}\n"
            "NEVER overwrite shared project source directly; write deliverables in your private workspace and publish snapshots.\n"
        )
    call = {
        "project": args["project"],
        "workflow": "gestalt_work",
        "run_id": args["run_id"],
        "action": "update",
        "request_id": "NEW_REQUEST_ID",
        "input_path": inputs["note"],
    }
    return (
        f"# Gestalt-Work (hard): {worker['agent_id']} (slot {worker['ordinal']}, generation {generation})\n\n"
        f"Original task:\n{run['goal']}\n\n"
        + HARD_POLICY.read_text(encoding="utf-8")
        + f"\n{gen_guidance}\n"
        + f"\nRun phase: {phase} — {phase_hints.get(phase, '')}\n"
        + f"Pinned active directives:\n{directive_lines}\n"
        + f"\nShared source project (READ-ONLY): {args['project']}\n"
        + workspace_section
        + f"Scratch notes: {worker['scratch']}\nComplete contribution: {worker['file_path']}\n"
        + "\nRetire protocol: before exiting, close (op='done' with concrete observed evidence) or release (op='release') "
        "EVERY claimed task, then call op='retire' with outcome in {completed_slice, no_work, blocked, handoff} "
        "and a concise summary. Do not launch sub-agents.\n"
        + f"\nNative tool mutation example: {json.dumps(call, ensure_ascii=False)}\n"
        + f"Input templates directory: {Path(inputs['note']).parent}\n"
        + f"Template files: {', '.join(Path(path).name for path in inputs.values())}\n"
        + "Use status with {\"agent_id\": \"" + worker["agent_id"] + "\"} to receive compact alerts and advance your cursor. "
        "Give every new mutation a fresh request_id; reuse it only for an uncertain retry of that exact input.\n"
    )


def _relay_instructions(store: GestaltStore, args: dict, run: dict, worker: dict) -> str:
    config = json.loads(run.get("config_json") or "{}")
    keep_files = ", ".join(config.get("keep_files") or [])
    direction = config.get("direction", "minimize")
    unit = config.get("unit", "")
    pad = f" {unit}" if unit else ""
    incumbent = config.get("incumbent_score", config.get("baseline_score"))
    cli_path = Path(__file__).resolve().parents[1] / "cli.py"
    state_dir = store.root.parent
    eval_cmd = " ".join(
        shlex.quote(part)
        for part in (
            sys.executable,
            str(cli_path),
            "--state-dir",
            str(state_dir),
            "gestalt-work",
            "relay-eval",
            "--project",
            str(store.project),
            "--run-id",
            args["run_id"],
            "--agent-id",
            worker["agent_id"],
        )
    )
    return (
        f"# Gestalt-Work (relay_climb): {worker['agent_id']} "
        f"(slot {worker['ordinal']}, wave {worker.get('generation', 1)})\n\n"
        f"Task:\n{run['goal']}\n\n"
        f"Submission file(s): {keep_files}\n"
        f"Metric direction: {direction}{pad} | Current incumbent: {incumbent}{pad}\n"
        f"Official clean-overlay evaluator CLI: {eval_cmd}\n\n"
        + RELAY_POLICY.read_text(encoding="utf-8")
    )


def _instructions(args: dict, worker: dict, inputs: dict) -> str:
    store = GestaltStore(args["project"])
    run = store.run(args["run_id"])
    mode = run.get("mode", "async_collaboration")
    if mode == "hard":
        return _hard_instructions(store, args, run, worker, inputs)
    if mode == "relay_climb":
        return _relay_instructions(store, args, run, worker)
    directions = (
        [
            "Split the original task into actionable work; create tasks, then claim one.",
            "Investigate environment/input assumptions while the initial split appears; then claim required work.",
        ]
        if run["worker_count"] == 2
        else [
            "Make the initial actionable task split, then claim one task.",
            "Investigate environment, inputs and reproducibility assumptions.",
            "Identify reusable components and interfaces; publish useful contracts early.",
            "Investigate a concrete design uncertainty that can unlock implementation.",
        ]
    )
    call = {
        "project": args["project"],
        "workflow": "gestalt_work",
        "run_id": args["run_id"],
        "action": "update",
        "request_id": "NEW_REQUEST_ID",
        "input_path": inputs["note"],
    }
    return (
        f"# Gestalt-Work: {worker['agent_id']}\n\nOriginal task:\n{run['goal']}\n\n"
        + POLICY.read_text(encoding="utf-8")
        + f"\nInitial direction: {directions[worker['ordinal'] - 1]} This is a starting direction, not a permanent role.\n"
        + f"\nShared source project: {args['project']}\nPrivate workspace: {worker['workspace']}\n"
        + f"Scratch notes: {worker['scratch']}\nComplete contribution: {worker['file_path']}\n"
        + f"\nNative tool mutation example: {json.dumps(call, ensure_ascii=False)}\n"
        + f"Input templates directory: {Path(inputs['note']).parent}\n"
        + f"Template files: {', '.join(Path(path).name for path in inputs.values())}\n"
        + "Use status on the same project/workflow/run. For incremental reads or expansion, use the read/expand template as input_path. "
        "For update choose and edit the matching template. Give every new mutation a fresh request_id; reuse it only for an uncertain retry of that exact input. "
        "Fallback call JSON and exact CLI command are supplied separately. Do not launch more agents. "
        f"For heavy multi-file reads, log working notes to {Path(worker['scratch']) / 'notes.md'} and write "
        "deliverables in segmented edits; NEVER read raw .pdf binaries directly with file-reading tools "
        "(use Docling-parsed Markdown instead). "
        "Return the absolute complete-contribution path and a brief summary. If writing fails, return the complete body for parent collection.\n"
    )


def _collect(store: GestaltStore, args: dict) -> dict:
    store.reserve_collection(args["run_id"], args["request_id"], args["receipt_paths"])
    deliveries = []
    for name in args["receipt_paths"]:
        try:
            receipt = json.loads(Path(name).read_text(encoding="utf-8"))
            if (
                not isinstance(receipt, dict)
                or receipt.get("version") != 1
                or receipt.get("workflow") != "gestalt_work"
                or receipt.get("project") != str(store.project)
                or receipt.get("run_id") != args["run_id"]
            ):
                raise ValueError("Receipt belongs to another project or run")
            worker = store.worker(args["run_id"], receipt["agent_id"])
            if Path(name).resolve() != Path(worker["receipt_path"]) or receipt.get("file_path") != worker["file_path"]:
                raise ValueError("Receipt does not match the prepared file identity")
            result = store.collect(args["run_id"], args["request_id"] + ":" + receipt["agent_id"], receipt["agent_id"])
            deliveries.append({"success": True, "agent_id": receipt["agent_id"], "receipt_path": name, **result})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            deliveries.append({"success": False, "receipt_path": name, "error": str(exc)[:300]})
    return {"success": all(item["success"] for item in deliveries), "deliveries": deliveries}


def dispatch(args: dict, payload: dict, identities: dict) -> dict:
    store, action = GestaltStore(args["project"]), args["action"]
    if action == "open":
        mode = args.get("mode", "async_collaboration")
        if mode == "hard":
            config = _resolve_hard_config(args["project"], payload)
            git_mod = _load_git_integration() if config["workspace_mode"] == "git" else None
            on_create = (
                (lambda rid: git_mod.init_integration_repo(store.project, rid))
                if git_mod is not None
                else None
            )
            opened = store.open(
                args["request_id"],
                args["goal"],
                config["worker_count"],
                mode="hard",
                config=config,
                on_create=on_create,
            )
            kvasir_root = str(Path(__file__).resolve().parents[2])
            return {
                **opened,
                "mode": "hard",
                "phase": opened.get("phase", "exploring"),
                "instruction_path": str(HARD_POLICY),
                "workflow_script_path": str(HARD_WORKFLOW),
                "workflow_args": {
                    "kvasir_root": kvasir_root,
                    "project": str(store.project),
                    "run_id": opened["run_id"],
                },
            }
        if mode == "relay_climb":
            config = _resolve_relay_config(args["project"], payload)
            relay_mod = _load_relay_eval()
            if relay_mod is None:
                raise ValueError("mode='relay_climb' requires delphi/gestalt-work/relay_eval.py")
            opened = store.open(
                args["request_id"],
                args["goal"],
                config["worker_count"],
                mode="relay_climb",
                config=config,
                on_create=lambda rid: relay_mod.init_relay_run(store.project, rid, config),
            )
            kvasir_root = str(Path(__file__).resolve().parents[2])
            return {
                **opened,
                "mode": "relay_climb",
                "phase": opened.get("phase", "exploring"),
                "instruction_path": str(RELAY_POLICY),
                "workflow_script_path": str(RELAY_WORKFLOW),
                "workflow_args": {
                    "kvasir_root": kvasir_root,
                    "project": str(store.project),
                    "run_id": opened["run_id"],
                },
            }
        opened = store.open(args["request_id"], args["goal"], payload.get("worker_count", 2))
        call_args = {**args, "run_id": opened["run_id"]}
        kvasir_root = str(Path(__file__).resolve().parents[2])
        return {
            **opened,
            "mode": "async_collaboration",
            "instruction_path": str(POLICY),
            "workflow_script_path": str(ASYNC_WORKFLOW),
            "workflow_args": {
                "kvasir_root": kvasir_root,
                "project": str(store.project),
                "run_id": opened["run_id"],
            },
            "next_call": next_call(call_args, "prepare", agent_id="worker-1", request_id="prepare_worker_1"),
        }
    run_id = args["run_id"]
    if action == "prepare":
        run = store.run(run_id)
        mode = run.get("mode", "async_collaboration")
        worker = store.prepare(
            run_id,
            args["request_id"],
            args["agent_id"],
            payload.get("followup_of"),
            definition=payload,
        )
        inputs = _contracts(store, run_id, args["agent_id"], mode=mode)
        cli_input = Path(worker["receipt_path"]).with_name("call.json")
        if not cli_input.exists():
            write_json(
                cli_input,
                {
                    "project": args["project"],
                    "workflow": "gestalt_work",
                    "run_id": run_id,
                    "action": "update",
                    "request_id": uuid.uuid4().hex,
                    "input_path": inputs["note"],
                },
            )
        root = Path(__file__).resolve().parents[1]
        command = [
            sys.executable,
            str(root / "cli.py"),
            "--state-dir",
            str(store.root.parent),
            "gestalt-work",
            "call",
            "--json-file",
            str(cli_input),
        ]
        instructions = (
            _instructions(args, worker, inputs)
            + f"\nCLI fallback argv: {json.dumps(command)}. Edit {cli_input} with the same tool arguments, including a fresh request_id for new changes.\n"
        )
        if payload.get("task"):
            instructions += "\nCurrent focused contribution: " + payload["task"] + "\n"
        if mode == "relay_climb":
            default_policy = RELAY_POLICY
        elif mode == "hard":
            default_policy = HARD_POLICY
        else:
            default_policy = POLICY
        default_role = default_policy.read_text(encoding="utf-8")
        role_template = payload.get("role_text", default_role)
        if payload.get("role_text"):
            instructions = role_template + "\n\n" + instructions
        return {
            **worker,
            "input_templates": inputs,
            "instructions": instructions,
            "role_template": role_template,
            "cli_call_path": str(cli_input),
            "cli_command": command,
            "view": store.status(run_id),
            "retry_note": "Same prepared worker on retries; confirm native state before dispatching again.",
            "next_call": next_call(
                args,
                "record",
                agent_id=args["agent_id"],
                status="started",
                host_agent_id="ACTUAL_NATIVE_AGENT_ID",
                request_id=uuid.uuid4().hex,
            ),
        }
    if action == "status":
        if "publication_id" in payload:
            return store.expand(run_id, **payload)
        if any(k in payload for k in ("query", "kind", "include_inactive")):
            return store.search_publications(run_id, limit=args.get("limit", 20), **payload)
        view = store.status(run_id, limit=args.get("limit", 20), **payload)
        if view.get("mode") == "hard" and view.get("config", {}).get("workspace_mode") == "git":
            git_mod = _load_git_integration()
            if git_mod is not None:
                try:
                    summary = git_mod.git_progress_summary(store.project, run_id)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    summary = None
                if isinstance(summary, dict):
                    view["git_progress"] = summary
                    commit_count = summary.get("commit_count")
                    if isinstance(commit_count, int):
                        view["generation_stats"]["merged_commits"] = max(
                            view["generation_stats"]["merged_commits"],
                            commit_count,
                        )
        elif view.get("mode") == "relay_climb":
            view["relay_progress"] = store.relay_summary(run_id)
        return view
    if action == "record":
        result = store.record(run_id, args["request_id"], args["agent_id"], args["status"], args.get("host_agent_id"))
    elif action == "update":
        op = payload["op"]
        if op in {"note", "done"}:
            result = store.publish(run_id, args["request_id"], payload)
        elif op == "retract":
            result = store.retract_publication(run_id, args["request_id"], payload)
        elif op == "recruit":
            result = store.request_recruit(run_id, args["request_id"], payload)
        elif op == "claim_recruit":
            result = store.claim_recruit(run_id, args["request_id"], payload)
        elif op == "apply":
            result = store.apply(run_id, args["request_id"], payload)
        elif op == "resolve_suggestion":
            result = store.resolve_suggestion(run_id, args["request_id"], payload)
        elif op == "retire":
            result = store.retire(run_id, args["request_id"], payload)
        elif op == "directive":
            result = store.directive(run_id, args["request_id"], payload)
        elif op == "set_phase":
            result = store.set_phase(run_id, args["request_id"], payload)
        else:
            result = store.task_action(run_id, args["request_id"], payload)
        worker_agent = payload.get("agent_id")
        if worker_agent and worker_agent != "parent":
            worker_alerts = store.alerts(run_id, worker_agent)
            return {**result, "alerts": worker_alerts, "view": store.status(run_id, limit=args.get("limit", 20))}
    elif action == "collect":
        result = _collect(store, args)
    elif action == "finish":
        result = store.finish(
            run_id,
            args["request_id"],
            args["file_path"],
            args.get("status", "completed"),
            payload.get("reason", ""),
        )
    else:
        raise ValueError("Unsupported Gestalt-Work action")
    return {**result, "view": store.status(run_id, limit=args.get("limit", 20))}
