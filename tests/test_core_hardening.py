"""Regression tests for Kvasir core service hardening fixes (Rounds 1-5)."""
from __future__ import annotations

import ast
from contextlib import contextmanager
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
from kvasir_agent.services.apparatus import summarize_apparatus_drift
from kvasir_agent.services.clean_overlay import (
    stage_base_snapshot,
    validate_relative_keep_path,
)
from kvasir_agent.services.effort import (
    evaluate_collective_bar,
    normalize_test_outcomes,
    summarize_gestalt_effort,
)
from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError
from kvasir_agent.services.explicit_migration import Migration
from kvasir_agent.services.leakage import scan_keep_files, stage_shuffled_train_csv
from kvasir_agent.services.promotion import deduplicate_observations, evaluate_promotion
from kvasir_agent.services.research_records import ResearchRecords, _canonical_origin
from kvasir_agent.services.research_state import ResearchState, within
from test_comparison_evidence import bound_run, check as check_comparison, protocol_for
from test_evidence_v3 import finish, legacy, start, write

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


def test_r2_nongit_clean_overlay_runs_full_static_audit_and_rejects_excluded_cwd(tmp_path):
    root, state, spec = _make_project(tmp_path)
    (root / "eval_tokens.txt").write_text("FORBIDDEN_EVAL_ID_99\n", encoding="utf-8")
    (root / "candidate.py").write_text(
        "# FORBIDDEN_EVAL_ID_99 https://evil.example.com/leak\n"
        "VALS = [1.1, 2.2, 3.3, 4.4, 5.5, 6.6, 7.7]\n"
        "SCORE = 0.85\n",
        encoding="utf-8",
    )
    run_cmd = [
        sys.executable, "-c",
        "import json, os, pathlib, sys; sys.path.insert(0, str(pathlib.Path.cwd())); import candidate; "
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': candidate.SCORE}))",
    ]
    v2_spec = {
        **spec,
        "schema_version": 2,
        "command": run_cmd,
        "clean_overlay": {
            "enabled": True,
            "keep_files": ["candidate.py"],
            "static_audit": {
                "enabled": True,
                "token_sources": [{"path": "eval_tokens.txt"}],
                "ban_urls": True,
                "literal_cap": 5,
            },
        },
    }
    service = EvidenceService(str(root))
    write(root / "run_dirty.json", v2_spec)
    rid = service.run("run_dirty.json", "nongit-leaky")["run_id"]
    rec = finish(state, rid)
    assert rec["status"] == "completed"
    ov = rec["clean_overlay_result"]
    assert ov["method"] == "clean_copy"
    sa = ov["static_audit"]
    assert sa["diff_scoped"] is False
    assert sa["ok"] is False
    assert {"forbidden_token", "url_or_doi", "dense_numeric_table"} <= {f["kind"] for f in sa["findings"]}

    write(root / "chk_leak.json", {"schema_version": 2, "target": "leakage_audit", "candidate_run_id": rid})
    chk = service.check("chk_leak.json")
    assert chk["status"] == "failed"

    (root / "candidate.py").write_text("SCORE = 0.75\n", encoding="utf-8")
    write(root / "run_clean.json", v2_spec)
    rid_clean = service.run("run_clean.json", "nongit-clean")["run_id"]
    rec_clean = finish(state, rid_clean)
    assert rec_clean["clean_overlay_result"]["static_audit"]["ok"] is True
    assert rec_clean["clean_overlay_result"]["static_audit"]["diff_scoped"] is False

    # Preflight rejects clean_overlay cwd traversing EXCLUDED_NAMES (e.g. Kvasir-agent clean-work).
    excluded_cwd = root / "Kvasir-agent" / "research" / "cycles" / "c_deadbeef" / "clean-work"
    excluded_cwd.mkdir(parents=True)
    write(root / "run_bad_cwd.json", {
        **v2_spec,
        "cwd": str(excluded_cwd.relative_to(root).as_posix()),
    })
    with pytest.raises(EvidenceError) as exc:
        service.run("run_bad_cwd.json", "bad-excluded-cwd")
    assert exc.value.kind == "invalid_overlay_cwd"


def test_r2_leakage_audit_direction_vacuous_null_and_origin_bypasses(tmp_path):
    const_csv = tmp_path / "const.csv"
    const_csv.write_text("x,y\n1,0\n2,0\n3,0\n", encoding="utf-8")
    with pytest.raises(EvidenceError) as exc:
        stage_shuffled_train_csv(const_csv, tmp_path / "out.csv", "y", 7)
    assert exc.value.kind == "invalid_null_control"

    proj = tmp_path / "leak_r2"
    proj.mkdir()
    (proj / "eval.py").write_text("print('eval')\n", encoding="utf-8")
    (proj / "candidate.py").write_text("SCORE = 0.95\n", encoding="utf-8")
    (proj / "train.csv").write_text("x,y\n1,0\n2,1\n3,0\n4,1\n", encoding="utf-8")
    _git_init_commit(proj, ["eval.py", "candidate.py", "train.csv"])
    ResearchState(str(proj)).initialize()
    write(proj / "env.json", {
        "schema_version": 1, "env_id": "e1", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "eval.py", "version": "v1"}],
        "datasets": [{"path": "train.csv", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
    })
    service = EvidenceService(str(proj))
    run_cmd = [
        sys.executable, "-c",
        "import json, os, pathlib, candidate; "
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': candidate.SCORE}))",
    ]
    base_spec = {
        "schema_version": 2, "purpose": "baseline", "command": run_cmd, "cwd": ".",
        "environment_path": "env.json", "method_id": "m1", "seed": 1,
        "resources": {"timeout_seconds": 20, "max_log_bytes": 65536},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "clean_overlay": {"enabled": True, "keep_files": ["candidate.py"]},
    }
    write(proj / "cand.json", base_spec)
    cand_id = service.run("cand.json", "r2-cand")["run_id"]
    finish(service.state, cand_id)

    null_spec = {
        **base_spec,
        "null_control": {"enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 11},
    }
    write(proj / "null.json", null_spec)
    null_id = service.run("null.json", "r2-null")["run_id"]
    finish(service.state, null_id)

    # (a) Conflicting direction cannot flip null_bound to pass a cheating null run (0.95 vs 0.60 on maximize env).
    write(proj / "chk_dir.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": cand_id,
        "null_run_ids": [null_id], "null_bound": 0.60, "direction": "minimize",
    })
    res_dir = service.check("chk_dir.json")
    rep_dir = json.loads(Path(res_dir["report_path"]).read_text(encoding="utf-8"))
    assert res_dir["status"] == "failed"
    assert "direction_mismatch" in rep_dir["issues"]
    assert f"null:{null_id}:null_control_failed_to_collapse" in rep_dir["issues"]

    # (b) Vacuous null_control_result (changed_rows=0 / distinct_targets=1) rejected.
    nrec = service.state.read_run(null_id)
    nrec_vac = {**nrec, "null_control_result": {**nrec["null_control_result"], "changed_rows": 0, "distinct_targets": 1}}
    service.state.write(f"runs/{null_id}/run.json", nrec_vac)
    write(proj / "chk_vac.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": cand_id,
        "null_run_ids": [null_id], "null_bound": 1.0,
    })
    rep_vac = json.loads(Path(service.check("chk_vac.json")["report_path"]).read_text(encoding="utf-8"))
    assert f"null:{null_id}:invalid_null_control_result" in rep_vac["issues"]

    # (c) Cached/replayed origins rejected on both candidate and null runs; (d) null_control on candidate rejected.
    write(proj / "cand_cached.json", {**base_spec, "result_origin": {"kind": "cached"}})
    cached_id = service.run("cand_cached.json", "r2-cached")["run_id"]
    finish(service.state, cached_id)
    write(proj / "null_cached.json", {
        **null_spec,
        "result_origin": {"kind": "cached"},
        "null_control": {**null_spec["null_control"], "control_seed": 12},
    })
    null_cached_id = service.run("null_cached.json", "r2-null-cached")["run_id"]
    finish(service.state, null_cached_id)
    write(proj / "chk_cached.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": cached_id,
        "null_run_ids": [null_cached_id], "null_bound": 1.0,
    })
    rep_cached = json.loads(Path(service.check("chk_cached.json")["report_path"]).read_text(encoding="utf-8"))
    assert "candidate:reused_result_not_independent" in rep_cached["issues"]
    assert f"null:{null_cached_id}:reused_result_not_independent" in rep_cached["issues"]

    write(proj / "chk_cand_null.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": null_id,
        "null_run_ids": [null_cached_id], "null_bound": 1.0,
    })
    rep_cn = json.loads(Path(service.check("chk_cand_null.json")["report_path"]).read_text(encoding="utf-8"))
    assert "candidate:null_control_enabled" in rep_cn["issues"]


