"""End-to-end deterministic tests for AGY research-cycle workflow and shared stdlib workflow base."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from kvasir_agent.api import call_tool

ROOT = Path(__file__).resolve().parents[1]
MCP_SCRIPT = ROOT / "antigravity" / "plugin" / "bin" / "kvasir_mcp.py"
CYCLE_WORKFLOW_PY = ROOT / "antigravity" / "plugin" / "bin" / "cycle_workflow.py"
CYCLE_WORKFLOW_WF = ROOT / "antigravity" / "plugin" / "bin" / "cycle_workflow.wf"
WORKFLOW_BASE_PY = ROOT / "delphi" / "_workflow_base.py"
WORKFLOW_COMMON_PY = ROOT / "delphi" / "gestalt-work" / "_workflow_common.py"


def _load_module(path: Path, key: str) -> Any:
    spec = importlib.util.spec_from_file_location(key, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _init_project(project: Path) -> None:
    project.mkdir(parents=True, exist_ok=True)
    init = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ka_admin.py"), "init", "--project", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert init.returncode == 0, init.stdout + init.stderr


def _init_git(project: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for git_args in (
        ["init", "-q"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
        ["add", *files.keys()],
        ["commit", "-q", "-m", "baseline"],
    ):
        proc = subprocess.run(["git", *git_args], cwd=project, env=env, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr


def _mcp_call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    env = {**os.environ, "KVASIR_SOURCE_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run(
        [sys.executable, str(MCP_SCRIPT), "--smoke", "call", tool_name, json.dumps(arguments, ensure_ascii=False)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.stdout.strip(), f"Empty stdout; stderr={proc.stderr}"
    return json.loads(proc.stdout)


def _setup_managed_run_specs(project: Path, *, sleep_seconds: float = 0.1) -> str:
    (project / "dataset.txt").write_text("sample\n", encoding="utf-8")
    (project / "train.py").write_text(
        f"import json, os, pathlib, time\n"
        f"time.sleep({sleep_seconds!r})\n"
        f"out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        f"out.write_text(json.dumps({{'score': 0.85}}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    env_doc = {
        "schema_version": 1,
        "env_id": "env_test",
        "baseline": {"repo_path": "."},
        "protected_files": [{"path": "train.py"}],
        "datasets": [{"path": "dataset.txt"}],
        "primary_metric": {
            "name": "score",
            "direction": "maximize",
            "parser": "json_path",
            "path": "score",
        },
    }
    (project / "env.json").write_text(json.dumps(env_doc, indent=2), encoding="utf-8")
    run_spec = {
        "schema_version": 1,
        "purpose": "baseline",
        "command": [sys.executable, "train.py"],
        "cwd": ".",
        "environment_path": "env.json",
        "method_id": "baseline_m1",
        "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
        "metrics_path": "metrics.json",
        "outputs": ["metrics.json"],
    }
    spec_path = project / "run_spec.json"
    spec_path.write_text(json.dumps(run_spec, indent=2), encoding="utf-8")
    return "run_spec.json"


def test_workflow_base_module_reexports_and_stdlib_only():
    stdlib = sys.stdlib_module_names
    for target in (WORKFLOW_BASE_PY, WORKFLOW_COMMON_PY, CYCLE_WORKFLOW_PY):
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib, f"Non-stdlib import {alias.name!r} in {target}"
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0 and node.module is not None, f"Relative import in {target}"
                top = node.module.split(".")[0]
                assert top in stdlib, f"Non-stdlib import {node.module!r} in {target}"

    common = _load_module(WORKFLOW_COMMON_PY, "_test_workflow_common")
    base = sys.modules["_delphi_workflow_base"]
    for symbol in (
        "load_sibling_module",
        "atomic_write_text",
        "read_jsonl",
        "append_jsonl",
        "load_index_json",
        "parse_json_stdout",
        "resolve_python_bin",
        "await_agent_handle",
        "SubprocessJsonBridge",
    ):
        assert getattr(common, symbol) is getattr(base, symbol), f"Re-export mismatch for {symbol}"
    assert issubclass(common.BaseCliBridge, base.BaseCliBridge)
    assert issubclass(base.BaseCliBridge, base.SubprocessJsonBridge)

    wf_source = CYCLE_WORKFLOW_WF.read_text(encoding="utf-8")
    compile(wf_source, str(CYCLE_WORKFLOW_WF), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    assert "print(json.dumps(_result" in wf_source


def test_cycle_store_workflow_launch_stage_clean_reset_and_workflow_managed(tmp_path):
    project = tmp_path / "cycle-store-proj"
    _init_project(project)
    _init_git(project, {"src/model.py": "VAL = 1\n"})
    (project / "sweep_dirty.py").write_text("grid = [1, 2]\n", encoding="utf-8")

    started = _mcp_call(
        "ka_research_cycle",
        {"project": str(project), "action": "start", "goal": "Improve model", "rounds": 3},
    )
    assert started["ok"] is True, started
    cid = started["cycle_id"]
    assert started["workflow_script_path"] == str(CYCLE_WORKFLOW_WF)
    assert Path(started["workflow_script_path"]).is_file()
    assert started["workflow_args"] == {
        "kvasir_root": str(ROOT),
        "project": str(project.resolve()),
        "cycle_id": cid,
    }
    assert started["workflow_managed"] is False

    set_on = _mcp_call(
        "ka_research_cycle",
        {"project": str(project), "action": "set_workflow_managed", "cycle_id": cid, "workflow_managed": True},
    )
    assert set_on["ok"] is True and set_on["workflow_managed"] is True
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    assert json.loads(state_path.read_text(encoding="utf-8"))["workflow_managed"] is True

    paused = _mcp_call("ka_research_cycle", {"project": str(project), "action": "pause", "cycle_id": cid})
    assert paused["ok"] is True and paused["status"] == "paused"
    resumed = _mcp_call("ka_research_cycle", {"project": str(project), "action": "resume", "cycle_id": cid})
    assert resumed["ok"] is True and resumed["status"] == "active"
    assert resumed["workflow_script_path"] == str(CYCLE_WORKFLOW_WF)
    assert resumed["workflow_args"]["cycle_id"] == cid

    prep = _mcp_call("ka_research_cycle", {"project": str(project), "action": "prepare_round", "cycle_id": cid})
    assert prep["ok"] is True and prep["round"] == 1
    assert "clean_work_dir" not in prep

    staged = _mcp_call(
        "ka_research_cycle",
        {
            "project": str(project),
            "action": "stage_clean_reset",
            "cycle_id": cid,
            "stretch_target": "val_loss < 2.50",
        },
    )
    assert staged["ok"] is True, staged
    assert staged["clean_reset"] is True
    assert staged["stretch_target"] == "val_loss < 2.50"
    clean_work = Path(staged["clean_work_dir"])
    assert clean_work.is_dir()
    assert (clean_work / "src" / "model.py").is_file()
    assert not (clean_work / "sweep_dirty.py").exists()
    assert not (clean_work / ".git").exists()
    brief = Path(staged["clean_brief_path"]).read_text(encoding="utf-8")
    assert "val_loss < 2.50" in brief

    finished = _mcp_call(
        "ka_research_cycle",
        {"project": str(project), "action": "finish", "cycle_id": cid, "summary": "Completed test check."},
    )
    assert finished["ok"] is True, finished
    assert finished["workflow_managed"] is False
    cmv = finished["claim_map_verification"]
    assert cmv["checked"] is True
    assert isinstance(cmv["ok"], bool) and isinstance(cmv["issues"], list)

    uninit_dir = tmp_path / "uninit-check"
    uninit_dir.mkdir()
    cycle_store = _load_module(ROOT / "antigravity" / "plugin" / "bin" / "cycle_store.py", "_test_cycle_store_mod")
    fallback_cmv = cycle_store._verify_claim_map(str(uninit_dir), uninit_dir / "claim-map.json")
    assert fallback_cmv["checked"] is False
    assert fallback_cmv["ok"] is False
    assert fallback_cmv["issues"] == []


def test_cycle_workflow_multi_round_evidence_clean_reset_autoscan_and_finish(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_mod")
    project = tmp_path / "wf-multi-proj"
    _init_project(project)
    _init_git(
        project,
        {
            "src/model.py": (
                "LINE_ONE = 'header'\n"
                "SECRET_LINE_TWO = 'evidence-slice-sentinel'\n"
                "SECRET_LINE_THREE = 'included-line'\n"
                "LINE_FOUR = 'separator'\n"
                "LINE_FIVE = 'excluded-outside-slice'\n"
            ),
        },
    )
    (project / "sweep_dirty.py").write_text("SWEEP_MARKER = True\n", encoding="utf-8")
    run_spec_rel = _setup_managed_run_specs(project, sleep_seconds=0.15)

    started = _mcp_call(
        "ka_research_cycle",
        {"project": str(project), "action": "start", "goal": "Reach score > 0.90", "rounds": 4, "launches": 6},
    )
    assert started["ok"] is True, started
    cid = started["cycle_id"]
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"

    observed: dict[str, Any] = {
        "models": [],
        "actor_prompts": {},
        "exec_prompts": {},
        "managed_during_r1_actor": None,
        "launched_run_id": None,
        "r2_clean_work_ok": False,
        "r3_neg_recalled": False,
    }
    phases: list[str] = []
    logs: list[str] = []

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        assert isinstance(schema, dict)
        assert workspace == "inherit"
        observed["models"].append((role, type_name, model))

        async def _run():
            if role == "R1 Critic":
                return {
                    "assessment_markdown": (
                        "## Assessment\nInspect model sentinel before baseline run.\n\n"
                        "## Selected Evidence\n"
                        "- `src/model.py:2-3` — key lines\n"
                    ),
                }

            if role == "R1 Actor":
                observed["actor_prompts"][1] = prompt
                observed["managed_during_r1_actor"] = json.loads(state_path.read_text(encoding="utf-8"))[
                    "workflow_managed"
                ]
                return {
                    "action": "execute",
                    "direction": "dir-baseline",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Launch baseline managed experiment and inspect score.",
                    "summary": "Run baseline probe.",
                }

            if role == "R1 Executor":
                observed["exec_prompts"][1] = prompt
                run_res = call_tool(
                    "ka_experiment",
                    {
                        "project": str(project),
                        "action": "run",
                        "spec_path": run_spec_rel,
                        "idempotency_key": f"{cid}-r0001-exp1",
                    },
                )
                assert run_res["ok"] is True, run_res
                observed["launched_run_id"] = run_res["run_id"]
                return {
                    "summary": "ROUND1_FALLBACK_SUMMARY: launched managed baseline.",
                    "body": "# Fallback Artifact\nROUND1_HANDOVER_NARRATIVE: baseline score=0.85.",
                    "outcome": "established",
                    "metric": "score=0.85",
                    "incumbent": {
                        "summary": "Baseline M1",
                        "metric": "score=0.85",
                        "run_id": run_res["run_id"],
                        "candidate_path": "src/model.py",
                    },
                }

            if role == "R2 Critic":
                return {
                    "assessment_markdown": "## Assessment\nDir-baseline plateaued; try clean reset.\n",
                    "selected_evidence": ["src/model.py:1-2"],
                }

            if role == "R2 Actor":
                observed["actor_prompts"][2] = prompt
                return {
                    "action": "execute",
                    "direction": "dir-structural",
                    "intent": "explore_new",
                    "decision": "pivot",
                    "scope_status": "original",
                    "clean_reset": True,
                    "stretch_target": "score > 0.90",
                    "work_order": "Build structural alternative from clean incumbent copy.",
                    "summary": "Pivot with clean reset.",
                    "negative_result": {
                        "record_id": "neg_dir_baseline",
                        "title": "Baseline tuning plateau",
                        "observation": "Score plateaued at 0.85.",
                        "scope": "Main benchmark",
                        "explanation": "Fixed feature representation bottleneck.",
                        "direction_id": "dir-baseline",
                        "comparator": "Baseline M1",
                        "falsified_prediction": "Local tuning exceeds 0.90",
                    },
                }

            if role == "R2 Executor":
                observed["exec_prompts"][2] = prompt
                clean_work = (
                    project / "Kvasir-agent" / "research" / "cycles" / cid / "rounds" / "0002" / "clean-work"
                )
                observed["r2_clean_work_ok"] = (
                    clean_work.is_dir()
                    and (clean_work / "src" / "model.py").is_file()
                    and not (clean_work / "sweep_dirty.py").exists()
                    and not (clean_work / ".git").exists()
                )
                art_path = (
                    project / "Kvasir-agent" / "research" / "cycles" / cid / "rounds" / "0002" / "artifact.md"
                )
                art_path.write_text("# Round 2 Clean Reset Artifact\nEvaluated clean structural variant.\n", encoding="utf-8")
                return {
                    "summary": "Evaluated structural variant inside clean workspace.",
                    "outcome": "inconclusive",
                    "metric": "score=0.86",
                }

            if role == "R3 Critic":
                observed["r3_neg_recalled"] = "neg_dir_baseline" in prompt
                return {"assessment_markdown": "## Assessment\nSufficient evidence to conclude honestly.\n"}

            if role == "R3 Actor":
                observed["actor_prompts"][3] = prompt
                return {
                    "action": "finish",
                    "summary": "Multi-round workflow complete with validated baseline incumbent.",
                }

            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    result = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {
                **started["workflow_args"],
                "python": sys.executable,
                "model_overrides": {"critic": "flash", "actor": "pro", "executor": "inherit"},
                "run_poll_seconds": 0.05,
            },
            agent=mock_agent,
            phase=phases.append,
            log=logs.append,
            conversation_id="conv-cycle-e2e",
            step_index=7,
        )
    )

    assert result["ok"] is True, result
    assert result["status"] == "completed"
    assert result["exit_reason"] == "finished"
    assert result["rounds_executed"] == 2
    assert result["model_overrides"] == {"critic": "flash", "actor": "pro", "executor": "inherit"}
    assert observed["managed_during_r1_actor"] is True
    assert json.loads(state_path.read_text(encoding="utf-8"))["workflow_managed"] is False

    for role, _, used_model in observed["models"]:
        if "Critic" in role:
            assert used_model == "flash"
        elif "Actor" in role:
            assert used_model == "pro"
        elif "Executor" in role:
            assert used_model == "inherit"

    r1_actor_prompt = observed["actor_prompts"][1]
    assert "SECRET_LINE_TWO = 'evidence-slice-sentinel'" in r1_actor_prompt
    assert "SECRET_LINE_THREE = 'included-line'" in r1_actor_prompt
    assert "LINE_FIVE = 'excluded-outside-slice'" not in r1_actor_prompt

    r1_artifact = (
        project / "Kvasir-agent" / "research" / "cycles" / cid / "rounds" / "0001" / "artifact.md"
    ).read_text(encoding="utf-8")
    assert "# Fallback Artifact" in r1_artifact

    r2_exec_prompt = observed["exec_prompts"][2]
    assert observed["r2_clean_work_ok"] is True
    assert "Clean-Artifact Structural Reset" in r2_exec_prompt
    assert "score > 0.90" in r2_exec_prompt
    assert "ROUND1_HANDOVER_NARRATIVE" not in r2_exec_prompt
    assert "ROUND1_FALLBACK_SUMMARY" not in r2_exec_prompt

    final_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert final_state["launches"] == 1
    assert any(
        req.get("key") == f"{cid}-r0001-exp1" and req.get("runId") == observed["launched_run_id"]
        for req in final_state["requests"]
    )
    ledger_text = Path(result["ledger_path"]).read_text(encoding="utf-8")
    assert "[clean_reset]" in ledger_text and "target=score > 0.90" in ledger_text

    assert len(result["registered_negative_results"]) == 1
    assert result["registered_negative_results"][0]["ok"] is True
    assert observed["r3_neg_recalled"] is True

    assert Path(result["report_path"]).is_file()
    assert Path(result["claim_map_path"]).is_file()
    assert result["claim_map_verification"]["checked"] is True
    assert isinstance(result["claim_map_verification"]["issues"], list)
    assert "round-0001-critic" in phases and "round-0002-executor" in phases


def test_cycle_workflow_pause_exit_and_clean_claim_map_verification(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_mod2")

    project_clean = tmp_path / "wf-clean-claim-map"
    _init_project(project_clean)
    spec_rel = _setup_managed_run_specs(project_clean, sleep_seconds=0.05)
    started_clean = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_clean), "action": "start", "goal": "Verify backed claim map", "rounds": 3},
    )
    cid_clean = started_clean["cycle_id"]

    def backed_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nRun managed baseline.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Run baseline.",
                }
            if role == "R1 Executor":
                res = call_tool(
                    "ka_experiment",
                    {
                        "project": str(project_clean),
                        "action": "run",
                        "spec_path": spec_rel,
                        "idempotency_key": f"{cid_clean}-r0001-b1",
                    },
                )
                assert res["ok"] is True, res
                return {
                    "summary": "Managed run completed.",
                    "outcome": "established",
                    "metric": "score=0.85",
                    "incumbent": {"summary": "Backed M1", "metric": "score=0.85", "run_id": res["run_id"]},
                }
            if role == "R2 Critic":
                return {"assessment_markdown": "## Assessment\nReady to finish.\n"}
            if role == "R2 Actor":
                return {"action": "finish", "summary": "Finished with fully backed claim map."}
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    clean_summary = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started_clean["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=backed_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-clean-cmv",
            step_index=1,
        )
    )
    assert clean_summary["ok"] is True
    assert clean_summary["status"] == "completed"
    assert clean_summary["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}

    project_pause = tmp_path / "wf-pause-proj"
    _init_project(project_pause)
    started_pause = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_pause), "action": "start", "goal": "Verify pause exit", "rounds": 4},
    )
    cid_pause = started_pause["cycle_id"]
    pause_state_path = project_pause / "Kvasir-agent" / "research" / "cycles" / cid_pause / "state.json"
    seen_roles: list[str] = []

    def pause_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model
        seen_roles.append(role)

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nRound 1.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Run round 1.",
                }
            if role == "R1 Executor":
                paused = _mcp_call(
                    "ka_research_cycle",
                    {"project": str(project_pause), "action": "pause", "cycle_id": cid_pause},
                )
                assert paused["ok"] is True
                return {"summary": "Round 1 completed before pause.", "outcome": "completed"}
            raise AssertionError(f"Should not launch round 2 after pause; got {role}")

        return _run()

    pause_summary = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started_pause["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=pause_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-pause",
            step_index=2,
        )
    )
    assert pause_summary["ok"] is True
    assert pause_summary["status"] == "paused"
    assert pause_summary["exit_reason"] == "paused"
    assert pause_summary["rounds_executed"] == 1
    assert seen_roles == ["R1 Critic", "R1 Actor", "R1 Executor"]
    assert json.loads(pause_state_path.read_text(encoding="utf-8"))["workflow_managed"] is False

    project_budget = tmp_path / "wf-budget-proj"
    _init_project(project_budget)
    started_budget = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_budget), "action": "start", "goal": "Verify budget exit", "rounds": 1},
    )
    cid_budget = started_budget["cycle_id"]
    budget_state_path = project_budget / "Kvasir-agent" / "research" / "cycles" / cid_budget / "state.json"

    def budget_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nSingle round.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Run single budgeted round.",
                }
            if role == "R1 Executor":
                return {"summary": "Completed sole budgeted round.", "outcome": "completed"}
            raise AssertionError(f"Should stop after budget exhaustion; got {role}")

        return _run()

    budget_summary = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started_budget["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=budget_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-budget",
            step_index=3,
        )
    )
    assert budget_summary["ok"] is True
    assert budget_summary["status"] == "limited"
    assert budget_summary["exit_reason"] == "budget_exhausted"
    assert budget_summary["rounds_executed"] == 1
    assert json.loads(budget_state_path.read_text(encoding="utf-8"))["workflow_managed"] is False


def test_cycle_workflow_resilience_multiround_claim_map_e2big_and_stop_before_finish(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_mod3")

    # 1. Multi-round cycle: non-padded prefix, real evidence_status, invented ID filtering,
    #    multi-guardrail retry with confirmation_run_ids stripping, >100k CJK summary, and clean multi-round claim map.
    project = tmp_path / "wf-resilient-proj"
    _init_project(project)
    spec_rel = _setup_managed_run_specs(project, sleep_seconds=0.05)
    started = _mcp_call(
        "ka_research_cycle",
        {
            "project": str(project),
            "action": "start",
            "goal": "Verify resilient multi-round workflow",
            "rounds": 4,
            "contract": {"pivot_policy": "fixed_method"},
        },
    )
    assert started["ok"] is True, started
    cid = started["cycle_id"]
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    exec_phases: list[str] = []
    launched_ids: list[str] = []

    def resilient_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nRun round 1.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "explore_new",
                    "decision": "pivot",
                    "scope_status": "narrowed_diagnostic",
                    "work_order": "Run experiment 1.",
                }
            if role == "R1 Executor":
                exec_phases.append(json.loads(state_path.read_text(encoding="utf-8"))["phase"])
                res = call_tool(
                    "ka_experiment",
                    {"project": str(project), "action": "run", "spec_path": spec_rel, "idempotency_key": f"{cid}-r1-custom"},
                )
                assert res["ok"] is True, res
                launched_ids.append(res["run_id"])
                return {
                    "summary": "测" * 100_000,
                    "outcome": "established",
                    "run_ids": ["r_hallucinated_999"],
                    "request_keys": [f"{cid}-r1-fake"],
                    "incumbent": {
                        "summary": "Narrowed candidate",
                        "run_id": res["run_id"],
                        "confirmation_run_ids": [res["run_id"], "r_hallucinated_confirm"],
                    },
                    "negative_result": {
                        "title": "Ghost run filter check",
                        "observation": "Observed variance.",
                        "scope": "Subset",
                        "explanation": "Small split.",
                        "run_ids": [res["run_id"], "r_hallucinated_neg"],
                    },
                }
            if role == "R2 Critic":
                return {"assessment_markdown": "## Assessment\nRun round 2.\n"}
            if role == "R2 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "verify_robustness",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Run experiment 2.",
                }
            if role == "R2 Executor":
                res = call_tool(
                    "ka_experiment",
                    {"project": str(project), "action": "run", "spec_path": spec_rel, "idempotency_key": f"{cid}-r0002-exp2"},
                )
                assert res["ok"] is True, res
                launched_ids.append(res["run_id"])
                return {
                    "summary": "Confirmed original scope.",
                    "outcome": "established",
                    "incumbent": {
                        "summary": "Confirmed M1",
                        "metric": "score=0.85",
                        "run_id": res["run_id"],
                        "confirmation_run_ids": [launched_ids[0]],
                    },
                }
            if role == "R3 Critic":
                return {"assessment_markdown": "## Assessment\nFinish.\n"}
            if role == "R3 Actor":
                return {
                    "action": "finish",
                    "scope_status": "narrowed_diagnostic",
                    "summary": "Finished after two backed rounds.",
                    "incumbent": {
                        "summary": "Should demote in finish",
                        "run_id": launched_ids[1],
                        "confirmation_run_ids": [launched_ids[0]],
                    },
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=resilient_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-resilient",
            step_index=4,
        )
    )
    assert res["ok"] is True, res
    assert res["status"] == "completed" and res["round"] == 2 and res["rounds_executed"] == 2
    assert exec_phases == ["executing"]
    assert res["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}
    assert len(res["registered_negative_results"]) == 1 and res["registered_negative_results"][0]["ok"] is True

    st = _mcp_call("ka_research_cycle", {"project": str(project), "action": "status", "cycle_id": cid})
    assert st["launches"] == 2
    assert all(r.get("evidence_status") is not None for r in st["requests"])
    cm = json.loads(Path(res["claim_map_path"]).read_text(encoding="utf-8"))
    by_claim = {c["claim_id"]: c for c in cm["claims"]}
    assert launched_ids[0] in by_claim["R1"]["run_ids"]
    assert launched_ids[1] in by_claim["R2"]["run_ids"] and launched_ids[0] in by_claim["R2"]["run_ids"]

    # 2. External stop during Critic/Actor prevents finish from resurrecting cycle to completed.
    project_stop = tmp_path / "wf-stop-before-finish"
    _init_project(project_stop)
    st_stop = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_stop), "action": "start", "goal": "Verify stop before finish", "rounds": 2},
    )
    cid_stop = st_stop["cycle_id"]

    def stop_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nStopping.\n"}
            if role == "R1 Actor":
                stopped = _mcp_call(
                    "ka_research_cycle",
                    {"project": str(project_stop), "action": "stop", "cycle_id": cid_stop, "reason": "user abort"},
                )
                assert stopped["ok"] is True and stopped["status"] == "stopped"
                return {"action": "finish", "summary": "Should not overwrite stopped status."}
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    stop_res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**st_stop["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=stop_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-stop-finish",
            step_index=5,
        )
    )
    assert stop_res["ok"] is True
    assert stop_res["status"] == "stopped" and stop_res["exit_reason"] == "stopped"

    # 3. replayed_incumbent_forbidden demotes incumbent -> screening_lead (stripping confirmation_run_ids) cleanly.
    project_rep = tmp_path / "wf-replay-demote"
    _init_project(project_rep)
    base_spec_rel = _setup_managed_run_specs(project_rep, sleep_seconds=0.05)
    up_res = call_tool(
        "ka_experiment",
        {"project": str(project_rep), "action": "run", "spec_path": base_spec_rel, "idempotency_key": "up-1"},
    )
    assert up_res["ok"] is True
    for _ in range(100):
        if call_tool("ka_research_status", {"project": str(project_rep), "run_id": up_res["run_id"]})["status"] == "completed":
            break
        import time as _time
        _time.sleep(0.05)
    rep_spec = json.loads((project_rep / base_spec_rel).read_text(encoding="utf-8"))
    rep_spec["schema_version"] = 2
    rep_spec["result_origin"] = {"kind": "replayed", "source_run_id": up_res["run_id"]}
    (project_rep / "rep_spec.json").write_text(json.dumps(rep_spec, indent=2), encoding="utf-8")
    st_rep = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_rep), "action": "start", "goal": "Verify replay demotion", "rounds": 2},
    )
    cid_rep = st_rep["cycle_id"]
    rep_run_id: list[str] = []

    def replay_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nScreen via replay.\n"}
            if role == "R1 Actor":
                return {"action": "execute", "direction": "m1", "intent": "explore_new", "work_order": "Run replay."}
            if role == "R1 Executor":
                rr = call_tool(
                    "ka_experiment",
                    {"project": str(project_rep), "action": "run", "spec_path": "rep_spec.json", "idempotency_key": f"{cid_rep}-r1-rep"},
                )
                assert rr["ok"] is True, rr
                rep_run_id.append(rr["run_id"])
                return {
                    "summary": "Replayed screening hit.",
                    "outcome": "exploratory",
                    "incumbent": {"summary": "Replay candidate", "run_id": rr["run_id"], "confirmation_run_ids": [rr["run_id"]]},
                }
            if role == "R2 Critic":
                return {"assessment_markdown": "## Assessment\nDone.\n"}
            if role == "R2 Actor":
                return {"action": "finish", "summary": "Completed after replay demotion."}
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    rep_res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**st_rep["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=replay_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-replay",
            step_index=6,
        )
    )
    assert rep_res["ok"] is True and rep_res["status"] == "completed"
    rep_state = json.loads((project_rep / "Kvasir-agent" / "research" / "cycles" / cid_rep / "state.json").read_text(encoding="utf-8"))
    assert rep_state.get("incumbent") is None
    assert rep_state["screeningLead"]["runId"] == rep_run_id[0]

    # 4. Cancellation during executing phase stops active runs, transitions to interrupted/ready, and recovers via resume.
    project_cancel = tmp_path / "wf-cancel-executing"
    _init_project(project_cancel)
    slow_spec_rel = _setup_managed_run_specs(project_cancel, sleep_seconds=30.0)
    st_cancel = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_cancel), "action": "start", "goal": "Verify cancel recovery", "rounds": 3},
    )
    cid_cancel = st_cancel["cycle_id"]
    cancel_state_path = project_cancel / "Kvasir-agent" / "research" / "cycles" / cid_cancel / "state.json"
    launched_slow: list[str] = []

    async def _run_and_cancel() -> None:
        started_evt = asyncio.Event()

        def cancel_agent(*, prompt, schema, role, type_name, workspace, model):
            assert prompt and schema and type_name and workspace and model

            async def _run():
                if role == "R1 Critic":
                    return {"assessment_markdown": "## Assessment\nStart slow run.\n"}
                if role == "R1 Actor":
                    return {"action": "execute", "direction": "m1", "intent": "explore_new", "work_order": "Run slow."}
                if role == "R1 Executor":
                    rr = call_tool(
                        "ka_experiment",
                        {"project": str(project_cancel), "action": "run", "spec_path": slow_spec_rel, "idempotency_key": f"{cid_cancel}-r1-slow"},
                    )
                    assert rr["ok"] is True, rr
                    launched_slow.append(rr["run_id"])
                    started_evt.set()
                    await asyncio.sleep(30.0)
                    return {"summary": "unreachable"}
                raise AssertionError(f"Unexpected role: {role}")

            return _run()

        wf_task = asyncio.create_task(
            cycle_wf.run_cycle_workflow(
                {**st_cancel["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
                agent=cancel_agent,
                phase=lambda _: None,
                log=lambda _: None,
                conversation_id="conv-cancel",
                step_index=7,
            )
        )
        await asyncio.wait_for(started_evt.wait(), timeout=20.0)
        assert json.loads(cancel_state_path.read_text(encoding="utf-8"))["phase"] == "executing"
        wf_task.cancel()
        try:
            await wf_task
            raise AssertionError("Expected CancelledError")
        except asyncio.CancelledError:
            pass

    asyncio.run(_run_and_cancel())
    post_cancel = json.loads(cancel_state_path.read_text(encoding="utf-8"))
    assert post_cancel["status"] == "interrupted"
    assert post_cancel["phase"] == "ready"
    assert post_cancel["workflow_managed"] is False
    slow_st = call_tool("ka_research_status", {"project": str(project_cancel), "run_id": launched_slow[0]})
    assert slow_st["status"] in cycle_wf.TERMINAL_RUN_STATUSES

    resumed_after_cancel = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_cancel), "action": "resume", "cycle_id": cid_cancel},
    )
    assert resumed_after_cancel["ok"] is True and resumed_after_cancel["status"] == "active"

    # 5. Concurrent pause/stop racing with prepare_round exits cleanly instead of raising RuntimeError.
    project_race = tmp_path / "wf-prepare-race"
    _init_project(project_race)
    st_race = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_race), "action": "start", "goal": "Verify prepare_round race", "rounds": 2},
    )
    cid_race = st_race["cycle_id"]

    async def _run_prepare_race() -> dict[str, Any]:
        bridge = cycle_wf.CycleMcpBridge(
            kvasir_root=ROOT, project=project_race, cycle_id=cid_race, python_bin=sys.executable
        )
        orig_cycle = bridge.cycle

        async def racing_cycle(action: str, *, timeout: float | None = None, **fields: Any) -> dict[str, Any]:
            if action == "prepare_round":
                await orig_cycle("stop", reason="concurrent stop")
            return await orig_cycle(action, timeout=timeout, **fields)

        bridge.cycle = racing_cycle
        runner = cycle_wf._CycleRunner(
            bridge=bridge,
            agent=lambda **_: (_ for _ in ()).throw(AssertionError("agent should not run")),
            phase=lambda _: None,
            log=lambda _: None,
            models={"critic": "inherit", "actor": "inherit", "executor": "inherit"},
            policies={"critic": "", "actor": "", "executor": ""},
            effective_poll=0.05,
            allow_auto_negative=False,
        )
        return await runner.run("conv-race", 8)

    race_res = asyncio.run(_run_prepare_race())
    assert race_res["ok"] is True and race_res["status"] == "stopped" and race_res["exit_reason"] == "stopped"


def test_cycle_workflow_actor_pre_exec_promotion_clean_reset_narrow_probe_and_abort(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_r2_mod")

    # 1. Actor promotes Round 2's original-scope V2 with prev_outcome BEFORE Round 3's clean_reset & narrow probe.
    project = tmp_path / "wf-actor-promo"
    _init_project(project)
    _init_git(project, {"src/model.py": "VERSION = 'V1'\n"})
    v1_sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=project, text=True).strip()
    spec_rel = _setup_managed_run_specs(project, sleep_seconds=0.05)

    started = _mcp_call(
        "ka_research_cycle",
        {"project": str(project), "action": "start", "goal": "Promote V2 before clean reset and narrow probe", "rounds": 5},
    )
    assert started["ok"] is True, started
    cid = started["cycle_id"]
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    observed: dict[str, Any] = {"r2_run_id": None, "v2_sha": None, "r3_clean_model": None, "r3_mid_state": None}

    def promo_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nEstablish V1.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Run V1 baseline.",
                }
            if role == "R1 Executor":
                rr = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": spec_rel, "idempotency_key": f"{cid}-r0001-v1"})
                assert rr["ok"] is True, rr
                return {
                    "summary": "Baseline V1 completed.",
                    "outcome": "established",
                    "metric": "score=0.80",
                    "incumbent": {"summary": "V1 Baseline", "metric": "score=0.80", "run_id": rr["run_id"], "candidate_path": "src/model.py", "git_ref": v1_sha},
                }
            if role == "R2 Critic":
                return {"assessment_markdown": "## Assessment\nTry V2.\n"}
            if role == "R2 Actor":
                return {
                    "action": "execute",
                    "direction": "m2",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "work_order": "Implement and evaluate V2.",
                }
            if role == "R2 Executor":
                (project / "src" / "model.py").write_text("VERSION = 'V2'\n", encoding="utf-8")
                env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
                assert subprocess.run(["git", "add", "src/model.py"], cwd=project, env=env).returncode == 0
                assert subprocess.run(["git", "commit", "-q", "-m", "v2"], cwd=project, env=env).returncode == 0
                observed["v2_sha"] = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=project, text=True).strip()
                rr = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": spec_rel, "idempotency_key": f"{cid}-r0002-v2"})
                assert rr["ok"] is True, rr
                observed["r2_run_id"] = rr["run_id"]
                return {"summary": "Evaluated V2; defer promotion to Actor.", "outcome": "exploratory", "metric": "score=0.92"}
            if role == "R3 Critic":
                return {"assessment_markdown": "## Assessment\nPromote V2 and run narrowed clean-reset probe.\n"}
            if role == "R3 Actor":
                return {
                    "action": "execute",
                    "prev_outcome": "established",
                    "incumbent": {
                        "summary": "Actor-promoted V2",
                        "metric": "score=0.92",
                        "run_id": observed["r2_run_id"],
                        "candidate_path": "src/model.py",
                        "git_ref": observed["v2_sha"],
                    },
                    "direction": "m2",
                    "intent": "challenge_probe",
                    "decision": "continue",
                    "scope_status": "narrowed_diagnostic",
                    "clean_reset": True,
                    "stretch_target": "score > 0.95",
                    "work_order": "Run narrowed hard-slice probe from V2 clean workspace.",
                }
            if role == "R3 Executor":
                clean_model = project / "Kvasir-agent" / "research" / "cycles" / cid / "rounds" / "0003" / "clean-work" / "src" / "model.py"
                observed["r3_clean_model"] = clean_model.read_text(encoding="utf-8")
                observed["r3_mid_state"] = json.loads(state_path.read_text(encoding="utf-8"))
                return {"summary": "Narrow hard-slice probe completed.", "outcome": "inconclusive", "metric": "slice=0.70"}
            if role == "R4 Critic":
                return {"assessment_markdown": "## Assessment\nFinish with V2 incumbent.\n"}
            if role == "R4 Actor":
                return {"action": "finish", "prev_outcome": "refuted", "summary": "Completed with Actor-promoted V2 incumbent."}
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=promo_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-actor-promo",
            step_index=10,
        )
    )
    assert res["ok"] is True and res["status"] == "completed"
    assert observed["r3_clean_model"] == "VERSION = 'V2'\n"
    assert observed["r3_mid_state"]["incumbent"]["summary"] == "Actor-promoted V2"
    assert observed["r3_mid_state"]["incumbent"]["round"] == 2
    assert observed["r3_mid_state"]["ledger"][1]["outcome"] == "established"
    assert observed["r3_mid_state"]["ledger"][1]["incumbent"] is True

    final_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert final_state["incumbent"]["summary"] == "Actor-promoted V2"
    assert final_state["incumbent"]["round"] == 2
    assert final_state["diagnosticLeads"] == []
    assert final_state["ledger"][1]["outcome"] == "established"
    assert final_state["ledger"][2]["outcome"] == "refuted"
    cm = json.loads(Path(res["claim_map_path"]).read_text(encoding="utf-8"))
    by_claim = {c["claim_id"]: c for c in cm["claims"]}
    assert by_claim["R2"]["outcome"] == "established"
    assert by_claim["R3"]["outcome"] == "refuted"
    assert cm["incumbent"]["summary"] == "Actor-promoted V2"

    # 2. Non-clean-reset Executor prompt shows refreshed Actor-promoted incumbent, and aborting Round 2 preserves promotion.
    project_abort = tmp_path / "wf-actor-abort"
    _init_project(project_abort)
    spec_abort = _setup_managed_run_specs(project_abort, sleep_seconds=0.05)
    st_abort = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_abort), "action": "start", "goal": "Verify prompt refresh and abort durability", "rounds": 3},
    )
    cid_abort = st_abort["cycle_id"]
    abort_state_path = project_abort / "Kvasir-agent" / "research" / "cycles" / cid_abort / "state.json"
    abort_obs: dict[str, Any] = {"r1_rid": None, "r2_prompt": ""}

    def abort_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nRun R1.\n"}
            if role == "R1 Actor":
                return {"action": "execute", "direction": "m1", "intent": "explore_new", "scope_status": "original", "work_order": "Run R1."}
            if role == "R1 Executor":
                rr = call_tool("ka_experiment", {"project": str(project_abort), "action": "run", "spec_path": spec_abort, "idempotency_key": f"{cid_abort}-r0001-e1"})
                assert rr["ok"] is True
                abort_obs["r1_rid"] = rr["run_id"]
                return {"summary": "R1 done.", "outcome": "exploratory", "metric": "score=0.85"}
            if role == "R2 Critic":
                return {"assessment_markdown": "## Assessment\nPromote R1.\n"}
            if role == "R2 Actor":
                return {
                    "action": "execute",
                    "prev_outcome": "established",
                    "incumbent": {"summary": "Promoted R1 Fresh", "metric": "score=0.85", "run_id": abort_obs["r1_rid"]},
                    "direction": "m1",
                    "intent": "verify_robustness",
                    "scope_status": "original",
                    "work_order": "Verify promoted incumbent.",
                }
            if role == "R2 Executor":
                abort_obs["r2_prompt"] = prompt
                stopped = _mcp_call("ka_research_cycle", {"project": str(project_abort), "action": "stop", "cycle_id": cid_abort, "reason": "abort mid-round"})
                assert stopped["ok"] is True
                return {"summary": "Aborted before record_round."}
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    abort_res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**st_abort["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=abort_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-actor-abort",
            step_index=11,
        )
    )
    assert abort_res["ok"] is True and abort_res["status"] == "stopped"
    assert "Promoted R1 Fresh" in abort_obs["r2_prompt"]
    persisted_abort = json.loads(abort_state_path.read_text(encoding="utf-8"))
    assert persisted_abort["incumbent"]["summary"] == "Promoted R1 Fresh"
    assert persisted_abort["incumbent"]["round"] == 1
    assert persisted_abort["ledger"][0]["outcome"] == "established"
    assert persisted_abort["ledger"][0]["incumbent"] is True


def test_load_selected_evidence_skips_pdf_nul_and_caps_bytes(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_evidence_mod")
    project = tmp_path / "evidence-guard"
    project.mkdir()

    (project / "paper.pdf").write_text("%PDF-1.4\nPDF_LOWER_SENTINEL\n", encoding="utf-8")
    (project / "UPPER.PDF").write_text("%PDF-1.7\nPDF_UPPER_SENTINEL\n", encoding="utf-8")
    (project / "weights.bin").write_bytes(b"BINARY_HEAD\x00BINARY_TAIL")
    (project / "notes.md").write_text("VALID_NOTE_SENTINEL\n", encoding="utf-8")

    cap = cycle_wf.SELECTED_EVIDENCE_MAX_FILE_BYTES
    assert cap == 256 * 1024
    filler = ("x" * 1023 + "\n") * 270
    (project / "huge.log").write_text("HEAD_LOG_SENTINEL\n" + filler + "PAST_CAP_TAIL_SENTINEL\n", encoding="utf-8")

    assessment = (
        "## Selected Evidence\n"
        "- `paper.pdf`\n"
        "- `UPPER.PDF`\n"
        "- `weights.bin`\n"
        "- `huge.log:1-1`\n"
        "- `huge.log:265-275`\n"
        "- `notes.md`\n"
    )
    out = cycle_wf.load_selected_evidence(project, assessment, fallback_evidence="FALLBACK")
    assert "PDF_LOWER_SENTINEL" not in out
    assert "PDF_UPPER_SENTINEL" not in out
    assert "BINARY_HEAD" not in out and "BINARY_TAIL" not in out
    assert "PAST_CAP_TAIL_SENTINEL" not in out
    assert "HEAD_LOG_SENTINEL" in out
    assert "VALID_NOTE_SENTINEL" in out

    only_blocked = "## Selected Evidence\n- `paper.pdf`\n- `weights.bin`\n"
    assert cycle_wf.load_selected_evidence(project, only_blocked, fallback_evidence="FALLBACK_OK") == "FALLBACK_OK"

    overlong = f"{'a' * 300}.txt"
    assert cycle_wf._safe_project_file(project.resolve(), overlong) is None
    with_overlong = f"## Selected Evidence\n- `{overlong}`\n- `notes.md`\n"
    out_overlong = cycle_wf.load_selected_evidence(project, with_overlong, fallback_evidence="FALLBACK")
    assert "VALID_NOTE_SENTINEL" in out_overlong
    only_overlong = f"## Selected Evidence\n- `{overlong}`\n"
    assert cycle_wf.load_selected_evidence(project, only_overlong, fallback_evidence="FALLBACK_OK") == "FALLBACK_OK"

    wf_project = tmp_path / "wf-overlong-evidence"
    _init_project(wf_project)
    started = _mcp_call(
        "ka_research_cycle",
        {"project": str(wf_project), "action": "start", "goal": "Survive ENAMETOOLONG evidence token", "rounds": 2},
    )

    def overlong_critic_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {
                    "assessment_markdown": f"## Assessment\nCheck token.\n\n## Selected Evidence\n- `{overlong}`\n",
                    "selected_evidence": [overlong],
                }
            if role == "R1 Actor":
                return {"action": "finish", "summary": "Completed despite overlong evidence path."}
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    wf_res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=overlong_critic_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-overlong-evidence",
            step_index=1,
        )
    )
    assert wf_res["ok"] is True and wf_res["status"] == "completed"


def test_cycle_workflow_clean_reset_failure_does_not_burn_round_and_pause_persists_reason(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_r3_mod")

    # 1. On a 1-round cycle, clean_reset failure during begin_execution must not burn round 1 or exhaust resume.
    project_reset = tmp_path / "wf-clean-reset-1round"
    _init_project(project_reset)
    _init_git(project_reset, {"src/model.py": "VAL = 1\n"})
    started = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_reset), "action": "start", "goal": "Single round clean reset recovery", "rounds": 1},
    )
    cid = started["cycle_id"]
    cycle_dir = project_reset / "Kvasir-agent" / "research" / "cycles" / cid
    state_path = cycle_dir / "state.json"
    st_raw = json.loads(state_path.read_text(encoding="utf-8"))
    st_raw["incumbent"] = {"round": 0, "summary": "Poisoned ref", "gitRef": "--bad-flag"}
    state_path.write_text(json.dumps(st_raw, indent=2), encoding="utf-8")

    def clean_reset_fail_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nTry clean reset.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "explore_new",
                    "decision": "continue",
                    "scope_status": "original",
                    "clean_reset": True,
                    "work_order": "Run clean reset.",
                }
            raise AssertionError(f"Executor should not launch after clean_reset failure; got {role}")

        return _run()

    fail_res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=clean_reset_fail_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-clean-reset-fail",
            step_index=1,
        )
    )
    assert fail_res["ok"] is True
    assert fail_res["exit_reason"] == "clean_reset_error"
    assert fail_res["status"] == "paused"
    assert fail_res["round"] == 0
    assert "stage_clean_reset failed" in fail_res.get("error", "")

    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["round"] == 0
    assert persisted["status"] == "paused"
    assert persisted["phase"] == "deciding"
    assert persisted["workflow_managed"] is False
    assert "stage_clean_reset failed" in persisted.get("error", "")
    assert not (cycle_dir / "rounds" / "0001" / "work-order.md").exists()

    persisted["incumbent"] = {"round": 0, "summary": "Fixed ref"}
    state_path.write_text(json.dumps(persisted, indent=2), encoding="utf-8")
    resumed = _mcp_call("ka_research_cycle", {"project": str(project_reset), "action": "resume", "cycle_id": cid})
    assert resumed["ok"] is True
    assert resumed["status"] == "active"
    assert not resumed.get("budget_exhausted")
    assert resumed["round"] == 0

    # 2. Actor error pause persists the failure reason into state["error"] and workflow return payload.
    project_err = tmp_path / "wf-actor-pause-reason"
    _init_project(project_err)
    st_err = _mcp_call(
        "ka_research_cycle",
        {"project": str(project_err), "action": "start", "goal": "Verify pause reason persistence", "rounds": 2},
    )
    cid_err = st_err["cycle_id"]

    def failing_actor_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nRound 1.\n"}
            if role == "R1 Actor":
                raise RuntimeError("actor-quota-sentinel")
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    err_res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**st_err["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=failing_actor_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-actor-err",
            step_index=2,
        )
    )
    assert err_res["ok"] is True
    assert err_res["status"] == "paused"
    assert err_res["exit_reason"] == "actor_error"
    assert "actor-quota-sentinel" in err_res.get("error", "")
    err_state = json.loads(
        (project_err / "Kvasir-agent" / "research" / "cycles" / cid_err / "state.json").read_text(encoding="utf-8")
    )
    assert "actor-quota-sentinel" in err_state.get("error", "")


def test_cycle_workflow_finish_scope_original_demotes_narrowed_prior_round_incumbent(tmp_path):
    cycle_wf = _load_module(CYCLE_WORKFLOW_PY, "_test_cycle_workflow_r4_scope_mod")
    project = tmp_path / "wf-finish-narrowed-scope"
    _init_project(project)
    started = _mcp_call(
        "ka_research_cycle",
        {"project": str(project), "action": "start", "goal": "Block narrowed promotion on workflow finish", "rounds": 3},
    )
    cid = started["cycle_id"]
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"

    def narrowed_finish_agent(*, prompt, schema, role, type_name, workspace, model):
        assert prompt and schema and type_name and workspace and model

        async def _run():
            if role == "R1 Critic":
                return {"assessment_markdown": "## Assessment\nRun diagnostic subset probe.\n"}
            if role == "R1 Actor":
                return {
                    "action": "execute",
                    "direction": "m1",
                    "intent": "discriminate",
                    "decision": "continue",
                    "scope_status": "narrowed_diagnostic",
                    "work_order": "Run narrowed subset probe.",
                }
            if role == "R1 Executor":
                return {"summary": "Narrowed subset probe completed.", "outcome": "exploratory", "metric": "slice=0.99"}
            if role == "R2 Critic":
                return {"assessment_markdown": "## Assessment\nWrap up.\n"}
            if role == "R2 Actor":
                return {
                    "action": "finish",
                    "direction": "m1",
                    "scope_status": "original",
                    "incumbent": {"summary": "Narrowed subset win", "metric": "slice=0.99"},
                    "summary": "Attempted finish promotion of narrowed round.",
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _run()

    res = asyncio.run(
        cycle_wf.run_cycle_workflow(
            {**started["workflow_args"], "python": sys.executable, "run_poll_seconds": 0.05},
            agent=narrowed_finish_agent,
            phase=lambda _: None,
            log=lambda _: None,
            conversation_id="conv-finish-narrowed-scope",
            step_index=1,
        )
    )
    assert res["ok"] is True and res["status"] == "completed"

    final_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert final_state.get("incumbent") is None
    assert final_state["ledger"][0]["scopeStatus"] == "narrowed_diagnostic"
    assert final_state["ledger"][0].get("incumbent") is None
    assert len(final_state["diagnosticLeads"]) == 1
    assert final_state["diagnosticLeads"][0]["summary"] == "Narrowed subset win"

    report = Path(res["report_path"]).read_text(encoding="utf-8")
    assert "[guardrail:scope_narrowed_incumbent]" in report
    assert "## Diagnostic Leads (Non-Incumbent)" in report
    assert "## Final Incumbent" not in report
