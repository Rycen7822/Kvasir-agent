"""Behavioral contract tests for Gestalt-Work hard mode and local Git integration."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from kvasir_agent.api import call_tool

ROOT = Path(__file__).resolve().parents[1]
DELPHI_CLI = ROOT / "delphi" / "cli.py"

_GIT_STRIP_ENV = {
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_SUPER_PREFIX",
}


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_STRIP_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-C",
            str(repo),
            *args,
        ],
        check=check,
        capture_output=True,
        text=True,
        timeout=30,
        env=_clean_env(),
    )


def _init_temp_git_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _make_caller(project: Path, payload_dir: Path | None = None):
    io_dir = payload_dir if payload_dir is not None else project
    io_dir.mkdir(parents=True, exist_ok=True)
    counter = 0

    def invoke(action: str, payload: dict | None = None, **fields) -> dict:
        nonlocal counter
        counter += 1
        args = {"project": str(project), "workflow": "gestalt_work", "action": action, **fields}
        if action != "status":
            args.setdefault("request_id", f"req_{counter}")
        if payload is not None:
            path = io_dir / f"payload-{counter}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            args["input_path"] = str(path)
        return call_tool("ka_delphi", args)

    return invoke


def _open_hard_session(project: Path, payload_dir: Path, config: dict | None = None, goal: str = "Hard mode task"):
    raw = _make_caller(project, payload_dir)
    opened = raw("open", config, mode="hard", goal=goal, request_id="open_hard")
    assert opened["ok"], opened
    run_id = opened["run_id"]

    def call(action: str, payload: dict | None = None, **fields) -> dict:
        return raw(action, payload, run_id=run_id, **fields)

    return opened, call


def _run_gestalt_cli(project: Path, *args: str) -> tuple[int, dict]:
    state_dir = project / ".kvasir" / "delphi"
    proc = subprocess.run(
        [sys.executable, str(DELPHI_CLI), "--state-dir", str(state_dir), "gestalt-work", *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=_clean_env(),
    )
    assert proc.stdout.strip(), f"empty CLI stdout; stderr={proc.stderr}"
    return proc.returncode, json.loads(proc.stdout)


def test_hard_open_validation_defaults_fail_closed_and_git_bootstrap(tmp_path):
    io_dir = tmp_path / "inputs"
    non_git = tmp_path / "non-git-project"
    non_git.mkdir()
    invoke = _make_caller(non_git, io_dir)

    invalid_payloads = [
        {"worker_count": 1},
        {"worker_count": 9},
        {"worker_count": True},
        {"worker_count": 4, "max_total_workers": 3},
        {"max_total_workers": 33},
        {"stagger_seconds": -1},
        {"stagger_seconds": 121},
        {"quick_retire_seconds": -1},
        {"quick_retire_seconds": 1801},
        {"workspace_mode": "svn"},
        {"workspace_mode": "git"},
        {"verify_cmd": "x" * 501},
        {"reviewer_on_landing": "yes"},
        {"unknown_option": 1},
    ]
    for bad in invalid_payloads:
        res = invoke("open", bad, mode="hard", goal="Validate fail-closed")
        assert not res["ok"], f"Expected rejection for {bad}, got {res}"
    assert list(non_git.iterdir()) == []

    # Unborn-HEAD git repo also fails closed when workspace_mode="git" is requested.
    unborn = tmp_path / "unborn-git"
    unborn.mkdir()
    _git(unborn, "init")
    unborn_invoke = _make_caller(unborn, io_dir)
    res_unborn = unborn_invoke("open", {"workspace_mode": "git"}, mode="hard", goal="Unborn HEAD")
    assert not res_unborn["ok"]
    assert not (unborn / ".kvasir").exists()
    assert not (unborn / ".work").exists()

    # Defaults on non-git project auto-select workspace_mode="files".
    opened_files = invoke("open", mode="hard", goal="Files mode defaults", request_id="open_files")
    assert opened_files["ok"], opened_files
    assert opened_files["mode"] == "hard"
    assert opened_files["phase"] == "exploring"
    assert opened_files["worker_count"] == 4
    assert opened_files["config"] == {
        "worker_count": 4,
        "max_total_workers": 16,
        "stagger_seconds": 20,
        "quick_retire_seconds": 300,
        "workspace_mode": "files",
        "verify_cmd": None,
        "reviewer_on_landing": False,
    }
    assert Path(opened_files["workflow_script_path"]).stem == "hard_workflow"
    assert opened_files["workflow_args"] == {
        "kvasir_root": str(ROOT),
        "project": str(non_git.resolve()),
        "run_id": opened_files["run_id"],
    }
    assert "integration_repo" not in opened_files

    # Real git repo auto-detects workspace_mode="git", initializes bare integration.git,
    # leaves project working tree untouched, and supports >4 slots without directions IndexError.
    git_proj = tmp_path / "git-project"
    head_sha = _init_temp_git_repo(
        git_proj,
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "app.py": "VALUE = 1\n",
        },
    )
    branches_before = _git(git_proj, "branch", "--list").stdout
    remotes_before = _git(git_proj, "remote").stdout

    git_invoke = _make_caller(git_proj, io_dir)
    open_cfg = {"worker_count": 6, "verify_cmd": f"{sys.executable} -c 'assert True'"}
    opened_git = git_invoke("open", open_cfg, mode="hard", goal="Git bootstrap", request_id="open_git")
    assert opened_git["ok"], opened_git
    assert opened_git["config"]["workspace_mode"] == "git"
    assert opened_git["base_commit"] == head_sha
    assert opened_git["integration_branch"] == f"gestalt/{opened_git['run_id']}"
    assert Path(opened_git["integration_repo"]).is_dir()
    assert Path(opened_git["workflow_script_path"]).stem == "hard_workflow"
    assert opened_git["workflow_args"] == {
        "kvasir_root": str(ROOT),
        "project": str(git_proj.resolve()),
        "run_id": opened_git["run_id"],
    }

    replay = git_invoke("open", open_cfg, mode="hard", goal="Git bootstrap", request_id="open_git")
    assert replay["ok"] and replay.get("idempotent") is True
    assert replay["run_id"] == opened_git["run_id"]
    assert replay["integration_repo"] == opened_git["integration_repo"]

    assert _git(git_proj, "status", "--porcelain").stdout == ""
    assert _git(git_proj, "rev-parse", "HEAD").stdout.strip() == head_sha
    assert _git(git_proj, "branch", "--list").stdout == branches_before
    assert _git(git_proj, "remote").stdout == remotes_before

    # Preparing 6 slots exercises _hard_instructions beyond legacy 2/4 directions arrays.
    for slot in range(1, 7):
        prep = git_invoke("prepare", run_id=opened_git["run_id"], agent_id=f"s{slot}-g1")
        assert prep["ok"], prep
        assert prep["ordinal"] == slot
        assert prep["generation"] == 1
        assert "gestalt-work merge" in prep["instructions"]
        assert "retire" in prep["instructions"].lower()


def test_legacy_sqlite_readonly_status_and_idempotent_write_migration(tmp_path):
    store_mod = importlib.import_module("delphi.gestalt-work.store")
    project = tmp_path / "legacy-project"
    project.mkdir()
    db_path = project / ".kvasir" / "delphi" / "gestalt-work" / "state.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    run_id = "run_legacy_001"
    worker_dir = project / ".kvasir" / "delphi" / "gestalt-work" / "runs" / run_id / "workers" / "w1"
    worker_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = project / ".work" / "gestalt-work" / run_id / "w1" / "workspace"
    scratch_dir = project / ".work" / "gestalt-work" / run_id / "w1" / "notes"
    ws_dir.mkdir(parents=True, exist_ok=True)
    scratch_dir.mkdir(parents=True, exist_ok=True)

    # Exact pre-hard SQLite schema (without hard-mode columns or directives table).
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            create table runs (
                run_id text primary key, project text not null, goal text not null,
                worker_count integer not null, status text not null,
                final_path text, reason text, created_ns integer not null);
            create table workers (
                run_id text not null, agent_id text not null, ordinal integer not null,
                status text not null, host_agent_id text, file_path text not null,
                receipt_path text not null, workspace text not null, scratch text not null,
                collected_publication text, primary key(run_id, agent_id));
            create table tasks (
                task_id text primary key, run_id text not null, title text not null,
                title_key text not null, description text not null, output_scope text not null,
                state text not null, owner text, claim_version integer not null default 0,
                publication_id text, created_ns integer not null, unique(run_id, title_key));
            create unique index active_claim on tasks(run_id, owner) where state='claimed';
            create table task_dependencies (
                task_id text not null, prerequisite_id text not null,
                primary key(task_id, prerequisite_id));
            create table publications (
                publication_id text primary key, run_id text not null, agent_id text not null,
                kind text not null, task_id text, summary text not null, limitations text not null,
                detail_path text, files_json text not null, sequence integer not null);
            create table events (
                sequence integer primary key autoincrement, run_id text not null,
                actor text not null, kind text not null, payload_json text not null,
                created_ns integer not null);
            create index run_events on events(run_id, sequence);
            create table receipts (
                scope text not null, request_id text not null, input_json text not null,
                result_json text not null, primary key(scope, request_id));
            """
        )
        conn.execute(
            "insert into runs values(?,?,?,?,?,NULL,NULL,?)",
            (run_id, str(project.resolve()), "Legacy collaborative run", 2, "active", 1000),
        )
        conn.execute(
            "insert into workers values(?,?,?,?,?,?,?,?,?,NULL)",
            (
                run_id,
                "w1",
                1,
                "running",
                "host-legacy-1",
                str(worker_dir / "result.md"),
                str(worker_dir / "receipt.json"),
                str(ws_dir),
                str(scratch_dir),
            ),
        )
        conn.execute(
            "insert into tasks values(?,?,?,?,?,?,?,?,?,?,?)",
            ("task_legacy_1", run_id, "Legacy task", "legacy task", "Keep intact", "[]", "queued", None, 0, None, 1001),
        )
        conn.execute(
            "insert into events(run_id,actor,kind,payload_json,created_ns) values(?,?,?,?,?)",
            (run_id, "w1", "publication", json.dumps({"publication_id": "pub_legacy_1", "kind": "FACT"}), 1002),
        )
        conn.execute(
            "insert into publications values(?,?,?,?,?,?,?,?,?,?)",
            ("pub_legacy_1", run_id, "w1", "FACT", "task_legacy_1", "Legacy observed finding", "", None, "[]", 1),
        )
        conn.commit()

    # 1. Read-only status works on unmigrated DB without altering its schema.
    store = store_mod.GestaltStore(str(project))
    ro_view = store.status(run_id)
    assert ro_view["mode"] == "async_collaboration"
    assert ro_view["phase"] == "exploring"
    assert ro_view["active_directives"] == []
    assert ro_view["open_suggestions"] == []
    assert ro_view["stale_claims"] == []
    assert len(ro_view["workers"]) == 1 and ro_view["workers"][0]["generation"] == 1
    assert len(ro_view["tasks"]) == 1 and ro_view["tasks"][0]["task_id"] == "task_legacy_1"

    with sqlite3.connect(db_path) as conn:
        tables_before = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
        run_cols_before = {r[1] for r in conn.execute("pragma table_info(runs)")}
    assert "directives" not in tables_before
    assert "mode" not in run_cols_before

    # 2. Write operation triggers idempotent additive migration and preserves all legacy rows.
    io_dir = tmp_path / "legacy-inputs"
    invoke = _make_caller(project, io_dir)
    created_dir = invoke("update", {"op": "directive", "body": "Preserve legacy state"}, run_id=run_id)
    assert created_dir["ok"], created_dir
    # Repeat initialize() and another write to prove migration is idempotent.
    store.initialize()
    phased = invoke("update", {"op": "set_phase", "phase": "landing", "reason": "wrapping up"}, run_id=run_id)
    assert phased["ok"], phased

    with sqlite3.connect(db_path) as conn:
        tables_after = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
        run_cols_after = {r[1] for r in conn.execute("pragma table_info(runs)")}
        worker_cols_after = {r[1] for r in conn.execute("pragma table_info(workers)")}
        task_cols_after = {r[1] for r in conn.execute("pragma table_info(tasks)")}
        pub_cols_after = {r[1] for r in conn.execute("pragma table_info(publications)")}
        run_row = conn.execute("select goal, mode, phase from runs where run_id=?", (run_id,)).fetchone()
        worker_row = conn.execute(
            "select agent_id, generation, tasks_completed from workers where run_id=?",
            (run_id,),
        ).fetchone()
        task_row = conn.execute("select task_id, title from tasks where run_id=?", (run_id,)).fetchone()
        pub_row = conn.execute("select publication_id, summary from publications where run_id=?", (run_id,)).fetchone()

    assert "directives" in tables_after
    assert {"mode", "phase", "config_json"}.issubset(run_cols_after)
    assert {"generation", "retired_reason", "started_ns", "ended_ns", "last_seen_seq", "tasks_completed"}.issubset(
        worker_cols_after
    )
    assert {"claimed_at_ns", "merge_commit"}.issubset(task_cols_after)
    assert {"target_task_id", "target_agent_id", "resolved_by", "resolution_note"}.issubset(pub_cols_after)
    assert run_row == ("Legacy collaborative run", "async_collaboration", "landing")
    assert worker_row == ("w1", 1, 0)
    assert task_row == ("task_legacy_1", "Legacy task")
    assert pub_row == ("pub_legacy_1", "Legacy observed finding")