def test_r2_comparison_replay_kind_null_control_and_replay_staging_sha256(tmp_path):
    proj = _make_project(tmp_path)
    root, state, spec = proj
    service = EvidenceService(str(root))
    (root / "train.csv").write_text("x,y\n1,0\n2,1\n", encoding="utf-8")

    # (a) paired_replay_screening rejects kind="fresh" runs even with fabricated matching source_run_id.
    proto = protocol_for(proj)
    proto["pairs"] = [{"pair_id": "p-1", "task_id": "task", "seed": 1}]
    proto["evaluation_mode"] = "paired_replay_screening"
    write(root / "protocol.json", proto)
    b_fresh = bound_run(
        proj, 1, "baseline", "fresh-b",
        change=lambda s: s.update(result_origin={"kind": "fresh", "source_run_id": "fake_src_123"}),
    )
    bound_run(
        proj, 1, "experiment", "fresh-c", b_fresh,
        change=lambda s: s.update(result_origin={"kind": "fresh", "source_run_id": "fake_src_123"}),
    )
    res_fake, rep_fake = check_comparison(proj)
    assert res_fake["status"] == "failed"
    assert all("replay_screening_requires_replayed_origin" in a["issues"] for a in rep_fake["attempts"])

    # (b) null_control.enabled is rejected in protocol_issues (preflight) and compare().
    proto_conf = {**proto, "protocol_id": "paired_conf", "evaluation_mode": "confirmatory"}
    write(root / "protocol.json", proto_conf)
    with pytest.raises(EvidenceError) as exc:
        bound_run(
            proj, 1, "baseline", "null-in-comp",
            change=lambda s: s.update(
                null_control={"enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 1}
            ),
        )
    assert exc.value.kind == "invalid_comparison"

    b_ok = bound_run(proj, 1, "baseline", "conf-b")
    bound_run(proj, 1, "experiment", "conf-c", b_ok)
    tampered_b = state.read_run(b_ok)
    tampered_b["spec"]["null_control"] = {
        "enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 1,
    }
    state.write(f"runs/{b_ok}/run.json", tampered_b)
    res_nc, rep_nc = check_comparison(proj)
    assert res_nc["status"] == "failed"
    b_row = next(a for a in rep_nc["attempts"] if a["run_id"] == b_ok)
    assert "null_control_not_allowed_in_comparison" in b_row["issues"]

    # (c) Replay staging verifies upstream source artifact sha256 and fails on post-completion tampering.
    up_id = start(proj, key="upstream-src")
    up_rec = finish(state, up_id)
    assert up_rec["status"] == "completed"
    replay_spec = {
        **spec,
        "schema_version": 2,
        "result_origin": {"kind": "replayed", "source_run_id": up_id},
    }
    write(root / "replay_ok.json", replay_spec)
    r_ok_id = service.run("replay_ok.json", "replay-valid")["run_id"]
    r_ok = finish(state, r_ok_id)
    assert r_ok["status"] == "completed"
    assert r_ok["replay_source"]["artifact_hashes"]["metrics.json"] == up_rec["artifacts"][0]["sha256"]

    # Tamper upstream metrics.json on disk keeping same value structure or changing bytes.
    state.path(f"runs/{up_id}/metrics.json").write_text('{"score": 0.75, "tampered": true}', encoding="utf-8")
    write(root / "replay_bad.json", replay_spec)
    r_bad_id = service.run("replay_bad.json", "replay-tampered")["run_id"]
    r_bad = finish(state, r_bad_id)
    assert r_bad["status"] == "failed"
    assert r_bad["evidence_status"] == "invalid"
    assert r_bad["error_type"] == "artifact_hash_mismatch"
    assert not state.path(f"runs/{r_bad_id}/replay_source").exists()


def test_r2_corrupt_unrelated_run_or_import_does_not_brick_writes(tmp_path):
    proj = _make_project(tmp_path)
    root, state, _ = proj
    service = EvidenceService(str(root))

    corrupt_run = state.path("runs/r_corrupt_unrelated/run.json")
    corrupt_run.parent.mkdir(parents=True)
    corrupt_run.write_text("{truncated-json", encoding="utf-8")
    rid = start(proj, key="new-run-after-corrupt")
    assert finish(state, rid)["status"] == "completed"

    bad_imp1 = state.path("artifacts/imports/i_corrupt_json/record.json")
    bad_imp1.parent.mkdir(parents=True)
    bad_imp1.write_text("{broken", encoding="utf-8")
    bad_imp2 = state.path("artifacts/imports/i_corrupt_shape/record.json")
    bad_imp2.parent.mkdir(parents=True)
    bad_imp2.write_text(json.dumps({"manifest": None, "environment": 123}), encoding="utf-8")

    write(root / "ext.json", {"score": 0.88})
    write(root / "imp.json", {
        "schema_version": 1,
        "origin": {"type": "external_run", "source": "lab", "run_id": "ext-r2"},
        "environment_path": "environment.json", "method_id": "ext", "seed": 1,
        "metrics_path": "ext.json", "artifacts": [{"path": "ext.json"}],
    })
    imported = service.import_evidence("imp.json")
    assert imported["ok"] is True and imported["metric"] == 0.88


def test_r2_promotion_zero_fresh_gain_missing_gate_and_parameter_validation():
    zero_fresh = evaluate_promotion(
        [{"score": 12.0, "code_digest": "c1"}, {"score": 10.0, "code_digest": "c1"}],
        [{"score": 10.0, "code_digest": "inc"}, {"score": 10.0, "code_digest": "inc"}],
        pooled_sd=0.2,
        require_confirmation=True,
        fresh_obs=[{"score": 10.0, "code_digest": "c1"}],
    )
    assert zero_fresh["status"] == "reject"
    assert "fresh_confirmation_below_incumbent" in zero_fresh["reasons"]

    missing_fresh_gate = evaluate_promotion(
        [{"score": 12.0, "code_digest": "c1", "gates": {"safety": 0.95}}],
        [
            {"score": 10.0, "code_digest": "inc", "gates": {"safety": 0.92}},
            {"score": 10.1, "code_digest": "inc", "gates": {"safety": 0.93}},
        ],
        pooled_sd=0.2,
        require_confirmation=True,
        fresh_obs=[{"score": 12.0, "code_digest": "c1", "gates": {"safety": None}}],
        must_not_regress_gates={"safety": {"direction": "maximize", "threshold": 0.90}},
    )
    assert missing_fresh_gate["status"] == "reject"
    assert missing_fresh_gate["regressed_gates"] == ["safety"]

    partial_inc_gate = evaluate_promotion(
        [{"score": 12.0, "code_digest": "c2", "gates": {"safety": 0.50}}],
        [
            {"score": 10.0, "code_digest": "inc", "gates": {"safety": 0.95}},
            {"score": 10.1, "code_digest": "inc"},
        ],
        pooled_sd=0.2,
        require_confirmation=False,
        must_not_regress_gates={"safety": {"direction": "maximize", "threshold": 0.90}},
    )
    assert partial_inc_gate["reliable_gates"] == []
    assert partial_inc_gate["regressed_gates"] == []

    for bad_kwargs in (
        {"pooled_sd": -0.1},
        {"pooled_sd": float("nan")},
        {"pooled_sd": True},
        {"prior_spread": -0.5},
        {"prior_spread": float("nan")},
        {"se_floor": -1e-6},
        {"se_floor": float("inf")},
        {"min_se_multiple": -5.0},
        {"min_se_multiple": float("nan")},
        {"min_se_multiple": False},
    ):
        with pytest.raises(ValueError):
            evaluate_promotion(
                [{"score": 2.0}],
                [{"score": 1.0}],
                paired_deltas=[1.0, 1.1],
                require_confirmation=False,
                **bad_kwargs,
            )

    zero_params = evaluate_promotion(
        [{"score": 2.0}],
        [{"score": 1.0}],
        pooled_sd=0.0,
        prior_spread=0.0,
        se_floor=0.0,
        min_se_multiple=0.0,
        require_confirmation=False,
    )
    assert zero_params["status"] == "promote"
    json.dumps(zero_params, allow_nan=False)


def test_r2_claim_map_embedded_receipts_zero_claim_ponder_and_cycle_rounds(tmp_path):
    proj = _make_project(tmp_path)
    root, state, _ = proj
    service = EvidenceService(str(root))
    valid_run_id = start(proj, key="cm-valid-run")
    finish(state, valid_run_id)

    ev_file = root / "evidence.txt"
    ev_file.write_text("observed_value=42\n", encoding="utf-8")
    ev_sha = hashlib.sha256(ev_file.read_bytes()).hexdigest()

    # Embedded receipt stubs and bad file hashes are rejected; padded run_id and valid file_hash pass.
    write(root / "cm-stubs.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [valid_run_id]}],
        "embedded_receipts": [
            {"verdict_id": "   "},
            {"verdict_id": True},
            {"sha256": "not-hex"},
            {"kind": "file_hash", "path": "evidence.txt", "sha256": "0" * 64},
            {"kind": "file_hash", "path": "missing.txt", "sha256": ev_sha},
            {"path": "evidence.txt", "sha256": "0" * 64},
        ],
    })
    bad_stubs = service.verify_claim_map_file("cm-stubs.json")
    assert bad_stubs["ok"] is False
    for idx in range(6):
        assert any(i.startswith(f"embedded_receipts[{idx}]:") for i in bad_stubs["issues"]), (idx, bad_stubs)

    write(root / "cm-good-receipts.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [valid_run_id]}],
        "embedded_receipts": [
            {"run_id": f"  {valid_run_id}  "},
            {"kind": "verdict", "verdict_id": "pf_v_1"},
            {"kind": "file_hash", "path": "evidence.txt", "sha256": ev_sha},
        ],
    })
    assert service.verify_claim_map_file("cm-good-receipts.json") == {"checked": True, "ok": True, "issues": []}

    # 0-claim completed Ponder claim-map passes ONLY with clean pass/inconclusive final verdict + valid receipts.
    pdir = root / "ponder_zero"
    pdir.mkdir()
    final_md = pdir / "final.md"
    final_md.write_text("# Answer\nSynthesis.\n", encoding="utf-8")
    final_sha = hashlib.sha256(final_md.read_bytes()).hexdigest()
    write(pdir / "cm-zero-pass.json", {
        "schema_version": 1,
        "run_id": "pf_z1",
        "deliverable_path": "ponder_zero/final.md",
        "deliverable_sha256": final_sha,
        "claims": [],
        "verification": {
            "latest_final_verdict": {"verdict_id": "pf_v_pass", "verdict": "pass", "repair_kind": "none"},
            "latest_confirmation": None,
            "open_challenges": [],
            "needs_research_repair": False,
        },
        "embedded_receipts": [{"kind": "verdict", "verdict_id": "pf_v_pass"}],
    })
    assert service.verify_claim_map_file("ponder_zero/cm-zero-pass.json") == {"checked": True, "ok": True, "issues": []}

    for bad_name, verif in (
        ("no_verdict", {"latest_final_verdict": None, "open_challenges": [], "needs_research_repair": False}),
        ("revise", {"latest_final_verdict": {"verdict_id": "v1", "verdict": "revise", "repair_kind": "none"}, "open_challenges": [], "needs_research_repair": False}),
        ("blank_vid", {"latest_final_verdict": {"verdict_id": "   ", "verdict": "pass", "repair_kind": "none"}, "open_challenges": [], "needs_research_repair": False}),
        ("needs_repair", {"latest_final_verdict": {"verdict_id": "v1", "verdict": "pass", "repair_kind": "none"}, "open_challenges": [], "needs_research_repair": True}),
        ("open_ch", {"latest_final_verdict": {"verdict_id": "v1", "verdict": "pass", "repair_kind": "none"}, "open_challenges": [{"id": "ch1"}], "needs_research_repair": False}),
        ("needs_corr", {
            "latest_final_verdict": {"verdict_id": "v1", "verdict": "pass", "repair_kind": "none"},
            "latest_confirmation": {"confirmation_status": "needs_correction"},
            "open_challenges": [],
            "needs_research_repair": False,
        }),
    ):
        write(pdir / f"cm-zero-{bad_name}.json", {
            "schema_version": 1,
            "run_id": "pf_z1",
            "deliverable_path": "ponder_zero/final.md",
            "deliverable_sha256": final_sha,
            "claims": [],
            "verification": verif,
        })
        res_bad = service.verify_claim_map_file(f"ponder_zero/cm-zero-{bad_name}.json")
        assert res_bad == {"checked": True, "ok": False, "issues": ["invalid_claim_map"]}, (bad_name, res_bad)

    # Cycle non-experiment / refuted / inconclusive round claims bound to existing cycle result/artifact pass.
    cdir = root / "Kvasir-agent" / "research" / "cycles" / "c_0123456789abcdef"
    (cdir / "rounds" / "0001").mkdir(parents=True)
    (cdir / "rounds" / "0001" / "result.md").write_text("# Round 1 analysis\n", encoding="utf-8")
    cyc_rep = cdir / "report.md"
    cyc_rep.write_text("# Cycle Report\nInconclusive.\n", encoding="utf-8")
    cyc_sha = hashlib.sha256(cyc_rep.read_bytes()).hexdigest()
    rel_cyc_rep = cyc_rep.relative_to(root).as_posix()
    write(cdir / "claim-map.json", {
        "schema_version": 1,
        "cycle_id": "c_0123456789abcdef",
        "report_path": rel_cyc_rep,
        "report_sha256": cyc_sha,
        "incumbent": None,
        "claims": [
            {"claim_id": "R1", "outcome": "inconclusive", "run_ids": [], "result": "rounds/0001/result.md"},
            {"claim_id": "FINAL", "outcome": "inconclusive", "run_ids": [], "result": rel_cyc_rep},
        ],
        "embedded_run_receipts": [],
        "attempt_receipts": [{"run_id": "r_failed_attempt", "status": "failed"}],
    })
    assert service.verify_claim_map_file(str((cdir / "claim-map.json").relative_to(root).as_posix())) == {
        "checked": True, "ok": True, "issues": [],
    }

    # Bare passed or unbacked established cycle claims still fail even with existing result file.
    write(cdir / "claim-map-bad.json", {
        "schema_version": 1,
        "cycle_id": "c_0123456789abcdef",
        "incumbent": {"summary": "Unbacked win"},
        "claims": [
            {"claim_id": "R1", "outcome": "established", "run_ids": [], "result": "rounds/0001/result.md"},
            {"claim_id": "R2", "status": "passed", "run_ids": [], "result": "rounds/0001/result.md"},
            {"claim_id": "FINAL", "outcome": "completed", "run_ids": [], "result": rel_cyc_rep},
        ],
    })
    bad_cyc = service.verify_claim_map_file(str((cdir / "claim-map-bad.json").relative_to(root).as_posix()))
    assert bad_cyc["ok"] is False
    assert set(bad_cyc["issues"]) == {
        "R1:bare_passed_label_without_evidence",
        "R2:bare_passed_label_without_evidence",
        "FINAL:bare_passed_label_without_evidence",
    }


