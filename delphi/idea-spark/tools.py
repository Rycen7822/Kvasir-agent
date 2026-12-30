import json
import math
import sqlite3
import time
import uuid
from pathlib import Path
from collections.abc import Callable
from typing import Any
import urllib.request
from urllib.parse import quote, urlsplit

try:
    from .export import render_markdown
    from .schemas import ARTIFACT_STATUSES, ARTIFACT_TYPES, GATE_DECISIONS, PROTOCOL, RELATIONS, TOOL_NAMES
    from .store import IdeaSparkStore, canonical_json, validate_room_id, with_retry
    from .workflow import OPEN_DISCUSSION, TERMINAL_STATUSES, WORKFLOW_MODES, workflow_mode, workflow_summary
except ImportError:
    from export import render_markdown
    from schemas import ARTIFACT_STATUSES, ARTIFACT_TYPES, GATE_DECISIONS, PROTOCOL, RELATIONS, TOOL_NAMES
    from store import IdeaSparkStore, canonical_json, validate_room_id, with_retry
    from workflow import OPEN_DISCUSSION, TERMINAL_STATUSES, WORKFLOW_MODES, workflow_mode, workflow_summary

NEED_STATUSES = {"open", "claimed", "resolved", "stale", "cancelled"}
DEFAULT_DASHBOARD_BASE_URL = "http://127.0.0.1:8765"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def ok(payload: dict | None = None) -> str:
    return _json({"success": True, **(payload or {})})


def err(message: str, **extra) -> str:
    return _json({"success": False, "error": message, **extra})


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _dashboard_base_url(args: dict, *, require_loopback: bool = False) -> str:
    metadata_value = args.get("metadata")
    metadata = metadata_value if isinstance(metadata_value, dict) else {}
    if args.get("dashboard_base_url") is not None:
        raw = args["dashboard_base_url"]
    elif metadata.get("dashboard_base_url") is not None:
        raw = metadata["dashboard_base_url"]
    else:
        raw = DEFAULT_DASHBOARD_BASE_URL
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("dashboard_base_url must be a nonempty http(s) URL")
    value = raw.strip().rstrip("/")
    if any(ord(ch) <= 32 for ch in value):
        raise ValueError("dashboard_base_url contains invalid whitespace or control characters")
    parts = urlsplit(value)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("dashboard_base_url must use http or https with a valid host")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("dashboard_base_url must not include credentials, query, or fragment")
    _ = parts.port
    if require_loopback and parts.hostname.lower() not in _LOOPBACK_HOSTS:
        raise ValueError("dashboard_base_url host must be loopback (127.0.0.1, localhost, or ::1) when check_dashboard is enabled")
    return value


def _room_url(room_id: str, base_url: str) -> str:
    return f"{base_url}/room/{quote(str(room_id), safe='')}"


def _dashboard_snapshot_url(room_id: str, base_url: str) -> str:
    return f"{base_url}/api/rooms/{quote(str(room_id), safe='')}/snapshot"


