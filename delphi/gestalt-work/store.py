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

from delphi.mcp import write_json


TERMINAL_WORKERS = {"ended", "failed", "cancelled", "not_started"}


def identity(prefix: str) -> str:
    return prefix + "_" + uuid.uuid4().hex


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class GestaltStore:
    def __init__(self, project: str):
        self.project = Path(project).resolve()
        self.root = Path(os.environ.get("DELPHI_HOME", self.project / ".kvasir/delphi")).resolve() / "gestalt-work"
        self.db_path = self.root / "state.sqlite3"

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript("""
                create table if not exists runs (
                    run_id text primary key, project text not null, goal text not null,
                    worker_count integer not null, status text not null,
                    final_path text, reason text, created_ns integer not null);
                create table if not exists workers (
                    run_id text not null, agent_id text not null, ordinal integer not null,
                    status text not null, host_agent_id text, file_path text not null,
                    receipt_path text not null, workspace text not null, scratch text not null,
                    collected_publication text, primary key(run_id, agent_id));
                create table if not exists tasks (
                    task_id text primary key, run_id text not null, title text not null,
                    title_key text not null, description text not null, output_scope text not null,
                    state text not null, owner text, claim_version integer not null default 0,
                    publication_id text, created_ns integer not null, unique(run_id, title_key));
                create unique index if not exists active_claim on tasks(run_id, owner)
                    where state='claimed';
                create table if not exists task_dependencies (
                    task_id text not null, prerequisite_id text not null,
                    primary key(task_id, prerequisite_id));
                create table if not exists publications (
                    publication_id text primary key, run_id text not null, agent_id text not null,
                    kind text not null, task_id text, summary text not null, limitations text not null,
                    detail_path text, files_json text not null, sequence integer not null);
                create table if not exists events (
                    sequence integer primary key autoincrement, run_id text not null,
                    actor text not null, kind text not null, payload_json text not null,
                    created_ns integer not null);
                create index if not exists run_events on events(run_id, sequence);
                create table if not exists receipts (
                    scope text not null, request_id text not null, input_json text not null,
                    result_json text not null, primary key(scope, request_id));
            """)

    @contextmanager
    def connect(self, *, write: bool = False):
        if not self.db_path.exists():
            raise ValueError("No Gestalt-Work state; use action=open")
        conn = sqlite3.connect(self.db_path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                               uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            if write:
                conn.execute("create table if not exists task_dependencies (task_id text not null, "
                             "prerequisite_id text not null, primary key(task_id, prerequisite_id))")
            conn.execute("begin immediate" if write else "begin")
            yield conn
            if write:
                conn.commit()
        except BaseException:
            if write:
                conn.rollback()
            raise
        finally:
            conn.close()

    def directory(self, run_id: str) -> Path:
        return self.root / "runs" / run_id

    def _run(self, conn, run_id: str) -> dict:
        row = conn.execute("select * from runs where run_id=?", (run_id,)).fetchone()
        if not row or row["project"] != str(self.project):
            raise ValueError("Unknown run_id in this project")
        return dict(row)

    def run(self, run_id: str) -> dict:
        with self.connect() as conn:
            return self._run(conn, run_id)

    def _worker(self, conn, run_id: str, agent_id: str) -> dict:
        row = conn.execute("select * from workers where run_id=? and agent_id=?",
                           (run_id, agent_id)).fetchone()
        if not row:
            raise ValueError("Unknown agent_id; prepare the worker first")
        return dict(row)

    def worker(self, run_id: str, agent_id: str) -> dict:
        with self.connect() as conn:
            self._run(conn, run_id)
            return self._worker(conn, run_id, agent_id)

    def _task(self, conn, run_id: str, task_id: str) -> dict:
        row = conn.execute("select * from tasks where run_id=? and task_id=?",
                           (run_id, task_id)).fetchone()
        if not row:
            raise ValueError("Unknown task_id in this run")
        result = dict(row)
        result["output_scope"] = json.loads(result["output_scope"])
        result.update(self._readiness(conn, task_id))
        return result

    def _readiness(self, conn, task_id: str) -> dict:
        if not conn.execute("select 1 from sqlite_master where name='task_dependencies'").fetchone():
            return {"depends_on": [], "missing_inputs": [], "ready": True}
        rows = conn.execute("select t.task_id,t.state,t.owner,t.publication_id from task_dependencies d "
                            "join tasks t on t.task_id=d.prerequisite_id where d.task_id=? order by t.created_ns",
                            (task_id,)).fetchall()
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
        for row in conn.execute("select d.task_id,d.prerequisite_id from task_dependencies d "
                                "join tasks t on t.task_id=d.task_id where t.run_id=?", (run_id,)):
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
        cursor = conn.execute("insert into events(run_id,actor,kind,payload_json,created_ns) values(?,?,?,?,?)",
                              (run_id, actor, kind, canonical(payload), time.time_ns()))
        return cursor.lastrowid

    def _cached(self, conn, scope: str, request_id: str, signature: str):
        row = conn.execute("select input_json,result_json from receipts where scope=? and request_id=?",
                           (scope, request_id)).fetchone()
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
                conn.execute("insert into receipts values(?,?,?,?)",
                             (scope, request_id, signature, canonical(result)))
        # Derived file indexes may be repaired by retry; SQLite is authoritative.
        self.refresh_index(result.get("run_id", scope))
        return result

    def open(self, request_id: str, goal: str, worker_count: int) -> dict:
        self.initialize()

        def execute(conn):
            run_id = identity("run")
            conn.execute("insert into runs values(?,?,?,?,?,NULL,NULL,?)",
                         (run_id, str(self.project), goal, worker_count, "active", time.time_ns()))
            self._event(conn, run_id, "parent", "run_opened", {"worker_count": worker_count})
            return {"run_id": run_id, "worker_count": worker_count}

        return self.mutate("", request_id, "open", {"project": str(self.project), "goal": goal,
                           "worker_count": worker_count}, execute)

    def prepare(self, run_id: str, request_id: str, agent_id: str, followup_of: str | None = None,
                *, definition: dict | None = None) -> dict:
        def execute(conn):
            run = self._run(conn, run_id)
            existing = conn.execute("select 1 from workers where run_id=? and agent_id=?",
                                    (run_id, agent_id)).fetchone()
            if existing:
                raise ValueError("agent_id is already prepared; retry its original request_id")
            workers = conn.execute("select * from workers where run_id=?", (run_id,)).fetchall()
            if followup_of:
                previous = self._worker(conn, run_id, followup_of)
                if previous["status"] not in TERMINAL_WORKERS - {"not_started"}:
                    raise ValueError("Observe the previous worker's terminal outcome before follow-up")
            elif len(workers) >= run["worker_count"]:
                raise ValueError("Configured worker_count is already prepared")
            occupied = {worker["ordinal"] for worker in workers if worker["status"] not in TERMINAL_WORKERS}
            if len(occupied) >= run["worker_count"]:
                raise ValueError("All configured worker slots are occupied")
            ordinal = next(slot for slot in range(1, run["worker_count"] + 1) if slot not in occupied)
            directory = self.directory(run_id) / "workers" / agent_id
            scratch = self.project / ".work/gestalt-work" / run_id / agent_id
            worker = {"run_id": run_id, "agent_id": agent_id, "ordinal": ordinal,
                      "status": "prepared", "host_agent_id": None,
                      "file_path": str(directory / "result.md"),
                      "receipt_path": str(directory / "receipt.json"),
                      "workspace": str(scratch / "workspace"), "scratch": str(scratch / "notes"),
                      "collected_publication": None}
            conn.execute("insert into workers values(?,?,?,?,?,?,?,?,?,?)", tuple(worker.values()))
            self._event(conn, run_id, "parent", "worker_prepared", {"agent_id": agent_id})
            return worker

        payload = {"agent_id": agent_id}
        if followup_of:
            payload["followup_of"] = followup_of
        if definition:
            payload["definition"] = definition
        result = self.mutate(run_id, request_id, "prepare", payload, execute)
        for path in (result["workspace"], result["scratch"], str(Path(result["file_path"]).parent)):
            Path(path).mkdir(parents=True, exist_ok=True)
        receipt = {"version": 1, "workflow": "gestalt_work", "project": str(self.project),
                   "run_id": run_id, "agent_id": agent_id, "file_path": result["file_path"]}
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
            conn.execute("update workers set status=?,host_agent_id=coalesce(?,host_agent_id) "
                         "where run_id=? and agent_id=?", (target, host_agent_id, run_id, agent_id))
            sequence = self._event(conn, run_id, "parent", "worker_state",
                                   {"agent_id": agent_id, "status": target})
            return {"agent_id": agent_id, "status": target, "sequence": sequence}

        return self.mutate(run_id, request_id, "record", {"agent_id": agent_id, "status": status,
                           "host_agent_id": host_agent_id}, execute)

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
        conn.execute("insert into tasks values(?,?,?,?,?,?,?,NULL,0,NULL,?)",
                     (task_id, run_id, payload["title"], key, payload.get("description", ""),
                      canonical(payload.get("output_scope", [])), "queued", time.time_ns()))
        self._set_dependencies(conn, run_id, task_id, payload.get("depends_on", []))
        self._event(conn, run_id, actor, "task_created", {"task_id": task_id, "title": payload["title"]})
        return self._task(conn, run_id, task_id)

    def task_action(self, run_id: str, request_id: str, payload: dict) -> dict:
        operation, actor = payload["op"], payload.get("agent_id", "parent")

        def execute(conn):
            if actor != "parent":
                worker = self._worker(conn, run_id, actor)
                if operation in {"claim", "reserve", "batch"} and worker["status"] in TERMINAL_WORKERS:
                    raise ValueError("Ended worker cannot claim or create batch work")
            if operation == "batch":
                tasks = [self._create(conn, run_id, actor, {key: item[key] for key in
                         ("title", "description", "output_scope") if key in item}) for item in payload["items"]]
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
                if conn.execute("select 1 from tasks where run_id=? and owner=? and state='claimed'",
                                (run_id, actor)).fetchone():
                    raise ValueError("Finish or release your current claim before taking another")
                conn.execute("update tasks set state='claimed',owner=?,claim_version=claim_version+1 where task_id=?",
                             (actor, task["task_id"]))
            elif operation == "release":
                if task["state"] != "claimed" or payload["claim_version"] != task["claim_version"]:
                    raise ValueError("Stale claim_version or task is no longer claimed")
                if actor == "parent":
                    owner = self._worker(conn, run_id, task["owner"])
                    if owner["status"] not in TERMINAL_WORKERS:
                        raise ValueError("Parent cannot release a worker that may still be executing")
                elif task["owner"] != actor:
                    raise ValueError("Only the owner can release this claim")
                conn.execute("update tasks set state='queued',owner=NULL,claim_version=claim_version+1 where task_id=?",
                             (task["task_id"],))
            result = self._task(conn, run_id, task["task_id"])
            sequence = self._event(conn, run_id, actor, "task_" + operation,
                                   {"task_id": result["task_id"], "state": result["state"],
                                    "owner": result["owner"], "claim_version": result["claim_version"]})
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
                files.append({"source_path": str(source), "snapshot_path": str(destination),
                              "name": str(relative), "size_bytes": destination.stat().st_size})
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
            row = conn.execute("select * from publications where run_id=? and publication_id=?",
                               (run_id, publication_id)).fetchone()
            if not row:
                raise ValueError("Unknown publication_id in this run")
            result = dict(row)
            result["files"] = json.loads(result.pop("files_json"))
            return result

    def _registered(self, publication_id: str) -> bool:
        try:
            with self.connect() as conn:
                return conn.execute("select 1 from publications where publication_id=?", (publication_id,)).fetchone() is not None
        except sqlite3.Error:
            # Preserve a possibly committed snapshot if the database is unavailable.
            return True

    def _insert_publication(self, conn, run_id: str, publication_id: str, payload: dict, frozen: dict) -> dict:
        sequence = self._event(conn, run_id, payload["agent_id"], "publication",
                               {"publication_id": publication_id, "kind": payload["kind"],
                                "task_id": payload.get("task_id"), "summary": payload["summary"][:320]})
        conn.execute("insert into publications values(?,?,?,?,?,?,?,?,?,?)",
                     (publication_id, run_id, payload["agent_id"], payload["kind"], payload.get("task_id"),
                      payload["summary"], payload.get("limitations", ""), frozen["detail_path"],
                      canonical(frozen["files"]), sequence))
        return {"publication_id": publication_id, "sequence": sequence,
                "files": frozen["files"], "detail_path": frozen["detail_path"]}

    def publish(self, run_id: str, request_id: str, payload: dict) -> dict:
        cached = self.cached(run_id, request_id, "update", payload)
        if cached:
            self.refresh_index(run_id)
            return cached
        publication_id = identity("publication")
        frozen = self._freeze(run_id, publication_id, payload)
        try:
            def execute(conn):
                self._worker(conn, run_id, payload["agent_id"])
                task = self._task(conn, run_id, payload["task_id"]) if payload.get("task_id") else None
                if payload["op"] == "done":
                    if (task["state"], task["owner"], task["claim_version"]) != (
                            "claimed", payload["agent_id"], payload["claim_version"]):
                        raise ValueError("Stale claim or another owner; completion was not saved")
                result = self._insert_publication(conn, run_id, publication_id, payload, frozen)
                if payload["op"] == "done":
                    conn.execute("update tasks set state='done',publication_id=? where task_id=?",
                                 (publication_id, task["task_id"]))
                    result["task"] = self._task(conn, run_id, task["task_id"])
                return result

            return self.mutate(run_id, request_id, "update", payload, execute)
        finally:
            if not self._registered(publication_id):
                shutil.rmtree(frozen["directory"], ignore_errors=True)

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
                sequence = self._event(conn, run_id, payload["agent_id"], "files_imported",
                                       {"publication_id": payload["publication_id"]})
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
        contribution = {"agent_id": agent_id, "kind": "DONE", "summary": "Complete worker contribution",
                        "paths": [str(report)]}
        frozen = self._freeze(run_id, publication_id, contribution)
        try:
            def execute(conn):
                current = self._worker(conn, run_id, agent_id)
                if current["collected_publication"]:
                    row = conn.execute("select * from publications where publication_id=?",
                                       (current["collected_publication"],)).fetchone()
                    return {"publication_id": row["publication_id"], "sequence": row["sequence"],
                            "files": json.loads(row["files_json"]), "idempotent": True}
                result = self._insert_publication(conn, run_id, publication_id, contribution, frozen)
                conn.execute("update workers set collected_publication=? where run_id=? and agent_id=?",
                             (publication_id, run_id, agent_id))
                return result

            return self.mutate(run_id, request_id, "collect", payload, execute, active=False)
        finally:
            if not self._registered(publication_id):
                shutil.rmtree(frozen["directory"], ignore_errors=True)

    def reserve_collection(self, run_id: str, request_id: str, paths: list[str]) -> dict:
        return self.mutate(run_id, request_id, "collect_batch", {"receipt_paths": paths},
                           lambda conn: {"receipt_paths": paths}, active=False)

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
                unresolved = conn.execute("select agent_id from workers where run_id=? and status in ('prepared','running')",
                                          (run_id,)).fetchall()
                if unresolved:
                    raise ValueError("Confirm native terminal outcomes or not_started for every prepared worker before finish")
                conn.execute("update runs set status=?,final_path=?,reason=? where run_id=?",
                             (status, str(final_path), reason, run_id))
                self._event(conn, run_id, "parent", "run_finished", {"status": status, "final_path": str(final_path)})
                return {"run_id": run_id, "status": status, "file_path": str(final_path)}

            result = self.mutate(run_id, request_id, "finish", payload, execute)
            committed = result["file_path"] == str(final_path)
            return result
        finally:
            if not committed and self.run(run_id)["final_path"] != str(final_path):
                shutil.rmtree(directory, ignore_errors=True)

    def status(self, run_id: str, *, limit: int = 20, after_seq: int | None = None,
               task_offset: int = 0) -> dict:
        with self.connect() as conn:
            run = self._run(conn, run_id)
            worker_total = conn.execute("select count(*) from workers where run_id=?", (run_id,)).fetchone()[0]
            workers = [dict(row) for row in conn.execute("select * from workers where run_id=? order by "
                       "case when status in ('prepared','running') then 0 else 1 end, rowid desc limit ?", (run_id, limit))]
            counts = {row[0]: row[1] for row in conn.execute("select state,count(*) from tasks where run_id=? group by state", (run_id,))}
            last_seq = conn.execute("select coalesce(max(sequence),0) from events where run_id=?", (run_id,)).fetchone()[0]
            if after_seq is not None and after_seq > last_seq:
                raise ValueError("after_seq is beyond this run; use its returned cursor")
            if after_seq is None:
                rows = conn.execute("select * from events where run_id=? order by sequence desc limit ?", (run_id, limit)).fetchall()[::-1]
            else:
                rows = conn.execute("select * from events where run_id=? and sequence>? order by sequence limit ?",
                                    (run_id, after_seq, limit)).fetchall()
            events = [{"sequence": row["sequence"], "actor": row["actor"], "kind": row["kind"],
                       **json.loads(row["payload_json"])} for row in rows]
            cursor = rows[-1]["sequence"] if rows else (after_seq if after_seq is not None else last_seq)
            tasks = [dict(row) for row in conn.execute(
                "select * from tasks where run_id=? and state!='done' order by created_ns limit ? offset ?",
                (run_id, limit, task_offset))]
            for task in tasks:
                task.update(self._readiness(conn, task["task_id"]))
                task["description"] = task["description"][:320]
                scope = json.loads(task.pop("output_scope"))
                task["output_scope_preview"] = [item[:128] for item in scope[:4]]
                task["output_scope_count"] = len(scope)
            return {"run_id": run_id, "status": run["status"], "worker_count": run["worker_count"],
                    "workers": workers, "worker_history_count": worker_total, "workers_has_more": worker_total > len(workers),
                    "task_counts": counts, "tasks": tasks, "events": events,
                    "ready_task_ids": [task["task_id"] for task in tasks if task["state"] == "queued" and task["ready"]],
                    "after_seq": cursor, "last_seq": last_seq, "events_has_more": cursor < last_seq,
                    "tasks_has_more": task_offset + len(tasks) < counts.get("queued", 0) + counts.get("claimed", 0),
                    "next_task_offset": task_offset + len(tasks), "index_path": str(self.directory(run_id) / "index.json"),
                    "file_path": run["final_path"]}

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
                texts.append({"name": name, "file_path": str(path), "text": body,
                              "binary_or_partial_utf8": binary, "next_offset": offset + len(data),
                              "has_more": offset + len(data) < path.stat().st_size})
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
                tasks = [self._task(conn, run_id, row[0]) for row in conn.execute("select task_id from tasks where run_id=? order by created_ns", (run_id,))]
                workers = [dict(row) for row in conn.execute("select * from workers where run_id=? order by rowid", (run_id,))]
                publications = [dict(row) for row in conn.execute("select * from publications where run_id=? order by sequence", (run_id,))]
            for publication in publications:
                publication["files"] = json.loads(publication.pop("files_json"))
            write_json(directory / "index.json", {"run": run, "workers": workers, "tasks": tasks, "publications": publications})
