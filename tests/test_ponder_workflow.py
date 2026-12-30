"""Deterministic end-to-end tests for Delphi Ponder-Forge AGY run_workflow supervisor."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[1]
DELPHI_CLI = ROOT / "delphi" / "cli.py"
PONDER_WF_PY = ROOT / "delphi" / "ponder-forge" / "ponder_workflow.py"
PONDER_WF_ENTRY = ROOT / "delphi" / "ponder-forge" / "ponder_workflow.wf"

_FILE_PATH_RE = re.compile(r"Write the complete research report to ([^\s]+)\.")
_DRAFT_PATH_RE = re.compile(r"^Target draft file path:\s*(.+)$", re.MULTILINE)


def _load_ponder_workflow() -> Any:
    key = "_test_ponder_forge_workflow"
    spec = importlib.util.spec_from_file_location(key, PONDER_WF_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _init_kvasir_project(project: Path) -> None:
    project.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ka_admin.py"), "init", "--project", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _delphi_call(project: Path, state_dir: Path, request: dict[str, Any]) -> dict[str, Any]:
    tmp = state_dir / f"test_call_{uuid.uuid4().hex}.json"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    try:
        proc = subprocess.run(
            [sys.executable, str(DELPHI_CLI), "--state-dir", str(state_dir), "call", "--json-file", str(tmp)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.stdout.strip(), f"Empty stdout; stderr={proc.stderr}"
        return json.loads(proc.stdout)
    finally:
        tmp.unlink(missing_ok=True)


def _open_ponder_run(project: Path, *, goal: str, effort: str = "max") -> tuple[Path, dict[str, Any]]:
    project.mkdir(parents=True, exist_ok=True)
    state_dir = project / ".kvasir" / "delphi"
    opened = _delphi_call(
        project,
        state_dir,
        {
            "project": str(project),
            "workflow": "ponder_forge",
            "action": "open",
            "goal": goal,
            "effort": effort,
            "request_id": f"open_{uuid.uuid4().hex}",
        },
    )
    assert opened["ok"] is True, opened
    return state_dir, opened


class _MockHandle:
    def __init__(self, coro: Any, conv_id: str) -> None:
        self._coro = coro
        self._conv_id = conv_id
        self.conversation_id: str | None = None

    def __await__(self):
        async def _run():
            try:
                return await self._coro
            finally:
                self.conversation_id = self._conv_id

        return _run().__await__()


async def _mock_parallel(items: list[Any], fn: Any) -> list[Any]:
    return list(await asyncio.gather(*(fn(item) for item in items)))


def _extract_output_path(prompt: str) -> Path:
    match = _FILE_PATH_RE.search(prompt)
    assert match is not None, f"Could not find output path in prompt:\n{prompt[:400]}"
    return Path(match.group(1))


def _extract_draft_path(prompt: str) -> Path:
    match = _DRAFT_PATH_RE.search(prompt)
    assert match is not None, f"Could not find draft path in prompt:\n{prompt[:400]}"
    return Path(match.group(1).strip())


def test_ponder_workflow_stdlib_only_no_home_paths_and_wf_syntax():
    stdlib = sys.stdlib_module_names
    src = PONDER_WF_PY.read_text(encoding="utf-8")
    forbidden_prefix = "/" + "home/"
    assert forbidden_prefix not in src
    tree = ast.parse(src, filename=str(PONDER_WF_PY))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in stdlib, f"Non-stdlib import {alias.name!r}"
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None, "Relative import not allowed"
            assert node.module.split(".")[0] in stdlib, f"Non-stdlib import {node.module!r}"

    wf_src = PONDER_WF_ENTRY.read_text(encoding="utf-8")
    assert forbidden_prefix not in wf_src
    compile(wf_src, str(PONDER_WF_ENTRY), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    mod = _load_ponder_workflow()
    assert "_delphi_workflow_base" in sys.modules
    assert mod._base is sys.modules["_delphi_workflow_base"]


def test_ponder_workflow_full_loop_research_and_presentation_repair_with_stage2(tmp_path):
    mod = _load_ponder_workflow()
    project = tmp_path / "ponder-full"
    _init_kvasir_project(project)
    state_dir, opened = _open_ponder_run(
        project,
        goal="Prove stability bound and identify counterexample edge case",
        effort="max",
    )
    run_id = opened["run_id"]
    assert opened["workflow_script_path"] == str(PONDER_WF_ENTRY)

    model_tiers = {
        "coordinator": "pro",
        "worker": "flash",
        "local_verifier": "pro",
        "final_verifier": "pro",
        "report_checker": "inherit",
    }
    observed: dict[str, Any] = {
        "roles_models": [],
        "parallel_calls": 0,
        "wave3_had_held_manifest": False,
        "local_verifier_had_anti_echo": False,
        "presentation_prompt_seen": False,
        "coord_saw_research_repair": False,
    }
    coord_step = 0
    synth_round = 0
    final_ver_round = 0
    checker_round = 0
    conv_counter = 0

    async def tracked_parallel(items, fn):
        observed["parallel_calls"] += 1
        return await _mock_parallel(items, fn)

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_step, synth_round, final_ver_round, checker_round, conv_counter
        assert isinstance(schema, dict)
        assert type_name == "self"
        assert workspace == "inherit"
        observed["roles_models"].append((role, model))
        conv_counter += 1
        cid = f"conv-{conv_counter}"

        async def _run():
            nonlocal coord_step, synth_round, final_ver_round, checker_round

            if role == "Wave 0 Planner":
                return {
                    "tasks": [
                        {"description": "Prove core stability bound", "resolution": "open"},
                        {"description": "Check boundary counterexamples", "resolution": "open"},
                    ],
                }

            if role.startswith("Coordinator"):
                coord_step += 1
                status = _delphi_call(
                    project,
                    state_dir,
                    {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id},
                )
                board = status["task_board"]
                reports = status["reports"]

                if coord_step == 1:
                    return {
                        "action": "dispatch_wave",
                        "board_updates": [{"id": board[0]["id"], "resolution": "in_progress"}],
                        "tasks": [
                            {
                                "agent": "analyst_a",
                                "system_prompt": "Analytical specialist",
                                "prompt": "Derive core stability bound.",
                                "task_ids": [board[0]["id"]],
                            },
                            {
                                "agent": "scout_b",
                                "system_prompt": "Counterexample scout",
                                "prompt": "Check literature and boundary counterexamples.",
                                "task_ids": [board[1]["id"]],
                            },
                        ],
                    }

                if coord_step == 2:
                    worker_reports = [r["report_id"] for r in reports if "verifier" not in r["role"]]
                    assert len(worker_reports) == 2
                    return {
                        "action": "local_verify",
                        "conflict": "Reconcile shared paper claim vs lone-origin boundary case",
                        "report_ids": worker_reports[:2],
                        "task_ids": [board[1]["id"]],
                    }

                if coord_step == 3:
                    return {
                        "action": "draft_and_verify",
                        "board_updates": [
                            {"id": board[0]["id"], "resolution": "resolved"},
                            {"id": board[1]["id"], "resolution": "resolved"},
                        ],
                    }

                if coord_step == 4:
                    observed["coord_saw_research_repair"] = "MANDATORY RESEARCH REPAIR CONTEXT" in prompt
                    return {
                        "action": "dispatch_wave",
                        "tasks": [
                            {
                                "agent": "analyst_repair",
                                "system_prompt": "Proof repair specialist",
                                "prompt": 'Prove step 2 rigorously <attach agent="analyst_a"/>',
                                "task_ids": [board[0]["id"]],
                            },
                        ],
                    }

                return {"action": "draft_and_verify"}

            if role == "W1 analyst_a":
                out_path = _extract_output_path(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    "# Stability Bound\nDerived from https://arxiv.org/abs/2612.24280v1.\n",
                    encoding="utf-8",
                )
                return {
                    "summary": "Initial stability derivation complete.",
                    "evidence_kind": "analytical",
                    "outcome": "supported",
                    "confidence": 0.85,
                    "evidence_origins": ["https://arxiv.org/abs/2612.24280v1"],
                    "claims_extracted": [
                        {
                            "claim_id": "C1",
                            "statement": "Stability bound holds for step size < 2/L.",
                            "evidence_kind": "analytical",
                            "evidence_origins": ["https://arxiv.org/abs/2612.24280v1"],
                            "current_trust": "supported",
                        },
                    ],
                }

            if role == "W1 scout_b":
                return {
                    "summary": "Found boundary counterexample; file write simulated failure.",
                    "body": (
                        "# Boundary Findings\nEchoes https://arxiv.org/pdf/2612.24280v2.pdf and "
                        "unique counterexample https://example.org/boundary-case.\n"
                    ),
                    "evidence_kind": "retrieved",
                    "outcome": "supported",
                    "evidence_origins": [
                        "https://arxiv.org/pdf/2612.24280v2.pdf",
                        "https://example.org/boundary-case",
                    ],
                    "claims_extracted": [
                        {
                            "claim_id": "C2",
                            "statement": "Boundary failure occurs at exact threshold 2/L.",
                            "evidence_kind": "retrieved",
                            "evidence_origins": ["https://example.org/boundary-case"],
                        },
                    ],
                }

            if role.endswith("Local Verifier"):
                observed["local_verifier_had_anti_echo"] = "# Origin Independence Breakdown (Anti-Echo)" in prompt
                assert "Information Firewall" in prompt
                return {
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "Boundary case is compatible with strict inequality < 2/L.",
                    "confirmed_claim_ids": ["C2"],
                }

            if role == "W3 analyst_repair":
                observed["wave3_had_held_manifest"] = "# Already-Held Sources Manifest" in prompt
                assert "--- Full report from analyst_a" in prompt
                out_path = _extract_output_path(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    "# Step 2 Proof\nComplete analytical proof of step 2 convergence.\n",
                    encoding="utf-8",
                )
                return {
                    "summary": "Completed step 2 proof.",
                    "evidence_kind": "analytical",
                    "outcome": "supported",
                    "claims_extracted": [
                        {
                            "claim_id": "C3",
                            "statement": "Step 2 Lyapunov descent closes the bound.",
                            "evidence_kind": "analytical",
                            "depends_on": ["C1"],
                        },
                    ],
                }

            if role.endswith("Synthesizer"):
                synth_round += 1
                draft_file = _extract_draft_path(prompt)
                if synth_round == 1:
                    draft_file.parent.mkdir(parents=True, exist_ok=True)
                    draft_file.write_text("# Draft v1\nInitial bound C1 and boundary C2.\n", encoding="utf-8")
                    return {"summary": "Draft v1 written."}
                if synth_round == 2:
                    draft_file.write_text(
                        "# Draft v2\nComplete proof C1 + C3 and lone-origin boundary C2.\n",
                        encoding="utf-8",
                    )
                    return {"summary": "Draft v2 written."}
                observed["presentation_prompt_seen"] = "PRESENTATION-ONLY REVISION" in prompt
                return {
                    "summary": "Draft v3 presentation revision via fallback.",
                    "draft_markdown": (
                        "# Final Answer (v3)\n"
                        "Stability bound C1 and step 2 Lyapunov proof C3 hold for step size < 2/L; "
                        "lone-origin boundary counterexample C2 applies at equality 2/L.\n"
                    ),
                    "claim_map": [
                        {"claim_id": "C1", "location": "Section 1"},
                        {"claim_id": "C2", "location": "Section 2"},
                        {"claim_id": "C3", "location": "Section 1"},
                    ],
                }

            if role.endswith("Final Verifier"):
                final_ver_round += 1
                assert "Information Firewall" in prompt
                out_path = _extract_output_path(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                if final_ver_round == 1:
                    out_path.write_text(
                        "- **Verdict**: `revise`\n"
                        "- **Repair Kind**: `research`\n"
                        "- **Scope-Tagged Findings**:\n"
                        "  - [draft] (gap): Step 2 convergence proof is missing.\n",
                        encoding="utf-8",
                    )
                    return {
                        "verdict": "revise",
                        "repair_kind": "research",
                        "rationale": "Missing proof for step 2; dispatch worker research.",
                        "findings": [{"scope": "draft", "severity": "gap", "reason": "Step 2 convergence proof is missing."}],
                    }
                if final_ver_round == 2:
                    out_path.write_text(
                        "- **Verdict**: `revise`\n"
                        "- **Repair Kind**: `presentation`\n"
                        "- **Scope-Tagged Findings**:\n"
                        "  - [draft] (gap): Clarify strict inequality vs equality boundary citation.\n",
                        encoding="utf-8",
                    )
                    return {
                        "verdict": "revise",
                        "repair_kind": "presentation",
                        "rationale": "Proofs are sound; tighten wording around equality boundary.",
                        "findings": [
                            {"scope": "draft", "severity": "gap", "reason": "Clarify strict inequality vs equality boundary citation."}
                        ],
                        "confirmed_claim_ids": ["C1", "C2", "C3"],
                    }
                out_path.write_text(
                    "- **Verdict**: `pass`\n"
                    "- **Repair Kind**: `none`\n"
                    "- **Scope-Tagged Findings**: none\n"
                    "- **Confirmed Claim IDs**: C1, C2, C3\n",
                    encoding="utf-8",
                )
                return {
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "All claims independently verified against frozen draft.",
                    "findings": [],
                    "confirmed_claim_ids": ["C1", "C2", "C3"],
                }

            if role.endswith("Report Checker"):
                checker_round += 1
                assert "Stage-1 verifier report" in prompt
                if checker_round == 1:
                    return {
                        "confirmation_status": "confirmed",
                        "verdict": "revise",
                        "repair_kind": "research",
                        "rationale": "Stage-1 research gap finding is accurate.",
                        "findings": [],
                    }
                if checker_round == 2:
                    return {
                        "confirmation_status": "confirmed",
                        "verdict": "revise",
                        "repair_kind": "presentation",
                        "rationale": "Stage-1 presentation finding is accurate.",
                        "findings": [],
                    }
                return {
                    "confirmation_status": "confirmed",
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "Stage-1 pass confirmed with zero omitted defects.",
                    "findings": [],
                    "confirmed_claim_ids": ["C1", "C2", "C3"],
                }

            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), cid)

    phases: list[str] = []
    logs: list[str] = []
    result = asyncio.run(
        mod.run_ponder_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "model_tiers": model_tiers,
            },
            agent=mock_agent,
            parallel=tracked_parallel,
            phase=phases.append,
            log=lambda *parts: logs.append(" ".join(str(p) for p in parts)),
            conversation_id="conv-root",
            step_index=7,
        )
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["effort"] == "max"
    assert result["enable_stage2_check_report"] is True
    assert result["waves_used"] == 3
    assert result["verify_rounds_used"] == 3
    assert result["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}
    assert Path(result["final_file_path"]).is_file()
    assert "Final Answer (v3)" in Path(result["final_file_path"]).read_text(encoding="utf-8")

    claim_map = json.loads(Path(result["claim_map_path"]).read_text(encoding="utf-8"))
    mapped_ids = {c["claim_id"]: c for c in claim_map["claims"]}
    assert set(mapped_ids) == {"C1", "C2", "C3"}
    assert all(c["current_trust"] == "supported" for c in mapped_ids.values())
    assert len(claim_map["embedded_receipts"]) >= 2

    assert observed["parallel_calls"] == 2
    assert observed["local_verifier_had_anti_echo"] is True
    assert observed["coord_saw_research_repair"] is True
    assert observed["wave3_had_held_manifest"] is True
    assert observed["presentation_prompt_seen"] is True

    tier_by_role = dict(observed["roles_models"])
    assert tier_by_role["Wave 0 Planner"] == "pro"
    assert tier_by_role["W1 analyst_a"] == "flash"
    assert tier_by_role["W1 scout_b"] == "flash"
    assert tier_by_role["W2 Local Verifier"] == "pro"
    assert tier_by_role["V3 Final Verifier"] == "pro"
    assert tier_by_role["V3 Report Checker"] == "inherit"

    final_status = _delphi_call(
        project,
        state_dir,
        {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id},
    )
    host_ids = [a["host_agent_id"] for a in final_status["assignments"] if a.get("host_agent_id")]
    assert host_ids and all(hid.startswith("wf:conv-") for hid in host_ids)
    assert final_status["echo_summary"]["duplicate_origin_count"] == 1
    assert final_status["echo_summary"]["unique_origin_count_single_report"] == 1


def test_ponder_workflow_honest_inconclusive_high_effort_skips_stage2_and_planner(tmp_path):
    mod = _load_ponder_workflow()
    project = tmp_path / "ponder-inconclusive"
    state_dir, opened = _open_ponder_run(
        project,
        goal="Compare noisy empirical measurements",
        effort="high",
    )
    run_id = opened["run_id"]
    planned = _delphi_call(
        project,
        state_dir,
        {
            "project": str(project),
            "workflow": "ponder_forge",
            "action": "plan",
            "run_id": run_id,
            "input": {"tasks": [{"description": "Measure signal-to-noise ratio", "resolution": "open"}]},
        },
    )
    board_id = planned["task_board"][0]["id"]

    seen_roles: list[str] = []
    coord_calls = 0

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_calls
        assert schema and type_name == "self" and workspace == "inherit" and model == "inherit"
        seen_roles.append(role)

        async def _run():
            nonlocal coord_calls
            if role.startswith("Coordinator"):
                coord_calls += 1
                if coord_calls == 1:
                    return {
                        "action": "dispatch_wave",
                        "tasks": [
                            {"agent": "emp_worker", "prompt": "Measure SNR.", "task_ids": [board_id]},
                        ],
                    }
                return {
                    "action": "draft_and_verify",
                    "board_updates": [{"id": board_id, "resolution": "resolved"}],
                }
            if role == "W1 emp_worker":
                return {
                    "summary": "Variance too high to separate hypotheses.",
                    "body": "Empirical probe: variance exceeds effect size.",
                    "evidence_kind": "empirical",
                    "outcome": "inconclusive",
                    "claims_extracted": [
                        {
                            "claim_id": "U1",
                            "statement": "Hypotheses H1 and H2 remain empirically inseparable.",
                            "evidence_kind": "empirical",
                        },
                    ],
                }
            if role.endswith("Synthesizer"):
                return {
                    "summary": "Honest inconclusive summary.",
                    "draft_markdown": "# Inconclusive Result\nCurrent measurements cannot separate H1 and H2.\n",
                }
            if role.endswith("Final Verifier"):
                return {
                    "verdict": "inconclusive",
                    "repair_kind": "none",
                    "rationale": "Draft honestly reports insufficient statistical power.",
                    "findings": [],
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), f"inc-{len(seen_roles)}")

    result = asyncio.run(
        mod.run_ponder_workflow(
            {**opened["workflow_args"], "python": sys.executable},
            agent=mock_agent,
            parallel=_mock_parallel,
        )
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["effort"] == "high"
    assert result["enable_stage2_check_report"] is False
    assert result["claim_map_verification"] == {
        "checked": False, "ok": False, "issues": [], "reason": "kvasir_not_initialized",
    }
    assert "Wave 0 Planner" not in seen_roles
    assert not any("Report Checker" in r for r in seen_roles)


def test_ponder_workflow_cross_check_fail_closed_and_budget_exhaustion_partials(tmp_path):
    mod = _load_ponder_workflow()

    # Case A: Wave budget exhausted when Coordinator keeps requesting dispatch_wave.
    proj_a = tmp_path / "ponder-wave-exhaust"
    _, open_a = _open_ponder_run(proj_a, goal="Keep searching forever", effort="high")

    def agent_wave_exhaust(*, prompt, schema, role, type_name, workspace, model):
        async def _run():
            if role == "Wave 0 Planner":
                return {"tasks": [{"description": "Open-ended search"}]}
            if role.startswith("Coordinator"):
                return {
                    "action": "dispatch_wave",
                    "tasks": [{"agent": "searcher", "prompt": "Search more"}],
                }
            return {"summary": "Partial notes.", "body": "Found initial clues."}

        return _MockHandle(_run(), "wa")

    res_a = asyncio.run(
        mod.run_ponder_workflow(
            {**open_a["workflow_args"], "python": sys.executable, "max_waves": 1},
            agent=agent_wave_exhaust,
            parallel=_mock_parallel,
        )
    )
    assert res_a["ok"] is True
    assert res_a["status"] == "partial"
    assert res_a["reason"] == "wave_budget_exhausted"
    assert res_a["waves_used"] == 1
    assert Path(res_a["final_file_path"]).is_file()

    # Case B: Verifier cross-check fails closed (structured says pass, written report says revise/research)
    # while wave budget is exhausted -> MUST NOT prose-patch, finishes partial honestly.
    proj_b = tmp_path / "ponder-crosscheck-exhaust"
    state_b, open_b = _open_ponder_run(proj_b, goal="Check cross-check fail-closed", effort="high")
    coord_b = 0

    def agent_crosscheck(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_b

        async def _run():
            nonlocal coord_b
            if role == "Wave 0 Planner":
                return {"tasks": [{"description": "Verify main lemma"}]}
            if role.startswith("Coordinator"):
                coord_b += 1
                st = _delphi_call(
                    proj_b,
                    state_b,
                    {"project": str(proj_b), "workflow": "ponder_forge", "action": "status", "run_id": open_b["run_id"]},
                )
                bid = st["task_board"][0]["id"]
                if coord_b == 1:
                    return {
                        "action": "dispatch_wave",
                        "tasks": [{"agent": "w1", "prompt": "Investigate", "task_ids": [bid]}],
                    }
                return {
                    "action": "draft_and_verify",
                    "board_updates": [{"id": bid, "resolution": "resolved"}],
                }
            if role == "W1 w1":
                return {"summary": "Draft lemma.", "body": "Initial sketch."}
            if role.endswith("Synthesizer"):
                return {"summary": "Draft.", "draft_markdown": "# Draft\nSketch only.\n"}
            if role.endswith("Final Verifier"):
                out_path = _extract_output_path(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    "- **Verdict**: `revise`\n"
                    "- **Repair Kind**: `research`\n"
                    "- **Scope-Tagged Findings**:\n"
                    "  - [draft] (error): Proof gap requires additional derivation.\n",
                    encoding="utf-8",
                )
                return {
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "Optimistic structured field contradicted by written report.",
                    "findings": [],
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), "wb")

    res_b = asyncio.run(
        mod.run_ponder_workflow(
            {
                **open_b["workflow_args"],
                "python": sys.executable,
                "max_waves": 1,
                "max_verify_rounds": 2,
                "enable_stage2_check_report": False,
            },
            agent=agent_crosscheck,
            parallel=_mock_parallel,
        )
    )
    assert res_b["ok"] is True
    assert res_b["status"] == "partial"
    assert res_b["reason"] == "budget_exhausted_during_research_repair"
    assert res_b["verify_rounds_used"] == 1
    assert any("cross_check_upgraded_verdict:pass->revise" in w for w in res_b["verdicts"][0]["cross_check_warnings"])
    assert any("cross_check_upgraded_repair_kind:none->research" in w for w in res_b["verdicts"][0]["cross_check_warnings"])

    # Case C: Presentation verify budget exhausted -> finishes partial with verify_budget_exhausted.
    proj_c = tmp_path / "ponder-verify-exhaust"
    state_c, open_c = _open_ponder_run(proj_c, goal="Verify budget cap", effort="high")

    def agent_verify_exhaust(*, prompt, schema, role, type_name, workspace, model):
        async def _run():
            if role == "Wave 0 Planner":
                return {"tasks": [{"description": "Check formatting"}]}
            if role.startswith("Coordinator"):
                st = _delphi_call(
                    proj_c,
                    state_c,
                    {"project": str(proj_c), "workflow": "ponder_forge", "action": "status", "run_id": open_c["run_id"]},
                )
                bid = st["task_board"][0]["id"]
                return {
                    "action": "draft_and_verify",
                    "board_updates": [{"id": bid, "resolution": "resolved"}],
                }
            if role.endswith("Synthesizer"):
                return {"summary": "Draft.", "draft_markdown": "# Draft\nStill missing citation labels.\n"}
            if role.endswith("Final Verifier"):
                return {
                    "verdict": "revise",
                    "repair_kind": "presentation",
                    "rationale": "Citation labels still missing.",
                    "findings": [{"scope": "draft", "severity": "gap", "reason": "Missing citation labels."}],
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), "wc")

    res_c = asyncio.run(
        mod.run_ponder_workflow(
            {
                **open_c["workflow_args"],
                "python": sys.executable,
                "max_verify_rounds": 2,
                "enable_stage2_check_report": False,
            },
            agent=agent_verify_exhaust,
            parallel=_mock_parallel,
        )
    )
    assert res_c["ok"] is True
    assert res_c["status"] == "partial"
    assert res_c["reason"] == "verify_budget_exhausted"
    assert res_c["verify_rounds_used"] == 2

    # Case D: Coordinator explicitly requests partial_finish before drafting.
    proj_d = tmp_path / "ponder-explicit-partial"
    _, open_d = _open_ponder_run(proj_d, goal="External data unavailable", effort="high")

    def agent_explicit_partial(*, prompt, schema, role, type_name, workspace, model):
        async def _run():
            if role == "Wave 0 Planner":
                return {"tasks": [{"description": "Inspect external benchmark"}]}
            return {
                "action": "partial_finish",
                "reason": "upstream_dataset_missing",
                "summary": "Benchmark archive is absent from workspace.",
            }

        return _MockHandle(_run(), "wd")

    res_d = asyncio.run(
        mod.run_ponder_workflow(
            {**open_d["workflow_args"], "python": sys.executable},
            agent=agent_explicit_partial,
            parallel=_mock_parallel,
        )
    )
    assert res_d["ok"] is True
    assert res_d["status"] == "partial"
    assert res_d["reason"] == "upstream_dataset_missing"
    assert res_d["waves_used"] == 0
    final_d = Path(res_d["final_file_path"]).read_text(encoding="utf-8")
    assert "upstream_dataset_missing" in final_d
    assert "Benchmark archive is absent from workspace." in final_d


def test_ponder_workflow_sanitizes_invented_ids_in_planner_board_local_verify_and_claims(tmp_path):
    mod = _load_ponder_workflow()
    planner_item_schema = mod.PLANNER_SCHEMA["properties"]["tasks"]["items"]
    assert "id" not in planner_item_schema["properties"]
    assert "description" in planner_item_schema["required"]

    project = tmp_path / "ponder-id-sanitize"
    state_dir, opened = _open_ponder_run(
        project,
        goal="Diagnose failures without crashing on model-invented IDs",
        effort="high",
    )
    run_id = opened["run_id"]
    coord_calls = 0
    logs: list[str] = []

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_calls

        async def _run():
            nonlocal coord_calls
            if role == "Wave 0 Planner":
                return {
                    "rationale": "Decomposed into two tasks with model-invented IDs.",
                    "tasks": [
                        {"id": "T1", "description": "Audit comparator parity", "owners": [], "replace_owners": False, "resolution": "open", "notes": "Check baselines"},
                        {"id": "T2", "description": "Audit bundle trigger rate", "owners": [], "replace_owners": False, "resolution": "open", "notes": "Check hooks"},
                    ],
                }

            if role.startswith("Coordinator"):
                coord_calls += 1
                st = _delphi_call(
                    project,
                    state_dir,
                    {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id},
                )
                board = st["task_board"]
                if coord_calls == 1:
                    assert len(board) == 2
                    assert all(t["id"].startswith("pf_node_") for t in board)
                    return {
                        "action": "dispatch_wave",
                        "board_updates": [
                            {"id": board[0]["id"], "resolution": "in_progress"},
                            {"id": "T3", "description": "Cross-check power floor", "resolution": "open"},
                            {"id": "pf_node_nonexistent", "resolution": "resolved"},
                        ],
                        "tasks": [
                            {"agent": "auditor", "prompt": "Audit parity and bundles.", "task_ids": [board[0]["id"], "T1"]},
                        ],
                    }
                if coord_calls == 2:
                    assert len(board) == 3
                    assert any(t["description"] == "Cross-check power floor" for t in board)
                    assert board[0]["resolution"] == "in_progress"
                    return {
                        "action": "local_verify",
                        "conflict": "   ",
                        "report_ids": ["rep_nonexistent_1", "rep_nonexistent_2"],
                    }
                return {
                    "action": "draft_and_verify",
                    "board_updates": [{"id": t["id"], "resolution": "resolved"} for t in board],
                }

            if role == "W1 auditor":
                return {
                    "summary": "Found root cause.",
                    "body": "# Audit\nVerified comparator parity and power floor.",
                    "evidence_kind": "verified_code",
                    "outcome": "supported",
                    "claims_extracted": [
                        {
                            "claim_id": "C1",
                            "statement": "Comparator parity holds on Dev s9001.",
                            "evidence_kind": "verified_code",
                            "board_task_id": "T1",
                            "depends_on": ["C_NONEXISTENT"],
                        },
                        {
                            "claim_id": "C2",
                            "statement": "Bundle hooks stayed dormant due to gate mismatch.",
                            "evidence_kind": "verified_code",
                            "depends_on": ["C1", "C_ALSO_MISSING"],
                        },
                    ],
                }

            if role.endswith("Synthesizer"):
                return {
                    "summary": "Synthesized verified diagnosis.",
                    "draft_markdown": "# Diagnosis\nBoth C1 and C2 verified from code inspection.\n",
                }

            if role.endswith("Final Verifier"):
                return {
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "Claims verified.",
                    "findings": [],
                    "confirmed_claim_ids": ["C1", "C2"],
                }

            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), f"san-{coord_calls}-{role}")

    result = asyncio.run(
        mod.run_ponder_workflow(
            {**opened["workflow_args"], "python": sys.executable, "max_waves": 3, "enable_stage2_check_report": False},
            agent=mock_agent,
            parallel=_mock_parallel,
            log=lambda *parts: logs.append(" ".join(str(p) for p in parts)),
        )
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert any("local_verify skipped" in line for line in logs)
    claims_path = Path(opened["workflow_args"]["project"]) / ".kvasir" / "delphi" / "ponder_forge" / "runs" / run_id / "claims.json"
    claims_by_id = {c["claim_id"]: c for c in json.loads(claims_path.read_text(encoding="utf-8"))}
    assert set(claims_by_id) == {"C1", "C2"}
    assert claims_by_id["C1"]["depends_on"] == []
    assert claims_by_id["C2"]["depends_on"] == ["C1"]


def test_ponder_workflow_claim_normalization_partial_crosscheck_and_subprocess_cleanup(tmp_path):
    mod = _load_ponder_workflow()

    existing = {
        "C1": {
            "claim_id": "C1",
            "depends_on": [],
            "supersedes": [],
            "support_body_hash": mod._support_body_hash("Worker A claim", "analytical"),
        },
    }
    raw_batch = [
        {"claim_id": "C1", "statement": "Worker B distinct claim", "evidence_kind": "analytical"},
        {"claim_id": "Claim #2 (bad chars)!", "statement": "Depends on B's C1", "depends_on": ["C1"]},
        {"claim_id": "CYC_A", "statement": "Cycle A", "depends_on": ["CYC_B"]},
        {"claim_id": "CYC_B", "statement": "Cycle B", "depends_on": ["CYC_C"]},
        {"claim_id": "CYC_C", "statement": "Cycle C", "depends_on": ["CYC_A"]},
    ]
    normalized = mod._normalize_claims(
        raw_batch,
        default_report_id=None,
        default_board_task_id=None,
        default_origins=[],
        valid_board_ids=set(),
        valid_report_ids=set(),
        valid_claim_ids={"C1"},
        existing_claims=existing,
        agent_prefix="worker_b",
    )
    by_id = {c["claim_id"]: c for c in normalized}
    assert "C1_worker_b" in by_id
    assert "Claim_2_bad_chars" in by_id
    assert by_id["Claim_2_bad_chars"]["depends_on"] == ["C1_worker_b"]
    for cid in by_id:
        assert mod._SAFE_ID.fullmatch(cid)
    adj = {c["claim_id"]: list(c.get("depends_on") or []) for c in normalized}
    assert not (
        "CYC_B" in adj["CYC_A"] and "CYC_C" in adj["CYC_B"] and "CYC_A" in adj["CYC_C"]
    )

    large_batch = [
        {"claim_id": f"K{i}", "statement": f"Statement {i}", "depends_on": [f"K{i + 1}"] if i < 104 else []}
        for i in range(105)
    ]
    large_norm = mod._normalize_claims(
        large_batch,
        default_report_id=None,
        default_board_task_id=None,
        default_origins=[],
        valid_board_ids=set(),
        valid_report_ids=set(),
        valid_claim_ids=set(),
        existing_claims={},
    )
    assert len(large_norm) == 105
    pos = {c["claim_id"]: idx for idx, c in enumerate(large_norm)}
    assert pos["K104"] < pos["K0"]

    partial_parsed = {
        "parsed_ok": False,
        "verdict": "revise",
        "repair_kind": None,
        "confirmation_status": None,
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample"}],
        "confirmed_claim_ids": [],
    }
    reconciled, warnings = mod._reconcile_verdict(
        {"verdict": "pass", "repair_kind": "none", "rationale": "Looks fine", "findings": [], "confirmed_claim_ids": ["C1"]},
        partial_parsed,
        mode="final",
        registered_claim_ids={"C1"},
    )
    assert reconciled["verdict"] == "revise"
    assert reconciled["repair_kind"] == "research"
    assert reconciled["confirmed_claim_ids"] == []
    assert any("cross_check_upgraded_verdict" in w for w in warnings)

    chk_ok, chk_warns = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "revise",
            "repair_kind": "research",
            "rationale": "Confirmed Stage-1 rejection",
            "findings": [{"scope": "draft", "severity": "gap", "reason": "Step 2 missing"}],
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "revise", "repair_kind": "research"},
    )
    assert chk_ok["confirmation_status"] == "confirmed"
    assert not chk_warns

    chk_flip, flip_warns = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "revise",
            "repair_kind": "research",
            "rationale": "Found missed issue",
            "findings": [{"scope": "draft", "severity": "gap", "reason": "Missed"}],
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "pass", "repair_kind": "none"},
    )
    assert chk_flip["confirmation_status"] == "needs_correction"
    assert "fail_closed_confirmed_disagrees_with_stage1" in flip_warns

    logs: list[str] = []
    valid_file = tmp_path / "good.txt"
    valid_file.write_text("ok", encoding="utf-8")
    import hashlib
    good_sha = hashlib.sha256(valid_file.read_bytes()).hexdigest()
    filtered_receipts = mod._filter_embedded_receipts(
        [
            {"kind": "verdict", "verdict_id": "v1"},
            {"kind": "verdict", "verdict_id": "unknown"},
            {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0},
            {"kind": "file_hash", "path": str(valid_file), "sha256": good_sha},
            {"kind": "file_hash", "path": str(valid_file), "sha256": "0" * 64},
            {"kind": "bogus"},
        ],
        valid_verdict_ids={"v1"},
        log_fn=logs.append,
    )
    assert filtered_receipts == [
        {"kind": "verdict", "verdict_id": "v1"},
        {"kind": "file_hash", "path": str(valid_file), "sha256": good_sha},
    ]
    assert len(logs) == 4

    filtered_cm = mod._filter_claim_map(
        [
            {"claim_id": "C1", "location": "Sec 1"},
            {"claim_id": "bad id with spaces", "location": "Sec 2", "report_id": "rep1"},
            {"claim_id": "C_revoked", "location": "Sec 3"},
        ],
        {"C1"},
        {"rep1"},
        inactive_claim_ids={"C_revoked"},
    )
    assert filtered_cm == [{"claim_id": "C1", "location": "Sec 1"}]

    async def _test_cancel_reaps_subprocess():
        bridge = mod._base.SubprocessJsonBridge(python_bin=sys.executable, default_timeout=30.0)
        pid_file = tmp_path / "child.pid"
        task = asyncio.create_task(
            bridge.exec_json(
                [sys.executable, "-c", f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"],
                timeout=30.0,
            )
        )
        for _ in range(50):
            if pid_file.is_file() and pid_file.read_text(encoding="utf-8").strip():
                break
            await asyncio.sleep(0.05)
        assert pid_file.is_file()
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        import os
        alive = True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
        assert not alive

    asyncio.run(_test_cancel_reaps_subprocess())


def test_ponder_workflow_e2e_repair_local_verify_collisions_cancel_and_stage2_overturn(tmp_path):
    mod = _load_ponder_workflow()
    project = tmp_path / "ponder-resilience"
    _init_kvasir_project(project)
    state_dir = project / ".kvasir" / "delphi"
    opened = _delphi_call(
        project,
        state_dir,
        {
            "project": str(project),
            "workflow": "ponder_forge",
            "action": "open",
            "goal": "Test resilience across collisions, local_verify, cancel, and stage2 overturn",
            "effort": "max",
            "input": {"budget": {"delegate_batch_size": 3}},
            "request_id": f"open_{uuid.uuid4().hex}",
        },
    )
    assert opened["ok"] is True, opened
    run_id = opened["run_id"]

    logs: list[str] = []
    coord_step = 0
    final_ver_round = 0
    checker_round = 0
    coord_saw_repair_after_local = False

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_step, final_ver_round, checker_round, coord_saw_repair_after_local

        async def _run():
            nonlocal coord_step, final_ver_round, checker_round, coord_saw_repair_after_local
            if role == "Wave 0 Planner":
                return {"tasks": [{"description": "Core verification task"}]}

            if role.startswith("Coordinator"):
                coord_step += 1
                st = _delphi_call(project, state_dir, {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
                bid = st["task_board"][0]["id"]
                if coord_step == 1:
                    return {
                        "action": "dispatch_wave",
                        "tasks": [
                            {"agent": "w1", "prompt": 'Work 1 <attach agent="ghost"/>', "task_ids": [bid]},
                            {"agent": "w2", "prompt": "Work 2", "task_ids": [bid]},
                            {"agent": "w_fail", "prompt": "Will raise", "task_ids": [bid]},
                            {"agent": "w_overflow", "prompt": "Exceeds batch limit", "task_ids": [bid]},
                        ],
                    }
                if coord_step == 2:
                    return {
                        "action": "draft_and_verify",
                        "board_updates": [{"id": bid, "resolution": "resolved"}],
                    }
                if coord_step == 3:
                    reports = [r["report_id"] for r in st["reports"] if r["role"] in {"w1", "w2"}]
                    return {
                        "action": "local_verify",
                        "conflict": "Check w1 vs w2 before repair wave",
                        "report_ids": reports,
                    }
                if coord_step == 4:
                    coord_saw_repair_after_local = "MANDATORY RESEARCH REPAIR CONTEXT" in prompt
                    return {
                        "action": "dispatch_wave",
                        "tasks": [{"agent": "w_repair", "prompt": "Repair C1 with replacement C2", "task_ids": [bid]}],
                    }
                return {"action": "draft_and_verify"}

            if role == "W1 w1":
                return {
                    "summary": "w1 complete",
                    "body": "# W1\nClaim from w1.",
                    "claims_extracted": [
                        {"claim_id": "C1", "statement": "W1 initial claim.", "evidence_kind": "analytical"},
                    ],
                }
            if role == "W1 w2":
                return {
                    "summary": "w2 complete",
                    "body": "# W2\nDistinct claim from w2.",
                    "claims_extracted": [
                        {"claim_id": "C1", "statement": "W2 distinct claim.", "evidence_kind": "analytical"},
                    ],
                }
            if role == "W1 w_fail":
                raise RuntimeError("simulated pre-launch worker crash")
            if role.endswith("Local Verifier"):
                return {"verdict": "inconclusive", "repair_kind": "none", "rationale": "Arbitration noted."}
            if role == "W3 w_repair":
                return {
                    "summary": "w_repair complete",
                    "body": "# Repair\nCorrected claim C2.",
                    "claims_extracted": [
                        {"claim_id": "C2", "statement": "Corrected analytical claim.", "evidence_kind": "analytical", "supersedes": ["C1"]},
                    ],
                }
            if role.endswith("Synthesizer"):
                return {
                    "summary": "Synthesized draft.",
                    "draft_markdown": "# Final Answer\nGrounded in C2 and C1_w2.\n",
                    "claim_map": [
                        {"claim_id": "C2", "location": "Sec 1"},
                        {"claim_id": "C1_w2", "location": "Sec 2"},
                        {"claim_id": "C1", "location": "Revoked should be filtered"},
                        {"claim_id": "bad id!", "location": "Bad id should be filtered"},
                    ],
                    "embedded_receipts": [{"kind": "bogus_receipt"}],
                }
            if role.endswith("Final Verifier"):
                final_ver_round += 1
                if final_ver_round == 1:
                    return {
                        "verdict": "revise",
                        "repair_kind": "research",
                        "rationale": "C1 has a counterexample.",
                        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "C1 fails"}],
                    }
                return {
                    "verdict": "revise",
                    "repair_kind": "research",
                    "rationale": "False positive on C2.",
                    "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C2", "reason": "False alarm"}],
                }
            if role.endswith("Report Checker"):
                checker_round += 1
                if checker_round == 1:
                    return {
                        "confirmation_status": "confirmed",
                        "verdict": "revise",
                        "repair_kind": "research",
                        "rationale": "Stage-1 C1 revocation confirmed.",
                        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "C1 fails"}],
                    }
                return {
                    "confirmation_status": "needs_correction",
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "Stage-1 objection on C2 was false positive; both C2 and C1_w2 verified.",
                    "findings": [],
                    "confirmed_claim_ids": ["C2", "C1_w2"],
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), "shared-conv")

    result = asyncio.run(
        mod.run_ponder_workflow(
            {**opened["workflow_args"], "python": sys.executable, "max_waves": 4},
            agent=mock_agent,
            parallel=_mock_parallel,
            log=lambda *parts: logs.append(" ".join(str(p) for p in parts)),
        )
    )
    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}
    assert coord_saw_repair_after_local is True
    assert any("truncated dispatch_wave tasks" in line for line in logs)
    assert any("stripped unresolved <attach" in line for line in logs)
    assert any("Dropped unsupported embedded_receipt" in line for line in logs)

    final_st = _delphi_call(project, state_dir, {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
    cancelled_tasks = [a for a in final_st["assignments"] if a["role"] == "w_fail"]
    assert cancelled_tasks and cancelled_tasks[0]["status"] == "cancelled"
    assert not any("record(cancelled) warning" in line or "record(started) warning" in line for line in logs)

    cmap = json.loads(Path(result["claim_map_path"]).read_text(encoding="utf-8"))
    assert {c["claim_id"] for c in cmap["claims"]} == {"C2", "C1_w2"}


def test_r2_wf_stdout_model_tiers_local_verifier_case_and_collect_cancel(tmp_path, capsys):
    mod = _load_ponder_workflow()

    # Finding 2: ponder_workflow.wf prints structured JSON _result to stdout.
    wf_src = PONDER_WF_ENTRY.read_text(encoding="utf-8")
    assert "import json" in wf_src and "print(json.dumps(_result" in wf_src
    fake_res = {"ok": True, "run_id": "run_test", "status": "completed", "waves_used": 1}

    async def _run_wf_entry() -> str:
        fake_mod = type("M", (), {"run_ponder_workflow": staticmethod(lambda *_a, **_kw: asyncio.sleep(0, result=fake_res))})()
        import importlib.util as _iu

        orig_spec = _iu.spec_from_file_location
        orig_mod = _iu.module_from_spec

        class _FakeLoader:
            def exec_module(self, m):
                m.run_ponder_workflow = fake_mod.run_ponder_workflow

        class _FakeSpec:
            name = "_ponder_forge_workflow"
            loader = _FakeLoader()

        _iu.spec_from_file_location = lambda *_a, **_kw: _FakeSpec()
        _iu.module_from_spec = lambda _s: type("M", (), {})()
        try:
            code = compile(wf_src, str(PONDER_WF_ENTRY), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            ns = {
                "args": {"kvasir_root": str(ROOT)},
                "agent": None,
                "parallel": None,
                "phase": None,
                "log": None,
                "CONVERSATION_ID": "c1",
                "STEP_INDEX": 0,
            }
            coro = eval(code, ns)
            if asyncio.iscoroutine(coro):
                await coro
        finally:
            _iu.spec_from_file_location = orig_spec
            _iu.module_from_spec = orig_mod
        return capsys.readouterr().out

    wf_out = asyncio.run(_run_wf_entry())
    assert json.loads(wf_out) == fake_res

    # Finding 3: model / model_tiers["default"] not shadowed by inherit defaults, and extra keys normalized.
    t_model = mod._resolve_model_tiers({"model": "pro"})
    assert t_model["coordinator"] == "pro" and t_model["worker"] == "pro" and t_model["planner"] == "pro"
    t_def = mod._resolve_model_tiers({"model_tiers": {"default": "sonnet", "Planner": "flash", "report_checker": "inherit"}})
    assert t_def["coordinator"] == "sonnet" and t_def["worker"] == "sonnet"
    assert t_def["planner"] == "flash" and t_def["synthesizer"] == "sonnet" and t_def["report_checker"] == "inherit"

    # Finding 6 & 8: local verifier omitted/uppercased JSON verdict with Markdown [record] (error) still records verdict,
    # collect failure cancels task instead of leaving it running, and dispatch_wave checks refreshed needs_research_repair.
    project = tmp_path / "ponder-r2-wf"
    state_dir, opened = _open_ponder_run(project, goal="R2 workflow verification", effort="high")
    run_id = opened["run_id"]
    planned = _delphi_call(project, state_dir, {
        "project": str(project), "workflow": "ponder_forge", "action": "plan",
        "run_id": run_id, "input": {"tasks": [{"description": "Check C1", "resolution": "open"}]},
    })
    bid = planned["task_board"][0]["id"]
    coord_calls = 0
    local_ran = False

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_calls, local_ran

        async def _run():
            nonlocal coord_calls, local_ran
            if role.startswith("Coordinator"):
                coord_calls += 1
                st = _delphi_call(project, state_dir, {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
                if coord_calls == 1:
                    return {
                        "action": "dispatch_wave",
                        "tasks": [
                            {"agent": "w_good1", "prompt": "Produce claim C1", "task_ids": [bid]},
                            {"agent": "w_good2", "prompt": "Produce report 2", "task_ids": [bid]},
                            {"agent": "w_symlink", "prompt": "Bad symlink worker", "task_ids": [bid]},
                        ],
                    }
                if coord_calls == 2:
                    rids = [r["report_id"] for r in st["reports"] if r["role"] in {"w_good1", "w_good2"}]
                    return {"action": "local_verify", "conflict": "Check C1 validity", "report_ids": rids}
                return {"action": "partial_finish", "reason": "r2_check_done"}
            if role == "W1 w_good1":
                return {
                    "summary": "Claim C1", "body": "# W1\nC1.",
                    "claims_extracted": [{"claim_id": "C1", "statement": "Base claim C1.", "evidence_kind": "analytical"}],
                }
            if role == "W1 w_good2":
                return {"summary": "Report 2", "body": "# W2\nCountercheck."}
            if role == "W1 w_symlink":
                outside = tmp_path / "escape.md"
                outside.write_text("SECRET", encoding="utf-8")
                out_path = _extract_output_path(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.symlink_to(outside)
                return {"summary": "Symlinked"}
            if role.endswith("Local Verifier"):
                local_ran = True
                out_path = _extract_output_path(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    "- **Verdict**: `REVISE`\n- **Repair Kind**: `research`\n"
                    "- **Scope-Tagged Findings**:\n  - [record] (error) [C1]: Disproved in local check.\n",
                    encoding="utf-8",
                )
                return {"rationale": "JSON omitted verdict, see markdown."}
            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), f"r2-{coord_calls}-{role}")

    res = asyncio.run(
        mod.run_ponder_workflow(
            {**opened["workflow_args"], "python": sys.executable, "max_waves": 3, "enable_stage2_check_report": False},
            agent=mock_agent,
            parallel=_mock_parallel,
        )
    )
    assert res["ok"] is True and res["status"] == "partial" and local_ran is True
    final_st = _delphi_call(project, state_dir, {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
    sym_tasks = [a for a in final_st["assignments"] if a["role"] == "w_symlink"]
    assert sym_tasks and sym_tasks[0]["status"] == "cancelled"
    assert final_st["claims_summary"]["claim_counts"].get("revoked") == 1


def test_r3_workflow_base_helpers_cli_runtime_errors_safepath_and_quarantine(tmp_path, monkeypatch):
    mod = _load_ponder_workflow()
    wf_base = mod._base

    # 1. Pure-stdlib helpers in delphi/_workflow_base.py: atomic_write_json, force_rmtree, reap_process_group.
    jpath = tmp_path / "nested" / "payload.json"
    wf_base.atomic_write_json(jpath, {"ok": True, "n": 3})
    assert json.loads(jpath.read_text(encoding="utf-8")) == {"ok": True, "n": 3}

    ro_dir = tmp_path / "ro_tree"
    ro_sub = ro_dir / "inner"
    ro_sub.mkdir(parents=True)
    ro_file = ro_sub / "locked.txt"
    ro_file.write_text("locked", encoding="utf-8")
    outside_target = tmp_path / "outside.txt"
    outside_target.write_text("keep me", encoding="utf-8")
    (ro_dir / "ext_link").symlink_to(outside_target)
    ro_file.chmod(0o444)
    ro_sub.chmod(0o555)
    wf_base.force_rmtree(ro_dir)
    assert not ro_dir.exists()
    assert outside_target.read_text(encoding="utf-8") == "keep me"

    proc = subprocess.Popen(
        [sys.executable, "-c", "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); sys.stdout.write('partial-out'); sys.stdout.flush(); time.sleep(30)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    time.sleep(0.2)
    out_b, _err_b = wf_base.reap_process_group(proc, grace_seconds=0.2)
    assert proc.poll() is not None
    assert b"partial-out" in out_b

    # 2. delphi/api.py & delphi/cli.py catch RuntimeError and SubprocessError cleanly, and direct execution resists cwd hijack.
    decoy_proj = tmp_path / "hijack_proj"
    (decoy_proj / "delphi").mkdir(parents=True)
    (decoy_proj / "delphi" / "api.py").write_text("print('{\"ok\": true, \"hijacked\": true}')\n", encoding="utf-8")
    (decoy_proj / "delphi" / "coordination.py").write_text("raise AssertionError('hijacked coordination')\n", encoding="utf-8")
    safe_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    safe_env["PYTHONSAFEPATH"] = "1"
    safe_env["DELPHI_HOME"] = str(decoy_proj / ".kvasir" / "delphi")
    direct = subprocess.run(
        [sys.executable, str(ROOT / "delphi" / "api.py")],
        input=json.dumps({
            "project": str(decoy_proj), "workflow": "ponder_forge",
            "action": "open", "goal": "Safe path check", "request_id": "safe-open",
        }),
        cwd=str(decoy_proj),
        env=safe_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert direct.returncode == 0, direct.stderr
    direct_json = json.loads(direct.stdout)
    assert direct_json.get("ok") is True and "hijacked" not in direct_json and direct_json.get("run_id")

    import delphi.api as delphi_api
    import delphi.cli as delphi_cli

    for exc_obj in (RuntimeError("baseline eval failed: boom"), subprocess.SubprocessError("git hung")):
        monkeypatch.setattr(delphi_api, "dispatch_call", lambda _a, e=exc_obj: (_ for _ in ()).throw(e))
        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        buf = io.StringIO()
        monkeypatch.setattr(sys, "stdout", buf)
        delphi_api.main()
        api_err = json.loads(buf.getvalue())
        assert api_err["ok"] is False and str(exc_obj) in api_err["error"]

        call_json = tmp_path / "call_req.json"
        call_json.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(delphi_api, "dispatch_checked", lambda _a, e=exc_obj: (_ for _ in ()).throw(e))
        buf2 = io.StringIO()
        monkeypatch.setattr(sys, "stdout", buf2)
        rc = delphi_cli.main(["--state-dir", str(tmp_path / "st"), "call", "--json-file", str(call_json)])
        cli_err = json.loads(buf2.getvalue())
        assert rc == 1 and cli_err["ok"] is False and str(exc_obj) in cli_err["error"]

    # 3. _normalize_claims mirrors _supersession_quarantine_error across existing_claims and intra-batch.
    existing = {"C_ana": {"claim_id": "C_ana", "evidence_kind": "analytical", "depends_on": [], "supersedes": [], "support_body_hash": "h1"}}
    norm = mod._normalize_claims(
        [
            {"claim_id": "C_bad_meta", "statement": "Speculation.", "evidence_kind": "meta_speculation", "supersedes": ["C_ana"]},
            {"claim_id": "C_bad_fmt", "statement": "Format.", "evidence_kind": "format_contract", "supersedes": ["C_ana"]},
            {"claim_id": "C_bad_emp", "statement": "Empirical.", "evidence_kind": "empirical", "supersedes": ["C_ana"]},
            {"claim_id": "C_batch_ana", "statement": "Batch theorem.", "evidence_kind": "analytical"},
            {"claim_id": "C_batch_bad", "statement": "Batch empirical.", "evidence_kind": "empirical", "supersedes": ["C_batch_ana"]},
            {"claim_id": "C_good_ana", "statement": "Valid fix.", "evidence_kind": "analytical", "supersedes": ["C_ana"]},
        ],
        default_report_id="rep_1",
        default_board_task_id="b1",
        default_origins=[],
        valid_board_ids={"b1"},
        valid_report_ids={"rep_1"},
        valid_claim_ids={"C_ana"},
        existing_claims=existing,
    )
    by_id = {c["claim_id"]: c for c in norm}
    assert "supersedes" not in by_id["C_bad_meta"]
    assert "supersedes" not in by_id["C_bad_fmt"]
    assert "supersedes" not in by_id["C_bad_emp"]
    assert "supersedes" not in by_id["C_batch_bad"]
    assert by_id["C_good_ana"]["supersedes"] == ["C_ana"]

    # 4. _filter_embedded_receipts validates managed_run schema & cross-checks Kvasir run.json fields canonically.
    kproj = tmp_path / "kvasir_filter_proj"
    (kproj / "Kvasir-agent" / "runs" / "r_valid_1").mkdir(parents=True)
    (kproj / "Kvasir-agent" / "research.yaml").write_text("schema_version: 3\n", encoding="utf-8")
    real_stdout_sha = "a" * 64
    real_art_sha = "b" * 64
    (kproj / "Kvasir-agent" / "runs" / "r_valid_1" / "run.json").write_text(
        json.dumps({
            "run_id": "r_valid_1",
            "status": "completed",
            "evidence_status": "recorded",
            "metric": 0.5,
            "execution_receipt": {"exit_code": 0, "timed_out": False, "stdout_sha256": real_stdout_sha},
            "artifacts": [{"path": "metrics.json", "sha256": real_art_sha}],
        }),
        encoding="utf-8",
    )
    raw_receipts = [
        {"kind": "managed_run", "run_id": "r_hallucinated_999", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 0.99},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "verified", "exit_code": 0, "metric": 0.5},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 999.9},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "stdout_sha256": "FORGED_NOT_HEX"},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "stdout_sha256": "c" * 64},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "artifact_sha256": "d" * 64},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": True},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": float("nan")},
        {"kind": "managed_run", "run_id": "r_valid_1", "status": "completed", "evidence_status": "approved", "exit_code": 0, "metric": 0.5},
        {
            "kind": "managed_run", "run_id": "r_valid_1", "status": "completed",
            "evidence_status": "recorded", "exit_code": 0, "metric": 0.5,
            "stdout_sha256": real_stdout_sha.upper(), "artifact_sha256": real_art_sha.upper(),
            "forged_extra": "strip_me",
        },
    ]
    kept_kvasir = mod._filter_embedded_receipts(raw_receipts, valid_verdict_ids=set(), project=kproj)
    assert kept_kvasir == [{
        "kind": "managed_run",
        "run_id": "r_valid_1",
        "status": "completed",
        "evidence_status": "recorded",
        "exit_code": 0,
        "stdout_sha256": real_stdout_sha,
        "artifact_sha256": real_art_sha,
        "metric": 0.5,
    }]
    uninit = tmp_path / "uninit_filter_proj"
    uninit.mkdir()
    uninit_receipts = [
        {"kind": "managed_run", "run_id": "r_bad_ev", "status": "completed", "evidence_status": "bogus", "exit_code": 0, "metric": 0.5},
        {"kind": "managed_run", "run_id": "r_bad_hex", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "stdout_sha256": "not-hex"},
        {"kind": "managed_run", "run_id": "r_bad_bool", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": False},
        {"kind": "managed_run", "run_id": "r_bad_inf", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": float("inf")},
        {"kind": "managed_run", "run_id": "r_ok_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 0.99, "extra": "drop"},
        {"kind": "managed_run", "run_id": "r_ok_2", "status": "completed", "evidence_status": "verified", "exit_code": 0, "stdout_sha256": real_stdout_sha.upper()},
    ]
    kept_uninit = mod._filter_embedded_receipts(uninit_receipts, valid_verdict_ids=set(), project=uninit)
    assert kept_uninit == [
        {"kind": "managed_run", "run_id": "r_ok_1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 0.99},
        {"kind": "managed_run", "run_id": "r_ok_2", "status": "completed", "evidence_status": "verified", "exit_code": 0, "stdout_sha256": real_stdout_sha},
    ]


def test_r5_check_report_reconcile_fail_closed_and_normalize_claims_dep_supersedes(tmp_path):
    mod = _load_ponder_workflow()

    weaker_pass, w1 = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "pass",
            "repair_kind": "none",
            "rationale": "Stage-1 rejection report passed audit.",
            "findings": [],
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "revise", "repair_kind": "research"},
    )
    assert weaker_pass["confirmation_status"] == "confirmed"
    assert weaker_pass["verdict"] == "revise"
    assert weaker_pass["repair_kind"] == "research"
    assert any("fail_closed_confirmed_adopted_stage1" in w for w in w1)

    omitted_rk, w2 = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "revise",
            "rationale": "Stage-1 rejection confirmed.",
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "revise", "repair_kind": "research"},
    )
    assert omitted_rk["confirmation_status"] == "confirmed"
    assert omitted_rk["verdict"] == "revise"
    assert omitted_rk["repair_kind"] == "research"
    assert any("fail_closed_confirmed_adopted_stage1" in w for w in w2)

    stricter_rk, w3 = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "revise",
            "repair_kind": "research",
            "rationale": "Needs deeper research.",
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "revise", "repair_kind": "presentation"},
    )
    assert stricter_rk["confirmation_status"] == "needs_correction"
    assert stricter_rk["verdict"] == "revise"
    assert stricter_rk["repair_kind"] == "research"
    assert "fail_closed_confirmed_disagrees_with_stage1" in w3

    mixed_a, wa = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "revise",
            "repair_kind": "presentation",
            "rationale": "Draft must be revised.",
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "inconclusive", "repair_kind": "research"},
    )
    assert mixed_a["confirmation_status"] == "needs_correction"
    assert mixed_a["verdict"] == "revise"
    assert mixed_a["repair_kind"] == "research"
    assert "fail_closed_confirmed_disagrees_with_stage1" in wa

    mixed_b, wb = mod._reconcile_verdict(
        {
            "confirmation_status": "confirmed",
            "verdict": "inconclusive",
            "repair_kind": "research",
            "rationale": "Needs research.",
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "revise", "repair_kind": "presentation"},
    )
    assert mixed_b["confirmation_status"] == "needs_correction"
    assert mixed_b["verdict"] == "revise"
    assert mixed_b["repair_kind"] == "research"
    assert "fail_closed_confirmed_disagrees_with_stage1" in wb

    explicit_overturn, wo = mod._reconcile_verdict(
        {
            "confirmation_status": "needs_correction",
            "verdict": "pass",
            "repair_kind": "none",
            "rationale": "Stage-1 objection was a false positive.",
            "confirmed_claim_ids": ["C1"],
        },
        None,
        mode="check_report",
        registered_claim_ids={"C1"},
        stage1_verdict={"verdict": "revise", "repair_kind": "research"},
    )
    assert explicit_overturn["confirmation_status"] == "needs_correction"
    assert explicit_overturn["verdict"] == "pass"
    assert explicit_overturn["repair_kind"] == "none"
    assert not wo

    norm = mod._normalize_claims(
        [
            {"claim_id": "N1", "statement": "Base N1.", "evidence_kind": "analytical"},
            {"claim_id": "N2", "statement": "Depends N1.", "evidence_kind": "analytical", "depends_on": ["N1"]},
            {"claim_id": "N3", "statement": "Bad direct sup.", "evidence_kind": "analytical", "depends_on": ["N1"], "supersedes": ["N1"]},
            {"claim_id": "N4", "statement": "Bad trans sup.", "evidence_kind": "analytical", "depends_on": ["N2"], "supersedes": ["N1"]},
        ],
        default_report_id="rep1",
        default_board_task_id="b1",
        default_origins=[],
        valid_board_ids={"b1"},
        valid_report_ids={"rep1"},
        valid_claim_ids=set(),
        existing_claims={},
    )
    norm_by_id = {c["claim_id"]: c for c in norm}
    assert "supersedes" not in norm_by_id["N3"]
    assert "supersedes" not in norm_by_id["N4"]

    project = tmp_path / "ponder-r5-stage2-failclosed"
    state_dir, opened = _open_ponder_run(project, goal="Verify confirmed Stage-2 cannot fail open", effort="max")
    run_id = opened["run_id"]
    coord_step = 0

    def mock_agent(*, prompt, schema, role, type_name, workspace, model):
        nonlocal coord_step

        async def _run():
            nonlocal coord_step
            if role == "Wave 0 Planner":
                return {"tasks": [{"description": "Prove C1"}]}
            if role.startswith("Coordinator"):
                coord_step += 1
                st = _delphi_call(project, state_dir, {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
                bid = st["task_board"][0]["id"]
                if coord_step == 1:
                    return {
                        "action": "dispatch_wave",
                        "tasks": [{"agent": "w1", "prompt": "Prove C1", "task_ids": [bid]}],
                    }
                if coord_step == 2:
                    return {
                        "action": "draft_and_verify",
                        "board_updates": [{"id": bid, "resolution": "resolved"}],
                    }
                return {"action": "dispatch_wave", "tasks": [{"agent": "w2", "prompt": "Repair C1", "task_ids": [bid]}]}
            if role == "W1 w1":
                return {
                    "summary": "Initial C1",
                    "body": "# W1\nClaim C1.",
                    "claims_extracted": [{"claim_id": "C1", "statement": "Base theorem C1.", "evidence_kind": "analytical"}],
                }
            if role.endswith("Synthesizer"):
                return {"summary": "Draft", "draft_markdown": "# Draft\nClaims C1.\n"}
            if role.endswith("Final Verifier"):
                return {
                    "verdict": "revise",
                    "repair_kind": "research",
                    "rationale": "C1 refuted by counterexample.",
                    "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample"}],
                }
            if role.endswith("Report Checker"):
                return {
                    "confirmation_status": "confirmed",
                    "verdict": "pass",
                    "repair_kind": "none",
                    "rationale": "Stage-1 rejection report passed audit.",
                    "findings": [],
                }
            raise AssertionError(f"Unexpected role: {role}")

        return _MockHandle(_run(), f"r5-{role}")

    res = asyncio.run(
        mod.run_ponder_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "max_waves": 1,
                "max_verify_rounds": 1,
                "enable_stage2_check_report": True,
            },
            agent=mock_agent,
            parallel=_mock_parallel,
        )
    )
    assert res["ok"] is True
    assert res["status"] == "partial"
    assert res["reason"] == "budget_exhausted_during_research_repair"
    st_end = _delphi_call(project, state_dir, {"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
    assert st_end["claims_summary"]["needs_research_repair"] is True
    assert st_end["claims_summary"]["claim_counts"].get("revoked") == 1