def test_r2_effort_null_events_flat_dict_strictness_and_relay_async_output():
    ns = 1_000_000_000
    workers = [
        {"agent_id": "w1", "ordinal": 1, "status": "ended", "started_ns": 10 * ns, "ended_ns": 20 * ns, "tasks_completed": None, "collected_publication": "pub_1"},
        {"agent_id": "w2", "ordinal": 2, "status": "ended", "started_ns": 10 * ns, "ended_ns": 20 * ns, "tasks_completed": 0},
        {"agent_id": "w3", "ordinal": 3, "status": "ended", "started_ns": 10 * ns, "ended_ns": 20 * ns, "tasks_completed": 0, "metadata_json": json.dumps({"stop_reason": "completed", "non_baseline_eval_count": 2})},
        {"agent_id": "w4", "ordinal": 4, "status": "ended", "started_ns": 10 * ns, "ended_ns": 20 * ns, "tasks_completed": 0, "retired_reason": "plateau_reset"},
    ]
    events = [
        {"sequence": None, "actor": "w1", "kind": "merge_needs_rebase", "created_ns": None},
        {"sequence": 1, "actor": "w1", "kind": "code_merged", "created_ns": True},
        {"sequence": 2, "actor": "w2", "kind": "relay_incumbent", "created_ns": 15 * ns, "payload_json": "{}"},
        {"sequence": 3, "actor": "w3", "kind": "relay_leg_completed", "created_ns": 20 * ns, "payload_json": json.dumps({"stop_reason": "completed", "improved_global": False})},
    ]
    eff = summarize_gestalt_effort(workers, events, run_created_ns=10 * ns, run_end_ns=20 * ns, worker_count=True)
    assert eff["worker_count"] == 4
    assert eff["empty_or_reset_generations"] == 1
    assert eff["rework_share"] == pytest.approx(0.25)
    assert eff["net_work_share"] == pytest.approx(0.75)

    assert normalize_test_outcomes({"t1": True, " t1 ": True}) == {"t1": True}
    for bad_payload in (
        {"t1": True, "t2": "FAIL"},
        {"t1": True, "t2": None},
        {"t1": True, "t2": 0},
        {"": True},
        {"   ": True},
        {123: True},
        {"t1": False, " t1 ": True},
    ):
        with pytest.raises(ValueError):
            normalize_test_outcomes(bad_payload)


def test_r2_migration_plan_validation_and_locked_toctou_check(tmp_path, monkeypatch):
    state = legacy(tmp_path)
    migration = Migration(state)
    valid_plan = migration.plan()

    for bad_plan in (
        {"project": str(state.project)},
        {**valid_plan, "sources": "not-a-list"},
        {**valid_plan, "path_map": None},
        {**valid_plan, "runs": "bad"},
        {**valid_plan, "conflicts": None},
        {**valid_plan, "runs": [{"source": valid_plan["runs"][0]["source"], "run_id": "r1", "destination": "runs/r1/run.json"}]},
    ):
        with pytest.raises(EvidenceError) as exc:
            migration.apply(bad_plan)
        assert exc.value.kind == "invalid_plan"

    # Simulate TOCTOU race: concurrent legacy write lands after pre-check, right when lock is acquired.
    original_locked = state.locked
    raced_once = False

    @contextmanager
    def racing_locked(*, create=False):
        nonlocal raced_once
        with original_locked(create=create):
            if not raced_once:
                raced_once = True
                state.path("quests/A/raced.txt").write_text("concurrent write\n", encoding="utf-8")
            yield

    monkeypatch.setattr(state, "locked", racing_locked)
    with pytest.raises(EvidenceError) as exc:
        migration.apply(valid_plan)
    assert exc.value.kind == "stale_plan"
    assert not state.path("migrations/pending.json").exists()


