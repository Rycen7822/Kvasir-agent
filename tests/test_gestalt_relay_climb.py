"""Behavioral contract tests for Gestalt-Work mode='relay_climb'."""
from __future__ import annotations

import asyncio
import importlib
import json
import math
import os
from pathlib import Path
import re
import shlex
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

    def _extract_work_dir(prompt: str) -> Path:
        match = re.search(r"Working copy \(`work_dir`\): `([^`]+)`", prompt)
        assert match, f"Missing work_dir in prompt:\n{prompt}"
        return Path(match.group(1))

    def _extract_eval_cmd(prompt: str) -> str:
        match = re.search(r"```bash\n\s*(.+?)\n\s*```", prompt)
        assert match, f"Missing relay-eval CLI command in prompt:\n{prompt}"
        return match.group(1).strip()

    def _run_eval_cli(cmd_str: str) -> dict:
        proc = subprocess.run(
            shlex.split(cmd_str),
            capture_output=True,
            text=True,
            timeout=30,
            env=_clean_env(),
        )
        assert proc.returncode == 0, f"relay-eval failed: stdout={proc.stdout} stderr={proc.stderr}"
        return json.loads(proc.stdout)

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
            work_dir = _extract_work_dir(prompt)
            eval_cli = _extract_eval_cmd(prompt)

            # Assert code-only baton: zero peer chat / board templates.
            assert "SUGGESTION" not in prompt
            assert "new_peer_failures" not in prompt
            assert not (work_dir / "sweep.py").exists()

            if agent_id == "s1-g1":
                (work_dir / "solver.py").write_text(
                    'STRATEGY = "alpha"\n\ndef solve():\n    return 40.0\n', encoding="utf-8"
                )
                res = _run_eval_cli(eval_cli)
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
                res = _run_eval_cli(eval_cli)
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
                res = _run_eval_cli(eval_cli)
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