def test_verifier_placeholder_gate_and_non_false_positives(tmp_path):
    verifier = importlib.import_module("delphi.gestalt-work.verifier")

    # Every placeholder phrase (case-insensitive) and empty token is rejected.
    for phrase in verifier.INVALID_EVIDENCE_PHRASES:
        assert verifier.is_invalid_evidence(phrase), phrase
        assert verifier.is_invalid_evidence(phrase.upper()), phrase
        assert verifier.is_invalid_evidence(f"Implemented handler; {phrase}"), phrase
    for empty in (None, "", "   ", "none", "(none)", "-", "—"):
        assert verifier.is_invalid_evidence(empty), repr(empty)

    # Concrete evidence and mid-string snake_case/path identifiers must NOT false-positive.
    for valid in (
        "Ran pytest -q tests/test_parser.py: 14 passed in 0.42s",
        "Fixed pending_tasks_count drain; pytest -q passed (17/17)",
        "Removed tbd_flag fallback and verified unverified_count == 0 in unit tests",
        "Handled route /api/n/a/b with HTTP 200 confirmed by curl",
    ):
        assert not verifier.is_invalid_evidence(valid), valid

    # End-to-end: SUGGESTION gate applies globally (both async_collaboration and hard),
    # while DONE placeholder rejection applies in hard mode without breaking async_collaboration.
    io_dir = tmp_path / "inputs"
    async_proj = tmp_path / "async-proj"
    async_proj.mkdir()
    async_call = _make_caller(async_proj, io_dir)
    opened_async = async_call("open", {"worker_count": 2}, goal="Async mode check", request_id="open_async")
    assert opened_async["ok"], opened_async
    async_rid = opened_async["run_id"]
    assert async_call("prepare", run_id=async_rid, agent_id="w1")["ok"]
    assert async_call("prepare", run_id=async_rid, agent_id="w2")["ok"]
    t_async = async_call("update", {"op": "reserve", "agent_id": "w1", "title": "Async task"}, run_id=async_rid)["task"]

    # SUGGESTION without evidence or with placeholder evidence is rejected even in async_collaboration.
    assert not async_call(
        "update",
        {"op": "note", "agent_id": "w2", "kind": "SUGGESTION", "target_task_id": t_async["task_id"], "summary": "Cache results"},
        run_id=async_rid,
    )["ok"]
    assert not async_call(
        "update",
        {
            "op": "note",
            "agent_id": "w2",
            "kind": "SUGGESTION",
            "target_task_id": t_async["task_id"],
            "summary": "Cache results",
            "evidence": "looks right",
        },
        run_id=async_rid,
    )["ok"]
    assert async_call(
        "update",
        {
            "op": "note",
            "agent_id": "w2",
            "kind": "SUGGESTION",
            "target_task_id": t_async["task_id"],
            "summary": "Cache results | evidence: benchmark dropped from 1.8s to 0.1s",
        },
        run_id=async_rid,
    )["ok"]
    # Legacy async_collaboration done remains permissive.
    assert async_call(
        "update",
        {
            "op": "done",
            "agent_id": "w1",
            "task_id": t_async["task_id"],
            "claim_version": t_async["claim_version"],
            "summary": "Done; follow-up pending",
        },
        run_id=async_rid,
    )["ok"]

    # Hard mode done rejects placeholder phrases and accepts concrete observed evidence.
    hard_proj = tmp_path / "hard-proj"
    hard_proj.mkdir()
    _, hard_call = _open_hard_session(hard_proj, io_dir, {"workspace_mode": "files", "worker_count": 2})
    assert hard_call("prepare", agent_id="s1-g1")["ok"]
    t_hard = hard_call("update", {"op": "reserve", "agent_id": "s1-g1", "title": "Hard task"})["task"]
    for bad_summary in (
        "Implemented feature; tests tbd",
        "Refactored module; should work",
        "Updated schema; looks right",
        "Patched endpoint; evidence: unverified",
    ):
        rejected = hard_call(
            "update",
            {
                "op": "done",
                "agent_id": "s1-g1",
                "task_id": t_hard["task_id"],
                "claim_version": t_hard["claim_version"],
                "summary": bad_summary,
            },
        )
        assert not rejected["ok"], f"Expected hard-mode done rejection for {bad_summary!r}"

    accepted = hard_call(
        "update",
        {
            "op": "done",
            "agent_id": "s1-g1",
            "task_id": t_hard["task_id"],
            "claim_version": t_hard["claim_version"],
            "summary": "Fixed pending_queue flush and verified with pytest -q (12/12 passed)",
        },
    )
    assert accepted["ok"], accepted


