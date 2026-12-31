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

    async def failing_claim_recruit(self, _assigned_agent_id: str) -> dict[str, Any]:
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


def test_relay_promotion_gate_island_asymmetry_isolated_and_selective(tmp_path):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")
    store_mod = importlib.import_module("delphi.gestalt-work.store")

    def _make_noisy_project(name: str, counter_file: Path) -> Path:
        counter_file.write_text("{}", encoding="utf-8")
        return _init_git_repo(
            tmp_path / name,
            {
                ".gitignore": ".work/\n.kvasir/\n",
                "solver.py": "MODE = 'base'\n",
                "eval.py": (
                    "import json, pathlib, sys, solver\n"
                    f"cf = pathlib.Path({str(counter_file)!r})\n"
                    "counts = json.loads(cf.read_text())\n"
                    "m = solver.MODE\n"
                    "n = counts.get(m, 0)\n"
                    "counts[m] = n + 1\n"
                    "cf.write_text(json.dumps(counts))\n"
                    "if m == 'base': score = 0.50\n"
                    "elif m == 's1_global': score = [0.90, 0.91, 0.89][min(n, 2)]\n"
                    "elif m == 'below_seed': score = 0.40\n"
                    "elif m == 'local_mirage': score = [0.70, 0.44, 0.46][min(n, 2)]\n"
                    "elif m == 'local_crash':\n"
                    "    if n == 0: score = 0.75\n"
                    "    else: sys.exit(2)\n"
                    "elif m == 'global_rej_local_mirage': score = [0.95, 0.44, 0.46][min(n, 2)]\n"
                    "elif m == 'global_rej_local_ok': score = [0.95, 0.81, 0.79][min(n, 2)]\n"
                    "elif m == 'local_genuine': score = [0.70, 0.72, 0.68][min(n, 2)]\n"
                    "elif m == 'combine_mirage': score = [0.96, 0.60, 0.58][min(n, 2)]\n"
                    "else: score = 0.10\n"
                    "print(f'kvasir_score={score}')\n"
                ),
            },
        )

    cf_unit = tmp_path / "counts_unit.json"
    proj_unit = _make_noisy_project("island-gate-unit", cf_unit)
    opened = _delphi(
        proj_unit,
        "open",
        mode="relay_climb",
        goal="Verify symmetric local and global promotion gating in isolated islands",
        request_id="open-ig-unit",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "maximize",
            "worker_count": 2,
            "swarm_mode": "isolated",
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 0.05},
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    relay_dir = Path(opened["relay_dir"])
    store = store_mod.GestaltStore(str(proj_unit))

    assert _delphi(proj_unit, "prepare", run_id=run_id, agent_id="s1-g1", request_id="p-ig-1")["ok"]
    assert _delphi(proj_unit, "record", run_id=run_id, agent_id="s1-g1", status="started", host_agent_id="wf:ig1", request_id="r-ig-1")["ok"]
    st1 = relay_eval.stage_relay_leg(proj_unit, run_id, "s1-g1", seed_score=0.50)
    (Path(st1["work_dir"]) / "solver.py").write_text("MODE = 's1_global'\n", encoding="utf-8")
    res_g1 = relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s1-g1")
    assert res_g1["improved_global"] is True
    assert res_g1["incumbent_score"] == pytest.approx(0.90)

    assert _delphi(proj_unit, "prepare", run_id=run_id, agent_id="s2-g1", request_id="p-ig-2")["ok"]
    assert _delphi(proj_unit, "record", run_id=run_id, agent_id="s2-g1", status="started", host_agent_id="wf:ig2", request_id="r-ig-2")["ok"]
    st2 = relay_eval.stage_relay_leg(proj_unit, run_id, "s2-g1", seed_dir=relay_dir / "base", seed_score=0.50)
    work2 = Path(st2["work_dir"])
    host2 = Path(st2["host_leg_dir"])

    (work2 / "solver.py").write_text("MODE = 'below_seed'\n", encoding="utf-8")
    res_low = relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s2-g1")
    assert res_low["improved_global"] is False
    assert res_low["improved_leg"] is False
    assert json.loads(cf_unit.read_text())["below_seed"] == 1
    assert not (host2 / "best_candidate").exists()
    ev_low = [json.loads(ln) for ln in (host2 / "eval_events.jsonl").read_text().splitlines() if ln.strip()][-1]
    assert not ev_low.get("promotion_rejected")

    (work2 / "solver.py").write_text("MODE = 'local_mirage'\n", encoding="utf-8")
    res_lm = relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s2-g1")
    assert res_lm["improved_global"] is False
    assert res_lm["improved_leg"] is False
    assert res_lm["local_promotion_decision"]["status"] == "reject"
    assert json.loads(cf_unit.read_text())["local_mirage"] == 3
    assert not (host2 / "best_candidate").exists()
    assert not (host2 / "best_score.json").exists()
    ev_lm = [json.loads(ln) for ln in (host2 / "eval_events.jsonl").read_text().splitlines() if ln.strip()][-1]
    assert ev_lm.get("promotion_rejected") is True
    leg_best_after_lm, *_ = relay_eval._query_leg_eval_stats(store, run_id, "s2-g1", "maximize")
    assert leg_best_after_lm == pytest.approx(0.40)

    (work2 / "solver.py").write_text("MODE = 'local_crash'\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s2-g1")
    assert not (host2 / "best_candidate").exists()
    leg_best_after_crash, *_ = relay_eval._query_leg_eval_stats(store, run_id, "s2-g1", "maximize")
    assert leg_best_after_crash == pytest.approx(0.40)

    (work2 / "solver.py").write_text("MODE = 'global_rej_local_mirage'\n", encoding="utf-8")
    res_grlm = relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s2-g1")
    assert res_grlm["improved_global"] is False
    assert res_grlm["improved_leg"] is False
    assert res_grlm["local_promotion_decision"]["status"] == "reject"
    assert not (host2 / "best_candidate").exists()
    ev_grlm = [json.loads(ln) for ln in (host2 / "eval_events.jsonl").read_text().splitlines() if ln.strip()][-1]
    assert ev_grlm.get("promotion_rejected") is True

    (work2 / "solver.py").write_text("MODE = 'global_rej_local_ok'\n", encoding="utf-8")
    res_grlok = relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s2-g1")
    assert res_grlok["improved_global"] is False
    assert res_grlok["improved_leg"] is True
    assert res_grlok["score"] == pytest.approx(0.85)
    assert res_grlok["promotion_decision"]["status"] == "reject"
    assert res_grlok["local_promotion_decision"]["status"] == "promote"
    assert res_grlok["incumbent_score"] == pytest.approx(0.90)
    assert "s1_global" in (relay_dir / "best" / "solver.py").read_text(encoding="utf-8")
    assert "global_rej_local_ok" in (host2 / "best_candidate" / "solver.py").read_text(encoding="utf-8")
    assert json.loads((host2 / "best_score.json").read_text(encoding="utf-8"))["score"] == pytest.approx(0.85)
    ev_grlok = [json.loads(ln) for ln in (host2 / "eval_events.jsonl").read_text().splitlines() if ln.strip()][-1]
    assert ev_grlok.get("improved") is True and not ev_grlok.get("promotion_rejected")
    leg_best_after_ok, *_ = relay_eval._query_leg_eval_stats(store, run_id, "s2-g1", "maximize")
    assert leg_best_after_ok == pytest.approx(0.85)
    assert _delphi(proj_unit, "record", run_id=run_id, agent_id="s2-g1", status="ended", request_id="e-ig-2")["ok"]
    harv2 = relay_eval.harvest_and_cleanup_relay_leg(proj_unit, run_id, "s2-g1")
    assert harv2["leg_best_score"] == pytest.approx(0.85)

    assert _delphi(proj_unit, "prepare", run_id=run_id, agent_id="s2-g2", request_id="p-ig-3")["ok"]
    assert _delphi(proj_unit, "record", run_id=run_id, agent_id="s2-g2", status="started", host_agent_id="wf:ig3", request_id="r-ig-3")["ok"]
    st3 = relay_eval.stage_relay_leg(proj_unit, run_id, "s2-g2", seed_dir=relay_dir / "base", seed_score=0.50)
    work3 = Path(st3["work_dir"])
    host3 = Path(st3["host_leg_dir"])
    (work3 / "solver.py").write_text("MODE = 'local_genuine'\n", encoding="utf-8")
    res_lg = relay_eval.evaluate_relay_candidate(proj_unit, run_id, "s2-g2")
    assert res_lg["improved_global"] is False
    assert res_lg["improved_leg"] is True
    assert res_lg["score"] == pytest.approx(0.70)
    assert res_lg["local_promotion_decision"]["status"] == "promote"
    assert json.loads(cf_unit.read_text())["local_genuine"] == 3
    assert "local_genuine" in (host3 / "best_candidate" / "solver.py").read_text(encoding="utf-8")
    assert "s1_global" in (relay_dir / "best" / "solver.py").read_text(encoding="utf-8")
    leg3_best, *_ = relay_eval._query_leg_eval_stats(store, run_id, "s2-g2", "maximize")
    assert leg3_best == pytest.approx(0.70)

    cf_iso = tmp_path / "counts_iso.json"
    proj_iso = _make_noisy_project("island-gate-e2e", cf_iso)
    op_iso = _delphi(
        proj_iso,
        "open",
        mode="relay_climb",
        goal="End-to-end isolated island promotion gate",
        request_id="open-ig-e2e",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "maximize",
            "worker_count": 2,
            "max_total_workers": 4,
            "swarm_mode": "isolated",
            "stagger_seconds": 0,
            "referee_enabled": False,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 0.05},
        },
    )
    assert op_iso["ok"], op_iso
    s1_promoted = asyncio.Event()
    s2_w1_meta_seen: dict[str, Any] = {}

    def iso_gate_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 0.95, "direction": "above", "hint": "push"}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            wd = _extract_work_dir(prompt)
            eval_cli = _extract_eval_cmd(prompt)
            if aid == "s1-g1":
                (wd / "solver.py").write_text("MODE = 's1_global'\n", encoding="utf-8")
                res = _run_eval_cli(eval_cli)
                assert res["improved_global"] is True
                s1_promoted.set()
                return {"outcome": "improved", "best_score": 0.90, "evals_run": 1, "summary": "global 0.90"}
            if aid == "s2-g1":
                await asyncio.wait_for(s1_promoted.wait(), timeout=10.0)
                (wd / "solver.py").write_text("MODE = 'local_mirage'\n", encoding="utf-8")
                res = _run_eval_cli(eval_cli)
                assert res["improved_leg"] is False
                return {"outcome": "completed", "best_score": None, "evals_run": 1, "summary": "mirage rejected"}
            if aid == "s2-g2":
                s2_w1_meta_seen.update(
                    json.loads((Path(op_iso["relay_dir"]) / "islands" / "slot-02" / "meta.json").read_text())
                )
                (wd / "solver.py").write_text("MODE = 'global_rej_local_ok'\n", encoding="utf-8")
                res = _run_eval_cli(eval_cli)
                assert res["improved_global"] is False and res["improved_leg"] is True
                return {"outcome": "improved", "best_score": 0.85, "evals_run": 1, "summary": "local 0.85"}
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": aid}

        return _run()

    res_iso = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_iso["workflow_args"], "python": sys.executable},
            agent=iso_gate_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-ig-iso",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_iso["ok"] is True, res_iso
    assert s2_w1_meta_seen["score"] == pytest.approx(0.50)
    assert s2_w1_meta_seen["stalls"] == 1
    final_s2_meta = json.loads((Path(op_iso["relay_dir"]) / "islands" / "slot-02" / "meta.json").read_text())
    assert final_s2_meta["score"] == pytest.approx(0.85)
    assert final_s2_meta["stalls"] == 0
    assert res_iso["incumbent_score"] == pytest.approx(0.90)
    assert "s1_global" in (Path(op_iso["best_dir"]) / "solver.py").read_text(encoding="utf-8")
    assert "global_rej_local_ok" in (Path(op_iso["relay_dir"]) / "islands" / "slot-02" / "best" / "solver.py").read_text(encoding="utf-8")

    cf_sel = tmp_path / "counts_sel.json"
    proj_sel = _make_noisy_project("selective-gate-e2e", cf_sel)
    op_sel = _delphi(
        proj_sel,
        "open",
        mode="relay_climb",
        goal="End-to-end selective island promotion gate",
        request_id="open-ig-sel",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "maximize",
            "worker_count": 2,
            "max_total_workers": 4,
            "swarm_mode": "selective",
            "stagger_seconds": 0,
            "referee_enabled": False,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 0.05},
        },
    )
    assert op_sel["ok"], op_sel
    sel_w1_done = asyncio.Event()
    sel_w1_count = {"n": 0}

    def sel_gate_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role == "Relay Slot Charters":
                return {"charters": ["Track A: constructive.", "Track B: local search."]}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            wd = _extract_work_dir(prompt)
            eval_cli = _extract_eval_cmd(prompt)
            if aid == "s1-g1":
                (wd / "solver.py").write_text("MODE = 's1_global'\n", encoding="utf-8")
                _run_eval_cli(eval_cli)
                sel_w1_count["n"] += 1
                if sel_w1_count["n"] >= 2:
                    sel_w1_done.set()
                await sel_w1_done.wait()
                return {"outcome": "improved", "best_score": 0.90, "evals_run": 1, "summary": "s1"}
            if aid == "s2-g1":
                (wd / "solver.py").write_text("MODE = 'local_genuine'\n", encoding="utf-8")
                res = _run_eval_cli(eval_cli)
                assert res["improved_leg"] is True
                sel_w1_count["n"] += 1
                if sel_w1_count["n"] >= 2:
                    sel_w1_done.set()
                await sel_w1_done.wait()
                return {"outcome": "improved", "best_score": 0.70, "evals_run": 1, "summary": "s2"}
            if aid == "s2-g2":
                (wd / "solver.py").write_text("MODE = 'combine_mirage'\n", encoding="utf-8")
                res = _run_eval_cli(eval_cli)
                assert res["improved_global"] is False and res["improved_leg"] is False
                return {"outcome": "completed", "best_score": None, "evals_run": 1, "summary": "combine mirage"}
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": aid}

        return _run()

    res_sel = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_sel["workflow_args"], "python": sys.executable},
            agent=sel_gate_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-ig-sel",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_sel["ok"] is True, res_sel
    sel_s2_meta = json.loads((Path(op_sel["relay_dir"]) / "islands" / "slot-02" / "meta.json").read_text())
    assert sel_s2_meta["score"] == pytest.approx(0.70)
    assert res_sel["incumbent_score"] == pytest.approx(0.90)


