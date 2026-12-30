"""Regression tests for scripts/ka_backend.py, ka_batch_experiment.py, install_agy.py, and init_project.sh."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError

ROOT = Path(__file__).resolve().parents[1]
BACKEND_SCRIPT = ROOT / "scripts" / "ka_backend.py"
BATCH_SCRIPT = ROOT / "scripts" / "ka_batch_experiment.py"
INSTALL_SH = ROOT / "scripts" / "install_agy.sh"
INIT_SH = ROOT / "scripts" / "init_project.sh"


def _init_project(project: Path) -> None:
    project.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ka_admin.py"), "init", "--project", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_ka_backend_lookup_skips_corrupt_run_and_preserves_evidence_error_kind(tmp_path):
    uninit = tmp_path / "uninit-proj"
    uninit.mkdir()
    uninit_proc = subprocess.run(
        [sys.executable, str(BACKEND_SCRIPT)],
        input=json.dumps({"operation": "lookup_run", "project": str(uninit), "idempotency_key": "k1"}),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert uninit_proc.returncode == 1
    uninit_res = json.loads(uninit_proc.stdout)
    assert uninit_res["ok"] is False
    assert uninit_res["error_type"] == "not_initialized"

    project = tmp_path / "proj"
    _init_project(project)
    runs_dir = project / "Kvasir-agent" / "runs"
    (runs_dir / "aaa_corrupt").mkdir(parents=True)
    (runs_dir / "aaa_corrupt" / "run.json").write_text("{not valid json", encoding="utf-8")
    _write_json(
        runs_dir / "zzz_valid" / "run.json",
        {
            "run_id": "zzz_valid",
            "idempotency_key": "c_1234567890abcdef-r0001-a",
            "status": "completed",
            "evidence_status": "recorded",
            "metric": 0.88,
        },
    )

    lookup_proc = subprocess.run(
        [sys.executable, str(BACKEND_SCRIPT)],
        input=json.dumps({
            "operation": "lookup_run",
            "project": str(project),
            "idempotency_key": "c_1234567890abcdef-r0001-a",
        }),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert lookup_proc.returncode == 0, lookup_proc.stdout + lookup_proc.stderr
    lookup_res = json.loads(lookup_proc.stdout)
    assert lookup_res["ok"] is True
    assert lookup_res["run"]["run_id"] == "zzz_valid"
    assert lookup_res["run"]["status"] == "completed"


def test_ka_batch_experiment_rejects_nonfinite_poll_and_stops_active_run_on_sigterm(tmp_path):
    project = tmp_path / "batch-sig"
    _init_project(project)
    (project / "data.txt").write_text("x\n", encoding="utf-8")
    pid_file = project / "child.pid"
    (project / "slow_eval.py").write_text(
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    _write_json(
        project / "env.json",
        {
            "schema_version": 1,
            "env_id": "env_sig",
            "baseline": {"repo_path": "."},
            "protected_files": [{"path": "slow_eval.py"}],
            "datasets": [{"path": "data.txt"}],
            "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
        },
    )
    _write_json(
        project / "spec.json",
        {
            "schema_version": 1,
            "purpose": "baseline",
            "command": [sys.executable, "slow_eval.py"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "base",
            "seed": 1,
            "resources": {"timeout_seconds": 60, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
        },
    )
    manifest = _write_json(project / "manifest.json", {"jobs": [{"spec_path": "spec.json", "idempotency_key": "sig-job-1"}]})

    for bad_poll in ("nan", "inf", "-inf", "-0.5"):
        bad = subprocess.run(
            [sys.executable, str(BATCH_SCRIPT), "--project", str(project), "--manifest", str(manifest), f"--poll-seconds={bad_poll}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert bad.returncode == 2
        assert json.loads(bad.stdout)["error_type"] == "invalid_arguments"

    for sig_idx, sig in enumerate((signal.SIGTERM, signal.SIGINT), start=1):
        pid_file.unlink(missing_ok=True)
        sig_manifest = _write_json(
            project / f"manifest_{sig_idx}.json",
            {"jobs": [{"spec_path": "spec.json", "idempotency_key": f"sig-job-{sig_idx}"}]},
        )
        proc = subprocess.Popen(
            [sys.executable, str(BATCH_SCRIPT), "--project", str(project), "--manifest", str(sig_manifest), "--poll-seconds", "10"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not pid_file.is_file() and time.monotonic() < deadline:
                assert proc.poll() is None, "batch exited unexpectedly before child started"
                time.sleep(0.05)
            assert pid_file.is_file(), "child process did not start in time"
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())

            proc.send_signal(sig)
            stdout, stderr = proc.communicate(timeout=15)
            assert proc.returncode == 128 + sig, stdout + stderr
            payload = json.loads(stdout)
            assert payload["ok"] is False
            assert payload["error_type"] == "interrupted"
            assert payload["signal"] == int(sig)

            service = EvidenceService(str(project))
            runs = service.status()["runs"]
            assert len(runs) == sig_idx
            assert all(r["status"] in {"cancelled", "interrupted"} for r in runs)

            wait_dead = time.monotonic() + 5.0
            alive = True
            while time.monotonic() < wait_dead:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            assert not alive, f"Child process {child_pid} was orphaned after signal {sig}"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_install_agy_resolves_bare_python3_preserving_venv_and_init_project_honors_kvasir_python(tmp_path):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    symlinked_python = fake_bin / "python3"
    symlinked_python.symlink_to(sys.executable)

    plugin_dir = tmp_path / "agy-plugin"
    env_bare = {
        k: v
        for k, v in os.environ.items()
        if k not in {"KVASIR_PYTHON", "ALPHAXIV_API_KEY", "HF_TOKEN", "AGY_PLUGIN_DIR"}
    }
    env_bare["PATH"] = f"{fake_bin}:{env_bare.get('PATH', '')}"
    env_bare["PYTHONDONTWRITEBYTECODE"] = "1"

    proc = subprocess.run(
        ["bash", str(INSTALL_SH), "--plugin-dir", str(plugin_dir), "--plugin-only", "--no-remote-mcp", "--json"],
        env=env_bare,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout)
    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    expected_exec = subprocess.check_output(
        [str(symlinked_python), "-c", "import sys; print(sys.executable)"],
        text=True,
    ).strip()
    assert Path(expected_exec).is_absolute()
    assert mcp_cfg["mcpServers"]["core"]["command"] == expected_exec
    assert mcp_cfg["mcpServers"]["core"]["command"] != "python3"
    assert summary["python"] == expected_exec

    # init_project.sh must honor KVASIR_PYTHON even when bare python3 in PATH fails.
    broken_bin = tmp_path / "broken-bin"
    broken_bin.mkdir()
    broken_py = broken_bin / "python3"
    broken_py.write_text("#!/usr/bin/env bash\necho 'wrong python3' >&2\nexit 99\n", encoding="utf-8")
    broken_py.chmod(0o755)
    project = tmp_path / "init-env-proj"
    project.mkdir()
    init_env = {**os.environ, "PATH": f"{broken_bin}:{os.environ.get('PATH', '')}", "KVASIR_PYTHON": sys.executable}
    init_proc = subprocess.run(
        ["bash", str(INIT_SH), str(project)],
        env=init_env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert init_proc.returncode == 0, init_proc.stdout + init_proc.stderr
    assert (project / "Kvasir-agent" / "research.yaml").is_file()


def test_ka_batch_experiment_stops_live_run_on_status_evidence_error(tmp_path, monkeypatch):
    project = tmp_path / "batch-status-err"
    _init_project(project)
    (project / "data.txt").write_text("x\n", encoding="utf-8")
    pid_file = project / "slow_child.pid"
    (project / "slow_eval.py").write_text(
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    job2_saw_alive = project / "job2_saw_alive.txt"
    (project / "fast_eval.py").write_text(
        "import json, os, pathlib\n"
        f"pid_path = pathlib.Path({str(pid_file)!r})\n"
        "alive = False\n"
        "if pid_path.is_file():\n"
        "    try:\n"
        "        os.kill(int(pid_path.read_text(encoding='utf-8').strip()), 0)\n"
        "        alive = True\n"
        "    except ProcessLookupError:\n"
        "        alive = False\n"
        f"pathlib.Path({str(job2_saw_alive)!r}).write_text(str(alive), encoding='utf-8')\n"
        "out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        "out.write_text(json.dumps({'score': 0.9}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    _write_json(
        project / "env.json",
        {
            "schema_version": 1,
            "env_id": "env_err",
            "baseline": {"repo_path": "."},
            "protected_files": [{"path": "slow_eval.py"}, {"path": "fast_eval.py"}],
            "datasets": [{"path": "data.txt"}],
            "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
        },
    )
    _write_json(
        project / "spec_slow.json",
        {
            "schema_version": 1,
            "purpose": "baseline",
            "command": [sys.executable, "slow_eval.py"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "slow",
            "seed": 1,
            "resources": {"timeout_seconds": 60, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
        },
    )
    _write_json(
        project / "spec_fast.json",
        {
            "schema_version": 1,
            "purpose": "baseline",
            "command": [sys.executable, "fast_eval.py"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "fast",
            "seed": 2,
            "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
        },
    )

    spec = importlib.util.spec_from_file_location("_test_ka_batch_experiment", BATCH_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    orig_status = EvidenceService.status
    failed_once = {"done": False}
    job1_run_id: list[str] = []

    def flaky_status(self, run_id: str | None = None):
        if run_id and not failed_once["done"]:
            deadline = time.monotonic() + 10.0
            while not pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert pid_file.is_file(), "job1 child never started"
            failed_once["done"] = True
            job1_run_id.append(run_id)
            raise EvidenceError("corrupt_state", "simulated status read failure")
        return orig_status(self, run_id)

    monkeypatch.setattr(EvidenceService, "status", flaky_status)
    orig_sigterm = signal.getsignal(signal.SIGTERM)
    orig_sigint = signal.getsignal(signal.SIGINT)
    summary = mod.run_batch(
        str(project),
        [
            {"spec_path": "spec_slow.json", "idempotency_key": "err-job-1"},
            {"spec_path": "spec_fast.json", "idempotency_key": "ok-job-2"},
        ],
        poll_seconds=0.05,
        stop_on_error=False,
    )
    assert signal.getsignal(signal.SIGTERM) == orig_sigterm
    assert signal.getsignal(signal.SIGINT) == orig_sigint
    assert summary["ok"] is False
    assert summary["failed_jobs"] == 1
    assert summary["completed_jobs"] == 1
    assert summary["jobs"][0]["status"] == "error"
    assert summary["jobs"][0]["error_type"] == "corrupt_state"
    assert summary["jobs"][0]["run_id"] == job1_run_id[0]
    assert summary["jobs"][1]["ok"] is True
    assert job2_saw_alive.read_text(encoding="utf-8").strip() == "False"

    svc = EvidenceService(str(project))
    run1 = orig_status(svc, job1_run_id[0])
    assert run1["status"] in {"cancelled", "interrupted"}
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    alive = True
    try:
        os.kill(child_pid, 0)
    except ProcessLookupError:
        alive = False
    assert not alive, f"Job 1 child {child_pid} leaked after status EvidenceError"
