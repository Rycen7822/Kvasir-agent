"""Behavioral tests for Colombo P0/P2 claim trust, firewall, repair routing, and claim-map."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest

from claims import (
    challenge_claim,
    evaluate_claim_trust,
    parse_verifier_report,
    record_verdict,
    register_claims,
    resolve_challenge,
    retire_claims,
    sha256_text,
)
from delegation import prepare_delegations
from gates import evaluate_gate
from planner import plan_run
from renderer import render_final_report
from report_ingest import ingest_report
from verifier import verify_run


def _resolve_board(store, run_id: str) -> str:
    board = plan_run(store, run_id, {"tasks": [{"description": "Core question"}]})["task_board"]
    tid = board[0]["id"]
    plan_run(store, run_id, {"tasks": [{"id": tid, "resolution": "resolved"}]})
    return tid


def test_service_derived_trust_scope_revocation_cascade_and_anti_laundering(state, run):
    rid = run["run_id"]
    board_id = _resolve_board(state, rid)

    # Caller cannot supply service-derived trust labels.
    with pytest.raises(ValueError, match="service-derived"):
        register_claims(state, rid, {"claims": [{
            "claim_id": "C1", "statement": "Lemma 1 holds.", "current_trust": "supported",
        }]})

    # Cycles are rejected.
    with pytest.raises(ValueError, match="cycle"):
        register_claims(state, rid, {"claims": [
            {"claim_id": "A", "statement": "Claim A", "depends_on": ["B"]},
            {"claim_id": "B", "statement": "Claim B", "depends_on": ["A"]},
        ]})

    # Two different runs in the same SQLite DB can both register C1 without PK collision.
    other = state.create_run("Second run", "general_research")
    register_claims(state, other["run_id"], {"claims": [{"claim_id": "C1", "statement": "Other run claim."}]})

    register_claims(state, rid, {"claims": [
        {"claim_id": "C1", "statement": "For all x > 0, f(x) >= 0.", "evidence_kind": "analytical", "board_task_id": board_id},
        {"claim_id": "C2", "statement": "Integral bound from C1.", "evidence_kind": "analytical", "depends_on": ["C1"]},
        {"claim_id": "C3", "statement": "Main theorem from C2.", "evidence_kind": "analytical", "depends_on": ["C2"]},
    ]})

    # Application and draft findings do NOT revoke valid claim C1.
    record_verdict(state, rid, {
        "verifier_mode": "local",
        "verdict": "revise",
        "repair_kind": "presentation",
        "rationale": "C1 misapplied to x = 0 in draft.",
        "confirmed_claim_ids": ["C1"],
        "findings": [
            {"scope": "application", "severity": "error", "target_claim_id": "C1", "reason": "Applied at boundary x=0."},
            {"scope": "draft", "severity": "gap", "reason": "Missing boundary caveat in prose."},
        ],
    })
    trust = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert trust["C1"]["current_trust"] == "supported"
    assert len(trust["C1"]["application_issues"]) == 1
    assert trust["C2"]["current_trust"] == "unverified"

    # Challenge suspends C2 and cascades to C3; dismissing restores C2.
    ch = challenge_claim(state, rid, {"claim_id": "C2", "reason": "Check constant factor."})
    trust = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert trust["C2"]["current_trust"] == "suspended"
    assert trust["C3"]["current_trust"] == "stale_dependency"
    assert not evaluate_gate(state, rid)["pass"]
    resolve_challenge(state, rid, {"challenge_id": ch["challenge_id"], "outcome": "dismiss", "rationale": "Constant is exact."})
    trust = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert trust["C2"]["current_trust"] == "unverified"
    assert trust["C3"]["current_trust"] == "unverified"

    # Record-scope revocation revokes C1, cascades C2->C3, marks board_task stale, and blocks laundering under a new ID.
    record_verdict(state, rid, {
        "verifier_mode": "local",
        "verdict": "revise",
        "repair_kind": "research",
        "rationale": "Counterexample disproves C1.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "False at x=0.5."}],
    })
    register_claims(state, rid, {"claims": [
        {"claim_id": "C1_relabelled", "statement": "  for all x > 0,   f(x) >= 0  ", "evidence_kind": "analytical"},
    ]})
    snapshot = evaluate_claim_trust(state, rid)
    by_id = {c["claim_id"]: c for c in snapshot["claims"]}
    assert by_id["C1"]["current_trust"] == "revoked"
    assert by_id["C2"]["current_trust"] == "stale_dependency"
    assert by_id["C3"]["current_trust"] == "stale_dependency"
    assert by_id["C1_relabelled"]["current_trust"] == "revoked"
    assert by_id["C1_relabelled"]["laundered_from"] == "C1"
    assert board_id in snapshot["stale_board_task_ids"]
    assert not evaluate_gate(state, rid)["pass"]


def test_empirical_cannot_certify_analytical_quarantine(state, run):
    rid = run["run_id"]
    _resolve_board(state, rid)
    register_claims(state, rid, {"claims": [
        {"claim_id": "E1", "statement": "Numerical check holds on 1000 samples.", "evidence_kind": "empirical"},
        {"claim_id": "T1", "statement": "Analytical theorem holds for all n.", "evidence_kind": "analytical", "depends_on": ["E1"]},
    ]})
    trust = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert trust["T1"]["current_trust"] == "stale_dependency"
    assert any("empirical_cannot_certify_analytical:E1" in b for b in trust["T1"]["blocked_by"])
    with pytest.raises(ValueError, match="blocked_claims"):
        render_final_report(state, rid, "# Draft\nClaims T1.")


def test_repair_kind_research_blocks_prose_patch_and_check_report_confirmation(state, run):
    rid = run["run_id"]
    _resolve_board(state, rid)
    worker = prepare_delegations(state, rid, {"tasks": [{"agent": "r1", "prompt": "Solve"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid, "task_id": worker["task_id"], "content": "Initial proof.", "evidence_kind": "analytical"})

    draft_v1 = "# Draft v1\nInitial derivation."
    v1_task = verify_run(state, rid, {"mode": "final", "draft": draft_v1})["assignments"][0]
    assert "Information Firewall" in v1_task["system_prompt"]
    assert v1_task["frozen_inputs"]["draft_sha256"] == sha256_text(draft_v1)
    v1_rep = ingest_report(state, {"run_id": rid, "task_id": v1_task["task_id"], "content": "Gap in step 2; Repair Kind: research."})

    v1 = record_verdict(state, rid, {
        "verifier_mode": "final",
        "verifier_task_id": v1_task["task_id"],
        "verdict": "revise",
        "repair_kind": "research",
        "rationale": "Missing proof for step 2.",
        "findings": [{"scope": "draft", "severity": "gap", "reason": "Step 2 unproved."}],
    })
    assert v1["needs_research_repair"] is True

    # Cannot finalize or record final verdict=pass without new worker research (or check_report overturn).
    with pytest.raises(ValueError, match="needs_research_repair"):
        render_final_report(state, rid, draft_v1)
    with pytest.raises(ValueError, match="repair_kind=research"):
        record_verdict(state, rid, {
            "verifier_mode": "final",
            "verdict": "pass",
            "repair_kind": "none",
            "rationale": "Trying to pass via prose edit alone.",
        })

    # Stage-2 check_report requires independent verifier_task_id.
    chk_task = verify_run(state, rid, {
        "mode": "check_report", "draft": draft_v1, "first_report_id": v1_rep["report_id"],
    })["assignments"][0]
    assert chk_task["agent"] == "report_checker"
    assert chk_task["frozen_inputs"]["first_report_id"] == v1_rep["report_id"]
    with pytest.raises(ValueError, match="distinct independent"):
        record_verdict(state, rid, {
            "verifier_mode": "check_report",
            "verifier_task_id": v1_task["task_id"],
            "confirmation_of": v1["verdict_id"],
            "confirmation_status": "confirmed",
            "verdict": "revise",
            "repair_kind": "research",
            "rationale": "Same task cannot confirm itself.",
        })

    # Collecting a NEW non-verifier worker report clears needs_research_repair and allows fresh verification.
    worker2 = prepare_delegations(state, rid, {"tasks": [{"agent": "r2", "prompt": "Prove step 2 <attach agent=\"r1\"/>"}]})["assignments"][0]
    assert worker2["frozen_attachments"][0]["content_sha256"] == sha256_text("Initial proof.")
    ingest_report(state, {"run_id": rid, "task_id": worker2["task_id"], "content": "Complete proof of step 2.", "evidence_kind": "analytical"})

    draft_v2 = "# Draft v2\nComplete derivation with step 2."
    v2_task = verify_run(state, rid, {"mode": "final", "draft": draft_v2})["assignments"][0]
    v2_rep = ingest_report(state, {"run_id": rid, "task_id": v2_task["task_id"], "content": "CONFIRMED; Repair Kind: none."})
    v2 = record_verdict(state, rid, {
        "verifier_mode": "final",
        "verifier_task_id": v2_task["task_id"],
        "verdict": "pass",
        "repair_kind": "none",
        "rationale": "All steps verified.",
    })
    chk2_task = verify_run(state, rid, {
        "mode": "check_report", "draft": draft_v2, "first_report_id": v2_rep["report_id"],
    })["assignments"][0]
    record_verdict(state, rid, {
        "verifier_mode": "check_report",
        "verifier_task_id": chk2_task["task_id"],
        "confirmation_of": v2["verdict_id"],
        "confirmation_status": "confirmed",
        "verdict": "pass",
        "repair_kind": "none",
        "rationale": "Stage-2 confirms no omitted defects.",
    })

    # Modifying the draft after verification blocks completion.
    with pytest.raises(ValueError, match="draft_changed_after_verification"):
        render_final_report(state, rid, draft_v2 + "\nUnverified addendum.")

    final = render_final_report(state, rid, draft_v2, embedded_receipts=[{"kind": "verdict", "verdict_id": v2["verdict_id"]}])
    assert final["status"] == "final"
    claim_map = json.loads(Path(final["claim_map_path"]).read_text(encoding="utf-8"))
    assert claim_map["draft_sha256"] == sha256_text(draft_v2)
    assert claim_map["embedded_receipts"] == [{"kind": "verdict", "verdict_id": v2["verdict_id"], "verified": True}]


def test_honest_inconclusive_and_embedded_receipts_reject_bare_passed(state, run, tmp_path):
    rid = run["run_id"]
    _resolve_board(state, rid)
    worker = prepare_delegations(state, rid, {"tasks": [{"agent": "emp", "prompt": "Probe"}]})["assignments"][0]
    rep = ingest_report(state, {
        "run_id": rid, "task_id": worker["task_id"],
        "content": "Observed variance too high to separate hypotheses.",
        "evidence_kind": "empirical", "outcome": "inconclusive",
    })
    assert rep["evidence_kind"] == "empirical" and rep["outcome"] == "inconclusive"

    draft = "# Honest Inconclusive Result\nEvidence does not separate H1 and H2."
    vt = verify_run(state, rid, {"mode": "final", "draft": draft})["assignments"][0]
    record_verdict(state, rid, {
        "verifier_mode": "final",
        "verifier_task_id": vt["task_id"],
        "verdict": "inconclusive",
        "repair_kind": "none",
        "rationale": "Inconclusive conclusion accurately reflects measurements.",
    })

    # Bare passed status without metric or hash is rejected.
    with pytest.raises(ValueError, match="bare status"):
        render_final_report(state, rid, draft, embedded_receipts=[{
            "kind": "managed_run", "run_id": "r_1", "status": "completed",
            "evidence_status": "recorded", "exit_code": 0,
        }])

    receipt_file = tmp_path / "evidence.txt"
    receipt_file.write_text("measured_delta=0.01\n", encoding="utf-8")
    digest = hashlib.sha256(receipt_file.read_bytes()).hexdigest()
    final = render_final_report(state, rid, draft, embedded_receipts=[
        {"kind": "file_hash", "path": str(receipt_file), "sha256": digest},
    ])
    assert final["status"] == "final"
    assert Path(final["artifact_paths"]["claim-map.json"]).is_file()


def test_delphi_api_update_claims_and_frozen_manifest(tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call

    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(tmp_path / "delphi_home"))

    opened = dispatch_call({"project": str(project), "workflow": "ponder_forge", "action": "open", "goal": "Verify claim flow", "request_id": "req-open"})
    run_id = opened["run_id"]
    assert "register_claims" in opened["input_templates"]
    assert "check_report" in opened["input_templates"]

    reg_path = tmp_path / "reg.json"
    reg_path.write_text(json.dumps({
        "op": "register_claims",
        "claims": [{"claim_id": "C1", "statement": "Base fact.", "evidence_kind": "analytical"}],
    }), encoding="utf-8")
    updated = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "input_path": str(reg_path), "request_id": "req-reg",
    })
    assert updated["ok"] is True and updated["registered"] == ["C1"]
    assert Path(updated["claims_path"]).is_file()

    draft_path = project / "draft.md"
    draft_path.write_text("# Answer\nBase fact verified.", encoding="utf-8")
    ver_in = tmp_path / "ver.json"
    ver_in.write_text(json.dumps({"mode": "final", "draft_path": str(draft_path)}), encoding="utf-8")
    verified = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "verify",
        "run_id": run_id, "input_path": str(ver_in), "request_id": "req-ver",
    })
    manifest_path = Path(verified["assignments"][0]["frozen_manifest_path"])
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["frozen_inputs"]["draft_sha256"] == sha256_text(draft_path.read_text(encoding="utf-8"))

    status = dispatch_call({"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
    assert status["claims_summary"]["claim_counts"] == {"unverified": 1}
    assert status["echo_summary"]["total_origin_mentions"] == 0


def test_backchannel_held_sources_origin_independence_and_echo_metrics(state, run, tmp_path):
    from strategy import coordinator_prompt

    rid = run["run_id"]
    _resolve_board(state, rid)

    # Wave 1: two workers cite the SAME arXiv paper via different URL variants; worker 2 also cites a unique counterexample.
    w1, w2 = prepare_delegations(state, rid, {"tasks": [
        {"agent": "search_a", "prompt": "Investigate branch A"},
        {"agent": "search_b", "prompt": "Investigate branch B"},
    ]})["assignments"]
    assert "Already-Held Sources Manifest" not in w1["prompt"]
    rep1 = ingest_report(state, {
        "run_id": rid, "task_id": w1["task_id"],
        "content": "Supported by https://arxiv.org/abs/2612.24280v1 showing echo collapse.",
        "evidence_kind": "retrieved",
    })
    rep2 = ingest_report(state, {
        "run_id": rid, "task_id": w2["task_id"],
        "content": "See https://arxiv.org/pdf/2612.24280v2.pdf and counterexample https://example.org/counterexample?id=7.",
        "evidence_kind": "retrieved",
    })
    assert rep1["extracted_origins"] == ["arxiv:2612.24280"]
    assert rep2["extracted_origins"] == ["arxiv:2612.24280", "https://example.org/counterexample?id=7"]

    # Register one claim supported by two workers repeating the same single origin (echo risk!) and one lone-origin claim.
    reg = register_claims(state, rid, {"claims": [
        {
            "claim_id": "C_echo",
            "statement": "Shared paper claim repeated by both workers.",
            "evidence_kind": "retrieved",
            "report_id": rep1["report_id"],
            "supporting_report_ids": [rep2["report_id"]],
            "evidence_origins": ["https://arxiv.org/abs/2612.24280v1"],
        },
        {
            "claim_id": "C_unique",
            "statement": "Counterexample found only by worker B.",
            "evidence_kind": "retrieved",
            "report_id": rep2["report_id"],
            "evidence_origins": ["https://example.org/counterexample?id=7"],
        },
    ]})
    by_id = {c["claim_id"]: c for c in reg["claims"]}
    assert by_id["C_echo"]["distinct_origin_count"] == 1
    assert by_id["C_echo"]["supporter_report_count"] == 2
    assert by_id["C_echo"]["single_origin_echo_risk"] is True
    assert by_id["C_unique"]["distinct_origin_count"] == 1
    assert by_id["C_unique"]["supporter_report_count"] == 1
    assert by_id["C_unique"]["single_origin_echo_risk"] is False
    echo = reg["echo_metrics"]
    assert echo["total_origin_mentions"] == 3
    assert echo["unique_origin_count"] == 2
    assert echo["source_echo_ratio"] == round(1 - 2 / 3, 4)
    assert echo["duplicate_origins"][0]["origin"] == "arxiv:2612.24280"
    assert echo["duplicate_origins"][0]["report_count"] == 2
    assert echo["unique_origins"][0]["origin"] == "https://example.org/counterexample?id=7"
    assert echo["single_origin_echo_claims"] == ["C_echo"]

    # Wave 2 non-verifier worker receives the back-channel Already-Held Sources Manifest; final_verifier does NOT (firewall).
    w3 = prepare_delegations(state, rid, {"tasks": [{"agent": "search_c", "prompt": "Check remaining blind spots"}]})["assignments"][0]
    assert "# Already-Held Sources Manifest (Back-Channel — Delta-Only Disclosure)" in w3["prompt"]
    assert "arxiv:2612.24280" in w3["prompt"]
    assert len(w3["held_sources_manifest"]) == 2
    assert len(w3["held_sources_manifest"][0]["fingerprint"]) == 16

    draft = "# Answer\nSynthesized answer preserving counterexample."
    fv = verify_run(state, rid, {"mode": "final", "draft": draft})["assignments"][0]
    assert "Already-Held Sources Manifest" not in fv["prompt"]
    assert "Origin Independence (Anti-Echo)" in fv["system_prompt"]

    # Local conflict arbitration highlights shared vs unique origins.
    lv = verify_run(state, rid, {
        "mode": "local",
        "conflict": "Shared paper vs counterexample",
        "report_ids": [rep1["report_id"], rep2["report_id"]],
    })["assignments"][0]
    assert "# Origin Independence Breakdown (Anti-Echo)" in lv["prompt"]
    assert "arxiv:2612.24280" in lv["prompt"]
    assert "https://example.org/counterexample?id=7" in lv["prompt"]
    assert len(lv["frozen_inputs"]["origin_breakdown"]["shared_origins"]) == 1
    assert len(lv["frozen_inputs"]["origin_breakdown"]["unique_origins"]) == 1

    # Coordinator prompt enforces origin-independent corroboration while preserving <team_effort> suffix.
    coord = coordinator_prompt(run)
    assert "NEVER count multiple sub-agents repeating the same source" in coord
    assert coord.endswith("<team_effort>max</team_effort>")

    # Finalize writes echo_metrics and per-claim single_origin_echo_risk into claim-map.json.
    record_verdict(state, rid, {
        "verifier_mode": "final", "verifier_task_id": fv["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "Verified.",
        "confirmed_claim_ids": ["C_echo", "C_unique"],
    })
    final = render_final_report(state, rid, draft)
    cmap = json.loads(Path(final["claim_map_path"]).read_text(encoding="utf-8"))
    assert cmap["echo_metrics"]["single_origin_echo_claims"] == ["C_echo"]
    cmap_by_id = {c["claim_id"]: c for c in cmap["claims"]}
    assert cmap_by_id["C_echo"]["single_origin_echo_risk"] is True


def test_independent_boundary_basis_non_promotion_and_unverified_claim_gate(state, run):
    rid = run["run_id"]
    _resolve_board(state, rid)

    register_claims(state, rid, {"claims": [
        {"claim_id": "M1", "statement": "Guessed benchmark symmetry implies false.", "evidence_kind": "meta_speculation"},
        {"claim_id": "F1", "statement": "Output CSV has 18 rows.", "evidence_kind": "format_contract"},
        {"claim_id": "F_bad", "statement": "Schema matches guessed pattern.", "evidence_kind": "format_contract", "depends_on": ["M1"]},
        {"claim_id": "S_from_m", "statement": "Physics label derived from symmetry guess.", "evidence_kind": "empirical", "depends_on": ["M1"]},
        {"claim_id": "S_from_f", "statement": "Physics result certified by CSV row count.", "evidence_kind": "empirical", "depends_on": ["F1"]},
    ]})
    trust = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert trust["F_bad"]["current_trust"] == "stale_dependency"
    assert any("meta_speculation_cannot_certify:M1" in b for b in trust["F_bad"]["blocked_by"])
    assert trust["S_from_m"]["current_trust"] == "stale_dependency"
    assert any("meta_speculation_cannot_certify:M1" in b for b in trust["S_from_m"]["blocked_by"])
    assert trust["S_from_f"]["current_trust"] == "stale_dependency"
    assert any("format_contract_cannot_certify_substantive:F1" in b for b in trust["S_from_f"]["blocked_by"])

    run2 = state.create_run("Unverified claim pass gate", "general_research")
    rid2 = run2["run_id"]
    _resolve_board(state, rid2)
    register_claims(state, rid2, {"claims": [
        {"claim_id": "S1", "statement": "Measured residual fits true label.", "evidence_kind": "empirical"},
    ]})
    draft2 = "# Answer\nResidual fit supports label=true."
    fv2 = verify_run(state, rid2, {"mode": "final", "draft": draft2})["assignments"][0]
    record_verdict(state, rid2, {
        "verifier_mode": "final",
        "verifier_task_id": fv2["task_id"],
        "verdict": "pass",
        "repair_kind": "none",
        "rationale": "Checked format only; omitted confirmed_claim_ids.",
    })
    gate_blocked = evaluate_gate(state, rid2, draft=draft2)
    assert gate_blocked["pass"] is False
    assert any("unverified_claims:S1" in b for b in gate_blocked["blockers"])
    with pytest.raises(ValueError, match="unverified_claims"):
        render_final_report(state, rid2, draft2)

    fv2_confirmed = verify_run(state, rid2, {"mode": "final", "draft": draft2})["assignments"][0]
    record_verdict(state, rid2, {
        "verifier_mode": "final",
        "verifier_task_id": fv2_confirmed["task_id"],
        "verdict": "pass",
        "repair_kind": "none",
        "rationale": "Independently verified S1 measurement.",
        "confirmed_claim_ids": ["S1"],
    })
    assert evaluate_gate(state, rid2, draft=draft2)["pass"] is True
    assert render_final_report(state, rid2, draft2)["status"] == "final"

    run3 = state.create_run("Honest inconclusive with unverified claim", "general_research")
    rid3 = run3["run_id"]
    _resolve_board(state, rid3)
    register_claims(state, rid3, {"claims": [
        {"claim_id": "U1", "statement": "Candidate mechanism remains unresolved.", "evidence_kind": "empirical"},
    ]})
    draft3 = "# Inconclusive\nData does not separate hypotheses."
    fv3 = verify_run(state, rid3, {"mode": "final", "draft": draft3})["assignments"][0]
    record_verdict(state, rid3, {
        "verifier_mode": "final",
        "verifier_task_id": fv3["task_id"],
        "verdict": "inconclusive",
        "repair_kind": "none",
        "rationale": "Honest inconclusive finding.",
    })
    assert evaluate_gate(state, rid3, draft=draft3)["pass"] is True
    assert render_final_report(state, rid3, draft3)["status"] == "final"


def test_parse_verifier_report_and_api_collect_finish_verification(tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from kvasir_agent.services.research_state import ResearchState

    final_report = """# Verification