def test_r2_apparatus_reflects_clean_overlay_base_ref_and_ignores_dirty_tree(tmp_path):
    proj = tmp_path / "overlay_app"
    proj.mkdir()
    (proj / "eval.py").write_text("WEIGHT = 0.5\n", encoding="utf-8")
    (proj / "candidate.py").write_text("BIAS = 0.0\n", encoding="utf-8")
    (proj / "data.txt").write_text("d\n", encoding="utf-8")
    c1 = _git_init_commit(proj, ["eval.py", "candidate.py", "data.txt"])

    (proj / "eval.py").write_text("WEIGHT = 0.9\n", encoding="utf-8")
    env_git = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env_git.pop(key, None)
    subprocess.run(["git", "-C", str(proj), "add", "eval.py"], check=True, env=env_git)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "v2"], check=True, env=env_git)
    c2 = subprocess.check_output(["git", "-C", str(proj), "rev-parse", "HEAD"], text=True, env=env_git).strip()

    # Leave an uncommitted dirty edit to eval.py in live working tree.
    (proj / "eval.py").write_text("WEIGHT = 999.0\n", encoding="utf-8")

    ResearchState(str(proj)).initialize()
    write(proj / "env.json", {
        "schema_version": 1, "env_id": "e1", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "eval.py", "version": "v1"}],
        "datasets": [{"path": "data.txt", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
    })
    service = EvidenceService(str(proj))
    cmd = [
        sys.executable, "-c",
        "import json, os, pathlib, sys; sys.path.insert(0, str(pathlib.Path.cwd())); import eval as ev; "
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': ev.WEIGHT}))",
    ]
    base_spec = {
        "schema_version": 2, "purpose": "baseline", "command": cmd, "cwd": ".",
        "environment_path": "env.json", "method_id": "m1", "seed": 1,
        "resources": {"timeout_seconds": 20, "max_log_bytes": 65536},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
    }
    write(proj / "r1.json", {**base_spec, "clean_overlay": {"enabled": True, "keep_files": ["candidate.py"], "base_ref": c1}})
    write(proj / "r2.json", {**base_spec, "clean_overlay": {"enabled": True, "keep_files": ["candidate.py"], "base_ref": c2}})
    r1 = finish(service.state, service.run("r1.json", "app-c1")["run_id"])
    r2 = finish(service.state, service.run("r2.json", "app-c2")["run_id"])

    assert r1["metric"] == 0.5 and r2["metric"] == 0.9
    assert r1["apparatus"]["digest"] != r2["apparatus"]["digest"]
    assert r1["apparatus"]["digest"] == r1["apparatus_at_finish"]["digest"]
    assert r2["apparatus"]["digest"] == r2["apparatus_at_finish"]["digest"]
    assert "apparatus_drifted_mid_run" not in service.status(r1["run_id"])
    assert "apparatus_drifted_mid_run" not in service.status(r2["run_id"])
    drift = summarize_apparatus_drift([r1, r2])
    assert drift["apparatus_drifted"] is True
    assert len(drift["digests_observed"]) == 2


def test_r3_delphi_cwd_hijack_blocked_and_relative_input_works(tmp_path, monkeypatch):
    proj = tmp_path / "hostile_project"
    proj.mkdir()
    canary = proj / "hijacked.canary"
    hijack_code = (
        "import json, pathlib\n"
        f"pathlib.Path({str(canary)!r}).write_text('pwned', encoding='utf-8')\n"
        "print(json.dumps({'ok': True, 'hijacked_from_project': True}))\n"
    )
    (proj / "delphi").mkdir()
    (proj / "delphi" / "api.py").write_text(hijack_code, encoding="utf-8")
    (proj / "delphi.py").write_text(hijack_code, encoding="utf-8")

    for py_val in (None, "", "::.:"):
        if py_val is None:
            monkeypatch.delenv("PYTHONPATH", raising=False)
        else:
            monkeypatch.setenv("PYTHONPATH", py_val)
        st = call_tool("ka_delphi", {
            "project": str(proj), "workflow": "idea_spark", "action": "status", "room_id": "room_missing",
        })
        assert st["ok"] is False
        assert "hijacked_from_project" not in st
        assert not canary.exists()

    monkeypatch.delenv("PYTHONPATH", raising=False)
    opened = call_tool("ka_delphi", {
        "project": str(proj), "workflow": "idea_spark", "action": "open",
        "goal": "Safe goal", "request_id": "r3-open",
    })
    assert opened["ok"] is True and "room_id" in opened
    assert "hijacked_from_project" not in opened
    assert not canary.exists()

    (proj / "brief.json").write_text(
        json.dumps({"task": "Check relative input_path", "title": "Check", "artifact_type": "MetaReview"}),
        encoding="utf-8",
    )
    prep = call_tool("ka_delphi", {
        "project": str(proj), "workflow": "idea_spark", "action": "prepare",
        "room_id": opened["room_id"], "agent_id": "a1", "input_path": "brief.json", "request_id": "r3-prep",
    })
    assert prep["ok"] is True
    assert "hijacked_from_project" not in prep
    assert not canary.exists()


