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

    async def mock_agent(*, prompt: str, schema: Any, role: str, workspace: str = "inherit", model: str = "inherit") -> Any:
        assert workspace == "inherit"
        assert isinstance(schema, dict)
        calls.append({"role": role, "model": model, "prompt": prompt})
        out_path = _extract_output_path(prompt)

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
            assert "[shared-origin echo x3 -> weight 1]" in prompt
            assert "lone-alias-scoop-1999" in prompt
            assert prompt.index("lone-alias-scoop-1999") < prompt.index("[shared-origin echo x3 -> weight 1]")
            if out_path is not None:
                out_path.write_text("# AuthorAdvocate r2\n\nNon-bloating scope clarification.\n", encoding="utf-8")
            return {"summary": "Answered regime notes without adding modules."}
        if role.startswith("r3 "):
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