- **Verdict**: `revise`
- **Repair Kind**: `research`
- **Scope-Tagged Findings**:
  - [record] (error) [C1]: Counterexample at x=0.5.
  - [application] (gap) [C2]: Boundary condition omitted.
  - [draft] (note): Clarify notation in Section 2.
- **Confirmed Claim IDs**: C2, C3
"""
    parsed_final = parse_verifier_report(final_report, mode="final")
    assert parsed_final["parsed_ok"] is True
    assert parsed_final["verdict"] == "revise"
    assert parsed_final["repair_kind"] == "research"
    assert parsed_final["confirmed_claim_ids"] == ["C2", "C3"]
    assert parsed_final["findings"] == [
        {"scope": "record", "severity": "error", "reason": "Counterexample at x=0.5.", "target_claim_id": "C1"},
        {"scope": "application", "severity": "gap", "reason": "Boundary condition omitted.", "target_claim_id": "C2"},
        {"scope": "draft", "severity": "note", "reason": "Clarify notation in Section 2."},
    ]

    check_report_text = """- **Confirmation Status**: `confirmed`
- **Verdict**: `pass`
- **Repair Kind**: `none`
- **Scope-Tagged Findings**: none
- **Confirmed Claim IDs**: `C1`
"""
    parsed_check = parse_verifier_report(check_report_text, mode="check_report")
    assert parsed_check["parsed_ok"] is True
    assert parsed_check["confirmation_status"] == "confirmed"
    assert parsed_check["verdict"] == "pass"
    assert parsed_check["repair_kind"] == "none"
    assert parsed_check["findings"] == []
    assert parsed_check["confirmed_claim_ids"] == ["C1"]

    incomplete = parse_verifier_report("- **Verdict**: `pass`\n- **Repair Kind**: `research`\n", mode="check_report")
    assert incomplete["parsed_ok"] is False
    assert "missing_confirmation_status" in incomplete["parse_warnings"]
    assert "verdict_pass_conflicts_with_repair_or_findings" in incomplete["parse_warnings"]

    def run_flow(project: Path, *, init_kvasir: bool) -> dict:
        project.mkdir(parents=True, exist_ok=True)
        if init_kvasir:
            ResearchState(str(project)).initialize()
        monkeypatch.setenv("DELPHI_HOME", str(project / ".kvasir" / "delphi"))
        opened = dispatch_call({
            "project": str(project),
            "workflow": "ponder_forge",
            "action": "open",
            "goal": "Verify end-to-end claim map",
            "effort": "high",
            "request_id": "open-1",
        })
        assert opened["workflow_script_path"] == str(repo_root / "delphi" / "ponder-forge" / "ponder_workflow.wf")
        assert opened["workflow_args"] == {
            "kvasir_root": str(repo_root),
            "project": str(project.resolve()),
            "run_id": opened["run_id"],
            "effort": "high",
        }
        run_id = opened["run_id"]
        planned = dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "plan", "run_id": run_id,
            "input": {"tasks": [{"description": "Core lemma"}]},
        })
        board_id = planned["task_board"][0]["id"]
        dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "plan", "run_id": run_id,
            "input": {"tasks": [{"id": board_id, "resolution": "resolved"}]},
        })
        worker_prep = dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "prepare",
            "run_id": run_id, "request_id": "prep-w1",
            "input": {"tasks": [{"agent": "researcher", "prompt": "Prove C1"}]},
        })
        w_item = worker_prep["assignments"][0]
        Path(w_item["file_path"]).write_text("Proof of C1 complete.\n", encoding="utf-8")
        w_collected = dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "collect",
            "run_id": run_id, "receipt_paths": [w_item["receipt_path"]],
        })
        assert "parsed_verdict_suggestion" not in w_collected["deliveries"][0]

        dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "update",
            "run_id": run_id, "request_id": "reg-c1",
            "input": {"op": "register_claims", "claims": [{"claim_id": "C1", "statement": "Lemma holds.", "evidence_kind": "analytical"}]},
        })
        draft = project / "draft.md"
        draft.write_text("# Answer\nLemma C1 holds.\n", encoding="utf-8")
        ver_prep = dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "verify",
            "run_id": run_id, "request_id": "ver-1",
            "input": {"mode": "final", "draft_path": str(draft)},
        })
        v_item = ver_prep["assignments"][0]
        Path(v_item["file_path"]).write_text(
            "- **Verdict**: `pass`\n- **Repair Kind**: `none`\n- **Confirmed Claim IDs**: C1\n",
            encoding="utf-8",
        )
        v_collected = dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "collect",
            "run_id": run_id, "receipt_paths": [v_item["receipt_path"]],
        })
        suggestion = v_collected["deliveries"][0]["parsed_verdict_suggestion"]
        assert suggestion["parsed_ok"] is True
        assert suggestion["verdict"] == "pass"
        assert suggestion["repair_kind"] == "none"
        assert suggestion["confirmed_claim_ids"] == ["C1"]

        dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "update",
            "run_id": run_id, "request_id": "rec-ver",
            "input": {
                "op": "record_verdict",
                "verifier_mode": "final",
                "verifier_task_id": v_item["task_id"],
                "verdict": suggestion["verdict"],
                "repair_kind": suggestion["repair_kind"],
                "confirmed_claim_ids": suggestion["confirmed_claim_ids"],
                "rationale": "Confirmed C1.",
            },
        })
        return dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "finish",
            "run_id": run_id, "file_path": str(draft),
        })

    pure_delphi = run_flow(tmp_path / "pure_delphi", init_kvasir=False)
    assert pure_delphi["claim_map_verification"] == {
        "checked": False, "ok": False, "issues": [], "reason": "kvasir_not_initialized",
    }

    kvasir_proj = run_flow(tmp_path / "kvasir_proj", init_kvasir=True)
    assert kvasir_proj["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}
    cmap = json.loads(Path(kvasir_proj["claim_map_path"]).read_text(encoding="utf-8"))
    assert cmap["deliverable_path"].endswith("final.md") and not Path(cmap["deliverable_path"]).is_absolute()
    assert cmap["deliverable_sha256"] == cmap["draft_sha256"]


def test_stage2_overturn_and_claim_supersession_unbrick_run(state, run):
    rid = run["run_id"]
    _resolve_board(state, rid)
    w1 = prepare_delegations(state, rid, {"tasks": [{"agent": "r1", "prompt": "Prove C1"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid, "task_id": w1["task_id"], "content": "Proof of C1."})
    register_claims(state, rid, {"claims": [
        {"claim_id": "C1", "statement": "Original lemma.", "evidence_kind": "analytical"},
    ]})

    draft = "# Answer\nOriginal lemma C1.\n"
    v1_task = verify_run(state, rid, {"mode": "final", "draft": draft})["assignments"][0]
    v1_rep = ingest_report(state, {"run_id": rid, "task_id": v1_task["task_id"], "content": "False positive error on C1."})
    v1 = record_verdict(state, rid, {
        "verifier_mode": "final",
        "verifier_task_id": v1_task["task_id"],
        "verdict": "revise",
        "repair_kind": "research",
        "rationale": "Suspected error in C1.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "False alarm"}],
    })
    assert {c["claim_id"]: c["current_trust"] for c in v1["claims"]}["C1"] == "revoked"
    assert not evaluate_gate(state, rid, draft=draft)["pass"]

    chk_task = verify_run(state, rid, {"mode": "check_report", "draft": draft, "first_report_id": v1_rep["report_id"]})["assignments"][0]
    with pytest.raises(ValueError, match="must match Stage-1"):
        record_verdict(state, rid, {
            "verifier_mode": "check_report",
            "verifier_task_id": chk_task["task_id"],
            "confirmation_of": v1["verdict_id"],
            "confirmation_status": "confirmed",
            "verdict": "pass",
            "repair_kind": "none",
            "rationale": "Cannot use confirmed when overriding Stage-1.",
        })

    v2 = record_verdict(state, rid, {
        "verifier_mode": "check_report",
        "verifier_task_id": chk_task["task_id"],
        "confirmation_of": v1["verdict_id"],
        "confirmation_status": "needs_correction",
        "verdict": "pass",
        "repair_kind": "none",
        "rationale": "Stage-1 objection was a false positive; C1 is valid.",
        "confirmed_claim_ids": ["C1"],
    })
    assert {c["claim_id"]: c["current_trust"] for c in v2["claims"]}["C1"] == "supported"
    assert v2["needs_research_repair"] is False
    assert evaluate_gate(state, rid, draft=draft)["pass"] is True
    assert render_final_report(state, rid, draft)["status"] == "final"

    run2 = state.create_run("Supersession and anti-laundering", "math")
    rid2 = run2["run_id"]
    _resolve_board(state, rid2)
    w2 = prepare_delegations(state, rid2, {"tasks": [{"agent": "r1", "prompt": "Solve"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid2, "task_id": w2["task_id"], "content": "Initial proof."})
    register_claims(state, rid2, {"claims": [
        {"claim_id": "C1", "statement": "Bound holds for x >= 0.", "evidence_kind": "analytical"},
        {"claim_id": "C_dep", "statement": "Corollary depending on C1.", "evidence_kind": "analytical", "depends_on": ["C1"]},
    ]})
    f1 = verify_run(state, rid2, {"mode": "final", "draft": "# D1\nC1"})["assignments"][0]
    f1_rep = ingest_report(state, {"run_id": rid2, "task_id": f1["task_id"], "content": "Revise C1."})
    fv1 = record_verdict(state, rid2, {
        "verifier_mode": "final",
        "verifier_task_id": f1["task_id"],
        "verdict": "revise",
        "repair_kind": "research",
        "rationale": "Fails at x=0.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample x=0."}],
    })
    c1_chk = verify_run(state, rid2, {"mode": "check_report", "draft": "# D1\nC1", "first_report_id": f1_rep["report_id"]})["assignments"][0]
    record_verdict(state, rid2, {
        "verifier_mode": "check_report",
        "verifier_task_id": c1_chk["task_id"],
        "confirmation_of": fv1["verdict_id"],
        "confirmation_status": "confirmed",
        "verdict": "revise",
        "repair_kind": "research",
        "rationale": "Confirmed C1 failure at x=0.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample x=0."}],
    })

    w2_rep = prepare_delegations(state, rid2, {"tasks": [{"agent": "r2", "prompt": "Repair"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid2, "task_id": w2_rep["task_id"], "content": "Fixed for x > 0."})
    register_claims(state, rid2, {"claims": [
        {"claim_id": "C1_launder", "statement": "bound holds for x >= 0", "evidence_kind": "analytical", "supersedes": ["C1"]},
    ]})
    launder_by_id = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid2)["claims"]}
    assert launder_by_id["C1_launder"]["current_trust"] == "revoked"
    assert launder_by_id["C1"]["active"] is True

    register_claims(state, rid2, {"claims": [
        {"claim_id": "C2", "statement": "Bound holds strictly for x > 0.", "evidence_kind": "analytical", "supersedes": ["C1", "C1_launder"]},
    ]})
    rows = {r["assertion_id"]: r for r in state.list_rows("assertions", rid2)}
    assert rows[f"{rid2}::C2"]["supersedes_assertion_id"] == f"{rid2}::C1"

    f2 = verify_run(state, rid2, {"mode": "final", "draft": "# D2\nC2"})["assignments"][0]
    record_verdict(state, rid2, {
        "verifier_mode": "final",
        "verifier_task_id": f2["task_id"],
        "verdict": "pass",
        "repair_kind": "none",
        "rationale": "C2 verified.",
        "confirmed_claim_ids": ["C2"],
    })
    assert not evaluate_gate(state, rid2, draft="# D2\nC2")["pass"]
    assert any("blocked_claims:C_dep" in b for b in evaluate_gate(state, rid2, draft="# D2\nC2")["blockers"])

    retire_claims(state, rid2, {"claim_ids": ["C_dep"], "reason": "Dropped corollary depending on revoked C1", "superseded_by": "C2"})
    assert evaluate_gate(state, rid2, draft="# D2\nC2")["pass"] is True

    with pytest.raises(ValueError, match="cannot cite inactive or untrusted claim"):
        render_final_report(state, rid2, "# D2\nC2", claim_map=[{"claim_id": "C1", "location": "Sec 1"}])

    fin2 = render_final_report(state, rid2, "# D2\nC2", claim_map=[{"claim_id": "C2", "location": "Sec 1"}])
    cmap2 = json.loads(Path(fin2["claim_map_path"]).read_text(encoding="utf-8"))
    assert [c["claim_id"] for c in cmap2["claims"]] == ["C2"]


def test_verifier_role_explicit_tagging_and_worker_named_verifier(state, run):
    rid = run["run_id"]
    _resolve_board(state, rid)
    w1 = prepare_delegations(state, rid, {"tasks": [{"agent": "r1", "prompt": "Search"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid, "task_id": w1["task_id"], "content": "Found https://arxiv.org/abs/2612.24280v1"})

    v1 = verify_run(state, rid, {"mode": "final", "draft": "# Draft\nNeeds work"})["assignments"][0]
    assert json.loads(state.get_task(v1["task_id"])["raw_json"])["verifier_mode"] == "final"
    record_verdict(state, rid, {
        "verifier_mode": "final",
        "verifier_task_id": v1["task_id"],
        "verdict": "revise",
        "repair_kind": "research",
        "rationale": "Needs proof check.",
        "findings": [{"scope": "draft", "severity": "gap", "reason": "Missing proof"}],
    })
    assert evaluate_claim_trust(state, rid)["needs_research_repair"] is True

    pv = prepare_delegations(state, rid, {"tasks": [{
        "agent": "proof_verifier",
        "system_prompt": "Custom proof specialist role",
        "prompt": "Prove the lemma",
    }]})["assignments"][0]
    assert "# Your Role\nCustom proof specialist role" in pv["system_prompt"]
    assert "# Already-Held Sources Manifest" in pv["prompt"]
    pv_rep = ingest_report(state, {"run_id": rid, "task_id": pv["task_id"], "content": "Complete proof."})
    assert evaluate_claim_trust(state, rid)["needs_research_repair"] is False

    with pytest.raises(ValueError, match="verifier assignment"):
        record_verdict(state, rid, {
            "verifier_mode": "final",
            "verifier_task_id": pv["task_id"],
            "verdict": "pass",
            "repair_kind": "none",
            "rationale": "Non-verifier worker cannot record verdict.",
        })
    with pytest.raises(ValueError, match="Stage-1 verifier report"):
        verify_run(state, rid, {"mode": "check_report", "draft": "# Draft\nOk", "first_report_id": pv_rep["report_id"]})


def test_update_idempotency_history_claims_claim_map_variants_and_coordination_fixes(tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from kvasir_agent.services.research_state import ResearchState

    project = tmp_path / "kvasir_variants"
    project.mkdir()
    ResearchState(str(project)).initialize()
    monkeypatch.setenv("DELPHI_HOME", str(project / ".kvasir" / "delphi"))

    opened = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "open",
        "goal": "Check idempotency, coordination, and claim map", "request_id": "open-v",
    })
    run_id = opened["run_id"]
    planned = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "plan",
        "run_id": run_id, "input": {"tasks": [{"description": "Q1"}]},
    })
    bid = planned["task_board"][0]["id"]
    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "plan",
        "run_id": run_id, "input": {"tasks": [{"id": bid, "resolution": "resolved"}]},
    })

    prep = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "prepare",
        "run_id": run_id, "request_id": "prep-cancel",
        "input": {"tasks": [{"agent": "w_cancel", "prompt": "Will be cancelled"}, {"agent": "w_ok", "prompt": "Will run"}]},
    })
    t_cancel, t_ok = prep["assignments"][0], prep["assignments"][1]
    cancelled = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "record",
        "run_id": run_id, "task_id": t_cancel["task_id"], "status": "cancelled",
    })
    assert cancelled["ok"] is True and cancelled["status"] == "cancelled"

    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "record",
        "run_id": run_id, "task_id": t_ok["task_id"], "status": "started", "host_agent_id": "h-ok",
    })
    Path(t_ok["file_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(t_ok["file_path"]).write_text("Empirical observation.\n", encoding="utf-8")
    col = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "collect",
        "run_id": run_id, "receipt_paths": [t_ok["receipt_path"]],
    })
    rep_id = col["deliveries"][0]["report_id"]

    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "end-ok",
        "input": {"op": "record_delivery", "delivery_id": t_ok["task_id"], "status": "ended"},
    })
    fu = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "fu-ok",
        "input": {"op": "followup", "delivery_id": t_ok["task_id"], "task": "Follow up"},
    })
    assert fu["ok"] is True
    assert "# Your Role" not in fu["instructions"]
    assert Path(fu["role_template_path"]).read_text(encoding="utf-8") == ""

    reg = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "reg-u",
        "input": {"op": "register_claims", "claims": [
            {"claim_id": "U1", "statement": "Inconclusive hypothesis.", "evidence_kind": "empirical"},
            {"claim_id": "F1", "statement": "Format check passed.", "evidence_kind": "format_contract"},
        ]},
    })
    assert reg["ok"] is True

    ch1 = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "chal-1",
        "input": {"op": "challenge_claim", "claim_id": "U1", "reason": "Check variance"},
    })
    ch2 = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "chal-1",
        "input": {"op": "challenge_claim", "claim_id": "U1", "reason": "Check variance"},
    })
    assert ch2["idempotent"] is True and ch2["challenge_id"] == ch1["challenge_id"]
    assert len(ch2["open_challenges"]) == 1
    with pytest.raises(ValueError, match="different allocation input"):
        dispatch_call({
            "project": str(project), "workflow": "ponder_forge", "action": "update",
            "run_id": run_id, "request_id": "chal-1",
            "input": {"op": "challenge_claim", "claim_id": "U1", "reason": "Different reason"},
        })
    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "res-chal-1",
        "input": {"op": "resolve_challenge", "challenge_id": ch1["challenge_id"], "outcome": "dismiss", "rationale": "Checked"},
    })

    st = dispatch_call({"project": str(project), "workflow": "ponder_forge", "action": "status", "run_id": run_id})
    hist = json.loads(Path(st["history_index_path"]).read_text(encoding="utf-8"))
    assert {c["claim_id"] for c in hist["claims"]} == {"U1", "F1"}

    draft = project / "draft.md"
    draft.write_text("# Honest Inconclusive\nNoise dominates.\n", encoding="utf-8")
    v1_prep = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "verify",
        "run_id": run_id, "request_id": "ver-inc",
        "input": {"mode": "final", "draft_path": str(draft)},
    })
    v1_item = v1_prep["assignments"][0]
    Path(v1_item["file_path"]).write_text("- Verdict: inconclusive\n- Repair Kind: none\n", encoding="utf-8")
    v1_col = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "collect",
        "run_id": run_id, "receipt_paths": [v1_item["receipt_path"]],
    })
    v1_rec = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "rec-inc",
        "input": {
            "op": "record_verdict", "verifier_mode": "final", "verifier_task_id": v1_item["task_id"],
            "verdict": "inconclusive", "repair_kind": "none", "rationale": "Honest inconclusive.",
        },
    })
    v1_rec_retry = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "rec-inc",
        "input": {
            "op": "record_verdict", "verifier_mode": "final", "verifier_task_id": v1_item["task_id"],
            "verdict": "inconclusive", "repair_kind": "none", "rationale": "Honest inconclusive.",
        },
    })
    assert v1_rec_retry["idempotent"] is True and v1_rec_retry["verdict_id"] == v1_rec["verdict_id"]

    chk_prep = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "verify",
        "run_id": run_id, "request_id": "chk-inc",
        "input": {"mode": "check_report", "draft_path": str(draft), "first_report_id": v1_col["deliveries"][0]["report_id"]},
    })
    chk_item = chk_prep["assignments"][0]
    nested_dest = Path(chk_item["file_path"]).parent / "nested" / "result.md"
    from delphi.coordination import Handoffs
    receipt_data = json.loads(Path(chk_item["receipt_path"]).read_text(encoding="utf-8"))
    receipt_data["file_path"] = str(nested_dest)
    Path(chk_item["receipt_path"]).write_text(json.dumps(receipt_data), encoding="utf-8")
    Handoffs({"workflow": "ponder_forge", "run_id": run_id}).save(chk_item["task_id"], {"file_path": str(nested_dest)})
    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "chk-start",
        "input": {"op": "record_delivery", "delivery_id": chk_item["task_id"], "status": "started", "host_agent_id": "h-chk"},
    })
    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "chk-end",
        "input": {"op": "record_delivery", "delivery_id": chk_item["task_id"], "status": "ended"},
    })
    reply_src = tmp_path / "chk-reply.md"
    reply_src.write_text("- Confirmation Status: confirmed\n- Verdict: inconclusive\n- Repair Kind: none\n", encoding="utf-8")
    recov = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "chk-recover",
        "input": {"op": "recover_delivery", "delivery_id": chk_item["task_id"], "reply_path": str(reply_src)},
    })
    assert recov["ok"] is True and nested_dest.is_file()
    chk_fu = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": run_id, "request_id": "chk-fu",
        "input": {"op": "followup", "delivery_id": chk_item["task_id"], "task": "Double check"},
    })
    assert chk_fu["agent"].startswith("report_checker_")

    fin = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "finish",
        "run_id": run_id, "file_path": str(draft),
        "input": {"claim_map": [{"claim_id": "R_unreg", "location": "Sec 2", "report_id": rep_id}]},
    })
    assert fin["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}

    open_zero = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "open",
        "goal": "Zero claims unverified run", "request_id": "open-zero",
    })
    fin_zero = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "finish",
        "run_id": open_zero["run_id"], "file_path": str(draft),
    })
    from kvasir_agent.services.evidence import EvidenceService
    assert fin_zero["claim_map_verification"] == EvidenceService(str(project)).verify_claim_map_file(fin_zero["claim_map_path"])
    assert fin_zero["claim_map_verification"] == {"checked": True, "ok": False, "issues": ["invalid_claim_map"]}

    open_zero_partial = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "open",
        "goal": "Zero claims partial run", "request_id": "open-zero-partial",
    })
    fin_zero_partial = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "finish",
        "run_id": open_zero_partial["run_id"], "file_path": str(draft),
        "status": "partial", "input": {"reason": "Stopped early"},
    })
    assert fin_zero_partial["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}

    open_zero_inc = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "open",
        "goal": "Zero claims inconclusive run", "request_id": "open-zero-inc",
    })
    z_ver = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "verify",
        "run_id": open_zero_inc["run_id"], "request_id": "z-ver",
        "input": {"mode": "final", "draft_path": str(draft)},
    })["assignments"][0]
    dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "update",
        "run_id": open_zero_inc["run_id"], "request_id": "z-rec",
        "input": {
            "op": "record_verdict", "verifier_mode": "final", "verifier_task_id": z_ver["task_id"],
            "verdict": "inconclusive", "repair_kind": "none", "rationale": "Honest zero-claim inconclusive.",
        },
    })
    fin_zero_inc = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "finish",
        "run_id": open_zero_inc["run_id"], "file_path": str(draft),
    })
    assert fin_zero_inc["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}

    monkeypatch.setenv("DELPHI_HOME", str(tmp_path / "external_delphi"))
    open_ext = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "open",
        "goal": "External state dir", "request_id": "open-ext",
    })
    fin_ext = dispatch_call({
        "project": str(project), "workflow": "ponder_forge", "action": "finish",
        "run_id": open_ext["run_id"], "file_path": str(draft),
    })
    assert fin_ext["claim_map_verification"] == {
        "checked": False, "ok": False, "issues": [], "reason": "claim_map_outside_project",
    }


def test_sqlite_wal_atomicity_and_cli_error_contract(state, run, tmp_path, monkeypatch, capsys):
    import sqlite3
    import cli

    with state.connect() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    rid = run["run_id"]
    with state.connect() as conn:
        conn.execute("CREATE TRIGGER fail_second_edge BEFORE INSERT ON graph_edges BEGIN SELECT RAISE(ABORT, 'edge fail'); END")
    with pytest.raises(sqlite3.IntegrityError, match="edge fail"):
        register_claims(state, rid, {"claims": [
            {"claim_id": "A1", "statement": "Base"},
            {"claim_id": "A2", "statement": "Derived", "depends_on": ["A1"]},
        ]})
    assert state.list_rows("assertions", rid) == []
    with state.connect() as conn:
        conn.execute("DROP TRIGGER fail_second_edge")

    corrupt_home = tmp_path / "corrupt_home"
    db_file = corrupt_home / "ponder_forge" / "state.sqlite3"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_file.write_text("not a sqlite database", encoding="utf-8")
    monkeypatch.setenv("DELPHI_HOME", str(corrupt_home))
    code = cli.main(["status", "--run-id", "run_1"])
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["success"] is False and out["error"]


def test_r2_security_quarantine_retire_cascade_toctou_and_finish_idempotency(state, run, tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from delphi.coordination import Handoffs

    rid = run["run_id"]
    _resolve_board(state, rid)
    w = prepare_delegations(state, rid, {"tasks": [{"agent": "r1", "prompt": "Work"}]})["assignments"][0]
    for bad_id in ("../../escape_rep", "a/b", "a\\b", ".."):
        with pytest.raises(ValueError):
            ingest_report(state, {"run_id": rid, "task_id": w["task_id"], "report_id": bad_id, "content": "text"})

    # Epistemic quarantine on supersession + retire_claims cascade fix.
    register_claims(state, rid, {"claims": [
        {"claim_id": "C_ana", "statement": "Analytical theorem.", "evidence_kind": "analytical"},
        {"claim_id": "C_emp", "statement": "Empirical check.", "evidence_kind": "empirical"},
        {"claim_id": "C_fmt", "statement": "CSV format ok.", "evidence_kind": "format_contract"},
        {"claim_id": "C_meta", "statement": "Meta guess.", "evidence_kind": "meta_speculation"},
    ]})
    with pytest.raises(ValueError, match="format_contract cannot supersede substantive"):
        register_claims(state, rid, {"claims": [
            {"claim_id": "C_bad_fmt", "statement": "Format replacement.", "evidence_kind": "format_contract", "supersedes": ["C_ana"]},
        ]})
    with pytest.raises(ValueError, match="meta_speculation cannot supersede"):
        register_claims(state, rid, {"claims": [
            {"claim_id": "C_bad_meta", "statement": "Meta replacement.", "evidence_kind": "meta_speculation", "supersedes": ["C_emp"]},
        ]})
    with pytest.raises(ValueError, match="empirical cannot supersede analytical"):
        register_claims(state, rid, {"claims": [
            {"claim_id": "C_bad_emp", "statement": "Empirical replacement.", "evidence_kind": "empirical", "supersedes": ["C_ana"]},
        ]})
    with pytest.raises(ValueError, match="format_contract cannot supersede substantive"):
        retire_claims(state, rid, {"claim_ids": ["C_ana"], "reason": "Try bypass", "superseded_by": "C_fmt"})
    with pytest.raises(ValueError, match="empirical cannot supersede analytical"):
        retire_claims(state, rid, {"claim_ids": ["C_ana"], "reason": "Try bypass", "superseded_by": "C_emp"})

    # Retire A superseded by B, D depends on A; revoking B restores A AND clears D's retired:A blocker.
    run_ret = state.create_run("Retire cascade check", "math")
    rid_ret = run_ret["run_id"]
    _resolve_board(state, rid_ret)
    register_claims(state, rid_ret, {"claims": [
        {"claim_id": "A", "statement": "Base lemma A.", "evidence_kind": "analytical"},
        {"claim_id": "B", "statement": "Replacement lemma B.", "evidence_kind": "analytical"},
        {"claim_id": "D", "statement": "Corollary D depending on A.", "evidence_kind": "analytical", "depends_on": ["A"]},
    ]})
    with pytest.raises(ValueError, match="depends on"):
        retire_claims(state, rid_ret, {"claim_ids": ["A"], "reason": "Cyclic sup", "superseded_by": "D"})
    retire_claims(state, rid_ret, {"claim_ids": ["A"], "reason": "Replaced by B", "superseded_by": "B"})
    t1 = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_ret)["claims"]}
    assert t1["A"]["retired"] is True and t1["A"]["active"] is False
    assert t1["D"]["current_trust"] == "stale_dependency" and "retired:A" in t1["D"]["blocked_by"]
    record_verdict(state, rid_ret, {
        "verifier_mode": "local", "verdict": "revise", "repair_kind": "research",
        "rationale": "B is false.", "findings": [{"scope": "record", "severity": "error", "target_claim_id": "B", "reason": "Counterexample"}],
    })
    t2 = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_ret)["claims"]}
    assert t2["B"]["current_trust"] == "revoked"
    assert t2["A"]["retired"] is False and t2["A"]["active"] is True
    assert t2["D"]["current_trust"] == "unverified" and t2["D"]["blocked_by"] == []

    # Failed/cancelled reports do NOT clear needs_research_repair; Stage-2 overturn uses Stage-2 report count.
    run_rep = state.create_run("Research repair count check", "general_research")
    rid_rep = run_rep["run_id"]
    _resolve_board(state, rid_rep)
    t_w1 = prepare_delegations(state, rid_rep, {"tasks": [{"agent": "w1", "prompt": "Work 1"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid_rep, "task_id": t_w1["task_id"], "content": "W1 result."})
    fv1_task = verify_run(state, rid_rep, {"mode": "final", "draft": "# D1"})["assignments"][0]
    fv1_rep = ingest_report(state, {"run_id": rid_rep, "task_id": fv1_task["task_id"], "content": "Pass initially."})
    fv1 = record_verdict(state, rid_rep, {
        "verifier_mode": "final", "verifier_task_id": fv1_task["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "Stage 1 passed.",
    })
    t_w2 = prepare_delegations(state, rid_rep, {"tasks": [{"agent": "w2", "prompt": "Work 2"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid_rep, "task_id": t_w2["task_id"], "content": "W2 arrived before Stage 2."})
    chk_task = verify_run(state, rid_rep, {"mode": "check_report", "draft": "# D1", "first_report_id": fv1_rep["report_id"]})["assignments"][0]
    record_verdict(state, rid_rep, {
        "verifier_mode": "check_report", "verifier_task_id": chk_task["task_id"],
        "confirmation_of": fv1["verdict_id"], "confirmation_status": "needs_correction",
        "verdict": "revise", "repair_kind": "research", "rationale": "Overturned to research repair.",
        "findings": [{"scope": "draft", "severity": "gap", "reason": "Missing check"}],
    })
    assert evaluate_claim_trust(state, rid_rep)["needs_research_repair"] is True
    for bad_status in ("failed", "cancelled"):
        t_bad = prepare_delegations(state, rid_rep, {"tasks": [{"agent": f"w_{bad_status}", "prompt": "Fail"}]})["assignments"][0]
        ingest_report(state, {"run_id": rid_rep, "task_id": t_bad["task_id"], "content": "Error log", "status": bad_status})
        assert evaluate_claim_trust(state, rid_rep)["needs_research_repair"] is True
    t_fix = prepare_delegations(state, rid_rep, {"tasks": [{"agent": "w_fix", "prompt": "Fix"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid_rep, "task_id": t_fix["task_id"], "content": "Substantive partial.", "status": "partial"})
    assert evaluate_claim_trust(state, rid_rep)["needs_research_repair"] is False

    # Partial batch failure in prepare_delegations rolls back atomically (no orphaned tasks).
    run_atom = state.create_run("Atomicity check", "general_research")
    rid_atom = run_atom["run_id"]
    existing_t = prepare_delegations(state, rid_atom, {"tasks": [{"agent": "a0", "prompt": "Init"}]}, allocation_ids=["task_taken"])["assignments"][0]
    assert existing_t["task_id"] == "task_taken"
    with pytest.raises(ValueError, match="different assignment"):
        prepare_delegations(
            state,
            rid_atom,
            {"tasks": [{"agent": "a1", "prompt": "Fresh"}, {"agent": "a2", "prompt": "Conflicting"}]},
            allocation_ids=["task_orphan_candidate", "task_taken"],
        )
    assert state.get_task("task_orphan_candidate") is None

    # Mismatched finish idempotency + embedded_receipts bool/empty/confinement checks.
    proj_fin = tmp_path / "proj_fin"
    proj_fin.mkdir()
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP SECRET\n", encoding="utf-8")
    outside_sha = hashlib.sha256(outside_secret.read_bytes()).hexdigest()
    inside_ev = proj_fin / "data" / "ev.txt"
    inside_ev.parent.mkdir(parents=True)
    inside_ev.write_text("metric=1.0\n", encoding="utf-8")
    inside_sha = hashlib.sha256(inside_ev.read_bytes()).hexdigest()
    sym_inside = proj_fin / "sym_secret.txt"
    sym_inside.symlink_to(outside_secret)

    run_f = state.create_run("Finish idempotency", "general_research")
    rid_f = run_f["run_id"]
    _resolve_board(state, rid_f)
    with pytest.raises(ValueError, match="managed_run"):
        render_final_report(state, rid_f, "# D", project=proj_fin, embedded_receipts=[
            {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": False, "metric": 1.0},
        ])
    with pytest.raises(ValueError, match="managed_run"):
        render_final_report(state, rid_f, "# D", project=proj_fin, embedded_receipts=[
            {"kind": "managed_run", "run_id": "   ", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 1.0},
        ])
    with pytest.raises(ValueError, match="stay within project"):
        render_final_report(state, rid_f, "# D", project=proj_fin, embedded_receipts=[
            {"kind": "file_hash", "path": str(outside_secret), "sha256": outside_sha},
        ])
    with pytest.raises(ValueError, match="symlinks"):
        render_final_report(state, rid_f, "# D", project=proj_fin, embedded_receipts=[
            {"kind": "file_hash", "path": str(sym_inside), "sha256": outside_sha},
        ])
    fin_p = render_final_report(
        state, rid_f, "# Draft P", partial=True, reason="Budget hit", project=proj_fin,
        embedded_receipts=[{"kind": "file_hash", "path": str(inside_ev), "sha256": inside_sha}],
    )
    cmap_p = json.loads(Path(fin_p["claim_map_path"]).read_text(encoding="utf-8"))
    assert cmap_p["embedded_receipts"] == [{"kind": "file_hash", "path": "data/ev.txt", "sha256": inside_sha, "verified": True}]
    fin_p_retry = render_final_report(state, rid_f, "# Draft P", partial=True, reason="Budget hit", project=proj_fin)
    assert fin_p_retry["idempotent"] is True and fin_p_retry["status"] == "partial"
    with pytest.raises(ValueError, match="already closed as partial"):
        render_final_report(state, rid_f, "# Draft P", partial=False, project=proj_fin)
    with pytest.raises(ValueError, match="different partial reason"):
        render_final_report(state, rid_f, "# Draft P", partial=True, reason="Other reason", project=proj_fin)
    with pytest.raises(ValueError, match="different draft"):
        render_final_report(state, rid_f, "# Different Draft", partial=True, reason="Budget hit", project=proj_fin)

    # API symlink/path-traversal collect blocking, error summary, limit clamp, recover empty file, Idea-Spark update idempotency & room.v1 scope.
    api_proj = tmp_path / "api_proj"
    api_proj.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(api_proj / ".kvasir" / "delphi"))
    op = dispatch_call({"project": str(api_proj), "workflow": "ponder_forge", "action": "open", "goal": "Security check", "request_id": "op-sec"})
    r_sec = op["run_id"]
    pr = dispatch_call({
        "project": str(api_proj), "workflow": "ponder_forge", "action": "prepare",
        "run_id": r_sec, "request_id": "pr-sec",
        "input": {"tasks": [{"agent": "sym_w", "prompt": "Work"}, {"agent": "empty_w", "prompt": "Work 2"}]},
    })["assignments"]
    sym_task, empty_task = pr[0], pr[1]
    Path(sym_task["file_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(sym_task["file_path"]).symlink_to(outside_secret)
    bad_col = dispatch_call({
        "project": str(api_proj), "workflow": "ponder_forge", "action": "collect",
        "run_id": r_sec, "receipt_paths": [sym_task["receipt_path"]],
    })
    assert bad_col["ok"] is False and "delivery directory" in bad_col["error"]

    # Empty/whitespace file recovery overwrites atomically and succeeds.
    Path(empty_task["file_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(empty_task["file_path"]).write_text("   \n\t ", encoding="utf-8")
    dispatch_call({"project": str(api_proj), "workflow": "ponder_forge", "action": "update", "run_id": r_sec, "request_id": "s1",
                   "input": {"op": "record_delivery", "delivery_id": empty_task["task_id"], "status": "started", "host_agent_id": "h1"}})
    dispatch_call({"project": str(api_proj), "workflow": "ponder_forge", "action": "update", "run_id": r_sec, "request_id": "s2",
                   "input": {"op": "record_delivery", "delivery_id": empty_task["task_id"], "status": "ended"}})
    reply_file = tmp_path / "recovered_reply.md"
    reply_file.write_text("# Recovered full report\nSolid content.\n", encoding="utf-8")
    rec_res = dispatch_call({"project": str(api_proj), "workflow": "ponder_forge", "action": "update", "run_id": r_sec, "request_id": "s3",
                             "input": {"op": "recover_delivery", "delivery_id": empty_task["task_id"], "reply_path": str(reply_file)}})
    assert rec_res["ok"] is True and "Recovered full report" in Path(empty_task["file_path"]).read_text(encoding="utf-8")

    # Limit clamping on status (-1 clamps to 1; bool raises ValueError).
    st_clamped = dispatch_call({"project": str(api_proj), "workflow": "ponder_forge", "action": "status", "run_id": r_sec, "limit": -1})
    assert len(st_clamped["assignments"]) == 1
    with pytest.raises(ValueError, match="limit"):
        dispatch_call({"project": str(api_proj), "workflow": "ponder_forge", "action": "status", "run_id": r_sec, "limit": True})

    # Idea-Spark action="update" with request_id is idempotent and rejects mismatched payloads; dotted room_id works with Handoffs.status.
    is_open = dispatch_call({"project": str(api_proj), "workflow": "idea_spark", "action": "open", "goal": "Idem update", "request_id": "is-open"})
    is_room = is_open["room_id"]
    upd1 = dispatch_call({
        "project": str(api_proj), "workflow": "idea_spark", "action": "update",
        "room_id": is_room, "request_id": "is-upd-1",
        "input": {"messages": [{"agent_id": "parent", "content": "Hello once"}]},
    })
    upd2 = dispatch_call({
        "project": str(api_proj), "workflow": "idea_spark", "action": "update",
        "room_id": is_room, "request_id": "is-upd-1",
        "input": {"messages": [{"agent_id": "parent", "content": "Hello once"}]},
    })
    assert upd1["ok"] is True and upd2["ok"] is True and upd2.get("idempotent") is True
    is_status = dispatch_call({"project": str(api_proj), "workflow": "idea_spark", "action": "status", "room_id": is_room})
    assert is_status["counts"]["messages"] == 1
    with pytest.raises(ValueError, match="different allocation input"):
        dispatch_call({
            "project": str(api_proj), "workflow": "idea_spark", "action": "update",
            "room_id": is_room, "request_id": "is-upd-1",
            "input": {"messages": [{"agent_id": "parent", "content": "Different"}]},
        })
    dotted = Handoffs({"workflow": "idea_spark", "room_id": "room.v1"}).status(None, 20)
    assert dotted["index_path"].endswith("idea_spark_room.v1.json")
    with pytest.raises(ValueError, match="scope"):
        Handoffs({"workflow": "idea_spark", "room_id": "room..bad"}).status(None, 20)


def test_r3_verifier_firewall_retired_superseder_double_check_managed_run_and_jsonl(state, run, tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from kvasir_agent.services.research_state import ResearchState

    rid = run["run_id"]
    _resolve_board(state, rid)

    # 1. Verifier <attach> expansion disabled: no crash on unknown tag and no raw-report firewall leak.
    w_scout = prepare_delegations(state, rid, {"tasks": [{"agent": "scout_a", "prompt": "Gather raw data"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid, "task_id": w_scout["task_id"], "content": "RAW_SCOUT_SECRET_BODY"})
    w_other = prepare_delegations(state, rid, {"tasks": [{"agent": "scout_b", "prompt": "Second view"}]})["assignments"][0]
    rep_b = ingest_report(state, {"run_id": rid, "task_id": w_other["task_id"], "content": "Quotes literal <attach agent=\"foo\"/>"})
    rep_a = state.list_rows("reports", rid)[0]

    draft_with_tags = "# Draft\nLiteral <attach agent=\"foo\"/> and <attach agent=\"scout_a\"/>.\n"
    fv_task = verify_run(state, rid, {"mode": "final", "draft": draft_with_tags})["assignments"][0]
    assert "<attach agent=\"foo\"/>" in fv_task["prompt"]
    assert "<attach agent=\"scout_a\"/>" in fv_task["prompt"]
    assert "RAW_SCOUT_SECRET_BODY" not in fv_task["prompt"]
    assert "frozen_attachments" not in fv_task
    fv_rep = ingest_report(state, {"run_id": rid, "task_id": fv_task["task_id"], "content": "Final verdict draft check."})

    lv_task = verify_run(state, rid, {"mode": "local", "conflict": "Compare <attach agent=\"foo\"/>", "report_ids": [rep_a["report_id"], rep_b["report_id"]]})["assignments"][0]
    lv_rep = ingest_report(state, {"run_id": rid, "task_id": lv_task["task_id"], "content": "Local verdict."})
    assert "<attach agent=\"foo\"/>" in lv_task["prompt"]

    # 2. Mode mismatch & double check_report overwrite blocked.
    with pytest.raises(ValueError, match="final Stage-1 verifier report"):
        verify_run(state, rid, {"mode": "check_report", "draft": draft_with_tags, "first_report_id": lv_rep["report_id"]})
    with pytest.raises(ValueError, match="does not match verifier_mode"):
        record_verdict(state, rid, {
            "verifier_mode": "final", "verifier_task_id": lv_task["task_id"],
            "verdict": "pass", "repair_kind": "none", "rationale": "Wrong mode task.",
        })

    register_claims(state, rid, {"claims": [
        {"claim_id": "C1", "statement": "Base analytical claim.", "evidence_kind": "analytical"},
    ]})
    v1 = record_verdict(state, rid, {
        "verifier_mode": "final", "verifier_task_id": fv_task["task_id"],
        "verdict": "revise", "repair_kind": "research", "rationale": "C1 fails.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample"}],
    })
    chk1 = verify_run(state, rid, {"mode": "check_report", "draft": draft_with_tags, "first_report_id": fv_rep["report_id"]})["assignments"][0]
    chk1_rep = ingest_report(state, {"run_id": rid, "task_id": chk1["task_id"], "content": "Confirmed."})
    with pytest.raises(ValueError, match="final Stage-1 verifier report"):
        verify_run(state, rid, {"mode": "check_report", "draft": draft_with_tags, "first_report_id": chk1_rep["report_id"]})
    with pytest.raises(ValueError, match="does not match verifier_mode"):
        record_verdict(state, rid, {
            "verifier_mode": "check_report", "verifier_task_id": lv_task["task_id"],
            "confirmation_of": v1["verdict_id"], "confirmation_status": "confirmed",
            "verdict": "revise", "repair_kind": "research", "rationale": "Local task cannot check_report.",
        })
    v2 = record_verdict(state, rid, {
        "verdict_id": "v_chk_first", "verifier_mode": "check_report", "verifier_task_id": chk1["task_id"],
        "confirmation_of": v1["verdict_id"], "confirmation_status": "confirmed",
        "verdict": "revise", "repair_kind": "research", "rationale": "Confirmed C1 failure.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample"}],
    })
    v2_idem = record_verdict(state, rid, {
        "verdict_id": "v_chk_first", "verifier_mode": "check_report", "verifier_task_id": chk1["task_id"],
        "confirmation_of": v1["verdict_id"], "confirmation_status": "confirmed",
        "verdict": "revise", "repair_kind": "research", "rationale": "Confirmed C1 failure.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Counterexample"}],
    })
    assert v2_idem["idempotent"] is True and v2_idem["verdict_id"] == v2["verdict_id"]

    chk2 = verify_run(state, rid, {"mode": "check_report", "draft": draft_with_tags, "first_report_id": fv_rep["report_id"]})["assignments"][0]
    with pytest.raises(ValueError, match="already has a check_report verdict"):
        record_verdict(state, rid, {
            "verifier_mode": "check_report", "verifier_task_id": chk2["task_id"],
            "confirmation_of": v1["verdict_id"], "confirmation_status": "needs_correction",
            "verdict": "pass", "repair_kind": "none", "rationale": "Try to overwrite Stage-2 confirmation.",
        })
    assert evaluate_claim_trust(state, rid)["needs_research_repair"] is True

    # 3. Retired superseder cannot erase a revoked claim or serve as superseded_by.
    register_claims(state, rid, {"claims": [
        {"claim_id": "C2", "statement": "Unverified replacement.", "evidence_kind": "analytical", "supersedes": ["C1"]},
    ]})
    retire_claims(state, rid, {"claim_ids": ["C2"], "reason": "Drop unverified C2"})
    trust_after = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert trust_after["C2"]["retired"] is True and trust_after["C2"]["active"] is False
    assert trust_after["C1"]["active"] is True and trust_after["C1"]["current_trust"] == "revoked"
    assert trust_after["C1"]["superseded_by"] == []
    assert any("blocked_claims:C1" in b for b in evaluate_gate(state, rid, draft=draft_with_tags)["blockers"])

    with pytest.raises(ValueError, match="retired or inactive"):
        retire_claims(state, rid, {"claim_ids": ["C1"], "reason": "Try retired superseder", "superseded_by": "C2"})

    register_claims(state, rid, {"claims": [
        {"claim_id": "C3", "statement": "Active replacement.", "evidence_kind": "analytical"},
    ]})
    retire_claims(state, rid, {"claim_ids": ["C1"], "reason": "Superseded by C3", "superseded_by": "C3"})
    assert {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}["C1"]["retired"] is True
    retire_claims(state, rid, {"claim_ids": ["C3"], "reason": "Drop C3 too"})
    restored = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid)["claims"]}
    assert restored["C3"]["retired"] is True
    assert restored["C1"]["retired"] is False and restored["C1"]["active"] is True

    # 4. Transactional events.jsonl flushes on commit and discards on rollback.
    events_lines = [json.loads(line) for line in state.events_path(rid).read_text(encoding="utf-8").splitlines()]
    event_types = [e["event_type"] for e in events_lines]
    assert "task_created" in event_types
    assert "verdict_created" in event_types
    assert "claim_retired" in event_types
    before_count = len(events_lines)
    with pytest.raises(ValueError, match="different assignment"):
        prepare_delegations(
            state, rid,
            {"tasks": [{"agent": "ok_rollback", "prompt": "P1"}, {"agent": "bad_dup", "prompt": "P2"}]},
            allocation_ids=["task_rb_1", w_scout["task_id"]],
        )
    after_lines = [json.loads(line) for line in state.events_path(rid).read_text(encoding="utf-8").splitlines()]
    assert len(after_lines) == before_count

    # 5. Kvasir-initialized project rejects hallucinated managed_run before closing run, and _verify_claim_map catches errors.
    kproj = tmp_path / "kvasir_managed_check"
    kproj.mkdir()
    ResearchState(str(kproj)).initialize()
    monkeypatch.setenv("DELPHI_HOME", str(kproj / ".kvasir" / "delphi"))
    op = dispatch_call({
        "project": str(kproj), "workflow": "ponder_forge", "action": "open",
        "goal": "Check managed_run validation", "request_id": "op-mr",
    })
    mr_run = op["run_id"]
    draft_file = kproj / "draft.md"
    draft_file.write_text("# Answer\nResult.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="failed Kvasir verification"):
        dispatch_call({
            "project": str(kproj), "workflow": "ponder_forge", "action": "finish",
            "run_id": mr_run, "file_path": str(draft_file),
            "input": {"embedded_receipts": [{
                "kind": "managed_run", "run_id": "r_hallucinated_999",
                "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 0.99,
            }]},
        })
    st_open = dispatch_call({"project": str(kproj), "workflow": "ponder_forge", "action": "status", "run_id": mr_run})
    assert st_open["status"] not in {"completed", "partial"}

    import importlib
    pf_api = importlib.import_module("delphi.ponder-forge.api")
    missing_res = pf_api._verify_claim_map(str(kproj), None)
    assert missing_res == {"checked": False, "ok": False, "issues": [], "reason": "claim_map_missing"}
    monkeypatch.setattr(
        "kvasir_agent.services.evidence.EvidenceService.verify_claim_map_file",
        lambda _self, _p: (_ for _ in ()).throw(OSError("simulated verify io failure")),
    )
    err_res = pf_api._verify_claim_map(str(kproj), str(draft_file))
    assert err_res["checked"] is False and err_res["ok"] is False
    assert err_res["issues"] == ["simulated verify io failure"]


def test_r4_check_report_binding_prepare_firewall_managed_run_crosscheck_and_chained_retire(
    state, run, tmp_path, monkeypatch
):
    import time

    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from kvasir_agent.services.evidence import EvidenceService
    from kvasir_agent.services.research_state import ResearchState

    # 1. check-report-draft-swap-bypass: verify_run, record_verdict, and evaluate_gate binding.
    rid = run["run_id"]
    _resolve_board(state, rid)
    draft_a = "# Answer A\nOriginal broken claim.\n"
    draft_b = "# Answer B\nSwapped different draft.\n"
    fv1 = verify_run(state, rid, {"mode": "final", "draft": draft_a})["assignments"][0]
    fv1_rep = ingest_report(state, {"run_id": rid, "task_id": fv1["task_id"], "content": "Revise: research needed."})
    v1 = record_verdict(state, rid, {
        "verifier_mode": "final", "verifier_task_id": fv1["task_id"],
        "verdict": "revise", "repair_kind": "research", "rationale": "Draft A has gap.",
        "findings": [{"scope": "draft", "severity": "gap", "reason": "Missing derivation"}],
    })

    with pytest.raises(ValueError, match="does not match Stage-1 verifier's frozen draft"):
        verify_run(state, rid, {"mode": "check_report", "draft": draft_b, "first_report_id": fv1_rep["report_id"]})

    with pytest.raises(ValueError, match="does not match Stage-1 verdict's draft_sha256"):
        record_verdict(state, rid, {
            "verifier_mode": "check_report",
            "confirmation_of": v1["verdict_id"],
            "confirmation_status": "needs_correction",
            "verdict": "pass",
            "repair_kind": "none",
            "draft_sha256": sha256_text(draft_b),
            "rationale": "Attempted draft swap on check_report.",
        })

    fv2 = verify_run(state, rid, {"mode": "final", "draft": draft_a})["assignments"][0]
    fv2_rep = ingest_report(state, {"run_id": rid, "task_id": fv2["task_id"], "content": "Second final review."})
    chk_for_fv2 = verify_run(state, rid, {"mode": "check_report", "draft": draft_a, "first_report_id": fv2_rep["report_id"]})["assignments"][0]
    with pytest.raises(ValueError, match="different Stage-1 verifier task"):
        record_verdict(state, rid, {
            "verifier_mode": "check_report",
            "verifier_task_id": chk_for_fv2["task_id"],
            "confirmation_of": v1["verdict_id"],
            "confirmation_status": "needs_correction",
            "verdict": "pass",
            "repair_kind": "none",
            "rationale": "Wrong Stage-1 task binding.",
        })

    run_gate = state.create_run("Gate overturn draft check", "general_research")
    rid_g = run_gate["run_id"]
    _resolve_board(state, rid_g)
    v_nodraft = record_verdict(state, rid_g, {
        "verifier_mode": "final", "verdict": "revise", "repair_kind": "presentation",
        "rationale": "Legacy verdict without draft hash.",
        "findings": [{"scope": "draft", "severity": "error", "reason": "Typo"}],
    })
    record_verdict(state, rid_g, {
        "verifier_mode": "check_report", "confirmation_of": v_nodraft["verdict_id"],
        "confirmation_status": "needs_correction", "verdict": "pass", "repair_kind": "none",
        "draft_sha256": sha256_text(draft_b), "rationale": "Overturned for draft B.",
    })
    gate_a = evaluate_gate(state, rid_g, draft=draft_a)
    assert gate_a["pass"] is False and "draft_changed_after_verification" in gate_a["blockers"]
    assert evaluate_gate(state, rid_g, draft=draft_b)["pass"] is True

    # 2. prepare-forges-verifier-and-bypasses-firewall: schema check, internal gate, and verifier followup firewall.
    w_secret = prepare_delegations(state, rid, {"tasks": [{"agent": "scout_r4", "prompt": "Collect raw info"}]})["assignments"][0]
    ingest_report(state, {"run_id": rid, "task_id": w_secret["task_id"], "content": "RAW_SCOUT_SECRET_R4"})

    with pytest.raises(ValueError, match="verifier_mode and frozen_inputs are internal"):
        prepare_delegations(state, rid, {"tasks": [{
            "agent": "rubber_stamp", "prompt": "Fake verifier", "verifier_mode": "final",
            "frozen_inputs": {"mode": "final", "draft_sha256": sha256_text(draft_a)},
        }]})
    with pytest.raises(ValueError, match="verifier_mode and frozen_inputs are internal"):
        prepare_delegations(state, rid, {"tasks": [{
            "agent": "rubber_stamp", "prompt": "Fake frozen", "frozen_inputs": {"mode": "final"},
        }]})

    vf_direct = prepare_delegations(state, rid, {"tasks": [{
        "agent": "final_verifier_followup",
        "prompt": 'Followup check <attach agent="scout_r4"/>',
    }]})["assignments"][0]
    assert '<attach agent="scout_r4"/>' in vf_direct["prompt"]
    assert "RAW_SCOUT_SECRET_R4" not in vf_direct["prompt"]
    assert "frozen_attachments" not in vf_direct
    assert "held_sources_manifest" not in vf_direct

    proj_fw = tmp_path / "ponder_fw_r4"
    proj_fw.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(proj_fw / ".kvasir" / "delphi"))
    fw_open = dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "open",
        "goal": "Firewall check", "request_id": "fw-open",
    })
    fw_rid = fw_open["run_id"]
    with pytest.raises(ValueError, match="Input fields"):
        dispatch_call({
            "project": str(proj_fw), "workflow": "ponder_forge", "action": "prepare",
            "run_id": fw_rid, "request_id": "fw-forge",
            "input": {"tasks": [{
                "agent": "rubber_stamp",
                "prompt": 'Check <attach agent="scout"/>',
                "verifier_mode": "final",
                "frozen_inputs": {"mode": "final", "draft_sha256": sha256_text(draft_a)},
            }]},
        })
    scout_prep = dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "prepare",
        "run_id": fw_rid, "request_id": "fw-scout",
        "input": {"tasks": [{"agent": "scout", "prompt": "Gather raw secret"}]},
    })["assignments"][0]
    Path(scout_prep["file_path"]).write_text("SCOUT_FIREWALL_SECRET_BODY", encoding="utf-8")
    dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "collect",
        "run_id": fw_rid, "receipt_paths": [scout_prep["receipt_path"]],
    })
    fw_draft = proj_fw / "draft.md"
    fw_draft.write_text("# Draft\nClean answer.\n", encoding="utf-8")
    fw_ver = dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "verify",
        "run_id": fw_rid, "request_id": "fw-ver",
        "input": {"mode": "final", "draft_path": str(fw_draft)},
    })["assignments"][0]
    dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "update",
        "run_id": fw_rid, "request_id": "fw-ver-start",
        "input": {"op": "record_delivery", "delivery_id": fw_ver["delivery_id"], "status": "started", "host_agent_id": "h-ver"},
    })
    dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "update",
        "run_id": fw_rid, "request_id": "fw-ver-end",
        "input": {"op": "record_delivery", "delivery_id": fw_ver["delivery_id"], "status": "ended"},
    })
    Path(fw_ver["file_path"]).write_text("Initial verifier report.", encoding="utf-8")
    dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "collect",
        "run_id": fw_rid, "receipt_paths": [fw_ver["receipt_path"]],
    })
    fw_followup = dispatch_call({
        "project": str(proj_fw), "workflow": "ponder_forge", "action": "update",
        "run_id": fw_rid, "request_id": "fw-ver-followup",
        "input": {
            "op": "followup",
            "delivery_id": fw_ver["delivery_id"],
            "task": 'Re-check literal <attach agent="scout"/> without leaking.',
        },
    })
    assert "SCOUT_FIREWALL_SECRET_BODY" not in fw_followup["instructions"]
    assert '<attach agent="scout"/>' in fw_followup["instructions"]

    # 3. forged-managed-run-receipt-stamped-verified: real Kvasir run cross-check + uninitialized validation.
    kproj = tmp_path / "kvasir_receipt_r4"
    kproj.mkdir()
    ResearchState(str(kproj)).initialize()
    (kproj / "dataset.txt").write_text("sample\n", encoding="utf-8")
    (kproj / "train.py").write_text(
        "import json, os, pathlib\n"
        "print('hello-stdout')\n"
        "out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        "out.write_text(json.dumps({'score': 0.25}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (kproj / "env.json").write_text(json.dumps({
        "schema_version": 1, "env_id": "env_r4",
        "baseline": {"repo_path": "."},
        "protected_files": [{"path": "train.py"}],
        "datasets": [{"path": "dataset.txt"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
    }), encoding="utf-8")
    (kproj / "run_spec.json").write_text(json.dumps({
        "schema_version": 1, "purpose": "baseline",
        "command": [sys.executable, "train.py"], "cwd": ".",
        "environment_path": "env.json", "method_id": "m_r4", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
    }), encoding="utf-8")
    ev_svc = EvidenceService(str(kproj))
    real_rid = ev_svc.run("run_spec.json", "r4-managed-key")["run_id"]
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        run_rec = ev_svc.state.read_run(real_rid)
        if run_rec["status"] == "completed":
            break
        time.sleep(0.05)
    assert run_rec["status"] == "completed" and run_rec["evidence_status"] == "recorded"
    real_stdout_sha = run_rec["execution_receipt"]["stdout_sha256"]
    real_art_sha = run_rec["artifacts"][0]["sha256"]

    monkeypatch.setenv("DELPHI_HOME", str(kproj / ".kvasir" / "delphi"))
    k_open = dispatch_call({
        "project": str(kproj), "workflow": "ponder_forge", "action": "open",
        "goal": "Managed run receipt cross-check", "request_id": "k-open",
    })
    k_rid = k_open["run_id"]
    k_draft = kproj / "final_draft.md"
    k_draft.write_text("# Answer\nScore is 0.25.\n", encoding="utf-8")
    k_ver = dispatch_call({
        "project": str(kproj), "workflow": "ponder_forge", "action": "verify",
        "run_id": k_rid, "request_id": "k-ver",
        "input": {"mode": "final", "draft_path": str(k_draft)},
    })["assignments"][0]
    dispatch_call({
        "project": str(kproj), "workflow": "ponder_forge", "action": "update",
        "run_id": k_rid, "request_id": "k-verdict",
        "input": {
            "op": "record_verdict", "verifier_mode": "final", "verifier_task_id": k_ver["task_id"],
            "verdict": "pass", "repair_kind": "none", "rationale": "Verified managed run score.",
        },
    })

    forged_cases = [
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "verified", "exit_code": 0, "metric": 0.25},
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": 999.9},
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "recorded", "exit_code": 0, "stdout_sha256": "FORGED_NOT_EVEN_HEX"},
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "recorded", "exit_code": 0, "stdout_sha256": "0" * 64},
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "recorded", "exit_code": 0, "artifact_sha256": "f" * 64},
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": True},
        {"kind": "managed_run", "run_id": real_rid, "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": "0.25"},
    ]
    for bad_receipt in forged_cases:
        with pytest.raises(ValueError):
            dispatch_call({
                "project": str(kproj), "workflow": "ponder_forge", "action": "finish",
                "run_id": k_rid, "file_path": str(k_draft),
                "input": {"embedded_receipts": [bad_receipt]},
            })

    good_finish = dispatch_call({
        "project": str(kproj), "workflow": "ponder_forge", "action": "finish",
        "run_id": k_rid, "file_path": str(k_draft),
        "input": {"embedded_receipts": [{
            "kind": "managed_run", "run_id": real_rid, "status": "completed",
            "evidence_status": "recorded", "exit_code": 0, "metric": 0.25,
            "stdout_sha256": real_stdout_sha.upper(), "artifact_sha256": real_art_sha.upper(),
            "forged_note": "must_be_stripped",
        }]},
    })
    assert good_finish["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}
    k_cmap = json.loads(Path(good_finish["claim_map_path"]).read_text(encoding="utf-8"))
    assert k_cmap["embedded_receipts"] == [{
        "kind": "managed_run",
        "run_id": real_rid,
        "status": "completed",
        "evidence_status": "recorded",
        "exit_code": 0,
        "stdout_sha256": real_stdout_sha,
        "artifact_sha256": real_art_sha,
        "metric": 0.25,
        "verified": True,
    }]

    uninit_proj = tmp_path / "uninit_r4"
    uninit_proj.mkdir()
    run_u = state.create_run("Uninit receipt check", "general_research")
    rid_u = run_u["run_id"]
    _resolve_board(state, rid_u)
    for bad_uninit in (
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "custom", "exit_code": 0, "metric": 0.5},
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "stdout_sha256": "BAD"},
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "artifact_sha256": "BAD"},
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": True},
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": float("nan")},
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": float("inf")},
        {"kind": "managed_run", "run_id": "r1", "status": "completed", "evidence_status": "recorded", "exit_code": 0, "metric": "0.5"},
    ):
        with pytest.raises(ValueError):
            render_final_report(state, rid_u, "# U\nOk.\n", project=uninit_proj, embedded_receipts=[bad_uninit])
    u_fin = render_final_report(
        state, rid_u, "# U\nOk.\n", project=uninit_proj,
        embedded_receipts=[{
            "kind": "managed_run", "run_id": "r1", "status": "completed",
            "evidence_status": "recorded", "exit_code": 0, "metric": 0.5, "extra_field": "drop",
        }],
    )
    u_cmap = json.loads(Path(u_fin["claim_map_path"]).read_text(encoding="utf-8"))
    assert u_cmap["embedded_receipts"] == [{
        "kind": "managed_run", "run_id": "r1", "status": "completed",
        "evidence_status": "recorded", "exit_code": 0, "metric": 0.5, "verified": True,
    }]

    # 4. chained-retire-resurrects-and-locks-claims: chained supersession, quarantine, and post-resurrection retire.
    run_c = state.create_run("Chained retire check", "general_research")
    rid_c = run_c["run_id"]
    _resolve_board(state, rid_c)
    register_claims(state, rid_c, {"claims": [
        {"claim_id": "C1", "statement": "Revoked claim 1.", "evidence_kind": "analytical"},
        {"claim_id": "C2", "statement": "Supersedes C1.", "evidence_kind": "analytical", "supersedes": ["C1"]},
        {"claim_id": "C3", "statement": "Final replacement C3.", "evidence_kind": "analytical"},
        {"claim_id": "A1", "statement": "Retire chain 1.", "evidence_kind": "analytical"},
        {"claim_id": "A2", "statement": "Retire chain 2.", "evidence_kind": "analytical"},
        {"claim_id": "A3", "statement": "Retire chain 3.", "evidence_kind": "analytical"},
    ]})
    fv_c = verify_run(state, rid_c, {"mode": "final", "draft": "# Chain\nC3 and A3."})["assignments"][0]
    record_verdict(state, rid_c, {
        "verifier_mode": "final", "verifier_task_id": fv_c["task_id"],
        "verdict": "revise", "repair_kind": "presentation", "rationale": "C1 fails; C3 and A3 verified.",
        "confirmed_claim_ids": ["C3", "A3"],
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "C1", "reason": "Bad step in C1"}],
    })
    retire_claims(state, rid_c, {"claim_ids": ["C2"], "reason": "Replaced by C3", "superseded_by": "C3"})
    retire_claims(state, rid_c, {"claim_ids": ["A1"], "reason": "Replaced by A2", "superseded_by": "A2"})
    retire_claims(state, rid_c, {"claim_ids": ["A2"], "reason": "Replaced by A3", "superseded_by": "A3"})
    trust_c = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_c)["claims"]}
    assert trust_c["C1"]["active"] is False and trust_c["C1"]["superseded_by"] == ["C2"]
    assert trust_c["C2"]["retired"] is True and trust_c["C2"]["active"] is False
    assert trust_c["C3"]["active"] is True
    assert trust_c["A1"]["retired"] is True and trust_c["A1"]["active"] is False
    assert trust_c["A2"]["retired"] is True and trust_c["A2"]["active"] is False
    assert trust_c["A3"]["active"] is True
    fv_c2 = verify_run(state, rid_c, {"mode": "final", "draft": "# Chain\nC3 and A3 only."})["assignments"][0]
    record_verdict(state, rid_c, {
        "verifier_mode": "final", "verifier_task_id": fv_c2["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "All active claims confirmed.",
        "confirmed_claim_ids": ["C3", "A3"],
    })
    assert evaluate_gate(state, rid_c, draft="# Chain\nC3 and A3 only.")["pass"] is True

    # Non-transitive quarantine across chain: analytical -> retrieved -> empirical must NOT suppress analytical.
    register_claims(state, rid_c, {"claims": [
        {"claim_id": "Q1", "statement": "Analytical theorem Q1.", "evidence_kind": "analytical"},
        {"claim_id": "Q2", "statement": "Retrieved bridge Q2.", "evidence_kind": "retrieved", "supersedes": ["Q1"]},
        {"claim_id": "Q3", "statement": "Empirical terminus Q3.", "evidence_kind": "empirical"},
    ]})
    retire_claims(state, rid_c, {"claim_ids": ["Q2"], "reason": "Replaced by Q3", "superseded_by": "Q3"})
    trust_q = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_c)["claims"]}
    assert trust_q["Q2"]["retired"] is True and trust_q["Q2"]["active"] is False
    assert trust_q["Q1"]["active"] is True and trust_q["Q1"]["superseded_by"] == []

    # Resurrected claim can be cleanly retired or re-superseded without permanent parameter-mismatch lock.
    run_r = state.create_run("Resurrection unlock check", "general_research")
    rid_r = run_r["run_id"]
    _resolve_board(state, rid_r)
    register_claims(state, rid_r, {"claims": [
        {"claim_id": "R1", "statement": "Initial R1.", "evidence_kind": "analytical"},
        {"claim_id": "R2", "statement": "Temp R2.", "evidence_kind": "analytical"},
        {"claim_id": "R3", "statement": "Replacement R3.", "evidence_kind": "analytical"},
        {"claim_id": "B1", "statement": "Chain B1.", "evidence_kind": "analytical"},
        {"claim_id": "B2", "statement": "Chain B2.", "evidence_kind": "analytical"},
        {"claim_id": "B3", "statement": "Chain B3.", "evidence_kind": "analytical"},
    ]})
    retire_claims(state, rid_r, {"claim_ids": ["R1"], "reason": "Replaced by R2", "superseded_by": "R2"})
    retire_claims(state, rid_r, {"claim_ids": ["R2"], "reason": "Drop R2"})
    trust_res = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_r)["claims"]}
    assert trust_res["R1"]["retired"] is False and trust_res["R1"]["active"] is True
    retire_claims(state, rid_r, {"claim_ids": ["R1"], "reason": "Re-superseded by R3", "superseded_by": "R3"})
    trust_re = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_r)["claims"]}
    assert trust_re["R1"]["retired"] is True and trust_re["R1"]["superseded_by"] == ["R3"]
    with pytest.raises(ValueError, match="already retired with different parameters"):
        retire_claims(state, rid_r, {"claim_ids": ["R1"], "reason": "Conflicting reason"})

    # Bare retraction of chain terminus B3 resurrects B2 (leaving B1 retired by active B2); dropping B2 resurrects B1.
    retire_claims(state, rid_r, {"claim_ids": ["B1"], "reason": "By B2", "superseded_by": "B2"})
    retire_claims(state, rid_r, {"claim_ids": ["B2"], "reason": "By B3", "superseded_by": "B3"})
    retire_claims(state, rid_r, {"claim_ids": ["B3"], "reason": "Drop B3"})
    trust_b = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_r)["claims"]}
    assert trust_b["B3"]["retired"] is True and trust_b["B3"]["active"] is False
    assert trust_b["B2"]["retired"] is False and trust_b["B2"]["active"] is True
    assert trust_b["B1"]["retired"] is True and trust_b["B1"]["active"] is False
    retire_claims(state, rid_r, {"claim_ids": ["B2"], "reason": "Drop B2 too"})
    trust_b2 = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_r)["claims"]}
    assert trust_b2["B2"]["retired"] is True and trust_b2["B2"]["active"] is False
    assert trust_b2["B1"]["retired"] is False and trust_b2["B1"]["active"] is True
    retire_claims(state, rid_r, {"claim_ids": ["B1"], "reason": "Clean bare retract B1"})
    trust_b3 = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_r)["claims"]}
    assert trust_b3["B1"]["retired"] is True and trust_b3["B1"]["active"] is False and trust_b3["B1"]["superseded_by"] == []


def test_r5_supersession_cycles_deferred_frontier_and_superseded_staleness(state, run):
    rid = run["run_id"]
    _resolve_board(state, rid)

    register_claims(state, rid, {"claims": [
        {"claim_id": "Q0", "statement": "Revoked theorem Q0.", "evidence_kind": "analytical"},
        {"claim_id": "Q1", "statement": "Analytical theorem Q1.", "evidence_kind": "analytical"},
        {"claim_id": "Q2", "statement": "Retrieved bridge Q2.", "evidence_kind": "retrieved", "supersedes": ["Q0", "Q1"]},
        {"claim_id": "Q3", "statement": "Empirical terminus Q3.", "evidence_kind": "empirical"},
    ]})
    fv_q = verify_run(state, rid, {"mode": "final", "draft": "# Q\nQ1 and Q3."})["assignments"][0]
    record_verdict(state, rid, {
        "verifier_mode": "final", "verifier_task_id": fv_q["task_id"],
        "verdict": "revise", "repair_kind": "presentation", "rationale": "Q0 revoked.",
        "confirmed_claim_ids": ["Q1", "Q3"],
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "Q0", "reason": "Q0 false"}],
    })
    retire_claims(state, rid, {"claim_ids": ["Q2"], "reason": "Replaced by Q3", "superseded_by": "Q3"})
    with pytest.raises(ValueError, match="supersession cycle"):
        retire_claims(state, rid, {"claim_ids": ["Q3"], "reason": "Close mixed cycle", "superseded_by": "Q1"})

    register_claims(state, rid, {"claims": [
        {"claim_id": "A", "statement": "Pure retire A.", "evidence_kind": "analytical"},
        {"claim_id": "B", "statement": "Pure retire B.", "evidence_kind": "retrieved"},
        {"claim_id": "C", "statement": "Pure retire C.", "evidence_kind": "empirical"},
    ]})
    retire_claims(state, rid, {"claim_ids": ["A"], "reason": "A->B", "superseded_by": "B"})
    retire_claims(state, rid, {"claim_ids": ["B"], "reason": "B->C", "superseded_by": "C"})
    with pytest.raises(ValueError, match="supersession cycle"):
        retire_claims(state, rid, {"claim_ids": ["C"], "reason": "Close pure retire cycle", "superseded_by": "A"})

    run_leg = state.create_run("Defensive legacy cycle guard", "general_research")
    rid_leg = run_leg["run_id"]
    _resolve_board(state, rid_leg)
    register_claims(state, rid_leg, {"claims": [
        {"claim_id": "LQ0", "statement": "Revoked LQ0.", "evidence_kind": "analytical"},
        {"claim_id": "LQ1", "statement": "Analytical LQ1.", "evidence_kind": "analytical"},
        {"claim_id": "LQ2", "statement": "Retrieved LQ2.", "evidence_kind": "retrieved", "supersedes": ["LQ0", "LQ1"]},
        {"claim_id": "LQ3", "statement": "Empirical LQ3.", "evidence_kind": "empirical", "supersedes": ["LQ2"]},
    ]})
    fv_leg = verify_run(state, rid_leg, {"mode": "final", "draft": "# Legacy\nLQ1."})["assignments"][0]
    record_verdict(state, rid_leg, {
        "verifier_mode": "final", "verifier_task_id": fv_leg["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "Pass.",
        "confirmed_claim_ids": ["LQ1"],
    })
    with state.connect(immediate=True) as conn:
        state.create_verdict(
            run_id=rid_leg, profile=run_leg["profile"], target_type="claim_retirement",
            target_id="LQ3", reviewer_role="coordinator", reviewer_task_id=None,
            verifier_mode="claim_retirement", independent_from_task_id=None,
            verdict="retired", rationale="Legacy cyclic row",
            raw={"claim_id": "LQ3", "superseded_by": "LQ1"}, conn=conn,
        )
    trust_leg = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_leg)["claims"]}
    assert trust_leg["LQ1"]["active"] is True
    assert trust_leg["LQ2"]["active"] is True
    assert evaluate_gate(state, rid_leg, draft="# Legacy\nLQ1.")["pass"] is False

    run_f = state.create_run("Deferred drops frontier peel", "general_research")
    rid_f = run_f["run_id"]
    _resolve_board(state, rid_f)
    register_claims(state, rid_f, {"claims": [
        {"claim_id": "F0", "statement": "Revoked F0.", "evidence_kind": "analytical"},
        {"claim_id": "F1", "statement": "Supported F1.", "evidence_kind": "analytical"},
        {"claim_id": "F2", "statement": "Retrieved F2.", "evidence_kind": "retrieved"},
        {"claim_id": "F3", "statement": "Empirical F3.", "evidence_kind": "empirical"},
    ]})
    fv_f = verify_run(state, rid_f, {"mode": "final", "draft": "# F\nF1 and F3."})["assignments"][0]
    record_verdict(state, rid_f, {
        "verifier_mode": "final", "verifier_task_id": fv_f["task_id"],
        "verdict": "revise", "repair_kind": "presentation", "rationale": "F0 revoked.",
        "confirmed_claim_ids": ["F1", "F3"],
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "F0", "reason": "F0 false"}],
    })
    retire_claims(state, rid_f, {"claim_ids": ["F0"], "reason": "F0->F1", "superseded_by": "F1"})
    retire_claims(state, rid_f, {"claim_ids": ["F1"], "reason": "F1->F2", "superseded_by": "F2"})
    retire_claims(state, rid_f, {"claim_ids": ["F2"], "reason": "F2->F3", "superseded_by": "F3"})
    trust_f = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_f)["claims"]}
    assert trust_f["F0"]["retired"] is True and trust_f["F0"]["active"] is False and trust_f["F0"]["superseded_by"] == ["F1"]
    assert trust_f["F1"]["retired"] is False and trust_f["F1"]["active"] is True
    assert trust_f["F2"]["retired"] is True and trust_f["F2"]["active"] is False
    assert trust_f["F3"]["retired"] is False and trust_f["F3"]["active"] is True
    fv_f2 = verify_run(state, rid_f, {"mode": "final", "draft": "# F\nF1 and F3 final."})["assignments"][0]
    record_verdict(state, rid_f, {
        "verifier_mode": "final", "verifier_task_id": fv_f2["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "F1 and F3 confirmed.",
        "confirmed_claim_ids": ["F1", "F3"],
    })
    assert evaluate_gate(state, rid_f, draft="# F\nF1 and F3 final.")["pass"] is True

    record_verdict(state, rid_f, {
        "verifier_mode": "local", "verdict": "revise", "repair_kind": "research",
        "rationale": "F1 later refuted.",
        "findings": [{"scope": "record", "severity": "error", "target_claim_id": "F1", "reason": "F1 fails"}],
    })
    trust_f_rev = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_f)["claims"]}
    assert trust_f_rev["F1"]["retired"] is False and trust_f_rev["F1"]["active"] is True
    assert trust_f_rev["F0"]["retired"] is False and trust_f_rev["F0"]["active"] is True

    run_s = state.create_run("Supersedes dependent staleness", "math")
    rid_s = run_s["run_id"]
    _resolve_board(state, rid_s)
    register_claims(state, rid_s, {"claims": [
        {"claim_id": "S1", "statement": "Base lemma S1.", "evidence_kind": "analytical"},
        {"claim_id": "S2", "statement": "Corollary S2 from S1.", "evidence_kind": "analytical", "depends_on": ["S1"]},
        {"claim_id": "S3", "statement": "Theorem S3 from S2.", "evidence_kind": "analytical", "depends_on": ["S2"]},
    ]})
    with pytest.raises(ValueError, match="cannot depend on a claim it supersedes"):
        register_claims(state, rid_s, {"claims": [
            {"claim_id": "S_self", "statement": "Self-eating.", "evidence_kind": "analytical", "depends_on": ["S1"], "supersedes": ["S1"]},
        ]})
    with pytest.raises(ValueError, match="cannot depend on a claim it supersedes"):
        register_claims(state, rid_s, {"claims": [
            {"claim_id": "S_trans", "statement": "Transitive-eating.", "evidence_kind": "analytical", "depends_on": ["S2"], "supersedes": ["S1"]},
        ]})
    register_claims(state, rid_s, {"claims": [
        {"claim_id": "S1_v2", "statement": "Replacement S1_v2.", "evidence_kind": "analytical", "supersedes": ["S1"]},
    ]})
    fv_s = verify_run(state, rid_s, {"mode": "final", "draft": "# S\nS1_v2, S2, S3."})["assignments"][0]
    record_verdict(state, rid_s, {
        "verifier_mode": "final", "verifier_task_id": fv_s["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "Verified.",
        "confirmed_claim_ids": ["S1_v2", "S2", "S3"],
    })
    trust_s = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_s)["claims"]}
    assert trust_s["S1"]["active"] is False and trust_s["S1"]["superseded_by"] == ["S1_v2"]
    assert trust_s["S2"]["current_trust"] == "stale_dependency" and "superseded:S1" in trust_s["S2"]["blocked_by"]
    assert trust_s["S3"]["current_trust"] == "stale_dependency" and "stale_dependency:S2" in trust_s["S3"]["blocked_by"]
    gate_s = evaluate_gate(state, rid_s, draft="# S\nS1_v2, S2, S3.")
    assert gate_s["pass"] is False and any("blocked_claims:" in b and "S2" in b for b in gate_s["blockers"])

    retire_claims(state, rid_s, {"claim_ids": ["S1_v2"], "reason": "Drop replacement S1_v2"})
    trust_s_after = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_s)["claims"]}
    assert trust_s_after["S1"]["active"] is True
    assert trust_s_after["S2"]["current_trust"] == "supported" and trust_s_after["S2"]["blocked_by"] == []
    assert trust_s_after["S3"]["current_trust"] == "supported" and trust_s_after["S3"]["blocked_by"] == []

    run_p = state.create_run("Mutual invalidation fixed-point guard", "math")
    rid_p = run_p["run_id"]
    _resolve_board(state, rid_p)
    register_claims(state, rid_p, {"claims": [
        {"claim_id": "PA", "statement": "Claim PA.", "evidence_kind": "analytical"},
        {"claim_id": "PC", "statement": "Claim PC.", "evidence_kind": "analytical"},
        {"claim_id": "PB", "statement": "Claim PB.", "evidence_kind": "analytical", "depends_on": ["PC"], "supersedes": ["PA"]},
        {"claim_id": "PD", "statement": "Claim PD.", "evidence_kind": "analytical", "depends_on": ["PA"], "supersedes": ["PC"]},
    ]})
    fv_p = verify_run(state, rid_p, {"mode": "final", "draft": "# P\nPA PB PC PD."})["assignments"][0]
    record_verdict(state, rid_p, {
        "verifier_mode": "final", "verifier_task_id": fv_p["task_id"],
        "verdict": "pass", "repair_kind": "none", "rationale": "All confirmed.",
        "confirmed_claim_ids": ["PA", "PB", "PC", "PD"],
    })
    trust_p = {c["claim_id"]: c for c in evaluate_claim_trust(state, rid_p)["claims"]}
    assert trust_p["PB"]["current_trust"] == "stale_dependency"
    assert trust_p["PD"]["current_trust"] == "stale_dependency"
    assert evaluate_gate(state, rid_p, draft="# P\nPA PB PC PD.")["pass"] is False