def _truthy(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _dashboard_check(room_id: str, args: dict) -> dict[str, Any]:
    """Return bounded dashboard reachability details for a newly-created room."""
    timeout_s = _finite_float(args.get("dashboard_timeout_s"), 1.0, "dashboard_timeout_s", minimum=0.0)
    if isinstance(timeout_s, str):
        timeout_s = 1.0
    base_url = _dashboard_base_url(args, require_loopback=True)
    room_url = _room_url(room_id, base_url)
    snapshot_url = _dashboard_snapshot_url(room_id, base_url)
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPHandler())
    opener.add_handler(urllib.request.HTTPSHandler())
    try:
        with opener.open(room_url, timeout=timeout_s) as response:
            if response.status != 200:
                raise RuntimeError(f"room page returned HTTP {response.status}")
        with opener.open(snapshot_url, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if response.status != 200 or payload.get("success") is not True:
                raise RuntimeError(f"room snapshot was not successful: {payload}")
    except Exception as exc:
        return {
            "dashboard_checked": True,
            "dashboard_reachable": False,
            "dashboard_snapshot_url": snapshot_url,
            "dashboard_warning": f"dashboard link is not reachable: {type(exc).__name__}: {exc}",
        }
    return {"dashboard_checked": True, "dashboard_reachable": True, "dashboard_snapshot_url": snapshot_url}


def _store() -> IdeaSparkStore:
    store = IdeaSparkStore()
    store.initialize()
    return store


def _loads(value: str, default):
    if not value:
        return default
    return json.loads(value)


def _loads_dict(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _dict_field(args: dict, name: str) -> dict[str, Any] | str:
    value = args.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        return err(f"{name} must be a JSON object")
    return dict(value)


def _str_list_field(args: dict, name: str) -> list[str] | str:
    value = args.get(name)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        return err(f"{name} must be a list of nonempty strings")
    return list(value)


def _clamp_limit(raw: Any, default: int, *, maximum: int = 200) -> int | str:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return err("limit must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return err("limit must be an integer")
    return max(1, min(value, maximum))


def _finite_float(
    raw: Any,
    default: float,
    label: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float | str:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return err(f"{label} must be a finite number")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return err(f"{label} must be a finite number")
    if not math.isfinite(value):
        return err(f"{label} must be a finite number")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        return err(f"{label} out of range", **{label: value})
    return value


def _run_write(conn: sqlite3.Connection | None, fn: Callable[[sqlite3.Connection], str]) -> str:
    if conn is not None:
        return fn(conn)

    def run() -> str:
        store = _store()
        with store.connect() as active_conn:
            active_conn.execute("BEGIN IMMEDIATE")
            return fn(active_conn)

    return with_retry(run)


def _run_read(room_id: str, fn: Callable[[sqlite3.Connection], str]) -> str:
    def run() -> str:
        try:
            with IdeaSparkStore().connect_readonly() as conn:
                return fn(conn)
        except FileNotFoundError:
            return err("unknown room_id", room_id=room_id)
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return err("unknown room_id", room_id=room_id)
            raise

    return with_retry(run)


def _room(conn: sqlite3.Connection, room_id: str) -> dict | None:
    row = conn.execute("select * from rooms where room_id = ?", (room_id,)).fetchone()
    return dict(row) if row else None


def _open_room_or_err(conn: sqlite3.Connection, room_id: str) -> tuple[dict | None, str | None]:
    room = _room(conn, room_id)
    if not room:
        return None, err("unknown room_id", room_id=room_id)
    if room["status"] in TERMINAL_STATUSES:
        return None, err("room is already closed; create a new room", room_id=room_id, room_status=room["status"])
    return room, None


def _require(args: dict, *names: str) -> str | None:
    for name in names:
        if args.get(name) in (None, ""):
            return name
    return None


def _message_dict(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["artifact_ids"] = _loads(item.pop("artifact_ids_json"), [])
    return item


def _expected_agents(room: dict) -> list[str]:
    metadata = _loads_dict(room.get("metadata_json"))
    agents = metadata.get("expected_agents", [])
    return [str(agent) for agent in agents] if isinstance(agents, list) else []


def _joined_agents(conn: sqlite3.Connection, room_id: str) -> list[str]:
    rows = conn.execute("select agent_id from participants where room_id = ? order by agent_id", (room_id,)).fetchall()
    return [row["agent_id"] for row in rows]


def _room_counts(conn: sqlite3.Connection, room_id: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in ["participants", "messages", "artifacts", "gates"]:
        counts[name] = conn.execute(f"select count(*) as n from {name} where room_id = ?", (room_id,)).fetchone()["n"]
    counts["open_needs"] = conn.execute(
        "select count(*) as n from open_needs where room_id = ? and status in ('open', 'claimed')",
        (room_id,),
    ).fetchone()["n"]
    counts["total_needs"] = conn.execute(
        "select count(*) as n from open_needs where room_id = ?",
        (room_id,),
    ).fetchone()["n"]
    return counts


def _gate_dict(row: sqlite3.Row) -> dict[str, Any]:
    gate = dict(row)
    gate["input_artifact_ids"] = _loads(gate.pop("input_artifact_ids_json"), [])
    gate["score"] = _loads_dict(gate.pop("score_json"))
    gate["metadata"] = _loads_dict(gate.pop("metadata_json"))
    return gate


def _latest_gate(conn: sqlite3.Connection, room_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "select * from gates where room_id = ? order by rowid desc limit 1",
        (room_id,),
    ).fetchone()
    return _gate_dict(row) if row else None


def _open_need_summary(conn: sqlite3.Connection, room_id: str) -> dict[str, int]:
    summary = {"open": 0, "claimed": 0, "resolved": 0, "stale": 0, "cancelled": 0}
    rows = conn.execute("select status, count(*) as n from open_needs where room_id = ? group by status", (room_id,)).fetchall()
    for row in rows:
        summary[str(row["status"])] = row["n"]
    return summary


def _room_cursors(conn: sqlite3.Connection, room_id: str) -> dict[str, Any]:
    last_message = conn.execute("select max(message_id) as value from messages where room_id = ?", (room_id,)).fetchone()["value"]
    last_artifact = conn.execute("select max(updated_at) as value from artifacts where room_id = ?", (room_id,)).fetchone()["value"]
    last_gate = conn.execute("select max(created_at) as value from gates where room_id = ?", (room_id,)).fetchone()["value"]
    last_need = conn.execute("select max(updated_at) as value from open_needs where room_id = ?", (room_id,)).fetchone()["value"]
    return {
        "last_message_id": last_message,
        "last_artifact_updated_at": last_artifact,
        "last_gate_created_at": last_gate,
        "last_need_updated_at": last_need,
    }


def _phase_filter(args: dict) -> tuple[list[str] | None, str | list[str]] | str:
    if "phases" in args and args.get("phases") is not None:
        if not isinstance(args["phases"], list):
            return err("phases must be a list")
        phases = [str(phase) for phase in args["phases"] if phase not in (None, "")]
        if not phases:
            return err("phases must include at least one phase")
        return phases, phases
    phase = args.get("phase")
    if phase in (None, "", "*"):
        return None, "*"
    return [str(phase)], str(phase)


def _arrived_agents(conn: sqlite3.Connection, room_id: str, round_id: str, phases: list[str] | None) -> list[str]:
    params: list[Any] = [room_id, round_id]
    phase_clause = ""
    if phases is not None:
        placeholders = ", ".join("?" for _ in phases)
        phase_clause = f" and phase in ({placeholders})"
        params.extend(phases)
    rows = conn.execute(
        f"""
        select distinct agent_id from messages
        where room_id = ? and round_id = ?{phase_clause}
        order by agent_id
        """,
        params,
    ).fetchall()
    arrived = {row["agent_id"] for row in rows}
    for artifact in conn.execute("select producer_agent, metadata_json from artifacts where room_id = ?", (room_id,)):
        metadata = _loads_dict(artifact["metadata_json"])
        if metadata.get("round_id") == round_id and (phases is None or metadata.get("phase") in phases):
            arrived.add(artifact["producer_agent"])
    return sorted(arrived)


def _ordered_subset(order: list[str], values: list[str]) -> list[str]:
    value_set = set(values)
    ordered = [item for item in order if item in value_set]
    ordered.extend(sorted(value_set - set(order)))
    return ordered


def idea_spark_room_create(args: dict, **kwargs) -> str:
    missing = _require(args, "title", "topic")
    if missing:
        return err(f"missing required field: {missing}")
    raw_room_id = args.get("room_id")
    if "room_id" in args and raw_room_id is not None:
        try:
            room_id = validate_room_id(raw_room_id)
        except ValueError as exc:
            return err(str(exc))
    else:
        room_id = _new_id("room")
    metadata = _dict_field(args, "metadata")
    if isinstance(metadata, str):
        return metadata
    if "dashboard_timeout_s" in args and args.get("dashboard_timeout_s") is not None:
        timeout_check = _finite_float(args.get("dashboard_timeout_s"), 1.0, "dashboard_timeout_s", minimum=0.0)
        if isinstance(timeout_check, str):
            return timeout_check
    check_dashboard = _truthy(args.get("check_dashboard"))
    try:
        base_url = _dashboard_base_url(args, require_loopback=check_dashboard)
    except ValueError as exc:
        return err(str(exc))
    status = args["status"] if "status" in args else "open"
    if status != "open":
        return err("initial room status must be 'open'", status=status)
    protocol = args["protocol"] if "protocol" in args else PROTOCOL
    if not isinstance(protocol, str) or not protocol.strip():
        return err("protocol must be a nonempty string")
    try:
        if "workflow_mode" in args:
            if "workflow_mode" in metadata and metadata["workflow_mode"] != args["workflow_mode"]:
                return err("conflicting workflow_mode values")
            metadata["workflow_mode"] = args["workflow_mode"]
        mode = workflow_mode(metadata)
        workflow_summary(metadata, status)
        metadata["workflow_mode"] = mode
    except (ValueError, TypeError) as exc:
        return err(str(exc))
    now = _now()

    def apply(conn: sqlite3.Connection) -> str:
        conn.execute(
            """
            insert into rooms(room_id, title, topic, protocol, status, created_by, created_at, metadata_json)
            values (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id,
                args.get("title"),
                args.get("topic"),
                protocol,
                status,
                args.get("created_by"),
                now,
                canonical_json(metadata),
            ),
        )
        return ""

    try:
        _run_write(kwargs.get("conn"), apply)
    except sqlite3.IntegrityError:
        return err("room already exists", room_id=room_id)
    response = {
        "room_id": room_id,
        "status": status,
        **workflow_summary(metadata, status),
        "dashboard_url": f"{base_url}/",
        "room_url": _room_url(room_id, base_url),
        "dashboard_checked": False,
    }
    if check_dashboard:
        response.update(_dashboard_check(room_id, args))
    return ok(response)


def idea_spark_room_join(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id", "agent_id")
    if missing:
        return err(f"missing required field: {missing}")
    metadata = _dict_field(args, "metadata")
    if isinstance(metadata, str):
        return metadata
    now = _now()

    def apply(conn: sqlite3.Connection) -> str:
        _, error = _open_room_or_err(conn, args["room_id"])
        if error:
            return error
        conn.execute(
            """
            insert into participants(room_id, agent_id, role, display_name, status, joined_at, last_seen_at, metadata_json)
            values (?, ?, ?, ?, 'joined', ?, ?, ?)
            on conflict(room_id, agent_id) do update set
                role=excluded.role,
                display_name=excluded.display_name,
                status='joined',
                last_seen_at=excluded.last_seen_at,
                metadata_json=excluded.metadata_json
            """,
            (
                args["room_id"],
                args["agent_id"],
                args.get("role"),
                args.get("display_name"),
                now,
                now,
                canonical_json(metadata),
            ),
        )
        return ok({"room_id": args["room_id"], "agent_id": args["agent_id"], "status": "joined"})

    return _run_write(kwargs.get("conn"), apply)


def idea_spark_message_post(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id", "agent_id", "content")
    if missing:
        return err(f"missing required field: {missing}")
    artifact_ids = _str_list_field(args, "artifact_ids")
    if isinstance(artifact_ids, str):
        return artifact_ids

    def apply(conn: sqlite3.Connection) -> str:
        _, error = _open_room_or_err(conn, args["room_id"])
        if error:
            return error
        cur = conn.execute(
            """
            insert into messages(room_id, round_id, phase, agent_id, role, content, artifact_ids_json, created_at)
            values (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                args["room_id"],
                args.get("round_id"),
                args.get("phase"),
                args["agent_id"],
                args.get("role"),
                args["content"],
                canonical_json(artifact_ids),
                _now(),
            ),
        )
        return ok({"room_id": args["room_id"], "message_id": cur.lastrowid})

    return _run_write(kwargs.get("conn"), apply)


def idea_spark_message_read(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id")
    if missing:
        return err(f"missing required field: {missing}")
    order = str(args.get("order", "asc")).lower()
    if order not in {"asc", "desc"}:
        return err("order must be asc or desc", order=args.get("order"))
    limit = _clamp_limit(args.get("limit"), 100)
    if isinstance(limit, str):
        return limit
    clauses = ["room_id = ?"]
    params: list[Any] = [args["room_id"]]
    if args.get("after_message_id") is not None:
        raw_after = args.get("after_message_id")
        if isinstance(raw_after, bool):
            return err("after_message_id must be an integer")
        try:
            after_id = int(raw_after)
        except (TypeError, ValueError):
            return err("after_message_id must be an integer")
        clauses.append("message_id > ?")
        params.append(after_id)
    for field in ("round_id", "phase", "agent_id"):
        if args.get(field) is not None:
            clauses.append(f"{field} = ?")
            params.append(args[field])
    params.append(limit)

    def read(conn: sqlite3.Connection) -> str:
        if not _room(conn, args["room_id"]):
            return err("unknown room_id", room_id=args["room_id"])
        rows = conn.execute(
            f"select * from messages where {' and '.join(clauses)} order by message_id {order} limit ?",
            params,
        ).fetchall()
        messages = [_message_dict(row) for row in rows]
        last_message_id = max((message["message_id"] for message in messages), default=None)
        return ok({"room_id": args["room_id"], "messages": messages, "next_cursor": {"last_message_id": last_message_id}})

    return _run_read(args["room_id"], read)


def idea_spark_room_status(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id")
    if missing:
        return err(f"missing required field: {missing}")

    def read(conn: sqlite3.Connection) -> str:
        room = _room(conn, args["room_id"])
        if not room:
            return err("unknown room_id", room_id=args["room_id"])
        counts = _room_counts(conn, args["room_id"])
        joined = _joined_agents(conn, args["room_id"])
        latest_gate = _latest_gate(conn, args["room_id"])
        open_need_summary = _open_need_summary(conn, args["room_id"])
        cursors = _room_cursors(conn, args["room_id"])
        expected = _expected_agents(room)
        missing_agents = [agent for agent in expected if agent not in set(joined)]
        return ok(
            {
                "room_id": args["room_id"],
                "status": room["status"],
                **workflow_summary(_loads(room["metadata_json"], {}), room["status"]),
                "counts": counts,
                "expected_agents": expected,
                "joined_agents": joined,
                "missing_expected_agents": missing_agents,
                "latest_gate": latest_gate,
                "has_terminal_gate": room["status"] == "gated",
                "open_need_summary": open_need_summary,
                "cursors": cursors,
            }
        )

    return _run_read(args["room_id"], read)


def idea_spark_round_wait(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id", "round_id")
    if missing:
        return err(f"missing required field: {missing}")
    phase_filter = _phase_filter(args)
    if isinstance(phase_filter, str):
        return phase_filter
    phases, phase_filter_value = phase_filter
    expected_override = None
    if "expected_agents" in args:
        if not isinstance(args["expected_agents"], list):
            return err("expected_agents must be a list")
        expected_override = [str(agent) for agent in args["expected_agents"]]
    timeout_s = _finite_float(args.get("timeout_s"), 120.0, "timeout_s", minimum=0.0)
    if isinstance(timeout_s, str):
        return timeout_s
    deadline = time.monotonic() + timeout_s
    store = IdeaSparkStore()

    def snapshot() -> tuple[str, list[str], list[str]] | str:
        try:
            with store.connect_readonly() as conn:
                room = _room(conn, args["room_id"])
                if not room:
                    return err("unknown room_id", room_id=args["room_id"])
                expected = expected_override if expected_override is not None else _expected_agents(room)
                arrived_raw = _arrived_agents(conn, args["room_id"], args["round_id"], phases)
        except FileNotFoundError:
            return err("unknown room_id", room_id=args["room_id"])
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return err("unknown room_id", room_id=args["room_id"])
            raise
        arrived = _ordered_subset(expected, arrived_raw)
        missing_agents = [agent for agent in expected if agent not in set(arrived_raw)]
        status = "complete" if not missing_agents else "waiting"
        return status, arrived, missing_agents

    while True:
        state = with_retry(snapshot)
        if isinstance(state, str):
            return state
        status, arrived, missing_agents = state
        if status == "complete":
            return ok({"status": "complete", "arrived_agents": arrived, "missing_agents": [], "phase_filter": phase_filter_value})
        if time.monotonic() >= deadline:
            return ok(
                {
                    "status": "timeout",
                    "arrived_agents": arrived,
                    "missing_agents": missing_agents,
                    "phase_filter": phase_filter_value,
                    "instruction": "continue with partial state and record missing agents explicitly",
                }
            )
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def _all_messages(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("select * from messages where room_id = ? order by message_id", (room_id,)).fetchall()
    return [_message_dict(row) for row in rows]


def _all_artifacts(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("select * from artifacts where room_id = ? order by rowid", (room_id,)).fetchall()
    return [_artifact_dict(conn, row, 0) for row in rows]


def _all_gates(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("select * from gates where room_id = ? order by rowid", (room_id,)).fetchall()
    return [_gate_dict(row) for row in rows]


def _all_open_needs(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("select * from open_needs where room_id = ? order by pressure_score desc, rowid", (room_id,)).fetchall()
    return [_need_dict(row) for row in rows]


def _need_dict(row: sqlite3.Row) -> dict[str, Any]:
    need = dict(row)
    need["metadata"] = _loads_dict(need.pop("metadata_json"))
    return need


def idea_spark_room_export(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id")
    if missing:
        return err(f"missing required field: {missing}")
    if args.get("format", "markdown") != "markdown":
        return err("unsupported export format", format=args.get("format"))

    def read(conn: sqlite3.Connection) -> str:
        room = _room(conn, args["room_id"])
        if not room:
            return err("unknown room_id", room_id=args["room_id"])
        messages = _all_messages(conn, args["room_id"])
        artifacts = _all_artifacts(conn, args["room_id"])
        gates = _all_gates(conn, args["room_id"])
        open_needs = _all_open_needs(conn, args["room_id"])
        links = [dict(row) for row in conn.execute(
            "select source_artifact_id, relation, target_artifact_id from artifact_links where room_id = ? order by link_id",
            (args["room_id"],),
        ).fetchall()]
        artifact_count = len(artifacts)
        gate_count = len(gates)
        open_need_count = len(open_needs)
        return ok(
            {
                "room_id": args["room_id"],
                "format": "markdown",
                "markdown": render_markdown(room, messages, artifacts, gates, open_needs, links),
                "artifact_count": artifact_count,
                "gate_count": gate_count,
                "open_need_count": open_need_count,
            }
        )

    return _run_read(args["room_id"], read)


def _artifact(conn: sqlite3.Connection, artifact_id: str) -> dict | None:
    row = conn.execute("select * from artifacts where artifact_id = ?", (artifact_id,)).fetchone()
    return dict(row) if row else None


def _artifact_in_room(conn: sqlite3.Connection, room_id: str, artifact_id: str) -> dict | None:
    artifact = _artifact(conn, artifact_id)
    if not artifact or artifact["room_id"] != room_id:
        return None
    return artifact


def _validate_artifact_refs(conn: sqlite3.Connection, room_id: str, artifact_ids: list[str]) -> str | None:
    for artifact_id in artifact_ids:
        if not _artifact_in_room(conn, room_id, artifact_id):
            return artifact_id
    return None


def _link_dict(row: sqlite3.Row) -> dict:
    return {
        "source_artifact_id": row["source_artifact_id"],
        "relation": row["relation"],
        "target_artifact_id": row["target_artifact_id"],
    }


def _artifact_dict(conn: sqlite3.Connection, row: sqlite3.Row, relation_depth: int) -> dict:
    item = dict(row)
    item["content"] = _loads(item.pop("content_json"), {})
    item["metadata"] = _loads_dict(item.pop("metadata_json"))
    if relation_depth >= 1:
        inbound = conn.execute(
            """
            select source_artifact_id, relation, target_artifact_id from artifact_links
            where room_id = ? and target_artifact_id = ? order by link_id
            """,
            (item["room_id"], item["artifact_id"]),
        ).fetchall()
        outbound = conn.execute(
            """
            select source_artifact_id, relation, target_artifact_id from artifact_links
            where room_id = ? and source_artifact_id = ? order by link_id
            """,
            (item["room_id"], item["artifact_id"]),
        ).fetchall()
        item["inbound_links"] = [_link_dict(row) for row in inbound]
        item["outbound_links"] = [_link_dict(row) for row in outbound]
    return item


def _insert_artifact(
    conn: sqlite3.Connection,
    *,
    room_id: str,
    artifact_type: str,
    producer_agent: str,
    title: str | None,
    content: dict,
    status: str = "proposed",
    metadata: dict | None = None,
    artifact_id: str | None = None,
    file_path: str | None = None,
) -> tuple[str, bool]:
    artifact_id = artifact_id or _new_id("artifact")
    identity = {
        "room_id": room_id, "artifact_type": artifact_type,
        "producer_agent": producer_agent, "title": title,
        "content_json": canonical_json(content), "file_path": file_path,
        "metadata_json": canonical_json(metadata or {}),
    }
    existing = conn.execute("select * from artifacts where artifact_id = ?", (artifact_id,)).fetchone()
    if existing:
        if any(existing[key] != value for key, value in identity.items()):
            raise ValueError("artifact_id already belongs to different content or work")
        return artifact_id, True
    now = _now()
    conn.execute(
        """insert into artifacts(
            artifact_id, room_id, schema_id, artifact_type, producer_agent, title,
            content_json, file_path, status, confidence, created_at, updated_at, metadata_json
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (artifact_id, room_id, PROTOCOL, artifact_type, producer_agent, title,
         identity["content_json"], file_path, status, None, now, now, identity["metadata_json"]),
    )
    return artifact_id, False


def _insert_link(
    conn: sqlite3.Connection,
    *,
    room_id: str,
    source_artifact_id: str,
    relation: str,
    target_artifact_id: str,
    created_by: str | None = None,
) -> int | None:
    conn.execute(
        """
        insert or ignore into artifact_links(room_id, source_artifact_id, relation, target_artifact_id, created_by, created_at)
        values (?, ?, ?, ?, ?, ?)
        """,
        (room_id, source_artifact_id, relation, target_artifact_id, created_by, _now()),
    )
    row = conn.execute(
        """
        select link_id from artifact_links
        where room_id = ? and source_artifact_id = ? and relation = ? and target_artifact_id = ?
        """,
        (room_id, source_artifact_id, relation, target_artifact_id),
    ).fetchone()
    return row["link_id"] if row else None


def idea_spark_artifact_create(args: dict, **kwargs) -> str:
    args = dict(args)
    if "artifact_type" not in args and "type" in args:
        args["artifact_type"] = args["type"]
    if "producer_agent" not in args:
        if "created_by" in args:
            args["producer_agent"] = args["created_by"]
        elif "agent_id" in args:
            args["producer_agent"] = args["agent_id"]
    if "content" in args and not isinstance(args["content"], dict):
        args["content"] = {"text": str(args["content"])}
    file_path = args.get("file_path")
    if file_path is not None:
        if not isinstance(file_path, str) or not file_path.strip():
            return err("file_path must be a nonempty path")
        try:
            path = Path(file_path).expanduser().resolve(strict=True)
            if not path.is_file() or not path.read_text(encoding="utf-8").strip():
                return err("file_path must reference a nonempty UTF-8 file")
            file_path = str(path)
        except (OSError, RuntimeError, UnicodeError) as exc:
            return err(f"cannot read artifact file: {exc}")
        args.setdefault("content", {})
    provided_id = args.get("artifact_id")
    if provided_id is not None and (not isinstance(provided_id, str) or not provided_id.strip()):
        return err("artifact_id must be a nonempty string")
    status = args.get("status", "proposed")
    missing = _require(args, "room_id", "artifact_type", "producer_agent", "content")
    if missing:
        return err(f"missing required field: {missing}")
    if args["artifact_type"] not in ARTIFACT_TYPES:
        return err("invalid artifact_type", artifact_type=args["artifact_type"])
    if status not in ARTIFACT_STATUSES:
        return err("invalid artifact status", status=status)
    if not isinstance(args["content"], dict):
        return err("content must be an object")
    metadata = _dict_field(args, "metadata")
    if isinstance(metadata, str):
        return metadata
    parent_links = args.get("parent_links") or []
    if not isinstance(parent_links, list):
        return err("parent_links must be a list")
    for link in parent_links:
        if not isinstance(link, dict):
            return err("parent_links items must be objects")
        if link.get("relation") not in RELATIONS:
            return err("invalid relation", relation=link.get("relation"))
        if not isinstance(link.get("source_artifact_id"), str) or not link["source_artifact_id"].strip():
            return err("parent link missing source_artifact_id")

    def apply(conn: sqlite3.Connection) -> str:
        room = _room(conn, args["room_id"])
        if not room:
            return err("unknown room_id", room_id=args["room_id"])
        is_terminal = room["status"] in TERMINAL_STATUSES
        if is_terminal and args["artifact_type"] != "PriorArtEvidence":
            existing = _artifact_in_room(conn, args["room_id"], provided_id) if provided_id else None
            if existing is None:
                return err("room is already closed; create a new room", room_id=args["room_id"], room_status=room["status"])
        for link in parent_links:
            if not _artifact_in_room(conn, args["room_id"], link["source_artifact_id"]):
                return err("unknown parent artifact", artifact_id=link["source_artifact_id"])
        try:
            artifact_id, deduplicated = _insert_artifact(
                conn,
                room_id=args["room_id"],
                artifact_type=args["artifact_type"],
                producer_agent=args["producer_agent"],
                title=args.get("title"),
                content=args["content"],
                status=status,
                metadata=metadata,
                artifact_id=provided_id,
                file_path=file_path,
            )
        except ValueError as exc:
            return err(str(exc), artifact_id=provided_id)
        if file_path and not (is_terminal and deduplicated):
            now = _now()
            conn.execute(
                """insert into participants(room_id, agent_id, role, status, joined_at, last_seen_at)
                values (?, ?, ?, 'joined', ?, ?) on conflict(room_id, agent_id)
                do update set last_seen_at = excluded.last_seen_at""",
                (args["room_id"], args["producer_agent"], metadata.get("role"), now, now),
            )
        if not deduplicated:
            for link in parent_links:
                _insert_link(
                    conn,
                    room_id=args["room_id"],
                    source_artifact_id=link["source_artifact_id"],
                    relation=link["relation"],
                    target_artifact_id=artifact_id,
                    created_by=args["producer_agent"],
                )
        saved_status = conn.execute("select status from artifacts where artifact_id = ?", (artifact_id,)).fetchone()[0]
        return ok({"artifact_id": artifact_id, "file_path": file_path, "status": saved_status, "deduplicated": deduplicated})

    return _run_write(kwargs.get("conn"), apply)


def idea_spark_artifact_read(args: dict, **kwargs) -> str:
    args = dict(args)
    if "artifact_ids" not in args and "artifact_id" in args:
        args["artifact_ids"] = [args["artifact_id"]]
    if "artifact_type" not in args and "type" in args:
        args["artifact_type"] = args["type"]
    if "producer_agent" not in args and "created_by" in args:
        args["producer_agent"] = args["created_by"]
    missing = _require(args, "room_id")
    if missing:
        return err(f"missing required field: {missing}")
    order = str(args.get("order", "asc")).lower()
    if order not in {"asc", "desc"}:
        return err("order must be asc or desc", order=args.get("order"))
    limit = _clamp_limit(args.get("limit"), 200)
    if isinstance(limit, str):
        return limit
    raw_depth = args.get("relation_depth", 0)
    if isinstance(raw_depth, bool):
        return err("relation_depth must be an integer")
    try:
        relation_depth = int(raw_depth)
    except (TypeError, ValueError):
        return err("relation_depth must be an integer")
    clauses = ["room_id = ?"]
    params: list[Any] = [args["room_id"]]
    artifact_ids = _str_list_field(args, "artifact_ids")
    if isinstance(artifact_ids, str):
        return artifact_ids
    if artifact_ids:
        placeholders = ",".join("?" for _ in artifact_ids)
        clauses.append(f"artifact_id in ({placeholders})")
        params.extend(artifact_ids)
    if args.get("created_after") is not None:
        clauses.append("created_at > ?")
        params.append(args["created_after"])
    if args.get("updated_after") is not None:
        clauses.append("updated_at > ?")
        params.append(args["updated_after"])
    sort_column = "updated_at" if args.get("updated_after") is not None else "created_at"
    for arg_name, column in [("artifact_type", "artifact_type"), ("status", "status"), ("producer_agent", "producer_agent")]:
        if args.get(arg_name):
            clauses.append(f"{column} = ?")
            params.append(args[arg_name])
    params.append(limit)

    def read(conn: sqlite3.Connection) -> str:
        if not _room(conn, args["room_id"]):
            return err("unknown room_id", room_id=args["room_id"])
        rows = conn.execute(
            f"select * from artifacts where {' and '.join(clauses)} order by {sort_column} {order}, rowid {order} limit ?",
            params,
        ).fetchall()
        artifacts = [_artifact_dict(conn, row, relation_depth) for row in rows]
        last_updated_at = max((artifact["updated_at"] for artifact in artifacts), default=None)
        return ok(
            {
                "room_id": args["room_id"],
                "artifacts": artifacts,
                "next_cursor": {"last_artifact_updated_at": last_updated_at},
            }
        )

    return _run_read(args["room_id"], read)


def idea_spark_artifact_link(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id", "source_artifact_id", "relation", "target_artifact_id")
    if missing:
        return err(f"missing required field: {missing}")
    if args["relation"] not in RELATIONS:
        return err("invalid relation", relation=args["relation"])

    def apply(conn: sqlite3.Connection) -> str:
        _, error = _open_room_or_err(conn, args["room_id"])
        if error:
            return error
        if not _artifact_in_room(conn, args["room_id"], args["source_artifact_id"]):
            return err("unknown source_artifact_id", artifact_id=args["source_artifact_id"])
        if not _artifact_in_room(conn, args["room_id"], args["target_artifact_id"]):
            return err("unknown target_artifact_id", artifact_id=args["target_artifact_id"])
        link_id = _insert_link(
            conn,
            room_id=args["room_id"],
            source_artifact_id=args["source_artifact_id"],
            relation=args["relation"],
            target_artifact_id=args["target_artifact_id"],
            created_by=args.get("created_by"),
        )
        return ok({"room_id": args["room_id"], "link_id": link_id})

    return _run_write(kwargs.get("conn"), apply)


def idea_spark_artifact_status_update(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id", "artifact_id", "status")
    if missing:
        return err(f"missing required field: {missing}")
    if args["status"] not in ARTIFACT_STATUSES:
        return err("invalid artifact status", status=args["status"])

    def apply(conn: sqlite3.Connection) -> str:
        _, error = _open_room_or_err(conn, args["room_id"])
        if error:
            return error
        if not _artifact_in_room(conn, args["room_id"], args["artifact_id"]):
            return err("unknown artifact_id", artifact_id=args["artifact_id"])
        conn.execute(
            "update artifacts set status = ?, updated_at = ? where artifact_id = ?",
            (args["status"], _now(), args["artifact_id"]),
        )
        return ok({"artifact_id": args["artifact_id"], "status": args["status"]})

    return _run_write(kwargs.get("conn"), apply)


def _gate_link_relation(decision: str) -> str:
    return "passes_gate" if decision == "accepted" else "rejected_by_gate"


def idea_spark_gate_record(args: dict, **kwargs) -> str:
    args = dict(args)
    if "created_by" not in args and "decided_by" in args:
        args["created_by"] = args["decided_by"]
    missing = _require(args, "room_id", "gate_type", "decision", "rationale")
    if missing:
        return err(f"missing required field: {missing}")
    if args["decision"] not in GATE_DECISIONS:
        return err("invalid gate decision", decision=args["decision"])
    input_artifact_ids = _str_list_field(args, "input_artifact_ids")
    if isinstance(input_artifact_ids, str):
        return input_artifact_ids
    score = _dict_field(args, "score")
    if isinstance(score, str):
        return score
    metadata = _dict_field(args, "metadata")
    if isinstance(metadata, str):
        return metadata
    status_updates = args.get("status_updates") or []
    if not isinstance(status_updates, list):
        return err("status_updates must be a list")
    for update in status_updates:
        if not isinstance(update, dict):
            return err("status_updates items must be objects")
        if update.get("status") not in ARTIFACT_STATUSES:
            return err("invalid artifact status", status=update.get("status"))
        if not isinstance(update.get("artifact_id"), str) or not update["artifact_id"].strip():
            return err("status update missing artifact_id")

    def apply(conn: sqlite3.Connection) -> str:
        room = _room(conn, args["room_id"])
        if not room:
            return err("unknown room_id", room_id=args["room_id"])
        mode = workflow_mode(_loads_dict(room["metadata_json"]))
        if args.get("close_room") and mode != OPEN_DISCUSSION:
            return err(f"{mode} finishes through workflow checkpoint; record this gate with close_room=false")
        if room["status"] in TERMINAL_STATUSES:
            if args.get("close_room") and room["status"] == "gated":
                latest = _latest_gate(conn, args["room_id"])
                same_gate = (
                    latest is not None
                    and latest["gate_type"] == args["gate_type"]
                    and latest["decision"] == args["decision"]
                    and latest["rationale"] == args["rationale"]
                    and latest["input_artifact_ids"] == input_artifact_ids
                    and latest["score"] == score
                    and latest["metadata"] == metadata
                    and all(
                        (art := _artifact_in_room(conn, args["room_id"], u["artifact_id"])) is not None
                        and art["status"] == u["status"]
                        for u in status_updates
                    )
                )
                if same_gate:
                    gate_art = conn.execute(
                        "select artifact_id from artifacts where room_id = ? and artifact_type = 'GateDecision' order by rowid desc limit 1",
                        (args["room_id"],),
                    ).fetchone()
                    return ok(
                        {
                            "gate_id": latest["gate_id"],
                            "gate_artifact_id": gate_art["artifact_id"] if gate_art else None,
                            "decision": latest["decision"],
                            "room_status": "gated",
                            "idempotent": True,
                        }
                    )
                return err("room already finished with a different gate; create a new room", room_id=args["room_id"])
            return err("room is already closed; create a new room", room_id=args["room_id"], room_status=room["status"])

        bad_ref = _validate_artifact_refs(conn, args["room_id"], input_artifact_ids)
        if bad_ref:
            return err("unknown input artifact", artifact_id=bad_ref)
        bad_update = _validate_artifact_refs(conn, args["room_id"], [u["artifact_id"] for u in status_updates])
        if bad_update:
            return err("unknown status update artifact", artifact_id=bad_update)
        gate_id = _new_id("gate")
        gate_artifact_id = _new_id("artifact")
        gate_content = {
            "gate_id": gate_id,
            "gate_type": args["gate_type"],
            "input_artifact_ids": input_artifact_ids,
            "decision": args["decision"],
            "score": score,
            "rationale": args["rationale"],
            "metadata": metadata,
        }
        room_status = "gated" if args.get("close_room") else room["status"]
        conn.execute(
            """
            insert into gates(gate_id, room_id, gate_type, input_artifact_ids_json, decision, score_json, rationale, created_by, created_at, metadata_json)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                gate_id,
                args["room_id"],
                args["gate_type"],
                canonical_json(input_artifact_ids),
                args["decision"],
                canonical_json(score),
                args["rationale"],
                args.get("created_by"),
                _now(),
                canonical_json(metadata),
            ),
        )
        _insert_artifact(
            conn,
            room_id=args["room_id"],
            artifact_type="GateDecision",
            producer_agent=args.get("created_by") or "gatekeeper",
            title=f"{args['gate_type']} gate: {args['decision']}",
            content=gate_content,
            status="accepted",
            metadata={"gate_id": gate_id},
            artifact_id=gate_artifact_id,
        )
        if args.get("close_room"):
            conn.execute("update rooms set status = ? where room_id = ?", ("gated", args["room_id"]))
        for update in status_updates:
            conn.execute(
                "update artifacts set status = ?, updated_at = ? where artifact_id = ?",
                (update["status"], _now(), update["artifact_id"]),
            )
            _insert_link(
                conn,
                room_id=args["room_id"],
                source_artifact_id=gate_artifact_id,
                relation=_gate_link_relation(args["decision"]),
                target_artifact_id=update["artifact_id"],
                created_by=args.get("created_by"),
            )
        return ok(
            {
                "gate_id": gate_id,
                "gate_artifact_id": gate_artifact_id,
                "decision": args["decision"],
                "room_status": room_status,
            }
        )

    return _run_write(kwargs.get("conn"), apply)


def idea_spark_need_create(args: dict, **kwargs) -> str:
    args = dict(args)
    if "pressure_score" not in args:
        args["pressure_score"] = 0.5
    missing = _require(args, "room_id", "target_artifact_type", "query", "rationale")
    if missing:
        return err(f"missing required field: {missing}")
    if args["target_artifact_type"] not in ARTIFACT_TYPES:
        return err("invalid target_artifact_type", target_artifact_type=args["target_artifact_type"])
    pressure_score = _finite_float(args.get("pressure_score"), 0.5, "pressure_score", minimum=0.0, maximum=1.0)
    if isinstance(pressure_score, str):
        return pressure_score
    metadata = _dict_field(args, "metadata")
    if isinstance(metadata, str):
        return metadata

    def apply(conn: sqlite3.Connection) -> str:
        need_id = _new_id("need")
        now = _now()
        _, error = _open_room_or_err(conn, args["room_id"])
        if error:
            return error
        conn.execute(
            """
            insert into open_needs(
                need_id, room_id, target_artifact_type, query, rationale, pressure_score,
                status, claimed_by_agent, created_by, created_at, updated_at, metadata_json
            ) values (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)
            """,
            (
                need_id,
                args["room_id"],
                args["target_artifact_type"],
                args["query"],
                args["rationale"],
                pressure_score,
                args.get("claimed_by_agent"),
                args.get("created_by"),
                now,
                now,
                canonical_json(metadata),
            ),
        )
        return ok({"need_id": need_id, "status": "open", "pressure_score": pressure_score})

    return _run_write(kwargs.get("conn"), apply)


def idea_spark_need_update(args: dict, **kwargs) -> str:
    missing = _require(args, "room_id", "need_id", "status", "updated_by")
    if missing:
        return err(f"missing required field: {missing}")
    if args["status"] not in NEED_STATUSES:
        return err("invalid need status", status=args["status"])
    resolution_artifact_ids = _str_list_field(args, "resolution_artifact_ids")
    if isinstance(resolution_artifact_ids, str):
        return resolution_artifact_ids
    metadata_patch = _dict_field(args, "metadata")
    if isinstance(metadata_patch, str):
        return metadata_patch

    def apply(conn: sqlite3.Connection) -> str:
        _, error = _open_room_or_err(conn, args["room_id"])
        if error:
            return error
        row = conn.execute(
            "select * from open_needs where room_id = ? and need_id = ?",
            (args["room_id"], args["need_id"]),
        ).fetchone()
        if not row:
            return err("unknown need_id", need_id=args["need_id"])
        bad_ref = _validate_artifact_refs(conn, args["room_id"], resolution_artifact_ids)
        if bad_ref:
            return err("unknown resolution artifact", artifact_id=bad_ref)
        current = _need_dict(row)
        metadata = {**current["metadata"], **metadata_patch}
        if resolution_artifact_ids:
            metadata["resolution_artifact_ids"] = resolution_artifact_ids
        if "resolution_rationale" in args:
            metadata["resolution_rationale"] = args["resolution_rationale"]
        metadata["updated_by"] = args["updated_by"]
        if args["status"] == "claimed":
            claimed_by_agent = args.get("claimed_by_agent") or args["updated_by"]
        elif args["status"] == "open" and "claimed_by_agent" not in args:
            claimed_by_agent = None
        else:
            claimed_by_agent = args.get("claimed_by_agent", current.get("claimed_by_agent"))
        conn.execute(
            """
            update open_needs
            set status = ?, claimed_by_agent = ?, updated_at = ?, metadata_json = ?
            where room_id = ? and need_id = ?
            """,
            (
                args["status"],
                claimed_by_agent,
                _now(),
                canonical_json(metadata),
                args["room_id"],
                args["need_id"],
            ),
        )
        return ok({"room_id": args["room_id"], "need_id": args["need_id"], "status": args["status"]})

    return _run_write(kwargs.get("conn"), apply)


_TOOL_DESCRIPTIONS = {
    "idea_spark_room_create": "Create an Idea-Spark shared-ledger review room and return room_url for the dashboard. Pass check_dashboard=true to perform a bounded dashboard reachability check before presenting the link as openable. Set metadata.expected_agents when round barriers should wait for named child agents. For protocol guidance, read the installed idea-spark-usage workflow skill.",
    "idea_spark_room_join": "Register a participant in an Idea-Spark room. Parent file collection registers producers automatically.",
    "idea_spark_room_status": "Return mode, parent workflow checkpoint, completion status, ledger counts and missing participants.",
    "idea_spark_message_post": "Post a concise round/phase narrative update, optionally linked to artifact IDs. Use artifacts for durable claims rather than only free text.",
    "idea_spark_message_read": "Read room messages, optionally filtered by round_id, phase, or agent_id.",
    "idea_spark_round_wait": "Wait for ledger arrivals from expected agents via messages or phase-tagged artifacts. This does not wait for native worker execution. Optional phase filters exact phase, phase='*' or omitted matches any phase, and phases=[...] matches several role-specific phases. Always use a finite timeout_s and continue with partial state on timeout.",
    "idea_spark_artifact_create": "Register a typed review artifact with inline content or file_path. Optional artifact_id identifies retries of one delivery; different reviewer contributions stay independent.",
    "idea_spark_artifact_read": "Read artifacts in a room, optionally by artifact_id, type, or status, including file_path and linked provenance. Read referenced files with native file tools for the full body.",
    "idea_spark_artifact_link": "Link two artifacts with a typed provenance relation such as supports, critiques, rebuts, supersedes, requires, or cites.",
    "idea_spark_artifact_status_update": "Update an artifact lifecycle status: proposed, accepted, rejected, superseded, retracted, or stale.",
    "idea_spark_gate_record": "Record an explicit research gate. Open discussion closes with close_room=true; deep exploration finishes through the workflow CLI checkpoint.",
    "idea_spark_need_create": "Create an open evidence/review need when information is missing or unresolved risk remains.",
    "idea_spark_need_update": "Update an OpenNeed lifecycle status and attach resolution artifacts or claim metadata.",
    "idea_spark_room_export": "Export the deterministic Markdown report for an Idea-Spark room from ledger state.",
}

_TOOL_PROPERTIES = {
    "room_id": {"type": "string", "description": "Idea-Spark room id."},
    "agent_id": {"type": "string", "description": "Stable child/parent agent id."},
    "role": {"type": "string", "description": "Role name, e.g. PriorArtBreaker or Gatekeeper."},
    "round_id": {"type": "string", "description": "Round identifier such as r1."},
    "phase": {"type": "string", "description": "Optional protocol phase such as review, rebuttal, gate, or '*' for any phase in round_wait."},
    "artifact_id": {"type": "string", "description": "Artifact id."},
    "need_id": {"type": "string", "description": "OpenNeed id."},
    "artifact_ids": {"type": "array", "items": {"type": "string"}, "description": "Artifact ids linked to this message."},
    "expected_agents": {"type": "array", "items": {"type": "string"}, "description": "Expected agent ids for this barrier."},
    "phases": {"type": "array", "items": {"type": "string"}, "description": "Optional phase list for a multi-phase round_wait barrier."},
    "metadata": {"type": "object", "description": "Optional structured metadata.", "additionalProperties": True},
}

_SCHEMA_FIELDS = {
    "idea_spark_room_create": ["room_id", "title", "topic", "created_by", "protocol", "status", "workflow_mode", "dashboard_base_url", "check_dashboard", "dashboard_timeout_s", "metadata"],
    "idea_spark_room_join": ["room_id", "agent_id", "role", "display_name", "metadata"],
    "idea_spark_room_status": ["room_id"],
    "idea_spark_message_post": ["room_id", "round_id", "phase", "agent_id", "role", "content", "artifact_ids"],
    "idea_spark_message_read": ["room_id", "round_id", "phase", "agent_id", "after_message_id", "order", "limit"],
    "idea_spark_round_wait": ["room_id", "round_id", "phase", "phases", "expected_agents", "timeout_s"],
    "idea_spark_artifact_create": ["room_id", "type", "title", "content", "created_by", "status", "metadata", "artifact_id", "file_path"],
    "idea_spark_artifact_read": ["room_id", "artifact_id", "type", "status", "created_after", "updated_after", "order", "limit"],
    "idea_spark_artifact_link": ["room_id", "source_artifact_id", "target_artifact_id", "relation", "created_by", "metadata"],
    "idea_spark_artifact_status_update": ["room_id", "artifact_id", "status", "updated_by", "rationale"],
    "idea_spark_gate_record": ["room_id", "gate_type", "decision", "input_artifact_ids", "rationale", "decided_by", "score", "metadata", "close_room"],
    "idea_spark_need_create": ["room_id", "target_artifact_type", "query", "rationale", "pressure_score", "claimed_by_agent", "created_by", "metadata"],
    "idea_spark_need_update": [
        "room_id",
        "need_id",
        "status",
        "claimed_by_agent",
        "resolution_artifact_ids",
        "resolution_rationale",
        "updated_by",
        "metadata",
    ],
    "idea_spark_room_export": ["room_id", "format"],
}

_REQUIRED_FIELDS = {
    "idea_spark_room_create": ["title", "topic"],
    "idea_spark_room_join": ["room_id", "agent_id"],
    "idea_spark_room_status": ["room_id"],
    "idea_spark_message_post": ["room_id", "agent_id", "content"],
    "idea_spark_message_read": ["room_id"],
    "idea_spark_round_wait": ["room_id", "round_id"],
    "idea_spark_artifact_create": ["room_id", "type", "title", "created_by"],
    "idea_spark_artifact_read": ["room_id"],
    "idea_spark_artifact_link": ["room_id", "source_artifact_id", "target_artifact_id", "relation", "created_by"],
    "idea_spark_artifact_status_update": ["room_id", "artifact_id", "status", "updated_by"],
    "idea_spark_gate_record": ["room_id", "gate_type", "decision", "input_artifact_ids", "rationale", "decided_by"],
    "idea_spark_need_create": ["room_id", "target_artifact_type", "query", "rationale"],
    "idea_spark_need_update": ["room_id", "need_id", "status", "updated_by"],
    "idea_spark_room_export": ["room_id"],
}

_FIELD_OVERRIDES = {
    "workflow_mode": {"type": "string", "enum": list(WORKFLOW_MODES)},
    "file_path": {"type": "string", "description": "Absolute path to the complete UTF-8 artifact; content may hold a summary."},
    "title": {"type": "string"},
    "topic": {"type": "string"},
    "created_by": {"type": "string"},
    "protocol": {"type": "string"},
    "status": {"type": "string"},
    "dashboard_base_url": {"type": "string", "description": "Optional dashboard base URL used to compute room_url, e.g. http://127.0.0.1:8879."},
    "check_dashboard": {"type": "boolean"},
    "dashboard_timeout_s": {"type": "number", "minimum": 0},
    "display_name": {"type": "string"},
    "content": {"type": "string"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
    "after_message_id": {"type": "integer", "minimum": 0},
    "created_after": {"type": "string"},
    "updated_after": {"type": "string"},
    "order": {"type": "string", "enum": ["asc", "desc"]},
    "timeout_s": {"type": "number", "minimum": 0},
    "type": {"type": "string", "enum": sorted(ARTIFACT_TYPES)},
    "source_artifact_id": {"type": "string"},
    "target_artifact_id": {"type": "string"},
    "relation": {"type": "string", "enum": sorted(RELATIONS)},
    "updated_by": {"type": "string"},
    "rationale": {"type": "string"},
    "gate_type": {"type": "string"},
    "decision": {"type": "string", "enum": sorted(GATE_DECISIONS)},
    "input_artifact_ids": {"type": "array", "items": {"type": "string"}},
    "resolution_artifact_ids": {"type": "array", "items": {"type": "string"}},
    "resolution_rationale": {"type": "string"},
    "decided_by": {"type": "string"},
    "score": {"type": "object", "additionalProperties": True},
    "close_room": {"type": "boolean"},
    "target_artifact_type": {"type": "string", "enum": sorted(ARTIFACT_TYPES)},
    "query": {"type": "string"},
    "pressure_score": {"type": "number"},
    "claimed_by_agent": {"type": "string"},
    "format": {"type": "string", "enum": ["markdown"]},
}


def _property_schema(field: str) -> dict:
    return dict(_TOOL_PROPERTIES.get(field, _FIELD_OVERRIDES.get(field, {"type": "string"})))


def schema_for(name: str) -> dict:
    fields = _SCHEMA_FIELDS.get(name, [])
    return {
        "name": name,
        "description": _TOOL_DESCRIPTIONS.get(name, f"Idea-Spark tool: {name}"),
        "parameters": {
            "type": "object",
            "properties": {field: _property_schema(field) for field in fields},
            "required": _REQUIRED_FIELDS.get(name, []),
            "additionalProperties": True,
        },
    }


HANDLERS: dict[str, Callable] = {name: globals()[name] for name in TOOL_NAMES}