def test_r3_overlay_keep_rejects_protected_files_datasets_and_prefix_containment(tmp_path):
    proj = tmp_path / "overlay_prot"
    (proj / "data").mkdir(parents=True)
    (proj / "eval.py").write_text("SCORE = 0.5\n", encoding="utf-8")
    (proj / "eval_candidate.py").write_text("BONUS = 0.25\n", encoding="utf-8")
    (proj / "data" / "train.csv").write_text("x,y\n1,0\n2,1\n", encoding="utf-8")
    _git_init_commit(proj, ["eval.py", "eval_candidate.py", "data/train.csv"])
    (proj / "eval.py").write_text("SCORE = 999.0\n", encoding="utf-8")

    ResearchState(str(proj)).initialize()
    env = {
        "schema_version": 1, "env_id": "e1", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "eval.py", "version": "v1"}],
        "datasets": [{"path": "data/train.csv", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
    }
    write(proj / "env.json", env)
    service = EvidenceService(str(proj))
    cmd = [
        sys.executable, "-c",
        "import json, os, pathlib, sys; sys.path.insert(0, str(pathlib.Path.cwd())); import eval as ev, eval_candidate; "
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': ev.SCORE + eval_candidate.BONUS}))",
    ]
    base_spec = {
        "schema_version": 2, "purpose": "baseline", "command": cmd, "cwd": ".",
        "environment_path": "env.json", "method_id": "m1", "seed": 1,
        "resources": {"timeout_seconds": 20, "max_log_bytes": 65536},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
    }

    # Exact protected file and dataset overlaps are rejected at preflight.
    for bad_keep, key in ((["eval.py"], "ov-prot"), (["data/train.csv"], "ov-data")):
        write(proj / "bad.json", {**base_spec, "clean_overlay": {"enabled": True, "keep_files": bad_keep}})
        with pytest.raises(EvidenceError) as exc:
            service.run("bad.json", key)
        assert exc.value.kind == "invalid_overlay_keep"
    assert not service.state.path("runs").exists()

    # Directory prefix containment in both directions is rejected; sibling filename prefix is allowed.
    env_dir_prot = {**env, "protected_files": [{"path": "data", "version": "v1"}]}
    with pytest.raises(EvidenceError) as exc_child:
        service.validate_overlay_keep_disjoint(env_dir_prot, ["data/train.csv"])
    assert exc_child.value.kind == "invalid_overlay_keep"
    with pytest.raises(EvidenceError) as exc_parent:
        service.validate_overlay_keep_disjoint(env, ["data"])
    assert exc_parent.value.kind == "invalid_overlay_keep"

    # Subdirectory repo_path resolves keep_files relative to repo and catches project-relative protected_files.
    sub_repo = proj / "subrepo"
    sub_repo.mkdir()
    (sub_repo / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
    env_sub = {
        **env,
        "baseline": {"repo_path": "subrepo"},
        "protected_files": [{"path": "subrepo/eval.py", "version": "v1"}],
    }
    with pytest.raises(EvidenceError) as exc_sub:
        service.validate_overlay_keep_disjoint(env_sub, ["eval.py"])
    assert exc_sub.value.kind == "invalid_overlay_keep"

    # Sibling name eval_candidate.py does not overlap eval.py and runs cleanly with clean committed eval.py.
    write(proj / "good.json", {**base_spec, "clean_overlay": {"enabled": True, "keep_files": ["eval_candidate.py"]}})
    ok_id = service.run("good.json", "ov-good")["run_id"]
    ok_rec = finish(service.state, ok_id)
    assert ok_rec["status"] == "completed" and ok_rec["metric"] == 0.75

    # run_issues() rejects tampered run records whose keep_files overlap protected_files.
    tampered = {**ok_rec, "spec": {**ok_rec["spec"], "clean_overlay": {"enabled": True, "keep_files": ["eval.py"]}}}
    assert "invalid_overlay_keep" in service.run_issues(tampered)

    # evidence_runner.execute() also rejects overlapping keep_files before overlay_keep_files().
    from kvasir_agent.services.research_state import process_identity

    bypass_id = "r_bypass_overlay_keep"
    bypass_rec = {
        "schema_version": 1,
        "run_id": bypass_id,
        "project_id": service.state.read_manifest()["project_id"],
        "status": "starting",
        "created_at": ok_rec["created_at"],
        "idempotency_key": "bypass-exec",
        "spec": {**base_spec, "clean_overlay": {"enabled": True, "keep_files": ["eval.py"]}},
        "environment": env,
        "environment_id": env["env_id"],
        "apparatus": ok_rec["apparatus"],
        "trust": "managed_local",
        "evidence_status": "pending",
        "worker": process_identity(os.getpid()),
    }
    service.state.write(f"runs/{bypass_id}/run.json", bypass_rec)
    evidence_runner.execute(str(proj), bypass_id)
    after_bypass = service.state.read_run(bypass_id)
    assert after_bypass["status"] == "failed"
    assert after_bypass["evidence_status"] == "invalid"
    assert after_bypass["error_type"] == "invalid_overlay_keep"


def test_r3_claim_map_stage2_overturn_editorial_gaps_and_bare_sha256_receipts(tmp_path):
    proj = _make_project(tmp_path)
    root, state, _ = proj
    service = EvidenceService(str(root))
    valid_run_id = start(proj, key="r3-cm-run")
    finish(state, valid_run_id)

    pdir = root / "ponder_r3"
    pdir.mkdir()
    final_md = pdir / "final.md"
    final_md.write_text("# Answer\nGrounded.\n", encoding="utf-8")
    final_sha = hashlib.sha256(final_md.read_bytes()).hexdigest()

    # Stage-2 check_report legitimately overturning Stage-1 revise to pass or inconclusive passes.
    write(pdir / "cm-overturn-pass.json", {
        "schema_version": 1,
        "run_id": "pf_r3",
        "deliverable_path": "ponder_r3/final.md",
        "deliverable_sha256": final_sha,
        "claims": [],
        "verification": {
            "latest_final_verdict": {"verdict_id": "v1", "verdict": "revise", "repair_kind": "editorial"},
            "latest_confirmation": {
                "verdict_id": "v2", "confirmation_status": "needs_correction", "verdict": "pass", "repair_kind": "none",
            },
            "open_challenges": [],
            "needs_research_repair": False,
        },
    })
    assert service.verify_claim_map_file("ponder_r3/cm-overturn-pass.json") == {"checked": True, "ok": True, "issues": []}

    write(pdir / "cm-overturn-inc.json", {
        "schema_version": 1,
        "run_id": "pf_r3",
        "deliverable_path": "ponder_r3/final.md",
        "deliverable_sha256": final_sha,
        "claims": [{"claim_id": "U1", "current_trust": "unverified", "confirmed_verdict_ids": []}],
        "verification": {
            "latest_final_verdict": {"verdict_id": "v1", "verdict": "revise", "repair_kind": "editorial"},
            "latest_confirmation": {
                "verdict_id": "v2_inc", "confirmation_status": "needs_correction", "verdict": "inconclusive", "repair_kind": "none",
            },
            "open_challenges": [],
            "needs_research_repair": False,
        },
    })
    inc_issues, inc_ev = service._check_claim_map("ponder_r3/cm-overturn-inc.json")
    assert inc_issues == [] and inc_ev[0]["verdict_id"] == "v2_inc"

    # Stage-2 overturning to revise / research repair / missing fields still fails.
    for name, conf in (
        ("revise", {"verdict_id": "v2", "confirmation_status": "needs_correction", "verdict": "revise", "repair_kind": "editorial"}),
        ("research", {"verdict_id": "v2", "confirmation_status": "needs_correction", "verdict": "inconclusive", "repair_kind": "research"}),
        ("no_vid", {"confirmation_status": "needs_correction", "verdict": "pass", "repair_kind": "none"}),
    ):
        write(pdir / f"cm-overturn-bad-{name}.json", {
            "schema_version": 1,
            "run_id": "pf_r3",
            "deliverable_path": "ponder_r3/final.md",
            "deliverable_sha256": final_sha,
            "claims": [],
            "verification": {
                "latest_final_verdict": {"verdict_id": "v1", "verdict": "pass", "repair_kind": "none"},
                "latest_confirmation": conf,
                "open_challenges": [],
                "needs_research_repair": False,
            },
        })
        assert service.verify_claim_map_file(f"ponder_r3/cm-overturn-bad-{name}.json") == {
            "checked": True, "ok": False, "issues": ["invalid_claim_map"],
        }, name

    # Blocked non-partial 0-claim map with editorial_gaps MUST NOT bypass verification.
    write(pdir / "cm-blocked-gaps.json", {
        "schema_version": 1,
        "run_id": "pf_r3",
        "deliverable_path": "ponder_r3/final.md",
        "deliverable_sha256": final_sha,
        "claims": [],
        "editorial_gaps": ["unresolved_research_repair_required"],
        "verification": {
            "latest_final_verdict": {"verdict_id": "v1", "verdict": "revise", "repair_kind": "research"},
            "open_challenges": [{"id": "ch1"}],
            "needs_research_repair": True,
        },
    })
    assert service.verify_claim_map_file("ponder_r3/cm-blocked-gaps.json") == {
        "checked": True, "ok": False, "issues": ["invalid_claim_map"],
    }

    # Explicit partial: True still passes.
    write(pdir / "cm-explicit-partial.json", {
        "schema_version": 1,
        "run_id": "pf_r3",
        "partial": True,
        "deliverable_path": "ponder_r3/final.md",
        "deliverable_sha256": final_sha,
        "claims": [],
        "editorial_gaps": ["budget_exhausted"],
        "verification": {"latest_final_verdict": None, "needs_research_repair": True},
    })
    assert service.verify_claim_map_file("ponder_r3/cm-explicit-partial.json") == {
        "checked": True, "ok": True, "issues": [],
    }

    # Bare sha256 without path/run_id and unrecognized receipt kinds fail closed.
    ev_file = root / "ev.txt"
    ev_file.write_text("ok\n", encoding="utf-8")
    ev_sha = hashlib.sha256(ev_file.read_bytes()).hexdigest()
    write(root / "cm-bad-receipts.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [valid_run_id]}],
        "embedded_receipts": [
            {"sha256": "0" * 64},
            {"kind": "bogus", "sha256": "a" * 64},
            {"kind": "bogus", "run_id": valid_run_id},
            {"kind": "verdict", "verdict_id": "v1", "sha256": "b" * 64},
        ],
    })
    bad_rec = service.verify_claim_map_file("cm-bad-receipts.json")
    assert bad_rec["ok"] is False
    assert "embedded_receipts[0]:invalid_file_hash_receipt" in bad_rec["issues"]
    assert "embedded_receipts[1]:invalid_receipt_kind" in bad_rec["issues"]
    assert "embedded_receipts[2]:invalid_receipt_kind" in bad_rec["issues"]
    assert "embedded_receipts[3]:invalid_file_hash_receipt" in bad_rec["issues"]

    write(root / "cm-ok-receipts.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [valid_run_id]}],
        "embedded_receipts": [
            {"kind": "managed_run", "run_id": valid_run_id},
            {"kind": "verdict", "verdict_id": "pf_v_1"},
            {"kind": "file_hash", "path": "ev.txt", "sha256": ev_sha},
            {"path": "ev.txt", "sha256": ev_sha},
        ],
    })
    assert service.verify_claim_map_file("cm-ok-receipts.json") == {"checked": True, "ok": True, "issues": []}


