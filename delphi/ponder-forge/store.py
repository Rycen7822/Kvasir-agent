from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
    from .config import db_path as default_db_path, runs_dir as default_runs_dir, state_dir as default_state_dir
except ImportError:
    from config import db_path as default_db_path, runs_dir as default_runs_dir, state_dir as default_state_dir

JsonDict = dict[str, Any]
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_safe_id(value: Any, label: str = "id") -> str:
    if not isinstance(value, str) or not SAFE_ID_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"{label} must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}$ without '..'")
    return value


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def new_id(prefix: str) -> str:
    return f"pf_{prefix}_{uuid.uuid4().hex[:12]}"


def json_dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, sort_keys=True)


class PonderForgeStore:
    """Small durable state layer for Ponder-Forge runs.

    SQLite is the queryable state. JSONL under each run directory is the append-only
    audit trail. This class intentionally does not implement graph or gate logic;
    those belong to later phases.
    """

    def __init__(self, home: Path | str | None = None):
        self.home = Path(home).expanduser().resolve() if home is not None else None
        self.state_dir = default_state_dir(self.home)
        self.runs_dir = default_runs_dir(self.home)
        self.db_path = default_db_path(self.home)
        self._pending_jsonl: dict[int, list[tuple[str, JsonDict]]] = {}

    def initialize(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        migration = Path(__file__).resolve().parent / "migrations" / "0001_init.sql"
        with self.connect(raw=True) as conn:
            conn.executescript(migration.read_text(encoding="utf-8"))
            conn.commit()

    @contextmanager
    def connect(self, raw: bool = False, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        if not raw and not self.db_path.exists():
            self.initialize()
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn_key = id(conn)
        pending: list[tuple[str, JsonDict]] = []
        self._pending_jsonl[conn_key] = pending
        committed = False
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            if raw:
                conn.execute("PRAGMA journal_mode = WAL")
            if immediate:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
            committed = True
        except BaseException:
            conn.rollback()
            raise
        finally:
            self._pending_jsonl.pop(conn_key, None)
            conn.close()
        if committed and pending:
            for run_id, record in pending:
                try:
                    self._append_jsonl(run_id, record)
                except OSError:
                    pass

    def run_dir(self, run_id: str) -> Path:
        return self.runs_dir / validate_safe_id(run_id, "run_id")

    def events_path(self, run_id: str) -> Path:
        return self.run_dir(run_id) / "events.jsonl"

    def _insert(self, table: str, values: JsonDict, *, conn: sqlite3.Connection | None = None) -> JsonDict:
        columns = list(values)
        placeholders = ", ".join("?" for _ in columns)
        sql = f"insert into {table} ({', '.join(columns)}) values ({placeholders})"
        if conn is not None:
            conn.execute(sql, [values[column] for column in columns])
        else:
            with self.connect() as owned:
                owned.execute(sql, [values[column] for column in columns])
        return values

    def _append_jsonl(self, run_id: str, payload: JsonDict) -> None:
        path = self.events_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json_dumps(payload) + "\n")

    def queue_event_jsonl(self, conn: sqlite3.Connection, run_id: str, record: JsonDict) -> None:
        buf = self._pending_jsonl.get(id(conn))
        if buf is not None:
            buf.append((run_id, record))

    def append_event(
        self,
        run_id: str | None,
        event_type: str,
        payload: JsonDict,
        *,
        task_id: str | None = None,
        session_id: str | None = None,
        actor: str = "system",
        conn: sqlite3.Connection | None = None,
    ) -> JsonDict:
        event = {
            "event_id": new_id("event"),
            "run_id": run_id,
            "task_id": task_id,
            "session_id": session_id,
            "event_type": event_type,
            "actor": actor,
            "payload_json": json_dumps(payload),
            "created_at": now_iso(),
        }
        if conn is not None:
            self._insert("events", event, conn=conn)
            if run_id:
                self.queue_event_jsonl(conn, run_id, {**event, "payload": payload})
            return event
        with self.connect(immediate=True) as owned:
            self._insert("events", event, conn=owned)
            if run_id:
                self.queue_event_jsonl(owned, run_id, {**event, "payload": payload})
        return event

    def create_run(
        self,
        goal: str,
        profile: str,
        *,
        budget: JsonDict | None = None,
        config: JsonDict | None = None,
        parent_session_id: str | None = None,
        run_id: str | None = None,
    ) -> JsonDict:
        resolved_run_id = validate_safe_id(run_id, "run_id") if run_id is not None else new_id("run")
        ts = now_iso()
        row = {
            "run_id": resolved_run_id,
            "parent_session_id": parent_session_id,
            "user_goal": goal,
            "profile": profile,
            "status": "created",
            "budget_json": json_dumps(budget),
            "config_json": json_dumps(config),
            "created_at": ts,
            "updated_at": ts,
            "final_report_md": None,
        }
        with self.connect(immediate=True) as conn:
            self._insert("runs", row, conn=conn)
            self.append_event(row["run_id"], "run_created", {"goal": goal, "profile": profile}, conn=conn)
        return row

    def get_run(self, run_id: str, *, conn: sqlite3.Connection | None = None) -> JsonDict | None:
        sql = "select * from runs where run_id = ?"
        if conn is not None:
            row = conn.execute(sql, (run_id,)).fetchone()
        else:
            with self.connect() as owned:
                row = owned.execute(sql, (run_id,)).fetchone()
        return dict(row) if row else None

    def create_task(
        self,
        run_id: str,
        role: str,
        goal: str,
        *,
        context: str = "",
        node_id: str | None = None,
        parent_task_id: str | None = None,
        priority: int = 0,
        status: str = "queued",
        raw: JsonDict | None = None,
        task_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> JsonDict:
        validate_safe_id(run_id, "run_id")
        resolved_task_id = validate_safe_id(task_id, "task_id") if task_id is not None else new_id("task")
        row = {
            "task_id": resolved_task_id,
            "run_id": run_id,
            "node_id": node_id,
            "parent_task_id": parent_task_id,
            "hermes_child_session_id": None,
            "hermes_subagent_id": None,
            "role": role,
            "goal": goal,
            "context": context,
            "status": status,
            "priority": priority,
            "delegation_id": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
            "raw_json": json_dumps(raw),
        }
        if conn is not None:
            self._insert("agent_tasks", row, conn=conn)
            self.append_event(run_id, "task_created", {"role": role, "goal": goal}, task_id=row["task_id"], conn=conn)
            return row
        with self.connect(immediate=True) as owned:
            self._insert("agent_tasks", row, conn=owned)
            self.append_event(run_id, "task_created", {"role": role, "goal": goal}, task_id=row["task_id"], conn=owned)
        return row

    def create_workflow_node(
        self,
        *,
        run_id: str,
        profile: str,
        node_type: str,
        role: str,
        input_data: JsonDict | None = None,
        node_id: str | None = None,
        status: str = "queued",
        conn: sqlite3.Connection | None = None,
    ) -> JsonDict:
        ts = now_iso()
        row = {
            "node_id": node_id or new_id("node"),
            "run_id": run_id,
            "profile": profile,
            "node_type": node_type,
            "role": role,
            "status": status,
            "input_json": json_dumps(input_data),
            "output_json": "{}",
            "created_at": ts,
            "updated_at": ts,
        }
        self._insert("workflow_nodes", row, conn=conn)
        return row

    def update_workflow_node(
        self,
        run_id: str,
        node_id: str,
        status: str,
        input_data: JsonDict,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        sql = "update workflow_nodes set status = ?, input_json = ?, updated_at = ? where run_id = ? and node_id = ?"
        params = (status, json_dumps(input_data), now_iso(), run_id, node_id)
        if conn is not None:
            result = conn.execute(sql, params)
            if result.rowcount != 1:
                raise ValueError("board task id does not belong to this run")
            return
        with self.connect() as owned:
            result = owned.execute(sql, params)
            if result.rowcount != 1:
                raise ValueError("board task id does not belong to this run")

    def update_run_status(self, run_id: str, status: str, *, conn: sqlite3.Connection | None = None) -> None:
        sql = "update runs set status = ?, updated_at = ? where run_id = ?"
        params = (status, now_iso(), run_id)
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.connect() as owned:
            owned.execute(sql, params)

    def update_task_status(
        self,
        task_id: str,
        status: str,
        error: str | None = None,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        finished_at = now_iso() if status in {"finished", "failed", "partial", "cancelled"} else None
        sql = "update agent_tasks set status = ?, error = ?, finished_at = ? where task_id = ?"
        params = (status, error, finished_at, task_id)
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.connect() as owned:
            owned.execute(sql, params)

    def update_task_binding(
        self,
        task_id: str,
        *,
        child_session_id: str | None = None,
        subagent_id: str | None = None,
        status: str = "running",
        conn: sqlite3.Connection | None = None,
    ) -> None:
        started_at = now_iso() if status == "running" else None
        sql = (
            "update agent_tasks set hermes_child_session_id = coalesce(?, hermes_child_session_id), "
            "hermes_subagent_id = coalesce(?, hermes_subagent_id), status = ?, "
            "started_at = coalesce(started_at, ?) where task_id = ?"
        )
        params = (child_session_id, subagent_id, status, started_at, task_id)
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.connect() as owned:
            owned.execute(sql, params)

    def get_task(self, task_id: str, *, conn: sqlite3.Connection | None = None) -> JsonDict | None:
        sql = "select * from agent_tasks where task_id = ?"
        if conn is not None:
            row = conn.execute(sql, (task_id,)).fetchone()
        else:
            with self.connect() as owned:
                row = owned.execute(sql, (task_id,)).fetchone()
        return dict(row) if row else None

    def get_report(self, report_id: str, *, conn: sqlite3.Connection | None = None) -> JsonDict | None:
        sql = "select * from reports where report_id = ?"
        if conn is not None:
            row = conn.execute(sql, (report_id,)).fetchone()
        else:
            with self.connect() as owned:
                row = owned.execute(sql, (report_id,)).fetchone()
        return dict(row) if row else None

    def create_assertion(
        self,
        *,
        run_id: str,
        report_id: str | None,
        profile: str,
        assertion_type: str,
        text: str,
        importance: float = 0.5,
        confidence: float | None = None,
        raw: JsonDict | None = None,
        assertion_id: str | None = None,
        supersedes_assertion_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> JsonDict:
        row = {
            "assertion_id": assertion_id or new_id("assertion"),
            "run_id": run_id,
            "report_id": report_id,
            "profile": profile,
            "assertion_type": assertion_type,
            "text": text,
            "importance": importance,
            "confidence": confidence,
            "status": "unverified",
            "subject": None,
            "predicate": None,
            "object": None,
            "supersedes_assertion_id": supersedes_assertion_id,
            "created_at": now_iso(),
            "raw_json": json_dumps(raw),
        }
        self._insert("assertions", row, conn=conn)
        return row

    def create_edge(
        self,
        *,
        run_id: str,
        src_type: str,
        src_id: str,
        dst_type: str,
        dst_id: str,
        edge_type: str,
        weight: float = 1.0,
        raw: JsonDict | None = None,
        edge_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> JsonDict:
        row = {
            "edge_id": edge_id or new_id("edge"),
            "run_id": run_id,
            "src_type": src_type,
            "src_id": src_id,
            "dst_type": dst_type,
            "dst_id": dst_id,
            "edge_type": edge_type,
            "weight": weight,
            "raw_json": json_dumps(raw),
        }
        self._insert("graph_edges", row, conn=conn)
        return row

    def create_verdict(
        self,
        *,
        run_id: str,
        profile: str,
        target_type: str,
        target_id: str,
        reviewer_role: str,
        reviewer_task_id: str | None,
        verifier_mode: str,
        independent_from_task_id: str | None,
        verdict: str,
        confidence: float | None = None,
        rationale: str | None = None,
        required_actions: list | None = None,
        raw: JsonDict | None = None,
        verdict_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> JsonDict:
        row = {
            "verdict_id": verdict_id or new_id("verdict"),
            "run_id": run_id,
            "profile": profile,
            "target_type": target_type,
            "target_id": target_id,
            "reviewer_role": reviewer_role,
            "reviewer_task_id": reviewer_task_id,
            "verifier_mode": verifier_mode,
            "independent_from_task_id": independent_from_task_id,
            "verdict": verdict,
            "confidence": confidence,
            "rationale": rationale,
            "required_actions_json": json_dumps(required_actions or []),
            "created_at": now_iso(),
            "raw_json": json_dumps(raw),
        }
        if conn is not None:
            self._insert("verification_verdicts", row, conn=conn)
            self.append_event(run_id, "verdict_created", {"target_id": target_id, "verdict": verdict}, task_id=reviewer_task_id, conn=conn)
            return row
        with self.connect(immediate=True) as owned:
            self._insert("verification_verdicts", row, conn=owned)
            self.append_event(run_id, "verdict_created", {"target_id": target_id, "verdict": verdict}, task_id=reviewer_task_id, conn=owned)
        return row

    def update_final_report(
        self,
        run_id: str,
        final_report_md: str,
        *,
        status: str = "completed",
        conn: sqlite3.Connection | None = None,
    ) -> None:
        sql = "update runs set final_report_md = ?, status = ?, updated_at = ? where run_id = ?"
        params = (final_report_md, status, now_iso(), run_id)
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.connect() as owned:
            owned.execute(sql, params)

    @staticmethod
    def _allowed_tables() -> set[str]:
        return {
            "runs",
            "workflow_nodes",
            "agent_tasks",
            "reports",
            "assertions",
            "evidence_items",
            "artifacts",
            "graph_edges",
            "verification_verdicts",
            "final_statements",
            "statement_assertion_links",
            "events",
        }

    def list_rows(
        self,
        table: str,
        run_id: str | None = None,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[JsonDict]:
        if table not in self._allowed_tables():
            raise ValueError(f"unknown table: {table}")
        if run_id is None:
            sql = f"select * from {table}"
            params: tuple[Any, ...] = ()
        else:
            sql = f"select * from {table} where run_id = ?"
            params = (run_id,)
        if table == "reports":
            sql += " order by created_at, rowid"
        if conn is not None:
            rows = conn.execute(sql, params).fetchall()
        else:
            with self.connect() as owned:
                rows = owned.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
