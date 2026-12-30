"""Behavioral regression tests for Gestalt-Work workflow supervisors and relay engine hardening."""
from __future__ import annotations

import asyncio
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

import pytest

from kvasir_agent.api import call_tool

ROOT = Path(__file__).resolve().parents[1]


def _delphi(project: Path, action: str, **kwargs: Any) -> dict[str, Any]:
    return call_tool(
        "ka_delphi",
        {"project": str(project), "workflow": "gestalt_work", "action": action, **kwargs},
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, text=True, capture_output=True, check=True
    )


def _init_git_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    for rel, content in files.items():
        fp = path / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(path, "add", *files.keys())
    _git(path, "commit", "-q", "-m", "init")
    return path


def _extract_work_dir(prompt: str) -> Path:
    match = re.search(r"Working copy \(`work_dir`\): `([^`]+)`", prompt)
    assert match, f"Missing work_dir in prompt:\n{prompt}"
    return Path(match.group(1))


def _extract_eval_cmd(prompt: str) -> str:
    match = re.search(r"```bash\n\s*(.+?)\n\s*```", prompt)
    assert match, f"Missing relay-eval CLI command in prompt:\n{prompt}"
    return match.group(1).strip()


def _run_eval_cli(cmd_str: str) -> dict[str, Any]:
    proc = subprocess.run(
        shlex.split(cmd_str),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"relay-eval failed: stdout={proc.stdout} stderr={proc.stderr}"
    return json.loads(proc.stdout)


def test_hard_reserve_quiesces_when_base_slots_die_before_any_gen(tmp_path, monkeypatch):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")
    project = tmp_path / "reserve-deadlock"
    project.mkdir()

    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Verify reserve slot exits when base slots fail before starting",
        request_id="open-res-1",
        input={
            "worker_count": 3,
            "starting_workers": 1,
            "max_total_workers": 6,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]

    orig_status = hard_wf.CliBridge.status
    status_calls = {"n": 0, "base_task": None}

    async def flaky_status(self, *, limit: int = 50, **fields: Any) -> dict[str, Any]:
        status_calls["n"] += 1
        if status_calls["n"] == 1:
            return await orig_status(self, limit=limit, **fields)
        cur_task = asyncio.current_task()
        if status_calls["base_task"] is None:
            status_calls["base_task"] = cur_task
        if cur_task is status_calls["base_task"]:
            return {"ok": False, "error": "transient base status error"}
        return await orig_status(self, limit=limit, **fields)

    monkeypatch.setattr(hard_wf.CliBridge, "status", flaky_status)

    def never_called_agent(**_kwargs: Any):
        async def _run():
            raise AssertionError("No worker should spawn when base slot dies with status_error")

        return _run()

    async def _go():
        return await asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {
                    "kvasir_root": str(ROOT),
                    "project": str(project),
                    "run_id": run_id,
                    "python": sys.executable,
                },
                agent=never_called_agent,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-res",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=15.0,
        )

    summary = asyncio.run(_go())
    assert summary["ok"] is True, summary
    assert summary["status"] == "partial"
    by_slot = {s["slot"]: s for s in summary["slot_results"]}
    assert by_slot[1]["stop_reason"] == "status_error"
    assert by_slot[2]["stop_reason"] == "quiescent"
    assert by_slot[3]["stop_reason"] == "quiescent"


def test_hard_prepare_exception_does_not_leak_active_slot_or_deadlock(tmp_path, monkeypatch):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")
    project = tmp_path / "slot-leak"
    project.mkdir()

    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Verify prepare failure releases active_agent_by_slot",
        request_id="open-leak-1",
        input={
            "worker_count": 2,
            "starting_workers": 2,
            "max_total_workers": 6,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    created = _delphi(
        project,
        "update",
        run_id=run_id,
        request_id="create-leak-task",
        input={"op": "create", "title": "Single survivor task"},
    )
    assert created["ok"], created
    task_id = created["task"]["task_id"]

    orig_prepare = hard_wf.CliBridge.prepare

    async def crashing_prepare(self, agent_id: str, *, followup_of: str | None = None) -> dict[str, Any]:
        if agent_id == "s1-g1":
            raise RuntimeError("boom during prepare")
        return await orig_prepare(self, agent_id, followup_of=followup_of)

    monkeypatch.setattr(hard_wf.CliBridge, "prepare", crashing_prepare)

    def mock_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]

        async def _run():
            cl = _delphi(
                project,
                "update",
                run_id=run_id,
                request_id=f"cl-{agent_id}",
                input={"op": "claim", "agent_id": agent_id, "task_id": task_id},
            )
            assert cl["ok"], cl
            done = _delphi(
                project,
                "update",
                run_id=run_id,
                request_id=f"dn-{agent_id}",
                input={
                    "op": "done",
                    "agent_id": agent_id,
                    "task_id": task_id,
                    "claim_version": cl["task"]["claim_version"],
                    "summary": "Completed by surviving slot",
                },
            )
            assert done["ok"], done
            ret = _delphi(
                project,
                "update",
                run_id=run_id,
                request_id=f"rt-{agent_id}",
                input={"op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "done"},
            )
            assert ret["ok"], ret
            return {"outcome": "completed_slice", "completed_task_ids": [task_id], "merged_commits": [], "summary": "ok"}

        return _run()

    async def _go():
        return await asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {
                    "kvasir_root": str(ROOT),
                    "project": str(project),
                    "run_id": run_id,
                    "python": sys.executable,
                },
                agent=mock_agent,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-leak",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=15.0,
        )

    summary = asyncio.run(_go())
    assert summary["ok"] is True, summary
    by_slot = {s["slot"]: s for s in summary["slot_results"]}
    assert by_slot[1]["stop_reason"] == "slot_exception"
    assert by_slot[2]["stop_reason"] == "quiescent"
    assert summary["generation_stats"]["completed_tasks"] == 1