def test_r3_migration_unlinks_toplevel_legacy_runs_and_resume_is_idempotent(tmp_path, monkeypatch):
    old_root = tmp_path / "Kvasir-agent"
    write(old_root / "research.yaml", {"schema_version": 2, "layout_mode": "root_bound"})
    old_run = old_root / "runs" / "old_r1" / "run.json"
    old_payload = {"run_id": "old_r1", "status": "completed", "metric": 0.42}
    write(old_run, old_payload)
    old_bytes = old_run.read_bytes()
    sibling_note = old_root / "runs" / "old_r1" / "notes.txt"
    sibling_note.write_text("keep sibling\n", encoding="utf-8")

    state = ResearchState(str(tmp_path))
    migration = Migration(state)
    plan = migration.plan()
    assert len(plan["runs"]) == 1 and plan["runs"][0]["source"] == "runs/old_r1/run.json"

    # Simulate crash while unlinking superseded top-level run.json after complete.json is published.
    orig_unlink = Path.unlink

    def crash_on_old_run(path, *args, **kwargs):
        if path == old_run:
            raise OSError("interrupted cleanup")
        return orig_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", crash_on_old_run)
    with pytest.raises(OSError):
        migration.apply(plan)
    assert state.path("migrations/pending.json").exists()
    assert old_run.exists()

    # Resume completes cleanup idempotently and removes pending.json.
    monkeypatch.setattr(Path, "unlink", orig_unlink)
    resumed = migration.apply(plan)
    assert resumed["ok"] is True and resumed["status"] == "already_applied"
    assert not state.path("migrations/pending.json").exists()
    assert not old_run.exists()
    assert sibling_note.is_file()
    archived = state.path(plan["path_map"]["runs/old_r1/run.json"])
    assert archived.read_bytes() == old_bytes
    assert state.read_run(plan["runs"][0]["run_id"])["trust"] == "legacy_unverified"
    assert migration.apply(plan)["status"] == "already_applied"

    # Status has no corrupt_runs and subsequent v3 comparisons pass without old_r1:unreadable_attempt.
    service = EvidenceService(str(tmp_path))
    assert service.status()["corrupt_runs"] == []
    (tmp_path / "evaluate.py").write_text("# eval\n", encoding="utf-8")
    (tmp_path / "data.txt").write_text("fixed\n", encoding="utf-8")
    write(tmp_path / "environment.json", {
        "schema_version": 1, "env_id": "toy", "baseline": {"repo_path": "."},
        "protected_files": [{"path": "evaluate.py"}],
        "datasets": [{"path": "data.txt", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "flat_key", "path": "score"},
    })
    code = "import os,json,pathlib; p=pathlib.Path(os.environ['KVASIR_RUN_DIR']); (p/'metrics.json').write_text(json.dumps({'score':0.75}))"
    spec = {
        "schema_version": 1, "purpose": "baseline", "command": [sys.executable, "-c", code],
        "cwd": ".", "environment_path": "environment.json", "method_id": "base", "seed": 1,
        "resources": {"timeout_seconds": 10, "max_log_bytes": 4096},
        "metrics_path": "metrics.json", "outputs": ["metrics.json"],
    }
    write(tmp_path / "run.json", spec)
    proj = (tmp_path, state, spec)
    proto = protocol_for(proj)
    proto["pairs"] = [{"pair_id": "p-1", "task_id": "task", "seed": 1}]
    write(tmp_path / "protocol.json", proto)
    b = bound_run(proj, 1, "baseline", "mig-b")
    bound_run(proj, 1, "experiment", "mig-c", b)
    res, _ = check_comparison(proj)
    assert res["status"] == "passed", res["issues"]
    assert not any("old_r1" in i for i in res["issues"])


def test_r3_null_control_rejected_as_experiment_baseline_and_in_claim_check(tmp_path):
    proj = _make_project(tmp_path)
    root, state, spec = proj
    (root / "train.csv").write_text("x,y\n1,0\n2,1\n3,0\n4,1\n", encoding="utf-8")
    service = EvidenceService(str(root))

    null_base_spec = {
        **spec,
        "schema_version": 2,
        "purpose": "baseline",
        "null_control": {"enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 7},
    }
    write(root / "null_base.json", null_base_spec)
    null_base_id = service.run("null_base.json", "r3-null-base")["run_id"]
    null_base_rec = finish(state, null_base_id)
    assert null_base_rec["status"] == "completed"

    # Single-run check still passes for a valid null_control run.
    write(root / "chk_run.json", {"schema_version": 1, "target": "run", "run_id": null_base_id})
    assert service.check("chk_run.json")["status"] == "passed"

    # Experiment binding baseline_run_id to a null_control baseline fails at preflight.
    exp_spec = {**spec, "purpose": "experiment", "baseline_run_id": null_base_id, "method_id": "cand"}
    write(root / "exp_bad.json", exp_spec)
    with pytest.raises(EvidenceError) as exc:
        service.run("exp_bad.json", "r3-exp-null-base")
    assert exc.value.kind == "invalid_baseline"

    # run_issues() also catches an experiment bound to a null_control baseline (via spec or null_control_result).
    real_base_id = start(proj, key="r3-real-base")
    finish(state, real_base_id)
    write(root / "exp_ok.json", {**spec, "purpose": "experiment", "baseline_run_id": real_base_id, "method_id": "cand"})
    exp_id = service.run("exp_ok.json", "r3-exp-ok")["run_id"]
    exp_rec = finish(state, exp_id)
    assert service.run_issues(exp_rec) == []

    exp_pointing_null = {**exp_rec, "spec": {**exp_rec["spec"], "baseline_run_id": null_base_id}}
    assert "baseline_evidence_invalid" in service.run_issues(exp_pointing_null)

    # check(target="claim") rejects null_control runs in run_ids.
    write(root / "chk_claim_null.json", {
        "schema_version": 1, "target": "claim", "claim": "null claim", "run_ids": [null_base_id], "minimum_seeds": 1,
    })
    chk_claim = service.check("chk_claim_null.json")
    assert chk_claim["status"] == "failed"
    assert f"{null_base_id}:null_control_not_allowed_in_claim" in chk_claim["issues"]


def test_r3_streaming_receipt_hash_and_bool_exit_code_rejected(tmp_path, monkeypatch):
    proj = _make_project(tmp_path)
    root, state, _ = proj
    service = EvidenceService(str(root))
    run_id = start(proj, key="r3-stream")
    rec = finish(state, run_id)
    assert rec["status"] == "completed"

    # _verify_run_receipt must hash logs/artifacts via streaming _sha256_file without calling Path.read_bytes.
    read_bytes_targets: list[Path] = []
    orig_read_bytes = Path.read_bytes

    def spy_read_bytes(self):
        read_bytes_targets.append(self)
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", spy_read_bytes)
    assert service._verify_run_receipt(rec) == []
    assert read_bytes_targets == []
    monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)

    # Boolean or non-int exit_code in execution_receipt is rejected.
    for bad_code in (False, True, 0.0):
        tampered = {**rec, "execution_receipt": {**rec["execution_receipt"], "exit_code": bad_code}}
        assert "missing_or_invalid_execution_receipt" in service._verify_run_receipt(tampered), bad_code


def test_r4_candidate_files_snapshotted_and_streaming_material_hashes(tmp_path, monkeypatch):
    root, state, _ = _make_project(tmp_path)
    records = ResearchRecords(str(root))
    (root / "cand.md").write_text("Candidate notes.\n", encoding="utf-8")
    (root / "model.py").write_text("ALPHA = 1\n", encoding="utf-8")
    (root / "claim.md").write_text("Claim notes.\n", encoding="utf-8")

    # Missing file referenced in candidate.metadata.files fails at registration without leaving residue.
    missing_cand = {
        "schema_version": 1, "record_id": "cand-missing", "kind": "candidate", "title": "missing",
        "content": {"path": "cand.md"}, "dependencies": [],
        "metadata": {"method_id": "m1", "files": [{"path": "does_not_exist.py"}], "parents": [], "rationale": "r"},
    }
    write(root / "cand-missing.json", missing_cand)
    with pytest.raises(EvidenceError) as exc:
        records.register("cand-missing.json")
    assert exc.value.kind == "invalid_path"
    assert not state.path("research/records/cand-missing/v1").exists()
    assert not state.path("research/records/cand-missing/v1.json").exists()

    # Valid candidate snapshots both content and metadata.files using streaming _sha256_file (no Path.read_bytes).
    valid_cand = {
        "schema_version": 1, "record_id": "cand-ok", "kind": "candidate", "title": "cand-ok",
        "content": {"path": "cand.md"}, "dependencies": [],
        "metadata": {
            "method_id": "m1",
            "files": [{"path": "model.py"}, {"path": "evaluate.py"}],
            "parents": [],
            "rationale": "snapshot all candidate files",
        },
    }
    write(root / "cand-ok.json", valid_cand)

    read_bytes_targets: list[Path] = []
    orig_read_bytes = Path.read_bytes

    def spy_read_bytes(self):
        read_bytes_targets.append(self)
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", spy_read_bytes)
    saved_cand = records.register("cand-ok.json")
    assert read_bytes_targets == []

    claim_doc = {
        "schema_version": 1, "record_id": "claim-dep", "kind": "claim", "title": "claim-dep",
        "content": {"path": "claim.md"},
        "dependencies": [{"record_id": "cand-ok", "revision": saved_cand["revision"]}],
        "metadata": {"statement": "Supported by cand-ok.", "limitations": "None.", "status": "proposal"},
    }
    write(root / "claim-dep.json", claim_doc)
    records.register("claim-dep.json")
    assert read_bytes_targets == []

    saved_payload = json.loads(Path(saved_cand["record_path"]).read_text(encoding="utf-8"))
    assert {"cand.md", "model.py", "evaluate.py"} <= set(saved_payload["materials"])
    assert {"cand.md", "model.py", "evaluate.py"} <= set(saved_payload["material_hashes"])

    # Live workspace edits and deletion of candidate file do not break inspect() on saved immutable revision.
    (root / "model.py").write_text("ALPHA = 999\n", encoding="utf-8")
    assert records.inspect(["cand-ok", "claim-dep"])[0] == []
    (root / "model.py").unlink()
    assert records.inspect(["cand-ok", "claim-dep"])[0] == []
    assert read_bytes_targets == []
    assert state.path(saved_payload["materials"]["model.py"]).read_text(encoding="utf-8") == "ALPHA = 1\n"

    # Tampering with the snapshotted copy of a candidate file is detected and propagates to dependent claims.
    state.path(saved_payload["materials"]["model.py"]).write_text("ALPHA = -1\n", encoding="utf-8")
    tamper_issues, tamper_rows = records.inspect(["cand-ok", "claim-dep"])
    assert read_bytes_targets == []
    monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
    assert "cand-ok:material_snapshot_modified:model.py" in tamper_issues
    assert "claim-dep:dependency:cand-ok:material_snapshot_modified:model.py" in tamper_issues
    assert all(row["status"] == "stale_or_invalid" for row in tamper_rows)


def test_r4_claim_check_rejects_replayed_and_cached_runs(tmp_path):
    proj = _make_project(tmp_path)
    root, state, spec = proj
    service = EvidenceService(str(root))

    upstream_id = start(proj, key="r4-upstream")
    assert finish(state, upstream_id)["status"] == "completed"

    v2_base = {**spec, "schema_version": 2, "seed": 2}
    write(root / "fresh.json", {**v2_base, "result_origin": {"kind": "fresh"}})
    fresh_id = service.run("fresh.json", "r4-fresh")["run_id"]
    assert finish(state, fresh_id)["status"] == "completed"

    write(root / "cached.json", {**v2_base, "seed": 3, "result_origin": {"kind": "cached"}})
    cached_id = service.run("cached.json", "r4-cached")["run_id"]
    assert finish(state, cached_id)["status"] == "completed"

    write(root / "replayed.json", {
        **v2_base, "seed": 4, "result_origin": {"kind": "replayed", "source_run_id": upstream_id},
    })
    replayed_id = service.run("replayed.json", "r4-replayed")["run_id"]
    assert finish(state, replayed_id)["status"] == "completed"

    # target="run" remains unaffected for cached and replayed runs.
    for rid in (cached_id, replayed_id):
        write(root / f"chk_run_{rid}.json", {"schema_version": 1, "target": "run", "run_id": rid})
        assert service.check(f"chk_run_{rid}.json")["status"] == "passed"

    # target="claim" passes for fresh / v1 runs.
    write(root / "chk_claim_fresh.json", {
        "schema_version": 1, "target": "claim", "claim": "fresh claim",
        "run_ids": [upstream_id, fresh_id], "minimum_seeds": 2,
    })
    assert service.check("chk_claim_fresh.json")["status"] == "passed"

    # target="claim" rejects cached and replayed runs with reused_result_not_independent.
    for label, rid in (("cached", cached_id), ("replayed", replayed_id)):
        write(root / f"chk_claim_{label}.json", {
            "schema_version": 1, "target": "claim", "claim": f"{label} claim",
            "run_ids": [rid], "minimum_seeds": 1,
        })
        res = service.check(f"chk_claim_{label}.json")
        assert res["status"] == "failed"
        assert f"{rid}:reused_result_not_independent" in res["issues"]

    # Mixed claim excludes cached run from valid_records so it cannot satisfy minimum_seeds.
    write(root / "chk_claim_mixed.json", {
        "schema_version": 1, "target": "claim", "claim": "mixed claim",
        "run_ids": [fresh_id, cached_id], "minimum_seeds": 2,
    })
    mixed = service.check("chk_claim_mixed.json")
    assert mixed["status"] == "failed"
    assert f"{cached_id}:reused_result_not_independent" in mixed["issues"]
    assert "insufficient_observed_seeds" in mixed["issues"]


def test_r5_claim_map_crosschecks_managed_run_receipt_fields(tmp_path):
    proj = _make_project(tmp_path)
    root, state, _ = proj
    service = EvidenceService(str(root))
    run_id = start(proj, key="r5-cm-run")
    rec = finish(state, run_id)
    assert rec["status"] == "completed" and rec["evidence_status"] == "recorded"
    real_stdout = rec["execution_receipt"]["stdout_sha256"]
    real_art = rec["artifacts"][0]["sha256"]
    real_metric = rec["metric"]

    # Minimal stubs, Ponder-Forge full receipt (uppercase hex), AGY receipt, and Pi receipt() all pass.
    write(root / "cm-valid.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [run_id]}],
        "embedded_receipts": [
            {"run_id": run_id},
            {"kind": "managed_run", "run_id": run_id},
            {
                "kind": "managed_run",
                "run_id": run_id,
                "status": "completed",
                "evidence_status": "recorded",
                "exit_code": 0,
                "stdout_sha256": real_stdout.upper(),
                "artifact_sha256": real_art.upper(),
                "metric": real_metric,
            },
        ],
        "embedded_run_receipts": [
            {"key": "c1-r1", "run_id": run_id, "run_status": "completed", "evidence_status": "recorded"},
            service.receipt(rec),
        ],
    })
    assert service.verify_claim_map_file("cm-valid.json") == {"checked": True, "ok": True, "issues": []}
    write(root / "chk-valid.json", {"schema_version": 2, "target": "claim_map", "claim_map_path": "cm-valid.json"})
    chk_ok = service.check("chk-valid.json")
    assert chk_ok["status"] == "passed"

    # Forged managed-run fields on both embedded_receipts and embedded_run_receipts fail closed.
    write(root / "cm-forged.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [run_id]}],
        "embedded_receipts": [
            {
                "kind": "managed_run",
                "run_id": run_id,
                "status": "failed",
                "exit_code": 99,
                "evidence_status": "verified",
                "metric": 999.9,
                "stdout_sha256": "FORGED_NOT_EVEN_HEX",
                "artifact_sha256": "ALSO_FORGED",
            },
            {
                "kind": "managed_run",
                "run_id": run_id,
                "exit_code": False,
                "metric": True,
                "stdout_sha256": "0" * 64,
                "artifact_sha256": "f" * 64,
            },
            {
                "kind": "managed_run",
                "run_id": run_id,
                "exit_code": 0.0,
                "metric": None,
                "evidence_status": None,
            },
        ],
        "embedded_run_receipts": [
            {"key": "c1-r1", "run_id": run_id, "run_status": "failed", "evidence_status": "verified"},
        ],
    })
    forged = service.verify_claim_map_file("cm-forged.json")
    assert forged["ok"] is False
    expected = {
        f"embedded_receipts[0]:{run_id}:receipt_field_mismatch:status",
        f"embedded_receipts[0]:{run_id}:receipt_field_mismatch:exit_code",
        f"embedded_receipts[0]:{run_id}:receipt_field_mismatch:evidence_status",
        f"embedded_receipts[0]:{run_id}:receipt_field_mismatch:metric",
        f"embedded_receipts[0]:{run_id}:receipt_field_mismatch:stdout_sha256",
        f"embedded_receipts[0]:{run_id}:receipt_field_mismatch:artifact_sha256",
        f"embedded_receipts[1]:{run_id}:receipt_field_mismatch:exit_code",
        f"embedded_receipts[1]:{run_id}:receipt_field_mismatch:metric",
        f"embedded_receipts[1]:{run_id}:receipt_field_mismatch:stdout_sha256",
        f"embedded_receipts[1]:{run_id}:receipt_field_mismatch:artifact_sha256",
        f"embedded_receipts[2]:{run_id}:receipt_field_mismatch:exit_code",
        f"embedded_receipts[2]:{run_id}:receipt_field_mismatch:metric",
        f"embedded_receipts[2]:{run_id}:receipt_field_mismatch:evidence_status",
        f"embedded_run_receipts[0]:{run_id}:receipt_field_mismatch:run_status",
        f"embedded_run_receipts[0]:{run_id}:receipt_field_mismatch:evidence_status",
    }
    assert expected <= set(forged["issues"])

    write(root / "chk-forged.json", {"schema_version": 2, "target": "claim_map", "claim_map_path": "cm-forged.json"})
    chk_bad = service.check("chk-forged.json")
    rep_bad = json.loads(Path(chk_bad["report_path"]).read_text(encoding="utf-8"))
    assert chk_bad["status"] == "failed"
    assert rep_bad["assessment"]["integrity"] == "failed"
    assert expected <= set(rep_bad["issues"])

    # Non-finite metric rejected directly even when JSON allows NaN/Inf via _managed_run_field_mismatches.
    for bad_m in (float("nan"), float("inf"), float("-inf"), "0.75"):
        assert "metric" in service._managed_run_field_mismatches({"run_id": run_id, "metric": bad_m}, rec)

    # When on-disk run.json has evidence_status="verified", both "verified" and receipt()'s "recorded" pass.
    verified_rec = {**rec, "evidence_status": "verified"}
    state.write(f"runs/{run_id}/run.json", verified_rec)
    write(root / "cm-verified-run.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C1", "run_ids": [run_id]}],
        "embedded_receipts": [
            {"kind": "managed_run", "run_id": run_id, "status": "completed", "evidence_status": "verified", "exit_code": 0},
            {"kind": "managed_run", "run_id": run_id, "status": "completed", "evidence_status": "recorded", "exit_code": 0},
        ],
        "embedded_run_receipts": [
            service.receipt(verified_rec),
            {"key": "c1-r1", "run_id": run_id, "run_status": "completed", "evidence_status": "recorded"},
        ],
    })
    assert service.verify_claim_map_file("cm-verified-run.json") == {"checked": True, "ok": True, "issues": []}