def test_relay_referee_excludes_promotion_rejected_mirages(tmp_path):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")

    mirage_only = [
        {"score": 0.683, "improved": False, "promotion_rejected": True, "keep_hash": "mirage01", "duration_ms": 40}
    ]
    eval_sum, act_dig = relay_wf._format_referee_inputs(
        starting_score=0.50,
        direction="maximize",
        unit="",
        eval_events=mirage_only,
        elapsed_seconds=60.0,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
    )
    assert "[PROMOTION_REJECTED]" in eval_sum
    assert "[NEW BEST]" not in eval_sum
    assert "Best verified score in leg: 0.5 (no verified improvement over inherited seed yet)" in eval_sum
    assert "PROMOTION_REJECTED" in act_dig
    assert "NEW_BEST" not in act_dig

    mirage_then_real = mirage_only + [
        {"score": 0.62, "improved": True, "keep_hash": "real0002", "duration_ms": 40}
    ]
    eval_sum2, act_dig2 = relay_wf._format_referee_inputs(
        starting_score=0.50,
        direction="maximize",
        unit="",
        eval_events=mirage_then_real,
        elapsed_seconds=90.0,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
    )
    assert "eval#1:0.683 [PROMOTION_REJECTED]" in eval_sum2
    assert "eval#2:0.62 [NEW BEST]" in eval_sum2
    assert "Best verified score in leg: 0.62 (improved over inherited seed in this leg)" in eval_sum2
    assert "eval#1 hash=mirage01 score=0.683 (PROMOTION_REJECTED, 40ms)" in act_dig2
    assert "eval#2 hash=real0002 score=0.62 (NEW_BEST, 40ms)" in act_dig2

    cf = tmp_path / "mirage_ref_counts.json"
    cf.write_text("{}", encoding="utf-8")
    proj = _init_git_repo(
        tmp_path / "mirage-ref-live",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "MODE = 'base'\n",
            "eval.py": (
                "import json, pathlib, solver\n"
                f"cf = pathlib.Path({str(cf)!r})\n"
                "counts = json.loads(cf.read_text())\n"
                "m = solver.MODE\n"
                "n = counts.get(m, 0)\n"
                "counts[m] = n + 1\n"
                "cf.write_text(json.dumps(counts))\n"
                "if m == 'base': score = 0.50\n"
                "elif m == 'mirage': score = [0.95, 0.55, 0.55][min(n, 2)]\n"
                "else: score = 0.50\n"
                "print(f'kvasir_score={score}')\n"
            ),
        },
    )
    opened = _delphi(
        proj,
        "open",
        mode="relay_climb",
        goal="Ensure rejected mirage is flagged in eval_events.jsonl and excluded from referee NEW BEST",
        request_id="open-mir-ref",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "maximize",
            "worker_count": 2,
            "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 0.5},
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    assert _delphi(proj, "prepare", run_id=run_id, agent_id="s1-g1", request_id="p-mr-1")["ok"]
    assert _delphi(proj, "record", run_id=run_id, agent_id="s1-g1", status="started", host_agent_id="wf:mr1", request_id="r-mr-1")["ok"]
    staged = relay_eval.stage_relay_leg(proj, run_id, "s1-g1", seed_score=0.50)
    (Path(staged["work_dir"]) / "solver.py").write_text("MODE = 'mirage'\n", encoding="utf-8")
    res = relay_eval.evaluate_relay_candidate(proj, run_id, "s1-g1")
    assert res["improved_global"] is False
    assert res["improved_leg"] is False

    events = [
        json.loads(line)
        for line in (Path(staged["host_leg_dir"]) / "eval_events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(events) == 1
    assert events[0]["promotion_rejected"] is True
    assert events[0]["improved"] is False
    live_sum, live_dig = relay_wf._format_referee_inputs(
        starting_score=0.50,
        direction="maximize",
        unit="",
        eval_events=events,
        elapsed_seconds=30.0,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
    )
    assert "[PROMOTION_REJECTED]" in live_sum
    assert "[NEW BEST]" not in live_sum
    assert "no verified improvement over inherited seed yet" in live_sum
    assert "PROMOTION_REJECTED" in live_dig


def test_relay_unstarted_leg_skips_harvest_stalls_wipes_partial_and_survives_bridge_error(tmp_path, monkeypatch):
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")

    proj_unstarted = _init_git_repo(
        tmp_path / "unstarted-relay",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_u = _delphi(
        proj_unstarted,
        "open",
        mode="relay_climb",
        goal="Unstarted staging failures must not inflate stalls, waves, or retired_reason",
        request_id="open-unstarted",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 6,
            "swarm_mode": "isolated",
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    assert op_u["ok"], op_u
    run_u = op_u["run_id"]
    relay_dir_u = Path(op_u["relay_dir"])

    orig_stage = relay_wf.CliBridge.relay_stage
    orig_record = relay_wf.CliBridge.record
    orig_harvest = relay_wf.CliBridge.relay_harvest
    harvest_calls: list[str] = []

    async def stage_with_ro_migrant(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        res = await orig_stage(self, agent_id, **kwargs)
        if res.get("ok"):
            ro_dir = Path(res["leg_root"]) / "migrant_ref"
            ro_dir.mkdir(parents=True, exist_ok=True)
            ro_file = ro_dir / "solver.py"
            ro_file.write_text("READONLY = True\n", encoding="utf-8")
            os.chmod(ro_file, 0o444)
            os.chmod(ro_dir, 0o555)
        return res

    async def fail_record_started(self, agent_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        if status == "started":
            return {"ok": False, "error": "simulated start record failure"}
        return await orig_record(self, agent_id, status, **kwargs)

    async def spy_harvest(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        harvest_calls.append(agent_id)
        return await orig_harvest(self, agent_id, **kwargs)

    monkeypatch.setattr(relay_wf.CliBridge, "relay_stage", stage_with_ro_migrant)
    monkeypatch.setattr(relay_wf.CliBridge, "record", fail_record_started)
    monkeypatch.setattr(relay_wf.CliBridge, "relay_harvest", spy_harvest)

    res_u = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_u["workflow_args"], "python": sys.executable},
            agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("worker must not launch")),
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-unstarted",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_u["ok"] is True, res_u
    assert res_u["status"] == "partial"
    assert harvest_calls == []
    for slot_res in res_u["slot_results"]:
        assert slot_res["waves"] == 0
        assert slot_res["failed_legs"] == 2
        assert slot_res["stop_reason"] == "consecutive_failures"
    st_u = _delphi(proj_unstarted, "status", run_id=run_u)
    assert st_u["relay_progress"]["pool_consecutive_stalls"] == 0
    for s_idx in (1, 2):
        meta = json.loads((relay_dir_u / "islands" / f"slot-{s_idx:02d}" / "meta.json").read_text())
        assert meta["stalls"] == 0
    for w in st_u["workers"]:
        assert w["status"] == "not_started"
        assert w["retired_reason"] is None
    assert not (relay_dir_u / "legs").exists() or list((relay_dir_u / "legs").iterdir()) == []
    for leg_dir in (relay_dir_u / "host-legs").iterdir():
        assert not (leg_dir / "seed_snapshot").exists()

    proj_br = _init_git_repo(
        tmp_path / "finally-bridge-err",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_br = _delphi(
        proj_br,
        "open",
        mode="relay_climb",
        goal="Transient finally bridge error must not kill slot with slot_exception",
        request_id="open-br-1",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    assert op_br["ok"], op_br
    br_logs: list[str] = []
    flaky_state = {"harvest_calls": 0, "record_end_calls": 0}

    async def flaky_record(self, agent_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        if status == "ended" and flaky_state["record_end_calls"] == 0:
            flaky_state["record_end_calls"] += 1
            raise RuntimeError("transient record bridge error")
        return await orig_record(self, agent_id, status, **kwargs)

    async def flaky_harvest(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        flaky_state["harvest_calls"] += 1
        if flaky_state["harvest_calls"] == 1:
            raise RuntimeError("transient harvest bridge error")
        return await orig_harvest(self, agent_id, **kwargs)

    monkeypatch.setattr(relay_wf.CliBridge, "record", flaky_record)
    monkeypatch.setattr(relay_wf.CliBridge, "relay_harvest", flaky_harvest)

    def ok_worker(**_kw: Any):
        async def _run():
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "ok"}

        return _run()

    res_br = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_br["workflow_args"], "python": sys.executable},
            agent=ok_worker,
            phase=lambda _n: None,
            log=br_logs.append,
            conversation_id="conv-br-1",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_br["ok"] is True, res_br
    assert res_br["slot_results"][0]["stop_reason"] == "budget_exhausted"
    assert res_br["slot_results"][0]["waves"] == 2
    assert any("transient harvest bridge error" in entry for entry in br_logs)
    assert any("transient record bridge error" in entry for entry in br_logs)
    assert not (Path(op_br["relay_dir"]) / "legs").exists() or list((Path(op_br["relay_dir"]) / "legs").iterdir()) == []

    proj_br2 = _init_git_repo(
        tmp_path / "finally-bridge-persist",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_br2 = _delphi(
        proj_br2,
        "open",
        mode="relay_climb",
        goal="Repeated finally bridge errors stop at MAX_CONSECUTIVE_FAILURES instead of slot_exception",
        request_id="open-br-2",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 4,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )

    async def always_fail_harvest(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("persistent harvest error")

    monkeypatch.setattr(relay_wf.CliBridge, "relay_harvest", always_fail_harvest)
    res_br2 = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_br2["workflow_args"], "python": sys.executable},
            agent=ok_worker,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-br-2",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_br2["ok"] is True, res_br2
    assert res_br2["slot_results"][0]["stop_reason"] == "consecutive_failures"
    assert res_br2["slot_results"][0]["waves"] == 2


def test_async_resume_loads_persisted_instructions_and_falls_back_cleanly(tmp_path):
    async_wf = importlib.import_module("delphi.gestalt-work.async_workflow")

    project = tmp_path / "async-persisted-instr"
    project.mkdir()
    opened = _delphi(
        project,
        "open",
        mode="async_collaboration",
        goal="Preserve full prepared instructions on async workflow resume",
        request_id="open-as-instr",
        input={"worker_count": 2},
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]

    p1 = _delphi(project, "prepare", run_id=run_id, agent_id="worker-1", request_id="pre-i1")
    p2 = _delphi(project, "prepare", run_id=run_id, agent_id="worker-2", request_id="pre-i2")
    assert p1["ok"] and p2["ok"]
    instr1 = Path(p1["receipt_path"]).with_name("instructions.md")
    instr2 = Path(p2["receipt_path"]).with_name("instructions.md")
    assert instr1.is_file() and instr2.is_file()
    instr2.unlink()

    seen_prompts: dict[str, str] = {}

    def capture_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        aid = role.split()[-1]
        seen_prompts[aid] = prompt

        async def _run():
            target = p1["file_path"] if aid == "worker-1" else p2["file_path"]
            Path(target).write_text(f"# {aid} deliverable\n", encoding="utf-8")
            return {"status": "completed", "file_path": target, "summary": f"done {aid}"}

        return _run()

    handoff = asyncio.run(
        async_wf.run_async_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "worker_tasks": {
                    "worker-1": "Audit auth token expiry",
                    "worker-2": "Fallback worker focus",
                },
            },
            agent=capture_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-as-instr",
            step_index=1,
        )
    )
    assert handoff["ok"] is True, handoff
    assert "CLI fallback argv:" in seen_prompts["worker-1"]
    assert "Input templates directory:" in seen_prompts["worker-1"]
    assert "Template files:" in seen_prompts["worker-1"]
    assert "Initial direction:" in seen_prompts["worker-1"]
    assert seen_prompts["worker-1"].count("Current focused contribution: Audit auth token expiry") == 1

    assert "Fallback CLI call JSON:" in seen_prompts["worker-2"]
    assert "Current focused contribution: Fallback worker focus" in seen_prompts["worker-2"]

    instr1.write_text(
        instr1.read_text(encoding="utf-8") + "\nCurrent focused contribution: Audit auth token expiry\n",
        encoding="utf-8",
    )
    reconciled_dedup = async_wf._reconcile_prepared_instructions(
        {"agent_id": "worker-1", "receipt_path": p1["receipt_path"], "file_path": p1["file_path"]},
        goal="Preserve full prepared instructions on async workflow resume",
        project=project,
        run_id=run_id,
        task_override="Audit auth token expiry",
    )
    assert reconciled_dedup.count("Current focused contribution: Audit auth token expiry") == 1


def test_hard_resume_reconciles_stale_workers_and_rejects_finalized_reentry(tmp_path):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")
    git_int = importlib.import_module("delphi.gestalt-work.git_integration")
    iso_mod = importlib.import_module("delphi.gestalt-work.isolation")
    common = importlib.import_module("delphi.gestalt-work._workflow_common")

    proj_zero = _init_git_repo(
        tmp_path / "hard-resume-zero",
        {".gitignore": ".work/\n.kvasir/\n", "app.py": "VAL = 1\n"},
    )
    op0 = _delphi(
        proj_zero,
        "open",
        mode="hard",
        goal="Resume after crash with 0 tasks and 1 stale running worker without deadlocking",
        request_id="open-hr0",
        input={
            "worker_count": 2,
            "max_total_workers": 4,
            "stagger_seconds": 0,
            "workspace_mode": "git",
            "referee_enabled": False,
            "worker_home_isolation": True,
            "reviewer_on_landing": False,
        },
    )
    assert op0["ok"], op0
    rid0 = op0["run_id"]
    assert _delphi(proj_zero, "prepare", run_id=rid0, agent_id="s1-g1", request_id="p-hr0-1")["ok"]
    wt0 = git_int.create_worktree(proj_zero, rid0, "s1-g1")
    home0 = proj_zero / ".work" / "gestalt-work" / rid0 / "homes" / "s1-g1"
    iso_mod.stage_isolated_agent_home(home0)
    assert _delphi(
        proj_zero, "record", run_id=rid0, agent_id="s1-g1", status="started", host_agent_id="wf:hr0", request_id="r-hr0-1"
    )["ok"]
    spawned0: list[str] = []

    def agent0(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        aid = re.search(r"· `(s\d+-g\d+)`", prompt).group(1)
        spawned0.append(aid)

        async def _run():
            c = _delphi(
                proj_zero,
                "update",
                run_id=rid0,
                request_id=f"c-{aid}",
                input={"op": "create", "agent_id": aid, "title": "Bootstrap task", "description": "d", "output_scope": ["app.py"]},
            )
            tid = c["task"]["task_id"]
            cl = _delphi(proj_zero, "update", run_id=rid0, request_id=f"cl-{aid}", input={"op": "claim", "agent_id": aid, "task_id": tid})
            assert cl["ok"], cl
            done = _delphi(
                proj_zero,
                "update",
                run_id=rid0,
                request_id=f"dn-{aid}",
                input={"op": "done", "agent_id": aid, "task_id": tid, "claim_version": cl["task"]["claim_version"], "summary": "done"},
            )
            assert done["ok"], done
            return {"outcome": "completed_slice", "completed_task_ids": [tid], "merged_commits": [], "summary": "done"}

        return _run()

    res0 = asyncio.run(
        asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {**op0["workflow_args"], "python": sys.executable},
                agent=agent0,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-hr0",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=25.0,
        )
    )
    assert res0["ok"] is True and res0["status"] == "completed", res0
    assert "s1-g2" in spawned0
    assert not Path(wt0["repo_dir"]).exists()
    assert not home0.exists()

    proj = _init_git_repo(
        tmp_path / "hard-resume-claims",
        {".gitignore": ".work/\n.kvasir/\n", "app.py": "VAL = 1\n"},
    )
    op = _delphi(
        proj,
        "open",
        mode="hard",
        goal="Reconcile stale running+prepared workers, release claims, archive patch, and guard re-entry",
        request_id="open-hrc",
        input={
            "worker_count": 2,
            "max_total_workers": 6,
            "stagger_seconds": 0,
            "workspace_mode": "git",
            "referee_enabled": False,
            "worker_home_isolation": True,
            "reviewer_on_landing": True,
        },
    )
    assert op["ok"], op
    rid = op["run_id"]
    assert _delphi(proj, "prepare", run_id=rid, agent_id="s1-g1", request_id="p-hrc-1")["ok"]
    wt1 = git_int.create_worktree(proj, rid, "s1-g1")
    (Path(wt1["repo_dir"]) / "app.py").write_text("VAL = 99\n", encoding="utf-8")
    home1 = proj / ".work" / "gestalt-work" / rid / "homes" / "s1-g1"
    iso_mod.stage_isolated_agent_home(home1)
    assert _delphi(
        proj, "record", run_id=rid, agent_id="s1-g1", status="started", host_agent_id="wf:hrc1", request_id="r-hrc-1"
    )["ok"]
    created_t = _delphi(
        proj,
        "update",
        run_id=rid,
        request_id="ct-hrc",
        input={"op": "create", "agent_id": "s1-g1", "title": "Orphaned task", "description": "finish", "output_scope": ["app.py"]},
    )
    tid = created_t["task"]["task_id"]
    assert _delphi(proj, "update", run_id=rid, request_id="cl-hrc", input={"op": "claim", "agent_id": "s1-g1", "task_id": tid})["ok"]

    assert _delphi(proj, "prepare", run_id=rid, agent_id="s2-g1", request_id="p-hrc-2")["ok"]
    wt2 = git_int.create_worktree(proj, rid, "s2-g1")
    home2 = proj / ".work" / "gestalt-work" / rid / "homes" / "s2-g1"
    iso_mod.stage_isolated_agent_home(home2)

    def agent_finish(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role == "Gestalt Landing Reviewer":
                return "## Goal Alignment\nAll tasks completed."
            aid = re.search(r"· `(s\d+-g\d+)`", prompt).group(1)
            cl = _delphi(proj, "update", run_id=rid, request_id=f"cl-{aid}", input={"op": "claim", "agent_id": aid, "task_id": tid})
            if cl.get("ok"):
                done = _delphi(
                    proj,
                    "update",
                    run_id=rid,
                    request_id=f"dn-{aid}",
                    input={"op": "done", "agent_id": aid, "task_id": tid, "claim_version": cl["task"]["claim_version"], "summary": "recovered"},
                )
                assert done["ok"], done
                return {"outcome": "completed_slice", "completed_task_ids": [tid], "merged_commits": [], "summary": "recovered"}
            return {"outcome": "no_work", "completed_task_ids": [], "merged_commits": [], "summary": "none"}

        return _run()

    res = asyncio.run(
        asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {**op["workflow_args"], "python": sys.executable},
                agent=agent_finish,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-hrc",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=25.0,
        )
    )
    assert res["ok"] is True and res["status"] == "completed", res
    assert res["reviewer_ran"] is True
    assert not Path(wt1["repo_dir"]).exists() and not Path(wt2["repo_dir"]).exists()
    assert not home1.exists() and not home2.exists()
    assert (proj / ".work" / "gestalt-work" / rid / "archives" / "s1-g1.patch").is_file()
    st_after = _delphi(proj, "status", run_id=rid)
    w_by_id = {w["agent_id"]: w["status"] for w in st_after["workers"]}
    assert w_by_id["s1-g1"] == "failed"
    assert w_by_id["s2-g1"] == "not_started"

    report_path = Path(res["hard_final_path"])
    original_report = report_path.read_text(encoding="utf-8")
    llm_calls = {"n": 0}

    def forbid_agent(**_kw: Any):
        llm_calls["n"] += 1
        raise AssertionError("Must not launch workers or landing reviewer on finalized run")

    with pytest.raises(RuntimeError, match="not active"):
        asyncio.run(
            hard_wf.run_hard_workflow(
                {**op["workflow_args"], "python": sys.executable},
                agent=forbid_agent,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-hrc-reentry",
                step_index=2,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            )
        )
    assert llm_calls["n"] == 0
    assert report_path.read_text(encoding="utf-8") == original_report

    class _DummyBridge:
        async def finish(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            raise AssertionError("finish must not be called when status != active")

    f_ok, f_st, f_path, f_err = asyncio.run(
        common.finalize_landing(
            _DummyBridge(),
            run_id=rid,
            final_status={"status": "completed"},
            report_path=report_path,
            report_md="# CLOBBERED\n",
            finish_status="partial",
            finish_reason="should not overwrite",
            log=lambda *_a: None,
        )
    )
    assert (f_ok, f_st, f_path, f_err) == (True, "completed", str(report_path), None)
    assert report_path.read_text(encoding="utf-8") == original_report


def test_relay_resume_harvests_crashed_legs_classifies_partial_and_guards_reentry(tmp_path, monkeypatch):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")

    proj = _init_git_repo(
        tmp_path / "relay-resume-harvest",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op = _delphi(
        proj,
        "open",
        mode="relay_climb",
        goal="Harvest unverified winning edit from crashed running leg and wipe prepared leg on resume",
        request_id="open-rrh",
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
    assert op["ok"], op
    rid = op["run_id"]
    relay_dir = Path(op["relay_dir"])

    assert _delphi(proj, "prepare", run_id=rid, agent_id="s1-g1", request_id="p-rrh-1")["ok"]
    st1 = relay_eval.stage_relay_leg(proj, rid, "s1-g1", seed_dir=relay_dir / "base", seed_score=100.0)
    assert _delphi(proj, "record", run_id=rid, agent_id="s1-g1", status="started", host_agent_id="wf:rrh1", request_id="r-rrh-1")["ok"]
    (Path(st1["work_dir"]) / "solver.py").write_text("def solve():\n    return 40.0\n", encoding="utf-8")

    assert _delphi(proj, "prepare", run_id=rid, agent_id="s2-g1", request_id="p-rrh-2")["ok"]
    st2 = relay_eval.stage_relay_leg(proj, rid, "s2-g1", seed_dir=relay_dir / "base", seed_score=100.0)
    assert Path(st2["leg_root"]).is_dir()

    seen_wave2: dict[str, str] = {}

    def wave2_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 30.0, "direction": "below", "hint": "improve"}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            wd = _extract_work_dir(prompt)
            seen_wave2[aid] = (wd / "solver.py").read_text(encoding="utf-8")
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": aid}

        return _run()

    res = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op["workflow_args"], "python": sys.executable},
            agent=wave2_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rrh",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res["ok"] is True and res["status"] == "completed", res
    assert res["incumbent_score"] == pytest.approx(40.0)
    assert "40.0" in (Path(op["best_dir"]) / "solver.py").read_text(encoding="utf-8")
    assert "40.0" in seen_wave2["s1-g2"]
    assert "100.0" in seen_wave2["s2-g2"]
    assert not (relay_dir / "legs" / "s1-g1").exists()
    assert not (relay_dir / "legs" / "s2-g1").exists()
    isl1_meta = json.loads((relay_dir / "islands" / "slot-01" / "meta.json").read_text(encoding="utf-8"))
    isl2_meta = json.loads((relay_dir / "islands" / "slot-02" / "meta.json").read_text(encoding="utf-8"))
    assert isl1_meta["score"] == pytest.approx(40.0)
    assert isl2_meta["score"] == pytest.approx(100.0)
    assert isl2_meta["stalls"] == 1

    relay_report = Path(res["relay_final_path"])
    saved_report = relay_report.read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match="not active"):
        asyncio.run(
            relay_wf.run_relay_workflow(
                {**op["workflow_args"], "python": sys.executable},
                agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("no LLM on finalized relay run")),
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-rrh-re",
                step_index=2,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
            )
        )
    assert relay_report.read_text(encoding="utf-8") == saved_report

    proj_prep = _init_git_repo(
        tmp_path / "relay-prep-stop",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_prep = _delphi(
        proj_prep,
        "open",
        mode="relay_climb",
        goal="Classify waves==0 + prepare_stopped as partial",
        request_id="open-rps",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )

    async def fail_prepare(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "error": "All configured worker slots are occupied"}

    monkeypatch.setattr(relay_wf.CliBridge, "prepare", fail_prepare)
    res_prep = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_prep["workflow_args"], "python": sys.executable},
            agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not spawn")),
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rps",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_prep["ok"] is True and res_prep["status"] == "partial", res_prep
    assert res_prep["slot_results"][0]["waves"] == 0
    assert res_prep["slot_results"][0]["stop_reason"] == "prepare_stopped"

    proj_f0 = _init_git_repo(
        tmp_path / "relay-fail-zero-eval",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_f0 = _delphi(
        proj_f0,
        "open",
        mode="relay_climb",
        goal="Classify eval_count==0 with failed_legs>0 as partial",
        request_id="open-rf0",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 1,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )

    def crashing_leg(**_kw: Any):
        async def _run():
            raise RuntimeError("boom in leg")

        return _run()

    res_f0 = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_f0["workflow_args"], "python": sys.executable},
            agent=crashing_leg,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rf0",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_f0["ok"] is True and res_f0["status"] == "partial", res_f0
    assert res_f0["eval_count"] == 0
    assert res_f0["slot_results"][0]["failed_legs"] == 1


def test_record_started_ambiguity_fallback_and_relay_harvest_non_ok_failure(tmp_path, monkeypatch):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")
    common = importlib.import_module("delphi.gestalt-work._workflow_common")

    proj_h = _init_git_repo(
        tmp_path / "hard-start-ambig",
        {".gitignore": ".work/\n.kvasir/\n", "app.py": "VAL = 1\n"},
    )
    op_h = _delphi(
        proj_h,
        "open",
        mode="hard",
        goal="Recover from ambiguous record(started) timeout in hard_workflow",
        request_id="open-hsa",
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
    assert op_h["ok"], op_h
    rid_h = op_h["run_id"]
    orig_h_record = hard_wf.CliBridge.record
    orig_h_release = hard_wf.CliBridge.release_abandoned
    released_owners: list[str] = []

    async def ambig_h_record(self, agent_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        if agent_id == "s1-g1" and status == "started":
            committed = await orig_h_record(self, agent_id, status, **kwargs)
            assert committed["ok"]
            return {"ok": False, "error": "simulated CLI timeout after SQLite commit"}
        return await orig_h_record(self, agent_id, status, **kwargs)

    async def spy_h_release(self, owner_agent_id: str) -> dict[str, Any]:
        released_owners.append(owner_agent_id)
        return await orig_h_release(self, owner_agent_id)

    monkeypatch.setattr(hard_wf.CliBridge, "record", ambig_h_record)
    monkeypatch.setattr(hard_wf.CliBridge, "release_abandoned", spy_h_release)
    hard_seen: list[str] = []

    def hard_g2_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        aid = re.search(r"· `(s\d+-g\d+)`", prompt).group(1)
        hard_seen.append(aid)

        async def _run():
            c = _delphi(
                proj_h,
                "update",
                run_id=rid_h,
                request_id=f"c-{aid}",
                input={"op": "create", "agent_id": aid, "title": "Task after fallback", "description": "d", "output_scope": ["app.py"]},
            )
            tid = c["task"]["task_id"]
            cl = _delphi(proj_h, "update", run_id=rid_h, request_id=f"cl-{aid}", input={"op": "claim", "agent_id": aid, "task_id": tid})
            assert cl["ok"], cl
            done = _delphi(
                proj_h,
                "update",
                run_id=rid_h,
                request_id=f"dn-{aid}",
                input={"op": "done", "agent_id": aid, "task_id": tid, "claim_version": cl["task"]["claim_version"], "summary": "done"},
            )
            assert done["ok"], done
            return {"outcome": "completed_slice", "completed_task_ids": [tid], "merged_commits": [], "summary": "done"}

        return _run()

    res_h = asyncio.run(
        asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {**op_h["workflow_args"], "python": sys.executable},
                agent=hard_g2_agent,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-hsa",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=25.0,
        )
    )
    monkeypatch.undo()
    assert res_h["ok"] is True and res_h["status"] == "completed", res_h
    assert hard_seen == ["s1-g2"]
    assert "s1-g1" in released_owners
    w_h = {w["agent_id"]: w["status"] for w in _delphi(proj_h, "status", run_id=rid_h)["workers"]}
    assert w_h["s1-g1"] == "cancelled"
    assert w_h["s1-g2"] == "ended"

    proj_r = _init_git_repo(
        tmp_path / "relay-start-ambig",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_r = _delphi(
        proj_r,
        "open",
        mode="relay_climb",
        goal="Recover from ambiguous record(started) timeout in relay_workflow",
        request_id="open-rsa",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    rid_r = op_r["run_id"]
    orig_r_record = relay_wf.CliBridge.record

    async def ambig_r_record(self, agent_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        if agent_id == "s1-g1" and status == "started":
            committed = await orig_r_record(self, agent_id, status, **kwargs)
            assert committed["ok"]
            return {"ok": False, "error": "simulated CLI timeout after SQLite commit"}
        return await orig_r_record(self, agent_id, status, **kwargs)

    monkeypatch.setattr(relay_wf.CliBridge, "record", ambig_r_record)
    relay_seen: list[str] = []

    def relay_g2_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 50.0, "direction": "below", "hint": "go"}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            relay_seen.append(aid)
            wd = _extract_work_dir(prompt)
            (wd / "solver.py").write_text("def solve():\n    return 50.0\n", encoding="utf-8")
            _run_eval_cli(_extract_eval_cmd(prompt))
            return {"outcome": "improved", "best_score": 50.0, "evals_run": 1, "summary": "50"}

        return _run()

    res_r = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_r["workflow_args"], "python": sys.executable},
            agent=relay_g2_agent,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rsa",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_r["ok"] is True and res_r["status"] == "completed", res_r
    assert relay_seen == ["s1-g2"]
    assert res_r["incumbent_score"] == pytest.approx(50.0)
    w_r = {w["agent_id"]: w["status"] for w in _delphi(proj_r, "status", run_id=rid_r)["workers"]}
    assert w_r["s1-g1"] == "cancelled"
    assert w_r["s1-g2"] == "ended"

    proj_hn = _init_git_repo(
        tmp_path / "relay-harvest-non-ok",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_hn = _delphi(
        proj_hn,
        "open",
        mode="relay_climb",
        goal="Stop at MAX_CONSECUTIVE_FAILURES when relay_harvest returns ok=False without raising",
        request_id="open-rhn",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 4,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )

    async def non_ok_harvest(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "error": "CLI timed out after 360s"}

    monkeypatch.setattr(relay_wf.CliBridge, "relay_harvest", non_ok_harvest)
    res_hn = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_hn["workflow_args"], "python": sys.executable},
            agent=lambda **_kw: asyncio.sleep(0, result={"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "ok"}),
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rhn",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_hn["ok"] is True and res_hn["status"] == "partial", res_hn
    assert res_hn["slot_results"][0]["waves"] == 2
    assert res_hn["slot_results"][0]["stop_reason"] == "consecutive_failures"

    class _RetryBridge:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def record(self, _aid: str, st: str) -> dict[str, Any]:
            self.calls.append(st)
            if st == "ended" and len(self.calls) == 1:
                return {"ok": False, "error": "busy"}
            if st == "not_started":
                return {"ok": False, "error": "not_started is only for prepared"}
            return {"ok": True}

    rb1 = _RetryBridge()
    assert asyncio.run(common.record_terminal_outcome(rb1, "s1-g1", "ended")) == (True, "ended")
    assert rb1.calls == ["ended", "ended"]
    rb2 = _RetryBridge()
    assert asyncio.run(common.record_terminal_outcome(rb2, "s1-g1", "not_started")) == (True, "cancelled")
    assert rb2.calls == ["not_started", "not_started", "cancelled"]


def test_relay_eval_reap_preserves_partial_output_and_local_obs_digest_symmetry(tmp_path):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    store_mod = importlib.import_module("delphi.gestalt-work.store")

    class _PartialStubbornProc:
        pid = 99999998
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            if timeout == 2.0:
                raise subprocess.TimeoutExpired(
                    cmd="stubborn", timeout=timeout, output=b"partial stdout", stderr=b"partial stderr"
                )
            raise subprocess.TimeoutExpired(cmd="stubborn", timeout=timeout or 0)

        def kill(self) -> None:
            pass

        def wait(self, timeout=None) -> int:
            raise subprocess.TimeoutExpired(cmd="stubborn", timeout=timeout or 0)

    out_b, err_b = relay_eval._reap_process_group(_PartialStubbornProc())
    assert (out_b, err_b) == (b"partial stdout", b"partial stderr")
    assert relay_eval._finite_float("  3.5 ") == pytest.approx(3.5)
    assert relay_eval._finite_float(True) is None
    assert relay_eval._finite_float("nan") is None

    proj = _init_git_repo(
        tmp_path / "local-obs-sym",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "VAL = 0.5\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.VAL}')\n",
        },
    )
    opened = _delphi(
        proj,
        "open",
        mode="relay_climb",
        goal="Verify symmetric legacy digest matching in _relay_local_observations",
        request_id="open-los",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "maximize",
            "worker_count": 1,
            "swarm_mode": "isolated",
        },
    )
    rid = opened["run_id"]
    store = store_mod.GestaltStore(str(proj))
    with store.connect(write=True) as conn:
        conn.execute(
            "insert into relay_evals(eval_id,run_id,agent_id,slot_idx,wave,score,keep_hash,exact_keep_digest,"
            "improved_leg,improved_global,duration_ms,candidate_dir,created_ns) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ev_ref_legacy", rid, "s1-g1", 1, 1, 0.50, "ref_hash", None, 0, 0, 10, None, 1),
        )
        conn.execute(
            "insert into relay_evals(eval_id,run_id,agent_id,slot_idx,wave,score,keep_hash,exact_keep_digest,"
            "improved_leg,improved_global,duration_ms,candidate_dir,created_ns) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ev_ref_collide", rid, "s1-g1", 1, 1, 0.99, "ref_hash", "other_exact", 0, 0, 10, None, 2),
        )
        conn.execute(
            "insert into relay_evals(eval_id,run_id,agent_id,slot_idx,wave,score,keep_hash,exact_keep_digest,"
            "improved_leg,improved_global,duration_ms,candidate_dir,created_ns) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ev_cand_exact", rid, "s1-g1", 1, 1, 0.70, "cand_hash", "cand_exact", 0, 0, 10, None, 3),
        )
        cand_obs, inc_obs, _ = relay_eval._relay_local_observations(
            conn,
            store,
            rid,
            keep_hash="cand_hash",
            exact_keep_digest="cand_exact",
            ref_score=0.50,
            ref_hash="ref_hash",
            ref_exact="ref_exact",
        )
    assert [o["score"] for o in cand_obs] == [pytest.approx(0.70)]
    assert [o["score"] for o in inc_obs] == [pytest.approx(0.50)]
    assert inc_obs[0]["code_digest"] == "ref_hash"


def test_hard_prepare_stopped_and_recruit_prepare_failure_classify_partial(tmp_path, monkeypatch):
    hard_wf = importlib.import_module("delphi.gestalt-work.hard_workflow")

    proj_prep = tmp_path / "hard-prep-stop"
    proj_prep.mkdir()
    op_prep = _delphi(
        proj_prep,
        "open",
        mode="hard",
        goal="Classify non-budget prepare failure with 0 completed tasks as partial",
        request_id="open-hps",
        input={
            "worker_count": 2,
            "starting_workers": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    assert op_prep["ok"], op_prep

    async def fail_prepare_non_budget(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "error": "All configured worker slots are occupied"}

    monkeypatch.setattr(hard_wf.CliBridge, "prepare", fail_prepare_non_budget)
    res_prep = asyncio.run(
        hard_wf.run_hard_workflow(
            {**op_prep["workflow_args"], "python": sys.executable},
            agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not spawn")),
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-hps",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_prep["ok"] is True and res_prep["status"] == "partial", res_prep
    by_prep = {s["slot"]: s for s in res_prep["slot_results"]}
    assert by_prep[1]["stop_reason"] == "prepare_stopped"

    proj_budget = tmp_path / "hard-prep-budget"
    proj_budget.mkdir()
    op_budget = _delphi(
        proj_budget,
        "open",
        mode="hard",
        goal="Distinguish budget exhaustion in prepare() from prepare_stopped",
        request_id="open-hpb",
        input={
            "worker_count": 2,
            "starting_workers": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "workspace_mode": "files",
            "referee_enabled": False,
            "worker_home_isolation": False,
        },
    )
    assert op_budget["ok"], op_budget

    async def fail_prepare_budget(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "error": "Configured max_total_workers budget is exhausted"}

    monkeypatch.setattr(hard_wf.CliBridge, "prepare", fail_prepare_budget)
    res_budget = asyncio.run(
        hard_wf.run_hard_workflow(
            {**op_budget["workflow_args"], "python": sys.executable},
            agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not spawn")),
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-hpb",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            wake_poll_seconds=0.05,
        )
    )
    monkeypatch.undo()
    assert res_budget["ok"] is True and res_budget["status"] == "completed", res_budget
    by_budget = {s["slot"]: s for s in res_budget["slot_results"]}
    assert by_budget[1]["stop_reason"] == "budget_exhausted"

    proj_rec = tmp_path / "hard-recruit-prep-fail"
    proj_rec.mkdir()
    op_rec = _delphi(
        proj_rec,
        "open",
        mode="hard",
        goal="Classify claimed recruit ticket whose prepare() failed as partial",
        request_id="open-hrpf",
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
    assert op_rec["ok"], op_rec
    rid_rec = op_rec["run_id"]
    orig_prepare = hard_wf.CliBridge.prepare

    async def fail_reserve_prepare(self, agent_id: str, **kwargs: Any) -> dict[str, Any]:
        if agent_id.startswith("s2-"):
            return {"ok": False, "error": "transient prepare failure after claim_recruit"}
        return await orig_prepare(self, agent_id, **kwargs)

    monkeypatch.setattr(hard_wf.CliBridge, "prepare", fail_reserve_prepare)

    def base_agent_with_recruit(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        aid = re.search(r"· `(s\d+-g\d+)`", prompt).group(1)

        async def _run():
            res = _delphi(
                proj_rec,
                "update",
                run_id=rid_rec,
                request_id=f"res-{aid}",
                input={"op": "reserve", "agent_id": aid, "title": "Base task"},
            )
            assert res["ok"], res
            done = _delphi(
                proj_rec,
                "update",
                run_id=rid_rec,
                request_id=f"dn-{aid}",
                input={
                    "op": "done",
                    "agent_id": aid,
                    "task_id": res["task"]["task_id"],
                    "claim_version": res["task"]["claim_version"],
                    "summary": "Base work done",
                },
            )
            assert done["ok"], done
            rec = _delphi(
                proj_rec,
                "update",
                run_id=rid_rec,
                request_id=f"rec-{aid}",
                input={"op": "recruit", "agent_id": aid, "handoff_note": "Follow-up specialist slice"},
            )
            assert rec["ok"], rec
            await asyncio.sleep(0.15)
            return {"outcome": "completed_slice", "completed_task_ids": [res["task"]["task_id"]], "merged_commits": [], "summary": "ok"}

        return _run()

    res_rec = asyncio.run(
        asyncio.wait_for(
            hard_wf.run_hard_workflow(
                {**op_rec["workflow_args"], "python": sys.executable},
                agent=base_agent_with_recruit,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-hrpf",
                step_index=1,
                stagger_slice_seconds=0.01,
                pause_poll_seconds=0.05,
                wake_poll_seconds=0.05,
            ),
            timeout=20.0,
        )
    )
    monkeypatch.undo()
    assert res_rec["ok"] is True and res_rec["status"] == "partial", res_rec
    assert res_rec["generation_stats"]["completed_tasks"] == 1
    by_slot = {s["slot"]: s for s in res_rec["slot_results"]}
    assert by_slot[2]["stop_reason"] == "prepare_stopped"
    assert "recruit" in res_rec.get("reason", "").lower()


def test_relay_resume_reconciled_failed_legs_classify_partial_with_zero_evals(tmp_path):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    relay_wf = importlib.import_module("delphi.gestalt-work.relay_workflow")

    proj_b1 = _init_git_repo(
        tmp_path / "relay-resume-budget-exhausted",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_b1 = _delphi(
        proj_b1,
        "open",
        mode="relay_climb",
        goal="Classify 0-eval run with reconciled crashed leg at budget cap as partial",
        request_id="open-rrbe",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 1,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    assert op_b1["ok"], op_b1
    rid_b1 = op_b1["run_id"]
    assert _delphi(proj_b1, "prepare", run_id=rid_b1, agent_id="s1-g1", request_id="p-rrbe-1")["ok"]
    relay_eval.stage_relay_leg(proj_b1, rid_b1, "s1-g1", seed_dir=Path(op_b1["relay_dir"]) / "base", seed_score=100.0)
    assert _delphi(
        proj_b1, "record", run_id=rid_b1, agent_id="s1-g1", status="started", host_agent_id="wf:rrbe", request_id="r-rrbe-1"
    )["ok"]

    res_b1 = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_b1["workflow_args"], "python": sys.executable},
            agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("budget already exhausted")),
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rrbe",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_b1["ok"] is True and res_b1["status"] == "partial", res_b1
    assert res_b1["eval_count"] == 0
    assert res_b1["slot_results"][0]["stop_reason"] == "budget_exhausted"
    st_b1 = _delphi(proj_b1, "status", run_id=rid_b1)
    assert {w["agent_id"]: w["status"] for w in st_b1["workers"]} == {"s1-g1": "failed"}

    proj_b2 = _init_git_repo(
        tmp_path / "relay-resume-zero-eval-wave2",
        {
            ".gitignore": ".work/\n.kvasir/\n",
            "solver.py": "def solve():\n    return 100.0\n",
            "eval.py": "import solver\nprint(f'kvasir_score={solver.solve()}')\n",
        },
    )
    op_b2 = _delphi(
        proj_b2,
        "open",
        mode="relay_climb",
        goal="Classify 0-eval run with reconciled crashed leg and 0-eval wave2 as partial",
        request_id="open-rrz2",
        input={
            "keep_files": ["solver.py"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 1,
            "max_total_workers": 2,
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
    )
    assert op_b2["ok"], op_b2
    rid_b2 = op_b2["run_id"]
    assert _delphi(proj_b2, "prepare", run_id=rid_b2, agent_id="s1-g1", request_id="p-rrz2-1")["ok"]
    relay_eval.stage_relay_leg(proj_b2, rid_b2, "s1-g1", seed_dir=Path(op_b2["relay_dir"]) / "base", seed_score=100.0)
    assert _delphi(
        proj_b2, "record", run_id=rid_b2, agent_id="s1-g1", status="started", host_agent_id="wf:rrz2", request_id="r-rrz2-1"
    )["ok"]

    def no_eval_wave2(*, role: str, **_kw: Any):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 80.0, "direction": "below", "hint": "try"}
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "noop"}

        return _run()

    res_b2 = asyncio.run(
        relay_wf.run_relay_workflow(
            {**op_b2["workflow_args"], "python": sys.executable},
            agent=no_eval_wave2,
            phase=lambda _n: None,
            log=lambda *_a: None,
            conversation_id="conv-rrz2",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_b2["ok"] is True and res_b2["status"] == "partial", res_b2
    assert res_b2["eval_count"] == 0
    assert res_b2["slot_results"][0]["waves"] == 1


def test_async_parallel_cancel_falls_back_from_not_started_to_cancelled_and_releases_claims(tmp_path, monkeypatch):
    async_wf = importlib.import_module("delphi.gestalt-work.async_workflow")

    proj = tmp_path / "async-parallel-cancel-race"
    proj.mkdir()
    opened = _delphi(
        proj,
        "open",
        mode="async_collaboration",
        goal="Fallback not_started -> cancelled and release claims on parallel cancel race",
        request_id="open-apcr",
        input={"worker_count": 2},
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    orig_status = async_wf.AsyncCliBridge.status
    status_calls = {"n": 0}

    async def stale_snapshot_status(self, *, limit: int = 50, **fields: Any) -> dict[str, Any]:
        status_calls["n"] += 1
        res = await orig_status(self, limit=limit, **fields)
        if status_calls["n"] == 2 and res.get("ok"):
            patched = dict(res)
            patched["workers"] = [
                ({**w, "status": "prepared"} if w.get("agent_id") == "worker-1" else w)
                for w in (res.get("workers") or [])
            ]
            return patched
        return res

    monkeypatch.setattr(async_wf.AsyncCliBridge, "status", stale_snapshot_status)

    def racing_parallel(items: list[Any], _fn: Any):
        async def _run():
            assert _delphi(
                proj, "record", run_id=run_id, agent_id="worker-1", status="started", host_agent_id="wf:apcr1", request_id="r-apcr-1"
            )["ok"]
            assert _delphi(
                proj,
                "update",
                run_id=run_id,
                request_id="res-apcr-1",
                input={"op": "reserve", "agent_id": "worker-1", "title": "Raced claim on worker-1"},
            )["ok"]
            raise asyncio.CancelledError()

        return _run()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            async_wf.run_async_workflow(
                {**opened["workflow_args"], "python": sys.executable},
                agent=lambda **_kw: (_ for _ in ()).throw(AssertionError("parallel short-circuited")),
                parallel=racing_parallel,
                phase=lambda _n: None,
                log=lambda *_a: None,
                conversation_id="conv-apcr",
                step_index=1,
            )
        )
    monkeypatch.undo()

    st_after = _delphi(proj, "status", run_id=run_id)
    assert st_after["ok"], st_after
    by_w = {w["agent_id"]: w["status"] for w in st_after["workers"]}
    assert by_w == {"worker-1": "cancelled", "worker-2": "not_started"}
    assert len(st_after["tasks"]) == 1
    assert st_after["tasks"][0]["state"] == "queued"
    assert st_after["tasks"][0]["owner"] is None
    report = proj / "cancel_report.md"
    report.write_text("# Cancelled\n", encoding="utf-8")
    fin = _delphi(
        proj,
        "finish",
        run_id=run_id,
        request_id="fin-apcr",
        file_path=str(report),
        status="stopped",
        input={"reason": "cancelled cleanly"},
    )
    assert fin["ok"], fin
