"""Behavioral contract tests for Gestalt-Work mode='relay_climb'."""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import shlex
import sqlite3
import stat
import subprocess
import sys

import pytest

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


def _create_toy_opt_repo(repo: Path, *, baseline_cost: float = 100.0) -> str:
    """Create a fast (~15ms eval) disposable Python optimization git repo with dirty noise."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    (repo / ".gitignore").write_text(".work/\n.kvasir/\n__pycache__/\n", encoding="utf-8")
    (repo / "solver.py").write_text(
        f'STRATEGY = "baseline"\n\ndef solve():\n    return {baseline_cost!r}\n',
        encoding="utf-8",
    )
    (repo / "eval.py").write_text(
        "import importlib\n"
        "import solver\n"
        "val = float(solver.solve())\n"
        "print(f'kvasir_score={val:.6f}')\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".gitignore", "solver.py", "eval.py")
    _git(repo, "commit", "-m", "initial toy optimizer")
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # Add untracked noise & agent state that MUST be excluded from clean base snapshot.
    (repo / "sweep.py").write_text("# dirty untracked sweep script\nSECRET = 1\n", encoding="utf-8")
    claude_dir = repo / ".claude"
    claude_dir.mkdir(exist_ok=True)
    (claude_dir / "settings.json").write_text('{"note": "must be excluded"}\n', encoding="utf-8")
    return head_sha


def _make_caller(project: Path, payload_dir: Path):
    payload_dir.mkdir(parents=True, exist_ok=True)
    counter = 0

    def invoke(action: str, payload: dict | None = None, **fields) -> dict:
        nonlocal counter
        counter += 1
        args = {"project": str(project), "workflow": "gestalt_work", "action": action, **fields}
        if action != "status":
            args.setdefault("request_id", f"req_{counter}")
        if payload is not None:
            path = payload_dir / f"payload-{counter}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            args["input_path"] = str(path)
        return call_tool("ka_delphi", args)

    return invoke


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


def test_relay_open_clean_base_baseline_and_validation_fail_closed(tmp_path):
    project = tmp_path / "toy-open"
    io_dir = tmp_path / "inputs"
    head_sha = _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, io_dir)
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"

    # Fail-closed validation checks: no .kvasir or .work created on invalid input.
    invalid_payloads = [
        {"keep_files": [], "eval_cmd": eval_cmd, "direction": "minimize"},
        {"keep_files": ["../escape.py"], "eval_cmd": eval_cmd, "direction": "minimize"},
        {"keep_files": [".git/config"], "eval_cmd": eval_cmd, "direction": "minimize"},
        {"keep_files": ["missing.py"], "eval_cmd": eval_cmd, "direction": "minimize"},
        {"keep_files": ["solver.py", "solver.py"], "eval_cmd": eval_cmd, "direction": "minimize"},
        {"keep_files": ["solver.py"], "eval_cmd": "   ", "direction": "minimize"},
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "sideways"},
        # Non-monotone targets for minimize (increasing) and maximize (decreasing)
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "minimize", "targets": [80.0, 90.0]},
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "maximize", "targets": [120.0, 110.0]},
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "minimize", "targets": [80.0, 80.0]},
        # Invalid taper_width > worker_count
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "minimize", "worker_count": 2, "taper_width": 3},
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "minimize", "unknown_flag": True},
    ]
    for bad in invalid_payloads:
        res = invoke("open", bad, mode="relay_climb", goal="Minimize toy cost")
        assert not res["ok"], f"Expected rejection for {bad}, got {res}"
    assert not (project / ".kvasir").exists()
    assert not (project / ".work").exists()

    # Valid open creates clean base/, computes exact baseline_score=100.0, and populates relay_progress.
    valid_cfg = {
        "keep_files": ["solver.py"],
        "eval_cmd": eval_cmd,
        "direction": "minimize",
        "unit": "ms",
        "worker_count": 2,
        "max_total_workers": 6,
        "targets": [75.0, 50.0, 25.0],
        "diversity_top_m": 2,
    }
    opened = invoke("open", valid_cfg, mode="relay_climb", goal="Minimize toy cost", request_id="open_relay_1")
    assert opened["ok"], opened
    assert opened["mode"] == "relay_climb"
    assert opened["baseline_score"] == 100.0
    assert opened["snapshot_method"] == "git_archive"
    assert Path(opened["instruction_path"]).name == "relay-policy.md"
    assert Path(opened["workflow_script_path"]).name == "relay_workflow.wf"
    assert opened["workflow_args"] == {
        "kvasir_root": str(ROOT),
        "project": str(project.resolve()),
        "run_id": opened["run_id"],
    }

    # Verify clean base snapshot excludes .git, .claude, and untracked sweep.py.
    base_dir = Path(opened["base_dir"])
    best_dir = Path(opened["best_dir"])
    assert (base_dir / "solver.py").is_file()
    assert (base_dir / "eval.py").is_file()
    assert not (base_dir / ".git").exists()
    assert not (base_dir / ".claude").exists()
    assert not (base_dir / "sweep.py").exists()
    assert (best_dir / "solver.py").is_file()

    # Idempotent replay returns same run_id and baseline.
    replay = invoke("open", valid_cfg, mode="relay_climb", goal="Minimize toy cost", request_id="open_relay_1")
    assert replay["ok"] and replay.get("idempotent") is True
    assert replay["run_id"] == opened["run_id"]

    # status() attaches relay_progress cleanly.
    st = invoke("status", run_id=opened["run_id"])
    assert st["ok"], st
    rp = st["relay_progress"]
    assert rp["baseline_score"] == 100.0
    assert rp["incumbent_score"] == 100.0
    assert rp["eval_count"] == 0
    assert len(rp["top_candidates"]) == 1
    assert rp["top_candidates"][0]["keep_hash"] == opened["baseline_hash"]
    assert _git(project, "rev-parse", "HEAD").stdout.strip() == head_sha


def test_relay_eval_clean_overlay_rejects_untracked_helper_and_promotes_mid_leg(tmp_path):
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")

    # Score parser coverage matching nanoclimb/src/eval.rs + kvasir_score.
    assert relay_eval.parse_score("log line\nkvasir_score=42.5\n") == 42.5
    assert relay_eval.parse_score("nanoclimb_score: 19.25,\n") == 19.25
    assert relay_eval.parse_score("baseline_score=100 score=31.5\n") == 31.5
    assert relay_eval.parse_score('{"score": 12.75}\n') == 12.75
    assert relay_eval.parse_score("warm up\n7.125\n") == 7.125
    assert relay_eval.parse_score("score=nan\n") is None
    assert relay_eval.parse_score("no number here\n") is None

    project = tmp_path / "toy-eval"
    io_dir = tmp_path / "inputs"
    _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, io_dir)
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"

    opened = invoke(
        "open",
        {
            "keep_files": ["solver.py"],
            "eval_cmd": eval_cmd,
            "direction": "minimize",
            "worker_count": 2,
            "diversity_top_m": 2,
        },
        mode="relay_climb",
        goal="Minimize toy cost",
        request_id="open_eval_test",
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    relay_dir = Path(opened["relay_dir"])
    best_dir = Path(opened["best_dir"])

    prep = invoke("prepare", run_id=run_id, agent_id="s1-g1")
    assert prep["ok"] and prep["ordinal"] == 1 and prep["generation"] == 1
    assert invoke("record", run_id=run_id, agent_id="s1-g1", status="started", host_agent_id="wf:test:s1-g1")["ok"]

    rc_stage, staged = _run_gestalt_cli(
        project, "relay-stage", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1"
    )
    assert rc_stage == 0 and staged["ok"], staged
    work_dir = Path(staged["work_dir"])
    host_leg_dir = Path(staged["host_leg_dir"])
    assert not (work_dir / "sweep.py").exists()
    assert not (work_dir / ".git").exists()

    # 1. Candidate depending on an untracked helper file in work_dir MUST fail clean-overlay evaluation!
    (work_dir / "secret_helper.py").write_text("VAL = 5.0\n", encoding="utf-8")
    (work_dir / "solver.py").write_text(
        "import secret_helper\ndef solve():\n    return secret_helper.VAL\n",
        encoding="utf-8",
    )
    rc_bad, res_bad = _run_gestalt_cli(
        project, "relay-eval", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1"
    )
    assert rc_bad == 1 and not res_bad["ok"]
    assert "secret_helper" in res_bad["error"]
    # Verify throwaway verify-* dirs were cleaned up and incumbent did not change.
    verify_tmp = host_leg_dir / "verify_tmp"
    assert not verify_tmp.exists() or list(verify_tmp.iterdir()) == []
    assert invoke("status", run_id=run_id)["relay_progress"]["incumbent_score"] == 100.0

    # 2. Self-contained improvement promotes immediately to relay/best/ MID-LEG and checkpoints host-side.
    (work_dir / "solver.py").write_text(
        'STRATEGY = "fast_a"\n\ndef solve():\n    return 35.0\n',
        encoding="utf-8",
    )
    rc_good, res_good = _run_gestalt_cli(
        project, "relay-eval", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1"
    )
    assert rc_good == 0 and res_good["ok"], res_good
    assert res_good["score"] == 35.0
    assert res_good["improved_leg"] is True
    assert res_good["improved_global"] is True
    assert res_good["incumbent_score"] == 35.0
    # Immediately visible in relay/best/ mid-leg and host-only checkpoint!
    assert "35.0" in (best_dir / "solver.py").read_text(encoding="utf-8")
    assert "35.0" in (host_leg_dir / "best_candidate" / "solver.py").read_text(encoding="utf-8")
    assert (host_leg_dir / "eval_events.jsonl").is_file()
    # Project working tree remains untouched (still baseline 100.0).
    assert "100.0" in (project / "solver.py").read_text(encoding="utf-8")

    # 3. Alternate --candidate single file (worse than 35.0, better than 100.0) populates distinct candidate
    # without displacing global best or mutating work_dir.
    alt_file = tmp_path / "alt_candidate.py"
    alt_file.write_text('STRATEGY = "alt_b"\n\ndef solve():\n    return 55.0\n', encoding="utf-8")
    rc_alt, res_alt = _run_gestalt_cli(
        project,
        "relay-eval",
        "--project",
        str(project),
        "--run-id",
        run_id,
        "--agent-id",
        "s1-g1",
        "--candidate",
        str(alt_file),
    )
    assert rc_alt == 0 and res_alt["ok"], res_alt
    assert res_alt["score"] == 55.0
    assert res_alt["improved_leg"] is False
    assert res_alt["improved_global"] is False
    assert res_alt["incumbent_score"] == 35.0

    rc_st, relay_st = _run_gestalt_cli(project, "relay-status", "--project", str(project), "--run-id", run_id)
    assert rc_st == 0 and relay_st["ok"], relay_st
    assert relay_st["incumbent_score"] == 35.0
    assert relay_st["eval_count"] == 2
    assert [c["score"] for c in relay_st["top_candidates"]] == [35.0, 55.0, 100.0]

    # Harvest & cleanup wipes legs/s1-g1 completely while keeping host-legs audit logs.
    assert invoke("record", run_id=run_id, agent_id="s1-g1", status="ended")["ok"]
    rc_harv, harv = _run_gestalt_cli(
        project, "relay-harvest", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1"
    )
    assert rc_harv == 0 and harv["ok"] and harv["wiped_leg_dir"] is True
    assert not (relay_dir / "legs" / "s1-g1").exists()
    assert (host_leg_dir / "eval_events.jsonl").is_file()


def test_top_m_diversity_seed_selector_and_nelson_tapering():
    engine = importlib.import_module("delphi.gestalt-work.relay_engine")

    top_candidates = [
        {"keep_hash": "hash_rank1", "score": 40.0, "snapshot_dir": "/tmp/cands/hash_rank1"},
        {"keep_hash": "hash_rank2", "score": 50.0, "snapshot_dir": "/tmp/cands/hash_rank2"},
        {"keep_hash": "hash_rank3", "score": 70.0, "snapshot_dir": "/tmp/cands/hash_rank3"},
    ]

    # Wave 2 (plastic wave <= taper_after_waves=2): Slot 1 -> Rank 1, Slot 2 -> Rank 2 (anti-crowding-out!).
    s1_w2 = engine.select_seed_for_slot(
        1, 2, swarm_mode="greedy", top_candidates=top_candidates, best_dir="/tmp/best",
        incumbent_score=40.0, incumbent_hash="hash_rank1", island_best=None,
        taper_after_waves=2, diversity_top_m=2,
    )
    s2_w2 = engine.select_seed_for_slot(
        2, 2, swarm_mode="greedy", top_candidates=top_candidates, best_dir="/tmp/best",
        incumbent_score=40.0, incumbent_hash="hash_rank1", island_best=None,
        taper_after_waves=2, diversity_top_m=2,
    )
    assert s1_w2["keep_hash"] == "hash_rank1" and s1_w2["source"] == "diversity_pool"
    assert s2_w2["keep_hash"] == "hash_rank2" and s2_w2["source"] == "diversity_pool"
    assert s1_w2["seed_dir"] != s2_w2["seed_dir"]

    # Wave 3 (polish wave > taper_after_waves=2): converges onto global incumbent best_dir.
    s2_w3 = engine.select_seed_for_slot(
        2, 3, swarm_mode="greedy", top_candidates=top_candidates, best_dir="/tmp/best",
        incumbent_score=40.0, incumbent_hash="hash_rank1", island_best=None,
        taper_after_waves=2, diversity_top_m=2,
    )
    assert s2_w3["source"] == "global_incumbent"
    assert s2_w3["seed_dir"] == "/tmp/best"
    assert s2_w3["score"] == 40.0

    # Isolated mode ignores global pool and uses island_best.
    iso = engine.select_seed_for_slot(
        2, 2, swarm_mode="isolated", top_candidates=top_candidates, best_dir="/tmp/best",
        incumbent_score=40.0, incumbent_hash="hash_rank1",
        island_best={"seed_dir": "/tmp/isl2", "score": 65.0, "keep_hash": "hash_isl2"},
        taper_after_waves=2, diversity_top_m=2,
    )
    assert iso["source"] == "island_best" and iso["seed_dir"] == "/tmp/isl2" and iso["score"] == 65.0

    # Nelson Tapering contracts.
    assert engine.should_nelson_taper(
        2, 3, nelson_taper=True, taper_after_waves=2, taper_width=1,
        worker_count=2, improved_over_baseline=True, swarm_mode="greedy",
    ) is True
    # Slot 1 stays alive to polish.
    assert engine.should_nelson_taper(
        1, 3, nelson_taper=True, taper_after_waves=2, taper_width=1,
        worker_count=2, improved_over_baseline=True, swarm_mode="greedy",
    ) is False
    # Never taper before taper_after_waves, or if unimproved, or if disabled, or if isolated.
    assert engine.should_nelson_taper(
        2, 2, nelson_taper=True, taper_after_waves=2, taper_width=1,
        worker_count=2, improved_over_baseline=True, swarm_mode="greedy",
    ) is False
    assert engine.should_nelson_taper(
        2, 3, nelson_taper=True, taper_after_waves=2, taper_width=1,
        worker_count=2, improved_over_baseline=False, swarm_mode="greedy",
    ) is False
    assert engine.should_nelson_taper(
        2, 3, nelson_taper=False, taper_after_waves=2, taper_width=1,
        worker_count=2, improved_over_baseline=True, swarm_mode="greedy",
    ) is False
    assert engine.should_nelson_taper(
        2, 3, nelson_taper=True, taper_after_waves=2, taper_width=1,
        worker_count=2, improved_over_baseline=True, swarm_mode="isolated",
    ) is False


def test_stretch_hint_tiers_policy_zero_prose_prompt_and_fallback():
    engine = importlib.import_module("delphi.gestalt-work.relay_engine")

    # Parallel greedy portfolio: stalls=0 cycles medium/bold/tight; stalls=1 -> tight/medium/tight; stalls>=2 -> tight.
    assert [engine.select_hint_tier(s, 1, 0, True) for s in (0, 1, 2)] == ["medium", "bold", "tight"]
    assert [engine.select_hint_tier(s, 2, 0, True) for s in (0, 1, 2)] == ["bold", "tight", "medium"]
    assert [engine.select_hint_tier(s, 1, 1, True) for s in (0, 1, 2)] == ["tight", "medium", "tight"]
    assert [engine.select_hint_tier(s, 1, 2, True) for s in (0, 1, 2)] == ["tight", "tight", "tight"]
    # Serial/isolated: medium at stalls=0, tight at stalls>=1.
    assert engine.select_hint_tier(0, 1, 0, False) == "medium"
    assert engine.select_hint_tier(0, 1, 1, False) == "tight"

    # Target policy: leg 0 unhinted unless hint_first_leg=True; milestone skips <25% remaining.
    assert engine.select_target_policy(
        0, 100.0, hint_first_leg=False, targets=[80.0, 50.0], baseline_score=100.0, direction="minimize"
    ) == ("unhinted", None)
    assert engine.select_target_policy(
        0, 100.0, hint_first_leg=True, targets=[80.0, 50.0], baseline_score=100.0, direction="minimize"
    ) == ("milestone", 80.0)
    # 82.0 is within <25% of step (100->80 has step 20, remaining 2 < 5), so skips 80 -> picks 50!
    assert engine.select_target_policy(
        1, 82.0, hint_first_leg=False, targets=[80.0, 50.0], baseline_score=100.0, direction="minimize"
    ) == ("milestone", 50.0)
    # Past all milestones -> dynamic_stretch.
    assert engine.select_target_policy(
        2, 40.0, hint_first_leg=False, targets=[80.0, 50.0], baseline_score=100.0, direction="minimize"
    ) == ("dynamic_stretch", None)

    # Zero-prose prompt & deterministic fallbacks.
    prompt = engine.build_stretch_hint_prompt(
        "Minimize schedule makespan", "minimize", "ms", 100.0, [100.0, 60.0], 60.0, "bold"
    )
    assert "NO algorithmic advice" in prompt
    assert "BOLD" in prompt

    assert math.isclose(engine.fallback_stretch_target("minimize", 100.0, "tight"), 98.0)
    assert math.isclose(engine.fallback_stretch_target("minimize", 100.0, "medium"), 95.0)
    assert math.isclose(engine.fallback_stretch_target("minimize", 100.0, "bold"), 91.0)
    assert math.isclose(engine.fallback_stretch_target("maximize", 100.0, "bold"), 109.0)

    # Valid target accepted; worse/invalid/non-JSON falls back deterministically.
    assert engine.parse_stretch_hint({"target": 52.0, "direction": "below", "hint": "push"}, direction="minimize", current_best=60.0, tier="medium") == 52.0
    assert math.isclose(
        engine.parse_stretch_hint({"target": 65.0, "direction": "below", "hint": "worse"}, direction="minimize", current_best=60.0, tier="medium"),
        57.0,
    )
    assert math.isclose(
        engine.parse_stretch_hint("not json at all", direction="maximize", current_best=50.0, tier="tight"),
        51.0,
    )


def test_relay_workflow_e2e_diversity_tapering_referee_reset_and_full_wipe(tmp_path):
    relay_workflow = importlib.import_module("delphi.gestalt-work.relay_workflow")
    project = tmp_path / "toy-e2e"
    io_dir = tmp_path / "inputs"
    head_sha = _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, io_dir)
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"

    opened = invoke(
        "open",
        {
            "keep_files": ["solver.py"],
            "eval_cmd": eval_cmd,
            "direction": "minimize",
            "unit": "ms",
            "worker_count": 2,
            "max_total_workers": 5,
            "swarm_mode": "greedy",
            "nelson_taper": True,
            "taper_after_waves": 2,
            "taper_width": 1,
            "diversity_top_m": 2,
            "stagger_seconds": 0,
            "referee_enabled": True,
            "referee_interval_seconds": 1,
            "plateau_threshold": 80,
        },
        mode="relay_climb",
        goal="Minimize toy schedule latency",
        request_id="open_e2e",
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    relay_dir = Path(opened["relay_dir"])

    wave1_done = asyncio.Event()
    wave1_completed_count = 0
    observed_wave2_seeds: dict[str, str] = {}
    observed_prompts: dict[str, str] = {}
    referee_calls: list[str] = []

    def mock_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        assert isinstance(schema, dict)
        assert type_name in {"self", "research"}
        assert workspace == "inherit"
        assert isinstance(model, str) and model

        async def _run():
            nonlocal wave1_completed_count
            if role.startswith("Relay Hint "):
                # Test both valid JSON hint and malformed fallback.
                if "s1-g2" in role:
                    return "malformed hint to exercise deterministic fallback"
                return {"target": 15.0, "direction": "below", "hint": "target a structural jump"}

            if role.startswith("Relay Referee "):
                referee_calls.append(role)
                if "s1-g2" in role:
                    return {
                        "plateau_score": 92,
                        "decision": "RESET",
                        "reason": "Worker stalled in repeated micro-tuning without structural progress.",
                    }
                return {"plateau_score": 25, "decision": "CONTINUE", "reason": "Active exploration."}

            # Relay worker leg.
            leg_match = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt)
            assert leg_match, prompt
            agent_id = leg_match.group(1)
            observed_prompts[agent_id] = prompt
            work_dir = _extract_work_dir_from_prompt(prompt)
            eval_cli = _extract_eval_cmd_from_prompt(prompt)

            # Assert code-only baton: zero peer chat / board templates.
            assert "SUGGESTION" not in prompt
            assert "new_peer_failures" not in prompt
            assert not (work_dir / "sweep.py").exists()

            if agent_id == "s1-g1":
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "alpha"\n\ndef solve():\n    return 40.0\n', encoding="utf-8"
                )
                res = _run_eval_cli_cmd(eval_cli)
                assert res["score"] == 40.0
                wave1_completed_count += 1
                if wave1_completed_count >= 2:
                    wave1_done.set()
                await wave1_done.wait()
                return {"outcome": "improved", "best_score": 40.0, "evals_run": 1, "summary": "Strategy alpha -> 40.0"}

            if agent_id == "s2-g1":
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "beta"\n\ndef solve():\n    return 50.0\n', encoding="utf-8"
                )
                res = _run_eval_cli_cmd(eval_cli)
                assert res["score"] == 50.0
                wave1_completed_count += 1
                if wave1_completed_count >= 2:
                    wave1_done.set()
                await wave1_done.wait()
                return {"outcome": "improved", "best_score": 50.0, "evals_run": 1, "summary": "Strategy beta -> 50.0"}

            if agent_id == "s1-g2":
                observed_wave2_seeds[agent_id] = (work_dir / "solver.py").read_text(encoding="utf-8")
                assert "Stretch target" in prompt
                # Stall until Two-Gate referee watchdog cancels this leg cleanly.
                await asyncio.sleep(15.0)
                return {"outcome": "plateaued", "best_score": 40.0, "evals_run": 0, "summary": "unreachable"}

            if agent_id == "s2-g2":
                observed_wave2_seeds[agent_id] = (work_dir / "solver.py").read_text(encoding="utf-8")
                assert "Stretch target" in prompt
                # Improve Strategy beta to a global breakthrough (20.0).
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "beta_v2"\n\ndef solve():\n    return 20.0\n', encoding="utf-8"
                )
                res = _run_eval_cli_cmd(eval_cli)
                assert res["score"] == 20.0 and res["improved_global"] is True
                return {"outcome": "improved", "best_score": 20.0, "evals_run": 1, "summary": "Strategy beta_v2 -> 20.0"}

            if agent_id == "s1-g3":
                # Wave 3 polishing on Slot 1 must inherit global incumbent 20.0 (beta_v2)
                # and test harvest of an un-evaluated final work_dir edit (10.0)!
                seed_code = (work_dir / "solver.py").read_text(encoding="utf-8")
                assert "beta_v2" in seed_code, f"Wave 3 Slot 1 should converge to incumbent beta_v2, got: {seed_code}"
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "beta_v3_polish"\n\ndef solve():\n    return 10.0\n', encoding="utf-8"
                )
                return {"outcome": "improved", "best_score": 10.0, "evals_run": 0, "summary": "Final polish -> 10.0"}

            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "done"}

        return _run()

    logs: list[str] = []
    phases: list[str] = []
    summary = asyncio.run(
        relay_workflow.run_relay_workflow(
            opened["workflow_args"],
            agent=mock_agent,
            phase=phases.append,
            log=logs.append,
            conversation_id="conv_relay_e2e",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            referee_poll_seconds=0.05,
        )
    )

    assert summary["ok"] is True, summary
    assert summary["status"] == "completed"
    assert summary["baseline_score"] == 100.0
    assert summary["incumbent_score"] == 10.0
    assert summary["incumbent_agent_id"] == "s1-g3"
    assert summary["eval_count"] >= 4

    # 1. Verify Wave-2 Top-M structural diversity seeded Slot 1 and Slot 2 with distinct candidates!
    assert "alpha" in observed_wave2_seeds["s1-g2"]
    assert "beta" in observed_wave2_seeds["s2-g2"]

    # 2. Verify Two-Gate referee watchdog cancelled stalled s1-g2 and logged referee_events.jsonl.
    slot_map = {s["slot"]: s for s in summary["slot_results"]}
    assert slot_map[1]["referee_resets"] >= 1
    assert any("s1-g2" in r for r in referee_calls)
    ref_log = relay_dir / "host-legs" / "s1-g2" / "referee_events.jsonl"
    assert ref_log.is_file()
    ref_records = [json.loads(line) for line in ref_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(rec["should_reset"] is True and rec["plateau_score"] == 92 for rec in ref_records)

    # 3. Verify Nelson Tapering retired Slot 2 cleanly after Wave 2 (never launching s2-g3).
    assert slot_map[2]["stop_reason"] == "nelson_tapered"
    assert slot_map[2]["waves"] == 2
    assert "s2-g3" not in observed_prompts
    assert "s1-g3" in observed_prompts

    # 4. Verify EVERY ephemeral leg directory under relay/legs/ was completely wiped on exit.
    legs_dir = relay_dir / "legs"
    assert not legs_dir.exists() or list(legs_dir.iterdir()) == []
    assert (relay_dir / "host-legs" / "s2-g2" / "eval_events.jsonl").is_file()

    # 5. Verify best snapshot has final winner (10.0) while main project tree is 100% untouched.
    assert "beta_v3_polish" in (Path(summary["best_dir"]) / "solver.py").read_text(encoding="utf-8")
    assert "100.0" in (project / "solver.py").read_text(encoding="utf-8")
    assert _git(project, "rev-parse", "HEAD").stdout.strip() == head_sha

    # 6. Verify relay_final.md report and SQLite run finalized as completed.
    final_md_path = Path(summary["relay_final_path"])
    assert final_md_path.is_file()
    report_text = final_md_path.read_text(encoding="utf-8")
    assert "Gestalt-Work Relay-Climb Final Report" in report_text
    assert "Nelson Tapering" in report_text
    assert "Referee Audit" in report_text
    assert "cp " in report_text and "solver.py" in report_text

    final_st = invoke("status", run_id=run_id)
    assert final_st["ok"] and final_st["status"] == "completed"
    assert final_st["file_path"] == summary["final_delivery_path"]


def _extract_work_dir_from_prompt(prompt: str) -> Path:
    match = re.search(r"Working copy \(`work_dir`\): `([^`]+)`", prompt)
    assert match, f"Missing work_dir in prompt:\n{prompt}"
    return Path(match.group(1))


def _extract_eval_cmd_from_prompt(prompt: str) -> str:
    match = re.search(r"```bash\n\s*(.+?)\n\s*```", prompt)
    assert match, f"Missing relay-eval CLI command in prompt:\n{prompt}"
    return match.group(1).strip()


def _run_eval_cli_cmd(cmd_str: str) -> dict:
    proc = subprocess.run(
        shlex.split(cmd_str),
        capture_output=True,
        text=True,
        timeout=30,
        env=_clean_env(),
    )
    assert proc.returncode == 0, f"relay-eval failed: stdout={proc.stdout} stderr={proc.stderr}"
    return json.loads(proc.stdout)


def test_relay_isolated_pre_stagger_bootstrap_hashes_and_resume(tmp_path):
    """B1: isolated mode imports shutil, bootstraps pre-stagger from immutable base_dir,
    persists real hashes/digests, and reloads meta.json on resume without overwriting best/."""
    relay_workflow = importlib.import_module("delphi.gestalt-work.relay_workflow")
    project = tmp_path / "toy-isolated"
    io_dir = tmp_path / "inputs"
    _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, io_dir)
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"

    opened = invoke(
        "open",
        {
            "keep_files": ["solver.py"],
            "eval_cmd": eval_cmd,
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 4,
            "swarm_mode": "isolated",
            "stagger_seconds": 1,
            "referee_enabled": False,
        },
        mode="relay_climb",
        goal="Isolated islands test",
        request_id="open_isolated_b1",
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    relay_dir = Path(opened["relay_dir"])

    seen_seeds: dict[str, str] = {}
    hint_roles: list[str] = []

    def mock_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                hint_roles.append(role)
                return {"target": 30.0, "direction": "below", "hint": "push"}
            agent_id = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            work_dir = _extract_work_dir_from_prompt(prompt)
            eval_cli = _extract_eval_cmd_from_prompt(prompt)
            seen_seeds[agent_id] = (work_dir / "solver.py").read_text(encoding="utf-8")
            if agent_id == "s1-g1":
                # Promotes globally to 40.0 BEFORE slot 2 exits stagger!
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "slot1_w1"\n\ndef solve():\n    return 40.0\n', encoding="utf-8"
                )
                res = _run_eval_cli_cmd(eval_cli)
                assert res["improved_global"] is True
                return {"outcome": "improved", "best_score": 40.0, "evals_run": 1, "summary": "s1-g1"}
            if agent_id == "s2-g1":
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "slot2_w1"\n\ndef solve():\n    return 70.0\n', encoding="utf-8"
                )
                _run_eval_cli_cmd(eval_cli)
                return {"outcome": "improved", "best_score": 70.0, "evals_run": 1, "summary": "s2-g1"}
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": agent_id}

        return _run()

    summary = asyncio.run(
        relay_workflow.run_relay_workflow(
            opened["workflow_args"],
            agent=mock_agent,
            phase=lambda _p: None,
            log=lambda _m: None,
            conversation_id="conv_iso",
            step_index=1,
            stagger_slice_seconds=0.15,
            pause_poll_seconds=0.05,
        )
    )
    assert summary["ok"] is True, summary
    assert summary["status"] == "completed"
    # Slot 2 Wave 1 must have started from baseline (100.0), NOT Slot 1's mid-leg 40.0!
    assert "baseline" in seen_seeds["s2-g1"]
    assert "slot1_w1" not in seen_seeds["s2-g1"]
    # Slot 2 Wave 2 must continue from its own island (slot2_w1), NOT Slot 1's global best (slot1_w1).
    assert "slot2_w1" in seen_seeds["s2-g2"]
    assert "slot1_w1" in seen_seeds["s1-g2"]
    # B0-stagger: staggered Wave-1 baseline slot s2-g1 stays unhinted even after s1-g1 logged evals!
    assert "Relay Hint s1-g1" not in hint_roles
    assert "Relay Hint s2-g1" not in hint_roles

    meta1 = json.loads((relay_dir / "islands" / "slot-01" / "meta.json").read_text(encoding="utf-8"))
    assert meta1["score"] == 40.0
    assert len(meta1["keep_hash"]) == 16
    assert len(meta1["exact_keep_digest"]) == 64

    # Resume safety: pre-populated islands/slot-01/meta.json is reloaded verbatim without wiping best/.
    opened2 = invoke(
        "open",
        {
            "keep_files": ["solver.py"],
            "eval_cmd": eval_cmd,
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 2,
            "swarm_mode": "isolated",
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
        mode="relay_climb",
        goal="Isolated resume check",
        request_id="open_isolated_resume",
    )
    assert opened2["ok"], opened2
    r2_dir = Path(opened2["relay_dir"])
    isl1_best = r2_dir / "islands" / "slot-01" / "best"
    isl1_best.mkdir(parents=True, exist_ok=True)
    (isl1_best / "solver.py").write_text(
        'STRATEGY = "resumed_island"\n\ndef solve():\n    return 55.0\n', encoding="utf-8"
    )
    (r2_dir / "islands" / "slot-01" / "meta.json").write_text(
        json.dumps(
            {
                "seed_dir": str(isl1_best),
                "score": 55.0,
                "keep_hash": "abcd1234abcd1234",
                "exact_keep_digest": "e" * 64,
                "score_history": [100.0, 55.0],
                "stalls": 1,
            }
        ),
        encoding="utf-8",
    )
    resumed_seeds: dict[str, str] = {}

    def mock_resume_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            if role.startswith("Relay Hint "):
                return {"target": 40.0, "direction": "below", "hint": "push"}
            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            wd = _extract_work_dir_from_prompt(prompt)
            resumed_seeds[aid] = (wd / "solver.py").read_text(encoding="utf-8")
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "done"}

        return _run()

    res2 = asyncio.run(
        relay_workflow.run_relay_workflow(
            opened2["workflow_args"],
            agent=mock_resume_agent,
            phase=lambda _p: None,
            log=lambda _m: None,
            conversation_id="conv_iso_res",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res2["ok"] is True
    assert "resumed_island" in resumed_seeds["s1-g1"]
    assert "resumed_island" in (isl1_best / "solver.py").read_text(encoding="utf-8")


def test_relay_referee_diff_redaction_snapshot_cleanup_and_new_best_tags(tmp_path):
    """B2 + R3-1..R3-3 + PRUNE-3: seed_snapshot lifecycle, line-preserving redaction,
    bounded diff over verified + live edits + binary/large skip, and strict [NEW BEST] tagging."""
    referee = importlib.import_module("delphi.gestalt-work.referee")
    relay_workflow = importlib.import_module("delphi.gestalt-work.relay_workflow")

    # PRUNE-3: build_two_gate_referee_prompt adds code_diff without leg_context.
    sig = inspect.signature(referee.build_two_gate_referee_prompt)
    assert "code_diff" in sig.parameters
    assert "leg_context" not in sig.parameters

    # R3-1: line-preserving case-insensitive redaction keeping $PATH intact & strict max_chars.
    raw_diff = (
        "--- seed/solver.py\n"
        "+++ work/solver.py\n"
        "@@ -1,4 +1,4 @@\n"
        "   path = '$PATH/bin'\n"
        "-  price = '$45.50'\n"
        "+  big = '$12_000'\n"
        "+  COST_USD = 12.50\n"
        "+  REMAINING_USD = 3.0\n"
        "+  BUDGET.REACHED = True\n"
    )
    redacted = referee.sanitize_diff_text(raw_diff, max_chars=2000)
    assert "\n" in redacted
    assert "   path = '$PATH/bin'" in redacted
    assert "$45.50" not in redacted and "$12_000" not in redacted
    assert "COST_USD" not in redacted and "12.50" not in redacted
    assert "REMAINING_USD" not in redacted and "BUDGET.REACHED" not in redacted
    assert "[REDACTED_USD]" in redacted and "[REDACTED_BUDGET]" in redacted

    for cap in (0, 5, 18, 40, 100):
        trimmed = referee.sanitize_diff_text("x" * 200, max_chars=cap)
        assert len(trimmed) <= cap

    prompt_with_diff = referee.build_two_gate_referee_prompt(
        mode="relay_climb",
        goal="Minimize latency",
        elapsed_seconds=120.0,
        activity_digest="Leg s1-g1",
        eval_summary="Eval summary",
        code_diff=raw_diff,
    )
    assert "=== CODE DIFF SUMMARY ===" in prompt_with_diff
    assert "   path = '$PATH/bin'" in prompt_with_diff
    assert "$45.50" not in prompt_with_diff

    # _build_leg_code_diff: captures verified delta + live work_dir edits + mtime age, skips binary & >128KiB.
    seed_dir = tmp_path / "seed"
    best_dir = tmp_path / "best"
    work_dir = tmp_path / "work"
    for d in (seed_dir, best_dir, work_dir):
        d.mkdir()
    (seed_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
    (best_dir / "a.py").write_text("x = 2\n", encoding="utf-8")
    (work_dir / "a.py").write_text("x = 3\n", encoding="utf-8")
    (seed_dir / "bin.dat").write_bytes(b"\x00\x01\x02")
    (best_dir / "bin.dat").write_bytes(b"\x00\x01\x02")
    (work_dir / "bin.dat").write_bytes(b"\x00\x01\x03")
    (seed_dir / "huge.txt").write_text("a" * 10, encoding="utf-8")
    (best_dir / "huge.txt").write_text("a" * 10, encoding="utf-8")
    (work_dir / "huge.txt").write_text("b" * 140_000, encoding="utf-8")

    diff_text = relay_workflow._build_leg_code_diff(
        seed_dir, best_dir, work_dir, ["a.py", "bin.dat", "huge.txt"]
    )
    assert "last_edit_age_s=" in diff_text
    assert "[Verified delta: seed_snapshot -> best_candidate]" in diff_text
    assert "[Live unverified edits: best -> work_dir]" in diff_text
    assert "-x = 1" in diff_text and "+x = 2" in diff_text and "+x = 3" in diff_text
    assert "[binary/large file skipped," in diff_text

    # R3-3: baseline confirmation eval (score == starting_score even if improved=True) is NOT [NEW BEST],
    # and >12 eval legs preserve exact running-best NEW_BEST tags in the last-12 window.
    events = [
        {"score": 100.0, "improved": True, "keep_hash": "h0", "duration_ms": 10},  # baseline confirm -> NOT new best
        {"score": 80.0, "improved": True, "keep_hash": "h1", "duration_ms": 10},   # real new best (eval#2)
    ] + [
        {"score": 85.0, "improved": True, "keep_hash": f"hx{i}", "duration_ms": 10}  # worse than 80 -> no_gain
        for i in range(11)
    ] + [
        {"score": 70.0, "improved": False, "keep_hash": "h14", "duration_ms": 10},  # real new best (eval#14)
    ]
    eval_sum, act_dig = relay_workflow._format_referee_inputs(
        starting_score=100.0,
        direction="minimize",
        unit="ms",
        eval_events=events,
        elapsed_seconds=60.0,
        agent_id="s1-g1",
        slot_idx=1,
        wave=1,
    )
    assert "eval#1:100 [NEW BEST]" not in eval_sum
    assert "eval#2:80 [NEW BEST]" in eval_sum
    assert "eval#14:70 [NEW BEST]" in eval_sum
    assert "eval#13 hash=hx10 score=85 ms (no_gain, 10ms)" in act_dig
    assert "eval#14 hash=h14 score=70 ms (NEW_BEST, 10ms)" in act_dig

    # R3-2: seed_snapshot created on stage and removed in harvest finally:.
    project = tmp_path / "toy-snap-clean"
    _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, tmp_path / "io")
    opened = invoke(
        "open",
        {"keep_files": ["solver.py"], "eval_cmd": f"{shlex.quote(sys.executable)} eval.py", "direction": "minimize"},
        mode="relay_climb",
        goal="Snapshot cleanup",
        request_id="open_snap_clean",
    )
    run_id = opened["run_id"]
    assert invoke("prepare", run_id=run_id, agent_id="s1-g1")["ok"]
    assert invoke("record", run_id=run_id, agent_id="s1-g1", status="started", host_agent_id="wf:x")["ok"]
    rc_s, staged = _run_gestalt_cli(project, "relay-stage", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    assert rc_s == 0 and staged["ok"]
    snap_path = Path(staged["seed_snapshot_dir"])
    assert snap_path.is_dir() and (snap_path / "solver.py").is_file()
    assert invoke("record", run_id=run_id, agent_id="s1-g1", status="ended")["ok"]
    rc_h, harv = _run_gestalt_cli(project, "relay-harvest", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    assert rc_h == 0 and harv["ok"]
    assert not snap_path.exists()


@pytest.mark.parametrize(
    "best",
    [
        0.0,
        5e-10,
        math.nextafter(1e-9, math.inf),
        1.5e-9,
        4e-8,
        1e-7,
        1e-5,
        1e-4,
        0.08,
        100.0,
        -10.0,
        1.75e308,
        -1.75e308,
    ],
)
@pytest.mark.parametrize("direction", ["minimize", "maximize"])
@pytest.mark.parametrize("tier", ["tight", "medium", "bold"])
def test_fallback_stretch_target_and_format_score_extremes(best, direction, tier):
    """B3: overflow-safe fallback_stretch_target + tiny/extreme format_score."""
    engine = importlib.import_module("delphi.gestalt-work.relay_engine")
    target = engine.fallback_stretch_target(direction, best, tier)
    assert math.isfinite(target)
    assert engine.is_better(target, best, direction), (direction, best, tier, target)
    if direction == "minimize" and best > 1e-9:
        assert target >= 0.0, (best, tier, target)
    assert engine.format_score(best) != engine.format_score(target)
    if abs(best) >= 1e-15:
        assert engine.format_score(best) != "0"

    # Spot-check exact regression values.
    if best == 0.08 and direction == "maximize" and tier == "medium":
        assert math.isclose(target, 0.084)
    if best == 4e-8 and direction == "maximize" and tier == "medium":
        assert math.isclose(target, 4.2e-8)


def test_nelson_taper_false_retains_top_m_rotation_past_taper_after_waves():
    """B4: select_seed_for_slot(..., nelson_taper=False) keeps rotating Top-M past taper_after_waves."""
    engine = importlib.import_module("delphi.gestalt-work.relay_engine")
    top_candidates = [
        {"keep_hash": "h1", "score": 40.0, "snapshot_dir": "/tmp/c1"},
        {"keep_hash": "h2", "score": 50.0, "snapshot_dir": "/tmp/c2"},
        {"keep_hash": "h3", "score": 60.0, "snapshot_dir": "/tmp/c3"},
    ]
    s2_w5 = engine.select_seed_for_slot(
        2,
        5,
        swarm_mode="greedy",
        top_candidates=top_candidates,
        best_dir="/tmp/best",
        incumbent_score=40.0,
        incumbent_hash="h1",
        island_best=None,
        taper_after_waves=2,
        diversity_top_m=3,
        nelson_taper=False,
    )
    assert s2_w5["source"] == "diversity_pool"
    assert s2_w5["keep_hash"] == "h2"


def test_phase1a_exact_digest_gated_snapshots_readonly_base_and_legacy_db(tmp_path):
    """Phase 1A: exact_keep_digest over verify_dir, harvest evaluates indentation variants,
    worse colliding candidate never overwrites winning snapshot, pruned candidate leaves no orphan,
    relay/base/ is bottom-up read-only, and legacy RO DBs without exact_keep_digest never crash."""
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
    store_mod = importlib.import_module("delphi.gestalt-work.store")
    from kvasir_agent.services.clean_overlay import force_rmtree

    project = tmp_path / "toy-p1a"
    _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, tmp_path / "io")
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"

    opened = invoke(
        "open",
        {
            "keep_files": ["solver.py"],
            "eval_cmd": eval_cmd,
            "direction": "minimize",
            "worker_count": 2,
            "diversity_top_m": 2,
        },
        mode="relay_climb",
        goal="Phase 1A integrity",
        request_id="open_p1a",
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    base_dir = Path(opened["base_dir"])
    relay_dir = Path(opened["relay_dir"])
    assert len(opened["baseline_exact_digest"]) == 64

    # relay/base/ must be bottom-up read-only (0o444/0o555) and cleanly removable by force_rmtree.
    assert (stat.S_IMODE((base_dir / "solver.py").lstat().st_mode) & 0o222) == 0
    assert (stat.S_IMODE(base_dir.lstat().st_mode) & 0o222) == 0

    assert invoke("prepare", run_id=run_id, agent_id="s1-g1")["ok"]
    assert invoke("record", run_id=run_id, agent_id="s1-g1", status="started", host_agent_id="wf:p1a")["ok"]
    rc_s, staged = _run_gestalt_cli(project, "relay-stage", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    assert rc_s == 0 and staged["ok"]
    assert len(staged["seed_exact_digest"]) == 64
    work_dir = Path(staged["work_dir"])

    # Two Python indentation variants share identical 16-hex keep_hash but differ in score & 64-hex exact_keep_digest.
    win_code = (
        "def solve():\n"
        "    v = 20.0\n"
        "    if False:\n"
        "        v = 10.0\n"
        "        v = 90.0\n"
        "    return v\n"
    )
    lose_code = (
        "def solve():\n"
        "    v = 20.0\n"
        "    if False:\n"
        "        v = 10.0\n"
        "    v = 90.0\n"
        "    return v\n"
    )

    (work_dir / "solver.py").write_text(win_code, encoding="utf-8")
    rc_w, res_w = _run_gestalt_cli(project, "relay-eval", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    assert rc_w == 0 and res_w["ok"] and res_w["score"] == 20.0

    # Now evaluate worse colliding indentation variant (same keep_hash, score 90.0): must NOT overwrite candidates/<keep_hash>/.
    (work_dir / "solver.py").write_text(lose_code, encoding="utf-8")
    rc_l, res_l = _run_gestalt_cli(project, "relay-eval", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    assert rc_l == 0 and res_l["ok"] and res_l["score"] == 90.0
    assert res_l["keep_hash"] == res_w["keep_hash"]
    assert res_l["exact_keep_digest"] != res_w["exact_keep_digest"]
    snap_solver = (relay_dir / "candidates" / res_w["keep_hash"] / "solver.py").read_text(encoding="utf-8")
    assert snap_solver == win_code, "Worse colliding candidate must NOT overwrite winning snapshot!"

    # Test harvest does NOT silently skip an unverified Python indentation edit sharing keep_hash.
    assert invoke("record", run_id=run_id, agent_id="s1-g1", status="ended")["ok"]
    rc_h1, _ = _run_gestalt_cli(project, "relay-harvest", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g1")
    assert rc_h1 == 0

    # Stage s2-g1 from a seed containing `lose_code` (90.0), then edit to `win_code` (20.0) with same keep_hash,
    # and verify harvest DOES evaluate it (not silently skipped as unmodified seed!).
    lose_seed = tmp_path / "lose_seed"
    lose_seed.mkdir()
    (lose_seed / "solver.py").write_text(lose_code, encoding="utf-8")
    assert invoke("prepare", run_id=run_id, agent_id="s2-g1")["ok"]
    assert invoke("record", run_id=run_id, agent_id="s2-g1", status="started", host_agent_id="wf:p1a2")["ok"]
    rc_s2, staged2 = _run_gestalt_cli(
        project, "relay-stage", "--project", str(project), "--run-id", run_id, "--agent-id", "s2-g1", "--seed-dir", str(lose_seed)
    )
    assert rc_s2 == 0 and staged2["ok"]
    (Path(staged2["work_dir"]) / "solver.py").write_text(win_code, encoding="utf-8")
    assert invoke("record", run_id=run_id, agent_id="s2-g1", status="ended")["ok"]
    rc_h2, harv2 = _run_gestalt_cli(
        project, "relay-harvest", "--project", str(project), "--run-id", run_id, "--agent-id", "s2-g1"
    )
    assert rc_h2 == 0 and harv2["ok"]
    assert harv2["leg_eval_count"] == 1
    assert harv2["leg_best_score"] == 20.0
    assert harv2["non_baseline_eval_count"] == 1

    # R3-4 immediately-pruned candidate does NOT leave an orphaned directory on disk.
    assert invoke("prepare", run_id=run_id, agent_id="s1-g2")["ok"]
    assert invoke("record", run_id=run_id, agent_id="s1-g2", status="started", host_agent_id="wf:p1a3")["ok"]
    rc_s3, staged3 = _run_gestalt_cli(project, "relay-stage", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g2")
    assert rc_s3 == 0
    w3 = Path(staged3["work_dir"])
    for idx in range(13):
        (w3 / "solver.py").write_text(f"TAG = 'c{idx}'\ndef solve():\n    return {25.0 + idx}\n", encoding="utf-8")
        rc_c, _ = _run_gestalt_cli(project, "relay-eval", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g2")
        assert rc_c == 0
    # Now submit a very bad candidate (999.0) which exceeds keep_limit=12 and is immediately pruned.
    (w3 / "solver.py").write_text("TAG = 'pruned_immediately'\ndef solve():\n    return 999.0\n", encoding="utf-8")
    rc_bad, res_bad = _run_gestalt_cli(project, "relay-eval", "--project", str(project), "--run-id", run_id, "--agent-id", "s1-g2")
    assert rc_bad == 0 and res_bad["ok"]
    assert not (relay_dir / "candidates" / res_bad["keep_hash"]).exists()

    # Legacy pre-Phase-1 SQLite DB (without exact_keep_digest column) works cleanly read-only.
    legacy_proj = tmp_path / "legacy-proj"
    _create_toy_opt_repo(legacy_proj, baseline_cost=100.0)
    legacy_store = store_mod.GestaltStore(str(legacy_proj))
    legacy_store.root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(legacy_store.db_path)
    conn.executescript(
        """
        create table relay_evals (
            eval_id text primary key, run_id text not null, agent_id text not null,
            slot_idx integer not null, wave integer not null, score real not null,
            keep_hash text not null, improved_leg integer not null,
            improved_global integer not null, duration_ms integer not null,
            candidate_dir text, created_ns integer not null
        );
        insert into relay_evals values ('e1','r1','s1-g1',1,1,42.0,'1234567890abcdef',1,1,10,NULL,1);
        """
    )
    conn.commit()
    conn.close()
    best_l, cnt_l, imp_l, legacy_h, exact_d, nb_l = relay_eval._query_leg_eval_stats(
        legacy_store, "r1", "s1-g1", "minimize", seed_hash="seedhash"
    )
    assert best_l == 42.0 and cnt_l == 1 and imp_l is True
    assert legacy_h == {"1234567890abcdef"} and exact_d == set() and nb_l == 1

    # Verify force_rmtree cleans read-only relay/base/ cleanly.
    force_rmtree(base_dir)
    assert not base_dir.exists()


def test_selective_mode_parity_combine_gate_charters_and_e2e(tmp_path):
    """Phase 2+3 Track B: api/store 18-key & enum parity, worker_count>=2 check, R3-5 island seed,
    read-only migrant_ref/, strict beat-both-parents combine gate, R3-6 seen_digests retry,
    zero Relay Hint calls, [COMBINE_LEG] referee digest, resume charter reload & None fallback."""
    api = importlib.import_module("delphi.gestalt-work.api")
    store_mod = importlib.import_module("delphi.gestalt-work.store")
    engine = importlib.import_module("delphi.gestalt-work.relay_engine")
    relay_workflow = importlib.import_module("delphi.gestalt-work.relay_workflow")

    project = tmp_path / "toy-selective"
    _create_toy_opt_repo(project, baseline_cost=100.0)
    invoke = _make_caller(project, tmp_path / "io")
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"

    # 1. Exact 18-key parity between api._resolve_relay_config and store._normalize_relay_config.
    sample_payload = {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "minimize", "worker_count": 2, "swarm_mode": "selective"}
    api_cfg = api._resolve_relay_config(str(project), sample_payload)
    store_cfg = store_mod.GestaltStore(str(project))._normalize_relay_config(2, sample_payload)
    assert set(api_cfg.keys()) == set(store_cfg.keys())
    assert len(api_cfg) == 18

    # Both api and store fail-closed reject selective with worker_count == 1.
    bad_sel = invoke(
        "open",
        {"keep_files": ["solver.py"], "eval_cmd": eval_cmd, "direction": "minimize", "worker_count": 1, "swarm_mode": "selective"},
        mode="relay_climb",
        goal="Reject single-slot selective",
        request_id="bad_sel_1",
    )
    assert not bad_sel["ok"]
    with pytest.raises(ValueError, match="worker_count >= 2"):
        store_mod.GestaltStore(str(project))._normalize_relay_config(1, {**sample_payload, "worker_count": 1})

    # 2. R3-5: select_seed_for_slot in selective returns island_best, NEVER global_incumbent.
    sel_seed = engine.select_seed_for_slot(
        2,
        3,
        swarm_mode="selective",
        top_candidates=[{"keep_hash": "g1", "score": 10.0, "snapshot_dir": "/tmp/g1"}],
        best_dir="/tmp/global_best",
        incumbent_score=10.0,
        incumbent_hash="g1",
        island_best={"seed_dir": "/tmp/isl2", "score": 80.0, "keep_hash": "h2", "exact_keep_digest": "d2"},
        taper_after_waves=1,
        diversity_top_m=2,
    )
    assert sel_seed["source"] == "island_best" and sel_seed["seed_dir"] == "/tmp/isl2"

    # 3. E2E selective workflow:
    # Wave 1: Slot 1 -> 60.0 (strong peer), Slot 2 -> 80.0 (local island).
    # Wave 2 (Slot 2 combines peer 60.0 + local 80.0):
    #   - Referee fires and observes [COMBINE_LEG], triggers RESET with 0 non-baseline evals ->
    #     R3-6: peer digest NOT committed to seen_digests! Local island stays 80.0!
    # Wave 3 (Slot 2 retries same peer 60.0):
    #   - Evaluates degraded hybrid 65.0 (worse than peer 60.0, better than local 80.0) ->
    #     FC-31: REJECTED! Local island stays 80.0, stalls increments, seen_digests commits peer 60.0!
    # Wave 2 (Slot 1 advances its own island to 55.0 -> new peer digest!).
    # Wave 4 (Slot 2 combines new peer 55.0 + local 80.0):
    #   - Evaluates true hybrid 50.0 (< 55.0, distinct digest) -> ACCEPTED! Island updates to 50.0!
    opened = invoke(
        "open",
        {
            "keep_files": ["solver.py"],
            "eval_cmd": eval_cmd,
            "direction": "minimize",
            "unit": "ms",
            "worker_count": 2,
            "max_total_workers": 7,
            "swarm_mode": "selective",
            "stagger_seconds": 0,
            "referee_enabled": True,
            "referee_interval_seconds": 1,
            "plateau_threshold": 80,
        },
        mode="relay_climb",
        goal="Selective combine E2E",
        request_id="open_sel_e2e",
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    relay_dir = Path(opened["relay_dir"])

    w1_done = asyncio.Event()
    w1_count = 0
    s1_w2_done = asyncio.Event()
    hint_calls = 0
    charter_calls = 0
    combine_referee_prompts: list[str] = []
    observed_migrant_ro: list[bool] = []

    def mock_sel_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            nonlocal w1_count, hint_calls, charter_calls
            if role == "Relay Slot Charters":
                charter_calls += 1
                return {"charters": ["Track A: constructive graph heuristic.", "Track B: local-search metaheuristic."]}
            if role.startswith("Relay Hint "):
                hint_calls += 1
                return {"target": 10.0, "direction": "below", "hint": "should never fire"}
            if role.startswith("Relay Referee "):
                if "[COMBINE_LEG]" in prompt:
                    combine_referee_prompts.append(prompt)
                if "s2-g2" in role:
                    return {"plateau_score": 90, "decision": "RESET", "reason": "Reset combine leg before edits."}
                return {"plateau_score": 10, "decision": "CONTINUE", "reason": "Keep going."}

            aid = re.search(r"Relay-Climb Leg: `([^`]+)`", prompt).group(1)
            wd = _extract_work_dir_from_prompt(prompt)
            eval_cli = _extract_eval_cmd_from_prompt(prompt)
            assert "Assigned Slot Charter" in prompt

            m_ref = re.search(r"mounted read-only at `([^`]+)`", prompt)
            if m_ref:
                ref_dir = Path(m_ref.group(1))
                assert ref_dir.is_dir() and (ref_dir / "solver.py").is_file()
                ro_dir = (stat.S_IMODE(ref_dir.lstat().st_mode) & 0o222) == 0
                ro_file = (stat.S_IMODE((ref_dir / "solver.py").lstat().st_mode) & 0o222) == 0
                observed_migrant_ro.append(ro_dir and ro_file)

            if aid == "s1-g1":
                (wd / "solver.py").write_text('TAG="s1_60"\ndef solve():\n    return 60.0\n', encoding="utf-8")
                _run_eval_cli_cmd(eval_cli)
                w1_count += 1
                if w1_count >= 2:
                    w1_done.set()
                await w1_done.wait()
                return {"outcome": "improved", "best_score": 60.0, "evals_run": 1, "summary": "s1 60"}

            if aid == "s2-g1":
                (wd / "solver.py").write_text('TAG="s2_80"\ndef solve():\n    return 80.0\n', encoding="utf-8")
                _run_eval_cli_cmd(eval_cli)
                w1_count += 1
                if w1_count >= 2:
                    w1_done.set()
                await w1_done.wait()
                return {"outcome": "improved", "best_score": 80.0, "evals_run": 1, "summary": "s2 80"}

            if aid == "s2-g2":
                # Combine leg seeded from peer 60.0 with migrant_ref=80.0; confirm seed only (0 non-baseline evals)
                # and wait for referee plateau_reset -> R3-6 must NOT commit seen_digests!
                assert "Dual-Code Reference Baton" in prompt
                assert "s1_60" in (wd / "solver.py").read_text(encoding="utf-8")
                _run_eval_cli_cmd(eval_cli)
                await asyncio.sleep(15.0)
                return {"outcome": "plateaued", "best_score": 60.0, "evals_run": 1, "summary": "unreachable"}

            if aid == "s1-g2":
                # Wait briefly so s2-g2 & s2-g3 observe s1_60 first, then advance s1 to 55.0.
                await asyncio.sleep(1.5)
                (wd / "solver.py").write_text('TAG="s1_55"\ndef solve():\n    return 55.0\n', encoding="utf-8")
                _run_eval_cli_cmd(eval_cli)
                s1_w2_done.set()
                return {"outcome": "improved", "best_score": 55.0, "evals_run": 1, "summary": "s1 55"}

            if aid == "s2-g3":
                # Retry of peer 60.0 (proving R3-6 did not mark it seen on plateau_reset with 0 non-baseline evals!).
                # Produce degraded hybrid 65.0 (worse than peer 60.0, better than local 80.0) -> FC-31 MUST REJECT!
                assert "Dual-Code Reference Baton" in prompt
                (wd / "solver.py").write_text('TAG="degraded_65"\ndef solve():\n    return 65.0\n', encoding="utf-8")
                _run_eval_cli_cmd(eval_cli)
                await s1_w2_done.wait()
                return {"outcome": "completed", "best_score": 65.0, "evals_run": 1, "summary": "degraded 65"}

            if aid == "s2-g4":
                # Now combines s1's new 55.0 peer with preserved local 80.0 -> true hybrid 50.0 -> ACCEPTED!
                assert "Dual-Code Reference Baton" in prompt
                assert "s1_55" in (wd / "solver.py").read_text(encoding="utf-8")
                assert "80" in prompt
                (wd / "solver.py").write_text('TAG="hybrid_50"\ndef solve():\n    return 50.0\n', encoding="utf-8")
                _run_eval_cli_cmd(eval_cli)
                return {"outcome": "improved", "best_score": 50.0, "evals_run": 1, "summary": "hybrid 50"}

            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": aid}

        return _run()

    summary = asyncio.run(
        relay_workflow.run_relay_workflow(
            opened["workflow_args"],
            agent=mock_sel_agent,
            phase=lambda _p: None,
            log=lambda _m: None,
            conversation_id="conv_sel",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
            referee_poll_seconds=0.05,
        )
    )
    assert summary["ok"] is True, summary
    assert charter_calls == 1
    assert hint_calls == 0, "Relay Hint must make 0 calls in selective mode"
    assert combine_referee_prompts, "Combine leg referee must receive [COMBINE_LEG] banner"
    assert observed_migrant_ro and all(observed_migrant_ro), "migrant_ref/ must be bottom-up read-only"
    assert not (relay_dir / "legs").exists() or list((relay_dir / "legs").iterdir()) == []

    meta2 = json.loads((relay_dir / "islands" / "slot-02" / "meta.json").read_text(encoding="utf-8"))
    assert meta2["score"] == 50.0
    assert Path(meta2["snapshot_dir"]).is_dir()
    assert len(meta2["seen_digests"]) >= 2
    report_md = Path(summary["relay_final_path"]).read_text(encoding="utf-8")
    assert "Selective Mode Telemetry (Experimental)" in report_md
    assert "Track A: constructive graph heuristic." in report_md

    # 4. Charter fallback (None on parse failure + C++/binary keep_files) & resume charter reload (0 extra calls).
    cpp_proj = tmp_path / "cpp-fallback"
    cpp_proj.mkdir()
    _git(cpp_proj, "init")
    (cpp_proj / "main.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    (cpp_proj / "blob.bin").write_bytes(b"\x00\x01binary_data")
    (cpp_proj / "eval.py").write_text("print('kvasir_score=10.0')\n", encoding="utf-8")
    _git(cpp_proj, "add", "main.cpp", "blob.bin", "eval.py")
    _git(cpp_proj, "commit", "-m", "cpp init")
    inv_cpp = _make_caller(cpp_proj, tmp_path / "io_cpp")
    op_cpp = inv_cpp(
        "open",
        {
            "keep_files": ["main.cpp", "blob.bin"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 2,
            "swarm_mode": "selective",
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
        mode="relay_climb",
        goal="C++ charter fallback",
        request_id="open_cpp_fb",
    )
    assert op_cpp["ok"], op_cpp
    fb_charter_calls = 0

    def mock_bad_charter_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            nonlocal fb_charter_calls
            if role == "Relay Slot Charters":
                fb_charter_calls += 1
                assert "[binary file skipped," in prompt
                return {"charters": ["only one charter -> invalid"]}
            assert "Dual-Code Reference Baton" not in prompt
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "ok"}

        return _run()

    fb_sum = asyncio.run(
        relay_workflow.run_relay_workflow(
            op_cpp["workflow_args"],
            agent=mock_bad_charter_agent,
            phase=lambda _p: None,
            log=lambda _m: None,
            conversation_id="conv_fb",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert fb_sum["ok"] is True and fb_charter_calls == 1
    saved_ch = json.loads((Path(op_cpp["relay_dir"]) / "slot_charters.json").read_text(encoding="utf-8"))
    assert saved_ch == {"charters": None, "charter_fallback": "isolated_no_migration"}

    # Pre-existing slot_charters.json reloads verbatim with 0 LLM calls.
    op_res = inv_cpp(
        "open",
        {
            "keep_files": ["main.cpp"],
            "eval_cmd": f"{shlex.quote(sys.executable)} eval.py",
            "direction": "minimize",
            "worker_count": 2,
            "max_total_workers": 2,
            "swarm_mode": "selective",
            "stagger_seconds": 0,
            "referee_enabled": False,
        },
        mode="relay_climb",
        goal="Charter resume reload",
        request_id="open_ch_resume",
    )
    assert op_res["ok"]
    (Path(op_res["relay_dir"]) / "slot_charters.json").write_text(
        json.dumps({"charters": ["Persisted A", "Persisted B"], "charter_fallback": None}),
        encoding="utf-8",
    )
    reload_charter_calls = 0
    seen_persisted: list[str] = []

    def mock_reload_agent(*, prompt: str, schema: dict, role: str, type_name: str, workspace: str, model: str):
        async def _run():
            nonlocal reload_charter_calls
            if role == "Relay Slot Charters":
                reload_charter_calls += 1
                raise AssertionError("Must not re-invoke charter LLM on resume!")
            seen_persisted.append(prompt)
            return {"outcome": "completed", "best_score": None, "evals_run": 0, "summary": "ok"}

        return _run()

    res_reload = asyncio.run(
        relay_workflow.run_relay_workflow(
            op_res["workflow_args"],
            agent=mock_reload_agent,
            phase=lambda _p: None,
            log=lambda _m: None,
            conversation_id="conv_reload",
            step_index=1,
            stagger_slice_seconds=0.01,
            pause_poll_seconds=0.05,
        )
    )
    assert res_reload["ok"] is True
    assert reload_charter_calls == 0
    assert any("Persisted A" in p for p in seen_persisted)
    assert any("Persisted B" in p for p in seen_persisted)
