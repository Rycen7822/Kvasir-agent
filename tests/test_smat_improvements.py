"""Behavioral tests for SMAT-inspired Kvasir-agent improvements (P0-1, P0-2, P1-1, P1-2)."""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from kvasir_agent.api import call_tool
from kvasir_agent.services.effort import evaluate_collective_bar, summarize_gestalt_effort
from kvasir_agent.services.evidence import EvidenceService, TERMINAL
from kvasir_agent.services.research_state import ResearchState

_GW_GIT = importlib.import_module("delphi.gestalt-work.git_integration")
_GW_WF = importlib.import_module("delphi.gestalt-work.hard_workflow")


def _delphi(project: Path, action: str, **kwargs) -> dict:
    return call_tool("ka_delphi", {"project": str(project), "workflow": "gestalt_work", "action": action, **kwargs})


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)


def _init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / ".gitignore").write_text(".kvasir/\n.work/\nKvasir-agent/\n", encoding="utf-8")
    (path / "media.py").write_text("CODECS = ['pcm']\n", encoding="utf-8")
    (path / "other.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(path, "add", ".gitignore", "media.py", "other.py")
    _git(path, "commit", "-q", "-m", "init")
    return path


def _wait_run(project: Path, run_id: str, timeout: float = 20.0) -> dict:
    service = EvidenceService(str(project))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rec = service.status(run_id)
        if rec["status"] in TERMINAL:
            return rec
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not finish in {timeout}s")


def test_p0_1_asymmetric_active_board_and_kv_safe_search(tmp_path):
    project = tmp_path / "p0-1-board"
    project.mkdir()

    opened = _delphi(project, "open", mode="hard", goal="Build codec library", request_id="open-1", input={"worker_count": 2, "workspace_mode": "files"})
    assert opened["ok"]
    run_id = opened["run_id"]
    # Default hard config still keeps the legacy 7-key snapshot when starting_workers is omitted.
    assert "starting_workers" not in opened["config"]

    for idx, aid in enumerate(("s1-g1", "s2-g1"), 1):
        assert _delphi(project, "prepare", run_id=run_id, agent_id=aid, request_id=f"prep-{idx}")["ok"]
        assert _delphi(project, "record", run_id=run_id, agent_id=aid, status="started", host_agent_id=f"h-{idx}", request_id=f"rec-{idx}")["ok"]

    # Post early FACT, BLOCKED, FAIL, and a DONE task.
    fact1 = _delphi(project, "update", run_id=run_id, request_id="f1", input={
        "op": "note", "agent_id": "s1-g1", "kind": "FACT", "summary": "spec_v1 decoder expects 16-bit PCM frames",
    })
    assert fact1["ok"]
    blk1 = _delphi(project, "update", run_id=run_id, request_id="b1", input={
        "op": "note", "agent_id": "s1-g1", "kind": "BLOCKED", "summary": "blocked_ffmpeg missing header build dependency",
    })
    assert blk1["ok"]
    fail1 = _delphi(project, "update", run_id=run_id, request_id="fail1", input={
        "op": "note", "agent_id": "s1-g1", "kind": "FAIL", "summary": "fft_shortcut fails unit tests with 12% drift",
    })
    assert fail1["ok"]
    task_res = _delphi(project, "update", run_id=run_id, request_id="t1", input={
        "op": "reserve", "agent_id": "s2-g1", "title": "Implement core parser",
    })
    done1 = _delphi(project, "update", run_id=run_id, request_id="d1", input={
        "op": "done", "agent_id": "s2-g1", "task_id": task_res["task"]["task_id"],
        "claim_version": task_res["task"]["claim_version"],
        "summary": "Core parser passes pytest tests/test_parser.py (14 passed)",
    })
    assert done1["ok"]

    # Push >20 filler tasks so early FACT scrolls past default status(limit=20) event window.
    for i in range(22):
        assert _delphi(project, "update", run_id=run_id, request_id=f"fill-{i}", input={
            "op": "create", "agent_id": "s1-g1", "title": f"Filler slice {i}",
        })["ok"]

    # Read-only search retrieves early FACT past limit=20.
    found = _delphi(project, "status", run_id=run_id, input={"query": "spec_v1 pcm", "kind": "FACT"})
    assert found["ok"] and found["total_matches"] == 1
    assert found["matches"][0]["publication_id"] == fact1["publication_id"]

    # Supersede FACT v1 -> FACT v2; active search returns only v2, include_inactive returns both.
    fact2 = _delphi(project, "update", run_id=run_id, request_id="f2", input={
        "op": "note", "agent_id": "s2-g1", "kind": "FACT",
        "summary": "spec_v2 decoder switched to 32-bit float PCM frames",
        "supersedes": fact1["publication_id"],
    })
    assert fact2["ok"] and fact2["superseded_publication_id"] == fact1["publication_id"]
    active_pcm = _delphi(project, "status", run_id=run_id, input={"query": "pcm", "kind": "FACT"})
    assert [m["publication_id"] for m in active_pcm["matches"]] == [fact2["publication_id"]]
    all_pcm = _delphi(project, "status", run_id=run_id, input={"query": "pcm", "kind": "FACT", "include_inactive": True})
    assert {m["publication_id"] for m in all_pcm["matches"]} == {fact1["publication_id"], fact2["publication_id"]}

    # Retract cleared BLOCKED note -> hidden from active search, preserved in include_inactive.
    retracted = _delphi(project, "update", run_id=run_id, request_id="ret-b1", input={
        "op": "retract", "agent_id": "s2-g1", "publication_id": blk1["publication_id"], "reason": "Header installed",
    })
    assert retracted["ok"] and retracted["retracted_by"] == "s2-g1"
    assert _delphi(project, "status", run_id=run_id, input={"query": "blocked_ffmpeg", "kind": "BLOCKED"})["total_matches"] == 0
    assert _delphi(project, "status", run_id=run_id, input={"query": "blocked_ffmpeg", "kind": "BLOCKED", "include_inactive": True})["total_matches"] == 1

    # Retracted FACT can be re-posted without echo-folding onto the inactive row.
    assert _delphi(project, "update", run_id=run_id, request_id="ret-f2", input={
        "op": "retract", "agent_id": "s2-g1", "publication_id": fact2["publication_id"], "reason": "Reverting",
    })["ok"]
    reposted = _delphi(project, "update", run_id=run_id, request_id="f2-repost", input={
        "op": "note", "agent_id": "s1-g1", "kind": "FACT",
        "summary": "spec_v2 decoder switched to 32-bit float PCM frames",
    })
    assert reposted["ok"] and not reposted.get("echo_folded") and reposted["publication_id"] != fact2["publication_id"]

    # Asymmetric immutability: FAIL and DONE can NEVER be retracted or superseded.
    for target_id in (fail1["publication_id"], done1["publication_id"]):
        err_ret = _delphi(project, "update", run_id=run_id, request_id=f"bad-ret-{target_id}", input={
            "op": "retract", "agent_id": "s2-g1", "publication_id": target_id, "reason": "try hide",
        })
        assert not err_ret["ok"] and "immutable" in err_ret["error"].lower()
        err_sup = _delphi(project, "update", run_id=run_id, request_id=f"bad-sup-{target_id}", input={
            "op": "note", "agent_id": "s2-g1", "kind": "FAIL",
            "summary": "Attempted override passes pytest locally",
            "supersedes": target_id,
        })
        assert not err_sup["ok"]

    # Both FAIL and DONE remain visible in default active search.
    assert _delphi(project, "status", run_id=run_id, input={"query": "fft_shortcut"})["total_matches"] == 1
    assert _delphi(project, "status", run_id=run_id, input={"query": "core parser"})["total_matches"] == 1

    st = _delphi(project, "status", run_id=run_id)
    assert st["known_coverage"]["fact_count"] == 1
    assert st["known_coverage"]["curated_inactive_count"] == 3


def test_p0_2_pre_rebase_contention_probe_and_verify_failed_logging(tmp_path):
    project = _init_git_repo(tmp_path / "p0-2-git")
    opened = _delphi(project, "open", mode="hard", goal="Add audio codecs", request_id="open-git", input={"worker_count": 3, "workspace_mode": "git"})
    assert opened["ok"]
    run_id = opened["run_id"]

    worktrees = {}
    for idx, aid in enumerate(("s1-g1", "s2-g1", "s3-g1"), 1):
        assert _delphi(project, "prepare", run_id=run_id, agent_id=aid, request_id=f"p-{idx}")["ok"]
        assert _delphi(project, "record", run_id=run_id, agent_id=aid, status="started", host_agent_id=f"h-{idx}", request_id=f"r-{idx}")["ok"]
        wt = _GW_GIT.create_worktree(project, run_id, aid)
        worktrees[aid] = Path(wt["repo_dir"])

    # s1-g1 modifies media.py and merges cleanly.
    (worktrees["s1-g1"] / "media.py").write_text("CODECS = ['pcm', 'aac']\n", encoding="utf-8")
    _git(worktrees["s1-g1"], "add", "media.py")
    _git(worktrees["s1-g1"], "commit", "-q", "-m", "add aac")
    m1 = _GW_GIT.locked_merge(project, run_id, "s1-g1", worktrees["s1-g1"])
    assert m1["ok"]

    # s2-g1 fails verify_cmd first -> verify_failed event logged!
    (worktrees["s2-g1"] / "media.py").write_text("CODECS = ['pcm', 'opus']\n", encoding="utf-8")
    _git(worktrees["s2-g1"], "add", "media.py")
    _git(worktrees["s2-g1"], "commit", "-q", "-m", "add opus")
    vf = _GW_GIT.locked_merge(project, run_id, "s2-g1", worktrees["s2-g1"], verify_cmd="exit 2")
    assert not vf["ok"] and vf.get("verify_failed")

    # s2-g1 and s3-g1 both collide on media.py (pre-rebase content conflict).
    m2 = _GW_GIT.locked_merge(project, run_id, "s2-g1", worktrees["s2-g1"])
    assert not m2["ok"] and m2["needs_rebase"]
    assert "media.py" in m2["overlapping_files"] and "media.py" in m2["conflicting_files"]

    (worktrees["s3-g1"] / "media.py").write_text("CODECS = ['pcm', 'wma']\n", encoding="utf-8")
    (worktrees["s3-g1"] / "other.py").write_text("VALUE = 99\n", encoding="utf-8")
    _git(worktrees["s3-g1"], "add", "media.py", "other.py")
    _git(worktrees["s3-g1"], "commit", "-q", "-m", "add wma and touch other")
    m3 = _GW_GIT.locked_merge(project, run_id, "s3-g1", worktrees["s3-g1"])
    assert not m3["ok"] and m3["needs_rebase"]
    assert "media.py" in m3["conflicting_files"] and "other.py" not in m3["overlapping_files"]

    # Status and peer alerts surface CONTENTION_ALERT for media.py (2 colliding peers), plus verify_failed count in effort_summary.
    st = _delphi(project, "status", run_id=run_id, input={"agent_id": "s1-g1"})
    alerts = st["alerts"]["contention_alerts"]
    assert len(alerts) == 1
    assert alerts[0]["path"] == "media.py"
    assert alerts[0]["colliding_peers"] == ["s2-g1", "s3-g1"]
    assert alerts[0]["content_conflict_count"] == 2
    assert st["effort_summary"]["verify_failed_count"] == 1
    assert st["effort_summary"]["merge_conflicts"] == 2


def test_p1_1_elastic_starting_workers_recruit_and_toctou_expiry(tmp_path):
    project = tmp_path / "p1-1-elastic"
    project.mkdir()

    opened = _delphi(project, "open", mode="hard", goal="Build encoder pipeline", request_id="open-el", input={
        "worker_count": 3,
        "starting_workers": 1,
        "max_total_workers": 6,
        "stagger_seconds": 0,
        "workspace_mode": "files",
        "referee_enabled": False,
        "worker_home_isolation": False,
    })
    assert opened["ok"] and opened["config"]["starting_workers"] == 1
    run_id = opened["run_id"]
    seen_prompts: dict[str, str] = {}

    def fake_agent(*, prompt, schema, role, type_name, workspace, model):
        async def _run():
            # Identify agent_id from runtime section header.
            agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]
            seen_prompts[agent_id] = prompt
            if agent_id == "s1-g1":
                b = _delphi(project, "update", run_id=run_id, request_id="batch-1", input={
                    "op": "batch", "agent_id": agent_id,
                    "items": [
                        {"id": "vid", "title": "Build MPEG-4 encoder"},
                        {"id": "aud", "title": "Build AAC encoder"},
                    ],
                })
                tid_vid = b["tasks"][0]["task_id"]
                tid_aud = b["tasks"][1]["task_id"]
                cl = _delphi(project, "update", run_id=run_id, request_id="claim-vid", input={
                    "op": "claim", "agent_id": agent_id, "task_id": tid_vid,
                })
                # Recruit a reserve peer specifically for AAC encoder!
                rec = _delphi(project, "update", run_id=run_id, request_id="rec-aud", input={
                    "op": "recruit", "agent_id": agent_id, "task_id": tid_aud,
                    "handoff_note": "Implement AAC audio encoder module in parallel",
                    "priority": "urgent",
                })
                assert rec["ok"]
                # Give reserve slot a brief moment to claim the recruit ticket while s1-g1 works.
                await asyncio.sleep(0.15)
                assert _delphi(project, "update", run_id=run_id, request_id="done-vid", input={
                    "op": "done", "agent_id": agent_id, "task_id": tid_vid,
                    "claim_version": cl["task"]["claim_version"],
                    "summary": "MPEG-4 encoder passed pytest tests/test_vid.py (4 passed)",
                })["ok"]
                assert _delphi(project, "update", run_id=run_id, request_id="ret-s1", input={
                    "op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "MPEG-4 done",
                })["ok"]
                return {"outcome": "completed_slice", "completed_task_ids": [tid_vid], "merged_commits": [], "summary": "MPEG-4 done"}

            # Recruited reserve peer completes the AAC task.
            st = _delphi(project, "status", run_id=run_id, input={"agent_id": agent_id})
            ready = st["alerts"]["ready_task_ids"]
            if ready:
                tid = ready[0]
                cl = _delphi(project, "update", run_id=run_id, request_id=f"claim-{agent_id}", input={
                    "op": "claim", "agent_id": agent_id, "task_id": tid,
                })
                assert _delphi(project, "update", run_id=run_id, request_id=f"done-{agent_id}", input={
                    "op": "done", "agent_id": agent_id, "task_id": tid,
                    "claim_version": cl["task"]["claim_version"],
                    "summary": "AAC encoder passed pytest tests/test_aud.py (3 passed)",
                })["ok"]
                assert _delphi(project, "update", run_id=run_id, request_id=f"ret-{agent_id}", input={
                    "op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "AAC done",
                })["ok"]
                return {"outcome": "completed_slice", "completed_task_ids": [tid], "merged_commits": [], "summary": "AAC done"}
            assert _delphi(project, "update", run_id=run_id, request_id=f"ret-nw-{agent_id}", input={
                "op": "retire", "agent_id": agent_id, "outcome": "no_work", "summary": "No work left",
            })["ok"]
            return {"outcome": "no_work", "completed_task_ids": [], "merged_commits": [], "summary": "No work"}

        return _run()

    result = asyncio.run(_GW_WF.run_hard_workflow(
        {
            "kvasir_root": str(Path(__file__).resolve().parents[1]),
            "project": str(project),
            "run_id": run_id,
            "python_bin": sys.executable,
        },
        agent=fake_agent,
        phase=lambda name: None,
        log=lambda *a: None,
        conversation_id="conv-test",
        step_index=1,
        stagger_slice_seconds=0.05,
        pause_poll_seconds=0.05,
        wake_poll_seconds=0.05,
    ))
    assert result["ok"] and result["status"] == "completed"
    # Base slot 1 + ONE recruited reserve slot ran; the 3rd unrecruited reserve slot stayed parked (0 generations)!
    by_slot = {s["slot"]: s for s in result["slot_results"]}
    assert by_slot[1]["generations"] >= 1
    reserve_gens = [by_slot[2]["generations"], by_slot[3]["generations"]]
    assert sorted(reserve_gens) == [0, 1]
    recruited_ids = [aid for aid in seen_prompts if not aid.startswith("s1-")]
    assert len(recruited_ids) == 1
    assert "Implement AAC audio encoder module in parallel" in seen_prompts[recruited_ids[0]]
    # Final report includes Effort & Slot Accounting section.
    final_md = Path(result["hard_final_path"]).read_text(encoding="utf-8")
    assert "## Effort & Slot Accounting" in final_md

    # Verify TOCTOU ticket expiry: recruit ticket targeting an already-claimed task expires on claim_recruit.
    open2 = _delphi(project, "open", mode="hard", goal="TOCTOU check", request_id="open-toctou", input={"worker_count": 2, "starting_workers": 1, "workspace_mode": "files"})
    rid2 = open2["run_id"]
    assert _delphi(project, "prepare", run_id=rid2, agent_id="s1-g1", request_id="tp1")["ok"]
    assert _delphi(project, "record", run_id=rid2, agent_id="s1-g1", status="started", host_agent_id="th1", request_id="tr1")["ok"]
    t = _delphi(project, "update", run_id=rid2, request_id="tc1", input={"op": "create", "agent_id": "s1-g1", "title": "Single task"})
    tid = t["task"]["task_id"]
    assert _delphi(project, "update", run_id=rid2, request_id="trec1", input={
        "op": "recruit", "agent_id": "s1-g1", "task_id": tid, "handoff_note": "Take single task",
    })["ok"]
    # s1-g1 claims tid itself before any reserve claims the ticket.
    assert _delphi(project, "update", run_id=rid2, request_id="tcl1", input={"op": "claim", "agent_id": "s1-g1", "task_id": tid})["ok"]
    claimed = _delphi(project, "update", run_id=rid2, request_id="tclaim-rec", input={
        "op": "claim_recruit", "agent_id": "parent", "assigned_agent_id": "s2-g1",
    })
    assert claimed["ok"] and claimed["claimed"] is False and claimed["ticket"] is None


