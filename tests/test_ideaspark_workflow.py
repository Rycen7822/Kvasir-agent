"""End-to-end deterministic tests for Delphi Idea-Spark AGY workflow automation."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DELPHI_CLI = ROOT / "delphi" / "cli.py"
IDEASPARK_PY = ROOT / "delphi" / "idea-spark" / "ideaspark_workflow.py"
IDEASPARK_WF = ROOT / "delphi" / "idea-spark" / "ideaspark_workflow.wf"
OUTPUT_PATH_RE = re.compile(r"Write the complete research report to (\S+?)\.(?:\s|$)")


def _load_ideaspark_wf() -> Any:
    key = "_test_ideaspark_workflow_mod"
    spec = importlib.util.spec_from_file_location(key, IDEASPARK_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _cli_call(project: Path, req: dict[str, Any]) -> dict[str, Any]:
    state_dir = project / ".kvasir" / "delphi"
    call_file = project / f".tmp_call_{req.get('action', 'x')}_{abs(hash(json.dumps(req, sort_keys=True)))}.json"
    call_file.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
    try:
        proc = subprocess.run(
            [sys.executable, str(DELPHI_CLI), "--state-dir", str(state_dir), "call", "--json-file", str(call_file)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.stdout.strip(), f"Empty stdout; stderr={proc.stderr}"
        return json.loads(proc.stdout)
    finally:
        call_file.unlink(missing_ok=True)


def _open_room(project: Path, mode: str, goal: str, req_id: str) -> dict[str, Any]:
    project.mkdir(parents=True, exist_ok=True)
    res = _cli_call(
        project,
        {
            "project": str(project),
            "workflow": "idea_spark",
            "action": "open",
            "goal": goal,
            "mode": mode,
            "request_id": req_id,
        },
    )
    assert res["ok"] is True, res
    return res


def _db_links(project: Path, room_id: str) -> list[tuple[str, str, str]]:
    db_path = project / ".kvasir" / "delphi" / "idea-spark" / "idea_spark.sqlite3"
    with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "select source_artifact_id, relation, target_artifact_id from artifact_links where room_id = ? order by link_id",
            (room_id,),
        ).fetchall()
    return [(str(a), str(b), str(c)) for a, b, c in rows]


def _extract_output_path(prompt: str) -> Path | None:
    match = OUTPUT_PATH_RE.search(prompt)
    return Path(match.group(1)) if match else None


async def _mock_parallel(items: list[Any], fn: Any) -> list[Any]:
    return list(await asyncio.gather(*[fn(item) for item in items]))


def test_ideaspark_workflow_stdlib_only_wf_syntax_and_open_contract(tmp_path):
    stdlib = sys.stdlib_module_names
    src = IDEASPARK_PY.read_text(encoding="utf-8")
    assert ("/" + "home/") not in src
    tree = ast.parse(src, filename=str(IDEASPARK_PY))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in stdlib, f"Non-stdlib import {alias.name!r}"
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            assert node.module.split(".")[0] in stdlib, f"Non-stdlib import {node.module!r}"

    wf_src = IDEASPARK_WF.read_text(encoding="utf-8")
    compile(wf_src, str(IDEASPARK_WF), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    project = tmp_path / "open-contract"
    opened = _open_room(project, "breadth_exploration", "Explore orthogonal sparse attention ideas", "req_open_1")
    assert opened["workflow_script_path"] == str(IDEASPARK_WF)
    assert Path(opened["workflow_script_path"]).is_file()
    assert opened["workflow_args"] == {
        "kvasir_root": str(ROOT),
        "project": str(project.resolve()),
        "room_id": opened["room_id"],
        "mode": "breadth_exploration",
    }
    status = _cli_call(
        project,
        {"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": opened["room_id"]},
    )
    assert status["ok"] is True
    assert status["artifacts"] == []
    assert status["is_terminal"] is False


def test_open_discussion_origin_folding_r15_audit_fallback_and_hard_guard(tmp_path):
    wf = _load_ideaspark_wf()
    project = tmp_path / "open-disc-proj"
    opened = _open_room(project, "open_discussion", "Evaluate reversible token routing", "req_od_1")
    seed_file = tmp_path / "seed_idea.md"
    seed_file.write_text("# Reversible Token Routing\n\nRoute tokens with zero extra parameters.\n", encoding="utf-8")

    calls: list[dict[str, Any]] = []
    role_paths: dict[str, str] = {}

    async def mock_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert workspace == "inherit"
        assert isinstance(schema, dict)
        calls.append({"role": role, "model": model, "prompt": prompt})
        out_path = _extract_output_path(prompt)
        if out_path is not None:
            role_paths[role] = str(out_path)

        if role == "r1 PriorArtBreaker":
            if out_path is not None:
                out_path.write_text("# PriorArtBreaker r1\n\nFound shared origin + lone alias scoop.\n", encoding="utf-8")
            return {
                "has_blocking_objection": True,
                "defect_classes": ["impossibility"],
                "primary_origins": ["arxiv:2401.00001", "lone-alias-scoop-1999"],
                "blocking_objections": ["Exact single-primitive scoop in 1999 alias literature"],
                "summary": "Blocking lone-origin alias scoop plus shared prior art.",
            }
        if role == "r1 FeasibilityBreaker":
            return {
                "has_blocking_objection": False,
                "defect_classes": ["regime"],
                "primary_origins": ["arxiv:2401.00001"],
                "summary": "Shared-origin memory note (testing write-failure fallback).",
                "body": "# FeasibilityBreaker r1 Fallback\n\nBody persisted via write-failure fallback.",
            }
        if role == "r1 SkepticalAC":
            if out_path is not None:
                out_path.write_text("# SkepticalAC r1\n\nMinor regime clarity note.\n", encoding="utf-8")
            return {
                "has_blocking_objection": False,
                "defect_classes": ["regime"],
                "primary_origins": ["arxiv:2401.00001"],
                "summary": "Echoes shared origin.",
            }
        if role == "ObjectionValidator":
            if out_path is not None:
                out_path.write_text("# ObjectionValidation\n\nValidated scoop candidate.\n", encoding="utf-8")
            return {
                "route_rejection_supported": False,
                "feedback_candidates": [
                    {"id": "FB-1", "kind": "diagnosis", "text": "Clarify distinction from 1999 alias mechanism."}
                ],
                "unresolved_needs": ["Verify Theorem 2 in 1999 alias paper"],
                "summary": "1 candidate feedback item extracted.",
            }
        if role == "FeedbackAuditor":
            if out_path is not None:
                out_path.write_text("# FeedbackAudit\n\nDisputed upstream verification -> audit_blocked.\n", encoding="utf-8")
            return {
                "issue_review_assessment": "disputed",
                "route_rejection_upheld": False,
                "bundle_status": "audit_blocked",
                "released_feedback_ids": [],
                "withheld_feedback_ids": ["FB-1"],
                "summary": "Audit blocked due to unverified citation.",
            }
        if role == "AuthorAdvocate":
            assert "[shared-origin echo x2 -> weight 1]" in prompt
            assert "lone-alias-scoop-1999" not in prompt
            assert "[BLOCKING]" not in prompt
            assert role_paths["r1 PriorArtBreaker"] not in prompt
            assert role_paths["ObjectionValidator"] not in prompt
            assert role_paths["FeedbackAuditor"] not in prompt
            assert role_paths["r1 FeasibilityBreaker"] in prompt
            assert role_paths["r1 SkepticalAC"] in prompt
            if out_path is not None:
                out_path.write_text("# AuthorAdvocate r2\n\nNon-bloating scope clarification.\n", encoding="utf-8")
            return {"summary": "Answered regime notes without adding modules."}
        if role.startswith("r3 "):
            assert "[shared-origin echo x3 -> weight 1]" in prompt
            assert "lone-alias-scoop-1999" in prompt
            assert prompt.index("lone-alias-scoop-1999") < prompt.index("[shared-origin echo x3 -> weight 1]")
            assert role_paths["r1 PriorArtBreaker"] in prompt
            assert role_paths["ObjectionValidator"] in prompt
            assert role_paths["FeedbackAuditor"] in prompt
            if out_path is not None:
                out_path.write_text(f"# {role}\n\nRe-review complete, zero bloat.\n", encoding="utf-8")
            return {
                "resolved_issues": ["regime clarity"],
                "unresolved_issues": ["Verify Theorem 2 in 1999 alias paper"],
                "bloat_prune_items": [],
                "coverage_complete": True,
                "recommended_verdict": "supported_local_repair",
                "summary": "Re-review completed.",
            }
        if role == "Gatekeeper":
            assert "[shared-origin echo x3 -> weight 1]" in prompt
            assert "lone-alias-scoop-1999" in prompt
            assert prompt.index("lone-alias-scoop-1999") < prompt.index("[shared-origin echo x3 -> weight 1]")
            if out_path is not None:
                out_path.write_text("# Gatekeeper r4\n\nAttempting accepted decision.\n", encoding="utf-8")
            return {
                "gate_type": "overall",
                "decision": "accepted",
                "rationale": "Looks good overall.",
                "coverage_complete": True,
                "summary": "Proposes accepted.",
            }
        raise AssertionError(f"Unexpected role: {role}")

    res = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "seed_idea_path": str(seed_file),
                "reviewers": ["PriorArtBreaker", "FeasibilityBreaker", "SkepticalAC"],
                "model_tiers": {"reviewer": "flash", "auditor": "pro", "gatekeeper": "inherit"},
                "auto_close_gate": True,
            },
            agent=mock_agent,
            parallel=_mock_parallel,
            phase=lambda _p: None,
            log=lambda *_a: None,
            conversation_id="conv-od",
            step_index=1,
        )
    )

    assert res["ok"] is True
    assert res["r1_5_ran"] is True
    assert res["raw_decision"] == "accepted"
    assert res["decision"] == "needs_more_evidence"
    assert res["gate_downgraded"] is True
    assert len(res["audit_blocked_artifact_ids"]) == 1
    assert res["room_closed"] is True
    assert Path(res["handoff_path"]).is_file()

    assert len(res["origin_triage"]["shared_echoes"]) == 1
    assert res["origin_triage"]["shared_echoes"][0]["count"] == 3
    assert res["origin_triage"]["lone_origins"][0]["origin"] == "lone-alias-scoop-1999"

    models_by_role = {c["role"]: c["model"] for c in calls}
    assert models_by_role["r1 PriorArtBreaker"] == "flash"
    assert models_by_role["ObjectionValidator"] == "pro"
    assert models_by_role["FeedbackAuditor"] == "pro"
    assert models_by_role["Gatekeeper"] == "inherit"

    links = _db_links(project, opened["room_id"])
    rels = {rel for _, rel, _ in links}
    assert {"aliases", "validates", "audits"}.issubset(rels)

    status = _cli_call(
        project,
        {"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": opened["room_id"]},
    )
    assert status["is_terminal"] is True
    assert status["status"] == "gated"
    assert status["latest_gate"]["decision"] == "needs_more_evidence"

    project2 = tmp_path / "open-disc-noclose"
    opened2 = _open_room(project2, "open_discussion", "Coverage incomplete test", "req_od_2")

    async def mock_agent_cov(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert workspace == "inherit" and isinstance(schema, dict) and model
        if role.startswith("r1 "):
            return {"has_blocking_objection": False, "primary_origins": ["o1"], "summary": "ok", "body": f"# {role}\n\nNote."}
        if role == "AuthorAdvocate":
            return {"summary": "rebuttal", "body": "# Rebuttal\n\nClarified."}
        if role.startswith("r3 "):
            return {"coverage_complete": False, "summary": "missing search", "body": "# r3\n\nIncomplete coverage."}
        if role == "Gatekeeper":
            return {"decision": "accepted", "rationale": "Accept anyway", "coverage_complete": True, "body": "# GK\n\nAccept."}
        raise AssertionError(role)

    res2 = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened2["workflow_args"],
                "python": sys.executable,
                "reviewers": ["PriorArtBreaker"],
                "auto_close_gate": False,
            },
            agent=mock_agent_cov,
            parallel=_mock_parallel,
        )
    )
    assert res2["room_closed"] is False
    assert res2["coverage_complete"] is False
    assert res2["gate_downgraded"] is True
    assert res2["decision"] == "needs_more_evidence"
    status2 = _cli_call(
        project2,
        {"project": str(project2), "workflow": "idea_spark", "action": "status", "room_id": opened2["room_id"]},
    )
    assert status2["is_terminal"] is False
    assert status2["status"] == "open"


def test_breadth_exploration_planner_bloat_trim_blind_swap_polish_and_finish(tmp_path):
    wf = _load_ideaspark_wf()
    project = tmp_path / "breadth-proj"
    opened = _open_room(project, "breadth_exploration", "Sub-quadratic kv-cache compression", "req_br_1")

    reviewer_prompts: list[tuple[str, str]] = []
    trim_calls: list[str] = []
    polish_calls: list[str] = []

    async def mock_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert workspace == "inherit" and isinstance(schema, dict) and model
        out_path = _extract_output_path(prompt)

        if role == "BreadthPlanner":
            return {
                "obvious_blacklist": [f"Obvious tweak {i}" for i in range(1, 11)],
                "seeds": [
                    {"id": "s1", "track": "A", "direction": "Drop positional cache keys", "op_type": "Bridge/Synthesis"},
                    {"id": "s2", "track": "B", "direction": "Quantize residual norms", "op_type": "Synthesis/Integrate"},
                    {"id": "s3", "track": "A", "direction": "Decouple value eviction", "op_type": "decouple"},
                    {"id": "s4", "track": "B", "direction": "Diagnostic cache entropy probe", "op_type": "diagnostic"},
                ],
            }
        if role.startswith("Ideator ") and "Trim" not in role:
            if role.startswith("Ideator 1"):
                text = (
                    "# Track A Idea 1\n\nTrack A | seed-1\n\n"
                    "Core mechanism with forbidden display math:\n\n$$K' = W_k X$$\n\n"
                    "Hard case: breaks baseline on long retrieval.\n"
                )
            else:
                text = (
                    f"# {role}\n\nTrack B | seed\n\n"
                    "Concise math-free mechanism. Hard case: adversarial long-context needle fails baseline.\n"
                )
            if out_path is not None:
                out_path.write_text(text, encoding="utf-8")
            return {"summary": f"Generated {role}"}
        if "Subtractive Trim" in role:
            trim_calls.append(role)
            if out_path is not None:
                out_path.write_text(
                    "# Trimmed Idea 1\n\nMath-free single mechanism removing positional keys. "
                    "Hard case: fails when positional ordering dominates.\n",
                    encoding="utf-8",
                )
            return {"summary": "Trimmed display equation"}
        if role.startswith("BreadthReviewer "):
            reviewer_prompts.append((role, prompt))
            is_x = "Order X" in role
            if out_path is not None:
                out_path.write_text(f"# {role}\n\nBlind pairwise review.\n", encoding="utf-8")
            return {
                "card_evaluations": [
                    {"card_id": "Card-1", "provisional_tier": "Tier 1", "parsimony": 3},
                    {"card_id": "Card-2", "provisional_tier": "Tier 1", "parsimony": 2},
                    {"card_id": "Card-3", "provisional_tier": "Tier 2", "parsimony": 2},
                    {"card_id": "Card-4", "provisional_tier": "Tier 3", "parsimony": 0, "layer1_eliminate": True},
                ],
                "pairwise_comparisons": [
                    {"card_a": "Card-1", "card_b": "Card-2", "winner": "A"},
                    {"card_a": "Card-1", "card_b": "Card-3", "winner": "A"},
                    {"card_a": "Card-2", "card_b": "Card-3", "winner": "A" if is_x else "B"},
                ],
                "bottom_half_discards": ["Card-4"],
                "summary": f"Completed {role}",
            }
        if role == "BreadthAdjudicator":
            assert "Swap-consistent: 2/3" in prompt
            assert "Card-2 vs Card-3" in prompt
            return {
                "tier1_card_ids": ["Card-1", "Card-2"],
                "tier2_card_ids": ["Card-2", "Card-3"],
                "tier3_card_ids": ["Card-4"],
                "polish_targets": [
                    {"card_id": "Card-1", "target_dimension": "parsimony", "prune_instruction": "PRUNE secondary heuristic"},
                    {"card_id": "Card-2", "target_dimension": "clarity", "prune_instruction": "Should be capped by max_polish_cards=1"},
                ],
                "clusters": [
                    {"cluster_name": "Key-Eviction", "card_ids": ["Card-1", "Card-3"], "distilled_lesson": "Keep eviction math-free"},
                    {"cluster_name": "Norm-Quantization", "card_ids": ["Card-2", "Card-4"], "distilled_lesson": "Avoid wrapper stacking"},
                ],
                "rationale": "Card-1 and Card-2 lead swap-consistently.",
            }
        if role.startswith("Subtractive Polish"):
            polish_calls.append(role)
            if out_path is not None:
                out_path.write_text("# Polished Card-1\n\nPRUNE applied; crisp single mechanism and hard case.\n", encoding="utf-8")
            return {"summary": "Polished via PRUNE"}
        if role == "PortfolioWriter":
            if out_path is not None:
                out_path.write_text("# Final IdeaPortfolio\n\nLinked Tier 1, Tier 2, Tier 3 cards.\n", encoding="utf-8")
            return {"summary": "Assembled IdeaPortfolio"}
        raise AssertionError(f"Unexpected role: {role}")

    res = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "candidate_count": 4,
                "max_polish_cards": 1,
                "reviewer_count": 2,
            },
            agent=mock_agent,
            parallel=_mock_parallel,
        )
    )

    assert res["ok"] is True
    assert res["status"] == "completed"
    assert len(res["obvious_blacklist"]) == 10
    bridge_count = sum(1 for s in res["seeds"] if wf._BRIDGE_OP_RE.search(s["op_type"]))
    assert bridge_count <= 1
    assert res["bloat_rewrites_run"] == 1
    assert len(trim_calls) == 1
    assert len(polish_calls) == 1

    assert res["order_y"] == list(reversed(res["order_x"]))
    assert Path(res["anonymization_map_path"]).is_file()
    anon_map = json.loads(Path(res["anonymization_map_path"]).read_text(encoding="utf-8"))
    assert len(reviewer_prompts) == 2
    for _r_name, r_prompt in reviewer_prompts:
        assert "anonymization_map.json" not in r_prompt
        for meta in anon_map.values():
            assert meta["artifact_id"] not in r_prompt
            assert meta["seed_id"] not in r_prompt

    assert res["swap_consistency"]["total_pairs"] == 3
    assert res["swap_consistency"]["consistent_pairs"] == 2
    assert len(res["swap_consistency"]["flipped_pairs"]) == 1

    t1 = set(res["selected_candidate_artifact_ids"])
    t2 = set(res["uncertain_candidate_artifact_ids"])
    t3 = set(res["eliminated_candidate_artifact_ids"])
    assert t1 and t1.isdisjoint(t2) and t1.isdisjoint(t3) and t2.isdisjoint(t3)
    assert len(t1 | t2 | t3) == 4
    assert Path(res["handoff_path"]).is_file()

    links = _db_links(project, opened["room_id"])
    evolves_links = [lk for lk in links if lk[1] == "evolves_from"]
    assert len(evolves_links) == 2

    status = _cli_call(
        project,
        {"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": opened["room_id"]},
    )
    assert status["is_terminal"] is True
    assert status["status"] == "completed"


def test_deep_exploration_two_stage_handoff_and_honest_return_stop(tmp_path):
    wf = _load_ideaspark_wf()
    project = tmp_path / "deep-two-stage"
    opened = _open_room(project, "deep_exploration", "Adaptive rank-1 state updates", "req_dp_1")

    async def mock_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert workspace == "inherit" and isinstance(schema, dict) and model
        out_path = _extract_output_path(prompt)

        if role == "GapFinder":
            if out_path is not None:
                out_path.write_text("# GapAnalysis\n\n- G1: Over-parameterized recurrent gating — stakes: memory bottleneck.\n", encoding="utf-8")
            return {
                "gaps": [{"gap_id": "G1", "title": "Over-parameterized gating", "stakes": "memory bottleneck"}],
                "recommended_gap_id": "G1",
                "summary": "Identified G1.",
            }
        if role == "Innovator":
            is_polish = "C2" in prompt or "Component Removal Test" in prompt
            body = (
                "# IdeaCard C2\n\nPolished subtractive rank-1 state update. Hard case: multi-hop associative recall.\n"
                if is_polish
                else "# IdeaCard C1\n\nInitial rank-1 state update. Hard case: multi-hop recall.\n"
            )
            if out_path is not None:
                out_path.write_text(body, encoding="utf-8")
            return {"summary": "Delivered IdeaCard."}
        if role == "Reviewer":
            if "C2" in prompt:
                if out_path is not None:
                    out_path.write_text("# Review C2\n\nClean survive after subtractive polish.\n", encoding="utf-8")
                return {"recommendation": "survive", "has_blocking_objection": False, "summary": "Survives."}
            if out_path is not None:
                out_path.write_text("# Review C1\n\nFlagged blocking scope concern.\n", encoding="utf-8")
            return {
                "recommendation": "reject",
                "has_blocking_objection": True,
                "weakest_dimension": "parsimony",
                "strongest_objection": "Redundant normalization step.",
                "summary": "Recommends reject unless simplified.",
            }
        if role == "ObjectionValidator":
            if out_path is not None:
                out_path.write_text("# Validation\n\nLocal diagnosis valid; route rejection unsupported.\n", encoding="utf-8")
            return {
                "route_rejection_supported": False,
                "feedback_candidates": [
                    {"id": "D1", "kind": "diagnosis", "text": "Remove redundant normalization step via PRUNE."}
                ],
                "summary": "Local repair possible.",
            }
        if role == "FeedbackAuditor":
            if out_path is not None:
                out_path.write_text("# Audit\n\nApproved D1; downgrade reject -> revise.\n", encoding="utf-8")
            return {
                "issue_review_assessment": "upheld",
                "route_rejection_upheld": False,
                "bundle_status": "released",
                "released_feedback_ids": ["D1"],
                "withheld_feedback_ids": [],
                "summary": "Released D1.",
            }
        if role == "ProposalWriter":
            is_rev = "P2" in prompt or "PRUNE removals" in prompt
            body = (
                "# ResearchProposal P2\n\nFixed mechanism preserved; PRUNE completed.\n"
                if is_rev
                else "# ResearchProposal P1\n\nInitial fixed-mechanism blueprint with one extra diagnostic loss.\n"
            )
            if out_path is not None:
                out_path.write_text(body, encoding="utf-8")
            return {"summary": "Delivered proposal."}
        if role == "ProposalAuditor":
            if "Re-audit" in prompt:
                if out_path is not None:
                    out_path.write_text("# ProposalAudit P2\n\nReady for human review.\n", encoding="utf-8")
                return {
                    "recommended_action": "ready_for_human",
                    "coverage_complete": True,
                    "audit_blocked": False,
                    "summary": "Ready.",
                }
            if out_path is not None:
                out_path.write_text("# ProposalAudit P1\n\nPRUNE extra diagnostic loss.\n", encoding="utf-8")
            return {
                "recommended_action": "revise_proposal",
                "coverage_complete": True,
                "audit_blocked": False,
                "approved_diagnoses": ["Diagnostic loss violates fixed-mechanism parsimony."],
                "prune_items": ["Remove auxiliary diagnostic loss"],
                "summary": "Needs 1 PRUNE pass.",
            }
        raise AssertionError(f"Unexpected role: {role}")

    gap_res = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened["workflow_args"], "python": sys.executable},
            agent=mock_agent,
        )
    )
    assert gap_res["stage"] == "gap"
    assert gap_res["completed"] is False
    assert gap_res["gap_artifact_id"]

    s1_res = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "stage": "stage1",
                "selected_gap_artifact_id": gap_res["gap_artifact_id"],
            },
            agent=mock_agent,
        )
    )
    assert s1_res["stage"] == "stage1"
    assert s1_res["completed"] is False
    assert s1_res["revision_count"] == 1
    assert s1_res["locked_ideacard_artifact_id"]

    s2_res = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "stage": "stage2",
                "selected_gap_artifact_id": gap_res["gap_artifact_id"],
                "locked_ideacard_artifact_id": s1_res["locked_ideacard_artifact_id"],
            },
            agent=mock_agent,
        )
    )
    assert s2_res["stage"] == "stage2"
    assert s2_res["status"] == "completed"
    assert s2_res["recommended_action"] == "ready_for_human"
    assert s2_res["proposal_revisions"] == 1
    assert Path(s2_res["handoff_path"]).is_file()

    links = _db_links(project, opened["room_id"])
    rels = {rel for _, rel, _ in links}
    assert {"validates", "audits", "evolves_from"}.issubset(rels)

    project_stop = tmp_path / "deep-honest-stop"
    opened_stop = _open_room(project_stop, "deep_exploration", "Check honest stop on return_to_innovator", "req_dp_2")
    locked_file = tmp_path / "locked_card.md"
    locked_file.write_text("# Locked IdeaCard\n\nSingle mechanism with fixed budget.\n", encoding="utf-8")

    async def mock_stop_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert workspace == "inherit" and isinstance(schema, dict) and model
        if role == "ProposalWriter":
            return {"summary": "Wrote proposal", "body": "# Proposal\n\nExposes core impossibility."}
        if role == "ProposalAuditor":
            return {
                "recommended_action": "return_to_innovator",
                "coverage_complete": True,
                "audit_blocked": False,
                "structural_requirement": "Core linear invariance fails under non-stationary scale.",
                "summary": "Must return to Innovator.",
                "body": "# ProposalAudit\n\nCore impossibility found; return_to_innovator.",
            }
        raise AssertionError(role)

    stop_res = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened_stop["workflow_args"],
                "python": sys.executable,
                "stage": "stage2",
                "locked_ideacard_path": str(locked_file),
            },
            agent=mock_stop_agent,
        )
    )
    assert stop_res["ok"] is True
    assert stop_res["status"] == "stopped"
    assert stop_res["recommended_action"] == "return_to_innovator"
    assert "non-stationary scale" in stop_res["structural_requirement"]
    assert Path(stop_res["handoff_path"]).is_file()
    stop_status = _cli_call(
        project_stop,
        {"project": str(project_stop), "workflow": "idea_spark", "action": "status", "room_id": opened_stop["room_id"]},
    )
    assert stop_status["is_terminal"] is True
    assert stop_status["status"] == "stopped"
    assert stop_status["checkpoint"]["termination_reason"] == "audited_rejection"


def test_wf_prints_structured_json_model_tiers_and_swap_consistency_edge_cases(tmp_path, capsys):
    wf = _load_ideaspark_wf()

    assert wf.resolve_model_tier({"model": "global-model"}, "innovator", "ideator") == "global-model"
    assert wf.resolve_model_tier({"model_tiers": {"default": "tier-default"}}, "PriorArtBreaker", "reviewer") == "tier-default"
    assert wf.resolve_model_tier({"model": "global-model"}, "planner", "reader") == "flash"
    assert wf.resolve_model_tier({"model": "global-model"}, "gatekeeper", "auditor") == "pro"
    assert wf.resolve_model_tier({}, "innovator") == "inherit"

    anon_cards = [
        {"anon_id": "Card-1", "artifact_id": "art_1"},
        {"anon_id": "Card-2", "artifact_id": "art_2"},
        {"anon_id": "Card-3", "artifact_id": "art_3"},
    ]
    empty_swap = wf.compute_swap_consistency(
        {"pairwise_comparisons": [{"card_a": "Unknown-1", "card_b": "Card-1", "winner": "A"}]},
        {"pairwise_comparisons": [{"card_a": "Card-2", "card_b": "Card-3", "winner": "A"}]},
        anon_cards=anon_cards,
    )
    assert empty_swap["total_pairs"] == 0
    assert empty_swap["consistency_ratio"] is None
    assert "0/0 (N/A)" in empty_swap["markdown"]

    multi_swap = wf.compute_swap_consistency(
        {"pairwise_comparisons": [{"card_a": "card-1", "card_b": "Card-2", "winner": "A"}]},
        {"pairwise_comparisons": [{"card_a": "Card-1", "card_b": "card-2", "winner": "A"}]},
        {"pairwise_comparisons": [{"card_a": "CARD-1", "card_b": "CARD-2", "winner": "B"}]},
        anon_cards=anon_cards,
    )
    assert multi_swap["total_pairs"] == 3
    assert multi_swap["consistent_pairs"] == 1
    assert len(multi_swap["flipped_pairs"]) == 2

    wf_src = IDEASPARK_WF.read_text(encoding="utf-8")
    assert "json.dumps(_result" in wf_src

    async def _fake_run(*_a, **_kw):
        return {"ok": True, "next_stage_args": {"stage": "stage1"}, "handoff_path": "/tmp/h.md"}

    async def _exec_wf():
        fake_root = tmp_path / "fake_kvasir"
        fake_py = fake_root / "delphi" / "idea-spark" / "ideaspark_workflow.py"
        fake_py.parent.mkdir(parents=True, exist_ok=True)
        fake_py.write_text(
            "async def run_ideaspark_workflow(*a, **kw):\n"
            "    return {'ok': True, 'next_stage_args': {'stage': 'stage1'}, 'gaps': ['G1']}\n",
            encoding="utf-8",
        )
        ns = {
            "args": {"kvasir_root": str(fake_root)},
            "agent": None,
            "parallel": None,
            "phase": None,
            "log": None,
            "CONVERSATION_ID": "c1",
            "STEP_INDEX": 0,
        }
        code = compile(wf_src, str(IDEASPARK_WF), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        coro = eval(code, ns)
        await coro

    asyncio.run(_exec_wf())
    captured = json.loads(capsys.readouterr().out)
    assert captured == {"ok": True, "next_stage_args": {"stage": "stage1"}, "gaps": ["G1"]}

    try:
        asyncio.run(wf.run_ideaspark_workflow({"kvasir_root": str(ROOT), "project": str(tmp_path), "room_id": "../escape"}, agent=_fake_run))
    except ValueError as exc:
        assert "room_id" in str(exc)
    else:
        raise AssertionError("traversal room_id should fail")


def test_open_discussion_failclosed_guards_resume_isolation_and_string_list_safety(tmp_path):
    wf = _load_ideaspark_wf()
    project = tmp_path / "od-guards"
    opened = _open_room(project, "open_discussion", "Verify fail-closed gates and resume isolation", "req_od_guard")
    seed = tmp_path / "seed.md"
    seed.write_text("# Seed\nCore mechanism.\n", encoding="utf-8")

    r1_prompts: list[str] = []

    async def mock_first_pass(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role.startswith("r1 "):
            r1_prompts.append(prompt)
            return {"has_blocking_objection": True, "primary_origins": ["o1"], "summary": "block", "body": "# r1\nBlock."}
        if role == "ObjectionValidator":
            return {
                "route_rejection_supported": True,
                "feedback_candidates": [{"id": "F1", "text": "Fix core"}],
                "unresolved_needs": "Not-a-list-string",
                "summary": "val",
                "body": "# val\n",
            }
        if role == "FeedbackAuditor":
            return {
                "issue_review_assessment": "partial_unknown",
                "route_rejection_upheld": True,
                "bundle_status": "unexpected_status",
                "released_feedback_ids": ["F1"],
                "unresolved_needs": "Also-a-string",
                "summary": "aud",
                "body": "# aud\n",
            }
        if role == "AuthorAdvocate":
            return {"summary": "r2", "body": "# r2\n"}
        if role.startswith("r3 "):
            return {"unresolved_issues": "SingleStringNotList", "summary": "r3", "body": "# r3\n"}
        if role == "Gatekeeper":
            return {"decision": "rejected", "rationale": "Reject without upheld audit", "summary": "gk", "body": "# gk\n"}
        raise AssertionError(role)

    res1 = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened["workflow_args"], "python": sys.executable, "seed_idea_path": str(seed), "reviewers": ["PriorArtBreaker"], "auto_close_gate": False},
            agent=mock_first_pass,
            parallel=_mock_parallel,
        )
    )
    assert len(res1["audit_blocked_artifact_ids"]) == 1
    assert res1["coverage_complete"] is False
    assert res1["raw_decision"] == "rejected"
    assert res1["decision"] == "needs_more_evidence"
    assert res1["gate_downgraded"] is True
    st1 = _cli_call(project, {"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": opened["room_id"]})
    assert st1["counts"]["open_needs"] == 0

    r1_prompts.clear()

    async def mock_second_pass(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role.startswith("r1 "):
            r1_prompts.append(prompt)
            return {"has_blocking_objection": False, "primary_origins": ["o2"], "summary": "ok", "body": "# r1b\n"}
        if role == "AuthorAdvocate":
            return {"summary": "r2b", "body": "# r2b\n"}
        if role.startswith("r3 "):
            return {"coverage_complete": True, "summary": "r3b", "body": "# r3b\n"}
        if role == "Gatekeeper":
            return {"decision": "rejected", "rationale": "Unaudited reject + false coverage", "coverage_complete": False, "summary": "gkb", "body": "# gkb\n"}
        raise AssertionError(role)

    res2 = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened["workflow_args"], "python": sys.executable, "reviewers": ["PriorArtBreaker"], "auto_close_gate": True},
            agent=mock_second_pass,
            parallel=_mock_parallel,
        )
    )
    assert res2["r1_5_ran"] is False
    assert res2["decision"] == "needs_more_evidence"
    assert res2["gate_downgraded"] is True
    assert res2["coverage_complete"] is False
    assert len(r1_prompts) == 1
    prior_review_ids = [a["artifact_id"] for a in st1["artifacts"] if a["artifact_type"] in {"MetaReview", "Rebuttal", "FeedbackAudit", "ObjectionValidation"}]
    assert prior_review_ids
    for aid in prior_review_ids:
        assert aid not in r1_prompts[0]
    st2 = _cli_call(project, {"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": opened["room_id"]})
    assert st2["checkpoint"]["coverage_complete"] is False
    assert "Coverage complete: False" in Path(res2["handoff_path"]).read_text(encoding="utf-8")


def test_deep_stage1_audit_gates_id_failfast_and_breadth_polish_edge_cases(tmp_path):
    wf = _load_ideaspark_wf()

    proj_blocked = tmp_path / "deep-s1-blocked"
    opened_blocked = _open_room(proj_blocked, "deep_exploration", "C1 audit blocked must halt before Stage 2", "req_s1_blk")
    called_roles: list[str] = []

    async def agent_c1_blocked(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        called_roles.append(role)
        if role == "GapFinder":
            return {"gaps": [{"gap_id": "G1", "title": "Gap"}], "summary": "gap", "body": "# Gap\n"}
        if role == "Innovator":
            return {"summary": "c1", "body": "# C1\nMath-free card. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            return {"recommendation": "reject", "has_blocking_objection": True, "summary": "reject", "body": "# Rev\n"}
        if role == "ObjectionValidator":
            return {"route_rejection_supported": False, "feedback_candidates": [], "summary": "val", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            return {"issue_review_assessment": "disputed", "route_rejection_upheld": False, "bundle_status": "audit_blocked", "released_feedback_ids": [], "summary": "blk", "body": "# Aud\n"}
        raise AssertionError(f"Should not run {role}")

    res_blk = asyncio.run(wf.run_ideaspark_workflow({**opened_blocked["workflow_args"], "python": sys.executable, "stage": "full"}, agent=agent_c1_blocked))
    assert res_blk["status"] == "stopped"
    assert res_blk["stage1_decision"] == "audit_blocked"
    assert res_blk["termination_reason"] == "execution_incomplete"
    assert "ProposalWriter" not in called_roles

    proj_upheld = tmp_path / "deep-s1-upheld"
    opened_upheld = _open_room(proj_upheld, "deep_exploration", "C1 survive+blocking honors route_rejection_upheld", "req_s1_uph")

    async def agent_c1_upheld(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "Innovator":
            return {"summary": "c1", "body": "# C1\nConcise card. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            return {"recommendation": "survive", "has_blocking_objection": True, "summary": "blocking", "body": "# Rev\n"}
        if role == "ObjectionValidator":
            return {"route_rejection_supported": True, "feedback_candidates": [], "summary": "val", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            return {"issue_review_assessment": "upheld", "route_rejection_upheld": True, "bundle_status": "released", "released_feedback_ids": [], "summary": "upheld", "body": "# Aud\n"}
        raise AssertionError(role)

    res_uph = asyncio.run(wf.run_ideaspark_workflow({**opened_upheld["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_c1_upheld))
    assert res_uph["stage1_decision"] == "reject"
    assert res_uph["termination_reason"] == "audited_rejection"

    proj_c2 = tmp_path / "deep-s1-c2"
    opened_c2 = _open_room(proj_c2, "deep_exploration", "C2 reject must audit and halt instead of lock", "req_s1_c2")
    c2_roles: list[str] = []

    async def agent_c2_reject(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        c2_roles.append(role)
        if role == "Innovator":
            return {"summary": "card", "body": "# Card\nConcise card. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            if "C2" in prompt:
                return {"recommendation": "reject", "has_blocking_objection": True, "summary": "c2 reject", "body": "# C2 Rev\n"}
            return {"recommendation": "revise", "has_blocking_objection": False, "summary": "c1 revise", "body": "# C1 Rev\n"}
        if role == "ObjectionValidator":
            return {"route_rejection_supported": False, "feedback_candidates": [{"id": "D2", "text": "Still broken"}], "summary": "val", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            return {"issue_review_assessment": "upheld", "route_rejection_upheld": False, "bundle_status": "released", "released_feedback_ids": ["D2"], "summary": "aud", "body": "# Aud\n"}
        raise AssertionError(role)

    res_c2 = asyncio.run(wf.run_ideaspark_workflow({**opened_c2["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_c2_reject))
    assert "ObjectionValidator" in c2_roles and "FeedbackAuditor" in c2_roles
    assert res_c2["stage1_decision"] == "inconclusive"
    assert res_c2["termination_reason"] == "review_inconclusive"

    st_c2 = _cli_call(proj_c2, {"project": str(proj_c2), "workflow": "idea_spark", "action": "status", "room_id": opened_c2["room_id"]})
    review_art_id = next(a["artifact_id"] for a in st_c2["artifacts"] if a["artifact_type"] == "MetaReview")
    called_failfast = False

    async def failfast_agent(**_kw):
        nonlocal called_failfast
        called_failfast = True
        return {}

    for bad_args in (
        {"stage": "stage1", "selected_gap_artifact_id": "nonexistent_gap"},
        {"stage": "stage1", "selected_gap_artifact_id": review_art_id},
        {"stage": "stage2", "locked_ideacard_artifact_id": "nonexistent_card"},
        {"stage": "stage2", "locked_ideacard_artifact_id": review_art_id},
    ):
        try:
            asyncio.run(wf.run_ideaspark_workflow({**opened_c2["workflow_args"], "python": sys.executable, **bad_args}, agent=failfast_agent))
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad_args}")
    assert called_failfast is False

    override_card = tmp_path / "override_locked.md"
    override_card.write_text("# Override Locked Card\nUNIQUE_OVERRIDE_MARKER_XYZ\n", encoding="utf-8")
    seen_prop_inputs: list[str] = []

    async def stage2_override_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "ProposalWriter":
            seen_prop_inputs.append(prompt)
            return {"summary": "prop", "body": "# Prop\n"}
        if role == "ProposalAuditor":
            return {"recommended_action": "ready_for_human", "coverage_complete": True, "audit_blocked": False, "summary": "ok", "body": "# Aud\n"}
        raise AssertionError(role)

    res_ovr = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_c2["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_path": str(override_card)},
            agent=stage2_override_agent,
        )
    )
    assert res_ovr["status"] == "completed"
    st_ovr = _cli_call(proj_c2, {"project": str(proj_c2), "workflow": "idea_spark", "action": "status", "room_id": opened_c2["room_id"]})
    ovr_card = next(a for a in st_ovr["artifacts"] if a["artifact_id"] == st_ovr["checkpoint"]["active_candidate_artifact_id"])
    assert "UNIQUE_OVERRIDE_MARKER_XYZ" in Path(ovr_card["file_path"]).read_text(encoding="utf-8")

    proj_br = tmp_path / "breadth-polish-edge"
    opened_br = _open_room(proj_br, "breadth_exploration", "Lowercase polish ID and non-dict skip", "req_br_edge")
    polished_called = 0

    async def agent_breadth_edge(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        nonlocal polished_called
        if role.startswith("Ideator "):
            return {"summary": "idea", "body": "# Idea\nConcise math-free idea. Hard case: fails baseline.\n"}
        if role.startswith("BreadthReviewer "):
            return {
                "card_evaluations": [{"card_id": "Card-1", "provisional_tier": "Tier 1"}, {"card_id": "Card-2", "provisional_tier": "Tier 2"}, {"card_id": "Card-3", "provisional_tier": "Tier 3"}],
                "pairwise_comparisons": [{"card_a": "card-1", "card_b": "Card-2", "winner": "A"}],
                "summary": "rev",
                "body": "# Rev\n",
            }
        if role == "BreadthAdjudicator":
            return {
                "tier1_card_ids": ["card-1"],
                "tier2_card_ids": ["card-2"],
                "tier3_card_ids": ["card-3"],
                "polish_targets": ["bad-non-dict-item", {"card_id": "card-1", "target_dimension": "parsimony", "prune_instruction": "PRUNE"}],
                "rationale": "r",
            }
        if role.startswith("Subtractive Polish"):
            polished_called += 1
            return {"summary": "polished", "body": "# Polished\nTrimmed.\n"}
        if role == "PortfolioWriter":
            return {"summary": "port", "body": "# Portfolio\n"}
        raise AssertionError(role)

    res_br = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened_br["workflow_args"],
                "python": sys.executable,
                "seeds": [
                    {"id": "s1", "track": "A", "direction": "d1", "op_type": "replace"},
                    {"id": "s2", "track": "B", "direction": "d2", "op_type": "decouple"},
                    {"id": "s3", "track": "A", "direction": "d3", "op_type": "diagnostic"},
                ],
                "max_polish_cards": 1,
                "reviewer_count": 3,
            },
            agent=agent_breadth_edge,
            parallel=_mock_parallel,
        )
    )
    assert res_br["status"] == "completed"
    assert polished_called == 1
    assert len(res_br["polished_artifact_ids"]) == 1
    assert res_br["swap_consistency"]["total_pairs"] == 3
    assert res_br["swap_consistency"]["consistent_pairs"] == 3


def test_deep_stage2_incomplete_coverage_p1_audit_block_and_unresolved_needs(tmp_path):
    wf = _load_ideaspark_wf()
    locked_file = tmp_path / "locked_stage2.md"
    locked_file.write_text("# Locked IdeaCard\nSingle concise mechanism.\n", encoding="utf-8")

    proj_inc = tmp_path / "deep-s2-incomplete-cov"
    opened_inc = _open_room(proj_inc, "deep_exploration", "Incomplete coverage must stop", "req_s2_inc")

    async def agent_inc(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "ProposalWriter":
            return {"summary": "p1", "body": "# Proposal P1\nFixed mechanism.\n"}
        if role == "ProposalAuditor":
            return {
                "recommended_action": "ready_for_human",
                "coverage_complete": False,
                "audit_blocked": False,
                "summary": "Missing check on primary citation.",
                "body": "# Audit P1\nIncomplete coverage.\n",
            }
        raise AssertionError(role)

    res_inc = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_inc["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_path": str(locked_file)},
            agent=agent_inc,
        )
    )
    assert res_inc["status"] == "stopped"
    assert res_inc["coverage_complete"] is False
    st_inc = _cli_call(proj_inc, {"project": str(proj_inc), "workflow": "idea_spark", "action": "status", "room_id": opened_inc["room_id"]})
    assert st_inc["status"] == "stopped"
    assert st_inc["checkpoint"]["termination_reason"] == "execution_incomplete"

    proj_blk = tmp_path / "deep-s2-p1-blocked"
    opened_blk = _open_room(proj_blk, "deep_exploration", "P1 audit_blocked must halt before P2", "req_s2_blk")
    blk_roles: list[str] = []

    async def agent_p1_blocked(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        blk_roles.append(role)
        if role == "ProposalWriter":
            assert len([r for r in blk_roles if r == "ProposalWriter"]) == 1
            return {"summary": "p1", "body": "# Proposal P1\n"}
        if role == "ProposalAuditor":
            return {
                "recommended_action": "revise_proposal",
                "coverage_complete": True,
                "audit_blocked": True,
                "approved_diagnoses": ["Unverified diagnosis"],
                "unresolved_needs": ["Verify primary bound in Lemma 2"],
                "summary": "Blocked audit.",
                "body": "# Audit P1\nAudit blocked.\n",
            }
        raise AssertionError(role)

    res_blk = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_blk["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_path": str(locked_file)},
            agent=agent_p1_blocked,
        )
    )
    assert res_blk["status"] == "stopped"
    assert res_blk["proposal_revisions"] == 0
    assert len(res_blk["audit_blocked_artifact_ids"]) == 1
    assert blk_roles == ["ProposalWriter", "ProposalAuditor"]
    st_blk = _cli_call(proj_blk, {"project": str(proj_blk), "workflow": "idea_spark", "action": "status", "room_id": opened_blk["room_id"]})
    assert st_blk["status"] == "stopped"
    assert st_blk["checkpoint"]["termination_reason"] == "execution_incomplete"
    assert st_blk["counts"]["open_needs"] == 1

    proj_needs = tmp_path / "deep-s2-needs"
    opened_needs = _open_room(proj_needs, "deep_exploration", "Persist P1 and P2 unresolved_needs", "req_s2_needs")
    aud_count = 0

    async def agent_p1_p2_needs(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        nonlocal aud_count
        if role == "ProposalWriter":
            return {"summary": "prop", "body": "# Proposal\n"}
        if role == "ProposalAuditor":
            aud_count += 1
            if aud_count == 1:
                return {
                    "recommended_action": "revise_proposal",
                    "coverage_complete": True,
                    "audit_blocked": False,
                    "approved_diagnoses": ["Prune auxiliary term"],
                    "unresolved_needs": ["Check P1 memory assumption"],
                    "summary": "revise",
                    "body": "# Audit P1\n",
                }
            return {
                "recommended_action": "ready_for_human",
                "coverage_complete": True,
                "audit_blocked": False,
                "unresolved_needs": ["Check P2 dataset license"],
                "summary": "ready",
                "body": "# Audit P2\n",
            }
        raise AssertionError(role)

    res_needs = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_needs["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_path": str(locked_file)},
            agent=agent_p1_p2_needs,
        )
    )
    assert res_needs["status"] == "completed"
    assert res_needs["proposal_revisions"] == 1
    st_needs = _cli_call(proj_needs, {"project": str(proj_needs), "workflow": "idea_spark", "action": "status", "room_id": opened_needs["room_id"]})
    assert st_needs["counts"]["open_needs"] == 2


def test_deep_stage1_withheld_objection_not_leaked_to_innovator_c2(tmp_path):
    wf = _load_ideaspark_wf()
    project = tmp_path / "deep-s1-no-leak"
    opened = _open_room(project, "deep_exploration", "Do not leak withheld objections to polish pass", "req_s1_noleak")
    innovator_prompts: list[str] = []
    reviewer_prompts: list[str] = []
    withheld_paths: list[str] = []
    reviewer_calls = 0

    async def mock_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        nonlocal reviewer_calls
        out_path = _extract_output_path(prompt)
        if role == "Innovator":
            innovator_prompts.append(prompt)
            return {"summary": "card", "body": "# Card\nConcise math-free mechanism. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            reviewer_calls += 1
            reviewer_prompts.append(prompt)
            if reviewer_calls == 2:
                return {"recommendation": "survive", "has_blocking_objection": False, "summary": "survives", "body": "# C2 Rev\n"}
            if out_path is not None:
                withheld_paths.append(str(out_path))
            return {
                "recommendation": "revise",
                "has_blocking_objection": True,
                "weakest_dimension": "clarity",
                "strongest_objection": "WITHHELD_RAW_OBJECTION_SENTINEL_999",
                "summary": "revise",
                "body": "# C1 Rev\nWITHHELD_RAW_OBJECTION_SENTINEL_999\n",
            }
        if role == "ObjectionValidator":
            if out_path is not None:
                withheld_paths.append(str(out_path))
            return {"route_rejection_supported": False, "feedback_candidates": [], "summary": "dropped", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            if out_path is not None:
                withheld_paths.append(str(out_path))
            return {
                "issue_review_assessment": "upheld",
                "route_rejection_upheld": False,
                "bundle_status": "released",
                "released_feedback_ids": [],
                "withheld_feedback_ids": [],
                "summary": "released empty",
                "body": "# Aud\n",
            }
        raise AssertionError(role)

    res = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened["workflow_args"], "python": sys.executable, "stage": "stage1"},
            agent=mock_agent,
        )
    )
    assert res["stage"] == "stage1"
    assert res["revision_count"] == 1
    assert len(innovator_prompts) == 2
    assert len(withheld_paths) == 3
    assert "WITHHELD_RAW_OBJECTION_SENTINEL_999" not in innovator_prompts[1]
    assert "Weakest dimension: clarity" in innovator_prompts[1]
    for path in withheld_paths:
        assert path not in innovator_prompts[1]
        assert path in reviewer_prompts[1]


def test_deep_stage2_guards_regen_audit_reset_and_mode_mismatch(tmp_path):
    wf = _load_ideaspark_wf()
    spawned = False

    async def never_spawn(**_kw: Any) -> Any:
        nonlocal spawned
        spawned = True
        return {}

    proj_mismatch = tmp_path / "mode-mismatch"
    opened_mismatch = _open_room(proj_mismatch, "deep_exploration", "Mode mismatch fail fast", "req_mm")
    try:
        asyncio.run(
            wf.run_ideaspark_workflow(
                {**opened_mismatch["workflow_args"], "mode": "breadth_exploration", "python": sys.executable},
                agent=never_spawn,
            )
        )
    except ValueError as exc:
        assert "Mode mismatch" in str(exc)
    else:
        raise AssertionError("Expected ValueError on workflow mode mismatch")
    assert spawned is False

    proj_rej = tmp_path / "stage1-rejected"
    opened_rej = _open_room(proj_rej, "deep_exploration", "Rejected stage1 cannot auto-promote to stage2", "req_rej")

    async def agent_reject(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "Innovator":
            return {"summary": "c1", "body": "# C1\nConcise idea. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            return {"recommendation": "reject", "has_blocking_objection": True, "summary": "reject", "body": "# Rev\n"}
        if role == "ObjectionValidator":
            return {"route_rejection_supported": True, "feedback_candidates": [], "summary": "val", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            return {"issue_review_assessment": "upheld", "route_rejection_upheld": True, "bundle_status": "released", "released_feedback_ids": [], "summary": "upheld", "body": "# Aud\n"}
        raise AssertionError(role)

    rej_res = asyncio.run(wf.run_ideaspark_workflow({**opened_rej["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_reject))
    assert rej_res["stage1_decision"] == "reject"
    try:
        asyncio.run(wf.run_ideaspark_workflow({**opened_rej["workflow_args"], "python": sys.executable, "stage": "stage2"}, agent=never_spawn))
    except RuntimeError as exc:
        assert "stage1_rejected" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError promoting stage1_rejected to stage2")
    assert spawned is False

    proj_regen = tmp_path / "stage1-regen"
    opened_regen = _open_room(proj_regen, "deep_exploration", "Regen clears stale audit_blocked_ids", "req_regen")

    async def agent_audit_blocked(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "Innovator":
            return {"summary": "c1", "body": "# C1\nConcise idea. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            return {"recommendation": "reject", "has_blocking_objection": True, "summary": "reject", "body": "# Rev\n"}
        if role == "ObjectionValidator":
            return {"route_rejection_supported": False, "feedback_candidates": [], "summary": "val", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            return {"issue_review_assessment": "disputed", "route_rejection_upheld": False, "bundle_status": "audit_blocked", "released_feedback_ids": [], "summary": "blk", "body": "# Aud\n"}
        raise AssertionError(role)

    blk_res = asyncio.run(wf.run_ideaspark_workflow({**opened_regen["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_audit_blocked))
    assert blk_res["stage1_decision"] == "audit_blocked"
    assert len(blk_res["audit_blocked_artifact_ids"]) == 1
    try:
        asyncio.run(wf.run_ideaspark_workflow({**opened_regen["workflow_args"], "python": sys.executable, "stage": "stage2"}, agent=never_spawn))
    except RuntimeError as exc:
        assert "stage1_halted" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError promoting stage1_halted to stage2")
    assert spawned is False

    async def agent_clean_pass(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "Innovator":
            return {"summary": "c1-regen", "body": "# C1 Regen\nFresh clean card. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            return {"recommendation": "survive", "has_blocking_objection": False, "summary": "survive", "body": "# Rev\n"}
        if role == "ProposalWriter":
            return {"summary": "p1", "body": "# Proposal P1\nFixed mechanism.\n"}
        if role == "ProposalAuditor":
            return {"recommended_action": "ready_for_human", "coverage_complete": True, "audit_blocked": False, "summary": "ready", "body": "# Audit\n"}
        raise AssertionError(role)

    regen_s1 = asyncio.run(wf.run_ideaspark_workflow({**opened_regen["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_clean_pass))
    assert regen_s1["audit_blocked_artifact_ids"] == []
    locked_path = Path(regen_s1["locked_ideacard_file_path"])
    saved_body = locked_path.read_text(encoding="utf-8")
    locked_path.unlink()
    try:
        asyncio.run(wf.run_ideaspark_workflow({**opened_regen["workflow_args"], "python": sys.executable, "stage": "stage2"}, agent=never_spawn))
    except RuntimeError as exc:
        assert "no readable file_path" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError when locked card file is missing")
    assert spawned is False

    locked_path.write_text(saved_body, encoding="utf-8")
    regen_s2 = asyncio.run(wf.run_ideaspark_workflow({**opened_regen["workflow_args"], "python": sys.executable, "stage": "stage2"}, agent=agent_clean_pass))
    assert regen_s2["status"] == "completed"
    assert regen_s2["audit_blocked_artifact_ids"] == []


def test_ideaspark_workflow_resolves_state_dir_arg_and_delphi_home(tmp_path, monkeypatch):
    wf = _load_ideaspark_wf()

    def _open_with_state_dir(project: Path, state_dir: Path, req_id: str) -> dict[str, Any]:
        project.mkdir(parents=True, exist_ok=True)
        call_file = tmp_path / f"open_{req_id}.json"
        call_file.write_text(
            json.dumps(
                {
                    "project": str(project),
                    "workflow": "idea_spark",
                    "action": "open",
                    "goal": "Verify custom state_dir and DELPHI_HOME",
                    "mode": "deep_exploration",
                    "request_id": req_id,
                }
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(DELPHI_CLI), "--state-dir", str(state_dir), "call", "--json-file", str(call_file)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        res = json.loads(proc.stdout)
        assert res["ok"] is True, res
        return res

    async def gap_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert role == "GapFinder"
        return {"gaps": [{"gap_id": "G1", "title": "Gap"}], "recommended_gap_id": "G1", "summary": "gap", "body": "# Gap\n"}

    proj1 = tmp_path / "proj_arg_state"
    custom_state = tmp_path / "custom_state_dir"
    wrong_env_state = tmp_path / "wrong_delphi_home"
    opened1 = _open_with_state_dir(proj1, custom_state, "req_state_arg")
    monkeypatch.setenv("DELPHI_HOME", str(wrong_env_state))
    res1 = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened1["workflow_args"], "python": sys.executable, "state_dir": str(custom_state), "stage": "gap"},
            agent=gap_agent,
        )
    )
    assert res1["ok"] is True
    assert res1["stage"] == "gap"
    assert res1["next_stage_args"]["state_dir"] == str(custom_state.resolve())

    proj2 = tmp_path / "proj_env_state"
    env_state = tmp_path / "env_delphi_home"
    opened2 = _open_with_state_dir(proj2, env_state, "req_state_env")
    monkeypatch.setenv("DELPHI_HOME", str(env_state))
    res2 = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened2["workflow_args"], "python": sys.executable, "stage": "gap"},
            agent=gap_agent,
        )
    )
    assert res2["ok"] is True
    assert res2["stage"] == "gap"


def test_deep_stage2_explicit_override_clears_stale_audit_block_while_same_card_inherits(tmp_path):
    wf = _load_ideaspark_wf()

    async def agent_stage1_blocked(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        if role == "Innovator":
            return {"summary": "c1", "body": "# C1\nConcise idea. Hard case: fails baseline.\n"}
        if role == "Reviewer":
            return {"recommendation": "reject", "has_blocking_objection": True, "summary": "reject", "body": "# Rev\n"}
        if role == "ObjectionValidator":
            return {"route_rejection_supported": False, "feedback_candidates": [], "summary": "val", "body": "# Val\n"}
        if role == "FeedbackAuditor":
            return {"issue_review_assessment": "disputed", "route_rejection_upheld": False, "bundle_status": "audit_blocked", "released_feedback_ids": [], "summary": "blk", "body": "# Aud\n"}
        raise AssertionError(role)

    def _make_stage2_revise_agent():
        aud_calls = 0

        async def _agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
            nonlocal aud_calls
            if role == "ProposalWriter":
                return {"summary": "prop", "body": "# ResearchProposal\nFixed mechanism.\n"}
            if role == "ProposalAuditor":
                aud_calls += 1
                if aud_calls == 1:
                    return {
                        "recommended_action": "revise_proposal",
                        "coverage_complete": True,
                        "audit_blocked": False,
                        "approved_diagnoses": ["Prune auxiliary term"],
                        "prune_items": ["Remove auxiliary term"],
                        "summary": "revise",
                        "body": "# Audit P1\n",
                    }
                return {
                    "recommended_action": "ready_for_human",
                    "coverage_complete": True,
                    "audit_blocked": False,
                    "summary": "ready",
                    "body": "# Audit P2\n",
                }
            raise AssertionError(role)

        return _agent

    proj_path_ovr = tmp_path / "stage2-path-override"
    opened_path = _open_room(proj_path_ovr, "deep_exploration", "Explicit locked_ideacard_path clears stale audit block", "req_ovr_path")
    blk_path = asyncio.run(wf.run_ideaspark_workflow({**opened_path["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_stage1_blocked))
    assert blk_path["stage1_decision"] == "audit_blocked"
    assert len(blk_path["audit_blocked_artifact_ids"]) == 1

    fresh_card = tmp_path / "fresh_override_card.md"
    fresh_card.write_text("# Fresh IdeaCard\nClean replacement candidate.\n", encoding="utf-8")
    res_path = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_path["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_path": str(fresh_card)},
            agent=_make_stage2_revise_agent(),
        )
    )
    assert res_path["status"] == "completed"
    assert res_path["coverage_complete"] is True
    assert res_path["proposal_revisions"] == 1
    assert res_path["audit_blocked_artifact_ids"] == []

    proj_id_ovr = tmp_path / "stage2-id-override"
    opened_id = _open_room(proj_id_ovr, "deep_exploration", "Explicit different locked_ideacard_artifact_id clears stale audit block", "req_ovr_id")
    alt_prep = _cli_call(
        proj_id_ovr,
        {
            "project": str(proj_id_ovr),
            "workflow": "idea_spark",
            "action": "prepare",
            "room_id": opened_id["room_id"],
            "agent_id": "parent",
            "role": "Parent",
            "request_id": "prep-alt-card",
            "input": {"task": "Register alternate card", "title": "Alt IdeaCard", "artifact_type": "IdeaCard", "auto_covered_sources": False},
        },
    )
    Path(alt_prep["file_path"]).write_text("# Alternate IdeaCard\nIndependent clean candidate.\n", encoding="utf-8")
    alt_col = _cli_call(
        proj_id_ovr,
        {"project": str(proj_id_ovr), "workflow": "idea_spark", "action": "collect", "room_id": opened_id["room_id"], "receipt_paths": [alt_prep["receipt_path"]]},
    )
    assert alt_col["ok"] is True

    blk_id = asyncio.run(wf.run_ideaspark_workflow({**opened_id["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_stage1_blocked))
    assert blk_id["stage1_decision"] == "audit_blocked"
    assert blk_id["candidate_artifact_id"] != alt_prep["artifact_id"]

    res_id = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_id["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_artifact_id": alt_prep["artifact_id"]},
            agent=_make_stage2_revise_agent(),
        )
    )
    assert res_id["status"] == "completed"
    assert res_id["coverage_complete"] is True
    assert res_id["proposal_revisions"] == 1
    assert res_id["audit_blocked_artifact_ids"] == []

    proj_same = tmp_path / "stage2-same-card-blocked"
    opened_same = _open_room(proj_same, "deep_exploration", "Continuing same blocked card inherits audit block", "req_same_blk")
    blk_same = asyncio.run(wf.run_ideaspark_workflow({**opened_same["workflow_args"], "python": sys.executable, "stage": "stage1"}, agent=agent_stage1_blocked))
    assert blk_same["stage1_decision"] == "audit_blocked"
    assert len(blk_same["audit_blocked_artifact_ids"]) == 1

    res_same = asyncio.run(
        wf.run_ideaspark_workflow(
            {**opened_same["workflow_args"], "python": sys.executable, "stage": "stage2", "locked_ideacard_artifact_id": blk_same["candidate_artifact_id"]},
            agent=_make_stage2_revise_agent(),
        )
    )
    assert res_same["status"] == "stopped"
    assert res_same["coverage_complete"] is False
    assert res_same["proposal_revisions"] == 0
    assert res_same["audit_blocked_artifact_ids"] == blk_same["audit_blocked_artifact_ids"]


def test_open_discussion_r2_does_not_leak_withheld_r1_citations_via_auto_covered_sources(tmp_path):
    wf = _load_ideaspark_wf()
    project = tmp_path / "od-no-covered-leak"
    opened = _open_room(project, "open_discussion", "Prevent withheld r1 citations leaking to r2", "req_od_noleak")
    seed = tmp_path / "seed.md"
    seed.write_text("# Seed Idea\nCore mechanism without prior-art leak.\n", encoding="utf-8")

    author_prompts: list[str] = []
    r3_prompts: list[str] = []
    r1_blocking_path: str | None = None

    async def mock_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        nonlocal r1_blocking_path
        out_path = _extract_output_path(prompt)
        if role == "r1 PriorArtBreaker":
            assert out_path is not None
            r1_blocking_path = str(out_path)
            out_path.write_text(
                "# PriorArtBreaker r1\n\n"
                "Withheld prior art: https://arxiv.org/abs/2409.12345v2 and "
                "https://doi.org/10.1234/withheld.scoop and https://example.org/withheld-alias.\n",
                encoding="utf-8",
            )
            return {
                "has_blocking_objection": True,
                "defect_classes": ["impossibility"],
                "primary_origins": ["arxiv:2409.12345"],
                "blocking_objections": ["Exact scoop in arxiv:2409.12345"],
                "summary": "Blocking prior-art citation.",
            }
        if role == "r1 SkepticalAC":
            if out_path is not None:
                out_path.write_text("# SkepticalAC r1\n\nClarify evaluation protocol.\n", encoding="utf-8")
            return {
                "has_blocking_objection": False,
                "defect_classes": ["regime"],
                "primary_origins": ["eval-clarity-note"],
                "summary": "Non-blocking clarity note.",
            }
        if role == "ObjectionValidator":
            if out_path is not None:
                out_path.write_text("# ObjectionValidation\n\nCandidate from withheld scoop.\n", encoding="utf-8")
            return {
                "route_rejection_supported": False,
                "feedback_candidates": [{"id": "FB-1", "kind": "diagnosis", "text": "Address arxiv:2409.12345."}],
                "summary": "1 candidate.",
            }
        if role == "FeedbackAuditor":
            if out_path is not None:
                out_path.write_text("# FeedbackAudit\n\nWithheld FB-1.\n", encoding="utf-8")
            return {
                "issue_review_assessment": "upheld",
                "route_rejection_upheld": False,
                "bundle_status": "released",
                "released_feedback_ids": [],
                "withheld_feedback_ids": ["FB-1"],
                "summary": "All blocking feedback withheld.",
            }
        if role == "AuthorAdvocate":
            author_prompts.append(prompt)
            if out_path is not None:
                out_path.write_text("# Rebuttal r2\n\nAddressed non-blocking clarity note.\n", encoding="utf-8")
            return {"summary": "Rebuttal complete."}
        if role.startswith("r3 "):
            r3_prompts.append(prompt)
            if out_path is not None:
                out_path.write_text(f"# {role}\n\nRe-review complete.\n", encoding="utf-8")
            return {"coverage_complete": True, "summary": "Done."}
        if role == "Gatekeeper":
            if out_path is not None:
                out_path.write_text("# Gatekeeper r4\n\nAccept.\n", encoding="utf-8")
            return {"gate_type": "overall", "decision": "accepted", "rationale": "Verified.", "coverage_complete": True, "summary": "Accepted."}
        raise AssertionError(f"Unexpected role: {role}")

    res = asyncio.run(
        wf.run_ideaspark_workflow(
            {
                **opened["workflow_args"],
                "python": sys.executable,
                "seed_idea_path": str(seed),
                "reviewers": ["PriorArtBreaker", "SkepticalAC"],
                "auto_close_gate": True,
            },
            agent=mock_agent,
            parallel=_mock_parallel,
        )
    )
    assert res["ok"] is True
    assert r1_blocking_path is not None
    assert len(author_prompts) == 1
    r2_prompt = author_prompts[0]
    assert "# Already-Covered Sources" not in r2_prompt
    assert "2409.12345" not in r2_prompt
    assert "10.1234/withheld.scoop" not in r2_prompt
    assert "example.org/withheld-alias" not in r2_prompt
    assert r1_blocking_path not in r2_prompt
    assert "eval-clarity-note" in r2_prompt
    assert len(r3_prompts) == 2
    assert all(r1_blocking_path in p for p in r3_prompts)
