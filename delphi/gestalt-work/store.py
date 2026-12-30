"""Run-scoped collaboration. Native hosts, not this store, execute agents."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
from typing import Any
import uuid

from delphi.api import write_json
from kvasir_agent.services.clean_overlay import force_rmtree, validate_relative_keep_path
from kvasir_agent.services.effort import summarize_gestalt_effort
from kvasir_agent.services.promotion import deduplicate_observations, evaluate_promotion, pooled_within_sd
from .relay_engine import MIN_ABSOLUTE_SCORE_DELTA as _RELAY_SCORE_EPS, is_better as _is_better_score
from .verifier import verify_publication


TERMINAL_WORKERS = {"ended", "failed", "cancelled", "not_started"}
VALID_MODES = {"async_collaboration", "hard", "relay_climb"}
VALID_PHASES = {"exploring", "landing", "paused", "stopping"}
STALE_CLAIM_NS = 20 * 60 * 1_000_000_000
_SLOT_GEN_RE = re.compile(r"^s(\d+)-g(\d+)$")
_CURATABLE_PUBLICATION_KINDS = {"FACT", "BLOCKED"}
_LOCKFILE_NAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "Cargo.lock",
    "Gemfile.lock",
    "composer.lock",
}
_CONTENTION_WINDOW_EVENTS = 30
_CONTENTION_MIN_PEERS = 2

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
        ("metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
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
        ("superseded_by", "TEXT"),
        ("retracted_by", "TEXT"),
        ("retraction_reason", "TEXT"),
    ],
    "relay_evals": [
        ("exact_keep_digest", "TEXT"),
    ],
}


_ROW_DEFAULTS: dict[str, dict] = {
    "runs": {"mode": "async_collaboration", "phase": "exploring", "config_json": "{}"},
    "workers": {
        "generation": 1,
        "retired_reason": None,
        "started_ns": None,
        "ended_ns": None,
        "last_seen_seq": 0,
        "tasks_completed": 0,
        "metadata_json": "{}",
    },
    "tasks": {"claimed_at_ns": None, "merge_commit": None},
    "publications": {
        "target_task_id": None,
        "target_agent_id": None,
        "resolved_by": None,
        "resolution_note": None,
        "resolution": None,
        "evidence": None,
        "superseded_by": None,
        "retracted_by": None,
        "retraction_reason": None,
    },
}


def _normalize(row, table: str) -> dict:
    return {**_ROW_DEFAULTS[table], **dict(row)}


def identity(prefix: str) -> str:
    return prefix + "_" + uuid.uuid4().hex


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _load_json_dict(raw: str | None) -> dict:
    try:
        parsed = json.loads(raw or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _norm_note_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower()).strip(" .;,:")


def _file_sha256(path_str: str | None) -> str:
    if not path_str:
        return "missing"
    path = Path(path_str)
    if not path.is_file():
        return f"missing:{path_str}"
    hasher = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            while chunk := fh.read(65536):
                hasher.update(chunk)
    except OSError:
        return f"unreadable:{path_str}"
    return hasher.hexdigest()


def _note_echo_fingerprint(
    kind: str,
    summary: str,
    files: list[dict[str, Any]] | list[str],
    evidence: str | None = None,
    details: str | None = None,
    limitations: str | None = None,
) -> str:
    file_entries: list[list[str]] = []
    for item in files:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
            digest = str(item.get("sha256") or _file_sha256(item.get("snapshot_path")))
            file_entries.append([name, digest])
        else:
            file_entries.append([str(item), ""])
    file_entries.sort()
    payload = {
        "kind": kind,
        "summary": _norm_note_text(summary),
        "files": file_entries,
        "evidence": _norm_note_text(evidence),
        "details": _norm_note_text(details),
        "limitations": _norm_note_text(limitations),
    }
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()[:16]


HARD_CONFIG_FIELDS = frozenset({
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
})

RELAY_CONFIG_FIELDS = frozenset({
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
})

RELAY_REQUIRED_FIELDS = frozenset({"keep_files", "eval_cmd", "direction"})


def _int_in(val: Any, label: str, low: int, high: int) -> int:
    if type(val) is not int or not low <= val <= high:
        raise ValueError(f"{label} must be an integer from {low} to {high}")
    return val


def _bool_val(val: Any, label: str) -> bool:
    if type(val) is not bool:
        raise ValueError(f"{label} must be a boolean")
    return val


def normalize_hard_config(worker_count: int, config: dict | None) -> dict:
    worker_count = _int_in(worker_count, "worker_count", 2, 8)
    raw = dict(config or {})
    max_total = _int_in(raw.get("max_total_workers", min(32, worker_count * 4)), "max_total_workers", worker_count, 32)
    stagger = _int_in(raw.get("stagger_seconds", 20), "stagger_seconds", 0, 120)
    quick_retire = _int_in(raw.get("quick_retire_seconds", 300), "quick_retire_seconds", 0, 1800)
    ws_mode = raw.get("workspace_mode", "files")
    if ws_mode not in {"git", "files"}:
        raise ValueError("workspace_mode must be git or files")
    verify_cmd = raw.get("verify_cmd")
    if verify_cmd is not None:
        if not isinstance(verify_cmd, str) or len(verify_cmd) > 500:
            raise ValueError("verify_cmd must be text of at most 500 characters")
        verify_cmd = verify_cmd.strip() or None
    reviewer = _bool_val(raw.get("reviewer_on_landing", False), "reviewer_on_landing")
    referee_enabled = _bool_val(raw.get("referee_enabled", True), "referee_enabled")
    referee_interval = _int_in(raw.get("referee_interval_seconds", 720), "referee_interval_seconds", 0, 3600)
    plateau_threshold = _int_in(raw.get("plateau_threshold", 80), "plateau_threshold", 0, 100)
    worker_home_isolation = _bool_val(raw.get("worker_home_isolation", True), "worker_home_isolation")
    starting_workers = _int_in(raw.get("starting_workers", worker_count), "starting_workers", 1, worker_count)
    normalized: dict[str, Any] = {
        "worker_count": worker_count,
        "max_total_workers": max_total,
        "stagger_seconds": stagger,
        "quick_retire_seconds": quick_retire,
        "workspace_mode": ws_mode,
        "verify_cmd": verify_cmd,
        "reviewer_on_landing": reviewer,
    }
    if referee_enabled is not True:
        normalized["referee_enabled"] = referee_enabled
    if referee_interval != 720:
        normalized["referee_interval_seconds"] = referee_interval
    if plateau_threshold != 80:
        normalized["plateau_threshold"] = plateau_threshold
    if worker_home_isolation is not True:
        normalized["worker_home_isolation"] = worker_home_isolation
    if starting_workers != worker_count:
        normalized["starting_workers"] = starting_workers
    return normalized


def normalize_relay_config(worker_count: int, config: dict | None) -> dict:
    worker_count = _int_in(worker_count, "worker_count", 1, 8)
    raw = dict(config or {})
    raw_keep = raw.get("keep_files")
    if not isinstance(raw_keep, list) or not 1 <= len(raw_keep) <= 50:
        raise ValueError("keep_files must list 1 to 50 relative file paths")
    keep_files: list[str] = []
    seen_keep: set[str] = set()
    for item in raw_keep:
        rel = validate_relative_keep_path(item).as_posix()
        if rel in seen_keep:
            raise ValueError(f"Duplicate entry in keep_files: {item!r}")
        seen_keep.add(rel)
        keep_files.append(rel)

    eval_cmd = raw.get("eval_cmd")
    if not isinstance(eval_cmd, str) or not eval_cmd.strip() or len(eval_cmd) > 1000:
        raise ValueError("eval_cmd must be nonempty text of at most 1000 characters")
    eval_cmd = eval_cmd.strip()

    direction = raw.get("direction")
    if direction not in {"minimize", "maximize"}:
        raise ValueError("direction must be minimize or maximize")

    unit = raw.get("unit", "")
    if not isinstance(unit, str) or len(unit) > 40:
        raise ValueError("unit must be text of at most 40 characters")
    unit = unit.strip()

    max_total = _int_in(
        raw.get("max_total_workers", min(32, worker_count * 4)),
        "max_total_workers",
        worker_count,
        64,
    )
    swarm_mode = raw.get("swarm_mode", "greedy")
    if swarm_mode not in {"greedy", "isolated", "selective"}:
        raise ValueError("swarm_mode must be greedy, isolated, or selective")
    if swarm_mode == "selective" and worker_count < 2:
        raise ValueError("swarm_mode='selective' requires worker_count >= 2")

    hint_first_leg = _bool_val(raw.get("hint_first_leg", False), "hint_first_leg")

    raw_targets = raw.get("targets", [])
    if raw_targets is None:
        raw_targets = []
    if not isinstance(raw_targets, list) or len(raw_targets) > 20:
        raise ValueError("targets must be a list of at most 20 finite numbers")
    targets: list[float] = []
    for idx, val in enumerate(raw_targets):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError("targets must contain only finite numbers")
        num = float(val)
        if idx > 0 and not _is_better_score(num, targets[-1], direction):
            raise ValueError(f"targets must be strictly monotone in direction={direction}")
        targets.append(num)

    eval_timeout = _int_in(raw.get("eval_timeout_seconds", 300), "eval_timeout_seconds", 1, 3600)
    referee_enabled = _bool_val(raw.get("referee_enabled", True), "referee_enabled")
    referee_interval = _int_in(raw.get("referee_interval_seconds", 720), "referee_interval_seconds", 0, 3600)
    plateau_threshold = _int_in(raw.get("plateau_threshold", 80), "plateau_threshold", 0, 100)
    nelson_taper = _bool_val(raw.get("nelson_taper", True), "nelson_taper")
    taper_after_waves = _int_in(raw.get("taper_after_waves", 2), "taper_after_waves", 1, 10)
    taper_width = _int_in(raw.get("taper_width", 1), "taper_width", 1, worker_count)
    diversity_top_m = _int_in(raw.get("diversity_top_m", 2), "diversity_top_m", 1, 4)
    stagger = _int_in(raw.get("stagger_seconds", 5), "stagger_seconds", 0, 120)
    promotion_gate = normalize_promotion_gate(raw.get("promotion_gate"))

    normalized: dict[str, Any] = {
        "keep_files": keep_files,
        "eval_cmd": eval_cmd,
        "direction": direction,
        "unit": unit,
        "worker_count": worker_count,
        "max_total_workers": max_total,
        "swarm_mode": swarm_mode,
        "hint_first_leg": hint_first_leg,
        "targets": targets,
        "eval_timeout_seconds": eval_timeout,
        "referee_enabled": referee_enabled,
        "referee_interval_seconds": referee_interval,
        "plateau_threshold": plateau_threshold,
        "nelson_taper": nelson_taper,
        "taper_after_waves": taper_after_waves,
        "taper_width": taper_width,
        "diversity_top_m": diversity_top_m,
        "stagger_seconds": stagger,
    }
    if promotion_gate is not None:
        normalized["promotion_gate"] = promotion_gate
    return normalized


def normalize_promotion_gate(raw: Any) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("promotion_gate must be a JSON object")
    allowed = {"confirm_runs", "min_se_multiple", "prior_spread", "se_floor", "must_not_regress_gates"}
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ValueError(f"Unsupported promotion_gate fields: {', '.join(extra)}")
    confirm_runs = raw.get("confirm_runs", 2)
    if type(confirm_runs) is not int or not 1 <= confirm_runs <= 5:
        raise ValueError("promotion_gate.confirm_runs must be an integer from 1 to 5")
    out: dict[str, Any] = {"confirm_runs": confirm_runs}
    for key, low, high, default in (
        ("min_se_multiple", 0.0, 10.0, 1.0),
        ("prior_spread", 0.0, 1e9, 0.0),
        ("se_floor", 0.0, 1e6, 1e-9),
    ):
        val = raw.get(key, default)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or not low <= float(val) <= high:
            raise ValueError(f"promotion_gate.{key} must be a finite number in [{low}, {high}]")
        out[key] = float(val)
    raw_gates = raw.get("must_not_regress_gates")
    if raw_gates is not None:
        raise ValueError("promotion_gate.must_not_regress_gates is not supported in relay_climb")
    return out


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
        conn.execute(
            "create table if not exists relay_evals ("
            "eval_id text primary key, run_id text not null, "
            "agent_id text not null, slot_idx integer not null, "
            "wave integer not null, score real not null, "
            "keep_hash text not null, exact_keep_digest text, improved_leg integer not null, "
            "improved_global integer not null, duration_ms integer not null, "
            "candidate_dir text, created_ns integer not null)"
        )
        conn.execute("create index if not exists run_relay_evals on relay_evals(run_id, created_ns)")
        conn.execute(
            "create table if not exists relay_candidates ("
            "run_id text not null, keep_hash text not null, "
            "score real not null, agent_id text not null, "
            "slot_idx integer not null, wave integer not null, "
            "snapshot_dir text not null, created_ns integer not null, "
            "primary key(run_id, keep_hash))"
        )
        conn.execute("create index if not exists run_relay_candidates on relay_candidates(run_id, score)")
        conn.execute(
            "create table if not exists recruit_tickets ("
            "ticket_id text primary key, run_id text not null, "
            "recruiter_agent_id text not null, task_id text, "
            "handoff_note text not null, priority text not null default 'normal', "
            "state text not null default 'open', assigned_agent_id text, "
            "created_ns integer not null, assigned_ns integer)"
        )
        conn.execute("create index if not exists run_recruit_tickets on recruit_tickets(run_id, state, created_ns)")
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
                    metadata_json text not null default '{}',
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
                    resolved_by text, resolution_note text, resolution text, evidence text,
                    superseded_by text, retracted_by text, retraction_reason text)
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

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        return conn.execute(
            "select 1 from sqlite_master where type='table' and name=?",
            (name,),
        ).fetchone() is not None

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, name: str) -> set[str]:
        return {row[1] for row in conn.execute(f"pragma table_info({name})")}

    def directory(self, run_id: str) -> Path:
        return self.root / "runs" / run_id

    def _run(self, conn, run_id: str) -> dict:
        row = conn.execute("select * from runs where run_id=?", (run_id,)).fetchone()
        if not row or row["project"] != str(self.project):
            raise ValueError("Unknown run_id in this project")
        return _normalize(row, "runs")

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
        return _normalize(row, "workers")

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
        result = _normalize(row, "tasks")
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
        return normalize_hard_config(worker_count, config)

    def _normalize_relay_config(self, worker_count: int, config: dict | None) -> dict:
        return normalize_relay_config(worker_count, config)

    def _run_registered(self, run_id: str) -> bool:
        try:
            with self.connect() as conn:
                return conn.execute("select 1 from runs where run_id=?", (run_id,)).fetchone() is not None
        except sqlite3.Error:
            return True

    def _cleanup_uncommitted_run_dirs(self, run_id: str, extra: dict[str, Any]) -> None:
        work_root = (self.project / ".work" / "gestalt-work").resolve()
        state_root = self.root.resolve()
        candidates: list[Path] = [work_root / run_id, self.directory(run_id)]
        for key in ("relay_dir", "integration_repo"):
            raw_path = extra.get(key)
            if isinstance(raw_path, str) and raw_path.strip():
                p = Path(raw_path).expanduser()
                try:
                    resolved = p.resolve()
                except OSError:
                    continue
                if resolved.is_relative_to(work_root) or resolved.is_relative_to(state_root):
                    candidates.append(p)
        for target in candidates:
            try:
                force_rmtree(target)
            except OSError:
                pass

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
            raise ValueError("Gestalt-Work supports mode=async_collaboration, mode=hard or mode=relay_climb")
        if mode == "async_collaboration":
            if type(worker_count) is not int or worker_count not in {2, 4}:
                raise ValueError("worker_count must be 2 or 4")
            input_config = dict(config or {})
            sig_payload = {"project": str(self.project), "goal": goal, "worker_count": worker_count}
        elif mode == "hard":
            input_config = self._normalize_hard_config(worker_count, config)
            sig_payload = {
                "project": str(self.project),
                "goal": goal,
                "worker_count": worker_count,
                "mode": mode,
                "config": input_config,
            }
        else:
            input_config = self._normalize_relay_config(worker_count, config)
            sig_payload = {
                "project": str(self.project),
                "goal": goal,
                "worker_count": worker_count,
                "mode": mode,
                "config": input_config,
            }

        self.initialize()
        signature = canonical(["open", sig_payload])
        with self.connect() as conn:
            cached = self._cached(conn, "", request_id, signature)
        if cached is not None:
            self.refresh_index(cached["run_id"])
            return cached

        run_id = identity("run")
        stored_config = dict(input_config)
        extra: dict[str, Any] = {}
        committed = False
        try:
            if on_create is not None:
                created = on_create(run_id)
                if created:
                    stored_config.update(created)
                    extra.update(created)

            def execute(conn):
                now_ns = time.time_ns()
                if mode == "relay_climb" and "baseline_score" in stored_config:
                    stored_config.setdefault("incumbent_score", stored_config["baseline_score"])
                    stored_config.setdefault("incumbent_hash", stored_config.get("baseline_hash"))
                    if stored_config.get("baseline_exact_digest"):
                        stored_config.setdefault("incumbent_exact_digest", stored_config["baseline_exact_digest"])
                    stored_config.setdefault("incumbent_agent_id", None)
                    stored_config.setdefault("pool_consecutive_stalls", 0)
                conn.execute(
                    "insert into runs(run_id,project,goal,worker_count,status,final_path,reason,"
                    "created_ns,mode,phase,config_json) values(?,?,?,?,?,NULL,NULL,?,?,?,?)",
                    (
                        run_id,
                        str(self.project),
                        goal,
                        worker_count,
                        "active",
                        now_ns,
                        mode,
                        "exploring",
                        canonical(stored_config),
                    ),
                )
                if mode == "relay_climb" and stored_config.get("baseline_hash") and stored_config.get("baseline_score") is not None:
                    relay_dir = stored_config.get("relay_dir")
                    snap_dir = (
                        str(Path(relay_dir) / "candidates" / str(stored_config["baseline_hash"]))
                        if relay_dir
                        else str(stored_config.get("best_dir") or "")
                    )
                    conn.execute(
                        "insert or replace into relay_candidates("
                        "run_id,keep_hash,score,agent_id,slot_idx,wave,snapshot_dir,created_ns"
                        ") values(?,?,?,?,?,?,?,?)",
                        (
                            run_id,
                            str(stored_config["baseline_hash"]),
                            float(stored_config["baseline_score"]),
                            "baseline",
                            0,
                            0,
                            snap_dir,
                            now_ns,
                        ),
                    )
                self._event(conn, run_id, "parent", "run_opened", {"worker_count": worker_count, "mode": mode})
                if mode in {"hard", "relay_climb"}:
                    return {
                        "run_id": run_id,
                        "worker_count": worker_count,
                        "mode": mode,
                        "phase": "exploring",
                        "config": stored_config,
                        **extra,
                    }
                return {"run_id": run_id, "worker_count": worker_count}

            result = self.mutate("", request_id, "open", sig_payload, execute)
            committed = result.get("run_id") == run_id
            return result
        finally:
            if not committed and not self._run_registered(run_id):
                self._cleanup_uncommitted_run_dirs(run_id, extra)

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
            workers = [_normalize(row, "workers") for row in conn.execute(
                "select * from workers where run_id=?", (run_id,)
            ).fetchall()]
            mode = run.get("mode", "async_collaboration")
            occupied = {worker["ordinal"] for worker in workers if worker["status"] not in TERMINAL_WORKERS}
            previous = None
            if followup_of:
                previous = self._worker(conn, run_id, followup_of)
                if previous["status"] not in TERMINAL_WORKERS - {"not_started"}:
                    raise ValueError("Observe the previous worker's terminal outcome before follow-up")
            if mode in {"hard", "relay_climb"}:
                config = json.loads(run.get("config_json") or "{}")
                max_total = config.get("max_total_workers", min(32, run["worker_count"] * 4))
                if len(workers) >= max_total:
                    raise ValueError("Configured max_total_workers budget is exhausted")
                if len(occupied) >= run["worker_count"]:
                    raise ValueError("All configured worker slots are occupied")
                slot_match = _SLOT_GEN_RE.fullmatch(agent_id) if mode in {"hard", "relay_climb"} else None
                if previous is not None:
                    if previous["ordinal"] not in occupied:
                        ordinal = previous["ordinal"]
                    else:
                        ordinal = next(slot for slot in range(1, run["worker_count"] + 1) if slot not in occupied)
                    generation = (previous.get("generation") or 1) + 1
                elif slot_match is not None and 1 <= int(slot_match.group(1)) <= run["worker_count"] and int(slot_match.group(1)) not in occupied:
                    ordinal = int(slot_match.group(1))
                    req_gen = int(slot_match.group(2))
                    prev_max_gen = max(((w["generation"] or 1) for w in workers if w["ordinal"] == ordinal), default=0)
                    generation = max(req_gen, prev_max_gen + 1)
                else:
                    used_ever = {worker["ordinal"] for worker in workers}
                    unused = [slot for slot in range(1, run["worker_count"] + 1) if slot not in used_ever]
                    if unused:
                        ordinal = unused[0]
                    else:
                        ordinal = next(slot for slot in range(1, run["worker_count"] + 1) if slot not in occupied)
                    generation = max(((w["generation"] or 1) for w in workers if w["ordinal"] == ordinal), default=0) + 1
            else:
                if not followup_of and sum(1 for w in workers if w["status"] != "not_started") >= run["worker_count"]:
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
                "metadata_json": "{}",
            }
            conn.execute(
                "insert into workers(run_id,agent_id,ordinal,status,host_agent_id,file_path,"
                "receipt_path,workspace,scratch,collected_publication,generation,retired_reason,"
                "started_ns,ended_ns,last_seen_seq,tasks_completed,metadata_json) "
                "values(:run_id,:agent_id,:ordinal,:status,:host_agent_id,:file_path,"
                ":receipt_path,:workspace,:scratch,:collected_publication,:generation,:retired_reason,"
                ":started_ns,:ended_ns,:last_seen_seq,:tasks_completed,:metadata_json)",
                worker,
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

    def _create(
        self,
        conn,
        run_id: str,
        actor: str,
        payload: dict,
        *,
        check_depends_on: bool = True,
    ) -> tuple[dict, bool]:
        key = " ".join(payload["title"].casefold().split())
        row = conn.execute("select task_id from tasks where run_id=? and title_key=?", (run_id, key)).fetchone()
        if row:
            task = self._task(conn, run_id, row[0])
            mismatch = (task["description"], task["output_scope"]) != (
                payload.get("description", ""),
                payload.get("output_scope", []),
            )
            if check_depends_on and set(task["depends_on"]) != set(payload.get("depends_on", [])):
                mismatch = True
            if mismatch:
                raise ValueError("Existing title has another task definition; choose a distinct title")
            return task, False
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
        return self._task(conn, run_id, task_id), True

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
                if operation in {"create", "claim", "reserve", "batch"} and worker["status"] in TERMINAL_WORKERS:
                    raise ValueError("Ended worker cannot create, claim, or batch work")
            if operation == "batch":
                created_pairs = [
                    self._create(
                        conn,
                        run_id,
                        actor,
                        {key: item[key] for key in ("title", "description", "output_scope") if key in item},
                        check_depends_on=False,
                    )
                    for item in payload["items"]
                ]
                tasks = [pair[0] for pair in created_pairs]
                mapping = {item["id"]: task["task_id"] for item, task in zip(payload["items"], tasks)}
                if len(set(mapping.values())) != len(tasks):
                    raise ValueError("Batch items require distinct task titles")
                for item, (task, created) in zip(payload["items"], created_pairs):
                    dependencies = [mapping.get(name, name) for name in item.get("depends_on", [])]
                    if created:
                        self._set_dependencies(conn, run_id, task["task_id"], dependencies)
                    elif set(dependencies) != set(task["depends_on"]):
                        raise ValueError("Existing title has another task definition; choose a distinct title")
                self._event(conn, run_id, actor, "task_batch", {"task_ids": list(mapping.values())})
                return {"task_ids": mapping, "tasks": [self._task(conn, run_id, tid) for tid in mapping.values()]}
            if operation in {"create", "reserve"}:
                task, _ = self._create(conn, run_id, actor, payload)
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
        try:
            path = Path(name).expanduser()
            path = (self.project / path).resolve() if not path.is_absolute() else path.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError("Artifact path could not be resolved") from exc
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
            result = _normalize(row, "publications")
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

    def _fold_hard_note_echo(self, conn, run_id: str, kind: str, payload: dict, frozen: dict) -> dict | None:
        fp = _note_echo_fingerprint(
            kind,
            payload["summary"],
            frozen["files"],
            payload.get("evidence"),
            payload.get("details"),
            payload.get("limitations"),
        )
        prior_rows = conn.execute(
            "select * from publications where run_id=? and kind=? "
            "and superseded_by is null and retracted_by is null order by sequence asc",
            (run_id, kind),
        ).fetchall()
        for row in prior_rows:
            existing_pub = _normalize(row, "publications")
            existing_files = json.loads(existing_pub["files_json"])
            existing_details = None
            if existing_pub["detail_path"] and Path(existing_pub["detail_path"]).is_file():
                try:
                    existing_details = Path(existing_pub["detail_path"]).read_text(encoding="utf-8")
                except OSError:
                    existing_details = None
            existing_fp = _note_echo_fingerprint(
                kind,
                existing_pub["summary"],
                existing_files,
                existing_pub.get("evidence"),
                existing_details,
                existing_pub.get("limitations"),
            )
            if existing_fp == fp:
                sequence = self._event(
                    conn,
                    run_id,
                    payload["agent_id"],
                    "publication_echo_folded",
                    {
                        "duplicate_of": existing_pub["publication_id"],
                        "kind": kind,
                        "fingerprint": fp,
                        "summary": payload["summary"][:300],
                    },
                )
                return {
                    "publication_id": existing_pub["publication_id"],
                    "duplicate_of": existing_pub["publication_id"],
                    "echo_folded": True,
                    "fingerprint": fp,
                    "sequence": sequence,
                    "files": existing_files,
                    "detail_path": existing_pub["detail_path"],
                }
        return None

    def _known_coverage(self, conn, run_id: str) -> dict:
        task_cols = self._table_columns(conn, "tasks")
        pub_cols = self._table_columns(conn, "publications")
        merge_select = "merge_commit" if "merge_commit" in task_cols else "NULL as merge_commit"
        done_rows = conn.execute(
            f"select task_id, title, {merge_select} from tasks where run_id=? and state='done' "
            "order by created_ns desc limit 15",
            (run_id,),
        ).fetchall()
        fail_rows = conn.execute(
            "select publication_id, summary from publications where run_id=? and kind='FAIL' "
            "order by sequence desc limit 10",
            (run_id,),
        ).fetchall()
        active_clauses: list[str] = []
        inactive_clauses: list[str] = []
        if "superseded_by" in pub_cols:
            active_clauses.append("superseded_by is null")
            inactive_clauses.append("superseded_by is not null")
        if "retracted_by" in pub_cols:
            active_clauses.append("retracted_by is null")
            inactive_clauses.append("retracted_by is not null")
        active_sql = (" and " + " and ".join(active_clauses)) if active_clauses else ""
        fact_count = conn.execute(
            f"select count(*) from publications where run_id=? and kind='FACT'{active_sql}",
            (run_id,),
        ).fetchone()[0]
        curated_inactive = (
            conn.execute(
                f"select count(*) from publications where run_id=? and ({' or '.join(inactive_clauses)})",
                (run_id,),
            ).fetchone()[0]
            if inactive_clauses
            else 0
        )
        folded_echo_count = conn.execute(
            "select count(*) from events where run_id=? and kind='publication_echo_folded'",
            (run_id,),
        ).fetchone()[0]
        return {
            "completed_tasks": [
                {"task_id": r["task_id"], "title": r["title"][:160], "merge_commit": r["merge_commit"]}
                for r in done_rows
            ],
            "falsified_fails": [
                {"publication_id": r["publication_id"], "summary": r["summary"][:180]}
                for r in fail_rows
            ],
            "fact_count": fact_count,
            "curated_inactive_count": curated_inactive,
            "folded_echo_count": folded_echo_count,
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
        worker = self.worker(run_id, payload["agent_id"])
        if worker["status"] in TERMINAL_WORKERS:
            raise ValueError("Ended worker cannot publish notes or complete tasks")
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
                current_worker = self._worker(conn, run_id, payload["agent_id"])
                if current_worker["status"] in TERMINAL_WORKERS:
                    raise ValueError("Ended worker cannot publish notes or complete tasks")
                task = self._task(conn, run_id, payload["task_id"]) if payload.get("task_id") else None
                target_task = (
                    self._task(conn, run_id, payload["target_task_id"])
                    if payload.get("target_task_id")
                    else None
                )
                if payload.get("target_agent_id"):
                    self._worker(conn, run_id, payload["target_agent_id"])
                if kind == "SUGGESTION":
                    for candidate in (target_task, task):
                        if candidate is not None and candidate["state"] == "claimed" and candidate["owner"] == payload["agent_id"]:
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
                supersedes_id = payload.get("supersedes")
                if supersedes_id is not None:
                    if payload["op"] != "note" or kind not in _CURATABLE_PUBLICATION_KINDS:
                        raise ValueError("supersedes is restricted to FACT and BLOCKED notes; FAIL/DONE are immutable tombstones")
                    prior_row = conn.execute(
                        "select * from publications where run_id=? and publication_id=?",
                        (run_id, supersedes_id),
                    ).fetchone()
                    if not prior_row:
                        raise ValueError("Unknown supersedes publication_id in this run")
                    prior_pub = _normalize(prior_row, "publications")
                    if prior_pub["kind"] not in _CURATABLE_PUBLICATION_KINDS:
                        raise ValueError(f"Cannot supersede immutable {prior_pub['kind']} publication; post a new scoped FACT citing it instead")
                    if prior_pub["kind"] != kind:
                        raise ValueError(f"supersedes kind mismatch: cannot supersede {prior_pub['kind']} with {kind}")
                    if prior_pub["superseded_by"] is not None or prior_pub["retracted_by"] is not None:
                        raise ValueError("Target publication is already superseded or retracted")
                if (
                    current_run.get("mode") == "hard"
                    and payload["op"] == "note"
                    and kind in {"FACT", "FAIL"}
                    and supersedes_id is None
                ):
                    folded = self._fold_hard_note_echo(conn, run_id, kind, payload, frozen)
                    if folded is not None:
                        return folded
                result = self._insert_publication(conn, run_id, publication_id, payload, frozen)
                if supersedes_id is not None:
                    conn.execute(
                        "update publications set superseded_by=? where run_id=? and publication_id=?",
                        (publication_id, run_id, supersedes_id),
                    )
                    self._event(
                        conn,
                        run_id,
                        payload["agent_id"],
                        "publication_superseded",
                        {
                            "superseded_publication_id": supersedes_id,
                            "replaced_by_publication_id": publication_id,
                            "kind": kind,
                        },
                    )
                    result["superseded_publication_id"] = supersedes_id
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
            pub = _normalize(row, "publications")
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

    def retract_publication(self, run_id: str, request_id: str, payload: dict) -> dict:
        """Soft-retract an active FACT or BLOCKED note from default active views while keeping audit history immutable."""
        def execute(conn):
            worker = self._worker(conn, run_id, payload["agent_id"])
            if worker["status"] in TERMINAL_WORKERS:
                raise ValueError("Ended worker cannot retract publications")
            row = conn.execute(
                "select * from publications where run_id=? and publication_id=?",
                (run_id, payload["publication_id"]),
            ).fetchone()
            if not row:
                raise ValueError("Unknown publication_id in this run")
            pub = _normalize(row, "publications")
            if pub["kind"] not in _CURATABLE_PUBLICATION_KINDS:
                raise ValueError(
                    f"Cannot retract immutable {pub['kind']} publication; only FACT and BLOCKED notes can be retracted"
                )
            if pub["superseded_by"] is not None or pub["retracted_by"] is not None:
                raise ValueError("Publication is already superseded or retracted")
            reason = payload.get("reason", "")
            conn.execute(
                "update publications set retracted_by=?, retraction_reason=? where run_id=? and publication_id=?",
                (payload["agent_id"], reason, run_id, payload["publication_id"]),
            )
            sequence = self._event(
                conn,
                run_id,
                payload["agent_id"],
                "publication_retracted",
                {
                    "publication_id": payload["publication_id"],
                    "kind": pub["kind"],
                    "reason": reason[:300],
                },
            )
            return {
                "publication_id": payload["publication_id"],
                "kind": pub["kind"],
                "retracted_by": payload["agent_id"],
                "retraction_reason": reason,
                "sequence": sequence,
            }

        return self.mutate(run_id, request_id, "update", payload, execute)

    def request_recruit(self, run_id: str, request_id: str, payload: dict) -> dict:
        """Record an idempotent peer recruitment ticket for deterministic supervisor draining."""
        def execute(conn):
            run = self._run(conn, run_id)
            if run.get("phase", "exploring") != "exploring":
                raise ValueError(f"Cannot recruit teammates while run phase is {run.get('phase')!r}")
            worker = self._worker(conn, run_id, payload["agent_id"])
            if worker["status"] in TERMINAL_WORKERS:
                raise ValueError("Ended worker cannot recruit teammates")
            task_id = payload.get("task_id")
            if task_id is not None:
                task = self._task(conn, run_id, task_id)
                if task["state"] != "queued":
                    raise ValueError(f"Cannot recruit for a task in state {task['state']!r}; task must be queued")
            priority = payload.get("priority", "normal")
            ticket_id = identity("recruit")
            now_ns = time.time_ns()
            conn.execute(
                "insert into recruit_tickets("
                "ticket_id,run_id,recruiter_agent_id,task_id,handoff_note,priority,state,created_ns"
                ") values(?,?,?,?,?,?,?,?)",
                (ticket_id, run_id, payload["agent_id"], task_id, payload["handoff_note"], priority, "open", now_ns),
            )
            sequence = self._event(
                conn,
                run_id,
                payload["agent_id"],
                "recruit_requested",
                {
                    "ticket_id": ticket_id,
                    "task_id": task_id,
                    "priority": priority,
                    "handoff_note": payload["handoff_note"][:300],
                },
            )
            return {
                "ticket_id": ticket_id,
                "recruiter_agent_id": payload["agent_id"],
                "task_id": task_id,
                "priority": priority,
                "state": "open",
                "sequence": sequence,
            }

        return self.mutate(run_id, request_id, "update", payload, execute)

    def claim_recruit(self, run_id: str, request_id: str, payload: dict) -> dict:
        """Atomically expire stale recruit tickets and assign the next valid open ticket to assigned_agent_id."""
        def execute(conn):
            run = self._run(conn, run_id)
            if run.get("phase", "exploring") != "exploring":
                raise ValueError(f"Cannot claim recruit tickets while run phase is {run.get('phase')!r}")
            assigned_agent_id = payload["assigned_agent_id"]
            now_ns = time.time_ns()
            conn.execute(
                "update recruit_tickets set state='expired' "
                "where run_id=? and state='open' and task_id is not null and exists ("
                "  select 1 from tasks t where t.run_id=recruit_tickets.run_id "
                "  and t.task_id=recruit_tickets.task_id and t.state!='queued'"
                ")",
                (run_id,),
            )
            row = conn.execute(
                "select * from recruit_tickets where run_id=? and state='open' "
                "order by case when priority='urgent' then 0 else 1 end, created_ns asc limit 1",
                (run_id,),
            ).fetchone()
            if not row:
                return {"claimed": False, "ticket": None}
            ticket = dict(row)
            conn.execute(
                "update recruit_tickets set state='assigned', assigned_agent_id=?, assigned_ns=? "
                "where ticket_id=?",
                (assigned_agent_id, now_ns, ticket["ticket_id"]),
            )
            sequence = self._event(
                conn,
                run_id,
                "parent",
                "recruit_assigned",
                {
                    "ticket_id": ticket["ticket_id"],
                    "recruiter_agent_id": ticket["recruiter_agent_id"],
                    "assigned_agent_id": assigned_agent_id,
                    "task_id": ticket["task_id"],
                },
            )
            ticket.update(state="assigned", assigned_agent_id=assigned_agent_id, assigned_ns=now_ns)
            return {"claimed": True, "ticket": ticket, "sequence": sequence}

        return self.mutate(run_id, request_id, "update", payload, execute)

    @staticmethod
    def _is_active_publication(pub: dict) -> bool:
        kind = pub["kind"]
        if kind in {"FAIL", "DONE"}:
            return True
        if kind == "SUGGESTION":
            return pub.get("resolved_by") is None
        return pub.get("superseded_by") is None and pub.get("retracted_by") is None

    def search_publications(
        self,
        run_id: str,
        *,
        query: str | None = None,
        kind: str | None = None,
        limit: int = 20,
        include_inactive: bool = False,
    ) -> dict:
        """Read-only KV-cache-safe publication search over active views plus immutable FAIL/DONE tombstones."""
        tokens = [tok for tok in re.split(r"\s+", (query or "").strip().lower()) if tok]
        with self.connect() as conn:
            self._run(conn, run_id)
            pub_cols = self._table_columns(conn, "publications")
            sql = "select * from publications where run_id=?"
            params: list[Any] = [run_id]
            if kind is not None:
                sql += " and kind=?"
                params.append(kind)
            if not include_inactive:
                sug_clause = "kind='SUGGESTION' and resolved_by is null" if "resolved_by" in pub_cols else "kind='SUGGESTION'"
                cur_conds = ["kind in ('FACT', 'BLOCKED')"]
                if "superseded_by" in pub_cols:
                    cur_conds.append("superseded_by is null")
                if "retracted_by" in pub_cols:
                    cur_conds.append("retracted_by is null")
                cur_clause = " and ".join(cur_conds)
                sql += f" and (kind in ('FAIL', 'DONE') or ({sug_clause}) or ({cur_clause}))"
            sql += " order by sequence desc"
            rows = conn.execute(sql, params).fetchall()

        matches: list[dict[str, Any]] = []
        for row in rows:
            pub = _normalize(row, "publications")
            if tokens:
                haystack_parts = [
                    str(pub.get("summary") or ""),
                    str(pub.get("limitations") or ""),
                    str(pub.get("evidence") or ""),
                    str(pub.get("task_id") or ""),
                ]
                detail_path = pub.get("detail_path")
                if detail_path and Path(detail_path).is_file():
                    try:
                        with Path(detail_path).open("r", encoding="utf-8", errors="replace") as fh:
                            haystack_parts.append(fh.read(16384))
                    except OSError:
                        pass
                haystack = " ".join(haystack_parts).lower()
                if not all(tok in haystack for tok in tokens):
                    continue
            files = json.loads(pub.get("files_json") or "[]")
            matches.append({
                "publication_id": pub["publication_id"],
                "sequence": pub["sequence"],
                "kind": pub["kind"],
                "agent_id": pub["agent_id"],
                "task_id": pub.get("task_id"),
                "summary": pub["summary"],
                "limitations": pub.get("limitations", ""),
                "evidence": pub.get("evidence"),
                "superseded_by": pub.get("superseded_by"),
                "retracted_by": pub.get("retracted_by"),
                "resolved_by": pub.get("resolved_by"),
                "active": self._is_active_publication(pub),
                "has_details": bool(pub.get("detail_path")),
                "files": [f["name"] for f in files],
            })
        return {
            "run_id": run_id,
            "query": query or "",
            "kind": kind,
            "include_inactive": bool(include_inactive),
            "total_matches": len(matches),
            "matches": matches[:limit],
        }

    def retire(self, run_id: str, request_id: str, payload: dict) -> dict:
        def execute(conn):
            worker = self._worker(conn, run_id, payload["agent_id"])
            if worker["status"] in TERMINAL_WORKERS:
                raise ValueError("Ended worker cannot retire")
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
        return [dict(row) for row in rows]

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
            pub = _normalize(row, "publications")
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
        if not self._table_exists(conn, "task_dependencies"):
            rows = conn.execute(
                "select task_id from tasks where run_id=? and state='queued' order by created_ns limit ?",
                (run_id, limit),
            ).fetchall()
            return [row[0] for row in rows]
        rows = conn.execute(
            "select t.task_id from tasks t where t.run_id=? and t.state='queued' "
            "and not exists ("
            "  select 1 from task_dependencies d "
            "  join tasks p on p.task_id=d.prerequisite_id "
            "  where d.task_id=t.task_id and p.state!='done'"
            ") order by t.created_ns limit ?",
            (run_id, limit),
        ).fetchall()
        return [row[0] for row in rows]

    def _ready_task_count(self, conn, run_id: str) -> int:
        if not self._table_exists(conn, "task_dependencies"):
            row = conn.execute(
                "select count(*) from tasks where run_id=? and state='queued'",
                (run_id,),
            ).fetchone()
            return int(row[0]) if row else 0
        row = conn.execute(
            "select count(*) from tasks t where t.run_id=? and t.state='queued' "
            "and not exists ("
            "  select 1 from task_dependencies d "
            "  join tasks p on p.task_id=d.prerequisite_id "
            "  where d.task_id=t.task_id and p.state!='done'"
            ")",
            (run_id,),
        ).fetchone()
        return int(row[0]) if row else 0

    def _open_recruit_tickets(self, conn, run_id: str) -> list[dict]:
        if not self._table_exists(conn, "recruit_tickets"):
            return []
        rows = conn.execute(
            "select rt.ticket_id, rt.recruiter_agent_id, rt.task_id, rt.handoff_note, rt.priority, rt.created_ns "
            "from recruit_tickets rt "
            "left join tasks t on t.task_id=rt.task_id and t.run_id=rt.run_id "
            "where rt.run_id=? and rt.state='open' and (rt.task_id is null or t.state='queued') "
            "order by case when rt.priority='urgent' then 0 else 1 end, rt.created_ns asc limit 20",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _contention_alerts(
        self,
        conn,
        run_id: str,
        *,
        window_events: int = _CONTENTION_WINDOW_EVENTS,
        min_colliding_peers: int = _CONTENTION_MIN_PEERS,
    ) -> list[dict]:
        limit_n = max(1, int(window_events))
        rows = conn.execute(
            "select sequence, actor, payload_json from ("
            "  select sequence, actor, payload_json, kind from events "
            "  where run_id=? order by sequence desc limit ?"
            ") where kind='merge_needs_rebase' order by sequence asc",
            (run_id, limit_n),
        ).fetchall()
        by_path: dict[str, dict[str, Any]] = {}
        for row in rows:
            data = _load_json_dict(row["payload_json"])
            actor = str(data.get("agent_id") or row["actor"] or "")
            conflicts = set(data.get("conflicting_files") or [])
            overlaps = set(data.get("overlapping_files") or []) | conflicts
            for path in overlaps:
                if not isinstance(path, str) or not path.strip():
                    continue
                if Path(path).name in _LOCKFILE_NAMES:
                    continue
                entry = by_path.setdefault(
                    path,
                    {"peers": set(), "collisions": 0, "content_conflicts": 0, "last_seq": 0},
                )
                if actor:
                    entry["peers"].add(actor)
                entry["collisions"] += 1
                if path in conflicts:
                    entry["content_conflicts"] += 1
                entry["last_seq"] = max(entry["last_seq"], int(row["sequence"]))
        alerts: list[dict[str, Any]] = []
        for path, info in sorted(by_path.items(), key=lambda kv: (-kv[1]["content_conflicts"], -kv[1]["collisions"], kv[0])):
            if len(info["peers"]) < min_colliding_peers:
                continue
            peers = sorted(info["peers"])
            alerts.append({
                "path": path,
                "colliding_peers": peers,
                "collision_count": info["collisions"],
                "content_conflict_count": info["content_conflicts"],
                "last_seq": info["last_seq"],
                "recommendation": (
                    f"Hot-file contention on `{path}` ({len(peers)} colliding peers). "
                    "Check if it is an extensible hub—if so, reserve one dedicated refactor task via op='reserve' "
                    "to extract a decoupled seam/plugin interface so teammates can add extensions in parallel; "
                    "if it is an indivisible core file, coordinate edits sequentially."
                ),
            })
        return alerts[:10]

    def _effort_summary(self, conn, run_id: str, run: dict) -> dict:
        workers = [
            _normalize(row, "workers")
            for row in conn.execute("select * from workers where run_id=? order by rowid", (run_id,))
        ]
        events = [
            dict(row)
            for row in conn.execute(
                "select sequence, actor, kind, payload_json, created_ns from events where run_id=? order by sequence",
                (run_id,),
            )
        ]
        last_event_ns = max((ev["created_ns"] for ev in events if isinstance(ev.get("created_ns"), int)), default=None)
        if run.get("status") == "active":
            now_ns = time.time_ns()
            run_end_ns = max(now_ns, last_event_ns) if last_event_ns is not None else now_ns
        else:
            run_end_ns = last_event_ns
        return summarize_gestalt_effort(
            workers,
            events,
            run_created_ns=run.get("created_ns"),
            run_end_ns=run_end_ns,
            worker_count=run.get("worker_count"),
        )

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
        new_peer_failures = [dict(row, summary=row["summary"][:300]) for row in fail_rows]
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
            "contention_alerts": self._contention_alerts(conn, run_id),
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
            task = _normalize(row, "tasks")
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
                _normalize(row, "workers")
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
                _normalize(row, "tasks")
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
            placeholders = ",".join("?" for _ in TERMINAL_WORKERS)
            active_slots = conn.execute(
                f"select count(distinct ordinal) from workers where run_id=? "
                f"and status not in ({placeholders})",
                (run_id, *sorted(TERMINAL_WORKERS)),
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
            open_recruits = self._open_recruit_tickets(conn, run_id) if run.get("mode") == "hard" else []
            generation_stats = {
                "worker_count": run["worker_count"],
                "active_slots": active_slots,
                "total_prepared": worker_total,
                "max_total_workers": config.get("max_total_workers", run["worker_count"]),
                "completed_tasks": counts.get("done", 0),
                "open_tasks": counts.get("queued", 0) + counts.get("claimed", 0),
                "ready_tasks": self._ready_task_count(conn, run_id),
                "merged_commits": max(merged_from_tasks, merged_from_events),
                "open_recruit_count": len(open_recruits),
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
                "ready_task_ids": (
                    worker_alerts["ready_task_ids"]
                    if worker_alerts is not None
                    else self._ready_task_ids(conn, run_id)
                ),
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
            if run.get("mode") == "hard":
                result["known_coverage"] = self._known_coverage(conn, run_id)
                result["contention_alerts"] = (
                    worker_alerts["contention_alerts"]
                    if worker_alerts is not None
                    else self._contention_alerts(conn, run_id)
                )
                result["open_recruit_tickets"] = open_recruits
                result["effort_summary"] = self._effort_summary(conn, run_id, run)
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

    def update_worker_metadata(self, run_id: str, agent_id: str, patch: dict) -> dict:
        if not isinstance(patch, dict):
            raise ValueError("metadata patch must be a JSON object")
        with self.connect(write=True) as conn:
            self._run(conn, run_id)
            worker = self._worker(conn, run_id, agent_id)
            merged = {**_load_json_dict(worker.get("metadata_json")), **patch}
            conn.execute(
                "update workers set metadata_json=? where run_id=? and agent_id=?",
                (canonical(merged), run_id, agent_id),
            )
            return merged

    def record_relay_eval(
        self,
        run_id: str,
        *,
        agent_id: str,
        slot_idx: int,
        wave: int,
        score: float,
        keep_hash: str,
        duration_ms: int,
        candidate_dir: str | None,
        snapshot_dir: str,
        direction: str,
        diversity_top_m: int,
        exact_keep_digest: str | None = None,
        defer_promotion: bool = False,
    ) -> dict:
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
            raise ValueError("Relay evaluation score must be finite")
        score_f = float(score)
        keep_hash_s = str(keep_hash)
        eval_id = identity("eval")
        now_ns = time.time_ns()
        pruned_dirs: list[str] = []

        with self.connect(write=True) as conn:
            run = self._run(conn, run_id)
            if run["status"] != "active":
                raise ValueError("Run is finished; open a new run for new work")
            self._worker(conn, run_id, agent_id)
            config = json.loads(run.get("config_json") or "{}")
            eff_dir = direction or str(config.get("direction", "minimize"))
            eff_top_m = max(1, int(diversity_top_m or config.get("diversity_top_m", 2)))

            prev_leg_rows = conn.execute(
                "select score from relay_evals where run_id=? and agent_id=?",
                (run_id, agent_id),
            ).fetchall()
            if not prev_leg_rows:
                improved_leg = True
            else:
                prev_scores = [float(row[0]) for row in prev_leg_rows]
                leg_best = min(prev_scores) if eff_dir == "minimize" else max(prev_scores)
                improved_leg = _is_better_score(score_f, leg_best, eff_dir)

            incumbent_raw = config.get("incumbent_score", config.get("baseline_score"))
            beats_incumbent = incumbent_raw is None or _is_better_score(score_f, float(incumbent_raw), eff_dir)
            improved_global = bool(beats_incumbent and not defer_promotion)

            conn.execute(
                "insert into relay_evals("
                "eval_id,run_id,agent_id,slot_idx,wave,score,keep_hash,exact_keep_digest,"
                "improved_leg,improved_global,duration_ms,candidate_dir,created_ns"
                ") values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eval_id,
                    run_id,
                    agent_id,
                    int(slot_idx),
                    int(wave),
                    score_f,
                    keep_hash_s,
                    str(exact_keep_digest) if exact_keep_digest is not None else None,
                    1 if improved_leg else 0,
                    1 if improved_global else 0,
                    int(duration_ms),
                    candidate_dir,
                    now_ns,
                ),
            )

            updated_cand = False
            if not (beats_incumbent and defer_promotion):
                existing_cand = conn.execute(
                    "select score from relay_candidates where run_id=? and keep_hash=?",
                    (run_id, keep_hash_s),
                ).fetchone()
                updated_cand = existing_cand is None or _is_better_score(score_f, float(existing_cand[0]), eff_dir)
                if updated_cand:
                    conn.execute(
                        "insert or replace into relay_candidates("
                        "run_id,keep_hash,score,agent_id,slot_idx,wave,snapshot_dir,created_ns"
                        ") values(?,?,?,?,?,?,?,?)",
                        (
                            run_id,
                            keep_hash_s,
                            score_f,
                            agent_id,
                            int(slot_idx),
                            int(wave),
                            str(snapshot_dir),
                            now_ns,
                        ),
                    )

            if improved_global:
                config["incumbent_score"] = score_f
                config["incumbent_agent_id"] = agent_id
                config["incumbent_hash"] = keep_hash_s
                if exact_keep_digest is not None:
                    config["incumbent_exact_digest"] = str(exact_keep_digest)
                else:
                    config.pop("incumbent_exact_digest", None)
                config["pool_consecutive_stalls"] = 0
                config.pop("screening_lead", None)
                conn.execute(
                    "update runs set config_json=? where run_id=?",
                    (canonical(config), run_id),
                )
                self._event(
                    conn,
                    run_id,
                    agent_id,
                    "relay_incumbent",
                    {
                        "eval_id": eval_id,
                        "agent_id": agent_id,
                        "score": score_f,
                        "keep_hash": keep_hash_s,
                    },
                )
            elif beats_incumbent and defer_promotion:
                config["screening_lead"] = {
                    "eval_id": eval_id,
                    "agent_id": agent_id,
                    "score": score_f,
                    "keep_hash": keep_hash_s,
                    "exact_keep_digest": str(exact_keep_digest) if exact_keep_digest is not None else None,
                }
                conn.execute(
                    "update runs set config_json=? where run_id=?",
                    (canonical(config), run_id),
                )
                self._event(
                    conn,
                    run_id,
                    agent_id,
                    "relay_screening_lead",
                    {
                        "eval_id": eval_id,
                        "agent_id": agent_id,
                        "score": score_f,
                        "keep_hash": keep_hash_s,
                    },
                )

            incumbent_hash = config.get("incumbent_hash")
            keep_limit = max(eff_top_m * 3, 12)
            order = "asc" if eff_dir == "minimize" else "desc"
            all_cands = conn.execute(
                f"select keep_hash, snapshot_dir from relay_candidates "
                f"where run_id=? order by score {order}, created_ns asc",
                (run_id,),
            ).fetchall()
            if len(all_cands) > keep_limit:
                protected = {row[0] for row in all_cands[:keep_limit]}
                protected.update(row[0] for row in all_cands[:eff_top_m])
                if incumbent_hash:
                    protected.add(str(incumbent_hash))
                for row in all_cands[keep_limit:]:
                    cand_hash, cand_snap = row[0], row[1]
                    if cand_hash in protected:
                        continue
                    conn.execute(
                        "delete from relay_candidates where run_id=? and keep_hash=?",
                        (run_id, cand_hash),
                    )
                    if cand_snap:
                        pruned_dirs.append(str(cand_snap))

            return {
                "eval_id": eval_id,
                "score": score_f,
                "keep_hash": keep_hash_s,
                "improved_leg": bool(improved_leg),
                "beats_incumbent": bool(beats_incumbent),
                "deferred_promotion": bool(beats_incumbent and defer_promotion),
                "improved_global": bool(improved_global),
                "incumbent_score": config.get("incumbent_score"),
                "incumbent_hash": config.get("incumbent_hash"),
                "incumbent_agent_id": config.get("incumbent_agent_id"),
                "pruned_snapshot_dirs": pruned_dirs,
                "updated_candidate_snapshot": bool(updated_cand and str(snapshot_dir) not in pruned_dirs),
            }

    @staticmethod
    def _matches_relay_digest(
        row_keep_hash: Any,
        row_exact_digest: Any,
        target_keep_hash: str,
        target_exact_digest: str | None,
    ) -> bool:
        row_exact = str(row_exact_digest) if row_exact_digest else None
        target_exact = str(target_exact_digest) if target_exact_digest else None
        if target_exact is not None and row_exact is not None:
            return row_exact == target_exact
        return bool(target_keep_hash) and str(row_keep_hash) == target_keep_hash

    @staticmethod
    def _relay_pair_observations(
        conn: sqlite3.Connection,
        run_id: str,
        config: dict[str, Any],
        keep_hash: str,
        exact_keep_digest: str | None,
    ) -> tuple[list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
        if not GestaltStore._table_exists(conn, "relay_evals"):
            rows: list[Any] = []
        else:
            eval_cols = GestaltStore._table_columns(conn, "relay_evals")
            digest_col = "exact_keep_digest" if "exact_keep_digest" in eval_cols else "NULL as exact_keep_digest"
            rows = conn.execute(
                f"select score, keep_hash, {digest_col} from relay_evals where run_id=?",
                (run_id,),
            ).fetchall()
        cand_obs = [
            {"score": float(r[0]), "code_digest": str(r[2] or r[1])}
            for r in rows
            if GestaltStore._matches_relay_digest(r[1], r[2], keep_hash, exact_keep_digest)
        ]
        inc_hash = str(config.get("incumbent_hash") or config.get("baseline_hash") or "")
        raw_inc_exact = config.get("incumbent_exact_digest")
        if raw_inc_exact:
            inc_exact: str | None = str(raw_inc_exact)
        elif config.get("incumbent_hash") in {None, config.get("baseline_hash")} and config.get("baseline_exact_digest"):
            inc_exact = str(config["baseline_exact_digest"])
        else:
            inc_exact = None
        inc_obs = [
            {"score": float(r[0]), "code_digest": str(r[2] or r[1])}
            for r in rows
            if GestaltStore._matches_relay_digest(r[1], r[2], inc_hash, inc_exact)
        ]
        if not inc_obs and (config.get("incumbent_score") is not None or config.get("baseline_score") is not None):
            inc_score = float(config.get("incumbent_score", config.get("baseline_score", 0.0)))
            inc_obs = [{"score": inc_score, "code_digest": str(inc_exact or inc_hash or "baseline")}]
        return rows, cand_obs, inc_obs

    def relay_pair_deterministic(self, run_id: str, keep_hash: str, exact_keep_digest: str | None) -> bool:
        """Check whether both candidate and incumbent already have >=2 identical deterministic evals."""
        with self.connect() as conn:
            run = self._run(conn, run_id)
            config = json.loads(run.get("config_json") or "{}")
            if not (config.get("incumbent_hash") or config.get("baseline_hash")):
                return False
            _, cand_obs, inc_obs = self._relay_pair_observations(conn, run_id, config, keep_hash, exact_keep_digest)
            return deduplicate_observations(cand_obs)[1] and deduplicate_observations(inc_obs)[1]

    def confirm_relay_promotion(
        self,
        run_id: str,
        *,
        agent_id: str,
        slot_idx: int,
        wave: int,
        keep_hash: str,
        exact_keep_digest: str | None,
        confirm_results: list[dict[str, Any]],
        snapshot_dir: str,
        direction: str,
    ) -> dict:
        """Record fresh confirmation evals and decide screening_lead -> confirmed_incumbent promotion."""
        validated_confirm: list[tuple[float, int]] = []
        for item in confirm_results:
            if not isinstance(item, dict) or "score" not in item:
                raise ValueError("Confirmation result must be an object with a finite score")
            raw_sc = item["score"]
            if isinstance(raw_sc, bool) or not isinstance(raw_sc, (int, float)):
                raise ValueError("Confirmation evaluation score must be finite")
            sc_f = float(raw_sc)
            if not math.isfinite(sc_f):
                raise ValueError("Confirmation evaluation score must be finite")
            raw_dur = item.get("duration_ms", 0)
            if isinstance(raw_dur, bool):
                raise ValueError("Confirmation duration_ms must be an integer")
            validated_confirm.append((sc_f, int(raw_dur)))
        keep_hash_s = str(keep_hash)
        exact_digest_s = str(exact_keep_digest) if exact_keep_digest is not None else None
        now_ns = time.time_ns()
        with self.connect(write=True) as conn:
            run = self._run(conn, run_id)
            if run["status"] != "active":
                raise ValueError("Run is finished; open a new run for new work")
            self._worker(conn, run_id, agent_id)
            config = json.loads(run.get("config_json") or "{}")
            eff_dir = direction or str(config.get("direction", "minimize"))
            gate_cfg = config.get("promotion_gate") or {}
            last_eval_id: str | None = None
            fresh_obs: list[dict[str, Any]] = []
            for idx, (sc, dur_ms) in enumerate(validated_confirm):
                eid = identity("eval")
                last_eval_id = eid
                conn.execute(
                    "insert into relay_evals("
                    "eval_id,run_id,agent_id,slot_idx,wave,score,keep_hash,exact_keep_digest,"
                    "improved_leg,improved_global,duration_ms,candidate_dir,created_ns"
                    ") values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        eid,
                        run_id,
                        agent_id,
                        int(slot_idx),
                        int(wave),
                        sc,
                        keep_hash_s,
                        exact_digest_s,
                        0,
                        0,
                        dur_ms,
                        None,
                        now_ns + idx + 1,
                    ),
                )
                fresh_obs.append({"score": sc, "code_digest": str(exact_digest_s or keep_hash_s)})

            all_rows, cand_obs, inc_obs = self._relay_pair_observations(conn, run_id, config, keep_hash_s, exact_digest_s)
            grouped: dict[str, list[dict[str, Any]]] = {}
            for r in all_rows:
                key = str(r[2] or r[1])
                grouped.setdefault(key, []).append({"score": float(r[0]), "code_digest": key})
            sigma = pooled_within_sd([
                [obs["score"] for obs in deduplicate_observations(items)[0]]
                for items in grouped.values()
            ])
            if not inc_obs:
                inc_obs = [{"score": 0.0, "code_digest": "baseline"}]

            decision = evaluate_promotion(
                cand_obs,
                inc_obs,
                direction=eff_dir,
                pooled_sd=sigma,
                prior_spread=float(gate_cfg.get("prior_spread", 0.0)),
                se_floor=float(gate_cfg.get("se_floor", 1e-9)),
                min_se_multiple=float(gate_cfg.get("min_se_multiple", 1.0)),
                require_confirmation=True,
                fresh_obs=fresh_obs if fresh_obs else None,
            )
            decision_status = decision["status"]
            if (
                decision_status == "stage_screening_lead"
                and not fresh_obs
                and decision.get("deterministic_candidate")
                and decision.get("deterministic_incumbent")
                and not decision.get("clears_se")
            ):
                decision = {
                    **decision,
                    "status": "reject",
                    "reasons": ["gain_within_se"],
                    "confirmation_skipped_reason": "deterministic_verified",
                }
                decision_status = "reject"
            promoted = decision_status == "promote"
            config["last_promotion_decision"] = decision
            if promoted:
                config.pop("screening_lead", None)
                confirmed_score = float(decision["candidate_mean"])
                config["incumbent_score"] = confirmed_score
                config["incumbent_agent_id"] = agent_id
                config["incumbent_hash"] = keep_hash_s
                if exact_digest_s is not None:
                    config["incumbent_exact_digest"] = exact_digest_s
                else:
                    config.pop("incumbent_exact_digest", None)
                config["pool_consecutive_stalls"] = 0
                if last_eval_id is not None:
                    conn.execute(
                        "update relay_evals set improved_global=1 where run_id=? and eval_id=?",
                        (run_id, last_eval_id),
                    )
                elif exact_digest_s is not None:
                    conn.execute(
                        "update relay_evals set improved_global=1 where run_id=? and eval_id=("
                        "select eval_id from relay_evals where run_id=? "
                        "and (exact_keep_digest=? or (exact_keep_digest is null and keep_hash=?)) "
                        "order by created_ns desc limit 1)",
                        (run_id, run_id, exact_digest_s, keep_hash_s),
                    )
                else:
                    conn.execute(
                        "update relay_evals set improved_global=1 where run_id=? and eval_id=("
                        "select eval_id from relay_evals where run_id=? and keep_hash=? order by created_ns desc limit 1)",
                        (run_id, run_id, keep_hash_s),
                    )
                conn.execute(
                    "insert or replace into relay_candidates("
                    "run_id,keep_hash,score,agent_id,slot_idx,wave,snapshot_dir,created_ns"
                    ") values(?,?,?,?,?,?,?,?)",
                    (run_id, keep_hash_s, confirmed_score, agent_id, int(slot_idx), int(wave), str(snapshot_dir), now_ns),
                )
                self._event(
                    conn,
                    run_id,
                    agent_id,
                    "relay_incumbent",
                    {
                        "agent_id": agent_id,
                        "score": confirmed_score,
                        "keep_hash": keep_hash_s,
                        "promotion_decision": decision,
                    },
                )
            elif decision_status == "stage_screening_lead":
                existing_lead = config.get("screening_lead")
                lead_eval_id = (
                    existing_lead.get("eval_id")
                    if isinstance(existing_lead, dict) and existing_lead.get("keep_hash") == keep_hash_s
                    else last_eval_id
                )
                config["screening_lead"] = {
                    "eval_id": lead_eval_id,
                    "agent_id": agent_id,
                    "score": float(decision["candidate_mean"]),
                    "keep_hash": keep_hash_s,
                    "exact_keep_digest": exact_digest_s,
                }
            else:
                config.pop("screening_lead", None)
                if keep_hash_s != config.get("incumbent_hash"):
                    rejected_mean = float(decision["candidate_mean"])
                    inc_raw = config.get("incumbent_score", config.get("baseline_score"))
                    if inc_raw is not None and _is_better_score(rejected_mean, float(inc_raw), eff_dir):
                        conn.execute(
                            "delete from relay_candidates where run_id=? and keep_hash=?",
                            (run_id, keep_hash_s),
                        )
                    else:
                        conn.execute(
                            "update relay_candidates set score=? where run_id=? and keep_hash=?",
                            (rejected_mean, run_id, keep_hash_s),
                        )
                self._event(
                    conn,
                    run_id,
                    agent_id,
                    "relay_promotion_rejected",
                    {
                        "agent_id": agent_id,
                        "keep_hash": keep_hash_s,
                        "promotion_decision": decision,
                    },
                )
            conn.execute(
                "update runs set config_json=? where run_id=?",
                (canonical(config), run_id),
            )
            return {
                "promoted": promoted,
                "decision": decision,
                "incumbent_score": config.get("incumbent_score"),
                "incumbent_hash": config.get("incumbent_hash"),
                "incumbent_agent_id": config.get("incumbent_agent_id"),
            }

    def record_relay_leg_complete(
        self,
        run_id: str,
        *,
        agent_id: str,
        improved_global: bool,
        starting_score: float,
        stop_reason: str,
        metadata_patch: dict | None = None,
    ) -> dict:
        with self.connect(write=True) as conn:
            run = self._run(conn, run_id)
            if run["status"] != "active":
                raise ValueError("Run is finished; open a new run for new work")
            worker = self._worker(conn, run_id, agent_id)
            config = json.loads(run.get("config_json") or "{}")
            direction = str(config.get("direction", "minimize"))
            incumbent_raw = config.get("incumbent_score", config.get("baseline_score"))

            if improved_global:
                config["pool_consecutive_stalls"] = 0
            else:
                inc_improved_past_start = (
                    incumbent_raw is not None
                    and starting_score is not None
                    and not isinstance(starting_score, bool)
                    and math.isfinite(float(starting_score))
                    and _is_better_score(float(incumbent_raw), float(starting_score), direction)
                )
                if not inc_improved_past_start:
                    config["pool_consecutive_stalls"] = int(config.get("pool_consecutive_stalls", 0)) + 1

            conn.execute(
                "update runs set config_json=? where run_id=?",
                (canonical(config), run_id),
            )

            merged_meta = {
                **_load_json_dict(worker.get("metadata_json")),
                **(metadata_patch or {}),
                "stop_reason": stop_reason,
                "improved_global": bool(improved_global),
            }
            conn.execute(
                "update workers set metadata_json=?, retired_reason=coalesce(retired_reason, ?) "
                "where run_id=? and agent_id=?",
                (canonical(merged_meta), stop_reason, run_id, agent_id),
            )
            self._event(
                conn,
                run_id,
                agent_id,
                "relay_leg_completed",
                {
                    "agent_id": agent_id,
                    "stop_reason": stop_reason,
                    "improved_global": bool(improved_global),
                    "incumbent_score": incumbent_raw,
                    "pool_consecutive_stalls": int(config.get("pool_consecutive_stalls", 0)),
                },
            )
            result = {
                "agent_id": agent_id,
                "stop_reason": stop_reason,
                "improved_global": bool(improved_global),
                "incumbent_score": incumbent_raw,
                "pool_consecutive_stalls": int(config.get("pool_consecutive_stalls", 0)),
                "metadata": merged_meta,
            }
        self.refresh_index(run_id)
        return result

    def relay_summary(self, run_id: str) -> dict:
        with self.connect() as conn:
            run = self._run(conn, run_id)
            config = json.loads(run.get("config_json") or "{}")
            direction = str(config.get("direction", "minimize"))
            order = "asc" if direction == "minimize" else "desc"

            has_evals = self._table_exists(conn, "relay_evals")
            has_cands = self._table_exists(conn, "relay_candidates")

            eval_count = (
                int(conn.execute("select count(*) from relay_evals where run_id=?", (run_id,)).fetchone()[0])
                if has_evals
                else 0
            )
            top_candidates = (
                [
                    dict(row)
                    for row in conn.execute(
                        f"select keep_hash, score, agent_id, slot_idx, wave, snapshot_dir, created_ns "
                        f"from relay_candidates where run_id=? order by score {order}, created_ns asc limit 20",
                        (run_id,),
                    ).fetchall()
                ]
                if has_cands
                else []
            )
            recent_evals = (
                [
                    dict(row)
                    for row in conn.execute(
                        "select eval_id, agent_id, slot_idx, wave, score, keep_hash, "
                        "improved_leg, improved_global, duration_ms, candidate_dir, created_ns "
                        "from relay_evals where run_id=? order by created_ns desc limit 30",
                        (run_id,),
                    ).fetchall()
                ][::-1]
                if has_evals
                else []
            )

            score_history: list[float] = []
            baseline = config.get("baseline_score")
            if baseline is not None and not isinstance(baseline, bool) and math.isfinite(float(baseline)):
                score_history.append(float(baseline))
            if has_evals:
                inc_rows = conn.execute(
                    "select score from relay_evals where run_id=? and improved_global=1 order by created_ns asc",
                    (run_id,),
                ).fetchall()
                for row in inc_rows:
                    val = float(row[0])
                    if not score_history or abs(score_history[-1] - val) > _RELAY_SCORE_EPS:
                        score_history.append(val)
            incumbent = config.get("incumbent_score", baseline)
            if incumbent is not None and not isinstance(incumbent, bool) and math.isfinite(float(incumbent)):
                inc_f = float(incumbent)
                if not score_history or abs(score_history[-1] - inc_f) > _RELAY_SCORE_EPS:
                    score_history.append(inc_f)

            return {
                "run_id": run_id,
                "direction": direction,
                "unit": str(config.get("unit", "")),
                "baseline_score": baseline,
                "baseline_hash": config.get("baseline_hash"),
                "incumbent_score": incumbent,
                "incumbent_agent_id": config.get("incumbent_agent_id"),
                "incumbent_hash": config.get("incumbent_hash", config.get("baseline_hash")),
                "eval_count": eval_count,
                "pool_consecutive_stalls": int(config.get("pool_consecutive_stalls", 0)),
                "top_candidates": top_candidates,
                "recent_evals": recent_evals,
                "best_dir": config.get("best_dir"),
                "relay_dir": config.get("relay_dir"),
                "base_dir": config.get("base_dir"),
                "score_history": score_history,
                **(
                    {"screening_lead": config["screening_lead"]}
                    if config.get("screening_lead") is not None
                    else {}
                ),
                **(
                    {"last_promotion_decision": config["last_promotion_decision"]}
                    if config.get("last_promotion_decision") is not None
                    else {}
                ),
            }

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
                    _normalize(row, "workers")
                    for row in conn.execute("select * from workers where run_id=? order by rowid", (run_id,))
                ]
                publications = [
                    _normalize(row, "publications")
                    for row in conn.execute("select * from publications where run_id=? order by sequence", (run_id,))
                ]
                directives = (
                    [dict(row) for row in conn.execute("select * from directives where run_id=? order by sequence", (run_id,))]
                    if self._table_exists(conn, "directives")
                    else []
                )
                effort = self._effort_summary(conn, run_id, run)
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
                    "effort_summary": effort,
                },
            )