def test_verifier_leading_identifier_and_path_no_false_positive():
    """Leading snake_case identifiers and paths sharing a placeholder prefix must not false-positive."""
    verifier = importlib.import_module("delphi.gestalt-work.verifier")

    for valid in (
        "pending_tasks_count=0; pytest -q passed 17/17",
        "tbd_flag removed from config; verified with pytest -q",
        "unverified_count=0 after checksum validation",
        "n/a/b route tested with curl HTTP 200",
    ):
        assert verifier.find_placeholder_evidence(valid) is None, (
            f"False positive on leading identifier/path: {valid!r} -> {verifier.find_placeholder_evidence(valid)!r}"
        )


def test_suggestions_blocked_vs_fail_directives_phase_and_alert_cursor(tmp_path):
    project = tmp_path / "board-proj"
    project.mkdir()
    io_dir = tmp_path / "inputs"
    _, call = _open_hard_session(project, io_dir, {"workspace_mode": "files", "worker_count": 2})

    assert call("prepare", agent_id="s1-g1")["ok"]
    assert call("prepare", agent_id="s2-g1")["ok"]
    t1 = call("update", {"op": "reserve", "agent_id": "s1-g1", "title": "Task One"})["task"]
    t2 = call("update", {"op": "reserve", "agent_id": "s2-g1", "title": "Task Two"})["task"]

    # Reject self-suggestion targeting own claimed task or self agent_id.
    for self_payload in (
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "SUGGESTION",
            "target_task_id": t1["task_id"],
            "summary": "Self-suggestion via target_task_id",
            "evidence": "pytest -q passed 5/5",
        },
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "SUGGESTION",
            "task_id": t1["task_id"],
            "summary": "Self-suggestion via task_id",
            "evidence": "pytest -q passed 5/5",
        },
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "SUGGESTION",
            "target_agent_id": "s1-g1",
            "summary": "Self-suggestion via target_agent_id",
            "evidence": "pytest -q passed 5/5",
        },
    ):
        assert not call("update", self_payload)["ok"], self_payload

    # Peer suggestions targeting peer task and peer agent_id.
    sug1 = call(
        "update",
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "SUGGESTION",
            "target_task_id": t2["task_id"],
            "summary": "Guard empty batch in parser",
            "evidence": "Reproduced ZeroDivisionError on [] input",
        },
    )
    assert sug1["ok"], sug1
    sug2 = call(
        "update",
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "SUGGESTION",
            "target_agent_id": "s2-g1",
            "summary": "Emit sorted keys | evidence: diff oscillated across 3 runs",
        },
    )
    assert sug2["ok"], sug2

    s2_status = call("status", {"agent_id": "s2-g1"})
    assert s2_status["ok"], s2_status
    assert s2_status["alerts"]["open_suggestion_count"] == 2
    assert {item["publication_id"] for item in s2_status["alerts"]["suggestions_for_me"]} == {
        sug1["publication_id"],
        sug2["publication_id"],
    }

    # Resolve adopted and declined; double-resolution and resolving non-SUGGESTION must fail.
    adopted = call(
        "update",
        {
            "op": "resolve_suggestion",
            "agent_id": "s2-g1",
            "publication_id": sug1["publication_id"],
            "resolution": "adopted",
            "note": "Added empty-batch guard and unit test",
        },
    )
    assert adopted["ok"] and adopted["resolution"] == "adopted", adopted
    assert not call(
        "update",
        {
            "op": "resolve_suggestion",
            "agent_id": "s2-g1",
            "publication_id": sug1["publication_id"],
            "resolution": "declined",
            "note": "Duplicate resolution must fail",
        },
    )["ok"]

    declined = call(
        "update",
        {
            "op": "resolve_suggestion",
            "agent_id": "s2-g1",
            "publication_id": sug2["publication_id"],
            "resolution": "declined",
            "note": "Order is semantically meaningful for stream replay",
        },
    )
    assert declined["ok"] and declined["resolution"] == "declined", declined

    fact = call("update", {"op": "note", "agent_id": "s1-g1", "kind": "FACT", "summary": "Measured latency 12ms"})
    assert fact["ok"], fact
    assert not call(
        "update",
        {
            "op": "resolve_suggestion",
            "agent_id": "s2-g1",
            "publication_id": fact["publication_id"],
            "resolution": "adopted",
            "note": "Cannot resolve a FACT",
        },
    )["ok"]
    assert call("status")["open_suggestions"] == []

    # Monotonic last_seen_seq cursor & BLOCKED vs FAIL separation in piggyback alerts.
    s1_sync = call("status", {"agent_id": "s1-g1"})
    assert s1_sync["ok"], s1_sync
    seq0 = next(w["last_seen_seq"] for w in s1_sync["workers"] if w["agent_id"] == "s1-g1")
    assert seq0 > 0

    blocked = call(
        "update",
        {
            "op": "note",
            "agent_id": "s2-g1",
            "kind": "BLOCKED",
            "task_id": t2["task_id"],
            "summary": "Waiting for upstream fixture schema before integration check",
        },
    )
    assert blocked["ok"], blocked
    long_fail_summary = "Falsified approach: " + ("matrix diverged at step 42; " * 20)
    assert len(long_fail_summary) > 300
    fail_pub = call(
        "update",
        {
            "op": "note",
            "agent_id": "s2-g1",
            "kind": "FAIL",
            "task_id": t2["task_id"],
            "summary": long_fail_summary,
        },
    )
    assert fail_pub["ok"], fail_pub

    # Piggyback alerts on s1-g1 update include only peer FAIL (<=300 chars), never BLOCKED.
    s1_update = call("update", {"op": "note", "agent_id": "s1-g1", "kind": "FACT", "summary": "Checkpoint logged"})
    assert s1_update["ok"], s1_update
    peer_failures = s1_update["alerts"]["new_peer_failures"]
    assert len(peer_failures) == 1
    assert peer_failures[0]["publication_id"] == fail_pub["publication_id"]
    assert len(peer_failures[0]["summary"]) <= 300

    seq1 = next(w["last_seen_seq"] for w in s1_update["view"]["workers"] if w["agent_id"] == "s1-g1")
    assert seq1 > seq0

    # Immediate re-read does not duplicate seen failures and cursor never moves backward.
    s1_again = call("status", {"agent_id": "s1-g1"})
    assert s1_again["alerts"]["new_peer_failures"] == []
    seq2 = next(w["last_seen_seq"] for w in s1_again["workers"] if w["agent_id"] == "s1-g1")
    assert seq2 >= seq1

    # Parent-only directives (urgent sorted before normal, resolvable) & set_phase.
    assert not call("update", {"op": "directive", "agent_id": "s1-g1", "body": "Worker cannot direct"})["ok"]
    assert not call("update", {"op": "set_phase", "agent_id": "s1-g1", "phase": "landing"})["ok"]
    assert not call("update", {"op": "set_phase", "phase": "invalid_phase"})["ok"]

    d_norm = call("update", {"op": "directive", "body": "Keep output compact", "priority": "normal"})
    d_urg = call("update", {"op": "directive", "body": "Switch output format to JSONL", "priority": "urgent"})
    assert d_norm["ok"] and d_urg["ok"]

    active_dirs = call("status")["active_directives"]
    assert [d["directive_id"] for d in active_dirs] == [
        d_urg["directive"]["directive_id"],
        d_norm["directive"]["directive_id"],
    ]

    for phase in ("landing", "paused", "stopping", "exploring"):
        changed = call("update", {"op": "set_phase", "phase": phase, "reason": f"enter {phase}"})
        assert changed["ok"] and changed["phase"] == phase
        assert call("status", {"agent_id": "s1-g1"})["alerts"]["phase"] == phase

    resolved_dir = call(
        "update",
        {"op": "directive", "directive_id": d_urg["directive"]["directive_id"], "status": "resolved"},
    )
    assert resolved_dir["ok"] and resolved_dir["directive"]["status"] == "resolved"
    remaining_ids = [d["directive_id"] for d in call("status")["active_directives"]]
    assert remaining_ids == [d_norm["directive"]["directive_id"]]