def test_relay_mirage_deferred_checkpoints_confirm_error_and_toctou_freeze(tmp_path):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    store_mod = importlib.import_module("delphi.gestalt-work.store")

    project = tmp_path / "noisy-relay-hard"
    project.mkdir()
    counter_file = tmp_path / "counts.json"
    counter_file.write_text("{}", encoding="utf-8")
    mutate_flag = tmp_path / "mutate_target.json"
    mutate_flag.write_text("{}", encoding="utf-8")

    (project / "solver.py").write_text("MODE = 'base'\n", encoding="utf-8")
    (project / "eval.py").write_text(
        "import json, pathlib, shutil, sys, solver\n"
        f"cf = pathlib.Path({str(counter_file)!r})\n"
        f"mf = pathlib.Path({str(mutate_flag)!r})\n"
        "counts = json.loads(cf.read_text())\n"
        "m = solver.MODE\n"
        "n = counts.get(m, 0)\n"
        "counts[m] = n + 1\n"
        "cf.write_text(json.dumps(counts))\n"
        "mcfg = json.loads(mf.read_text())\n"
        "if m == 'toctou_good' and n == 0 and mcfg.get('work_solver'):\n"
        "    pathlib.Path(mcfg['work_solver']).write_text(\"MODE = 'toctou_corrupt'\\n\")\n"
        "if m == 'toctou_good' and n == 1 and mcfg.get('cand_dir'):\n"
        "    shutil.rmtree(mcfg['cand_dir'], ignore_errors=True)\n"
        "if m == 'base': score = 100.0\n"
        "elif m == 'mirage': score = [40.0, 115.0, 118.0][min(n, 2)]\n"
        "elif m == 'genuine': score = [60.0, 61.0, 59.0][min(n, 2)]\n"
        "elif m == 'confirm_crash':\n"
        "    if n == 0: score = 20.0\n"
        "    else: sys.exit(2)\n"
        "elif m == 'toctou_good': score = [5.0, 6.0, 4.0][min(n, 2)]\n"
        "elif m == 'toctou_corrupt': score = 999.0\n"
        "else: score = 150.0\n"
        "print(f'kvasir_score={score}')\n",
        encoding="utf-8",
    )

    opened = _delphi(
        project,
        "open",
        mode="relay_climb",
        goal="Verify promotion gate mirage isolation and TOCTOU freeze",
        request_id="open-mirage-1",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 5.0},
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    relay_dir = Path(opened["relay_dir"])
    store = store_mod.GestaltStore(str(project))

    assert _delphi(project, "prepare", run_id=run_id, agent_id="s1-g1", request_id="p-m1")["ok"]
    assert _delphi(project, "record", run_id=run_id, agent_id="s1-g1", status="started", host_agent_id="wf:m1", request_id="r-m1")["ok"]
    staged1 = relay_eval.stage_relay_leg(project, run_id, "s1-g1")
    work1 = Path(staged1["work_dir"])
    host1 = Path(staged1["host_leg_dir"])

    (work1 / "solver.py").write_text("MODE = 'mirage'\n", encoding="utf-8")
    res_m = relay_eval.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res_m["improved_global"] is False
    assert res_m["improved_leg"] is False
    assert not (host1 / "best_candidate").exists()
    assert not (host1 / "best_score.json").exists()
    assert not (relay_dir / "candidates" / res_m["keep_hash"]).exists()

    leg_best_after_mirage, *_ = relay_eval._query_leg_eval_stats(store, run_id, "s1-g1", "minimize")
    assert leg_best_after_mirage is None

    (work1 / "solver.py").write_text("MODE = 'genuine'\n", encoding="utf-8")
    res_g = relay_eval.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res_g["improved_global"] is True
    assert res_g["incumbent_score"] == pytest.approx(60.0)
    assert json.loads((host1 / "best_score.json").read_text(encoding="utf-8"))["score"] == pytest.approx(60.0)
    assert "genuine" in (host1 / "best_candidate" / "solver.py").read_text(encoding="utf-8")

    assert _delphi(project, "record", run_id=run_id, agent_id="s1-g1", status="ended", request_id="e-m1")["ok"]
    harv1 = relay_eval.harvest_and_cleanup_relay_leg(project, run_id, "s1-g1")
    assert harv1["leg_best_score"] == pytest.approx(60.0)
    assert harv1["leg_best_hash"] == res_g["keep_hash"]

    assert _delphi(project, "prepare", run_id=run_id, agent_id="s1-g2", request_id="p-m2")["ok"]
    assert _delphi(project, "record", run_id=run_id, agent_id="s1-g2", status="started", host_agent_id="wf:m2", request_id="r-m2")["ok"]
    staged2 = relay_eval.stage_relay_leg(project, run_id, "s1-g2")
    work2 = Path(staged2["work_dir"])
    host2 = Path(staged2["host_leg_dir"])

    (work2 / "solver.py").write_text("MODE = 'confirm_crash'\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        relay_eval.evaluate_relay_candidate(project, run_id, "s1-g2")
    summary_after_crash = store.relay_summary(run_id)
    assert "screening_lead" not in summary_after_crash
    assert not (host2 / "best_candidate").exists()
    assert not (host2 / "best_score.json").exists()
    leg2_best, *_ = relay_eval._query_leg_eval_stats(store, run_id, "s1-g2", "minimize")
    assert leg2_best is None

    (work2 / "solver.py").write_text("MODE = 'toctou_good'\n", encoding="utf-8")
    from kvasir_agent.services.clean_overlay import hash_keep_files

    good_hash = hash_keep_files(work2, ["solver.py"])
    mutate_flag.write_text(
        json.dumps(
            {
                "work_solver": str(work2 / "solver.py"),
                "cand_dir": str(relay_dir / "candidates" / good_hash),
            }
        ),
        encoding="utf-8",
    )
    res_t = relay_eval.evaluate_relay_candidate(project, run_id, "s1-g2")
    assert res_t["improved_global"] is True
    assert res_t["incumbent_score"] == pytest.approx(5.0)
    assert "toctou_corrupt" in (work2 / "solver.py").read_text(encoding="utf-8")
    assert "toctou_good" in (host2 / "best_candidate" / "solver.py").read_text(encoding="utf-8")
    assert "toctou_good" in (relay_dir / "best" / "solver.py").read_text(encoding="utf-8")
    assert "toctou_good" in (relay_dir / "candidates" / good_hash / "solver.py").read_text(encoding="utf-8")
    assert not list((host2 / "verify_tmp").glob("cand-frozen-*"))


def test_async_workflow_schema_json_string_resume_and_cancel_cleanup(tmp_path):
    async_wf = importlib.import_module("delphi.gestalt-work.async_workflow")

    project = tmp_path / "async-resume"
    project.mkdir()
    opened = _delphi(
        project,
        "open",
        mode="async_collaboration",
        goal="Ship parallel modules cleanly",
        request_id="open-as-1",
        input={"worker_count": 2},
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]

    p1 = _delphi(project, "prepare", run_id=run_id, agent_id="worker-1", request_id="pre-p1")
    p2 = _delphi(project, "prepare", run_id=run_id, agent_id="worker-2", request_id="pre-p2")
    assert p1["ok"] and p2["ok"]
    assert _delphi(project, "record", run_id=run_id, agent_id="worker-2", status="started", host_agent_id="dead:w2", request_id="pre-r2")["ok"]
    res_t2 = _delphi(
        project,
        "update",
        run_id=run_id,
        request_id="res-t2",
        input={"op": "reserve", "agent_id": "worker-2", "title": "Abandoned w2 task"},
    )
    assert res_t2["ok"]
    Path(p2["file_path"]).write_text("# Pre-existing W2 Deliverable\n", encoding="utf-8")

    def mock_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            assert "worker-1" in role
            t1 = _delphi(
                project,
                "update",
                run_id=run_id,
                request_id="res-t1",
                input={"op": "reserve", "agent_id": "worker-1", "title": "Completed w1 task"},
            )
            assert t1["ok"]
            d1 = _delphi(
                project,
                "update",
                run_id=run_id,
                request_id="done-t1",
                input={
                    "op": "done",
                    "agent_id": "worker-1",
                    "task_id": t1["task"]["task_id"],
                    "claim_version": t1["task"]["claim_version"],
                    "summary": "Finished task 1",
                },
            )
            assert d1["ok"]
            return json.dumps(
                {
                    "status": "completed",
                    "file_path": p1["file_path"],
                    "summary": "Recovered from JSON string reply",
                    "body": "# Worker 1 JSON Body\n\nRecovered cleanly.",
                }
            )

        return _run()

    handoff = asyncio.run(
        async_wf.run_async_workflow(
            {**opened["workflow_args"], "python": sys.executable},
            agent=mock_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-as-1",
            step_index=1,
        )
    )
    assert handoff["ok"] is True, handoff
    assert handoff["goal"] == "Ship parallel modules cleanly"
    assert len(handoff["completed_tasks"]) == 1
    assert handoff["completed_tasks"][0]["title"] == "Completed w1 task"
    assert len(handoff["open_tasks"]) == 1
    assert handoff["open_tasks"][0]["state"] == "queued"
    assert handoff["open_tasks"][0]["owner"] is None
    assert handoff["publication_count"] >= 3
    assert "# Worker 1 JSON Body" in Path(p1["file_path"]).read_text(encoding="utf-8")

    proj_cancel = tmp_path / "async-cancel"
    proj_cancel.mkdir()
    opened_c = _delphi(
        proj_cancel,
        "open",
        mode="async_collaboration",
        goal="Cancel cleanup check",
        request_id="open-as-c",
        input={"worker_count": 2},
    )
    run_c = opened_c["run_id"]
    claimed_ev = asyncio.Event()

    def cancel_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if "worker-1" in role:
                r = _delphi(
                    proj_cancel,
                    "update",
                    run_id=run_c,
                    request_id="res-cancel-1",
                    input={"op": "reserve", "agent_id": "worker-1", "title": "Claimed before cancel"},
                )
                assert r["ok"]
                claimed_ev.set()
            await asyncio.sleep(30.0)
            return {"status": "completed", "file_path": "", "summary": "unreachable"}

        return _run()

    async def _run_and_cancel():
        task = asyncio.create_task(
            async_wf.run_async_workflow(
                {**opened_c["workflow_args"], "python": sys.executable},
                agent=cancel_agent,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-as-c",
                step_index=1,
            )
        )
        await asyncio.wait_for(claimed_ev.wait(), timeout=10.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_and_cancel())
    st_after = _delphi(proj_cancel, "status", run_id=run_c)
    assert st_after["ok"]
    by_w = {w["agent_id"]: w for w in st_after["workers"]}
    assert by_w["worker-1"]["status"] == "cancelled"
    assert all(t["state"] == "queued" and t["owner"] is None for t in st_after["tasks"])


def test_hard_zero_task_bootstrap_retries_and_returns_partial_on_reset_or_blocked(tmp_path):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")

    proj_retry = tmp_path / "zero-task-retry"
    proj_retry.mkdir()
    opened_r = _delphi(
        proj_retry,
        "open",
        mode="hard",
        goal="Retry bootstrap after transient first-gen failure",
        request_id="open-zt-1",
        input={
            "worker_count": 2,
            "starting_workers": 2,
            "max_total_workers": 6,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    run_r = opened_r["run_id"]
    calls_r: list[str] = []

    def retry_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]
        calls_r.append(agent_id)

        async def _run():
            if len(calls_r) == 1:
                raise RuntimeError("transient first-gen boom")
            res = _delphi(
                proj_retry,
                "update",
                run_id=run_r,
                request_id=f"res-{agent_id}",
                input={"op": "reserve", "agent_id": agent_id, "title": "Recovered bootstrap task"},
            )
            assert res["ok"]
            done = _delphi(
                proj_retry,
                "update",
                run_id=run_r,
                request_id=f"done-{agent_id}",
                input={
                    "op": "done",
                    "agent_id": agent_id,
                    "task_id": res["task"]["task_id"],
                    "claim_version": res["task"]["claim_version"],
                    "summary": "Bootstrap recovered cleanly",
                },
            )
            assert done["ok"]
            assert _delphi(
                proj_retry,
                "update",
                run_id=run_r,
                request_id=f"ret-{agent_id}",
                input={"op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "done"},
            )["ok"]
            return {"outcome": "completed_slice", "completed_task_ids": [res["task"]["task_id"]], "merged_commits": [], "summary": "done"}

        return _run()

    sum_r = asyncio.run(
        hard_wf.run_hard_workflow(
            {"kvasir_root": str(ROOT), "project": str(proj_retry), "run_id": run_r, "python": sys.executable},
            agent=retry_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-zt-1",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    assert sum_r["ok"] is True
    assert sum_r["status"] == "completed"
    assert len(calls_r) == 2
    assert sum_r["generation_stats"]["completed_tasks"] == 1

    proj_part = tmp_path / "zero-task-partial"
    proj_part.mkdir()
    opened_p = _delphi(
        proj_part,
        "open",
        mode="hard",
        goal="Return partial when 0 tasks completed after referee reset and blocked exit",
        request_id="open-zt-2",
        input={
            "worker_count": 2,
            "starting_workers": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": True,
            "referee_interval_seconds": 1,
            "plateau_threshold": 80,
            "worker_home_isolation": False,
        },
    )
    run_p = opened_p["run_id"]
    spawned_p: list[str] = []

    def partial_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if type_name == "research":
                return {"plateau_score": 95, "decision": "RESET", "reason": "Stalled before creating tasks"}
            agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]
            spawned_p.append(agent_id)
            if agent_id == "s1-g1":
                await asyncio.sleep(15.0)
                return {"outcome": "completed_slice", "completed_task_ids": [], "merged_commits": [], "summary": "x"}
            assert _delphi(
                proj_part,
                "update",
                run_id=run_p,
                request_id=f"ret-{agent_id}",
                input={"op": "retire", "agent_id": agent_id, "outcome": "blocked", "summary": "blocked env"},
            )["ok"]
            return {"outcome": "blocked", "completed_task_ids": [], "merged_commits": [], "summary": "blocked"}

        return _run()

    sum_p = asyncio.run(
        hard_wf.run_hard_workflow(
            {"kvasir_root": str(ROOT), "project": str(proj_part), "run_id": run_p, "python": sys.executable},
            agent=partial_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-zt-2",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            referee_poll_slice_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    assert sum_p["ok"] is True
    assert spawned_p == ["s1-g1", "s1-g2"]
    assert sum_p["status"] == "partial"


def test_relay_eval_reaps_on_base_exception_bounds_sigkill_and_scales_harvest_timeout(tmp_path, monkeypatch):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")

    base = tmp_path / "base"
    base.mkdir()
    (base / "solver.py").write_text("X = 1\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    spawned_pids: list[int] = []
    orig_popen = subprocess.Popen

    class InterruptingPopen(orig_popen):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            spawned_pids.append(self.pid)

        def communicate(self, input=None, timeout=None):
            if timeout == 30:
                raise KeyboardInterrupt("simulated interrupt")
            return super().communicate(input=input, timeout=timeout)

    monkeypatch.setattr(relay_eval.subprocess, "Popen", InterruptingPopen)
    with pytest.raises(KeyboardInterrupt):
        relay_eval.evaluate_clean_overlay(
            base,
            base,
            ["solver.py"],
            f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(30)'",
            scratch,
            30,
        )
    monkeypatch.undo()
    assert len(spawned_pids) == 1
    pid = spawned_pids[0]
    for _ in range(20):
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            break
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)

    class StubbornProc:
        pid = 99999999
        stdout = None
        stderr = None

        def __init__(self) -> None:
            self.timeouts: list[float | None] = []
            self.waited: list[float | None] = []

        def communicate(self, timeout=None):
            self.timeouts.append(timeout)
            raise subprocess.TimeoutExpired(cmd="stubborn", timeout=timeout or 0)

        def kill(self) -> None:
            pass

        def wait(self, timeout=None) -> int:
            self.waited.append(timeout)
            raise subprocess.TimeoutExpired(cmd="stubborn", timeout=timeout or 0)

    stubborn = StubbornProc()
    out_b, err_b = relay_eval._reap_process_group(stubborn)
    assert (out_b, err_b) == (b"", b"")
    assert stubborn.timeouts[-1] == 2.0
    assert stubborn.waited == [1.0]

    proj = _init_git_repo(
        tmp_path / "harvest-to",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    opened = _delphi(
        proj,
        "open",
        mode="relay_climb",
        goal="Check scaled harvest timeout",
        request_id="open-ht-1",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 1,
            "eval_timeout_seconds": 600,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 1.0},
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    assert opened["ok"], opened
    seen_timeouts: list[float] = []
    orig_harvest = relay_wf.CliBridge.relay_harvest

    async def spy_harvest(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        seen_timeouts.append(float(kwargs.get("timeout", 0.0)))
        return await orig_harvest(self, *args, **kwargs)

    monkeypatch.setattr(relay_wf.CliBridge, "relay_harvest", spy_harvest)

    def quick_agent(**_kwargs: Any):
        async def _run():
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "done"}

        return _run()

    res = asyncio.run(
        relay_wf.run_relay_workflow(
            {**opened["workflow_args"], "python": sys.executable},
            agent=quick_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-ht",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res["ok"] is True
    assert seen_timeouts and seen_timeouts[0] == pytest.approx(600.0 * (1 + 2) * 2 + 60.0)


def test_hard_referee_digest_always_includes_git_events_and_peer_commits_do_not_mask_livelock(tmp_path):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")
    git_mod = importlib.import_module("delphi.gestalt-work.git_integration")

    idx_path = tmp_path / "index.json"
    idx_path.write_text(
        json.dumps(
            {
                "publications": [
                    {"agent_id": "s1-g1", "kind": "FACT", "task_id": "t1", "summary": "Published one fact early"}
                ]
            }
        ),
        encoding="utf-8",
    )
    live_status = {
        "phase": "exploring",
        "index_path": str(idx_path),
        "generation_stats": {"completed_tasks": 0, "open_tasks": 1},
        "workers": [{"agent_id": "s1-g1", "tasks_completed": 0}],
        "ready_task_ids": [],
        "open_suggestions": [],
        "tasks": [{"task_id": "t1", "owner": "s1-g1", "state": "claimed", "title": "Fix codec"}],
        "events": [
            {"actor": "s1-g1", "kind": "verify_failed", "returncode": 2, "timed_out": False, "task_id": "t1"},
            {
                "actor": "s1-g1",
                "kind": "merge_needs_rebase",
                "conflicting_files": ["media.py"],
                "overlapping_files": ["media.py"],
                "task_id": "t1",
            },
        ],
    }
    digest = hard_wf._build_referee_activity_digest(
        agent_id="s1-g1",
        elapsed_seconds=90.0,
        consecutive_stalls=0,
        live_status=live_status,
        live_git=None,
        gen_start_commits=0,
    )
    assert "Published one fact early" in digest
    assert "verify_failed" in digest and "returncode=2" in digest and "timed_out=False" in digest
    assert "merge_needs_rebase" in digest and "media.py" in digest

    assert (
        hard_wf._agent_made_commit_progress(
            {
                "ok": True,
                "events": [{"actor": "s2-g1", "kind": "code_merged", "agent_id": "s2-g1", "commit": "abc123"}],
                "git_progress": {"recent_commits": [{"author": "s2-g1", "short": "abc123"}]},
            },
            "s1-g1",
        )
        is False
    )
    assert (
        hard_wf._agent_made_commit_progress(
            {
                "ok": True,
                "events": [{"actor": "s1-g1", "kind": "code_merged", "agent_id": "s1-g1", "commit": "def456"}],
            },
            "s1-g1",
        )
        is True
    )

    project = _init_git_repo(
        tmp_path / "livelock-peer",
        {".gitignore": ".work/\n.kvasir/\n", "app.py": "V = 1\n"},
    )
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Peer merges must not mask blocked livelock",
        request_id="open-ll-1",
        input={
            "worker_count": 2,
            "starting_workers": 2,
            "max_total_workers": 8,
            "stagger_seconds": 0,
            "workspace_mode": "git",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    run_id = opened["run_id"]
    b = _delphi(
        project,
        "update",
        run_id=run_id,
        request_id="b-ll",
        input={
            "op": "batch",
            "items": [
                {"id": "t1", "title": "Blocked slice"},
                {"id": "t2", "title": "Peer commit slice"},
            ],
        },
    )
    assert b["ok"]
    t1_id = b["tasks"][0]["task_id"]
    t2_id = b["tasks"][1]["task_id"]
    s1_turns = {"n": 0}
    s2_merged_1 = asyncio.Event()

    def livelock_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]
        m = re.search(r"Isolated worktree \(`repo_dir`\): `([^`]+)`", prompt)
        assert m
        repo_dir = Path(m.group(1))

        async def _run():
            if agent_id.startswith("s2-"):
                cl = _delphi(project, "update", run_id=run_id, request_id=f"cl-{agent_id}", input={"op": "claim", "agent_id": agent_id, "task_id": t2_id})
                assert cl["ok"]
                (repo_dir / f"peer_{agent_id}.txt").write_text(f"{agent_id}\n", encoding="utf-8")
                _git(repo_dir, "add", f"peer_{agent_id}.txt")
                _git(repo_dir, "commit", "-q", "-m", f"peer merge {agent_id}")
                mres = git_mod.locked_merge(project, run_id, agent_id, repo_dir)
                assert mres["ok"], mres
                s2_merged_1.set()
                await asyncio.sleep(0.4)
                assert _delphi(
                    project,
                    "update",
                    run_id=run_id,
                    request_id=f"rel-{agent_id}",
                    input={"op": "release", "agent_id": agent_id, "task_id": t2_id, "claim_version": cl["task"]["claim_version"]},
                )["ok"]
                assert _delphi(project, "update", run_id=run_id, request_id=f"ret-{agent_id}", input={"op": "retire", "agent_id": agent_id, "outcome": "blocked", "summary": "peer done"})["ok"]
                return {"outcome": "blocked", "completed_task_ids": [], "merged_commits": [], "summary": "peer"}

            s1_turns["n"] += 1
            if s1_turns["n"] == 1:
                await asyncio.wait_for(s2_merged_1.wait(), timeout=10.0)
            assert _delphi(project, "update", run_id=run_id, request_id=f"ret-{agent_id}", input={"op": "retire", "agent_id": agent_id, "outcome": "blocked", "summary": "still blocked"})["ok"]
            return {
                "outcome": "blocked",
                "completed_task_ids": [],
                "merged_commits": ["hallucinated_sha_1234"],
                "summary": "blocked with fake commit",
            }

        return _run()

    summary = asyncio.run(
        hard_wf.run_hard_workflow(
            {"kvasir_root": str(ROOT), "project": str(project), "run_id": run_id, "python": sys.executable},
            agent=livelock_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-ll",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    by_slot = {s["slot"]: s for s in summary["slot_results"]}
    assert by_slot[1]["stop_reason"] == "blocked_livelock"
    assert by_slot[1]["generations"] == 2
    assert t1_id


def test_relay_resume_handles_more_than_50_workers_from_index(tmp_path):
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")
    store_mod = importlib.import_module("delphi.gestalt-work.store")

    proj = _init_git_repo(
        tmp_path / "resume-over-50",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    opened = _delphi(
        proj,
        "open",
        mode="relay_climb",
        goal="Resume past 50 workers",
        request_id="open-50",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 54,
            "nelson_taper": False,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    store = store_mod.GestaltStore(str(proj))

    now_ns = time.time_ns()
    with store.connect(write=True) as conn:
        for gen in (1, 2):
            aid = f"s2-g{gen}"
            conn.execute(
                "insert into workers(run_id,agent_id,ordinal,status,host_agent_id,file_path,"
                "receipt_path,workspace,scratch,collected_publication,generation,retired_reason,"
                "started_ns,ended_ns,last_seen_seq,tasks_completed,metadata_json) "
                "values(?,?,2,'ended','h','/tmp/f','/tmp/r','/tmp/w','/tmp/s',NULL,?,'completed',?,?,0,0,'{}')",
                (run_id, aid, gen, now_ns, now_ns),
            )
        for gen in range(1, 51):
            aid = f"s1-g{gen}"
            conn.execute(
                "insert into workers(run_id,agent_id,ordinal,status,host_agent_id,file_path,"
                "receipt_path,workspace,scratch,collected_publication,generation,retired_reason,"
                "started_ns,ended_ns,last_seen_seq,tasks_completed,metadata_json) "
                "values(?,?,1,'ended','h','/tmp/f','/tmp/r','/tmp/w','/tmp/s',NULL,?,'completed',?,?,0,0,'{}')",
                (run_id, aid, gen, now_ns, now_ns),
            )
    store.refresh_index(run_id)

    st_50 = store.status(run_id, limit=50)
    assert "s2-g1" not in {w["agent_id"] for w in st_50["workers"]}
    assert "s2-g2" not in {w["agent_id"] for w in st_50["workers"]}

    spawned: list[str] = []

    def resume_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 80.0, "direction": "below", "hint": "push"}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            spawned.append(aid)
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "ok"}

        return _run()

    res = asyncio.run(
        relay_wf.run_relay_workflow(
            {**opened["workflow_args"], "python": sys.executable},
            agent=resume_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-50",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res["ok"] is True, res
    assert "s2-g3" in spawned
    assert "s1-g51" in spawned
    assert "s2-g1" not in spawned


def test_hard_base_slot_claims_task_recruit_and_recruit_errors_stop_cleanly(tmp_path, monkeypatch):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")

    proj = tmp_path / "base-recruit"
    proj.mkdir()
    opened = _delphi(
        proj,
        "open",
        mode="hard",
        goal="Base slots must claim task-targeted recruit tickets",
        request_id="open-br-1",
        input={
            "worker_count": 2,
            "starting_workers": 2,
            "max_total_workers": 6,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    run_id = opened["run_id"]
    prompts_by_agent: dict[str, str] = {}

    def recruit_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]
        prompts_by_agent[agent_id] = prompt

        async def _run():
            if agent_id == "s1-g1":
                b = _delphi(
                    proj,
                    "update",
                    run_id=run_id,
                    request_id="b-br",
                    input={
                        "op": "batch",
                        "agent_id": agent_id,
                        "items": [{"id": "a", "title": "Task A"}, {"id": "b", "title": "Task B"}],
                    },
                )
                ta, tb = b["tasks"][0]["task_id"], b["tasks"][1]["task_id"]
                cl = _delphi(proj, "update", run_id=run_id, request_id="cl-a", input={"op": "claim", "agent_id": agent_id, "task_id": ta})
                assert _delphi(
                    proj,
                    "update",
                    run_id=run_id,
                    request_id="rec-b",
                    input={
                        "op": "recruit",
                        "agent_id": agent_id,
                        "task_id": tb,
                        "handoff_note": "USE_CUSTOM_SIMD_PATH_FOR_TASK_B",
                        "priority": "urgent",
                    },
                )["ok"]
                await asyncio.sleep(0.15)
                assert _delphi(
                    proj,
                    "update",
                    run_id=run_id,
                    request_id="dn-a",
                    input={"op": "done", "agent_id": agent_id, "task_id": ta, "claim_version": cl["task"]["claim_version"], "summary": "done A"},
                )["ok"]
                assert _delphi(proj, "update", run_id=run_id, request_id="rt-1", input={"op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "done A"})["ok"]
                return {"outcome": "completed_slice", "completed_task_ids": [ta], "merged_commits": [], "summary": "done A"}

            st = _delphi(proj, "status", run_id=run_id, input={"agent_id": agent_id})
            ready = st["alerts"]["ready_task_ids"]
            if ready:
                tid = ready[0]
                cl = _delphi(proj, "update", run_id=run_id, request_id=f"cl-{agent_id}", input={"op": "claim", "agent_id": agent_id, "task_id": tid})
                assert _delphi(
                    proj,
                    "update",
                    run_id=run_id,
                    request_id=f"dn-{agent_id}",
                    input={"op": "done", "agent_id": agent_id, "task_id": tid, "claim_version": cl["task"]["claim_version"], "summary": "done B"},
                )["ok"]
                assert _delphi(proj, "update", run_id=run_id, request_id=f"rt-{agent_id}", input={"op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "done B"})["ok"]
                return {"outcome": "completed_slice", "completed_task_ids": [tid], "merged_commits": [], "summary": "done B"}
            assert _delphi(proj, "update", run_id=run_id, request_id=f"rt-nw-{agent_id}", input={"op": "retire", "agent_id": agent_id, "outcome": "no_work", "summary": "none"})["ok"]
            return {"outcome": "no_work", "completed_task_ids": [], "merged_commits": [], "summary": "none"}

        return _run()

    res = asyncio.run(
        hard_wf.run_hard_workflow(
            {"kvasir_root": str(ROOT), "project": str(proj), "run_id": run_id, "python": sys.executable},
            agent=recruit_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-br",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    assert res["ok"] is True and res["status"] == "completed"
    assert any("USE_CUSTOM_SIMD_PATH_FOR_TASK_B" in p for aid, p in prompts_by_agent.items() if aid != "s1-g1")

    proj_err = tmp_path / "recruit-err"
    proj_err.mkdir()
    opened_e = _delphi(
        proj_err,
        "open",
        mode="hard",
        goal="Stop slot on repeated claim_recruit errors",
        request_id="open-re-1",
        input={
            "worker_count": 2,
            "starting_workers": 1,
            "max_total_workers": 4,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    run_e = opened_e["run_id"]
    assert _delphi(proj_err, "prepare", run_id=run_e, agent_id="s1-g1", request_id="pe-1")["ok"]
    assert _delphi(proj_err, "record", run_id=run_e, agent_id="s1-g1", status="started", host_agent_id="h1", request_id="re-1")["ok"]
    assert _delphi(
        proj_err,
        "update",
        run_id=run_e,
        request_id="rec-err-1",
        input={"op": "recruit", "agent_id": "s1-g1", "handoff_note": "trigger recruit"},
    )["ok"]
    assert _delphi(proj_err, "record", run_id=run_e, agent_id="s1-g1", status="ended", request_id="end-1")["ok"]

    async def failing_claim_recruit(self, assigned_agent_id: str) -> dict[str, Any]:
        return {"ok": False, "error": "simulated claim_recruit error"}

    monkeypatch.setattr(hard_wf.CliBridge, "claim_recruit", failing_claim_recruit)
    sum_e = asyncio.run(
        asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {"kvasir_root": str(ROOT), "project": str(proj_err), "run_id": run_e, "python": sys.executable},
                agent=lambda **_kw: asyncio.sleep(0),
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-re",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=15.0,
        )
    )
    assert any(s["stop_reason"] == "recruit_error" for s in sum_e["slot_results"])
    assert sum_e["status"] == "partial"


def test_hard_referee_reset_persists_plateau_reset_reason_for_effort_accounting(tmp_path):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")

    project = tmp_path / "effort-reset"
    project.mkdir()
    opened = _delphi(
        project,
        "open",
        mode="hard",
        goal="Persist plateau_reset retired_reason on referee-cancelled hard worker",
        request_id="open-eff-1",
        input={
            "worker_count": 2,
            "starting_workers": 1,
            "max_total_workers": 4,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": True,
            "referee_interval_seconds": 1,
            "plateau_threshold": 80,
            "worker_home_isolation": False,
        },
    )
    run_id = opened["run_id"]
    b = _delphi(
        project,
        "update",
        run_id=run_id,
        request_id="b-eff",
        input={"op": "batch", "items": [{"id": "t1", "title": "First task"}, {"id": "t2", "title": "Second task"}]},
    )
    t1_id, t2_id = b["tasks"][0]["task_id"], b["tasks"][1]["task_id"]

    def eff_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if type_name == "research":
                if "S1·G1" in role:
                    return {"plateau_score": 90, "decision": "RESET", "reason": "Stalled on second task"}
                return {"plateau_score": 10, "decision": "CONTINUE", "reason": "ok"}
            agent_id = prompt.split("· `", 1)[1].split("`)", 1)[0]
            if agent_id == "s1-g1":
                c1 = _delphi(project, "update", run_id=run_id, request_id="c1", input={"op": "claim", "agent_id": agent_id, "task_id": t1_id})
                assert _delphi(
                    project,
                    "update",
                    run_id=run_id,
                    request_id="d1",
                    input={"op": "done", "agent_id": agent_id, "task_id": t1_id, "claim_version": c1["task"]["claim_version"], "summary": "done t1"},
                )["ok"]
                assert _delphi(project, "update", run_id=run_id, request_id="c2", input={"op": "claim", "agent_id": agent_id, "task_id": t2_id})["ok"]
                await asyncio.sleep(20.0)
                return {"outcome": "completed_slice", "completed_task_ids": [t1_id], "merged_commits": [], "summary": "x"}
            c2 = _delphi(project, "update", run_id=run_id, request_id="c2-g2", input={"op": "claim", "agent_id": agent_id, "task_id": t2_id})
            assert _delphi(
                project,
                "update",
                run_id=run_id,
                request_id="d2-g2",
                input={"op": "done", "agent_id": agent_id, "task_id": t2_id, "claim_version": c2["task"]["claim_version"], "summary": "done t2"},
            )["ok"]
            assert _delphi(project, "update", run_id=run_id, request_id="ret-g2", input={"op": "retire", "agent_id": agent_id, "outcome": "completed_slice", "summary": "done t2"})["ok"]
            return {"outcome": "completed_slice", "completed_task_ids": [t2_id], "merged_commits": [], "summary": "done t2"}

        return _run()

    summary = asyncio.run(
        hard_wf.run_hard_workflow(
            {"kvasir_root": str(ROOT), "project": str(project), "run_id": run_id, "python": sys.executable},
            agent=eff_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-eff",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            referee_poll_slice_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    assert summary["ok"] is True and summary["status"] == "completed"
    st = _delphi(project, "status", run_id=run_id)
    workers = {w["agent_id"]: w for w in st["workers"]}
    assert workers["s1-g1"]["status"] == "cancelled"
    assert workers["s1-g1"]["tasks_completed"] == 1
    assert workers["s1-g1"]["retired_reason"] == "plateau_reset"
    assert st["effort_summary"]["empty_or_reset_generations"] >= 1
    final_md = Path(summary["hard_final_path"]).read_text(encoding="utf-8")
    assert "`s1-g1`" in final_md and "`plateau_reset`" in final_md


def test_relay_engine_nested_json_extraction_outer_object():
    engine = importlib.import_module("delphi.gestalt-work.relay_engine")
    common = importlib.import_module("delphi.gestalt-work._workflow_common")

    wrapped_charters = (
        "Here is the partition:\n```json\n"
        '{"charters": ["Track A: dynamic programming", "Track B: local search"], "meta": {"k": "v"}}\n'
        "```\n"
    )
    assert common.extract_json_object(wrapped_charters) == {
        "charters": ["Track A: dynamic programming", "Track B: local search"],
        "meta": {"k": "v"},
    }
    assert engine.parse_slot_charters(wrapped_charters, 2) == [
        "Track A: dynamic programming",
        "Track B: local search",
    ]

    wrapped_hint = (
        'Reasoning {not json} -> {"target": 42.5, "direction": "below", '
        '"hint": "try structural rewrite", "meta": {"confidence": 0.9}}'
    )
    assert engine.parse_stretch_hint(
        wrapped_hint, direction="minimize", current_best=60.0, tier="medium"
    ) == pytest.approx(42.5)


def test_shared_watchdog_and_relay_seed_fallback_and_all_slot_failure_partial(tmp_path):
    common = importlib.import_module("delphi.gestalt-work._workflow_common")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")

    async def _test_watchdog_edge_cases():
        ref_started = asyncio.Event()
        release_ref = asyncio.Event()

        async def slow_worker():
            await asyncio.sleep(30.0)
            return "unreachable"

        async def resetting_check(_idx: int, _elapsed: float):
            ref_started.set()
            await release_ref.wait()
            return {"should_reset": True, "reason": "plateau"}

        task = asyncio.create_task(
            common.run_monitored_worker(
                slow_worker(),
                started_at=time.monotonic(),
                referee_enabled=True,
                referee_interval_seconds=0.05,
                first_check_delay=0.01,
                check_referee=resetting_check,
                poll_slice_seconds=0.01,
            )
        )
        await asyncio.wait_for(ref_started.wait(), timeout=5.0)
        task.cancel()
        release_ref.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        async def fast_worker():
            await asyncio.sleep(0.05)
            return {"outcome": "improved"}

        async def crashing_check(_idx: int, _elapsed: float):
            raise RuntimeError("diff read error")

        logs: list[str] = []
        res, reset_reason = await common.run_monitored_worker(
            fast_worker(),
            started_at=time.monotonic(),
            referee_enabled=True,
            referee_interval_seconds=0.01,
            first_check_delay=0.0,
            check_referee=crashing_check,
            poll_slice_seconds=0.01,
            log=logs.append,
            label="s1-g1",
        )
        assert res == {"outcome": "improved"} and reset_reason is None
        assert any("diff read error" in entry for entry in logs)

    asyncio.run(_test_watchdog_edge_cases())

    proj_iso = _init_git_repo(
        tmp_path / "iso-fallback",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "TAG = 'baseline'\ndef solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_iso = _delphi(
        proj_iso,
        "open",
        mode="relay_climb",
        goal="Isolated fallback stays isolated and syncs starting_score",
        request_id="open-ifb",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 4,
            "swarm_mode": "isolated",
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    rdir = Path(op_iso["relay_dir"])
    (rdir / "best" / "solver.py").write_text("TAG = 'global_leak'\ndef solve():\n    return 10.0\n", encoding="utf-8")
    seen_s1_w2: dict[str, Any] = {}

    def iso_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 80.0, "direction": "below", "hint": "push"}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            wd = _extract_work_dir(prompt)
            if aid == "s1-g1":
                shutil.rmtree(rdir / "islands" / "slot-01" / "best", ignore_errors=True)
                return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "w1"}
            if aid == "s1-g2":
                seen_s1_w2["code"] = (wd / "solver.py").read_text(encoding="utf-8")
                seen_s1_w2["prompt"] = prompt
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": aid}

        return _run()

    res_iso = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_iso["workflow_args"], "python": sys.executable},
            agent=iso_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-ifb",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_iso["ok"] is True
    assert "baseline" in seen_s1_w2["code"]
    assert "global_leak" not in seen_s1_w2["code"]
    assert "current verified seed score: 100" in seen_s1_w2["prompt"]

    proj_fail = _init_git_repo(
        tmp_path / "all-fail-partial",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_fail = _delphi(
        proj_fail,
        "open",
        mode="relay_climb",
        goal="All-slot failure returns partial even when eval_count >= 1",
        request_id="open-afp",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 5,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )

    def crashing_after_eval_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 80.0, "direction": "below", "hint": "push"}
            wd = _extract_work_dir(prompt)
            eval_cli = _extract_eval_cmd(prompt)
            (wd / "solver.py").write_text("def solve():\n    return 85.0\n", encoding="utf-8")
            _run_eval_cli(eval_cli)
            raise RuntimeError("worker crashed after running eval")

        return _run()

    res_fail = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_fail["workflow_args"], "python": sys.executable},
            agent=crashing_after_eval_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-afp",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_fail["ok"] is True
    assert res_fail["eval_count"] >= 1
    assert res_fail["status"] == "partial"
    assert res_fail["slot_results"][0]["stop_reason"] == "consecutive_failures"
