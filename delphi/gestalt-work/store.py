"""Run-scoped collaboration. Native hosts, not this store, execute agents."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid

from delphi.api import write_json
from .verifier import verify_publication


TERMINAL_WORKERS = {"ended", "failed", "cancelled", "not_started"}
VALID_MODES = {"async_collaboration", "hard"}
VALID_PHASES = {"exploring", "landing", "paused", "stopping"}
STALE_CLAIM_NS = 20 * 60 * 1_000_000_000

_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "runs": [
        ("mode", "TEXT NOT NULL DEFAULT 'async_collaboration'"),
        ("phase", "TEXT NOT NULL DEFAULT 'exploring'"),
        ("config_json", "TEXT NOT NULL DEFAULT '{}'"),
    ],
    "workers": [
        ("generation", "INTEGER NOT NULL DEFAULT 1"),
        ("retired_reason", "TEXT"),
        ("started_ns", "INTEGER"),
        ("ended_ns", "INTEGER"),
        ("last_seen_seq", "INTEGER NOT NULL DEFAULT 0"),
        ("tasks_completed", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "tasks": [
        ("claimed_at_ns", "INTEGER"),
        ("merge_commit", "TEXT"),
    ],
    "publications": [
        ("target_task_id", "TEXT"),
        ("target_agent_id", "TEXT"),
        ("resolved_by", "TEXT"),
        ("resolution_note", "TEXT"),
        ("resolution", "TEXT"),
        ("evidence", "TEXT"),
    ],
}


def identity(prefix: str) -> str:
    return prefix + "_" + uuid.uuid4().hex


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class GestaltStore:
    def __init__(self, project: str):
        self.project = Path(project).resolve()
        self.root = Path(os.environ.get("DELPHI_HOME", self.project / ".kvasir/delphi")).resolve() / "gestalt-work"
        self.db_path = self.root / "state.sqlite3"

    def _migrate(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "create table if not exists task_dependencies ("
            "task_id text not null, prerequisite_id text not null, "
            "primary key(task_id, prerequisite_id))"
        )
        conn.execute(
            "create table if not exists directives ("
            "directive_id text primary key, run_id text not null, "
            "sequence integer not null, author text not null, "
            "priority text not null, body text not null, "
            "status text not null, created_ns integer not null)"
        )
        conn.execute("create index if not exists run_directives on directives(run_id, sequence)")
        for table, columns in _MIGRATIONS.items():
            existing = {row[1] for row in conn.execute(f"pragma table_info({table})")}
            if not existing:
                continue
            for column, spec in columns:
                if column not in existing:
                    conn.execute(f"alter table {table} add column {column} {spec}")

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        try:
            conn.execute("begin immediate")
            conn.execute("""
                create table if not exists runs (
                    run_id text primary key, project text not null, goal text not null,
                    worker_count integer not null, status text not null,
                    final_path text, reason text, created_ns integer not null,
                    mode text not null default 'async_collaboration',
                    phase text not null default 'exploring',
                    config_json text not null default '{}')
            """)
            conn.execute("""
                create table if not exists workers (
                    run_id text not null, agent_id text not null, ordinal integer not null,
                    status text not null, host_agent_id text, file_path text not null,
                    receipt_path text not null, workspace text not null, scratch text not null,
                    collected_publication text,
                    generation integer not null default 1,
                    retired_reason text, started_ns integer, ended_ns integer,
                    last_seen_seq integer not null default 0,
                    tasks_completed integer not null default 0,
                    primary key(run_id, agent_id))
            """)
            conn.execute("""
                create table if not exists tasks (
                    task_id text primary key, run_id text not null, title text not null,
                    title_key text not null, description text not null, output_scope text not null,
                    state text not null, owner text, claim_version integer not null default 0,
                    publication_id text, created_ns integer not null,
                    claimed_at_ns integer, merge_commit text,
                    unique(run_id, title_key))
            """)
            conn.execute("""
                create unique index if not exists active_claim on tasks(run_id, owner)
                    where state='claimed'
            """)
            conn.execute("""
                create table if not exists task_dependencies (
                    task_id text not null, prerequisite_id text not null,
                    primary key(task_id, prerequisite_id))
            """)
            conn.execute("""
                create table if not exists publications (
                    publication_id text primary key, run_id text not null, agent_id text not null,
                    kind text not null, task_id text, summary text not null, limitations text not null,
                    detail_path text, files_json text not null, sequence integer not null,
                    target_task_id text, target_agent_id text,
                    resolved_by text, resolution_note text, resolution text, evidence text)
            """)
            conn.execute("""
                create table if not exists events (
                    sequence integer primary key autoincrement, run_id text not null,
                    actor text not null, kind text not null, payload_json text not null,
                    created_ns integer not null)
            """)
            conn.execute("create index if not exists run_events on events(run_id, sequence)")
            conn.execute("""
                create table if not exists receipts (
                    scope text not null, request_id text not null, input_json text not null,
                    result_json text not null, primary key(scope, request_id))
            """)
            self._migrate(conn)
            conn.execute("commit")
        except BaseException:
            if conn.in_transaction:
                conn.execute("rollback")
            raise
        finally:
            conn.close()

    @contextmanager
    def connect(self, *, write: bool = False):
        if not self.db_path.exists():
            raise ValueError("No Gestalt-Work state; use action=open")
        conn = sqlite3.connect(
            self.db_path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
            uri=True,
            timeout=30,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("begin immediate" if write else "begin")
            if write:
                self._migrate(conn)
            yield conn
            if conn.in_transaction:
                conn.execute("commit" if write else "rollback")
        except BaseException:
            if conn.in_transaction:
                conn.execute("rollback")
            raise
        finally:
            conn.close()

    def _table_exists(self, conn: sqlite3.Connection, name: str) -> bool:
        return conn.execute(
            "select 1 from sqlite_master where type='table' and name=?",
            (name,),
        ).fetchone() is not None

    def _table_columns(self, conn: sqlite3.Connection, name: str) -> set[str]:
        return {row[1] for row in conn.execute(f"pragma table_info({name})")}

    def directory(self, run_id: str) -> Path:
        return self.root / "runs" / run_id

    def _normalize_run(self, row) -> dict:
        result = dict(row)
        result.setdefault("mode", "async_collaboration")
        result.setdefault("phase", "exploring")
        result.setdefault("config_json", "{}")
        return result

    def _normalize_worker(self, row) -> dict:
        result = dict(row)
        result.setdefault("generation", 1)
        result.setdefault("retired_reason", None)
        result.setdefault("started_ns", None)
        result.setdefault("ended_ns", None)
        result.setdefault("last_seen_seq", 0)
        result.setdefault("tasks_completed", 0)
        return result

    def _normalize_task_row(self, row) -> dict:
        result = dict(row)
        result.setdefault("claimed_at_ns", None)
        result.setdefault("merge_commit", None)
        return result

    def _normalize_publication(self, row) -> dict:
        result = dict(row)
        result.setdefault("target_task_id", None)
        result.setdefault("target_agent_id", None)
        result.setdefault("resolved_by", None)
        result.setdefault("resolution_note", None)
        result.setdefault("resolution", None)
        result.setdefault("evidence", None)
        return result

    def _run(self, conn, run_id: str) -> dict:
        row = conn.execute("select * from runs where run_id=?", (run_id,)).fetchone()
        if not row or row["project"] != str(self.project):
            raise ValueError("Unknown run_id in this project")
        return self._normalize_run(row)

    def run(self, run_id: str) -> dict:
        with self.connect() as conn:
            return self._run(conn, run_id)

    def _worker(self, conn, run_id: str, agent_id: str) -> dict:
        row = conn.execute(
            "select * from workers where run_id=? and agent_id=?",
            (run_id, agent_id),
        ).fetchone()
        if not row:
            raise ValueError("Unknown agent_id; prepare the worker first")
        return self._normalize_worker(row)

    def worker(self, run_id: str, agent_id: str) -> dict:
        with self.connect() as conn:
            self._run(conn, run_id)
            return self._worker(conn, run_id, agent_id)

    def _task(self, conn, run_id: str, task_id: str) -> dict:
        row = conn.execute(
            "select * from tasks where run_id=? and task_id=?",
            (run_id, task_id),
        ).fetchone()
        if not row:
            raise ValueError("Unknown task_id in this run")
        result = self._normalize_task_row(row)
        result["output_scope"] = json.loads(result["output_scope"])
        result.update(self._readiness(conn, task_id))
        return result

    def _readiness(self, conn, task_id: str) -> dict:
        if not self._table_exists(conn, "task_dependencies"):
            return {"depends_on": [], "missing_inputs": [], "ready": True}
        rows = conn.execute(
            "select t.task_id,t.state,t.owner,t.publication_id from task_dependencies d "
            "join tasks t on t.task_id=d.prerequisite_id where d.task_id=? order by t.created_ns",
            (task_id,),
        ).fetchall()
        missing = [dict(row) for row in rows if row["state"] != "done"]
        return {"depends_on": [row["task_id"] for row in rows], "missing_inputs": missing, "ready": not missing}

    def _set_dependencies(self, conn, run_id: str, task_id: str, dependencies: list[str]) -> None:
        dependencies = list(dict.fromkeys(dependencies))
        task = self._task(conn, run_id, task_id)
        if task["state"] != "queued":
            raise ValueError("Adjust dependencies only while the task is queued")
        for prerequisite in dependencies:
            self._task(conn, run_id, prerequisite)
        graph = {}
        for row in conn.execute(
            "select d.task_id,d.prerequisite_id from task_dependencies d "
            "join tasks t on t.task_id=d.task_id where t.run_id=?",
            (run_id,),
        ):
            graph.setdefault(row[0], []).append(row[1])
        graph[task_id] = dependencies
        pending, seen = list(dependencies), set()
        while pending:
            current = pending.pop()
            if current == task_id:
                raise ValueError("Task dependencies must not contain a cycle")
            if current not in seen:
                seen.add(current)
                pending.extend(graph.get(current, []))
        conn.execute("delete from task_dependencies where task_id=?", (task_id,))
        conn.executemany("insert into task_dependencies values(?,?)", [(task_id, item) for item in dependencies])

    def _event(self, conn, run_id: str, actor: str, kind: str, payload: dict) -> int:
        cursor = conn.execute(
            "insert into events(run_id,actor,kind,payload_json,created_ns) values(?,?,?,?,?)",
            (run_id, actor, kind, canonical(payload), time.time_ns()),
        )
        return cursor.lastrowid

    def _cached(self, conn, scope: str, request_id: str, signature: str):
        row = conn.execute(
            "select input_json,result_json from receipts where scope=? and request_id=?",
            (scope, request_id),
        ).fetchone()
        if row:
            if row["input_json"] != signature:
                raise ValueError("request_id already belongs to another input; use a fresh identity")
            return {**json.loads(row["result_json"]), "idempotent": True}
        return None

    def cached(self, run_id: str, request_id: str, operation: str, payload: dict):
        with self.connect() as conn:
            self._run(conn, run_id)
            return self._cached(conn, run_id, request_id, canonical([operation, payload]))

    def mutate(self, scope: str, request_id: str, operation: str, payload: dict, execute,
               *, active: bool = True) -> dict:
        with self.connect(write=True) as conn:
            signature = canonical([operation, payload])
            result = self._cached(conn, scope, request_id, signature)
            if result is None:
                if scope:
                    run = self._run(conn, scope)
                    if active and run["status"] != "active":
                        raise ValueError("Run is finished; open a new run for new work")
                result = execute(conn)
                conn.execute(
                    "insert into receipts(scope,request_id,input_json,result_json) values(?,?,?,?)",
                    (scope, request_id, signature, canonical(result)),
                )
        # Derived file indexes may be repaired by retry; SQLite is authoritative.
        self.refresh_index(result.get("run_id", scope))
        return result

    def _normalize_hard_config(self, worker_count: int, config: dict | None) -> dict:
        if type(worker_count) is not int or not 2 <= worker_count <= 8:
            raise ValueError("worker_count must be an integer from 2 to 8")
        raw = dict(config or {})
        max_total = raw.get("max_total_workers", min(32, worker_count * 4))
        stagger = raw.get("stagger_seconds", 20)
        quick_retire = raw.get("quick_retire_seconds", 300)
        ws_mode = raw.get("workspace_mode", "files")
        verify_cmd = raw.get("verify_cmd")
        reviewer = raw.get("reviewer_on_landing", False)
        if type(max_total) is not int or not worker_count <= max_total <= 32:
            raise ValueError(f"max_total_workers must be an integer from {worker_count} to 32")
        if type(stagger) is not int or not 0 <= stagger <= 120:
            raise ValueError("stagger_seconds must be an integer from 0 to 120")
        if type(quick_retire) is not int or not 0 <= quick_retire <= 1800:
            raise ValueError("quick_retire_seconds must be an integer from 0 to 1800")
        if ws_mode not in {"git", "files"}:
            raise ValueError("workspace_mode must be git or files")
        if verify_cmd is not None:
            if not isinstance(verify_cmd, str) or len(verify_cmd) > 500:
                raise ValueError("verify_cmd must be text of at most 500 characters")
            verify_cmd = verify_cmd.strip() or None
        if type(reviewer) is not bool:
            raise ValueError("reviewer_on_landing must be a boolean")
        return {
            "worker_count": worker_count,
            "max_total_workers": max_total,
            "stagger_seconds": stagger,
            "quick_retire_seconds": quick_retire,
            "workspace_mode": ws_mode,
            "verify_cmd": verify_cmd,
            "reviewer_on_landing": reviewer,
        }

    def open(
        self,
        request_id: str,
        goal: str,
        worker_count: int,
        mode: str = "async_collaboration",
        config: dict | None = None,
        *,
        on_create=None,
    ) -> dict:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be nonempty text")
        if mode not in VALID_MODES:
            raise ValueError("Gestalt-Work supports mode=async_collaboration or mode=hard")
        if mode == "async_collaboration":
            if type(worker_count) is not int or worker_count not in {2, 4}:
                raise ValueError("worker_count must be 2 or 4")
            input_config = dict(config or {})
            sig_payload = {"project": str(self.project), "goal": goal, "worker_count": worker_count}
        else:
            input_config = self._normalize_hard_config(worker_count, config)
            sig_payload = {
                "project": str(self.project),
                "goal": goal,
                "worker_count": worker_count,
                "mode": mode,
                "config": input_config,
            }

        self.initialize()

        def execute(conn):
            run_id = identity("run")
            stored_config = dict(input_config)
            extra = {}
            if on_create is not None:
                created = on_create(run_id)
                if created:
                    stored_config.update(created)
                    extra.update(created)
            conn.execute(
                "insert into runs(run_id,project,goal,worker_count,status,final_path,reason,"
                "created_ns,mode,phase,config_json) values(?,?,?,?,?,NULL,NULL,?,?,?,?)",
                (
                    run_id,
                    str(self.project),
                    goal,
                    worker_count,
                    "active",
                    time.time_ns(),
                    mode,
                    "exploring",
                    canonical(stored_config),
                ),
            )
            self._event(conn, run_id, "parent", "run_opened", {"worker_count": worker_count, "mode": mode})
            if mode == "hard":
                return {
                    "run_id": run_id,
                    "worker_count": worker_count,
                    "mode": mode,
                    "phase": "exploring",
                    "config": stored_config,
                    **extra,
                }
            return {"run_id": run_id, "worker_count": worker_count}

        return self.mutate("", request_id, "open", sig_payload, execute)

    def prepare(self, run_id: str, request_id: str, agent_id: str, followup_of: str | None = None,
                *, definition: dict | None = None) -> dict:
        def execute(conn):
            run = self._run(conn, run_id)
            existing = conn.execute(
                "select 1 from workers where run_id=? and agent_id=?",
                (run_id, agent_id),
            ).fetchone()
            if existing:
                raise ValueError("agent_id is already prepared; retry its original request_id")
            workers = [self._normalize_worker(row) for row in conn.execute(
                "select * from workers where run_id=?", (run_id,)
            ).fetchall()]
            mode = run.get("mode", "async_collaboration")
            occupied = {worker["ordinal"] for worker in workers if worker["status"] not in TERMINAL_WORKERS}
            previous = None
            if followup_of:
                previous = self._worker(conn, run_id, followup_of)
                if previous["status"] not in TERMINAL_WORKERS - {"not_started"}:
                    raise ValueError("Observe the previous worker's terminal outcome before follow-up")
            if mode == "hard":
                config = json.loads(run.get("config_json") or "{}")
                max_total = config.get("max_total_workers", min(32, run["worker_count"] * 4))
                if len(workers) >= max_total:
                    raise ValueError("Configured max_total_workers budget is exhausted")
                if len(occupied) >= run["worker_count"]:
                    raise ValueError("All configured worker slots are occupied")
                if previous is not None:
                    if previous["ordinal"] not in occupied:
                        ordinal = previous["ordinal"]
                    else:
                        ordinal = next(slot for slot in range(1, run["worker_count"] + 1) if slot not in occupied)
                    generation = (previous.get("generation") or 1) + 1
                else:
                    used_ever = {worker["ordinal"] for worker in workers}
                    unused = [slot for slot in range(1, run["worker_count"] + 1) if slot not in used_ever]
                    if unused:
                        ordinal = unused[0]
                    else:
                        ordinal = next(slot for slot in range(1, run["worker_count"] + 1) if slot not in occupied)
                    generation = max(((w["generation"] or 1) for w in workers if w["ordinal"] == ordinal), default=0) + 1
            else:
                if not followup_of and len(workers) >= run["worker_count"]:
                    raise ValueError("Configured worker_count is already prepared")
                if len(occupied) >= run["worker_count"]:
                    raise ValueError("All configured worker slots are occupied")
                ordinal = next(slot for slot in range(1, run["worker_count"] + 1) if slot not in occupied)
                generation = (previous.get("generation") or 1) + 1 if previous is not None else 1

            directory = self.directory(run_id) / "workers" / agent_id
            scratch = self.project / ".work/gestalt-work" / run_id / agent_id
            worker = {
                "run_id": run_id,
                "agent_id": agent_id,
                "ordinal": ordinal,
                "status": "prepared",
                "host_agent_id": None,
                "file_path": str(directory / "result.md"),
                "receipt_path": str(directory / "receipt.json"),
                "workspace": str(scratch / "workspace"),
                "scratch": str(scratch / "notes"),
                "collected_publication": None,
                "generation": generation,
                "retired_reason": None,
                "started_ns": None,
                "ended_ns": None,
                "last_seen_seq": 0,
                "tasks_completed": 0,
            }
            conn.execute(
                "insert into workers(run_id,agent_id,ordinal,status,host_agent_id,file_path,"
                "receipt_path,workspace,scratch,collected_publication,generation,retired_reason,"
                "started_ns,ended_ns,last_seen_seq,tasks_completed) "
                "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    worker["run_id"],
                    worker["agent_id"],
                    worker["ordinal"],
                    worker["status"],
                    worker["host_agent_id"],
                    worker["file_path"],
                    worker["receipt_path"],
                    worker["workspace"],
                    worker["scratch"],
                    worker["collected_publication"],
                    worker["generation"],
                    worker["retired_reason"],
                    worker["started_ns"],
                    worker["ended_ns"],
                    worker["last_seen_seq"],
                    worker["tasks_completed"],
                ),
            )
            ev = {"agent_id": agent_id, "ordinal": ordinal, "generation": generation}
            if followup_of:
                ev["followup_of"] = followup_of
            self._event(conn, run_id, "parent", "worker_prepared", ev)
            return worker

        payload = {"agent_id": agent_id}
        if followup_of:
            payload["followup_of"] = followup_of
        if definition:
            payload["definition"] = definition
        result = self.mutate(run_id, request_id, "prepare", payload, execute)
        for path in (result["workspace"], result["scratch"], str(Path(result["file_path"]).parent)):
            Path(path).mkdir(parents=True, exist_ok=True)
        receipt = {
            "version": 1,
            "workflow": "gestalt_work",
            "project": str(self.project),
            "run_id": run_id,
            "agent_id": agent_id,
            "file_path": result["file_path"],
        }
        write_json(Path(result["receipt_path"]), receipt)
        return result

    def record(self, run_id: str, request_id: str, agent_id: str, status: str,
               host_agent_id: str | None) -> dict:
        def execute(conn):
            worker = self._worker(conn, run_id, agent_id)
            target = "running" if status == "started" else status
            if target == "running":
                if worker["status"] not in {"prepared", "running"}:
                    raise ValueError("Ended worker cannot be restarted in this run")
                if worker["host_agent_id"] not in {None, host_agent_id}:
                    raise ValueError("Worker is bound to another native host agent")
            elif target == "not_started":
                if worker["status"] not in {"prepared", "not_started"}:
                    raise ValueError("not_started is only for a launch that never created an agent")
            elif worker["status"] not in {"running", target}:
                raise ValueError("Record a successful native start before its terminal outcome")
            now_ns = time.time_ns()
            started_stamp = now_ns if target == "running" else None
            ended_stamp = now_ns if target in TERMINAL_WORKERS else None
            conn.execute(
                "update workers set status=?, host_agent_id=coalesce(?,host_agent_id), "
                "started_ns=coalesce(started_ns,?), ended_ns=coalesce(ended_ns,?) "
                "where run_id=? and agent_id=?",
                (target, host_agent_id, started_stamp, ended_stamp, run_id, agent_id),
            )
            sequence = self._event(
                conn,
                run_id,
                "parent",
                "worker_state",
                {"agent_id": agent_id, "status": target},
            )
            return {"agent_id": agent_id, "status": target, "sequence": sequence}

        return self.mutate(
            run_id,
            request_id,
            "record",
            {"agent_id": agent_id, "status": status, "host_agent_id": host_agent_id},
            execute,
        )

    def _create(self, conn, run_id: str, actor: str, payload: dict) -> dict:
        key = " ".join(payload["title"].casefold().split())
        row = conn.execute("select task_id from tasks where run_id=? and title_key=?", (run_id, key)).fetchone()
        if row:
            task = self._task(conn, run_id, row[0])
            if (task["description"], task["output_scope"], set(task["depends_on"])) != (
                    payload.get("description", ""), payload.get("output_scope", []), set(payload.get("depends_on", []))):
                raise ValueError("Existing title has another task definition; choose a distinct title")
            return task
        task_id = identity("task")
        conn.execute(
            "insert into tasks(task_id,run_id,title,title_key,description,output_scope,"
            "state,owner,claim_version,publication_id,created_ns,claimed_at_ns,merge_commit) "
            "values(?,?,?,?,?,?,?,NULL,0,NULL,?,NULL,NULL)",
            (
                task_id,
                run_id,
                payload["title"],
                key,
                payload.get("description", ""),
                canonical(payload.get("output_scope", [])),
                "queued",
                time.time_ns(),
            ),
        )
        self._set_dependencies(conn, run_id, task_id, payload.get("depends_on", []))
        self._event(conn, run_id, actor, "task_created", {"task_id": task_id, "title": payload["title"]})
        return self._task(conn, run_id, task_id)

    def _release_abandoned_in_tx(self, conn, run_id: str, payload: dict) -> dict:
        owner_agent_id = payload.get("owner_agent_id")
        task_id = payload.get("task_id")
        targets = []
        if owner_agent_id is not None:
            owner = self._worker(conn, run_id, owner_agent_id)
            if owner["status"] not in TERMINAL_WORKERS:
                raise ValueError("Parent cannot release a worker that may still be executing")
            if task_id is not None:
                task = self._task(conn, run_id, task_id)
                if task["state"] == "claimed" and task["owner"] == owner_agent_id:
                    targets = [task]
            else:
                rows = conn.execute(
                    "select task_id from tasks where run_id=? and owner=? and state='claimed' order by created_ns",
                    (run_id, owner_agent_id),
                ).fetchall()
                targets = [self._task(conn, run_id, row[0]) for row in rows]
        elif task_id is not None:
            task = self._task(conn, run_id, task_id)
            if task["state"] == "claimed":
                owner = self._worker(conn, run_id, task["owner"])
                if owner["status"] not in TERMINAL_WORKERS:
                    raise ValueError("Parent cannot release a worker that may still be executing")
                targets = [task]
        else:
            placeholders = ",".join("?" for _ in TERMINAL_WORKERS)
            rows = conn.execute(
                f"select t.task_id from tasks t join workers w "
                f"on w.run_id=t.run_id and w.agent_id=t.owner "
                f"where t.run_id=? and t.state='claimed' and w.status in ({placeholders}) "
                f"order by t.created_ns",
                (run_id, *sorted(TERMINAL_WORKERS)),
            ).fetchall()
            targets = [self._task(conn, run_id, row[0]) for row in rows]

        released_ids = []
        released_tasks = []
        last_sequence = None
        for task in targets:
            old_owner = task["owner"]
            conn.execute(
                "update tasks set state='queued', owner=NULL, claimed_at_ns=NULL, "
                "claim_version=claim_version+1 where task_id=?",
                (task["task_id"],),
            )
            updated = self._task(conn, run_id, task["task_id"])
            last_sequence = self._event(
                conn,
                run_id,
                "parent",
                "task_release",
                {
                    "task_id": updated["task_id"],
                    "state": updated["state"],
                    "owner": updated["owner"],
                    "claim_version": updated["claim_version"],
                    "abandoned_by": old_owner,
                },
            )
            released_ids.append(updated["task_id"])
            released_tasks.append(updated)
        return {"released_task_ids": released_ids, "tasks": released_tasks, "sequence": last_sequence}

    def task_action(self, run_id: str, request_id: str, payload: dict) -> dict:
        operation, actor = payload["op"], payload.get("agent_id", "parent")

        def execute(conn):
            if operation == "release_abandoned" or (
                operation == "release" and actor == "parent" and "owner_agent_id" in payload and "task_id" not in payload
            ):
                if actor != "parent":
                    raise ValueError("release_abandoned is restricted to parent")
                return self._release_abandoned_in_tx(conn, run_id, payload)
            if actor != "parent":
                worker = self._worker(conn, run_id, actor)
                if operation in {"claim", "reserve", "batch"} and worker["status"] in TERMINAL_WORKERS:
                    raise ValueError("Ended worker cannot claim or create batch work")
            if operation == "batch":
                tasks = [
                    self._create(
                        conn,
                        run_id,
                        actor,
                        {key: item[key] for key in ("title", "description", "output_scope") if key in item},
                    )
                    for item in payload["items"]
                ]
                mapping = {item["id"]: task["task_id"] for item, task in zip(payload["items"], tasks)}
                if len(set(mapping.values())) != len(tasks):
                    raise ValueError("Batch items require distinct task titles")
                for item, task in zip(payload["items"], tasks):
                    dependencies = [mapping.get(name, name) for name in item.get("depends_on", [])]
                    self._set_dependencies(conn, run_id, task["task_id"], dependencies)
                self._event(conn, run_id, actor, "task_batch", {"task_ids": list(mapping.values())})
                return {"task_ids": mapping, "tasks": [self._task(conn, run_id, tid) for tid in mapping.values()]}
            if operation in {"create", "reserve"}:
                task = self._create(conn, run_id, actor, payload)
                if operation == "create" or task["state"] == "done":
                    return {"task": task}
            else:
                task = self._task(conn, run_id, payload["task_id"])
            if operation == "dependencies":
                if actor != "parent":
                    raise ValueError("Only the parent adjusts existing dependencies")
                self._set_dependencies(conn, run_id, task["task_id"], payload["depends_on"])
            if operation in {"claim", "reserve"}:
                if actor == "parent":
                    raise ValueError("Claims belong to a prepared execution worker")
                if task["state"] == "claimed" and task["owner"] == actor:
                    return {"task": task}
                if task["state"] != "queued":
                    raise ValueError("Task is already claimed or done; read current status")
                if not task["ready"]:
                    raise ValueError("Declared prerequisite inputs are not complete; choose another ready task")
                if conn.execute(
                    "select 1 from tasks where run_id=? and owner=? and state='claimed'",
                    (run_id, actor),
                ).fetchone():
                    raise ValueError("Finish or release your current claim before taking another")
                conn.execute(
                    "update tasks set state='claimed', owner=?, claimed_at_ns=?, "
                    "claim_version=claim_version+1 where task_id=?",
                    (actor, time.time_ns(), task["task_id"]),
                )
            elif operation == "release":
                if task["state"] != "claimed" or payload["claim_version"] != task["claim_version"]:
                    raise ValueError("Stale claim_version or task is no longer claimed")
                if actor == "parent":
                    owner = self._worker(conn, run_id, task["owner"])
                    if owner["status"] not in TERMINAL_WORKERS:
                        raise ValueError("Parent cannot release a worker that may still be executing")
                elif task["owner"] != actor:
                    raise ValueError("Only the owner can release this claim")
                conn.execute(
                    "update tasks set state='queued', owner=NULL, claimed_at_ns=NULL, "
                    "claim_version=claim_version+1 where task_id=?",
                    (task["task_id"],),
                )
            result = self._task(conn, run_id, task["task_id"])
            sequence = self._event(
                conn,
                run_id,
                actor,
                "task_" + operation,
                {
                    "task_id": result["task_id"],
                    "state": result["state"],
                    "owner": result["owner"],
                    "claim_version": result["claim_version"],
                },
            )
            return {"task": result, "sequence": sequence}

        return self.mutate(run_id, request_id, "update", payload, execute)

    def _file(self, name: str) -> Path:
        path = Path(name).expanduser()
        path = (self.project / path).resolve() if not path.is_absolute() else path.resolve()
        if not (path.is_relative_to(self.project) or path.is_relative_to(self.root)) or not path.is_file():
            raise ValueError("Artifact must be an existing project or Delphi-state file")
        return path

    def _freeze(self, run_id: str, publication_id: str, payload: dict) -> dict:
        worker = self.worker(run_id, payload["agent_id"])
        workspace = Path(worker["workspace"])
        directory = self.directory(run_id) / "publications" / publication_id
        directory.mkdir(parents=True)
        files = []
        try:
            names = set()
            for name in payload.get("paths", []):
                source = self._file(name)
                if source.is_relative_to(workspace):
                    relative = source.relative_to(workspace)
                elif source == Path(worker["file_path"]):
                    relative = Path("result.md")
                elif source.is_relative_to(self.project):
                    relative = source.relative_to(self.project)
                else:
                    relative = source.relative_to(self.root)
                if str(relative) in names:
                    raise ValueError("Selected files have duplicate publication paths; choose a distinct layout")
                names.add(str(relative))
                destination = directory / "files" / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                files.append({
                    "source_path": str(source),
                    "snapshot_path": str(destination),
                    "name": str(relative),
                    "size_bytes": destination.stat().st_size,
                })
            detail_path = None
            if payload.get("details"):
                detail_path = str(directory / "details.md")
                Path(detail_path).write_text(payload["details"], encoding="utf-8")
            return {"directory": directory, "files": files, "detail_path": detail_path}
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def publication(self, run_id: str, publication_id: str) -> dict:
        with self.connect() as conn:
            self._run(conn, run_id)
            row = conn.execute(
                "select * from publications where run_id=? and publication_id=?",
                (run_id, publication_id),
            ).fetchone()
            if not row:
                raise ValueError("Unknown publication_id in this run")
            result = self._normalize_publication(row)
            result["files"] = json.loads(result.pop("files_json"))
            return result

    def _registered(self, publication_id: str) -> bool:
        try:
            with self.connect() as conn:
                return conn.execute(
                    "select 1 from publications where publication_id=?",
                    (publication_id,),
                ).fetchone() is not None
        except sqlite3.Error:
            # Preserve a possibly committed snapshot if the database is unavailable.
            return True

    def _insert_publication(self, conn, run_id: str, publication_id: str, payload: dict, frozen: dict) -> dict:
        kind = payload.get("kind") or ("DONE" if payload.get("op") == "done" else "")
        event_payload = {
            "publication_id": publication_id,
            "kind": kind,
            "task_id": payload.get("task_id"),
            "summary": payload["summary"][:300],
        }
        if payload.get("target_task_id"):
            event_payload["target_task_id"] = payload["target_task_id"]
        if payload.get("target_agent_id"):
            event_payload["target_agent_id"] = payload["target_agent_id"]
        sequence = self._event(conn, run_id, payload["agent_id"], "publication", event_payload)
        conn.execute(
            "insert into publications(publication_id,run_id,agent_id,kind,task_id,summary,"
            "limitations,detail_path,files_json,sequence,target_task_id,target_agent_id,"
            "resolved_by,resolution_note,resolution,evidence) "
            "values(?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,?)",
            (
                publication_id,
                run_id,
                payload["agent_id"],
                kind,
                payload.get("task_id"),
                payload["summary"],
                payload.get("limitations", ""),
                frozen["detail_path"],
                canonical(frozen["files"]),
                sequence,
                payload.get("target_task_id"),
                payload.get("target_agent_id"),
                payload.get("evidence"),
            ),
        )
        return {
            "publication_id": publication_id,
            "sequence": sequence,
            "files": frozen["files"],
            "detail_path": frozen["detail_path"],
        }

    def publish(self, run_id: str, request_id: str, payload: dict) -> dict:
        cached = self.cached(run_id, request_id, "update", payload)
        if cached:
            self.refresh_index(run_id)
            return cached
        kind = payload.get("kind") or ("DONE" if payload.get("op") == "done" else "")
        run = self.run(run_id)
        verify_publication(
            kind,
            payload["summary"],
            evidence=payload.get("evidence"),
            mode=run.get("mode", "async_collaboration"),
            op=payload["op"],
        )
        publication_id = identity("publication")
        frozen = self._freeze(run_id, publication_id, payload)
        try:
            def execute(conn):
                current_run = self._run(conn, run_id)
                verify_publication(
                    kind,
                    payload["summary"],
                    evidence=payload.get("evidence"),
                    mode=current_run.get("mode", "async_collaboration"),
                    op=payload["op"],
                )
                self._worker(conn, run_id, payload["agent_id"])
                task = self._task(conn, run_id, payload["task_id"]) if payload.get("task_id") else None
                target_task = (
                    self._task(conn, run_id, payload["target_task_id"])
                    if payload.get("target_task_id")
                    else None
                )
                if payload.get("target_agent_id"):
                    self._worker(conn, run_id, payload["target_agent_id"])
                if kind == "SUGGESTION":
                    if (
                        target_task is not None
                        and target_task["state"] == "claimed"
                        and target_task["owner"] == payload["agent_id"]
                    ):
                        raise ValueError("Cannot post a SUGGESTION targeting your own currently claimed task")
                    if (
                        task is not None
                        and task["state"] == "claimed"
                        and task["owner"] == payload["agent_id"]
                    ):
                        raise ValueError("Cannot post a SUGGESTION targeting your own currently claimed task")
                    if payload.get("target_agent_id") == payload["agent_id"]:
                        raise ValueError("Cannot post a SUGGESTION targeting yourself")
                if payload["op"] == "done":
                    if (task["state"], task["owner"], task["claim_version"]) != (
                        "claimed",
                        payload["agent_id"],
                        payload["claim_version"],
                    ):
                        raise ValueError("Stale claim or another owner; completion was not saved")
                result = self._insert_publication(conn, run_id, publication_id, payload, frozen)
                if payload["op"] == "done":
                    conn.execute(
                        "update tasks set state='done', publication_id=?, "
                        "merge_commit=coalesce(?, merge_commit) where task_id=?",
                        (publication_id, payload.get("merge_commit"), task["task_id"]),
                    )
                    conn.execute(
                        "update workers set tasks_completed = tasks_completed + 1 "
                        "where run_id=? and agent_id=?",
                        (run_id, payload["agent_id"]),
                    )
                    result["task"] = self._task(conn, run_id, task["task_id"])
                return result

            return self.mutate(run_id, request_id, "update", payload, execute)
        finally:
            if not self._registered(publication_id):
                shutil.rmtree(frozen["directory"], ignore_errors=True)

    def resolve_suggestion(self, run_id: str, request_id: str, payload: dict) -> dict:
        def execute(conn):
            worker = self._worker(conn, run_id, payload["agent_id"])
            if worker["status"] in TERMINAL_WORKERS:
                raise ValueError("Ended worker cannot resolve suggestions")
            row = conn.execute(
                "select * from publications where run_id=? and publication_id=?",
                (run_id, payload["publication_id"]),
            ).fetchone()
            if not row:
                raise ValueError("Unknown publication_id in this run")
            pub = self._normalize_publication(row)
            if pub["kind"] != "SUGGESTION":
                raise ValueError("Target publication is not a SUGGESTION")
            if pub["resolved_by"] is not None:
                raise ValueError("Suggestion is already resolved")
            conn.execute(
                "update publications set resolved_by=?, resolution_note=?, resolution=? "
                "where publication_id=?",
                (payload["agent_id"], payload["note"], payload["resolution"], payload["publication_id"]),
            )
            sequence = self._event(
                conn,
                run_id,
                payload["agent_id"],
                "suggestion_resolved",
                {
                    "publication_id": payload["publication_id"],
                    "resolution": payload["resolution"],
                    "note": payload["note"][:300],
                },
            )
            return {
                "publication_id": payload["publication_id"],
                "resolution": payload["resolution"],
                "resolved_by": payload["agent_id"],
                "resolution_note": payload["note"],
                "sequence": sequence,
            }

        return self.mutate(run_id, request_id, "update", payload, execute)

    def retire(self, run_id: str, request_id: str, payload: dict) -> dict:
        def execute(conn):
            self._worker(conn, run_id, payload["agent_id"])
            claimed = conn.execute(
                "select task_id from tasks where run_id=? and owner=? and state='claimed'",
                (run_id, payload["agent_id"]),
            ).fetchall()
            if claimed:
                ids = ", ".join(row[0] for row in claimed)
                raise ValueError(f"Cannot retire while holding claimed tasks ({ids}); finish or release first")
            conn.execute(
                "update workers set retired_reason=? where run_id=? and agent_id=?",
                (payload["outcome"], run_id, payload["agent_id"]),
            )
            sequence = self._event(
                conn,
                run_id,
                payload["agent_id"],
                "worker_retired",
                {
                    "agent_id": payload["agent_id"],
                    "outcome": payload["outcome"],
                    "summary": payload["summary"][:300],
                },
            )
            return {
                "agent_id": payload["agent_id"],
                "outcome": payload["outcome"],
                "retired_reason": payload["outcome"],
                "summary": payload["summary"],
                "sequence": sequence,
            }

        return self.mutate(run_id, request_id, "update", payload, execute)

    def directive(self, run_id: str, request_id: str, payload: dict) -> dict:
        def execute(conn):
            if payload.get("agent_id", "parent") != "parent":
                raise ValueError("directive is restricted to parent")
            if "directive_id" not in payload:
                directive_id = identity("dir")
                priority = payload.get("priority", "normal")
                status = payload.get("status", "active")
                body = payload["body"]
                created_ns = time.time_ns()
                sequence = self._event(
                    conn,
                    run_id,
                    "parent",
                    "directive_created",
                    {
                        "directive_id": directive_id,
                        "priority": priority,
                        "status": status,
                        "body": body[:300],
                    },
                )
                conn.execute(
                    "insert into directives(directive_id,run_id,sequence,author,priority,body,status,created_ns) "
                    "values(?,?,?,?,?,?,?,?)",
                    (directive_id, run_id, sequence, "parent", priority, body, status, created_ns),
                )
                item = {
                    "directive_id": directive_id,
                    "run_id": run_id,
                    "sequence": sequence,
                    "author": "parent",
                    "priority": priority,
                    "body": body,
                    "status": status,
                    "created_ns": created_ns,
                }
                return {"directive": item, "sequence": sequence}

            row = conn.execute(
                "select * from directives where run_id=? and directive_id=?",
                (run_id, payload["directive_id"]),
            ).fetchone()
            if not row:
                raise ValueError("Unknown directive_id in this run")
            new_status = payload.get("status", row["status"])
            new_priority = payload.get("priority", row["priority"])
            new_body = payload.get("body", row["body"])
            sequence = self._event(
                conn,
                run_id,
                "parent",
                "directive_updated",
                {
                    "directive_id": row["directive_id"],
                    "priority": new_priority,
                    "status": new_status,
                    "body": new_body[:300],
                },
            )
            conn.execute(
                "update directives set status=?, priority=?, body=?, sequence=? where directive_id=?",
                (new_status, new_priority, new_body, sequence, row["directive_id"]),
            )
            updated = dict(conn.execute(
                "select * from directives where directive_id=?",
                (row["directive_id"],),
            ).fetchone())
            return {"directive": updated, "sequence": sequence}

        return self.mutate(run_id, request_id, "update", payload, execute)

    def set_phase(self, run_id: str, request_id: str, payload: dict) -> dict:
        def execute(conn):
            if payload.get("agent_id", "parent") != "parent":
                raise ValueError("set_phase is restricted to parent")
            phase = payload["phase"]
            if phase not in VALID_PHASES:
                raise ValueError("phase must be exploring, landing, paused or stopping")
            run = self._run(conn, run_id)
            previous = run.get("phase", "exploring")
            reason = payload.get("reason", "")
            conn.execute("update runs set phase=? where run_id=?", (phase, run_id))
            sequence = self._event(
                conn,
                run_id,
                "parent",
                "phase_changed",
                {"previous_phase": previous, "phase": phase, "reason": reason[:300]},
            )
            return {"phase": phase, "previous_phase": previous, "reason": reason, "sequence": sequence}

        return self.mutate(run_id, request_id, "update", payload, execute)

    def apply(self, run_id: str, request_id: str, payload: dict) -> dict:
        cached = self.cached(run_id, request_id, "update", payload)
        if cached:
            return cached
        worker = self.worker(run_id, payload["agent_id"])
        publication = self.publication(run_id, payload["publication_id"])
        selected = payload.get("paths", [item["name"] for item in publication["files"]])
        files = [item for item in publication["files"] if item["name"] in selected]
        if len(files) != len(selected):
            raise ValueError("Choose file names returned by publication expansion")
        directory = Path(worker["workspace"]) / "imports" / identity("import")
        directory.mkdir(parents=True)
        committed = False
        try:
            imported = []
            for item in files:
                target = directory / item["name"]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(item["snapshot_path"], target)
                imported.append(str(target))

            def execute(conn):
                sequence = self._event(
                    conn,
                    run_id,
                    payload["agent_id"],
                    "files_imported",
                    {"publication_id": payload["publication_id"]},
                )
                return {"import_path": str(directory), "file_paths": imported, "sequence": sequence}

            result = self.mutate(run_id, request_id, "update", payload, execute)
            committed = result["import_path"] == str(directory)
            return result
        finally:
            if not committed:
                # A derived-index failure after commit must not remove delivered files.
                cached = self.cached(run_id, request_id, "update", payload)
                if not cached or cached["import_path"] != str(directory):
                    shutil.rmtree(directory, ignore_errors=True)

    def collect(self, run_id: str, request_id: str, agent_id: str) -> dict:
        payload = {"agent_id": agent_id}
        cached = self.cached(run_id, request_id, "collect", payload)
        if cached:
            self.refresh_index(run_id)
            return cached
        worker = self.worker(run_id, agent_id)
        if worker["status"] not in TERMINAL_WORKERS - {"not_started"}:
            raise ValueError("Collect only after an observed native terminal outcome")
        if worker["collected_publication"]:
            return {**self.publication(run_id, worker["collected_publication"]), "idempotent": True}
        report = self._file(worker["file_path"])
        if not report.read_text(encoding="utf-8").strip():
            raise ValueError("Complete contribution file is empty")
        publication_id = identity("publication")
        contribution = {
            "agent_id": agent_id,
            "kind": "DONE",
            "summary": "Complete worker contribution",
            "paths": [str(report)],
        }
        frozen = self._freeze(run_id, publication_id, contribution)
        try:
            def execute(conn):
                current = self._worker(conn, run_id, agent_id)
                if current["collected_publication"]:
                    row = conn.execute(
                        "select * from publications where publication_id=?",
                        (current["collected_publication"],),
                    ).fetchone()
                    return {
                        "publication_id": row["publication_id"],
                        "sequence": row["sequence"],
                        "files": json.loads(row["files_json"]),
                        "idempotent": True,
                    }
                result = self._insert_publication(conn, run_id, publication_id, contribution, frozen)
                conn.execute(
                    "update workers set collected_publication=? where run_id=? and agent_id=?",
                    (publication_id, run_id, agent_id),
                )
                return result

            return self.mutate(run_id, request_id, "collect", payload, execute, active=False)
        finally:
            if not self._registered(publication_id):
                shutil.rmtree(frozen["directory"], ignore_errors=True)

    def reserve_collection(self, run_id: str, request_id: str, paths: list[str]) -> dict:
        return self.mutate(
            run_id,
            request_id,
            "collect_batch",
            {"receipt_paths": paths},
            lambda conn: {"receipt_paths": paths},
            active=False,
        )

    def finish(self, run_id: str, request_id: str, file_path: str, status: str, reason: str) -> dict:
        payload = {"file_path": file_path, "status": status, "reason": reason}
        cached = self.cached(run_id, request_id, "finish", payload)
        if cached:
            self.refresh_index(run_id)
            return cached
        source = self._file(file_path)
        if not source.read_text(encoding="utf-8").strip():
            raise ValueError("Final report must be a nonempty UTF-8 file")
        directory = self.directory(run_id) / "deliveries" / identity("final")
        directory.mkdir(parents=True)
        final_path = directory / "result.md"
        committed = False
        try:
            shutil.copyfile(source, final_path)

            def execute(conn):
                unresolved = conn.execute(
                    "select agent_id from workers where run_id=? and status in ('prepared','running')",
                    (run_id,),
                ).fetchall()
                if unresolved:
                    raise ValueError(
                        "Confirm native terminal outcomes or not_started for every prepared worker before finish"
                    )
                conn.execute(
                    "update runs set status=?,final_path=?,reason=? where run_id=?",
                    (status, str(final_path), reason, run_id),
                )
                self._event(
                    conn,
                    run_id,
                    "parent",
                    "run_finished",
                    {"status": status, "final_path": str(final_path)},
                )
                return {"run_id": run_id, "status": status, "file_path": str(final_path)}

            result = self.mutate(run_id, request_id, "finish", payload, execute)
            committed = result["file_path"] == str(final_path)
            return result
        finally:
            if not committed and self.run(run_id)["final_path"] != str(final_path):
                shutil.rmtree(directory, ignore_errors=True)

    def _active_directives(self, conn, run_id: str) -> list[dict]:
        if not self._table_exists(conn, "directives"):
            return []
        rows = conn.execute(
            "select directive_id, priority, body, sequence from directives "
            "where run_id=? and status='active' "
            "order by case when priority='urgent' then 0 else 1 end, sequence asc",
            (run_id,),
        ).fetchall()
        return [
            {
                "directive_id": row["directive_id"],
                "priority": row["priority"],
                "body": row["body"],
                "sequence": row["sequence"],
            }
            for row in rows
        ]

    def _open_suggestions(self, conn, run_id: str) -> list[dict]:
        pub_cols = self._table_columns(conn, "publications")
        where_resolved = " and resolved_by is null" if "resolved_by" in pub_cols else ""
        rows = conn.execute(
            f"select * from publications where run_id=? and kind='SUGGESTION'{where_resolved} "
            "order by sequence asc",
            (run_id,),
        ).fetchall()
        items = []
        for row in rows:
            pub = self._normalize_publication(row)
            items.append({
                "publication_id": pub["publication_id"],
                "agent_id": pub["agent_id"],
                "from": pub["agent_id"],
                "task_id": pub["task_id"],
                "target_task_id": pub["target_task_id"],
                "target_agent_id": pub["target_agent_id"],
                "summary": pub["summary"][:300],
                "evidence": (pub["evidence"] or "")[:300],
                "sequence": pub["sequence"],
            })
        return items

    def _ready_task_ids(self, conn, run_id: str, limit: int = 50) -> list[str]:
        rows = conn.execute(
            "select task_id from tasks where run_id=? and state='queued' order by created_ns limit ?",
            (run_id, limit),
        ).fetchall()
        return [row[0] for row in rows if self._readiness(conn, row[0])["ready"]]

    def _build_alerts(self, conn, run_id: str, agent_id: str) -> dict:
        run = self._run(conn, run_id)
        worker = self._worker(conn, run_id, agent_id)
        prev_seq = worker.get("last_seen_seq") or 0
        last_seq = conn.execute(
            "select coalesce(max(sequence),0) from events where run_id=?",
            (run_id,),
        ).fetchone()[0]
        directives = [
            {"directive_id": item["directive_id"], "priority": item["priority"], "body": item["body"]}
            for item in self._active_directives(conn, run_id)
        ]
        fail_rows = conn.execute(
            "select publication_id, agent_id, task_id, summary from publications "
            "where run_id=? and kind='FAIL' and agent_id!=? and sequence>? "
            "order by sequence asc limit 20",
            (run_id, agent_id, prev_seq),
        ).fetchall()
        new_peer_failures = [
            {
                "publication_id": row["publication_id"],
                "agent_id": row["agent_id"],
                "task_id": row["task_id"],
                "summary": row["summary"][:300],
            }
            for row in fail_rows
        ]
        open_suggestions = self._open_suggestions(conn, run_id)
        owned_task_ids = {
            row[0]
            for row in conn.execute(
                "select task_id from tasks where run_id=? and owner=?",
                (run_id, agent_id),
            ).fetchall()
        }
        suggestions_for_me = [
            {
                "publication_id": item["publication_id"],
                "from": item["from"],
                "target_task_id": item["target_task_id"],
                "summary": item["summary"][:300],
            }
            for item in open_suggestions
            if item["agent_id"] != agent_id
            and (
                item["target_agent_id"] == agent_id
                or (item["target_task_id"] is not None and item["target_task_id"] in owned_task_ids)
            )
        ]
        ready_task_ids = self._ready_task_ids(conn, run_id)
        if last_seq > prev_seq:
            conn.execute(
                "update workers set last_seen_seq = max(last_seen_seq, ?) where run_id=? and agent_id=?",
                (last_seq, run_id, agent_id),
            )
        return {
            "phase": run.get("phase", "exploring"),
            "active_directives": directives,
            "new_peer_failures": new_peer_failures,
            "suggestions_for_me": suggestions_for_me,
            "ready_task_ids": ready_task_ids,
            "open_suggestion_count": len(open_suggestions),
        }

    def alerts(self, run_id: str, agent_id: str) -> dict:
        with self.connect(write=True) as conn:
            return self._build_alerts(conn, run_id, agent_id)

    def _stale_claims(self, conn, run_id: str) -> list[dict]:
        now_ns = time.time_ns()
        claimed_rows = conn.execute(
            "select * from tasks where run_id=? and state='claimed' order by created_ns",
            (run_id,),
        ).fetchall()
        stale = []
        for row in claimed_rows:
            task = self._normalize_task_row(row)
            base_ns = task["claimed_at_ns"] or task["created_ns"]
            owner = task["owner"]
            last_activity_ns = base_ns
            if owner:
                claim_seq_row = conn.execute(
                    "select max(sequence) from events where run_id=? and actor=? "
                    "and kind in ('task_claim', 'task_reserve')",
                    (run_id, owner),
                ).fetchone()
                claim_seq = claim_seq_row[0] if claim_seq_row and claim_seq_row[0] is not None else None
                if claim_seq is not None:
                    later_ns = conn.execute(
                        "select max(created_ns) from events where run_id=? and actor=? and sequence>?",
                        (run_id, owner, claim_seq),
                    ).fetchone()[0]
                    if later_ns is not None and later_ns > last_activity_ns:
                        last_activity_ns = later_ns
            if now_ns - last_activity_ns > STALE_CLAIM_NS:
                stale.append({
                    "task_id": task["task_id"],
                    "title": task["title"],
                    "owner": owner,
                    "claim_version": task["claim_version"],
                    "claimed_at_ns": base_ns,
                    "idle_seconds": int((now_ns - last_activity_ns) // 1_000_000_000),
                })
        return stale

    def status(self, run_id: str, *, limit: int = 20, after_seq: int | None = None,
               task_offset: int = 0, agent_id: str | None = None) -> dict:
        with self.connect(write=agent_id is not None) as conn:
            run = self._run(conn, run_id)
            worker_alerts = self._build_alerts(conn, run_id, agent_id) if agent_id is not None else None
            worker_total = conn.execute("select count(*) from workers where run_id=?", (run_id,)).fetchone()[0]
            workers = [
                self._normalize_worker(row)
                for row in conn.execute(
                    "select * from workers where run_id=? order by "
                    "case when status in ('prepared','running') then 0 else 1 end, rowid desc limit ?",
                    (run_id, limit),
                )
            ]
            counts = {
                row[0]: row[1]
                for row in conn.execute("select state,count(*) from tasks where run_id=? group by state", (run_id,))
            }
            last_seq = conn.execute(
                "select coalesce(max(sequence),0) from events where run_id=?",
                (run_id,),
            ).fetchone()[0]
            if after_seq is not None and after_seq > last_seq:
                raise ValueError("after_seq is beyond this run; use its returned cursor")
            if after_seq is None:
                rows = conn.execute(
                    "select * from events where run_id=? order by sequence desc limit ?",
                    (run_id, limit),
                ).fetchall()[::-1]
            else:
                rows = conn.execute(
                    "select * from events where run_id=? and sequence>? order by sequence limit ?",
                    (run_id, after_seq, limit),
                ).fetchall()
            events = [
                {"sequence": row["sequence"], "actor": row["actor"], "kind": row["kind"],
                 **json.loads(row["payload_json"])}
                for row in rows
            ]
            cursor = rows[-1]["sequence"] if rows else (after_seq if after_seq is not None else last_seq)
            tasks = [
                self._normalize_task_row(row)
                for row in conn.execute(
                    "select * from tasks where run_id=? and state!='done' order by created_ns limit ? offset ?",
                    (run_id, limit, task_offset),
                )
            ]
            for task in tasks:
                task.update(self._readiness(conn, task["task_id"]))
                task["description"] = task["description"][:320]
                scope = json.loads(task.pop("output_scope"))
                task["output_scope_preview"] = [item[:128] for item in scope[:4]]
                task["output_scope_count"] = len(scope)
            config = json.loads(run.get("config_json") or "{}")
            active_slots = conn.execute(
                "select count(distinct ordinal) from workers where run_id=? "
                "and status not in ('ended','failed','cancelled','not_started')",
                (run_id,),
            ).fetchone()[0]
            task_cols = self._table_columns(conn, "tasks")
            merged_from_tasks = (
                conn.execute(
                    "select count(distinct merge_commit) from tasks "
                    "where run_id=? and merge_commit is not null and merge_commit!=''",
                    (run_id,),
                ).fetchone()[0]
                if "merge_commit" in task_cols
                else 0
            )
            merged_from_events = conn.execute(
                "select count(*) from events where run_id=? and kind='code_merged'",
                (run_id,),
            ).fetchone()[0]
            generation_stats = {
                "worker_count": run["worker_count"],
                "active_slots": active_slots,
                "total_prepared": worker_total,
                "max_total_workers": config.get("max_total_workers", run["worker_count"]),
                "completed_tasks": counts.get("done", 0),
                "open_tasks": counts.get("queued", 0) + counts.get("claimed", 0),
                "merged_commits": max(merged_from_tasks, merged_from_events),
            }
            result = {
                "run_id": run_id,
                "status": run["status"],
                "mode": run.get("mode", "async_collaboration"),
                "phase": run.get("phase", "exploring"),
                "config": config,
                "worker_count": run["worker_count"],
                "workers": workers,
                "worker_history_count": worker_total,
                "workers_has_more": worker_total > len(workers),
                "task_counts": counts,
                "tasks": tasks,
                "events": events,
                "ready_task_ids": [task["task_id"] for task in tasks if task["state"] == "queued" and task["ready"]],
                "active_directives": self._active_directives(conn, run_id),
                "open_suggestions": self._open_suggestions(conn, run_id),
                "stale_claims": self._stale_claims(conn, run_id),
                "generation_stats": generation_stats,
                "after_seq": cursor,
                "last_seq": last_seq,
                "events_has_more": cursor < last_seq,
                "tasks_has_more": task_offset + len(tasks) < counts.get("queued", 0) + counts.get("claimed", 0),
                "next_task_offset": task_offset + len(tasks),
                "index_path": str(self.directory(run_id) / "index.json"),
                "file_path": run["final_path"],
            }
            if worker_alerts is not None:
                result["alerts"] = worker_alerts
            return result

    def expand(self, run_id: str, publication_id: str, *, paths: list[str] | None = None,
               offset: int = 0, max_bytes: int = 8192) -> dict:
        publication = self.publication(run_id, publication_id)
        texts = []
        files = {item["name"]: item["snapshot_path"] for item in publication["files"]}
        if publication["detail_path"]:
            files["@details"] = publication["detail_path"]
        if paths is not None:
            if any(name not in files for name in paths):
                raise ValueError("Unknown snapshot name; expand without paths to see available files")
            remaining = max_bytes
            for name in paths:
                if not remaining:
                    break
                path = Path(files[name])
                with path.open("rb") as stream:
                    stream.seek(offset)
                    data = stream.read(remaining)
                remaining -= len(data)
                try:
                    body = data.decode("utf-8")
                    binary = False
                except UnicodeDecodeError:
                    body, binary = None, True
                texts.append({
                    "name": name,
                    "file_path": str(path),
                    "text": body,
                    "binary_or_partial_utf8": binary,
                    "next_offset": offset + len(data),
                    "has_more": offset + len(data) < path.stat().st_size,
                })
        return {**publication, "available_names": list(files), "texts": texts}

    def refresh_index(self, run_id: str) -> None:
        directory = self.directory(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        # Serialize derived snapshots so an older reader cannot overwrite a newer index.
        # No SQLite write transaction is held while producing this file.
        with (directory / "index.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.connect() as conn:
                run = self._run(conn, run_id)
                tasks = [
                    self._task(conn, run_id, row[0])
                    for row in conn.execute("select task_id from tasks where run_id=? order by created_ns", (run_id,))
                ]
                workers = [
                    self._normalize_worker(row)
                    for row in conn.execute("select * from workers where run_id=? order by rowid", (run_id,))
                ]
                publications = [
                    self._normalize_publication(row)
                    for row in conn.execute("select * from publications where run_id=? order by sequence", (run_id,))
                ]
                directives = (
                    [dict(row) for row in conn.execute("select * from directives where run_id=? order by sequence", (run_id,))]
                    if self._table_exists(conn, "directives")
                    else []
                )
            for publication in publications:
                publication["files"] = json.loads(publication.pop("files_json"))
            write_json(
                directory / "index.json",
                {
                    "run": run,
                    "workers": workers,
                    "tasks": tasks,
                    "publications": publications,
                    "directives": directives,
                },
            )
