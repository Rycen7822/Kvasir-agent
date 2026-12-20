"""One detached wrapper per run; it owns completion, timeout and cancellation."""
from __future__ import annotations

import hashlib
import os
import selectors
import signal
import subprocess
import time

from .clean_overlay import force_rmtree, hash_keep_files, overlay_keep_files, stage_base_snapshot
from .evidence import EvidenceService
from .evidence_contracts import EvidenceError, read_json
from .metric import extract_metric_value, validate_metric_result
from .research_state import alive, now, process_identity, within


def terminate(identity):
    if not alive(identity):
        return False
    pid = identity["pid"]
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    deadline = time.monotonic() + 0.5
    while alive(identity) and time.monotonic() < deadline:
        time.sleep(0.02)
    # The leader may already be a zombie while descendants still hold pipes.
    # A PID cannot be reused until this wrapper reaps its direct child.
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return True


def execute(project, run_id):
    service = EvidenceService(project)
    state = service.state
    process = None
    execution_started = None
    forced = None
    overlay_work = None
    overlay_tmp = None
    overlay_meta = None

    def _cleanup_overlay():
        if overlay_work is not None:
            force_rmtree(overlay_work)
        if overlay_tmp is not None:
            force_rmtree(overlay_tmp)

    try:
        try:
            with state.locked():
                service.ready()
                record = state.read_run(run_id)
                if record["status"] != "starting":
                    return
                if record.get("worker") != process_identity(os.getpid()):
                    raise EvidenceError("worker_identity_mismatch", "Unexpected worker instance.")
                spec, env = record["spec"], record["environment"]
                run_dir = state.path(f"runs/{run_id}")
                if record.get("cancel_requested_at"):
                    forced = "cancelled"
            if not forced:
                exec_cwd = within(state.project, spec["cwd"], exists=True)
                exec_env = {**os.environ, "KVASIR_RUN_DIR": str(run_dir),
                            "KVASIR_RUN_ID": run_id, "KVASIR_SEED": str(spec["seed"])}
                clean_overlay = spec.get("clean_overlay")
                if isinstance(clean_overlay, dict) and clean_overlay.get("enabled"):
                    repo = within(state.project, env["baseline"]["repo_path"], exists=True)
                    if not exec_cwd.is_relative_to(repo):
                        raise EvidenceError("invalid_overlay_cwd", "Run cwd must reside inside baseline.repo_path.")
                    rel_cwd = exec_cwd.relative_to(repo)
                    keep_files = list(clean_overlay["keep_files"])
                    overlay_work = run_dir / "overlay_work"
                    overlay_tmp = run_dir / "overlay_tmp"
                    overlay_tmp.mkdir(parents=True, exist_ok=True)
                    try:
                        snap = stage_base_snapshot(
                            repo, overlay_work,
                            base_ref=clean_overlay.get("base_ref") or env["baseline"].get("commit"),
                        )
                        overlay_keep_files(repo, overlay_work, keep_files)
                        keep_hash = hash_keep_files(overlay_work, keep_files)
                    except (ValueError, RuntimeError, OSError) as exc:
                        raise EvidenceError("overlay_stage_failed", str(exc)[:240]) from exc
                    exec_cwd = overlay_work / rel_cwd
                    if not exec_cwd.is_dir():
                        raise EvidenceError("invalid_overlay_cwd", "Run cwd does not exist inside clean overlay.")
                    overlay_meta = {
                        "method": snap["method"],
                        "base_ref": snap["resolved_ref"],
                        "keep_files": keep_files,
                        "keep_hash": keep_hash,
                    }
                    overlay_work_resolved = overlay_work.resolve()
                    overlay_tmp_resolved = overlay_tmp.resolve()
                    exec_env.update({
                        "TMPDIR": str(overlay_tmp_resolved),
                        "TMP": str(overlay_tmp_resolved),
                        "TEMP": str(overlay_tmp_resolved),
                        "GIT_CEILING_DIRECTORIES": f"{overlay_work_resolved}{os.pathsep}{overlay_work_resolved.parent}",
                        "KVASIR_CLEAN_OVERLAY": "1",
                    })
                with state.locked():
                    service.ready()
                    record = state.read_run(run_id)
                    if record["status"] != "starting":
                        return
                    if record.get("cancel_requested_at"):
                        forced = "cancelled"
                    else:
                        process = subprocess.Popen(
                            spec["command"], cwd=exec_cwd,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, env=exec_env,
                        )
                        execution_started = time.monotonic()
                        record.update(status="running", process=process_identity(process.pid), started_at=now())
                        state.write(f"runs/{run_id}/run.json", record)
            if process:
                started = time.monotonic()
                selector = selectors.DefaultSelector()
                truncated = False
                handles = []
                try:
                    for stream, name in [(process.stdout, "stdout.log"), (process.stderr, "stderr.log")]:
                        handle = state.path(f"runs/{run_id}/{name}").open("wb")
                        handles.append(handle)
                        os.set_blocking(stream.fileno(), False)
                        selector.register(stream, selectors.EVENT_READ, [handle, 0])
                    while True:
                        for key, _ in selector.select(timeout=0.05):
                            block = os.read(key.fileobj.fileno(), 65536)
                            if not block:
                                selector.unregister(key.fileobj)
                                continue
                            handle, count = key.data
                            available = max(0, spec["resources"]["max_log_bytes"] - count)
                            handle.write(block[:available])
                            key.data[1] += min(len(block), available)
                            truncated = truncated or len(block) > available
                        # Observe exit before cancellation so a late stop cannot
                        # overwrite an already completed run.
                        # Observe without reaping: retain ownership of this PID
                        # until the whole process group has been cleaned up.
                        if os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                            break
                        current = state.read_run(run_id)
                        if current.get("cancel_requested_at"):
                            forced = "cancelled"
                        elif time.monotonic() - started > spec["resources"]["timeout_seconds"]:
                            forced = "timed_out"
                        if forced:
                            terminate(record["process"])
                            break
                    # Close any descendants left in the owned process group.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=5)
                    for key in list(selector.get_map().values()):
                        while True:
                            try:
                                block = os.read(key.fileobj.fileno(), 65536)
                            except BlockingIOError:
                                break
                            if not block:
                                break
                            handle, count = key.data
                            available = max(0, spec["resources"]["max_log_bytes"] - count)
                            handle.write(block[:available])
                            key.data[1] += min(len(block), available)
                            truncated = truncated or len(block) > available
                finally:
                    selector.close()
                    for handle in handles:
                        handle.close()
                    process.stdout.close()
                    process.stderr.close()
                record["logs_truncated"] = truncated
            record.update(status=forced or ("completed" if process and process.returncode == 0 else "failed"),
                          exit_code=process.returncode if process else None, finished_at=now(),
                          evidence_status="invalid", artifacts=[])
            if record["status"] == "completed":
                for output in sorted(set([spec["metrics_path"], *spec["outputs"]])):
                    path = within(run_dir, output, exists=True)
                    if not path.is_file():
                        raise EvidenceError("artifact_unavailable", "Declared output is not a file.")
                    raw_bytes = path.read_bytes()
                    record["artifacts"].append({
                        "path": output,
                        "size_bytes": len(raw_bytes),
                        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    })
                stdout_path = state.path(f"runs/{run_id}/stdout.log")
                stderr_path = state.path(f"runs/{run_id}/stderr.log")
                record["execution_receipt"] = {
                    "command": list(spec["command"]),
                    "exit_code": process.returncode if process else None,
                    "timed_out": forced == "timed_out",
                    "stdout_sha256": hashlib.sha256(stdout_path.read_bytes()).hexdigest() if stdout_path.is_file() else None,
                    "stderr_sha256": hashlib.sha256(stderr_path.read_bytes()).hexdigest() if stderr_path.is_file() else None,
                    "logs_truncated": bool(record.get("logs_truncated", False)),
                }
                metric = extract_metric_value(read_json(within(run_dir, spec["metrics_path"], exists=True)), env["primary_metric"])
                if not metric["ok"]:
                    raise EvidenceError(metric["error_type"], "Run metric is invalid.")
                valid = validate_metric_result(env["primary_metric"], value=metric["value"], artifacts=spec["outputs"])
                if not valid["ok"]:
                    raise EvidenceError(valid["error_type"], "Run metric violates its contract.")
                record.update(metric=metric["value"], evidence_status="recorded")
        except Exception as exc:
            if process and process.returncode is None:
                terminate(process_identity(process.pid))
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            record = state.read_run(run_id)
            record.update(status=forced or ("completed" if process and process.returncode == 0 else "failed"),
                          finished_at=now(), evidence_status="invalid",
                          exit_code=process.returncode if process else None,
                          error_type=exc.kind if isinstance(exc, EvidenceError) else "execution_error")
        finally:
            _cleanup_overlay()
        if overlay_meta is not None:
            record["clean_overlay_result"] = {
                "verified": record.get("evidence_status") == "recorded",
                **overlay_meta,
            }
        if execution_started is not None:
            record["elapsed_seconds"] = time.monotonic() - execution_started
        if record.get("spec", {}).get("schema_version") == 2:
            record["observations_snapshot"] = service.observations(record)
        with state.locked():
            # Retain stop provenance, while the wrapper owns the actual terminal fact.
            current = state.read_run(run_id)
            if current.get("cancel_requested_at"):
                record["cancel_requested_at"] = current["cancel_requested_at"]
            if current["status"] in {"cancelled", "interrupted"}:
                return
            record["derivation_status"] = "partial"
            state.write(f"runs/{run_id}/run.json", record)
            try:
                service.derive(record)
                record["derivation_status"] = "complete"
            except (OSError, EvidenceError):
                pass
            state.write(f"runs/{run_id}/run.json", record)
    finally:
        _cleanup_overlay()
