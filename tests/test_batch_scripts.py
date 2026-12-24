"""Behavioral tests for ka_batch_experiment.py, batch_read_papers.py, and async_workflow.py."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from kvasir_agent.api import call_tool
from kvasir_agent.services.evidence import EvidenceService, TERMINAL

ROOT = Path(__file__).resolve().parents[1]
BATCH_EXP_SCRIPT = ROOT / "scripts" / "ka_batch_experiment.py"
BATCH_DOCLING_SCRIPT = ROOT / "skills" / "docling" / "scripts" / "batch_read_papers.py"
ASYNC_WF_PY = ROOT / "delphi" / "gestalt-work" / "async_workflow.py"
ASYNC_WF_FILE = ROOT / "delphi" / "gestalt-work" / "async_workflow.wf"


def _load_module(path: Path, key: str) -> Any:
    spec = importlib.util.spec_from_file_location(key, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _init_project(project: Path) -> None:
    project.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ka_admin.py"), "init", "--project", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_ka_batch_experiment_runs_jobs_and_comparison_check(tmp_path):
    project = tmp_path / "batch-proj"
    _init_project(project)

    (project / "data.txt").write_text("x\n", encoding="utf-8")
    (project / "eval.py").write_text(
        "import json, os, pathlib, sys\n"
        "score = float(sys.argv[1])\n"
        "out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        "out.write_text(json.dumps({'score': score}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    _write_json(
        project / "env.json",
        {
            "schema_version": 1,
            "env_id": "env_batch",
            "baseline": {"repo_path": "."},
            "protected_files": [{"path": "eval.py"}],
            "datasets": [{"path": "data.txt"}],
            "primary_metric": {
                "name": "score",
                "direction": "maximize",
                "parser": "json_path",
                "path": "score",
            },
        },
    )
    _write_json(
        project / "comparison.json",
        {
            "schema_version": 1,
            "protocol_id": "batch-paired-v1",
            "declared_at": "2026-10-04T00:00:00+00:00",
            "timing": "prospective",
            "dataset_id": "tiny",
            "split": "val",
            "datasets": [{"path": "data.txt"}],
            "evaluator": {"path": "eval.py"},
            "metric": {"name": "score", "unit": "score", "direction": "maximize", "selection": "prespecified"},
            "methods": {"baseline": "base", "candidate": "cand"},
            "method_inputs": {
                "baseline": [{"path": "eval.py"}],
                "candidate": [{"path": "eval.py"}],
            },
            "budget": {"basis": "wall_timeout", "timeout_seconds": 30},
            "pairs": [
                {"pair_id": "p1", "task_id": "t1", "seed": 1},
                {"pair_id": "p2", "task_id": "t1", "seed": 2},
            ],
            "failure_policy": "require_all_pairs",
            "selection_rule": "unique_valid_attempt",
            "statistics": "descriptive_only",
            "environment_id": "env_batch",
        },
    )
    _write_json(
        project / "check_comparison.json",
        {"schema_version": 2, "target": "comparison", "protocol_path": "comparison.json"},
    )

    service = EvidenceService(str(project))
    baseline_ids: dict[int, str] = {}
    for seed, pair_id, val in ((1, "p1", 0.70), (2, "p2", 0.72)):
        spec_rel = f"specs/base_s{seed}.json"
        _write_json(
            project / spec_rel,
            {
                "schema_version": 2,
                "purpose": "baseline",
                "command": [sys.executable, "eval.py", str(val)],
                "cwd": ".",
                "environment_path": "env.json",
                "method_id": "base",
                "seed": seed,
                "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
                "metrics_path": "metrics.json",
                "outputs": ["metrics.json"],
                "comparison": {
                    "protocol_path": "comparison.json",
                    "pair_id": pair_id,
                    "metric_unit": "score",
                    "metric_selection": "prespecified",
                },
            },
        )
        rec = service.run(spec_rel, f"base-s{seed}")
        while rec["status"] not in TERMINAL:
            rec = service.status(rec["run_id"])
        assert rec["status"] == "completed"
        baseline_ids[seed] = rec["run_id"]

    cand_jobs = []
    for seed, pair_id, val in ((1, "p1", 0.81), (2, "p2", 0.84)):
        spec_rel = f"specs/cand_s{seed}.json"
        _write_json(
            project / spec_rel,
            {
                "schema_version": 2,
                "purpose": "experiment",
                "baseline_run_id": baseline_ids[seed],
                "command": [sys.executable, "eval.py", str(val)],
                "cwd": ".",
                "environment_path": "env.json",
                "method_id": "cand",
                "seed": seed,
                "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
                "metrics_path": "metrics.json",
                "outputs": ["metrics.json"],
                "comparison": {
                    "protocol_path": "comparison.json",
                    "pair_id": pair_id,
                    "metric_unit": "score",
                    "metric_selection": "prespecified",
                },
            },
        )
        cand_jobs.append({"spec_path": spec_rel, "idempotency_key": f"cand-batch-s{seed}"})

    manifest_path = _write_json(
        project / "specs" / "batch_manifest.json",
        {"jobs": cand_jobs, "comparison_spec_path": "check_comparison.json"},
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(BATCH_EXP_SCRIPT),
            "--project",
            str(project),
            "--manifest",
            str(manifest_path),
            "--poll-seconds",
            "0.05",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["ok"] is True
    assert summary["total_jobs"] == 2
    assert summary["completed_jobs"] == 2
    assert summary["failed_jobs"] == 0
    assert [j["metric"] for j in summary["jobs"]] == [0.81, 0.84]
    assert summary["comparison"]["ok"] is True
    assert summary["comparison"]["status"] == "passed"

    fail_manifest = _write_json(
        project / "specs" / "fail_manifest.json",
        {
            "jobs": [
                {"spec_path": "specs/missing.json", "idempotency_key": "fail-1"},
                {"spec_path": "specs/cand_s1.json", "idempotency_key": "cand-batch-s1"},
            ]
        },
    )
    fail_proc = subprocess.run(
        [
            sys.executable,
            str(BATCH_EXP_SCRIPT),
            "--project",
            str(project),
            "--manifest",
            str(fail_manifest),
            "--poll-seconds",
            "0.05",
            "--stop-on-error",
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert fail_proc.returncode == 1
    fail_summary = json.loads(fail_proc.stdout)
    assert fail_summary["ok"] is False
    assert fail_summary["total_jobs"] == 2
    assert len(fail_summary["jobs"]) == 1
    assert fail_summary["jobs"][0]["status"] == "error"


def test_batch_read_papers_directory_vram_policy_and_skip_existing(tmp_path):
    pdf_dir = tmp_path / "papers"
    nested = pdf_dir / "sub"
    nested.mkdir(parents=True)
    p1 = pdf_dir / "alpha.pdf"
    p2 = nested / "beta.PDF"
    ignored = pdf_dir / "readme.txt"
    p1.write_bytes(b"%PDF-1.4\n")
    p2.write_bytes(b"%PDF-1.4\n")
    ignored.write_text("ignore me\n", encoding="utf-8")

    argv_log = tmp_path / "argv_log.jsonl"
    fake_reader = tmp_path / "fake_read_paper.py"
    fake_reader.write_text(
        "import argparse, json, pathlib, sys\n"
        f"log_path = pathlib.Path({str(argv_log)!r})\n"
        "with log_path.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('source')\n"
        "parser.add_argument('--out', required=True)\n"
        "parser.add_argument('--device', default='auto')\n"
        "parser.add_argument('--max-vram-ratio', type=float, default=None)\n"
        "parser.add_argument('--min-free-vram-gb', type=float, default=None)\n"
        "ns, _ = parser.parse_known_args()\n"
        "out = pathlib.Path(ns.out)\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "if 'broken' in ns.source:\n"
        "    print('parse error', file=sys.stderr)\n"
        "    raise SystemExit(1)\n"
        "md = out / 'paper.md'\n"
        "md.write_text('# Parsed ' + pathlib.Path(ns.source).stem + '\\n', encoding='utf-8')\n"
        "meta = {\n"
        "    'source': ns.source,\n"
        "    'status': 'SUCCESS',\n"
        "    'markdown_path': str(md),\n"
        "    'device_used': 'cpu' if ns.device == 'auto' else ns.device,\n"
        "    'page_count': 7,\n"
        "}\n"
        "(out / 'metadata.json').write_text(json.dumps(meta), encoding='utf-8')\n"
        "print(json.dumps(meta))\n",
        encoding="utf-8",
    )

    out_root = tmp_path / "docling_out"
    index_out = tmp_path / "index.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(BATCH_DOCLING_SCRIPT),
            str(pdf_dir),
            "--out-root",
            str(out_root),
            "--index-out",
            str(index_out),
            "--read-paper-script",
            str(fake_reader),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["ok"] is True
    assert summary["total"] == 2 and summary["succeeded"] == 2 and summary["failed"] == 0
    assert json.loads(index_out.read_text(encoding="utf-8")) == summary
    for entry in summary["papers"]:
        assert set(entry.keys()) == {"source", "status", "paper_md", "device_used", "page_count"}
        assert entry["status"] == "SUCCESS"
        assert entry["device_used"] == "cpu"
        assert entry["page_count"] == 7
        assert Path(entry["paper_md"]).is_file()

    logged = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    assert len(logged) == 2
    for call_argv in logged:
        assert "--device" in call_argv and call_argv[call_argv.index("--device") + 1] == "auto"
        assert "--max-vram-ratio" not in call_argv
        assert "--min-free-vram-gb" not in call_argv

    bad_reader = tmp_path / "always_fail.py"
    bad_reader.write_text("import sys; raise SystemExit(9)\n", encoding="utf-8")
    cached = subprocess.run(
        [
            sys.executable,
            str(BATCH_DOCLING_SCRIPT),
            str(pdf_dir),
            "--out-root",
            str(out_root),
            "--skip-existing",
            "--read-paper-script",
            str(bad_reader),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert cached.returncode == 0, cached.stdout + cached.stderr
    assert json.loads(cached.stdout)["succeeded"] == 2

    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\n")
    partial = subprocess.run(
        [
            sys.executable,
            str(BATCH_DOCLING_SCRIPT),
            str(p1),
            str(broken),
            "--out-root",
            str(tmp_path / "partial_out"),
            "--read-paper-script",
            str(fake_reader),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert partial.returncode == 1
    partial_summary = json.loads(partial.stdout)
    assert partial_summary["ok"] is False
    assert partial_summary["succeeded"] == 1 and partial_summary["failed"] == 1
    assert partial_summary["papers"][1]["status"] == "FAILURE"


def test_async_workflow_stdlib_and_end_to_end_handoff(tmp_path):
    stdlib = sys.stdlib_module_names
    tree = ast.parse(ASYNC_WF_PY.read_text(encoding="utf-8"), filename=str(ASYNC_WF_PY))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in stdlib
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            assert node.module.split(".")[0] in stdlib

    compile(ASYNC_WF_FILE.read_text(encoding="utf-8"), str(ASYNC_WF_FILE), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    project = tmp_path / "gestalt-async-proj"
    project.mkdir()
    opened = call_tool(
        "ka_delphi",
        {
            "project": str(project),
            "workflow": "gestalt_work",
            "action": "open",
            "mode": "async_collaboration",
            "goal": "Build two coupled helper modules in parallel.",
            "request_id": "open_async_1",
            "input": {"worker_count": 2},
        },
    )
    assert opened["ok"] is True, opened
    assert opened["mode"] == "async_collaboration"
    assert opened["workflow_script_path"] == str(ASYNC_WF_FILE)
    assert opened["workflow_args"]["run_id"] == opened["run_id"]
    assert opened["next_call"]["arguments"]["action"] == "prepare"

    run_id = opened["run_id"]
    mod = _load_module(ASYNC_WF_PY, "_test_gestalt_async_workflow")
    phases: list[str] = []
    logs: list[str] = []
    parallel_batches: list[int] = []

    def fake_agent(prompt: str, schema: dict[str, Any], role: str, type_name: str, workspace: str, model: str):
        async def _run() -> dict[str, Any]:
            assert type_name == "self" and workspace == "inherit"
            if "worker-1" in role:
                st = call_tool(
                    "ka_delphi",
                    {"project": str(project), "workflow": "gestalt_work", "action": "status", "run_id": run_id},
                )
                w1 = next(w for w in st["workers"] if w["agent_id"] == "worker-1")
                reserved = call_tool(
                    "ka_delphi",
                    {
                        "project": str(project),
                        "workflow": "gestalt_work",
                        "action": "update",
                        "run_id": run_id,
                        "request_id": "reserve_w1_task",
                        "input": {
                            "op": "reserve",
                            "agent_id": "worker-1",
                            "title": "Abandoned claim test task",
                            "description": "Verify release_abandoned frees this task after worker-1 ends.",
                        },
                    },
                )
                assert reserved["ok"] is True, reserved
                Path(w1["file_path"]).write_text("# Worker 1 Deliverable\n\nImplemented module A.\n", encoding="utf-8")
                return {
                    "status": "completed",
                    "file_path": w1["file_path"],
                    "summary": "Implemented module A in private workspace.",
                }
            st = call_tool(
                "ka_delphi",
                {"project": str(project), "workflow": "gestalt_work", "action": "status", "run_id": run_id},
            )
            w2 = next(w for w in st["workers"] if w["agent_id"] == "worker-2")
            return {
                "status": "completed",
                "file_path": w2["file_path"],
                "summary": "Implemented module B (write failed; body returned).",
                "body": "# Worker 2 Deliverable\n\nRecovered body for module B.\n",
            }

        return _run()

    async def fake_parallel(items: list[Any], fn: Any) -> list[Any]:
        parallel_batches.append(len(items))
        return list(await asyncio.gather(*(fn(item) for item in items)))

    handoff = asyncio.run(
        mod.run_async_workflow(
            {**opened["workflow_args"], "python": sys.executable},
            agent=fake_agent,
            parallel=fake_parallel,
            phase=phases.append,
            log=lambda *parts: logs.append(" ".join(str(p) for p in parts)),
            conversation_id="conv_async",
            step_index=3,
        )
    )
    assert phases == ["Prepare", "Collaborate", "Collect"]
    assert parallel_batches == [2]
    assert handoff["ok"] is True
    assert handoff["mode"] == "async_collaboration"
    assert len(handoff["deliverables"]) == 2
    assert handoff["collection"]["success"] is True

    by_agent = {item["agent_id"]: item for item in handoff["deliverables"]}
    assert by_agent["worker-1"]["fallback_written"] is False
    assert by_agent["worker-2"]["fallback_written"] is True
    assert "Recovered body for module B." in Path(by_agent["worker-2"]["file_path"]).read_text(encoding="utf-8")

    status_after = call_tool(
        "ka_delphi",
        {"project": str(project), "workflow": "gestalt_work", "action": "status", "run_id": run_id},
    )
    assert status_after["status"] == "active"
    abandoned_tasks = [t for t in status_after["tasks"] if t["title"] == "Abandoned claim test task"]
    assert len(abandoned_tasks) == 1 and abandoned_tasks[0]["state"] == "queued" and abandoned_tasks[0]["owner"] is None

    final_report = project / "final_async_report.md"
    final_report.write_text("# Final Integrated Report\n\nMerged worker-1 and worker-2 outputs.\n", encoding="utf-8")
    finished = call_tool(
        "ka_delphi",
        {
            "project": str(project),
            "workflow": "gestalt_work",
            "action": "finish",
            "run_id": run_id,
            "request_id": "finish_async_1",
            "file_path": str(final_report),
            "status": "completed",
        },
    )
    assert finished["ok"] is True and finished["status"] == "completed"