def test_retire_multi_gen_followup_and_release_abandoned(tmp_path):
    project = tmp_path / "lifecycle-proj"
    project.mkdir()
    io_dir = tmp_path / "inputs"
    _, call = _open_hard_session(
        project,
        io_dir,
        {"workspace_mode": "files", "worker_count": 2, "max_total_workers": 4},
    )

    p1 = call("prepare", agent_id="s1-g1")
    p2 = call("prepare", agent_id="s2-g1")
    assert p1["ok"] and p2["ok"]
    assert (p1["ordinal"], p1["generation"]) == (1, 1)
    assert (p2["ordinal"], p2["generation"]) == (2, 1)

    # Cannot exceed active worker_count while both slots are occupied.
    assert not call("prepare", agent_id="s3-g1")["ok"]

    assert call("record", agent_id="s1-g1", status="started", host_agent_id="wf:test:1:s1-g1")["ok"]
    assert call("record", agent_id="s2-g1", status="started", host_agent_id="wf:test:2:s2-g1")["ok"]

    t1 = call("update", {"op": "reserve", "agent_id": "s1-g1", "title": "Slice 1"})["task"]
    t2 = call("update", {"op": "create", "title": "Slice 2"})["task"]
    t3 = call("update", {"op": "reserve", "agent_id": "s2-g1", "title": "Slice 3"})["task"]

    # Retire must fail while worker still holds a claimed task.
    assert not call(
        "update",
        {"op": "retire", "agent_id": "s1-g1", "outcome": "completed_slice", "summary": "Tried retiring too early"},
    )["ok"]

    # After done (with merge_commit & valid evidence), retire succeeds and increments tasks_completed.
    fake_sha = "a" * 40
    done_t1 = call(
        "update",
        {
            "op": "done",
            "agent_id": "s1-g1",
            "task_id": t1["task_id"],
            "claim_version": t1["claim_version"],
            "merge_commit": fake_sha,
            "summary": "Completed Slice 1; pytest -q passed 8/8",
        },
    )
    assert done_t1["ok"] and done_t1["task"]["merge_commit"] == fake_sha
    retired_1 = call(
        "update",
        {"op": "retire", "agent_id": "s1-g1", "outcome": "completed_slice", "summary": "Finished Slice 1 cleanly"},
    )
    assert retired_1["ok"] and retired_1["retired_reason"] == "completed_slice"
    assert call("record", agent_id="s1-g1", status="ended")["ok"]

    w1 = next(w for w in call("status")["workers"] if w["agent_id"] == "s1-g1")
    assert w1["tasks_completed"] == 1
    assert w1["started_ns"] is not None and w1["ended_ns"] is not None and w1["ended_ns"] >= w1["started_ns"]
    assert w1["retired_reason"] == "completed_slice"

    # Follow-up generation reuses slot 1 and increments generation to 2.
    p1_g2 = call("prepare", {"followup_of": "s1-g1"}, agent_id="s1-g2")
    assert p1_g2["ok"], p1_g2
    assert p1_g2["ordinal"] == 1 and p1_g2["generation"] == 2
    assert "Generation 2" in p1_g2["instructions"]

    assert call("record", agent_id="s1-g2", status="started", host_agent_id="wf:test:3:s1-g2")["ok"]
    claimed_t2 = call("update", {"op": "claim", "agent_id": "s1-g2", "task_id": t2["task_id"]})["task"]
    assert claimed_t2["state"] == "claimed"

    # release_abandoned rejects active/running owners (s1-g2 and s2-g1).
    assert not call("update", {"op": "release_abandoned", "owner_agent_id": "s1-g2"})["ok"]
    assert not call("update", {"op": "release_abandoned", "owner_agent_id": "s2-g1"})["ok"]
    assert not call("update", {"op": "release_abandoned", "agent_id": "s2-g1", "owner_agent_id": "s1-g2"})["ok"]

    # Once s1-g2 fails terminally without releasing, parent can release_abandoned cleanly.
    assert call("record", agent_id="s1-g2", status="failed")["ok"]
    released = call("update", {"op": "release_abandoned", "owner_agent_id": "s1-g2"})
    assert released["ok"] and released["released_task_ids"] == [t2["task_id"]]

    # Verify s2-g1's claim on t3 is untouched; s2-g1 can release its claim and retire(no_work).
    st = call("status")
    t3_row = next(t for t in st["tasks"] if t["task_id"] == t3["task_id"])
    assert t3_row["state"] == "claimed" and t3_row["owner"] == "s2-g1"
    assert call(
        "update",
        {"op": "release", "agent_id": "s2-g1", "task_id": t3["task_id"], "claim_version": t3["claim_version"]},
    )["ok"]
    assert call(
        "update",
        {"op": "retire", "agent_id": "s2-g1", "outcome": "no_work", "summary": "Released claim and retired"},
    )["ok"]
    assert call("record", agent_id="s2-g1", status="ended")["ok"]

    # Generation 3 hits max_total_workers=4; a 5th prepare must fail.
    p1_g3 = call("prepare", {"followup_of": "s1-g2"}, agent_id="s1-g3")
    assert p1_g3["ok"] and p1_g3["ordinal"] == 1 and p1_g3["generation"] == 3
    assert call("record", agent_id="s1-g3", status="started", host_agent_id="wf:test:4:s1-g3")["ok"]
    assert call("record", agent_id="s1-g3", status="ended")["ok"]
    assert call("status")["generation_stats"]["total_prepared"] == 4

    budget_exhausted = call("prepare", {"followup_of": "s1-g3"}, agent_id="s1-g4")
    assert not budget_exhausted["ok"]


