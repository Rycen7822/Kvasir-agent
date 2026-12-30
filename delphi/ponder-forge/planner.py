"""A coordinator-authored research board, independent of worker completion."""
from __future__ import annotations
import json

try:
    from .store import PonderForgeStore
    from .strategy import coordinator_prompt, team_effort
except ImportError:
    from store import PonderForgeStore
    from strategy import coordinator_prompt, team_effort

RESOLUTIONS = {"open", "in_progress", "resolved", "cancelled"}


def require_active_run(store: PonderForgeStore, run_id: str, *, conn=None) -> dict:
    run = store.get_run(run_id, conn=conn)
    if not run:
        raise ValueError(f"unknown run_id: {run_id}")
    if run["status"] in {"completed", "partial"}:
        raise ValueError("run is closed; start a new run for follow-up work")
    return run


def task_board(store: PonderForgeStore, run_id: str, *, conn=None) -> list[dict]:
    result = []
    for row in store.list_rows("workflow_nodes", run_id, conn=conn):
        if row["node_type"] != "research_task":
            continue
        data = json.loads(row["input_json"])
        result.append({"id": row["node_id"], "description": data["description"],
                       "owners": data.get("owners", []), "resolution": row["status"],
                       "notes": data.get("notes", "")})
    return result


def _owners(value) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError("owners must be agent names")
    return list(dict.fromkeys(x.strip() for x in value))


def _plan_run_in_tx(store: PonderForgeStore, run_id: str, payload: dict | None, conn) -> dict:
    run = require_active_run(store, run_id, conn=conn)
    if payload is not None:
        items = payload.get("tasks")
        if not isinstance(items, list):
            raise ValueError("board tasks must be a list")
        board = task_board(store, run_id, conn=conn)
        by_id = {x["id"]: x for x in board}
        by_description = {x["description"]: x for x in board}
        changes = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("each board task must be an object")
            row = by_id.get(item.get("id"))
            if item.get("id") and row is None:
                raise ValueError("board task id does not belong to this run")
            description = item.get("description", row["description"] if row else None)
            if not isinstance(description, str) or not description.strip():
                raise ValueError("board task requires a description")
            description = description.strip()
            duplicate = by_description.get(description)
            if row is not None and duplicate is not None and row is not duplicate:
                raise ValueError("description already belongs to another board task")
            row = row or duplicate or {"id": None, "description": description, "owners": [],
                                       "resolution": "open", "notes": ""}
            resolution = item.get("resolution", row["resolution"])
            if resolution not in RESOLUTIONS:
                raise ValueError("resolution must be open, in_progress, resolved or cancelled")
            owners = _owners(item.get("owners", []))
            replace = item.get("replace_owners", False)
            if not isinstance(replace, bool):
                raise ValueError("replace_owners must be a boolean")
            if not replace:
                owners = list(dict.fromkeys(row["owners"] + owners))
            notes = item.get("notes", row["notes"])
            if not isinstance(notes, str):
                raise ValueError("board notes must be text")
            by_description.pop(row["description"], None)
            row.update(description=description, owners=owners, resolution=resolution, notes=notes)
            by_description[description] = row
            if not any(x is row for x in changes):
                changes.append(row)
        if changes:
            for change in changes:
                data = {key: change[key] for key in ("description", "owners", "notes")}
                if change["id"]:
                    store.update_workflow_node(run_id, change["id"], change["resolution"], data, conn=conn)
                else:
                    store.create_workflow_node(run_id=run_id, profile=run["profile"],
                        node_type="research_task", role="subquestion", input_data=data,
                        status=change["resolution"], conn=conn)
            store.update_run_status(run_id, "researching", conn=conn)
    result = {"run_id": run_id, "profile": run["profile"], "team_effort": team_effort(run),
              "task_board": task_board(store, run_id, conn=conn),
              "tasks": [{key: row[key] for key in ("task_id", "role", "status")}
                        for row in store.list_rows("agent_tasks", run_id, conn=conn)]}
    if payload is None:
        result["coordinator_prompt"] = coordinator_prompt(run)
    return result


def plan_run(store: PonderForgeStore, run_id: str, payload: dict | None = None, *, conn=None) -> dict:
    if conn is not None:
        return _plan_run_in_tx(store, run_id, payload, conn)
    with store.connect(immediate=payload is not None) as tx:
        return _plan_run_in_tx(store, run_id, payload, tx)
