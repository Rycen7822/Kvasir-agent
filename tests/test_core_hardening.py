"""Regression tests for Round 1 Kvasir core service hardening fixes."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from kvasir_agent.api import call_tool, tools_list_payload
from kvasir_agent.services import evidence_runner
from kvasir_agent.services.clean_overlay import (
    stage_base_snapshot,
    validate_relative_keep_path,
)
from kvasir_agent.services.effort import evaluate_collective_bar, normalize_test_outcomes
from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError
from kvasir_agent.services.leakage import scan_keep_files
from kvasir_agent.services.promotion import deduplicate_observations, evaluate_promotion
from kvasir_agent.services.research_records import ResearchRecords, _canonical_origin
from kvasir_agent.services.research_state import ResearchState, within
from test_comparison_evidence import bound_run, check as check_comparison, protocol_for
from test_evidence_v3 import finish, start, write

ROOT = Path(__file__).resolve().parents[1]


def _make_project(tmp_path: Path):
    state = ResearchState(str(tmp_path))
    state.initialize()
    (tmp_path / "evaluate.py").write_text("# pinned evaluator\n", encoding="utf-8")
    (tmp_path / "data.txt").write_text("fixed data\n", encoding="utf-8")
    env = {
        "schema_version": 1, "env_id": "toy", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "evaluate.py"}],
        "datasets": [{"path": "data.txt", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "flat_key", "path": "score"},
    }
    write(tmp_path / "environment.json", env)
    code = "import os,json,pathlib; p=pathlib.Path(os.environ['KVASIR_RUN_DIR']); (p/'metrics.json').write_text(json.dumps({'score':0.75}))"
    spec = {
        "schema_version": 1, "purpose": "baseline", "command": [sys.executable, "-c", code],
        "cwd": ".", "environment_path": "environment.json", "method_id": "base", "seed": 1,
        "resources": {"timeout_seconds": 10, "max_log_bytes": 4096},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
    }
    write(tmp_path / "run.json", spec)
    return tmp_path, state, spec


def _git_init_commit(repo: Path, files: list[str]) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "add", "--", *files], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True, env=env)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, env=env).strip()


@pytest.mark.parametrize(
    "bad_output",
    [
        "./run.json",
        "run.json/",
        "./result.json",
        "./stdout.log",
        "./stderr.log",
        "./worker.log",
        "./overlay_work/metrics.json",
        "./overlay_tmp/metrics.json",
        "./replay_source/metrics.json",
        "./null_control_tmp/metrics.json",
        ".",
        "./",
    ],
)
def test_control_file_and_staging_output_bypasses_rejected(tmp_path, bad_output):
    root, state, spec = _make_project(tmp_path)
    spec = {**spec, "metrics_path": bad_output, "outputs": [bad_output]}
    write(root / "run.json", spec)
    with pytest.raises(EvidenceError) as exc:
        EvidenceService(str(root)).run("run.json", "bypass-attempt")
    assert exc.value.kind == "invalid_output"
    assert not state.path("runs").exists()


def test_runner_does_not_clobber_completed_or_foreign_starting_run(tmp_path):
    proj = _make_project(tmp_path)
    root, state, _ = proj
    run_id = start(proj, key="done-run")
    done_rec = finish(state, run_id)
    assert done_rec["status"] == "completed" and done_rec["evidence_status"] == "recorded"

    with state.path("events/events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("corrupt-line\n")
    evidence_runner.execute(str(root), run_id)
    after_done = state.read_run(run_id)
    assert after_done["status"] == "completed"
    assert after_done["evidence_status"] == "recorded"
    assert after_done["metric"] == done_rec["metric"]

    foreign_id = "r_foreign_starting"
    foreign_rec = {
        **done_rec,
        "run_id": foreign_id,
        "status": "starting",
        "evidence_status": "pending",
        "worker": {"pid": 99999999, "start": "0", "boot": "foreign-boot"},
    }
    foreign_rec.pop("finished_at", None)
    state.write(f"runs/{foreign_id}/run.json", foreign_rec)
    evidence_runner.execute(str(root), foreign_id)
    after_foreign = state.read_run(foreign_id)
    assert after_foreign["status"] == "starting"
    assert after_foreign["evidence_status"] == "pending"
    assert "error_type" not in after_foreign


def test_git_archive_unlinks_symlink_chain_escape_loop_and_excluded_target(tmp_path):
    repo = tmp_path / "repo"
    (repo / "a" / "b").mkdir(parents=True)
    (repo / "real.txt").write_text("safe\n", encoding="utf-8")
    (repo / "good").symlink_to("real.txt")
    (repo / "a" / "b" / "up").symlink_to("../..")
    (repo / "escape").symlink_to("a/b/up/../../../etc/passwd")
    (repo / "to_git").symlink_to("a/b/up/.git/HEAD")
    (repo / "loop1").symlink_to("loop2")
    (repo / "loop2").symlink_to("loop1")
    _git_init_commit(repo, ["real.txt", "good", "a/b/up", "escape", "to_git", "loop1", "loop2"])

    dst = tmp_path / "out"
    meta = stage_base_snapshot(repo, dst)
    assert meta["method"] == "git_archive"
    assert (dst / "real.txt").read_text(encoding="utf-8") == "safe\n"
    assert (dst / "good").is_symlink() and (dst / "good").resolve() == (dst / "real.txt").resolve()
    assert not (dst / "escape").is_symlink() and not (dst / "escape").exists()
    assert not (dst / "to_git").is_symlink() and not (dst / "to_git").exists()
    assert not (dst / "loop1").is_symlink() and not (dst / "loop2").is_symlink()


def test_subdir_git_archive_uses_cat_file_tree_and_excludes_dirty_files(tmp_path):
    repo = tmp_path / "monorepo"
    sub = repo / "packages" / "sub"
    sub.mkdir(parents=True)
    (sub / "app.py").write_text("VAL = 1\n", encoding="utf-8")
    commit = _git_init_commit(repo, ["packages/sub/app.py"])
    (sub / "dirty.py").write_text("LEAK = True\n", encoding="utf-8")

    dst = tmp_path / "snap_head"
    meta = stage_base_snapshot(sub, dst)
    assert meta == {"method": "git_archive", "resolved_ref": commit}
    assert (dst / "app.py").is_file()
    assert not (dst / "dirty.py").exists()

    dst_ref = tmp_path / "snap_ref"
    meta_ref = stage_base_snapshot(sub, dst_ref, base_ref=commit)
    assert meta_ref == {"method": "git_archive", "resolved_ref": commit}
    assert (dst_ref / "app.py").is_file()

    untracked_sub = repo / "untracked_sub"
    untracked_sub.mkdir()
    (untracked_sub / "x.py").write_text("X = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not tracked"):
        stage_base_snapshot(untracked_sub, tmp_path / "snap_bad", base_ref=commit)


def test_keep_path_rejects_nested_excluded_segments():
    for bad in ("sub/.git/config", "a/b/results.tsv", "dir/.work/scratch.py", "pkg/Kvasir-agent/x.py"):
        with pytest.raises(ValueError, match="excluded namespace"):
            validate_relative_keep_path(bad)
    assert validate_relative_keep_path("sub/candidate.py") == Path("sub/candidate.py")


def test_leakage_diff_catches_lines_starting_with_double_plus(tmp_path):
    base = tmp_path / "base"
    cand = tmp_path / "cand"
    base.mkdir()
    cand.mkdir()
    (tmp_path / "tokens.txt").write_text("SECRET_TOKEN_XYZ\n", encoding="utf-8")
    (base / "model.py").write_text("BASE = 0.5\n", encoding="utf-8")
    (cand / "model.py").write_text(
        "BASE = 0.5\n"
        "\"\"\"\n"
        "++https://evil.example.com/leak\n"
        "++SECRET_TOKEN_XYZ\n"
        "++1.11, 2.22, 3.33\n"
        "\"\"\"\n",
        encoding="utf-8",
    )
    res = scan_keep_files(
        cand,
        ["model.py"],
        project_root=tmp_path,
        token_sources=[{"path": "tokens.txt"}],
        ban_urls=True,
        literal_cap=2,
        base_root=base,
    )
    assert res["ok"] is False
    kinds = {f["kind"] for f in res["findings"]}
    assert {"forbidden_token", "url_or_doi", "dense_numeric_table"} <= kinds


def test_leakage_audit_blocks_null_control_bypasses(tmp_path):
    proj = tmp_path / "leak_bypass"
    proj.mkdir()
    (proj / "eval.py").write_text("print('eval')\n", encoding="utf-8")
    (proj / "candidate.py").write_text("SCORE = 0.8\n", encoding="utf-8")
    (proj / "train.csv").write_text("x,y\n1,0\n2,1\n3,0\n4,1\n", encoding="utf-8")
    (proj / "sub").mkdir()
    (proj / "sub" / "marker.txt").write_text("ok\n", encoding="utf-8")
    _git_init_commit(proj, ["eval.py", "candidate.py", "train.csv", "sub/marker.txt"])
    ResearchState(str(proj)).initialize()
    env_data = {
        "schema_version": 1, "env_id": "e1", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "eval.py", "version": "v1"}],
        "datasets": [{"path": "train.csv", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
    }
    write(proj / "env1.json", env_data)
    write(proj / "env2.json", {**env_data, "env_id": "e2"})
    service = EvidenceService(str(proj))

    real_cmd = [
        sys.executable, "-c",
        "import json, os, pathlib, candidate; "
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': candidate.SCORE}))",
    ]
    decoy_cmd = [
        sys.executable, "-c",
        "import json, os, pathlib; "
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': 0.0}))",
    ]
    base_spec = {
        "schema_version": 2, "purpose": "baseline", "command": real_cmd, "cwd": ".",
        "environment_path": "env1.json", "method_id": "m1", "seed": 1,
        "resources": {"timeout_seconds": 20, "max_log_bytes": 65536},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "clean_overlay": {"enabled": True, "keep_files": ["candidate.py"]},
    }
    write(proj / "cand.json", base_spec)
    cand_id = service.run("cand.json", "cand-1")["run_id"]
    finish(service.state, cand_id)

    null_base = {
        **base_spec,
        "null_control": {"enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 7},
    }
    write(proj / "null_same.json", null_base)
    null_same_id = service.run("null_same.json", "null-same")["run_id"]
    finish(service.state, null_same_id)

    # Missing null_bound must fail even when null_run_ids is non-empty.
    write(proj / "chk_nobound.json", {
        "schema_version": 2, "target": "leakage_audit",
        "candidate_run_id": cand_id, "null_run_ids": [null_same_id],
    })
    res_nobound = service.check("chk_nobound.json")
    assert res_nobound["status"] == "failed"
    assert "missing_null_bound" in res_nobound["issues"]

    # Self-referencing candidate as null_run_id must fail.
    write(proj / "chk_self.json", {
        "schema_version": 2, "target": "leakage_audit",
        "candidate_run_id": cand_id, "null_run_ids": [cand_id], "null_bound": 0.9,
    })
    res_self = service.check("chk_self.json")
    assert res_self["status"] == "failed"
    assert any("null_run_same_as_candidate" in i for i in res_self["issues"])

    # Decoy command + different cwd + different environment must all be caught.
    write(proj / "null_decoy.json", {
        **null_base,
        "command": decoy_cmd,
        "cwd": "sub",
        "environment_path": "env2.json",
    })
    null_decoy_id = service.run("null_decoy.json", "null-decoy")["run_id"]
    finish(service.state, null_decoy_id)
    write(proj / "chk_decoy.json", {
        "schema_version": 2, "target": "leakage_audit",
        "candidate_run_id": cand_id, "null_run_ids": [null_decoy_id], "null_bound": 0.5,
    })
    res_decoy = service.check("chk_decoy.json")
    rep_decoy = json.loads(Path(res_decoy["report_path"]).read_text(encoding="utf-8"))
    assert res_decoy["status"] == "failed"
    assert any("command_mismatch" in i for i in rep_decoy["issues"])
    assert any("cwd_mismatch" in i for i in rep_decoy["issues"])
    assert any("environment_mismatch" in i for i in rep_decoy["issues"])

    # Null run at a different git base_ref must fail overlay_base_ref_mismatch.
    (proj / "extra.txt").write_text("v2\n", encoding="utf-8")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    subprocess.run(["git", "-C", str(proj), "add", "extra.txt"], check=True, env=env)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "v2"], check=True, env=env)
    write(proj / "null_ref2.json", {
        **null_base,
        "null_control": {**null_base["null_control"], "control_seed": 8},
    })
    null_ref2_id = service.run("null_ref2.json", "null-ref2")["run_id"]
    finish(service.state, null_ref2_id)
    write(proj / "chk_ref2.json", {
        "schema_version": 2, "target": "leakage_audit",
        "candidate_run_id": cand_id, "null_run_ids": [null_ref2_id], "null_bound": 0.9,
    })
    res_ref2 = service.check("chk_ref2.json")
    rep_ref2 = json.loads(Path(res_ref2["report_path"]).read_text(encoding="utf-8"))
    assert res_ref2["status"] == "failed"
    assert any("overlay_base_ref_mismatch" in i for i in rep_ref2["issues"])


def test_promotion_gates_on_dedup_fresh_and_unpaired_sample_variance():
    obs_divergent = [
        {"score": 1.0, "code_digest": "c1", "gates": {"acc": 0.95}},
        {"score": 1.0, "code_digest": "c1", "gates": {"acc": 0.10}},
    ]
    distinct, is_det = deduplicate_observations(obs_divergent)
    assert len(distinct) == 2 and is_det is False

    res_dup_gate = evaluate_promotion(
        obs_divergent,
        [{"score": 0.5, "code_digest": "inc", "gates": {"acc": 0.92}}],
        pooled_sd=0.1,
        require_confirmation=False,
        must_not_regress_gates={"acc": {"direction": "maximize", "threshold": 0.90}},
    )
    assert res_dup_gate["status"] == "reject"
    assert "gate_regression:acc" in res_dup_gate["reasons"]

    res_fresh_gate = evaluate_promotion(
        [{"score": 1.0, "code_digest": "c2", "gates": {"acc": 0.95}}],
        [{"score": 0.5, "code_digest": "inc", "gates": {"acc": 0.92}}],
        pooled_sd=0.1,
        require_confirmation=True,
        fresh_obs=[{"score": 1.0, "code_digest": "c2", "gates": {"acc": 0.10}}],
        must_not_regress_gates={"acc": {"direction": "maximize", "threshold": 0.90}},
    )
    assert res_fresh_gate["status"] == "reject"
    assert "gate_regression:acc" in res_fresh_gate["reasons"]

    res_noisy = evaluate_promotion(
        [{"score": 0.1}, {"score": 0.9}, {"score": 0.1}, {"score": 0.9}],
        [{"score": 0.49}, {"score": 0.49}],
        require_confirmation=False,
    )
    assert res_noisy["status"] == "reject"
    assert "gain_within_se" in res_noisy["reasons"]
    assert res_noisy["sigma"] is not None and res_noisy["sigma"] > 0.3
    assert res_noisy["clears_se"] is False


def test_symlink_loop_raises_invalid_path_not_runtimeerror(tmp_path):
    root, _, _ = _make_project(tmp_path)
    (root / "loop_a").symlink_to("loop_b")
    (root / "loop_b").symlink_to("loop_a")
    with pytest.raises(EvidenceError) as exc:
        within(root, "loop_a", exists=True)
    assert exc.value.kind == "invalid_path"

    resp = call_tool("ka_evidence", {"project": str(root), "action": "check", "spec_path": "loop_a"})
    assert resp["ok"] is False
    assert resp["error_type"] == "invalid_path"


def test_effort_normalization_edge_cases_and_null_summary_coercion(tmp_path):
    proj = _make_project(tmp_path)
    assert normalize_test_outcomes({"passed": True, "failed": False, "t1": True}) == {
        "passed": True, "failed": False, "t1": True,
    }
    with pytest.raises(ValueError):
        normalize_test_outcomes({"passed": ["t1"], "failed": 123})
    with pytest.raises(ValueError):
        normalize_test_outcomes({"passed": ["t1"], "failed": ["t1"]})
    with pytest.raises(ValueError):
        normalize_test_outcomes({"status": "ok", "score": 1.0})
    with pytest.raises(ValueError):
        evaluate_collective_bar({"t1": True}, [{"t1": True}, {}])

    bar = evaluate_collective_bar(
        {"t1": True, "t2": False},
        [{"t1": True, "t2": False}],
        effort_summary={"rework_share": None, "net_work_share": None, "merge_conflict_rate": None},
    )
    assert bar["attribution"] == "common_mode_ceiling"

    root, _, _ = proj
    proto = protocol_for(proj)
    write(root / "bad_bar.json", {"status": "ok"})
    write(root / "good_bar.json", {"t1": True})
    proto["collective_bar"] = {
        "team_test_outcomes_path": "good_bar.json",
        "independent_test_outcomes_paths": ["bad_bar.json"],
    }
    write(root / "protocol.json", proto)
    b = bound_run(proj, 1, "baseline", "cb-b")
    bound_run(proj, 1, "experiment", "cb-c", b)
    res, _ = check_comparison(proj)
    assert res["ok"] is True
    assert "collective_bar_unreadable" in res["issues"]


def test_comparison_cost_separation_counts_entries_past_truncation_limit(tmp_path):
    proj = _make_project(tmp_path)
    protocol_for(proj)

    def add_seven_costs(spec):
        spec["cost_path"] = "cost.json"
        entries = [
            {"resource": "wall_seconds", "unit": "s", "basis": "observed", "value": float(i + 1), "scope": "run"}
            for i in range(5)
        ] + [
            {"resource": "cpu_seconds", "unit": "s", "basis": "observed", "value": 2.0, "scope": "search"},
            {"resource": "gpu_seconds", "unit": "s", "basis": "observed", "value": 3.0, "scope": "selected_candidate"},
        ]
        code = (
            "import json, os, pathlib; p = pathlib.Path(os.environ['KVASIR_RUN_DIR']); "
            "(p / 'metrics.json').write_text(json.dumps({'score': 0.8})); "
            f"(p / 'cost.json').write_text(json.dumps({{'schema_version': 1, 'run_id': os.environ['KVASIR_RUN_ID'], 'entries': {entries!r}}}))"
        )
        spec["command"] = [spec["command"][0], "-c", code]

    b = bound_run(proj, 1, "baseline", "cost7-b", change=add_seven_costs)
    bound_run(proj, 1, "experiment", "cost7-c", b)
    _, report = check_comparison(proj)
    base_row = next(r for r in report["attempts"] if r["run_id"] == b)
    assert len(base_row["cost"]["entries"]) == 5
    assert base_row["cost"]["omitted_entries"] == 2
    assert report["cost_separation"] == {
        "run_entries": 5,
        "search_entries": 1,
        "selected_candidate_entries": 1,
        "search_cost_reported": True,
    }


def test_research_inspect_missing_run_preserves_material_issues_and_py310_doi_syntax(tmp_path):
    assert _canonical_origin("https://doi.org/10.1234/ABC.567.,;)\"'") == "doi:10.1234/abc.567"
    src = (ROOT / "kvasir_agent" / "services" / "research_records.py").read_text(encoding="utf-8")
    ast.parse(src, feature_version=(3, 10))

    proj = _make_project(tmp_path)
    root, state, _ = proj
    records = ResearchRecords(str(root))
    run_id = start(proj, key="will-delete")
    finish(state, run_id)
    (root / "target.md").write_text("# Target\n", encoding="utf-8")
    (root / "rev.md").write_text("Review body.\n", encoding="utf-8")
    doc = {
        "schema_version": 1, "record_id": "rev1", "kind": "review", "title": "rev1",
        "content": {"path": "rev.md"}, "dependencies": [], "run_ids": [run_id],
        "metadata": {
            "target": {"path": "target.md"}, "reviewer": "auditor", "outcome": "approved",
            "issues": [], "unresolved": ["still open"], "repair_kind": "research",
        },
    }
    write(root / "rev1.json", doc)
    records.register("rev1.json")
    state.path(f"runs/{run_id}/run.json").unlink()

    issues, rows = records.inspect(["rev1"])
    assert "rev1:approved_review_has_unresolved_issues" in issues
    assert "rev1:approved_review_requires_repair_kind_none" in issues
    assert any(i.startswith(f"rev1:run:{run_id}:") for i in issues)
    assert "reviewer_and_outcome_are_declared" in rows[0]["limitations"]


def test_claim_map_type_checks_and_ponder_contract_alignment(tmp_path):
    root, _, _ = _make_project(tmp_path)
    service = EvidenceService(str(root))

    # Non-list run_ids / record_ids / confirmed_verdict_ids fail with invalid_field_type (never crash or str-iterate).
    write(root / "bad-types.json", {
        "schema_version": 1,
        "claims": [
            {"claim_id": "C_int", "run_ids": 123},
            {"claim_id": "C_str", "confirmed_verdict_ids": "v"},
            {"claim_id": "C_rec", "record_ids": "rec1"},
        ],
    })
    bad_types = service.verify_claim_map_file("bad-types.json")
    assert bad_types["ok"] is False
    assert set(bad_types["issues"]) == {
        "C_int:invalid_field_type",
        "C_str:invalid_field_type",
        "C_rec:invalid_field_type",
    }

    # Ponder report-bound claim passes when sibling reports.json verifies report_id, fails when unknown.
    pdir = root / "ponder_run"
    pdir.mkdir()
    final_md = pdir / "final.md"
    final_md.write_text("# Answer\nGrounded.\n", encoding="utf-8")
    final_sha = hashlib.sha256(final_md.read_bytes()).hexdigest()
    write(pdir / "reports.json", [{"report_id": "pf_rep_1", "run_id": "pf_run_1"}])
    write(pdir / "claim-map.json", {
        "schema_version": 1,
        "run_id": "pf_run_1",
        "deliverable_path": "ponder_run/final.md",
        "deliverable_sha256": final_sha,
        "claims": [
            {
                "claim_id": "C_rep",
                "current_trust": "unregistered_report_bound",
                "report_id": "pf_rep_1",
                "confirmed_verdict_ids": [],
            },
        ],
    })
    assert service.verify_claim_map_file("ponder_run/claim-map.json") == {"checked": True, "ok": True, "issues": []}

    write(pdir / "claim-map-bad-rep.json", {
        "schema_version": 1,
        "run_id": "pf_run_1",
        "claims": [
            {"claim_id": "C_fake", "report_id": "pf_rep_missing", "confirmed_verdict_ids": []},
            {"claim_id": "C_bare", "status": "passed", "report_id": "pf_rep_1"},
        ],
    })
    bad_rep = service.verify_claim_map_file("ponder_run/claim-map-bad-rep.json")
    assert bad_rep["ok"] is False
    assert set(bad_rep["issues"]) == {
        "C_fake:bare_passed_label_without_evidence",
        "C_bare:bare_passed_label_without_evidence",
    }

    # Honest-inconclusive Ponder claim map passes; bare passed claim still rejected.
    write(pdir / "claim-map-inc.json", {
        "schema_version": 1,
        "run_id": "pf_run_1",
        "deliverable_path": "ponder_run/final.md",
        "deliverable_sha256": final_sha,
        "claims": [{"claim_id": "U1", "current_trust": "unverified", "confirmed_verdict_ids": []}],
        "verification": {"latest_final_verdict": {"verdict_id": "pf_v_1", "verdict": "inconclusive"}},
    })
    assert service.verify_claim_map_file("ponder_run/claim-map-inc.json") == {"checked": True, "ok": True, "issues": []}

    # 0-claim partial Ponder claim map passes when deliverable intact, fails if tampered; generic empty fails.
    partial_md = pdir / "partial_final.md"
    partial_md.write_text("# Draft\n\n## Partial result\nReason: budget\n", encoding="utf-8")
    partial_sha = hashlib.sha256(partial_md.read_bytes()).hexdigest()
    write(pdir / "claim-map-partial.json", {
        "schema_version": 1,
        "run_id": "pf_run_1",
        "deliverable_path": "ponder_run/partial_final.md",
        "deliverable_sha256": partial_sha,
        "claims": [],
        "verification": {"latest_final_verdict": None, "needs_research_repair": False},
    })
    assert service.verify_claim_map_file("ponder_run/claim-map-partial.json") == {"checked": True, "ok": True, "issues": []}
    partial_md.write_text("# Tampered\n\n## Partial result\nReason: budget\n", encoding="utf-8")
    tampered = service.verify_claim_map_file("ponder_run/claim-map-partial.json")
    assert tampered["ok"] is False and "deliverable_hash_mismatch" in tampered["issues"]

    write(root / "empty-generic.json", {"schema_version": 1, "claims": []})
    assert service.verify_claim_map_file("empty-generic.json") == {
        "checked": True, "ok": False, "issues": ["invalid_claim_map"],
    }

    # Forged certified trust, pass-like labels, omitted run_id borrowing reports.json, and blocked inconclusive verdicts MUST fail.
    write(pdir / "claim-map-forged.json", {
        "schema_version": 1,
        "run_id": "pf_run_1",
        "claims": [
            {"claim_id": "C_sup", "current_trust": "supported", "report_id": "pf_rep_1", "confirmed_verdict_ids": []},
            {"claim_id": "C_emp", "current_trust": "empirical_confirmed", "confirmed_verdict_ids": []},
            {"claim_id": "C_upper", "status": "PASSED", "report_id": "pf_rep_1"},
            {"claim_id": "C_pass", "status": "pass", "report_id": "pf_rep_1"},
            {"claim_id": "C_ver", "status": "verified", "report_id": "pf_rep_1"},
            {"claim_id": "C_out", "outcome": "passed", "report_id": "pf_rep_1"},
            {"claim_id": "C_ok", "verdict": "ok", "current_trust": "unverified"},
            {"claim_id": "C_generic_none"},
        ],
        "verification": {"latest_final_verdict": {"verdict_id": "pf_v_1", "verdict": "inconclusive", "repair_kind": "none"}},
    })
    forged = service.verify_claim_map_file("ponder_run/claim-map-forged.json")
    assert forged["ok"] is False
    assert set(forged["issues"]) == {
        f"{cid}:bare_passed_label_without_evidence"
        for cid in ("C_sup", "C_emp", "C_upper", "C_pass", "C_ver", "C_out", "C_ok", "C_generic_none")
    }

    # Omitting top-level run_id cannot borrow a Ponder sibling reports.json whose rows have run_id set.
    write(pdir / "claim-map-no-runid.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C_borrow", "current_trust": "unregistered_report_bound", "report_id": "pf_rep_1"}],
    })
    borrowed = service.verify_claim_map_file("ponder_run/claim-map-no-runid.json")
    assert borrowed["ok"] is False and borrowed["issues"] == ["C_borrow:bare_passed_label_without_evidence"]

    # Blocked inconclusive verdicts (repair_kind=research, needs_research_repair=True, needs_correction) cannot certify claims.
    for name, verif in [
        ("repair_research", {"latest_final_verdict": {"verdict_id": "v1", "verdict": "inconclusive", "repair_kind": "research"}}),
        ("needs_repair", {"latest_final_verdict": {"verdict_id": "v1", "verdict": "inconclusive", "repair_kind": "none"}, "needs_research_repair": True}),
        ("needs_corr", {
            "latest_final_verdict": {"verdict_id": "v1", "verdict": "inconclusive", "repair_kind": "none"},
            "latest_confirmation": {"confirmation_status": "needs_correction"},
        }),
    ]:
        write(pdir / f"claim-map-{name}.json", {
            "schema_version": 1,
            "run_id": "pf_run_1",
            "claims": [{"claim_id": "U1", "current_trust": "unverified", "confirmed_verdict_ids": []}],
            "verification": verif,
        })
        blocked_inc = service.verify_claim_map_file(f"ponder_run/claim-map-{name}.json")
        assert blocked_inc["ok"] is False and blocked_inc["issues"] == ["U1:bare_passed_label_without_evidence"], (name, blocked_inc)

    # Top-level pass-like labels block 0-claim partial claim maps.
    for label_field, label_val in (("status", "PASSED"), ("status", "verified"), ("outcome", "ok")):
        write(pdir / f"empty-pass-{label_field}-{label_val}.json", {
            "schema_version": 1, label_field: label_val, "partial": True, "claims": [],
        })
        res_ep = service.verify_claim_map_file(f"ponder_run/empty-pass-{label_field}-{label_val}.json")
        assert res_ep == {"checked": True, "ok": False, "issues": ["invalid_claim_map"]}


def test_packaging_includes_mcp_and_public_catalog_budget():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force_include = data["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include.get("mcp") == "mcp"
    assert len(json.dumps(tools_list_payload(), separators=(",", ":"))) < 5500