def test_p1_2_equal_effort_slot_accounting_and_collective_bar_comparison(tmp_path):
    ns = 1_000_000_000
    workers = [
        {"agent_id": "s1-g1", "ordinal": 1, "status": "ended", "started_ns": 100 * ns, "ended_ns": 200 * ns, "tasks_completed": 1, "retired_reason": "completed_slice"},
        {"agent_id": "s2-g1", "ordinal": 2, "status": "ended", "started_ns": 100 * ns, "ended_ns": 200 * ns, "tasks_completed": 0, "retired_reason": "plateau_reset"},
    ]
    events = [
        {"sequence": 1, "actor": "s1-g1", "kind": "merge_needs_rebase", "created_ns": 120 * ns, "payload_json": "{}"},
        {"sequence": 2, "actor": "s1-g1", "kind": "code_merged", "created_ns": 150 * ns, "payload_json": "{}"},
        {"sequence": 3, "actor": "s2-g1", "kind": "verify_failed", "created_ns": 140 * ns, "payload_json": "{}"},
    ]
    eff = summarize_gestalt_effort(workers, events, run_created_ns=100 * ns, run_end_ns=300 * ns, worker_count=4)
    assert eff["working_agent_hours"] + eff["parked_idle_hours"] == pytest.approx(eff["slot_capacity_hours"], abs=1e-5)
    assert eff["rework_proxy_hours"] + eff["net_retired_work_hours"] == pytest.approx(eff["working_agent_hours"], abs=1e-5)
    assert eff["mean_conflict_fix_seconds"] == pytest.approx(30.0)
    assert eff["verify_failed_count"] == 1
    assert eff["empty_or_reset_generations"] == 1

    # Attribution regimes: collective_gain, coordination_thrashing, common_mode_ceiling, and silent-drift negative control.
    ind = [{"t1": True, "t2": False, "t3": False, "t4": False}, {"t1": False, "t2": True, "t3": False, "t4": False}]
    gain = evaluate_collective_bar({"t1": True, "t2": True, "t3": True, "t4": False}, ind, effort_summary=eff)
    assert gain["beats_union_at_k"] is True and gain["attribution"] == "collective_gain"

    thrash = evaluate_collective_bar({"t1": True, "t2": False, "t3": False, "t4": False}, ind, effort_summary=eff)
    assert thrash["attribution"] == "coordination_thrashing"

    clean_eff = {"rework_share": 0.05, "net_work_share": 0.95, "merge_conflict_rate": 0.05}
    ceiling = evaluate_collective_bar({"t1": True, "t2": True, "t3": False, "t4": False}, ind, effort_summary=clean_eff)
    assert ceiling["shared_failure_overlap"] == pytest.approx(1.0)
    assert ceiling["attribution"] == "common_mode_ceiling" and ceiling["ceiling_note"] is not None

    # Silent semantic drift negative control: team fails t1 & t2 which independent Union@k solved -> overlap=0 -> MUST withhold common_mode_ceiling!
    drift = evaluate_collective_bar({"t1": False, "t2": False, "t3": True, "t4": True}, ind, effort_summary=clean_eff)
    assert drift["shared_failure_overlap"] == pytest.approx(0.0)
    assert drift["attribution"] == "mixed_or_inconclusive" and drift["ceiling_note"] is None

    # End-to-end ka_evidence(check, target="comparison") ingestion of gestalt index.json + collective_bar.
    project = _init_git_repo(tmp_path / "p1-2-comp")
    ResearchState(str(project)).initialize()
    service = EvidenceService(str(project))
    (project / "eval.py").write_text(
        "import json, os, pathlib, sys\n"
        "d = pathlib.Path(os.environ['KVASIR_RUN_DIR'])\n"
        "(d / 'metrics.json').write_text(json.dumps({'score': float(sys.argv[1])}))\n",
        encoding="utf-8",
    )
    (project / "dataset.csv").write_text("id,y\na,1\n", encoding="utf-8")
    (project / "env.json").write_text(json.dumps({
        "schema_version": 1, "env_id": "e1", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "eval.py", "version": "v1"}],
        "datasets": [{"path": "dataset.csv", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
    }), encoding="utf-8")
    (project / "gestalt_index.json").write_text(json.dumps({"effort_summary": clean_eff}), encoding="utf-8")
    (project / "team_out.json").write_text(json.dumps({"passed": ["t1", "t2"], "failed": ["t3", "t4"]}), encoding="utf-8")
    (project / "ind1.json").write_text(json.dumps({"passed": ["t1"], "failed": ["t2", "t3", "t4"]}), encoding="utf-8")
    (project / "ind2.json").write_text(json.dumps({"passed": ["t2"], "failed": ["t1", "t3", "t4"]}), encoding="utf-8")
    (project / "proto.json").write_text(json.dumps({
        "schema_version": 1, "protocol_id": "p_effort", "declared_at": "2026-01-01T00:00:00+00:00",
        "timing": "prospective", "environment_id": "e1", "dataset_id": "d1", "split": "val",
        "datasets": [{"path": "dataset.csv", "version": "v1"}],
        "evaluator": {"path": "eval.py", "version": "v1"},
        "metric": {"name": "score", "unit": "acc", "direction": "maximize", "selection": "last"},
        "methods": {"baseline": "single", "candidate": "team"},
        "method_inputs": {"baseline": [{"path": "media.py"}], "candidate": [{"path": "media.py"}]},
        "budget": {"basis": "wall_timeout", "timeout_seconds": 30},
        "pairs": [{"pair_id": "p1", "task_id": "t1", "seed": 1}],
        "failure_policy": "require_all_pairs", "selection_rule": "unique_valid_attempt", "statistics": "descriptive_only",
        "gestalt_run_summary_path": "gestalt_index.json",
        "collective_bar": {
            "team_test_outcomes_path": "team_out.json",
            "independent_test_outcomes_paths": ["ind1.json", "ind2.json"],
        },
    }), encoding="utf-8")
    (project / "b_spec.json").write_text(json.dumps({
        "schema_version": 2, "purpose": "baseline", "command": [sys.executable, "eval.py", "0.5"], "cwd": ".",
        "environment_path": "env.json", "method_id": "single", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "comparison": {"protocol_path": "proto.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
    }), encoding="utf-8")
    b = _wait_run(project, service.run("b_spec.json", "b1")["run_id"])
    (project / "c_spec.json").write_text(json.dumps({
        "schema_version": 2, "purpose": "experiment", "baseline_run_id": b["run_id"],
        "command": [sys.executable, "eval.py", "0.5"], "cwd": ".",
        "environment_path": "env.json", "method_id": "team", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "comparison": {"protocol_path": "proto.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
    }), encoding="utf-8")
    _wait_run(project, service.run("c_spec.json", "c1")["run_id"])
    (project / "chk.json").write_text(json.dumps({"schema_version": 2, "target": "comparison", "protocol_path": "proto.json"}), encoding="utf-8")
    res = service.check("chk.json")
    rep = json.loads(Path(res["report_path"]).read_text(encoding="utf-8"))
    comp = rep["evidence"][0]
    assert res["status"] == "passed"
    assert comp["effort_diagnostics"]["slot_accounting"]["net_work_share"] == pytest.approx(0.95)
    assert comp["effort_diagnostics"]["collective_bar"]["attribution"] == "common_mode_ceiling"
    assert comp["statistical_support"] == "not_assessed" and comp["scientific_validity"] == "not_assessed"
