"""Behavioral tests for RAS-inspired Kvasir-agent improvements (P0-1, P0-2, P1-1, P1-2, hook)."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

from kvasir_agent.api import call_tool
from kvasir_agent.services.evidence import EvidenceService, TERMINAL
from kvasir_agent.services.promotion import deduplicate_observations, evaluate_promotion, pooled_within_sd
from kvasir_agent.services.research_state import ResearchState

ROOT = Path(__file__).resolve().parents[1]
AGY_ROOT = ROOT / "antigravity"


def _wait_run(project: Path, run_id: str, timeout: float = 20.0) -> dict:
    service = EvidenceService(str(project))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rec = service.status(run_id)
        if rec["status"] in TERMINAL:
            return rec
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not finish in {timeout}s")


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _setup_git_project(tmp_path: Path, name: str = "proj") -> Path:
    project = tmp_path / name
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=project, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=project, check=True)
    (project / ".gitignore").write_text("Kvasir-agent/\nexternal_data/\n", encoding="utf-8")
    (project / "eval.py").write_text(
        "import json, os, pathlib, sys\n"
        "import candidate\n"
        "out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        "val = candidate.score(int(os.environ['KVASIR_SEED']))\n"
        "out.write_text(json.dumps({'score': val}))\n",
        encoding="utf-8",
    )
    (project / "candidate.py").write_text(
        "BASE_CONST = 1.2345\n"
        "def score(seed):\n"
        "    return 0.50\n",
        encoding="utf-8",
    )
    (project / "dataset.csv").write_text("id,x,y\nid_alpha_001,1,0\nid_beta_002,2,1\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "eval.py", "candidate.py", "dataset.csv"], cwd=project, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=project, check=True)
    ResearchState(str(project)).initialize()
    _write_json(
        project / "env.json",
        {
            "schema_version": 1,
            "env_id": "env_main",
            "baseline": {"repo_path": "."},
            "protected_files": [{"path": "eval.py", "version": "v1"}],
            "datasets": [{"path": "dataset.csv", "version": "v1"}],
            "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
        },
    )
    return project


def test_p0_1_promotion_dedup_pooled_se_confirmation_and_gate_non_regression():
    # Stochastic runs on identical code_digest are NOT collapsed; identical (code_digest, score) repeats ARE.
    stochastic, det_stoch = deduplicate_observations([
        {"score": 1.0, "code_digest": "abc"},
        {"score": 1.4, "code_digest": "abc"},
    ])
    assert len(stochastic) == 2 and det_stoch is False

    deterministic, det_true = deduplicate_observations([
        {"score": 1.25, "code_digest": "abc"},
        {"score": 1.25, "code_digest": "abc"},
    ])
    assert len(deterministic) == 1 and det_true is True

    sigma = pooled_within_sd([[10.0, 12.0, 11.0], [20.0, 22.0, 21.0]])
    assert sigma == pytest.approx(1.0)

    # Single-draw candidate stages as screening_lead instead of immediate promotion.
    staged = evaluate_promotion(
        [{"score": 14.0, "code_digest": "c1"}],
        [{"score": 10.0, "code_digest": "inc"}],
        direction="maximize",
        pooled_sd=1.0,
        require_confirmation=True,
    )
    assert staged["status"] == "stage_screening_lead"

    # Optimizer's Curse mirage: high screening draw, but fresh confirmation runs fall below incumbent -> REJECT.
    mirage = evaluate_promotion(
        [{"score": 18.0, "code_digest": "c1"}, {"score": 9.5, "code_digest": "c1"}, {"score": 9.8, "code_digest": "c1"}],
        [{"score": 10.0, "code_digest": "inc"}, {"score": 10.2, "code_digest": "inc"}],
        direction="maximize",
        pooled_sd=1.0,
        require_confirmation=True,
        fresh_obs=[{"score": 9.5, "code_digest": "c1"}, {"score": 9.8, "code_digest": "c1"}],
    )
    assert mirage["status"] == "reject"
    assert "fresh_confirmation_below_incumbent" in mirage["reasons"]

    # Genuine improvement clearing SE + fresh confirmation -> PROMOTE (also tested on minimize direction).
    genuine = evaluate_promotion(
        [{"score": 6.0, "code_digest": "c2"}, {"score": 6.2, "code_digest": "c2"}, {"score": 5.8, "code_digest": "c2"}],
        [{"score": 10.0, "code_digest": "inc"}, {"score": 10.2, "code_digest": "inc"}],
        direction="minimize",
        pooled_sd=0.8,
        require_confirmation=True,
        fresh_obs=[{"score": 6.2, "code_digest": "c2"}, {"score": 5.8, "code_digest": "c2"}],
        must_not_regress_gates={"latency_ms": {"direction": "minimize", "threshold": 50.0}},
    )
    assert genuine["status"] == "promote" and genuine["gain"] > 3.5

    # Secondary gate regression blocks promotion even when primary gain is huge.
    regressed = evaluate_promotion(
        [{"score": 20.0, "code_digest": "c3", "gates": {"latency_ms": 80.0}}, {"score": 21.0, "code_digest": "c3", "gates": {"latency_ms": 82.0}}],
        [{"score": 10.0, "code_digest": "inc", "gates": {"latency_ms": 40.0}}, {"score": 10.1, "code_digest": "inc", "gates": {"latency_ms": 41.0}}],
        direction="maximize",
        pooled_sd=0.5,
        require_confirmation=True,
        fresh_obs=[{"score": 21.0, "code_digest": "c3", "gates": {"latency_ms": 82.0}}],
        must_not_regress_gates={"latency_ms": {"direction": "minimize", "threshold": 50.0}},
    )
    assert regressed["status"] == "reject" and "gate_regression:latency_ms" in regressed["reasons"]

    # Proven determinism auto-skips confirmation when gain clears SE.
    det_promote = evaluate_promotion(
        [{"score": 12.0, "code_digest": "c4"}, {"score": 12.0, "code_digest": "c4"}],
        [{"score": 10.0, "code_digest": "inc"}, {"score": 10.0, "code_digest": "inc"}],
        direction="maximize",
        pooled_sd=0.5,
        require_confirmation=True,
    )
    assert det_promote["status"] == "promote" and det_promote["confirmation_skipped_reason"] == "deterministic_verified"


def test_p0_1_relay_climb_promotion_gate_blocks_noisy_mirage_and_promotes_genuine(tmp_path):
    api = importlib.import_module("delphi.gestalt-work.api")
    store_mod = importlib.import_module("delphi.gestalt-work.store")
    relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")

    project = tmp_path / "noisy-relay"
    project.mkdir()
    counter_file = tmp_path / "eval_calls.json"
    counter_file.write_text("{}", encoding="utf-8")
    (project / "solver.py").write_text("MODE = 'base'\n", encoding="utf-8")
    (project / "eval.py").write_text(
        "import json, pathlib, solver\n"
        f"cf = pathlib.Path({str(counter_file)!r})\n"
        "counts = json.loads(cf.read_text())\n"
        "m = solver.MODE\n"
        "n = counts.get(m, 0)\n"
        "counts[m] = n + 1\n"
        "cf.write_text(json.dumps(counts))\n"
        "if m == 'base': score = 100.0\n"
        "elif m == 'mirage': score = [40.0, 115.0, 118.0][min(n, 2)]\n"
        "elif m == 'genuine': score = [60.0, 61.0, 59.0][min(n, 2)]\n"
        "else: score = 120.0\n"
        "print(f'kvasir_score={score}')\n",
        encoding="utf-8",
    )
    eval_cmd = f"{shlex.quote(sys.executable)} eval.py"
    gate_payload = {
        "keep_files": ["solver.py"],
        "eval_cmd": eval_cmd,
        "direction": "minimize",
        "worker_count": 2,
        "promotion_gate": {"confirm_runs": 2, "min_se_multiple": 1.0, "prior_spread": 5.0},
    }
    api_cfg = api._resolve_relay_config(str(project), gate_payload)
    store_cfg = store_mod.GestaltStore(str(project))._normalize_relay_config(2, gate_payload)
    assert api_cfg == store_cfg and len(api_cfg) == 19

    opened = call_tool(
        "ka_delphi",
        {
            "project": str(project),
            "workflow": "gestalt_work",
            "action": "open",
            "mode": "relay_climb",
            "goal": "Minimize noisy objective",
            "request_id": "open_noisy_1",
            "input": gate_payload,
        },
    )
    assert opened["ok"], opened
    run_id = opened["run_id"]
    prep = call_tool(
        "ka_delphi",
        {
            "project": str(project),
            "workflow": "gestalt_work",
            "action": "prepare",
            "run_id": run_id,
            "agent_id": "s1-g1",
            "request_id": "req_prep_1",
        },
    )
    assert prep["ok"], prep
    store = store_mod.GestaltStore(str(project))
    staged = relay_eval.stage_relay_leg(project, run_id, "s1-g1")
    work = Path(staged["work_dir"])

    # Mirage beats 100.0 on screening (40.0) but fails fresh confirmation (115.0, 118.0) -> best/ stays base!
    (work / "solver.py").write_text("MODE = 'mirage'\n", encoding="utf-8")
    res_mirage = relay_eval.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res_mirage["ok"] is True
    assert res_mirage["improved_global"] is False
    assert res_mirage["screening_lead"] is True
    assert res_mirage["promotion_decision"]["status"] == "reject"
    assert res_mirage["incumbent_score"] == pytest.approx(100.0)
    best_file = Path(store.relay_summary(run_id)["best_dir"]) / "solver.py"
    assert "MODE = 'base'" in best_file.read_text(encoding="utf-8")

    # Genuine beats 100.0 on screening (60.0) and confirms (61.0, 59.0) -> promoted with mean 60.0 and best/ updated!
    (work / "solver.py").write_text("MODE = 'genuine'\n", encoding="utf-8")
    res_gen = relay_eval.evaluate_relay_candidate(project, run_id, "s1-g1")
    assert res_gen["ok"] is True
    assert res_gen["improved_global"] is True
    assert res_gen["promotion_decision"]["status"] == "promote"
    assert res_gen["incumbent_score"] == pytest.approx(60.0)
    assert "MODE = 'genuine'" in best_file.read_text(encoding="utf-8")


def test_p0_2_apparatus_digest_catches_unbumped_evaluator_edit_and_ignores_candidate_refactors(tmp_path):
    project = _setup_git_project(tmp_path, "apparatus-proj")
    service = EvidenceService(str(project))

    proto = {
        "schema_version": 1,
        "protocol_id": "proto_app",
        "declared_at": "2026-01-01T00:00:00+00:00",
        "timing": "prospective",
        "environment_id": "env_main",
        "dataset_id": "ds1",
        "split": "val",
        "datasets": [{"path": "dataset.csv", "version": "v1"}],
        "evaluator": {"path": "eval.py", "version": "v1"},
        "metric": {"name": "score", "unit": "acc", "direction": "maximize", "selection": "last"},
        "methods": {"baseline": "m_base", "candidate": "m_cand"},
        "method_inputs": {
            "baseline": [{"path": "candidate.py", "version": "v1"}],
            "candidate": [{"path": "candidate.py", "version": "v2"}],
        },
        "budget": {"basis": "wall_timeout", "timeout_seconds": 30},
        "pairs": [{"pair_id": "p1", "task_id": "t1", "seed": 1}, {"pair_id": "p2", "task_id": "t2", "seed": 2}],
        "failure_policy": "require_all_pairs",
        "selection_rule": "unique_valid_attempt",
        "statistics": "descriptive_only",
    }
    _write_json(project / "proto.json", proto)

    def run_one(key: str, purpose: str, pair_id: str, seed: int, baseline_id: str | None = None, amend: str | None = None) -> dict:
        spec = {
            "schema_version": 2,
            "purpose": purpose,
            "command": [sys.executable, "eval.py"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "m_base" if purpose == "baseline" else "m_cand",
            "seed": seed,
            "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
            "comparison": {"protocol_path": "proto.json", "pair_id": pair_id, "metric_unit": "acc", "metric_selection": "last"},
        }
        if baseline_id:
            spec["baseline_run_id"] = baseline_id
        if amend:
            spec["apparatus_amendment_reason"] = amend
        sp = _write_json(project / f"spec_{key}.json", spec)
        r = service.run(str(sp.relative_to(project)), key)
        return _wait_run(project, r["run_id"])

    # Run baselines p1, p2.
    b1 = run_one("b1", "baseline", "p1", 1)
    b2 = run_one("b2", "baseline", "p2", 2)
    assert b1["apparatus_digest"] == b2["apparatus_digest"]

    # Negative control: edit candidate.py ONLY -> zero apparatus drift!
    (project / "candidate.py").write_text("def score(seed):\n    return 0.70 + 0.01 * seed\n", encoding="utf-8")
    c1 = run_one("c1", "experiment", "p1", 1, b1["run_id"])
    c2 = run_one("c2", "experiment", "p2", 2, b2["run_id"])
    chk_clean = _write_json(project / "chk_clean.json", {"schema_version": 2, "target": "comparison", "protocol_path": "proto.json"})
    res_clean = service.check(str(chk_clean.relative_to(project)))
    rep_clean = json.loads(Path(res_clean["report_path"]).read_text(encoding="utf-8"))
    comp_clean = rep_clean["evidence"][0]
    assert res_clean["status"] == "passed"
    assert comp_clean["apparatus_diagnostics"]["apparatus_drifted"] is False
    assert comp_clean["promotion_diagnostics"]["clears_se"] is True
    assert comp_clean["statistical_support"] == "not_assessed"
    assert c1["apparatus_digest"] == b1["apparatus_digest"]

    # Silent unbumped evaluator edit (still version='v1') on a new protocol -> diagnostic apparatus_drifted=True without blocking!
    proto2 = {**proto, "protocol_id": "proto_drift", "pairs": [{"pair_id": "p1", "task_id": "t1", "seed": 1}]}
    _write_json(project / "proto2.json", proto2)
    sp_b = _write_json(project / "spec_db.json", {
        "schema_version": 2, "purpose": "baseline", "command": [sys.executable, "eval.py"], "cwd": ".",
        "environment_path": "env.json", "method_id": "m_base", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "comparison": {"protocol_path": "proto2.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
    })
    db = _wait_run(project, service.run("spec_db.json", "db1")["run_id"])
    (project / "eval.py").write_text(
        (project / "eval.py").read_text(encoding="utf-8") + "# unbumped silent metric change\n",
        encoding="utf-8",
    )
    sp_c = _write_json(project / "spec_dc.json", {
        "schema_version": 2, "purpose": "experiment", "baseline_run_id": db["run_id"],
        "command": [sys.executable, "eval.py"], "cwd": ".",
        "environment_path": "env.json", "method_id": "m_cand", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "comparison": {"protocol_path": "proto2.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
        "apparatus_amendment_reason": "Fixed floating-point tie handling",
    })
    dc = _wait_run(project, service.run("spec_dc.json", "dc1")["run_id"])
    assert db["apparatus_digest"] != dc["apparatus_digest"]

    chk_drift = _write_json(project / "chk_drift.json", {"schema_version": 2, "target": "comparison", "protocol_path": "proto2.json"})
    res_drift = service.check(str(chk_drift.relative_to(project)))
    rep_drift = json.loads(Path(res_drift["report_path"]).read_text(encoding="utf-8"))
    app_diag = rep_drift["evidence"][0]["apparatus_diagnostics"]
    assert res_drift["status"] == "passed"
    assert app_diag["apparatus_drifted"] is True
    assert app_diag["drifted_pairs"] == ["p1"]
    assert app_diag["amended"] is True and "tie handling" in app_diag["amendment_reasons"][0]


def test_p1_1_readonly_replay_screening_and_cycle_incumbent_guard(tmp_path):
    project = _setup_git_project(tmp_path, "replay-proj")
    service = EvidenceService(str(project))

    # Upstream script produces frozen predictions.json.
    (project / "upstream.py").write_text(
        "import json, os, pathlib\n"
        "d = pathlib.Path(os.environ['KVASIR_RUN_DIR'])\n"
        "(d / 'preds.json').write_text(json.dumps({'preds': [1, 2, 3]}))\n"
        "(d / 'metrics.json').write_text(json.dumps({'score': 0.5}))\n",
        encoding="utf-8",
    )
    # Downstream script reads KVASIR_REPLAY_SOURCE_DIR/preds.json and verifies it is read-only.
    (project / "downstream.py").write_text(
        "import json, os, pathlib, sys\n"
        "src = pathlib.Path(os.environ['KVASIR_REPLAY_SOURCE_DIR']) / 'preds.json'\n"
        "data = json.loads(src.read_text())\n"
        "try:\n"
        "    src.write_text('mutated')\n"
        "    sys.exit('expected read-only replay artifact')\n"
        "except PermissionError:\n"
        "    pass\n"
        "bonus = float(sys.argv[1])\n"
        "d = pathlib.Path(os.environ['KVASIR_RUN_DIR'])\n"
        "(d / 'metrics.json').write_text(json.dumps({'score': sum(data['preds']) / 10.0 + bonus}))\n",
        encoding="utf-8",
    )
    _write_json(project / "up_spec.json", {
        "schema_version": 2, "purpose": "baseline", "command": [sys.executable, "upstream.py"], "cwd": ".",
        "environment_path": "env.json", "method_id": "up", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
        "metrics_path": "metrics.json", "outputs": ["metrics.json", "preds.json"],
    })
    up = _wait_run(project, service.run("up_spec.json", "up-1")["run_id"])
    assert up["status"] == "completed"

    base_proto = {
        "schema_version": 1, "protocol_id": "proto_replay", "declared_at": "2026-01-01T00:00:00+00:00",
        "timing": "prospective", "environment_id": "env_main", "dataset_id": "ds1", "split": "val",
        "datasets": [{"path": "dataset.csv", "version": "v1"}],
        "evaluator": {"path": "eval.py", "version": "v1"},
        "metric": {"name": "score", "unit": "acc", "direction": "maximize", "selection": "last"},
        "methods": {"baseline": "post_a", "candidate": "post_b"},
        "method_inputs": {"baseline": [{"path": "downstream.py", "version": "v1"}], "candidate": [{"path": "downstream.py", "version": "v2"}]},
        "budget": {"basis": "wall_timeout", "timeout_seconds": 30},
        "pairs": [{"pair_id": "p1", "task_id": "t1", "seed": 1}],
        "failure_policy": "require_all_pairs", "selection_rule": "unique_valid_attempt", "statistics": "descriptive_only",
        "evaluation_mode": "paired_replay_screening",
    }
    _write_json(project / "proto_replay.json", base_proto)
    _write_json(project / "rb_spec.json", {
        "schema_version": 2, "purpose": "baseline", "command": [sys.executable, "downstream.py", "0.1"], "cwd": ".",
        "environment_path": "env.json", "method_id": "post_a", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "result_origin": {"kind": "replayed", "source_run_id": up["run_id"], "reason": "downstream post-proc"},
        "comparison": {"protocol_path": "proto_replay.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
    })
    rb = _wait_run(project, service.run("rb_spec.json", "rb-1")["run_id"])
    assert rb["status"] == "completed" and rb["replay_source"]["source_run_id"] == up["run_id"]

    _write_json(project / "rc_spec.json", {
        "schema_version": 2, "purpose": "experiment", "baseline_run_id": rb["run_id"],
        "command": [sys.executable, "downstream.py", "0.25"], "cwd": ".",
        "environment_path": "env.json", "method_id": "post_b", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "result_origin": {"kind": "replayed", "source_run_id": up["run_id"], "reason": "downstream post-proc"},
        "comparison": {"protocol_path": "proto_replay.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
    })
    rc = _wait_run(project, service.run("rc_spec.json", "rc-1")["run_id"])
    assert rc["status"] == "completed"

    chk_replay = _write_json(project / "chk_replay.json", {"schema_version": 2, "target": "comparison", "protocol_path": "proto_replay.json"})
    res_replay = service.check(str(chk_replay.relative_to(project)))
    rep = json.loads(Path(res_replay["report_path"]).read_text(encoding="utf-8"))
    comp = rep["evidence"][0]
    assert res_replay["status"] == "passed"
    assert comp["evaluation_mode"] == "paired_replay_screening"
    assert comp["confirmatory_eligible"] is False and comp["promotion_allowed"] is False
    assert comp["pairs"][0]["source_run_id"] == up["run_id"]

    # Default confirmatory mode still rejects replayed runs.
    conf_proto = {**base_proto, "protocol_id": "proto_conf", "evaluation_mode": "confirmatory"}
    _write_json(project / "proto_conf.json", conf_proto)
    _write_json(project / "rb_conf.json", {
        "schema_version": 2, "purpose": "baseline", "command": [sys.executable, "downstream.py", "0.1"], "cwd": ".",
        "environment_path": "env.json", "method_id": "post_a", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "result_origin": {"kind": "replayed", "source_run_id": up["run_id"]},
        "comparison": {"protocol_path": "proto_conf.json", "pair_id": "p1", "metric_unit": "acc", "metric_selection": "last"},
    })
    _wait_run(project, service.run("rb_conf.json", "rb-conf")["run_id"])
    chk_conf = _write_json(project / "chk_conf.json", {"schema_version": 2, "target": "comparison", "protocol_path": "proto_conf.json"})
    res_conf = service.check(str(chk_conf.relative_to(project)))
    assert res_conf["status"] == "failed"

    # AGY research-cycle forbids promoting a replayed run directly to incumbent, while allowing screening_lead.
    sys.path.insert(0, str(AGY_ROOT / "plugin" / "bin"))
    import cycle_store
    started = cycle_store.call_research_cycle({"project": str(project), "action": "start", "goal": "Test replay guard"})
    cid = started["cycle_id"]
    cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    blocked = cycle_store.call_research_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid, "summary": "Try replay promote",
        "incumbent": {"summary": "Replayed win", "run_id": rc["run_id"]},
    })
    assert blocked["ok"] is False and blocked["error_type"] == "replayed_incumbent_forbidden"

    staged = cycle_store.call_research_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid, "summary": "Stage replay screening lead",
        "run_ids": [rc["run_id"]],
        "screening_lead": {"summary": "Post-proc B +0.15 on replay", "run_id": rc["run_id"], "metric": "0.85"},
    })
    assert staged["ok"] is True and staged["incumbent"] is None and staged["screening_lead"]["runId"] == rc["run_id"]
    assert "Screening lead (unconfirmed)" in Path(staged["ledger_path"]).read_text(encoding="utf-8")

    # Fresh run promotes cleanly and clears screening_lead; resume surfaces apparatus drift on disk edit.
    cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    promoted = cycle_store.call_research_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid, "summary": "Confirmed fresh run",
        "incumbent": {"summary": "Confirmed upstream", "run_id": up["run_id"], "confirmation_run_ids": [up["run_id"]]},
    })
    assert promoted["ok"] is True and promoted["incumbent"]["runId"] == up["run_id"] and promoted["screening_lead"] is None

    cycle_store.call_research_cycle({"project": str(project), "action": "pause", "cycle_id": cid})
    (project / "eval.py").write_text((project / "eval.py").read_text(encoding="utf-8") + "# drifted while paused\n", encoding="utf-8")
    resumed = cycle_store.call_research_cycle({"project": str(project), "action": "resume", "cycle_id": cid})
    assert resumed["ok"] is True and resumed["apparatus_diagnostics"]["current_drifted"] is True


def test_p1_2_static_leakage_audit_and_external_split_null_control(tmp_path):
    project = _setup_git_project(tmp_path, "leak-proj")
    service = EvidenceService(str(project))

    # External gitignored train/eval CSV split (excluded by git archive!).
    ext_dir = project / "external_data"
    ext_dir.mkdir()
    train_lines = ["id,x,y"] + [f"t{i},{i % 2},{i % 2}" for i in range(20)]
    eval_lines = ["id,x,y"] + [f"e{i},{i % 2},{i % 2}" for i in range(10)]
    (ext_dir / "train.csv").write_text("\n".join(train_lines) + "\n", encoding="utf-8")
    (ext_dir / "eval.csv").write_text("\n".join(eval_lines) + "\n", encoding="utf-8")
    (project / "train_eval.py").write_text(
        "import csv, json, os, pathlib, candidate\n"
        "train_path = pathlib.Path(os.environ.get('KVASIR_NULL_CONTROL_TRAIN_CSV') or 'external_data/train.csv')\n"
        "if not train_path.is_absolute(): train_path = pathlib.Path(os.environ['PROJECT_ROOT']) / train_path\n"
        "eval_path = pathlib.Path(os.environ['PROJECT_ROOT']) / 'external_data' / 'eval.csv'\n"
        "train_rows = list(csv.DictReader(train_path.open()))\n"
        "eval_rows = list(csv.DictReader(eval_path.open()))\n"
        "acc = candidate.fit_and_eval(train_rows, eval_rows)\n"
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': acc}))\n",
        encoding="utf-8",
    )
    (project / "candidate.py").write_text(
        "def fit_and_eval(train_rows, eval_rows):\n"
        "    counts = {'0': [0, 0], '1': [0, 0]}\n"
        "    for r in train_rows: counts[r['x']][int(r['y'])] += 1\n"
        "    pred = {k: ('1' if v[1] > v[0] else '0') for k, v in counts.items()}\n"
        "    return sum(pred[r['x']] == r['y'] for r in eval_rows) / len(eval_rows)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "train_eval.py", "candidate.py"], cwd=project, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add learner"], cwd=project, check=True)

    # 1. Clean candidate + detached train-only null shuffle passes leakage_audit.
    base_spec = {
        "schema_version": 2, "purpose": "baseline",
        "command": [sys.executable, "-c", f"import os, runpy; os.environ['PROJECT_ROOT']={str(project)!r}; runpy.run_path('train_eval.py')"],
        "cwd": ".", "environment_path": "env.json", "method_id": "clean_learner", "seed": 1,
        "resources": {"timeout_seconds": 30, "max_log_bytes": 65536}, "metrics_path": "metrics.json", "outputs": ["metrics.json"],
        "clean_overlay": {
            "enabled": True,
            "keep_files": ["candidate.py"],
            "static_audit": {"enabled": True, "token_sources": [{"path": "dataset.csv", "columns": ["id"]}], "ban_urls": True, "literal_cap": 10},
        },
    }
    _write_json(project / "cand_clean.json", base_spec)
    cand_ok = _wait_run(project, service.run("cand_clean.json", "clean-1")["run_id"])
    assert cand_ok["clean_overlay"]["static_audit"]["ok"] is True
    assert len(cand_ok["clean_overlay"]["keep_hash_exact"]) == 64

    null_spec = {
        **base_spec,
        "null_control": {"enabled": True, "train_csv_path": "external_data/train.csv", "target_column": "y", "control_seed": 42},
    }
    _write_json(project / "null_clean.json", null_spec)
    null_ok = _wait_run(project, service.run("null_clean.json", "null-1")["run_id"])
    assert null_ok["null_control"]["changed_rows"] > 0
    assert null_ok["clean_overlay"]["keep_hash_exact"] == cand_ok["clean_overlay"]["keep_hash_exact"]

    chk_pass = _write_json(project / "chk_leak_ok.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": cand_ok["run_id"],
        "null_run_ids": [null_ok["run_id"]], "null_bound": 0.75, "direction": "maximize",
    })
    res_pass = service.check(str(chk_pass.relative_to(project)))
    assert res_pass["status"] == "passed", res_pass
    assert res_pass["scientific_validity"] == "not_assessed"

    # 2. Leaky candidate adds forbidden eval token + URL + cheats on null control -> fails static_audit & null_bound & decoy swap!
    (project / "candidate.py").write_text(
        "# leaked token id_alpha_001 from https://example.com/leak\n"
        "def fit_and_eval(train_rows, eval_rows):\n"
        "    return 1.0\n",
        encoding="utf-8",
    )
    _write_json(project / "cand_bad.json", base_spec)
    cand_bad = _wait_run(project, service.run("cand_bad.json", "bad-1")["run_id"])
    static_findings = {f["kind"] for f in cand_bad["clean_overlay"]["static_audit"]["findings"]}
    assert {"forbidden_token", "url_or_doi"} <= static_findings

    # Decoy swap check: pairing bad candidate against clean null run triggers decoy_swap_keep_hash_mismatch!
    chk_decoy = _write_json(project / "chk_decoy.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": cand_bad["run_id"],
        "null_run_ids": [null_ok["run_id"]], "null_bound": 0.75,
    })
    res_decoy = service.check(str(chk_decoy.relative_to(project)))
    assert res_decoy["status"] == "failed"
    rep_decoy = json.loads(Path(res_decoy["report_path"]).read_text(encoding="utf-8"))
    assert any("decoy_swap_keep_hash_mismatch" in i for i in rep_decoy["issues"])
    assert any("static_audit:forbidden_token" in i for i in rep_decoy["issues"])

    # Same-code cheating null run fails to collapse below null_bound.
    _write_json(project / "null_bad.json", null_spec)
    null_bad = _wait_run(project, service.run("null_bad.json", "null-bad-1")["run_id"])
    chk_nocollapse = _write_json(project / "chk_nocollapse.json", {
        "schema_version": 2, "target": "leakage_audit", "candidate_run_id": cand_bad["run_id"],
        "null_run_ids": [null_bad["run_id"]], "null_bound": 0.75,
    })
    res_nc = service.check(str(chk_nocollapse.relative_to(project)))
    rep_nc = json.loads(Path(res_nc["report_path"]).read_text(encoding="utf-8"))
    assert any("null_control_failed_to_collapse" in i for i in rep_nc["issues"])


def test_hook_allows_delphi_on_source_root_only_when_installed_and_blocks_other_core_tools(tmp_path):
    hook_script = AGY_ROOT / "plugin" / "bin" / "kvasir_hook.py"
    fake_plugin = tmp_path / "plugin-dir"
    fake_plugin.mkdir()
    env = {**os.environ, "PLUGIN_ROOT": str(fake_plugin), "KVASIR_SOURCE_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    def call_hook(tool_name: str, project_path: Path) -> dict:
        payload = {
            "hookEventName": "PreToolUse", "cwd": str(project_path),
            "toolCall": {"id": "t1", "name": "call_mcp_tool", "args": {
                "ServerName": "kvasir-agent_core", "ToolName": tool_name, "Arguments": {"project": str(project_path)},
            }},
        }
        proc = subprocess.run([str(hook_script)], input=json.dumps(payload), env=env, capture_output=True, text=True, timeout=5)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    if (ROOT / ".agents" / "skills" / "delphi-idea-spark").is_dir():
        assert call_hook("ka_delphi", ROOT) == {}
    else:
        assert call_hook("ka_delphi", ROOT)["decision"] == "deny"
    assert call_hook("ka_delphi", fake_plugin)["decision"] == "deny"
    for blocked_tool in ("ka_research_status", "ka_experiment", "ka_evidence", "ka_research_cycle"):
        assert call_hook(blocked_tool, ROOT)["decision"] == "deny"