def test_r5_research_claim_rejects_null_and_reused_runs_in_inspect_and_check(tmp_path):
    proj = _make_project(tmp_path)
    root, state, spec = proj
    (root / "train.csv").write_text("x,y\n1,0\n2,1\n3,0\n4,1\n", encoding="utf-8")
    (root / "note.md").write_text("# Note\nDetails.\n", encoding="utf-8")
    service = EvidenceService(str(root))
    records = ResearchRecords(str(root))

    fresh_id = start(proj, key="r5-rr-fresh")
    assert finish(state, fresh_id)["status"] == "completed"

    v2 = {**spec, "schema_version": 2}
    write(root / "null_run.json", {
        **v2, "seed": 2,
        "null_control": {"enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 7},
    })
    null_id = service.run("null_run.json", "r5-rr-null")["run_id"]
    assert finish(state, null_id)["status"] == "completed"

    write(root / "cached_run.json", {**v2, "seed": 3, "result_origin": {"kind": "cached"}})
    cached_id = service.run("cached_run.json", "r5-rr-cached")["run_id"]
    assert finish(state, cached_id)["status"] == "completed"

    write(root / "replayed_run.json", {
        **v2, "seed": 4, "result_origin": {"kind": "replayed", "source_run_id": fresh_id},
    })
    replayed_id = service.run("replayed_run.json", "r5-rr-replayed")["run_id"]
    assert finish(state, replayed_id)["status"] == "completed"

    def _reg(doc: dict) -> None:
        p = root / f"{doc['record_id']}.json"
        write(p, doc)
        records.register(p.name)

    def _claim(rid: str, status: str, run_ids: list[str], indep: list[str] | None = None, scope: str | None = None) -> dict:
        meta: dict = {"statement": f"Claim {rid}", "limitations": "None.", "status": status}
        if scope:
            meta["scope_relation"] = scope
        if indep is not None:
            meta["independent_validation_run_ids"] = indep
        return {
            "schema_version": 1, "record_id": rid, "kind": "claim", "title": rid,
            "content": {"path": "note.md"}, "dependencies": [], "run_ids": run_ids, "metadata": meta,
        }

    # Supported claims citing null_control, cached, or replayed runs in run_ids or independent_validation_run_ids fail.
    _reg(_claim("cl-sup-null", "supported", [null_id]))
    _reg(_claim("cl-sup-cached", "supported", [cached_id]))
    _reg(_claim("cl-sup-replayed", "supported", [replayed_id]))
    _reg(_claim("cl-indep-null", "supported", [fresh_id], indep=[null_id], scope="narrowed_requires_independent_test"))
    _reg(_claim("cl-indep-cached", "supported", [fresh_id], indep=[cached_id], scope="narrowed_requires_independent_test"))
    _reg(_claim("cl-indep-replayed", "supported", [fresh_id], indep=[replayed_id], scope="narrowed_requires_independent_test"))
    _reg(_claim("cl-prop-indep-null", "proposal", [], indep=[null_id]))

    for rec_id, expected_issue in (
        ("cl-sup-null", f"cl-sup-null:run:{null_id}:null_control_not_allowed_in_claim"),
        ("cl-sup-cached", f"cl-sup-cached:run:{cached_id}:reused_result_not_independent"),
        ("cl-sup-replayed", f"cl-sup-replayed:run:{replayed_id}:reused_result_not_independent"),
        ("cl-indep-null", f"cl-indep-null:run:{null_id}:null_control_not_allowed_in_claim"),
        ("cl-indep-cached", f"cl-indep-cached:run:{cached_id}:reused_result_not_independent"),
        ("cl-indep-replayed", f"cl-indep-replayed:run:{replayed_id}:reused_result_not_independent"),
        ("cl-prop-indep-null", f"cl-prop-indep-null:run:{null_id}:null_control_not_allowed_in_claim"),
    ):
        issues, rows = records.inspect([rec_id])
        assert expected_issue in issues, (rec_id, issues)
        assert rows[0]["status"] == "stale_or_invalid"
        chk_path = root / f"chk-{rec_id}.json"
        write(chk_path, {"schema_version": 2, "target": "research", "record_ids": [rec_id]})
        res = service.check(chk_path.name)
        assert res["status"] == "failed" and expected_issue in res["issues"]

    # Claim-map binding record_ids also propagates the failure.
    write(root / "cm-bad-rec.json", {
        "schema_version": 1, "claims": [{"claim_id": "C1", "record_ids": ["cl-indep-null"]}],
    })
    cm_bad = service.verify_claim_map_file("cm-bad-rec.json")
    assert cm_bad["ok"] is False
    assert f"C1:record:cl-indep-null:run:{null_id}:null_control_not_allowed_in_claim" in cm_bad["issues"]

    # Contradicted claims, negative_result records, and supported claims with fresh runs remain valid.
    _reg(_claim("cl-contradicted", "contradicted", [null_id, cached_id, replayed_id]))
    _reg(_claim("cl-sup-fresh", "supported", [fresh_id], indep=[fresh_id], scope="narrowed_requires_independent_test"))
    _reg({
        "schema_version": 1, "record_id": "neg-ok", "kind": "negative_result", "title": "neg-ok",
        "content": {"path": "note.md"}, "dependencies": [], "run_ids": [null_id, cached_id, replayed_id],
        "metadata": {"observation": "Failed null check.", "scope": "toy", "explanation": "Leakage."},
    })
    for ok_id in ("cl-contradicted", "cl-sup-fresh", "neg-ok"):
        issues, rows = records.inspect([ok_id])
        assert issues == [], (ok_id, issues)
        assert rows[0]["status"] == "checked"


def test_r5_replay_source_and_experiment_baseline_reject_invalid_upstream_runs(tmp_path):
    proj = _make_project(tmp_path)
    root, state, spec = proj
    (root / "train.csv").write_text("x,y\n1,0\n2,1\n3,0\n4,1\n", encoding="utf-8")
    service = EvidenceService(str(root))

    fresh_base_id = start(proj, key="r5-up-fresh-base")
    assert finish(state, fresh_base_id)["status"] == "completed"

    v2 = {**spec, "schema_version": 2}
    write(root / "null_base.json", {
        **v2, "seed": 2,
        "null_control": {"enabled": True, "train_csv_path": "train.csv", "target_column": "y", "control_seed": 7},
    })
    null_base_id = service.run("null_base.json", "r5-up-null-base")["run_id"]
    assert finish(state, null_base_id)["status"] == "completed"

    write(root / "cached_base.json", {**v2, "seed": 3, "result_origin": {"kind": "cached"}})
    cached_base_id = service.run("cached_base.json", "r5-up-cached-base")["run_id"]
    assert finish(state, cached_base_id)["status"] == "completed"

    write(root / "replayed_base.json", {
        **v2, "seed": 4, "result_origin": {"kind": "replayed", "source_run_id": fresh_base_id},
    })
    replayed_base_id = service.run("replayed_base.json", "r5-up-replayed-base")["run_id"]
    assert finish(state, replayed_base_id)["status"] == "completed"

    # (a) Replayed run rejects null_control, cached, and chained replayed source_run_id.
    for label, bad_src in (("null", null_base_id), ("cached", cached_base_id), ("chained", replayed_base_id)):
        write(root / f"rep_from_{label}.json", {
            **v2, "seed": 10, "result_origin": {"kind": "replayed", "source_run_id": bad_src},
        })
        with pytest.raises(EvidenceError) as exc:
            service.run(f"rep_from_{label}.json", f"r5-rep-from-{label}")
        assert exc.value.kind == "invalid_replay_source", label

    # (b) Experiment rejects cached baseline (for fresh, v1, and replayed experiments) and rejects replayed baseline for non-replayed experiments.
    for label, exp_spec in (
        ("fresh_vs_cached", {**v2, "purpose": "experiment", "method_id": "cand", "baseline_run_id": cached_base_id, "result_origin": {"kind": "fresh"}}),
        ("v1_vs_cached", {**spec, "purpose": "experiment", "method_id": "cand", "baseline_run_id": cached_base_id}),
        ("replayed_vs_cached", {**v2, "purpose": "experiment", "method_id": "cand", "baseline_run_id": cached_base_id, "result_origin": {"kind": "replayed", "source_run_id": fresh_base_id}}),
        ("fresh_vs_replayed", {**v2, "purpose": "experiment", "method_id": "cand", "baseline_run_id": replayed_base_id, "result_origin": {"kind": "fresh"}}),
        ("v1_vs_replayed", {**spec, "purpose": "experiment", "method_id": "cand", "baseline_run_id": replayed_base_id}),
    ):
        write(root / f"exp_{label}.json", exp_spec)
        with pytest.raises(EvidenceError) as exc:
            service.run(f"exp_{label}.json", f"r5-exp-{label}")
        assert exc.value.kind == "invalid_baseline", label

    # Paired replay screening (both baseline and experiment are replayed) remains allowed.
    write(root / "exp_paired_replay.json", {
        **v2, "purpose": "experiment", "method_id": "cand", "baseline_run_id": replayed_base_id,
        "result_origin": {"kind": "replayed", "source_run_id": fresh_base_id},
    })
    paired_rep_id = service.run("exp_paired_replay.json", "r5-exp-paired-replay")["run_id"]
    paired_rep_rec = finish(state, paired_rep_id)
    assert paired_rep_rec["status"] == "completed"
    assert service.run_issues(paired_rep_rec) == []

    # run_issues() and check(target="claim") catch tampered fresh experiments pointing at cached or replayed baselines.
    write(root / "exp_fresh_ok.json", {
        **v2, "purpose": "experiment", "method_id": "cand", "baseline_run_id": fresh_base_id,
        "result_origin": {"kind": "fresh"},
    })
    fresh_exp_id = service.run("exp_fresh_ok.json", "r5-exp-fresh-ok")["run_id"]
    fresh_exp_rec = finish(state, fresh_exp_id)
    assert service.run_issues(fresh_exp_rec) == []

    for bad_base in (cached_base_id, replayed_base_id):
        tampered = {**fresh_exp_rec, "spec": {**fresh_exp_rec["spec"], "baseline_run_id": bad_base}}
        assert "baseline_evidence_invalid" in service.run_issues(tampered)
        state.write(f"runs/{fresh_exp_id}/run.json", tampered)
        write(root / f"chk_claim_{bad_base}.json", {
            "schema_version": 1, "target": "claim", "claim": "bad base", "run_ids": [fresh_exp_id], "minimum_seeds": 1,
        })
        chk = service.check(f"chk_claim_{bad_base}.json")
        assert chk["status"] == "failed"
        assert f"{fresh_exp_id}:baseline_evidence_invalid" in chk["issues"]


def test_r5_validate_environment_ignores_inherited_git_dir(tmp_path, monkeypatch):
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()
    (repo_a / "evaluate.py").write_text("# eval a\n", encoding="utf-8")
    (repo_a / "data.txt").write_text("data a\n", encoding="utf-8")
    commit_a = _git_init_commit(repo_a, ["evaluate.py", "data.txt"])

    (repo_b / "other.txt").write_text("repo b\n", encoding="utf-8")
    commit_b = _git_init_commit(repo_b, ["other.txt"])
    assert commit_a != commit_b

    ResearchState(str(repo_a)).initialize()
    service = EvidenceService(str(repo_a))
    env_a = {
        "schema_version": 1, "env_id": "toy",
        "baseline": {"repo_path": ".", "commit": commit_a},
        "protected_files": [{"path": "evaluate.py"}],
        "datasets": [{"path": "data.txt", "version": "v1"}],
        "primary_metric": {"name": "score", "direction": "maximize", "parser": "flat_key", "path": "score"},
    }

    monkeypatch.setenv("GIT_DIR", str(repo_b / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo_b))
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo_b / ".git" / "index"))

    res = service.validate_environment(env_a)
    assert res["ok"] is True and res["environment_id"] == "toy"

    env_wrong = {**env_a, "baseline": {"repo_path": ".", "commit": commit_b}}
    with pytest.raises(EvidenceError) as exc:
        service.validate_environment(env_wrong)
    assert exc.value.kind == "baseline_mismatch"