def test_git_integration_and_cli_concurrent_locked_merge_end_to_end(tmp_path):
    project = tmp_path / "git-e2e"
    base_sha = _init_temp_git_repo(
        project,
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": (
                "import unittest\n"
                "from calc import add\n\n"
                "class CalcTest(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
            ),
        },
    )
    io_dir = tmp_path / "inputs"
    verify_cmd = f"{sys.executable} -m unittest -q test_calc.py"
    opened, call = _open_hard_session(
        project,
        io_dir,
        {"workspace_mode": "git", "worker_count": 2, "verify_cmd": verify_cmd},
        goal="Concurrent git integration test",
    )
    run_id = opened["run_id"]
    branch = opened["integration_branch"]
    assert opened["base_commit"] == base_sha
    assert _git(project, "status", "--porcelain").stdout == ""

    assert call("prepare", agent_id="s1-g1")["ok"]
    assert call("prepare", agent_id="s2-g1")["ok"]
    t1 = call("update", {"op": "reserve", "agent_id": "s1-g1", "title": "Feature A"})["task"]
    t2 = call("update", {"op": "reserve", "agent_id": "s2-g1", "title": "Feature B"})["task"]

    # Create isolated worker clones via CLI.
    rc1, wt1 = _run_gestalt_cli(project, "worktree", "create", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    rc2, wt2 = _run_gestalt_cli(project, "worktree", "create", "--project", str(project), "--run-id", run_id, "--agent-id", "s2-g1")
    assert rc1 == 0 and wt1["ok"], wt1
    assert rc2 == 0 and wt2["ok"], wt2
    repo1, repo2 = Path(wt1["repo_dir"]), Path(wt2["repo_dir"])
    assert repo1 != repo2 and repo1.is_dir() and repo2.is_dir()
    assert _git(repo1, "config", "--local", "user.name").stdout.strip() == "s1-g1"

    # Dirty working tree blocks merge with needs_commit=True.
    (repo1 / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    rc_dirty, res_dirty = _run_gestalt_cli(
        project, "merge", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1", "--repo-dir", str(repo1), "--task-id", t1["task_id"]
    )
    assert rc_dirty == 1 and not res_dirty["ok"] and res_dirty.get("needs_commit") is True
    (repo1 / "dirty.txt").unlink()

    # Failing verify_cmd (auto-loaded from SQLite run config) blocks merge without advancing integration branch.
    (repo1 / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    _git(repo1, "add", "calc.py")
    _git(repo1, "commit", "-m", "break add")
    rc_bad, res_bad = _run_gestalt_cli(
        project, "merge", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1", "--repo-dir", str(repo1), "--task-id", t1["task_id"]
    )
    assert rc_bad == 1 and not res_bad["ok"] and res_bad.get("verify_failed") is True
    # Reset repo1 back to base and commit clean Feature A; commit Feature B in repo2.
    _git(repo1, "reset", "--hard", base_sha)
    (repo1 / "feature_a.py").write_text("A = 1\n", encoding="utf-8")
    _git(repo1, "add", "feature_a.py")
    _git(repo1, "commit", "-m", "add feature A")
    sha_a = _git(repo1, "rev-parse", "HEAD").stdout.strip()

    (repo2 / "feature_b.py").write_text("B = 2\n", encoding="utf-8")
    _git(repo2, "add", "feature_b.py")
    _git(repo2, "commit", "-m", "add feature B")

    # Launch both CLI merges concurrently: exactly one fast-forwards, the lagging peer gets needs_rebase=True + hint.
    state_dir = project / ".kvasir" / "delphi"
    cmd1 = [
        sys.executable, str(DELPHI_CLI), "--state-dir", str(state_dir), "gestalt-work", "merge",
        "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1", "--repo-dir", str(repo1), "--task-id", t1["task_id"],
    ]
    cmd2 = [
        sys.executable, str(DELPHI_CLI), "--state-dir", str(state_dir), "gestalt-work", "merge",
        "--project", str(project), "--run-id", run_id, "--agent-id", "s2-g1", "--repo-dir", str(repo2), "--task-id", t2["task_id"],
    ]
    p1 = subprocess.Popen(cmd1, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_clean_env())
    p2 = subprocess.Popen(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_clean_env())
    out1, err1 = p1.communicate(timeout=60)
    out2, err2 = p2.communicate(timeout=60)
    assert out1.strip(), f"empty stdout for s1-g1 merge; stderr={err1}"
    assert out2.strip(), f"empty stdout for s2-g1 merge; stderr={err2}"
    r1, r2 = json.loads(out1), json.loads(out2)

    outcomes = [(p1.returncode, r1, "s1-g1", repo1, t1["task_id"]), (p2.returncode, r2, "s2-g1", repo2, t2["task_id"])]
    winners = [item for item in outcomes if item[0] == 0]
    laggards = [item for item in outcomes if item[0] != 0]
    assert len(winners) == 1 and len(laggards) == 1, outcomes

    winner_rc, winner_res, winner_agent, _, _ = winners[0]
    lag_rc, lag_res, lag_agent, lag_repo, lag_task = laggards[0]
    assert winner_rc == 0 and winner_res["ok"] is True
    if winner_agent == "s1-g1":
        assert winner_res["commit"] == sha_a
    assert lag_rc == 1 and lag_res.get("needs_rebase") is True
    assert lag_res.get("remote_head") == winner_res["commit"]
    assert f"git rebase origin/{branch}" in lag_res.get("hint", "")

    # Lagging worker fetches, rebases onto origin/<branch>, and succeeds on retry.
    _git(lag_repo, "fetch", "origin")
    _git(lag_repo, "rebase", f"origin/{branch}")
    rc_retry, res_retry = _run_gestalt_cli(
        project, "merge", "--project", str(project), "--run-id", run_id,
        "--agent-id", lag_agent, "--repo-dir", str(lag_repo), "--task-id", lag_task,
    )
    assert rc_retry == 0 and res_retry["ok"] is True, res_retry

    # git-status reports 2 merged commits and both files in diff_stat.
    rc_st, git_st = _run_gestalt_cli(project, "git-status", "--project", str(project), "--run-id", run_id)
    assert rc_st == 0 and git_st["ok"] is True, git_st
    assert git_st["base_commit"] == base_sha
    assert git_st["head_commit"] == res_retry["commit"]
    assert git_st["commit_count"] == 2
    assert len(git_st["recent_commits"]) == 2
    assert "feature_a.py" in git_st["diff_stat"] and "feature_b.py" in git_st["diff_stat"]

    # SQLite status records both code_merged events and reflects git_progress.
    board_st = call("status")
    assert board_st["ok"], board_st
    merged_events = [ev for ev in board_st["events"] if ev["kind"] == "code_merged"]
    assert len(merged_events) == 2
    assert {ev["commit"] for ev in merged_events} == {winner_res["commit"], res_retry["commit"]}
    assert board_st["generation_stats"]["merged_commits"] >= 2
    assert board_st["git_progress"]["commit_count"] == 2

    # cleanup_worktree archives uncommitted tracked diff to .patch before deleting worktree.
    (repo1 / "calc.py").write_text("def add(a, b):\n    return a + b + 0  # wip\n", encoding="utf-8")
    rc_c1, clean1 = _run_gestalt_cli(
        project, "worktree", "cleanup", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1"
    )
    assert rc_c1 == 0 and clean1["ok"] is True and clean1["removed"] is True
    assert clean1["archived_patch"] is not None
    patch_file = Path(clean1["archived_patch"])
    assert patch_file.is_file() and "# wip" in patch_file.read_text(encoding="utf-8")
    assert not repo1.exists()

    rc_c2, clean2 = _run_gestalt_cli(
        project, "worktree", "cleanup", "--project", str(project), "--run-id", run_id, "--agent-id", "s2-g1"
    )
    assert rc_c2 == 0 and clean2["ok"] is True and clean2["removed"] is True and clean2["archived_patch"] is None
    assert not repo2.exists()

    # Main project workspace remains 100% untouched throughout.
    assert _git(project, "status", "--porcelain").stdout == ""
    assert _git(project, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert not (project / "feature_a.py").exists()
    assert not (project / "feature_b.py").exists()
