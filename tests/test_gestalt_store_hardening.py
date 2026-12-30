"""Regression tests for Gestalt-Work backend storage, CLI, Git, isolation, and referee hardening."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import typing

import pytest

from kvasir_agent.api import call_tool

_STORE_MOD = importlib.import_module("delphi.gestalt-work.store")
_GIT_MOD = importlib.import_module("delphi.gestalt-work.git_integration")
_ISO_MOD = importlib.import_module("delphi.gestalt-work.isolation")
_REF_MOD = importlib.import_module("delphi.gestalt-work.referee")
_RELAY_EVAL_MOD = importlib.import_module("delphi.gestalt-work.relay_eval")
_DELPHI_CLI = Path(__file__).resolve().parents[1] / "delphi" / "cli.py"


def _delphi(project: Path, action: str, **kwargs) -> dict:
    return call_tool("ka_delphi", {"project": str(project), "workflow": "gestalt_work", "action": action, **kwargs})


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)


def _init_git_repo(path: Path, files: dict[str, str] | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / ".gitignore").write_text(".kvasir/\n.work/\nKvasir-agent/\n", encoding="utf-8")
    for rel, content in (files or {"app.py": "X = 1\n"}).items():
        fp = path / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "init")
    return path


def _run_gestalt_cli(project: Path, *argv: str) -> tuple[int, dict]:
    state_dir = project / ".kvasir" / "delphi"
    proc = subprocess.run(
        [sys.executable, str(_DELPHI_CLI), "--state-dir", str(state_dir), "gestalt-work", *argv],
        text=True,
        capture_output=True,
        timeout=60,
    )
    return proc.returncode, json.loads(proc.stdout)


def test_git_verify_pgid_reaping_on_timeout_and_no_redundant_lock_reverify(tmp_path):
    project = _init_git_repo(tmp_path / "pgid-proj")
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Verify pgid reaping",
        request_id="open-pgid",
        input={"worker_count": 2, "workspace_mode": "git"},
    )
    run_id = opened["run_id"]
    wt = _GIT_MOD.create_worktree(project, run_id, "s1-g1")
    repo = Path(wt["repo_dir"])

    (repo / "app.py").write_text("X = 2\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "change x")

    # Background child holds stdout open; process-group reaping must return promptly on timeout.
    t0 = time.monotonic()
    res = _GIT_MOD.locked_merge(
        project,
        run_id,
        "s1-g1",
        repo,
        verify_cmd="(sleep 30 & echo started; sleep 30)",
        verify_timeout=1,
    )
    elapsed = time.monotonic() - t0
    assert not res["ok"] and res.get("verify_failed") and res.get("timed_out")
    assert res["returncode"] == 124
    assert elapsed < 8.0, f"Timed-out verify_cmd hung waiting on background child: {elapsed:.2f}s"

    # Verify runs exactly once on a clean fast-forward merge (never redundantly under lock).
    counter = tmp_path / "verify_runs.txt"
    ok_res = _GIT_MOD.locked_merge(
        project,
        run_id,
        "s1-g1",
        repo,
        verify_cmd=f"echo run >> {counter}",
        verify_timeout=10,
    )
    assert ok_res["ok"]
    assert len(counter.read_text(encoding="utf-8").splitlines()) == 1


def test_isolation_permissions_0700_0400_nested_oauth_git_env_and_oserror_resilience(tmp_path):
    host_home = tmp_path / "host_home"
    host_claude = host_home / ".claude"
    host_nano = host_home / ".nanocode"
    host_claude.mkdir(parents=True)
    host_nano.mkdir(parents=True)

    (host_claude / ".credentials.json").write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": "acc-claude",
                    "refreshToken": "ref-camel",
                    "refresh_token": "ref-snake",
                },
                "providers": {
                    "anthropic": {"access_token": "acc-anth", "refresh_token": "ref-anth"},
                    "list_entries": [{"accessToken": "acc-list", "refreshToken": "ref-list"}],
                    "refresh_only": {"refresh_token": "keep-no-access"},
                },
            }
        ),
        encoding="utf-8",
    )
    (host_nano / "auth.json").write_text(
        json.dumps({"openai": {"access_token": "acc-oa", "refresh_token": "ref-oa"}}),
        encoding="utf-8",
    )

    home_root = tmp_path / "iso_home"
    iso = _ISO_MOD.stage_isolated_agent_home(home_root, host_home=host_home)
    for d in (iso.root, iso.tmp_dir, iso.claude_config_dir, iso.nanocode_home):
        assert stat.S_IMODE(os.lstat(d).st_mode) == 0o700

    staged_claude = iso.claude_config_dir / ".credentials.json"
    staged_nano = iso.nanocode_home / "auth.json"
    assert stat.S_IMODE(os.lstat(staged_claude).st_mode) == 0o400
    assert stat.S_IMODE(os.lstat(staged_nano).st_mode) == 0o400

    cdata = json.loads(staged_claude.read_text(encoding="utf-8"))
    assert "refreshToken" not in cdata["claudeAiOauth"]
    assert "refresh_token" not in cdata["claudeAiOauth"]
    assert "refresh_token" not in cdata["providers"]["anthropic"]
    assert "refreshToken" not in cdata["providers"]["list_entries"][0]
    assert cdata["providers"]["refresh_only"]["refresh_token"] == "keep-no-access"

    ndata = json.loads(staged_nano.read_text(encoding="utf-8"))
    assert ndata["openai"] == {"access_token": "acc-oa"}

    # isolated_env strips GIT_DIR/GIT_WORK_TREE etc. when git_ceiling is set.
    env = _ISO_MOD.isolated_env(
        iso,
        git_ceiling=tmp_path,
        base_env={
            "PATH": "/usr/bin",
            "GIT_DIR": "/tmp/evil.git",
            "GIT_WORK_TREE": "/tmp/evil",
            "GIT_INDEX_FILE": "/tmp/idx",
            "GIT_COMMON_DIR": "/tmp/common",
        },
    )
    assert env["GIT_CEILING_DIRECTORIES"] == str(tmp_path)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        assert key not in env

    # Unreadable .credentials.json must not crash generation startup.
    if os.geteuid() != 0:
        unreadable_claude = host_claude / ".credentials.json"
        os.chmod(unreadable_claude, 0o000)
        try:
            iso2 = _ISO_MOD.stage_isolated_agent_home(tmp_path / "iso_home_2", host_home=host_home)
            assert not (iso2.claude_config_dir / ".credentials.json").exists()
            assert (iso2.nanocode_home / "auth.json").is_file()
        finally:
            os.chmod(unreadable_claude, 0o600)

    _ISO_MOD.cleanup_isolated_home(home_root)
    _ISO_MOD.cleanup_isolated_home(tmp_path / "iso_home_2")


def test_cli_merge_enforces_stored_verify_cmd_against_override_bypass(tmp_path):
    project = _init_git_repo(tmp_path / "cli-bypass")
    stored_cmd = f"{sys.executable} -c 'import app; assert app.X == 1'"
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Enforce verify_cmd",
        request_id="open-verify",
        input={"worker_count": 2, "workspace_mode": "git", "verify_cmd": stored_cmd},
    )
    run_id = opened["run_id"]
    wt = _GIT_MOD.create_worktree(project, run_id, "s1-g1")
    repo = Path(wt["repo_dir"])

    (repo / "app.py").write_text("X = 999\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "break invariant")

    for bad_override in ("", "true", "   "):
        rc, res = _run_gestalt_cli(
            project,
            "merge",
            "--project",
            str(project),
            "--run-id",
            run_id,
            "--agent-id",
            "s1-g1",
            "--repo-dir",
            str(repo),
            "--verify-cmd",
            bad_override,
        )
        assert rc == 1 and not res["ok"]
        assert "verify_cmd" in res.get("error", "")

    # Exact matching --verify-cmd runs the authoritative stored gate and blocks broken code.
    rc_exact, res_exact = _run_gestalt_cli(
        project,
        "merge",
        "--project",
        str(project),
        "--run-id",
        run_id,
        "--agent-id",
        "s1-g1",
        "--repo-dir",
        str(repo),
        "--verify-cmd",
        stored_cmd,
    )
    assert rc_exact == 1 and res_exact.get("verify_failed") is True


def test_git_rmtree_does_not_chmod_symlink_targets_and_handles_dangling_symlinks(tmp_path):
    project = _init_git_repo(tmp_path / "symlink-proj")
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Safe rmtree",
        request_id="open-sym",
        input={"worker_count": 2, "workspace_mode": "git"},
    )
    run_id = opened["run_id"]
    wt = _GIT_MOD.create_worktree(project, run_id, "s1-g1")
    repo = Path(wt["repo_dir"])

    outside = tmp_path / "outside_secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    os.chmod(outside, 0o400)

    ro_dir = repo / "ro_sub"
    ro_dir.mkdir()
    os.symlink(outside, ro_dir / "link_outside")
    os.symlink(tmp_path / "does_not_exist", ro_dir / "dangling_link")
    os.chmod(ro_dir, 0o500)

    cleaned = _GIT_MOD.cleanup_worktree(project, run_id, "s1-g1")
    assert cleaned["removed"] is True
    assert not repo.exists()
    assert stat.S_IMODE(os.lstat(outside).st_mode) == 0o400


def test_git_merge_fast_fails_stale_before_verify_checks_head_toctou_and_probes_renames(tmp_path):
    base_a = "line1\nline2\nline3\nline4\nVAL = 1\n"
    project = _init_git_repo(tmp_path / "toctou-proj", {"a.py": base_a, "café.py": "C = 1\n"})
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Merge TOCTOU and rename probe",
        request_id="open-toctou-git",
        input={"worker_count": 3, "workspace_mode": "git"},
    )
    run_id = opened["run_id"]
    r1 = Path(_GIT_MOD.create_worktree(project, run_id, "s1-g1")["repo_dir"])
    r2 = Path(_GIT_MOD.create_worktree(project, run_id, "s2-g1")["repo_dir"])
    r3 = Path(_GIT_MOD.create_worktree(project, run_id, "s3-g1")["repo_dir"])

    # s1-g1 renames a.py -> b.py with a conflicting edit and edits café.py, then merges.
    _git(r1, "mv", "a.py", "b.py")
    (r1 / "b.py").write_text("line1\nline2\nline3\nline4\nVAL = 2\n", encoding="utf-8")
    (r1 / "café.py").write_text("C = 2\n", encoding="utf-8")
    _git(r1, "add", "b.py", "café.py")
    _git(r1, "commit", "-q", "-m", "rename a->b+edit and edit cafe")
    assert _GIT_MOD.locked_merge(project, run_id, "s1-g1", r1)["ok"]

    # s2-g1 edits only a.py first (rename/modify conflict alone must not short-circuit as diff_disjoint).
    (r2 / "a.py").write_text("line1\nline2\nline3\nline4\nVAL = 99\n", encoding="utf-8")
    _git(r2, "add", "a.py")
    _git(r2, "commit", "-q", "-m", "edit a")
    marker = tmp_path / "verify_ran_on_stale.txt"
    m2 = _GIT_MOD.locked_merge(
        project,
        run_id,
        "s2-g1",
        r2,
        verify_cmd=f"echo ran > {marker}",
    )
    assert not m2["ok"] and m2.get("needs_rebase") is True
    assert not marker.exists(), "verify_cmd must not run when repo is already behind origin"
    assert "a.py" in m2["overlapping_files"]
    assert "b.py" in m2["conflicting_files"]

    # Non-ASCII filename conflict must stay unquoted via core.quotePath=false.
    (r2 / "café.py").write_text("C = 99\n", encoding="utf-8")
    _git(r2, "add", "café.py")
    _git(r2, "commit", "-q", "-m", "edit cafe")
    m2_utf8 = _GIT_MOD.locked_merge(project, run_id, "s2-g1", r2)
    assert not m2_utf8["ok"] and m2_utf8.get("needs_rebase") is True
    assert "café.py" in m2_utf8["overlapping_files"]
    assert "café.py" in m2_utf8["conflicting_files"]

    # s3-g1 shifts HEAD during verify_cmd -> locked_merge must reject HEAD TOCTOU.
    _git(r3, "fetch", "origin")
    _git(r3, "rebase", f"origin/gestalt/{run_id}")
    (r3 / "c.py").write_text("Z = 1\n", encoding="utf-8")
    _git(r3, "add", "c.py")
    _git(r3, "commit", "-q", "-m", "c1")
    toctou_cmd = "echo 'Z = 2' > c.py && git add c.py && git commit -q -m sneaky"
    m3 = _GIT_MOD.locked_merge(project, run_id, "s3-g1", r3, verify_cmd=toctou_cmd)
    assert not m3["ok"] and "HEAD changed" in m3.get("error", "")

    # _probe_rebase_contention degrades cleanly on SubprocessError instead of crashing.
    orig_git = _GIT_MOD._git

    def _boom(*_a, **_kw):
        raise subprocess.TimeoutExpired(cmd="git", timeout=1)

    _GIT_MOD._git = _boom
    try:
        fallback = _GIT_MOD._probe_rebase_contention(r2, "deadbeef", "cafebabe")
        assert fallback == {"overlapping_files": [], "conflicting_files": [], "probe_mode": "unavailable"}
    finally:
        _GIT_MOD._git = orig_git


def test_store_open_does_not_hold_sqlite_lock_during_on_create_and_cleans_up_on_failure(tmp_path):
    project = tmp_path / "open-lock-proj"
    project.mkdir()
    store = _STORE_MOD.GestaltStore(str(project))
    store.initialize()

    entered = threading.Event()
    release = threading.Event()
    created_dir_holder: list[Path] = []
    open_result: dict = {}

    def slow_on_create(run_id: str) -> dict:
        d = project / ".work" / "gestalt-work" / run_id / "relay"
        d.mkdir(parents=True, exist_ok=True)
        (d / "ro.txt").write_text("data", encoding="utf-8")
        os.chmod(d / "ro.txt", 0o444)
        created_dir_holder.append(d)
        entered.set()
        release.wait(timeout=10)
        return {"relay_dir": str(d)}

    t = threading.Thread(
        target=lambda: open_result.update(
            store.open("req-slow-open", "Slow open", 2, mode="hard", config={"workspace_mode": "files"}, on_create=slow_on_create)
        )
    )
    t.start()
    assert entered.wait(timeout=5)

    # While slow_on_create is blocked, concurrent SQLite write transactions must NOT block or time out.
    other = store.open("req-concurrent-fast", "Fast concurrent open", 2, mode="hard", config={"workspace_mode": "files"})
    assert other["run_id"]
    release.set()
    t.join(timeout=10)
    assert open_result["run_id"] != other["run_id"]

    # Idempotent retry must return cached result without invoking on_create again.
    called = []
    retry = store.open(
        "req-slow-open",
        "Slow open",
        2,
        mode="hard",
        config={"workspace_mode": "files"},
        on_create=lambda rid: called.append(rid) or {},
    )
    assert retry["idempotent"] is True and retry["run_id"] == open_result["run_id"]
    assert called == []

    # Failed commit after on_create cleans up created read-only directories.
    leaked_paths: list[Path] = []

    def fail_on_create_race(run_id: str) -> dict:
        d = project / ".work" / "gestalt-work" / run_id / "relay"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "locked.txt"
        f.write_text("ro", encoding="utf-8")
        os.chmod(f, 0o444)
        leaked_paths.append(d.parent)
        # Simulate another writer committing a conflicting receipt under the same request_id before mutate() runs.
        with store.connect(write=True) as conn:
            conn.execute(
                "insert into receipts(scope,request_id,input_json,result_json) values(?,?,?,?)",
                ("", "req-race-fail", "different-input", "{}"),
            )
        return {"relay_dir": str(d)}

    with pytest.raises(ValueError, match="request_id already belongs"):
        store.open("req-race-fail", "Will fail commit", 2, mode="hard", config={"workspace_mode": "files"}, on_create=fail_on_create_race)
    assert leaked_paths and not leaked_paths[0].exists()


def test_store_ro_queries_survive_pre_migration_schema(tmp_path):
    project = tmp_path / "legacy-db-proj"
    project.mkdir()
    store = _STORE_MOD.GestaltStore(str(project))
    store.root.mkdir(parents=True, exist_ok=True)

    # Create a minimal pre-SMAT/pre-migration SQLite DB without newer columns or tables.
    conn = sqlite3.connect(store.db_path)
    conn.executescript(
        """
        create table runs (
            run_id text primary key, project text not null, goal text not null,
            worker_count integer not null, status text not null,
            final_path text, reason text, created_ns integer not null,
            mode text not null default 'hard', phase text not null default 'exploring',
            config_json text not null default '{}'
        );
        create table workers (
            run_id text not null, agent_id text not null, ordinal integer not null,
            status text not null, host_agent_id text, file_path text not null,
            receipt_path text not null, workspace text not null, scratch text not null,
            collected_publication text, primary key(run_id, agent_id)
        );
        create table tasks (
            task_id text primary key, run_id text not null, title text not null,
            title_key text not null, description text not null, output_scope text not null,
            state text not null, owner text, claim_version integer not null default 0,
            publication_id text, created_ns integer not null
        );
        create table publications (
            publication_id text primary key, run_id text not null, agent_id text not null,
            kind text not null, task_id text, summary text not null, limitations text not null,
            detail_path text, files_json text not null, sequence integer not null
        );
        create table events (
            sequence integer primary key autoincrement, run_id text not null,
            actor text not null, kind text not null, payload_json text not null,
            created_ns integer not null
        );
        create table relay_evals (
            eval_id text primary key, run_id text not null, agent_id text not null,
            slot_idx integer not null, wave integer not null, score real not null,
            keep_hash text not null, improved_leg integer not null,
            improved_global integer not null, duration_ms integer not null,
            candidate_dir text, created_ns integer not null
        );
        """
    )
    conn.execute(
        "insert into runs values('run_leg', ?, 'Legacy goal', 2, 'active', NULL, NULL, 1, 'hard', 'exploring', '{\"baseline_hash\":\"h0\",\"baseline_score\":10.0}')",
        (str(project.resolve()),),
    )
    conn.execute(
        "insert into tasks values('t1', 'run_leg', 'Done task', 'done task', '', '[]', 'done', 'w1', 1, NULL, 1)"
    )
    conn.execute(
        "insert into tasks values('t2', 'run_leg', 'Queued task', 'queued task', '', '[]', 'queued', NULL, 0, NULL, 2)"
    )
    conn.execute(
        "insert into publications values('p1', 'run_leg', 'w1', 'FACT', NULL, 'legacy fact', '', NULL, '[]', 1)"
    )
    conn.execute(
        "insert into relay_evals values('e1', 'run_leg', 's1-g1', 1, 1, 5.0, 'h1', 1, 0, 10, NULL, 1)"
    )
    conn.commit()
    conn.close()

    st = store.status("run_leg")
    assert st["known_coverage"]["fact_count"] == 1
    assert st["known_coverage"]["curated_inactive_count"] == 0
    assert st["known_coverage"]["completed_tasks"][0]["merge_commit"] is None
    assert st["generation_stats"]["ready_tasks"] == 1

    found = store.search_publications("run_leg", query="legacy")
    assert found["total_matches"] == 1

    assert store.relay_pair_deterministic("run_leg", "h1", "exact-digest") is False


def test_store_rejected_mirage_not_left_at_rank1_and_must_not_regress_rejected(tmp_path):
    project = tmp_path / "mirage-proj"
    project.mkdir()
    (project / "solver.py").write_text("MODE = 'base'\n", encoding="utf-8")
    counter_file = tmp_path / "counts.json"
    counter_file.write_text("{}", encoding="utf-8")
    (project / "eval.py").write_text(
        "import json, pathlib, solver\n"
        f"cf = pathlib.Path({str(counter_file)!r})\n"
        "c = json.loads(cf.read_text())\n"
        "m = solver.MODE\n"
        "n = c.get(m, 0)\n"
        "c[m] = n + 1\n"
        "cf.write_text(json.dumps(c))\n"
        "score = 100.0 if m == 'base' else [40.0, 115.0, 118.0][min(n, 2)]\n"
        "print(f'kvasir_score={score}')\n",
        encoding="utf-8",
    )

    # Unsupported must_not_regress_gates fails clearly instead of becoming a silent no-op.
    with pytest.raises(ValueError, match="must_not_regress_gates"):
        _STORE_MOD.normalize_promotion_gate(
            {"confirm_runs": 2, "must_not_regress_gates": {"latency_ms": {"direction": "minimize", "threshold": 50.0}}}
        )

    # typing.get_type_hints works cleanly now that Any is imported.
    hints = typing.get_type_hints(_STORE_MOD.normalize_promotion_gate)
    assert "raw" in hints

    opened = _delphi(
        project,
        "open",
        mode="relay_climb",
        goal="Reject noisy mirage from top_candidates",
        request_id="open-mirage",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{sys.executable} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 5.0},
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    base_hash = opened["config"]["baseline_hash"]
    assert _delphi(project, "prepare", run_id=run_id, agent_id="s1-g1", request_id="p-m1")["ok"]
    staged = _RELAY_EVAL_MOD.stage_relay_leg(project, run_id, "s1-g1")
    (Path(staged["work_dir"]) / "solver.py").write_text("MODE = 'mirage'\n", encoding="utf-8")

    res = _RELAY_EVAL_MOD.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res["ok"] and not res["improved_global"]
    assert res["promotion_decision"]["status"] == "reject"

    summary = _STORE_MOD.GestaltStore(str(project)).relay_summary(run_id)
    assert summary["top_candidates"][0]["keep_hash"] == base_hash
    assert summary["top_candidates"][0]["score"] == pytest.approx(100.0)


def test_store_contention_window_recruit_validation_slot_ordinal_and_ready_task_ids(tmp_path):
    project = tmp_path / "store-misc-proj"
    project.mkdir()
    store = _STORE_MOD.GestaltStore(str(project))

    run_a = store.open("open-a", "Run A", 3, mode="hard", config={"workspace_mode": "files"})["run_id"]
    run_b = store.open("open-b", "Run B", 2, mode="hard", config={"workspace_mode": "files"})["run_id"]

    # Hard mode _SLOT_GEN_RE: reserve slot s3-g1 waking before s2 keeps ordinal=3, and s1-g2 after not_started keeps ordinal=1 gen=2.
    w1 = store.prepare(run_a, "p-s1g1", "s1-g1")
    assert w1["ordinal"] == 1 and w1["generation"] == 1
    store.record(run_a, "r-s1g1", "s1-g1", "not_started", None)
    w1_retry = store.prepare(run_a, "p-s1g2", "s1-g2")
    assert w1_retry["ordinal"] == 1 and w1_retry["generation"] == 2
    store.record(run_a, "r-s1g2", "s1-g2", "started", "host-1")
    w3 = store.prepare(run_a, "p-s3g1", "s3-g1")
    assert w3["ordinal"] == 3 and w3["generation"] == 1
    store.record(run_a, "r-s3g1", "s3-g1", "started", "host-3")

    # Contention window must count per-run events, not global AUTOINCREMENT sequence numbers across concurrent runs.
    with store.connect(write=True) as conn:
        store._event(conn, run_a, "s1-g2", "merge_needs_rebase", {"agent_id": "s1-g2", "overlapping_files": ["hot.py"], "conflicting_files": ["hot.py"]})
        for i in range(45):
            store._event(conn, run_b, "parent", "noise", {"i": i})
        store._event(conn, run_a, "s3-g1", "merge_needs_rebase", {"agent_id": "s3-g1", "overlapping_files": ["hot.py"], "conflicting_files": ["hot.py"]})
    st_a = store.status(run_a)
    assert len(st_a["contention_alerts"]) == 1
    assert st_a["contention_alerts"][0]["path"] == "hot.py"
    assert st_a["contention_alerts"][0]["colliding_peers"] == ["s1-g2", "s3-g1"]

    # Recruit rejects claimed tasks and claim_recruit is gated on phase == 'exploring'.
    t_claimed = store.task_action(run_a, "res-1", {"op": "reserve", "agent_id": "s1-g2", "title": "Claimed slice"})["task"]
    with pytest.raises(ValueError, match="queued"):
        store.request_recruit(run_a, "rec-bad", {"op": "recruit", "agent_id": "s1-g2", "task_id": t_claimed["task_id"], "handoff_note": "ghost"})

    t_queued = store.task_action(run_a, "cr-q", {"op": "create", "agent_id": "s1-g2", "title": "Queued slice"})["task"]
    rec_ok = store.request_recruit(run_a, "rec-ok", {"op": "recruit", "agent_id": "s1-g2", "task_id": t_queued["task_id"], "handoff_note": "take queued"})
    assert rec_ok["state"] == "open"
    store.set_phase(run_a, "ph-land", {"op": "set_phase", "agent_id": "parent", "phase": "landing", "reason": "wrapping up"})
    with pytest.raises(ValueError, match="phase"):
        store.claim_recruit(run_a, "cl-rec-land", {"op": "claim_recruit", "agent_id": "parent", "assigned_agent_id": "s2-g1"})

    # _ready_task_ids filters readiness in SQL before LIMIT 50 (finds ready task #52 behind 51 blocked tasks).
    items = [{"id": "root", "title": "Blocking root"}]
    for i in range(52):
        items.append({"id": f"blocked_{i}", "title": f"Blocked {i}", "depends_on": ["root"]})
    items.append({"id": "late_ready", "title": "Late independent ready task"})
    batch_res = store.task_action(run_b, "b-dag", {"op": "batch", "items": items})
    store.prepare(run_b, "pb1", "s1-g1")
    store.record(run_b, "rb1", "s1-g1", "started", "hb1")
    # Claim root so root is no longer queued; all 52 blocked_* are queued-but-blocked; late_ready is queued & ready!
    store.task_action(run_b, "cl-root", {"op": "claim", "agent_id": "s1-g1", "task_id": batch_res["task_ids"]["root"]})
    alerts_b = store.alerts(run_b, "s1-g1")
    assert batch_res["task_ids"]["late_ready"] in alerts_b["ready_task_ids"]


def test_referee_budget_redaction_and_fail_closed_missing_score():
    # Embedded USD and structured budget fields must not leak numbers in either snippet or diff.
    cases = [
        ("spent=$12.50 meta.cost_usd=12.50 cost_usd = 12.50", ["$12.50", "12.50", "cost_usd"]),
        ('{"cost_usd": 12.50, "remaining_usd": "42.5"}', ["12.50", "42.5", "cost_usd", "remaining_usd"]),
        ("remaining_usd: 42.5 and budget.reached: true keeps $PATH", ["42.5", "remaining_usd", "budget.reached"]),
    ]
    for raw, forbidden in cases:
        snip = _REF_MOD.sanitize_snippet(raw)
        diff = _REF_MOD.sanitize_diff_text(raw)
        for token in forbidden:
            assert token not in snip, f"{token!r} leaked in snippet: {snip!r}"
            assert token not in diff, f"{token!r} leaked in diff: {diff!r}"
    assert "$PATH" in _REF_MOD.sanitize_snippet("remaining_usd: 42.5 keeps $PATH")

    # Missing plateau_score fails closed even when plateau_threshold <= 50.
    v_missing = _REF_MOD.parse_referee_verdict({"decision": "RESET", "reason": "no score"}, threshold=0)
    assert v_missing["decision"] == "CONTINUE"
    assert v_missing["should_reset"] is False
    assert "missing plateau_score" in v_missing["reason"]

    # extract_json_object handles adversarial braces quickly without O(N^2) blowup.
    t0 = time.monotonic()
    assert _REF_MOD.extract_json_object("{x" * 2000 + "}" * 2000) is None
    assert time.monotonic() - t0 < 1.0

    # referee.extract_json_object reuses _workflow_common.extract_json_object even when loaded standalone.
    wf_common = importlib.import_module("delphi.gestalt-work._workflow_common")
    assert _REF_MOD.extract_json_object is wf_common.extract_json_object
    ref_path = Path(__file__).resolve().parents[1] / "delphi" / "gestalt-work" / "referee.py"
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib.util, pathlib; "
                f"spec = importlib.util.spec_from_file_location('_standalone_ref', {str(ref_path)!r}); "
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
                "assert mod.extract_json_object('prefix {\"ok\": 1} suffix') == {'ok': 1}"
            ),
        ],
        env={**os.environ, "PYTHONPATH": ""},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr


def test_r2_verify_cmd_persisted_in_integration_git_and_fails_closed_on_corrupt_db(tmp_path):
    project = _init_git_repo(tmp_path / "r2-verify")
    stored_cmd = f"{sys.executable} -c 'import app; assert app.X == 1'"
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Authoritative verify_cmd in integration.git",
        request_id="open-r2-verify",
        input={"worker_count": 2, "workspace_mode": "git", "verify_cmd": stored_cmd},
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    integration_repo = Path(opened["integration_repo"])
    assert _git(integration_repo, "config", "--local", "--get", "gestalt.verifyCmd").stdout.strip() == stored_cmd

    wt = _GIT_MOD.create_worktree(project, run_id, "s1-g1")
    repo = Path(wt["repo_dir"])
    (repo / "app.py").write_text("X = 999\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "break invariant")

    # Pointing --state-dir to an empty directory cannot bypass verify_cmd via override or omission.
    empty_state = tmp_path / "empty_state_dir"
    empty_state.mkdir()
    for extra in (["--verify-cmd", "true"], []):
        proc = subprocess.run(
            [
                sys.executable,
                str(_DELPHI_CLI),
                "--state-dir",
                str(empty_state),
                "gestalt-work",
                "merge",
                "--project",
                str(project),
                "--run-id",
                run_id,
                "--agent-id",
                "s1-g1",
                "--repo-dir",
                str(repo),
                *extra,
            ],
            text=True,
            capture_output=True,
            timeout=60,
        )
        res = json.loads(proc.stdout)
        assert proc.returncode == 1 and not res["ok"]

    # Direct locked_merge rejects conflicting verify_cmd override.
    with pytest.raises(ValueError, match="verify_cmd"):
        _GIT_MOD.locked_merge(project, run_id, "s1-g1", repo, verify_cmd="true")

    # Corrupt state.sqlite3 fails closed even on a legacy repo lacking gestalt.verifyCmd.
    _git(integration_repo, "config", "--local", "--unset", "gestalt.verifyCmd")
    corrupt_state = tmp_path / "corrupt_state"
    corrupt_db = corrupt_state / "gestalt-work" / "state.sqlite3"
    corrupt_db.parent.mkdir(parents=True)
    corrupt_db.write_bytes(b"not a valid sqlite database")
    proc_corrupt = subprocess.run(
        [
            sys.executable,
            str(_DELPHI_CLI),
            "--state-dir",
            str(corrupt_state),
            "gestalt-work",
            "merge",
            "--project",
            str(project),
            "--run-id",
            run_id,
            "--agent-id",
            "s1-g1",
            "--repo-dir",
            str(repo),
        ],
        text=True,
        capture_output=True,
        timeout=60,
    )
    res_corrupt = json.loads(proc_corrupt.stdout)
    assert proc_corrupt.returncode == 1 and not res_corrupt["ok"]
    assert _GIT_MOD.git_progress_summary(project, run_id)["commit_count"] == 0


def test_r2_git_verify_reap_does_not_hang_on_detached_setsid_child(tmp_path):
    project = _init_git_repo(tmp_path / "r2-setsid")
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Bounded setsid child reap",
        request_id="open-r2-setsid",
        input={"worker_count": 2, "workspace_mode": "git"},
    )
    run_id = opened["run_id"]
    wt = _GIT_MOD.create_worktree(project, run_id, "s1-g1")
    repo = Path(wt["repo_dir"])
    (repo / "app.py").write_text("X = 2\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "touch app")

    pid_file = tmp_path / "detached.pid"
    cmd = (
        f"{sys.executable} -c "
        f"\"import os, pathlib, subprocess, time; "
        f"p = subprocess.Popen(['sleep', '20'], start_new_session=True); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); "
        f"time.sleep(20)\""
    )
    t0 = time.monotonic()
    try:
        res = _GIT_MOD.locked_merge(project, run_id, "s1-g1", repo, verify_cmd=cmd, verify_timeout=1)
        elapsed = time.monotonic() - t0
        assert not res["ok"] and res.get("timed_out") is True and res["returncode"] == 124
        assert elapsed < 7.0, f"locked_merge hung on detached setsid child: {elapsed:.2f}s"
    finally:
        if pid_file.is_file():
            try:
                os.kill(int(pid_file.read_text(encoding="utf-8").strip()), 9)
            except (OSError, ValueError):
                pass


def test_r2_git_and_isolation_rmtree_handle_0000_dirs_and_standalone_import(tmp_path):
    if os.geteuid() != 0:
        project = _init_git_repo(tmp_path / "r2-0000")
        opened = _delphi(
            project,
            "open",
            mode="hard",
            goal="Clean 0000 dirs",
            request_id="open-r2-0000",
            input={"worker_count": 2, "workspace_mode": "git"},
        )
        run_id = opened["run_id"]
        repo = Path(_GIT_MOD.create_worktree(project, run_id, "s1-g1")["repo_dir"])

        locked_sub = repo / "locked_dir" / "nested"
        locked_sub.mkdir(parents=True)
        secret_file = locked_sub / "f.txt"
        secret_file.write_text("x", encoding="utf-8")
        os.chmod(secret_file, 0o000)
        os.chmod(locked_sub, 0o000)
        os.chmod(locked_sub.parent, 0o000)
        try:
            cleaned = _GIT_MOD.cleanup_worktree(project, run_id, "s1-g1")
            assert cleaned["removed"] is True and not repo.exists()
        finally:
            if repo.exists():
                for p in (locked_sub.parent, locked_sub, secret_file):
                    if p.exists():
                        os.chmod(p, 0o700)

        iso_root = tmp_path / "iso_0000"
        iso_nested = iso_root / "a" / "b"
        iso_nested.mkdir(parents=True)
        (iso_nested / "c.txt").write_text("y", encoding="utf-8")
        os.chmod(iso_nested / "c.txt", 0o000)
        os.chmod(iso_nested, 0o000)
        os.chmod(iso_root / "a", 0o000)
        _ISO_MOD.cleanup_isolated_home(iso_root)
        assert not iso_root.exists()

    # Standalone loading without kvasir_agent on sys.path succeeds for both modules.
    repo_root = Path(__file__).resolve().parents[1]
    for mod_name in ("git_integration.py", "isolation.py"):
        mod_path = repo_root / "delphi" / "gestalt-work" / mod_name
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                (
                    "import importlib.util; "
                    f"spec = importlib.util.spec_from_file_location('_m', {str(mod_path)!r}); "
                    "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"{mod_name} standalone load failed: {proc.stderr}"


def test_r2_relay_exact_digest_isolation_stage_lead_race_and_finished_run_guards(tmp_path):
    project = tmp_path / "r2-relay-guards"
    project.mkdir()
    (project / "solver.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    store = _STORE_MOD.GestaltStore(str(project))
    opened = store.open(
        "open-r2-relay",
        "Maximize exact digest",
        2,
        mode="relay_climb",
        config={
            "keep_files": ["solver.py"],
            "eval_cmd": "true",
            "direction": "maximize",
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 0.05},
        },
        on_create=lambda _rid: {
            "baseline_score": 0.50,
            "baseline_hash": "same_ws_hash",
            "baseline_exact_digest": "exact_v1",
            "best_dir": str(tmp_path / "best"),
            "relay_dir": str(tmp_path / "relay"),
            "base_dir": str(tmp_path / "base"),
        },
    )
    run_id = opened["run_id"]
    store.prepare(run_id, "p1", "s1-g1")
    store.prepare(run_id, "p2", "s2-g1")

    # Indentation collision: same keep_hash as baseline, distinct exact_keep_digest, jumping 0.50 -> 0.99.
    store.record_relay_eval(
        run_id,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
        score=0.50,
        keep_hash="same_ws_hash",
        exact_keep_digest="exact_v1",
        duration_ms=10,
        candidate_dir=None,
        snapshot_dir=str(tmp_path / "c_v1"),
        direction="maximize",
        diversity_top_m=2,
        defer_promotion=True,
    )
    rec_v2 = store.record_relay_eval(
        run_id,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
        score=0.99,
        keep_hash="same_ws_hash",
        exact_keep_digest="exact_v2",
        duration_ms=10,
        candidate_dir=None,
        snapshot_dir=str(tmp_path / "c_v2"),
        direction="maximize",
        diversity_top_m=2,
        defer_promotion=True,
    )
    assert rec_v2["deferred_promotion"] is True

    # Bool and non-finite confirmation scores fail atomically before touching DB.
    for bad_score in (True, False, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="finite"):
            store.confirm_relay_promotion(
                run_id,
                agent_id="s1-g1",
                slot_idx=1,
                wave=1,
                keep_hash="same_ws_hash",
                exact_keep_digest="exact_v2",
                confirm_results=[{"score": 0.99, "duration_ms": 5}, {"score": bad_score, "duration_ms": 5}],
                snapshot_dir=str(tmp_path / "c_v2"),
                direction="maximize",
            )

    conf_v2 = store.confirm_relay_promotion(
        run_id,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
        keep_hash="same_ws_hash",
        exact_keep_digest="exact_v2",
        confirm_results=[{"score": 0.99, "duration_ms": 5}, {"score": 0.99, "duration_ms": 5}],
        snapshot_dir=str(tmp_path / "c_v2"),
        direction="maximize",
    )
    assert conf_v2["promoted"] is True
    assert conf_v2["decision"]["candidate_mean"] == pytest.approx(0.99)
    assert conf_v2["decision"]["incumbent_mean"] == pytest.approx(0.50)
    assert conf_v2["incumbent_score"] == pytest.approx(0.99)
    assert json.loads(store.run(run_id)["config_json"])["incumbent_exact_digest"] == "exact_v2"

    # Promotion race: peer promotes a non-deterministic incumbent (1 eval), then deterministic candidate calls confirm with [].
    store.record_relay_eval(
        run_id,
        agent_id="s2-g1",
        slot_idx=2,
        wave=1,
        score=1.20,
        keep_hash="inc_single",
        exact_keep_digest="exact_inc_single",
        duration_ms=10,
        candidate_dir=None,
        snapshot_dir=str(tmp_path / "c_inc"),
        direction="maximize",
        diversity_top_m=2,
        defer_promotion=False,
    )
    for _ in range(2):
        store.record_relay_eval(
            run_id,
            agent_id="s1-g1",
            slot_idx=1,
            wave=1,
            score=1.50,
            keep_hash="cand_race",
            exact_keep_digest="exact_cand_race",
            duration_ms=10,
            candidate_dir=None,
            snapshot_dir=str(tmp_path / "c_race"),
            direction="maximize",
            diversity_top_m=2,
            defer_promotion=True,
        )
    # Seed an existing relay_candidates row for cand_race to ensure stage_screening_lead does not delete it.
    with store.connect(write=True) as conn:
        conn.execute(
            "insert or replace into relay_candidates values(?,?,?,?,?,?,?,?)",
            (run_id, "cand_race", 1.10, "s1-g1", 1, 1, str(tmp_path / "c_race"), time.time_ns()),
        )
    race_res = store.confirm_relay_promotion(
        run_id,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
        keep_hash="cand_race",
        exact_keep_digest="exact_cand_race",
        confirm_results=[],
        snapshot_dir=str(tmp_path / "c_race"),
        direction="maximize",
    )
    assert race_res["promoted"] is False
    assert race_res["decision"]["status"] == "stage_screening_lead"
    with store.connect() as conn:
        assert conn.execute(
            "select 1 from relay_candidates where run_id=? and keep_hash='cand_race'", (run_id,)
        ).fetchone() is not None
        assert conn.execute(
            "select count(*) from events where run_id=? and kind='relay_promotion_rejected'", (run_id,)
        ).fetchone()[0] == 0
    assert store.relay_summary(run_id).get("screening_lead", {}).get("keep_hash") == "cand_race"

    # Legacy exact_keep_digest IS NULL rows still fall back to keep_hash matching.
    with store.connect(write=True) as conn:
        conn.execute(
            "insert into relay_evals values('e_leg',?,'s1-g1',1,1,0.42,'legacy_h',NULL,1,0,1,NULL,?)",
            (run_id, time.time_ns()),
        )
        _, c_obs, _ = store._relay_pair_observations(conn, run_id, {}, "legacy_h", "new_exact")
    assert len(c_obs) == 1 and c_obs[0]["score"] == pytest.approx(0.42)

    # Finished run blocks all three relay write methods.
    store.record(run_id, "r1", "s1-g1", "not_started", None)
    store.record(run_id, "r2", "s2-g1", "not_started", None)
    report = project / "final.md"
    report.write_text("Done\n", encoding="utf-8")
    store.finish(run_id, "fin-1", str(report), "completed", "")

    with pytest.raises(ValueError, match="finished"):
        store.record_relay_eval(
            run_id,
            agent_id="s1-g1",
            slot_idx=1,
            wave=1,
            score=9.99,
            keep_hash="after_fin",
            duration_ms=1,
            candidate_dir=None,
            snapshot_dir=str(tmp_path / "af"),
            direction="maximize",
            diversity_top_m=2,
        )
    with pytest.raises(ValueError, match="finished"):
        store.confirm_relay_promotion(
            run_id,
            agent_id="s1-g1",
            slot_idx=1,
            wave=1,
            keep_hash="after_fin",
            exact_keep_digest="after_fin_ex",
            confirm_results=[{"score": 9.99}],
            snapshot_dir=str(tmp_path / "af"),
            direction="maximize",
        )
    with pytest.raises(ValueError, match="finished"):
        store.record_relay_leg_complete(
            run_id,
            agent_id="s1-g1",
            improved_global=False,
            starting_score=1.20,
            stop_reason="completed",
        )
    assert store.relay_summary(run_id)["incumbent_score"] == pytest.approx(1.20)


def test_r2_store_batch_deps_terminal_worker_ready_ids_effort_symlink_and_echo_fold(tmp_path):
    project = tmp_path / "r2-store-misc"
    project.mkdir()
    store = _STORE_MOD.GestaltStore(str(project))
    opened = store.open("open-misc", "R2 store invariants", 2, mode="hard", config={"workspace_mode": "files"})
    run_id = opened["run_id"]
    assert opened["config"] == {
        "worker_count": 2,
        "max_total_workers": 8,
        "stagger_seconds": 20,
        "quick_retire_seconds": 300,
        "workspace_mode": "files",
        "verify_cmd": None,
        "reviewer_on_landing": False,
    }
    store.prepare(run_id, "p1", "s1-g1")
    store.record(run_id, "r1", "s1-g1", "started", "h1")
    store.prepare(run_id, "p2", "s2-g1")
    store.record(run_id, "r2", "s2-g1", "started", "h2")

    # 1. Batch redeclare with identical deps succeeds; mutating existing task's deps fails atomically.
    batch_items = [
        {"id": "a", "title": "Task A"},
        {"id": "b", "title": "Task B", "depends_on": ["a"]},
        {"id": "c", "title": "Task C"},
    ]
    b1 = store.task_action(run_id, "b1", {"op": "batch", "agent_id": "s1-g1", "items": batch_items})
    b2 = store.task_action(run_id, "b2", {"op": "batch", "agent_id": "s2-g1", "items": batch_items})
    assert b2["task_ids"] == b1["task_ids"]

    with pytest.raises(ValueError, match="Existing title has another task definition"):
        store.task_action(
            run_id,
            "b3-mutate",
            {
                "op": "batch",
                "agent_id": "s2-g1",
                "items": [
                    {"id": "a", "title": "Task A"},
                    {"id": "c", "title": "Task C", "depends_on": ["a"]},
                    {"id": "d", "title": "Should Rollback"},
                ],
            },
        )
    assert store.status(run_id)["task_counts"].get("queued") == 3
    with store.connect() as conn:
        assert store._task(conn, run_id, b1["task_ids"]["c"])["depends_on"] == []

    # 2. status()["ready_task_ids"] is not truncated by the 20-task page limit.
    many = [{"id": "blocker", "title": "Blocker root"}]
    for i in range(22):
        many.append({"id": f"blk_{i}", "title": f"Blocked leaf {i}", "depends_on": ["blocker"]})
    many.append({"id": "late_ready", "title": "Late ready task"})
    b_many = store.task_action(run_id, "b-many", {"op": "batch", "items": many})
    store.task_action(run_id, "cl-a", {"op": "claim", "agent_id": "s1-g1", "task_id": b1["task_ids"]["a"]})
    store.task_action(run_id, "cl-blk", {"op": "claim", "agent_id": "s2-g1", "task_id": b_many["task_ids"]["blocker"]})
    st_page = store.status(run_id, limit=20)
    assert b_many["task_ids"]["late_ready"] in st_page["ready_task_ids"]
    assert st_page["generation_stats"]["ready_tasks"] == len(st_page["ready_task_ids"])

    # 3. Hard-mode echo folding distinguishes distinct snapshot file contents and limitations.
    bench = project / "bench.json"
    bench.write_text('{"score": 0.50}\n', encoding="utf-8")
    p_fact1 = store.publish(
        run_id,
        "pub-f1",
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "FACT",
            "summary": "Benchmark measurement recorded",
            "limitations": "small batch only",
            "paths": [str(bench)],
        },
    )
    bench.write_text('{"score": 0.95}\n', encoding="utf-8")
    p_fact2 = store.publish(
        run_id,
        "pub-f2",
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "FACT",
            "summary": "Benchmark measurement recorded",
            "limitations": "small batch only",
            "paths": [str(bench)],
        },
    )
    assert not p_fact2.get("echo_folded") and p_fact2["publication_id"] != p_fact1["publication_id"]
    assert "0.95" in Path(p_fact2["files"][0]["snapshot_path"]).read_text(encoding="utf-8")

    p_fact3 = store.publish(
        run_id,
        "pub-f3",
        {
            "op": "note",
            "agent_id": "s1-g1",
            "kind": "FACT",
            "summary": "Benchmark measurement recorded",
            "limitations": "full dataset",
            "paths": [str(bench)],
        },
    )
    assert not p_fact3.get("echo_folded") and p_fact3["publication_id"] != p_fact2["publication_id"]

    p_fact4 = store.publish(
        run_id,
        "pub-f4",
        {
            "op": "note",
            "agent_id": "s2-g1",
            "kind": "FACT",
            "summary": "Benchmark measurement recorded",
            "limitations": "full dataset",
            "paths": [str(bench)],
        },
    )
    assert p_fact4.get("echo_folded") is True and p_fact4["duplicate_of"] == p_fact3["publication_id"]

    # 4. Symlink loop in _file() raises ValueError (maps to invalid_input via ka_delphi, not RuntimeError).
    loop_a = project / "loop_a"
    loop_b = project / "loop_b"
    os.symlink(loop_b, loop_a)
    os.symlink(loop_a, loop_b)
    with pytest.raises(ValueError, match="resolved"):
        store._file(str(loop_a))
    bad_note = _delphi(
        project,
        "update",
        run_id=run_id,
        request_id="req-loop",
        input={"op": "note", "agent_id": "s1-g1", "kind": "FACT", "summary": "Loop test", "paths": [str(loop_a)]},
    )
    assert not bad_note["ok"] and bad_note.get("error_type") == "invalid_input"

    # 5. Active-run effort_summary uses live wall clock instead of reporting 0.0.
    one_hour_ago = time.time_ns() - 3600 * 1_000_000_000
    with store.connect(write=True) as conn:
        conn.execute("update runs set created_ns=? where run_id=?", (one_hour_ago, run_id))
        conn.execute("update workers set started_ns=? where run_id=? and agent_id='s1-g1'", (one_hour_ago, run_id))
        conn.execute("update events set created_ns=? where run_id=?", (one_hour_ago, run_id))
    eff = store.status(run_id)["effort_summary"]
    assert eff["wall_hours"] >= 0.99
    assert eff["working_agent_hours"] >= 0.99

    # 6. Terminal worker cannot create tasks, publish notes, or complete tasks.
    store.record(run_id, "r1-fail", "s1-g1", "failed", None)
    with pytest.raises(ValueError, match="Ended worker"):
        store.task_action(run_id, "cr-term", {"op": "create", "agent_id": "s1-g1", "title": "After failure"})
    with pytest.raises(ValueError, match="Ended worker"):
        store.publish(run_id, "note-term", {"op": "note", "agent_id": "s1-g1", "kind": "FACT", "summary": "Late fact"})
    with pytest.raises(ValueError, match="Ended worker"):
        store.publish(
            run_id,
            "done-term",
            {
                "op": "done",
                "agent_id": "s1-g1",
                "task_id": b1["task_ids"]["a"],
                "claim_version": 1,
                "summary": "Verified pytest passed 10/10",
            },
        )
    assert store.worker(run_id, "s1-g1")["tasks_completed"] == 0
    with store.connect() as conn:
        assert store._task(conn, run_id, b1["task_ids"]["a"])["state"] == "claimed"

    # 7. SKILL.md omits unsupported must_not_regress_gates and stays under 4500 chars.
    skill_md = (Path(__file__).resolve().parents[1] / "skills" / "delphi-gestalt-work" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "must_not_regress_gates" not in skill_md
    assert len(skill_md) < 4500


def test_r3_gestalt_cli_call_catches_runtime_and_subprocess_errors(tmp_path, monkeypatch, capsys):
    project = tmp_path / "cli-call-err"
    project.mkdir()
    (project / "solver.py").write_text("X = 1\n", encoding="utf-8")
    req_file = tmp_path / "open_fail.json"
    req_file.write_text(
        json.dumps(
            {
                "project": str(project),
                "workflow": "gestalt_work",
                "action": "open",
                "mode": "relay_climb",
                "goal": "Baseline fails",
                "request_id": "open-fail-base",
                "input": {
                    "keep_files": ["solver.py"],
                    "eval_cmd": f"{sys.executable} -c \"import sys; sys.stderr.write('BOOM_EVAL_ERR\\n'); raise SystemExit(2)\"",
                    "direction": "maximize",
                    "worker_count": 2,
                },
            }
        ),
        encoding="utf-8",
    )

    rc, res = _run_gestalt_cli(project, "call", "--json-file", str(req_file))
    assert rc == 1
    assert res["ok"] is False
    assert res["error_type"] == "state_error"
    assert "BOOM_EVAL_ERR" in res["error"]
    assert len(res["error"]) <= 1200

    cli_mod = importlib.import_module("delphi.gestalt-work.cli")
    long_tail = "TAIL_MARKER_END"
    monkeypatch.setattr(
        cli_mod,
        "dispatch_checked",
        lambda _data: (_ for _ in ()).throw(RuntimeError("HEAD_SUMMARY\n" + ("x" * 2000) + "\n" + long_tail)),
    )
    rc_long = cli_mod.main(["call", "--json-file", str(req_file)])
    out_long = json.loads(capsys.readouterr().out)
    assert rc_long == 1
    assert out_long["ok"] is False and out_long["error_type"] == "state_error"
    assert len(out_long["error"]) <= 1200
    assert "HEAD_SUMMARY" in out_long["error"] and long_tail in out_long["error"]

    monkeypatch.setattr(
        cli_mod,
        "dispatch_checked",
        lambda _data: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="git", timeout=15)),
    )
    rc_sub = cli_mod.main(["call", "--json-file", str(req_file)])
    out_sub = json.loads(capsys.readouterr().out)
    assert rc_sub == 1
    assert out_sub["ok"] is False and out_sub["error_type"] == "state_error"
    assert "timed out" in out_sub["error"]


def test_r3_async_not_started_recovery_and_terminal_worker_cannot_retire(tmp_path):
    project = tmp_path / "async-retire-r3"
    project.mkdir()
    store = _STORE_MOD.GestaltStore(str(project))

    opened_async = store.open("open-async", "Recover failed launch", 2, mode="async_collaboration")
    run_async = opened_async["run_id"]
    w1 = store.prepare(run_async, "p-w1", "w1")
    w2 = store.prepare(run_async, "p-w2", "w2")
    assert w1["ordinal"] == 1 and w2["ordinal"] == 2

    store.record(run_async, "r-w1-ns", "w1", "not_started", None)
    w1_retry = store.prepare(run_async, "p-w1-retry", "w1_retry")
    assert w1_retry["ordinal"] == 1 and w1_retry["generation"] == 1

    with pytest.raises(ValueError, match="worker_count is already prepared"):
        store.prepare(run_async, "p-w3-over", "w3")

    store.record(run_async, "r-w1r-start", "w1_retry", "started", "host-1")
    store.record(run_async, "r-w1r-end", "w1_retry", "ended", None)
    with pytest.raises(ValueError, match="worker_count is already prepared"):
        store.prepare(run_async, "p-w3-still-over", "w3")
    w1_follow = store.prepare(run_async, "p-w1-f2", "w1_f2", followup_of="w1_retry")
    assert w1_follow["ordinal"] == 1 and w1_follow["generation"] == 2

    opened_hard = store.open("open-hard-ret", "Protect retired_reason", 2, mode="hard", config={"workspace_mode": "files"})
    run_hard = opened_hard["run_id"]
    store.prepare(run_hard, "ph-1", "s1-g1")
    store.record(run_hard, "rh-1s", "s1-g1", "started", "host-h1")
    store.record(run_hard, "rh-1c", "s1-g1", "cancelled", None)
    with store.connect(write=True) as conn:
        conn.execute(
            "update workers set retired_reason='plateau_reset' where run_id=? and agent_id='s1-g1'",
            (run_hard,),
        )

    with pytest.raises(ValueError, match="Ended worker cannot retire"):
        store.retire(
            run_hard,
            "ret-cancelled",
            {"op": "retire", "agent_id": "s1-g1", "outcome": "completed_slice", "summary": "stale retire"},
        )
    assert store.worker(run_hard, "s1-g1")["retired_reason"] == "plateau_reset"

    store.prepare(run_hard, "ph-2", "s2-g1")
    store.record(run_hard, "rh-2ns", "s2-g1", "not_started", None)
    with pytest.raises(ValueError, match="Ended worker cannot retire"):
        store.retire(
            run_hard,
            "ret-ns",
            {"op": "retire", "agent_id": "s2-g1", "outcome": "no_work", "summary": "never ran"},
        )
    with store.connect() as conn:
        assert conn.execute(
            "select count(*) from events where run_id=? and kind='worker_retired'",
            (run_hard,),
        ).fetchone()[0] == 0


def test_r3_deterministic_sub_se_rejects_cleanly_without_sticking_screening_lead(tmp_path):
    project = tmp_path / "det-sub-se"
    project.mkdir()
    (project / "solver.py").write_text("SCORE = 0.50\n", encoding="utf-8")
    (project / "eval.py").write_text("import solver\nprint(f'kvasir_score={solver.SCORE}')\n", encoding="utf-8")

    opened = _delphi(
        project,
        "open",
        mode="relay_climb",
        goal="Deterministic sub-SE rejection",
        request_id="open-sub-se",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{sys.executable} eval.py",
            "direction": "maximize",
            "worker_count": 2,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "se_floor": 0.05},
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    base_hash = opened["config"]["baseline_hash"]
    store = _STORE_MOD.GestaltStore(str(project))
    assert _delphi(project, "prepare", run_id=run_id, agent_id="s1-g1", request_id="p-se1")["ok"]
    staged = _RELAY_EVAL_MOD.stage_relay_leg(project, run_id, "s1-g1")

    # Evaluate baseline twice so incumbent is deterministically verified (>=2 identical evals in relay_evals).
    for _ in range(2):
        res_base = _RELAY_EVAL_MOD.evaluate_relay_candidate(project, run_id, "s1-g1")
        assert res_base["ok"]

    # Sub-SE deterministic candidate (0.52 vs 0.50, gain=0.02 <= se_floor=0.05).
    (Path(staged["work_dir"]) / "solver.py").write_text("SCORE = 0.52\n", encoding="utf-8")
    res_first = _RELAY_EVAL_MOD.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res_first["ok"] and not res_first["improved_global"]
    assert res_first["promotion_decision"]["status"] == "reject"
    assert res_first["promotion_decision"]["reasons"] == ["gain_within_se"]

    # On the 2nd eval, relay_pair_deterministic is True, so relay_eval passes confirm_results=[].
    assert store.relay_pair_deterministic(run_id, res_first["keep_hash"], res_first.get("exact_keep_digest")) is True
    res_second = _RELAY_EVAL_MOD.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res_second["ok"] and not res_second["improved_global"]
    assert res_second["promotion_decision"]["status"] == "reject"
    assert res_second["promotion_decision"]["reasons"] == ["gain_within_se"]
    assert res_second["promotion_decision"]["confirmation_skipped_reason"] == "deterministic_verified"

    summary = store.relay_summary(run_id)
    assert summary.get("screening_lead") is None
    assert summary["incumbent_hash"] == base_hash
    assert summary["top_candidates"][0]["keep_hash"] == base_hash
    with store.connect() as conn:
        rej_count = conn.execute(
            "select count(*) from events where run_id=? and kind='relay_promotion_rejected'",
            (run_id,),
        ).fetchone()[0]
    assert rej_count == 2


def test_r3_locked_merge_blocks_finished_run_and_cleanup_archives_unmerged_commits(tmp_path):
    project = _init_git_repo(tmp_path / "fin-and-cleanup")
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Block finished merge and archive unmerged commits",
        request_id="open-fin-clean",
        input={"worker_count": 3, "workspace_mode": "git"},
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    store = _STORE_MOD.GestaltStore(str(project))
    store.prepare(run_id, "p1", "s1-g1")
    store.record(run_id, "r1s", "s1-g1", "started", "h1")
    store.prepare(run_id, "p2", "s2-g1")
    store.record(run_id, "r2s", "s2-g1", "started", "h2")
    store.prepare(run_id, "p3", "s3-g1")
    store.record(run_id, "r3s", "s3-g1", "started", "h3")

    r1 = Path(_GIT_MOD.create_worktree(project, run_id, "s1-g1")["repo_dir"])
    r2 = Path(_GIT_MOD.create_worktree(project, run_id, "s2-g1")["repo_dir"])
    r3 = Path(_GIT_MOD.create_worktree(project, run_id, "s3-g1")["repo_dir"])

    # s1-g1 merges peer_merged.py while active.
    (r1 / "peer_merged.py").write_text("PEER = 1\n", encoding="utf-8")
    _git(r1, "add", "peer_merged.py")
    _git(r1, "commit", "-q", "-m", "merge peer")
    assert _GIT_MOD.locked_merge(project, run_id, "s1-g1", r1)["ok"]

    # s2-g1 commits unmerged work, hits needs_rebase (origin/gestalt/<run_id> diverges), plus staged & unstaged edits.
    (r2 / "unmerged_work.py").write_text("SAVED_COMMIT = 42\n", encoding="utf-8")
    _git(r2, "add", "unmerged_work.py")
    _git(r2, "commit", "-q", "-m", "local unmerged commit")
    m2_rebase = _GIT_MOD.locked_merge(project, run_id, "s2-g1", r2)
    assert not m2_rebase["ok"] and m2_rebase.get("needs_rebase") is True
    (r2 / "staged_wip.py").write_text("STAGED_WIP = 7\n", encoding="utf-8")
    _git(r2, "add", "staged_wip.py")
    (r2 / "app.py").write_text("X = 99\n", encoding="utf-8")

    clean2 = _GIT_MOD.cleanup_worktree(project, run_id, "s2-g1")
    assert clean2["removed"] is True and clean2["archived_patch"] is not None
    patch2 = Path(clean2["archived_patch"]).read_text(encoding="utf-8")
    assert "SAVED_COMMIT = 42" in patch2
    assert "STAGED_WIP = 7" in patch2
    assert "X = 99" in patch2
    assert "peer_merged.py" not in patch2

    # Cleanly merged s1-g1 with no extra commits or dirty edits produces no archive patch.
    clean1 = _GIT_MOD.cleanup_worktree(project, run_id, "s1-g1")
    assert clean1["removed"] is True and clean1["archived_patch"] is None

    # s3-g1 has a clean working tree with an unmerged commit after verify_failed; also prepare rebase to test finished run.
    _git(r3, "fetch", "origin")
    _git(r3, "rebase", f"origin/gestalt/{run_id}")
    (r3 / "late_feature.py").write_text("LATE = 1\n", encoding="utf-8")
    _git(r3, "add", "late_feature.py")
    _git(r3, "commit", "-q", "-m", "late feature")

    # Finish the run, then confirm locked_merge (pre-lock) and _log_git_event reject mutations.
    for aid in ("s1-g1", "s2-g1", "s3-g1"):
        store.record(run_id, f"end-{aid}", aid, "ended", None)
    final_md = project / "final_hard.md"
    final_md.write_text("Finished\n", encoding="utf-8")
    store.finish(run_id, "fin-hard", str(final_md), "completed", "")

    verify_marker = tmp_path / "should_not_run.txt"
    late_merge = _GIT_MOD.locked_merge(
        project,
        run_id,
        "s3-g1",
        r3,
        verify_cmd=f"echo ran > {verify_marker}",
    )
    assert late_merge["ok"] is False and late_merge.get("run_finished") is True
    assert not verify_marker.exists()
    assert _GIT_MOD.git_progress_summary(project, run_id)["commit_count"] == 1

    with store.connect() as conn:
        ev_before = conn.execute("select count(*) from events where run_id=?", (run_id,)).fetchone()[0]
    _GIT_MOD._log_git_event(project, run_id, "s3-g1", "code_merged", {"agent_id": "s3-g1", "commit": "deadbeef"})
    with store.connect() as conn:
        ev_after = conn.execute("select count(*) from events where run_id=?", (run_id,)).fetchone()[0]
    assert ev_after == ev_before

    # Cleanup of s3-g1 (clean working tree, 1 unmerged commit ahead of origin) archives late_feature.py.
    clean3 = _GIT_MOD.cleanup_worktree(project, run_id, "s3-g1")
    assert clean3["removed"] is True and clean3["archived_patch"] is not None
    assert "LATE = 1" in Path(clean3["archived_patch"]).read_text(encoding="utf-8")

    # Under merge.lock race: run finishes while verify_cmd is executing -> locked_merge refuses to push.
    opened2 = _delphi(
        project,
        "open",
        mode="hard",
        goal="Mid-verify finish race",
        request_id="open-race-fin",
        input={"worker_count": 2, "workspace_mode": "git"},
    )
    assert opened2["ok"], opened2
    run_id2 = opened2["run_id"]
    store.prepare(run_id2, "p2-1", "s1-g1")
    store.record(run_id2, "r2-1s", "s1-g1", "started", "hr1")
    store.record(run_id2, "r2-1e", "s1-g1", "ended", None)
    r_race = Path(_GIT_MOD.create_worktree(project, run_id2, "s1-g1")["repo_dir"])
    (r_race / "race.py").write_text("RACE = 1\n", encoding="utf-8")
    _git(r_race, "add", "race.py")
    _git(r_race, "commit", "-q", "-m", "race commit")

    finish_script = tmp_path / "finish_mid_verify.py"
    finish_script.write_text(
        "import importlib, sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "store = importlib.import_module('delphi.gestalt-work.store').GestaltStore(sys.argv[1])\n"
        "store.finish(sys.argv[2], 'fin-mid-verify', sys.argv[3], 'completed', '')\n",
        encoding="utf-8",
    )
    race_res = _GIT_MOD.locked_merge(
        project,
        run_id2,
        "s1-g1",
        r_race,
        verify_cmd=f"{sys.executable} {finish_script} {project} {run_id2} {final_md}",
    )
    assert race_res["ok"] is False and race_res.get("run_finished") is True
    assert _GIT_MOD.git_progress_summary(project, run_id2)["commit_count"] == 0
    with store.connect() as conn:
        assert conn.execute(
            "select count(*) from events where run_id=? and kind='code_merged'",
            (run_id2,),
        ).fetchone()[0] == 0

    # Standalone git integration without any state.sqlite3 still merges cleanly.
    standalone = _init_git_repo(tmp_path / "standalone-git")
    _GIT_MOD.init_integration_repo(standalone, "standalone_run")
    rw = Path(_GIT_MOD.create_worktree(standalone, "standalone_run", "w1")["repo_dir"])
    (rw / "solo.py").write_text("SOLO = 1\n", encoding="utf-8")
    _git(rw, "add", "solo.py")
    _git(rw, "commit", "-q", "-m", "solo commit")
    solo_res = _GIT_MOD.locked_merge(standalone, "standalone_run", "w1", rw)
    assert solo_res["ok"] is True
    assert _GIT_MOD.git_progress_summary(standalone, "standalone_run")["commit_count"] == 1
