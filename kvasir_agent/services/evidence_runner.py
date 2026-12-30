"""One detached wrapper per run; it owns completion, timeout and cancellation."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import time

from .apparatus import _sha256_file, compute_apparatus_digest
from .clean_overlay import (
    chmod_tree_readonly,
    force_rmtree,
    hash_keep_files,
    hash_keep_files_exact,
    overlay_keep_files,
    stage_base_snapshot,
    validate_relative_keep_path,
)
from .evidence import EvidenceService, TERMINAL
from .evidence_contracts import EvidenceError, read_json
from .leakage import scan_keep_files, stage_shuffled_train_csv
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


def _stage_replay_source(state, run_dir, origin, exec_env):
    src_id = origin.get("source_run_id")
    src_rec = state.read_run(src_id)
    src_run_dir = state.path(f"runs/{src_id}")
    replay_dir = run_dir / "replay_source"
    force_rmtree(replay_dir)
    replay_dir.mkdir(parents=True, exist_ok=True)
    art_hashes = {}
    try:
        for art in src_rec.get("artifacts") or []:
            rel = art["path"]
            src_art = within(src_run_dir, rel, exists=True)
            if not src_art.is_file():
                raise EvidenceError("artifact_unavailable", f"Replay source artifact is not a file: {rel}")
            dst_art = within(replay_dir, rel)
            dst_art.parent.mkdir(parents=True, exist_ok=True)
            hasher = hashlib.sha256()
            with src_art.open("rb") as src_f, dst_art.open("wb") as dst_f:
                while chunk := src_f.read(1_048_576):
                    hasher.update(chunk)
                    dst_f.write(chunk)
            actual_sha = hasher.hexdigest()
            expected_sha = art.get("sha256")
            if expected_sha is not None and (not isinstance(expected_sha, str) or actual_sha != expected_sha.lower()):
                raise EvidenceError("artifact_hash_mismatch", f"Replay source artifact sha256 mismatch: {rel}")
            art_hashes[rel] = actual_sha
        chmod_tree_readonly(replay_dir)
    except Exception:
        force_rmtree(replay_dir)
        raise
    exec_env["KVASIR_REPLAY_SOURCE_DIR"] = str(replay_dir.resolve())
    exec_env["KVASIR_REPLAY_SOURCE_RUN_ID"] = src_id
    return replay_dir, {"source_run_id": src_id, "artifact_hashes": art_hashes}


def _snapshot_base_keep(overlay_work, overlay_tmp, keep_files):
    base_keep_dir = overlay_tmp / "_base_keep"
    base_keep_dir.mkdir(parents=True, exist_ok=True)
    for kf in keep_files:
        rel_k = validate_relative_keep_path(kf)
        src_base = overlay_work / rel_k
        if src_base.is_file() and not src_base.is_symlink():
            dst_base = base_keep_dir / rel_k
            dst_base.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_base, dst_base)
    return base_keep_dir


def _stage_null_control(state, run_dir, null_ctrl, overlay_work, repo, exec_env):
    src_csv = within(state.project, null_ctrl["train_csv_path"], exists=True)
    null_tmp = run_dir / "null_control_tmp"
    force_rmtree(null_tmp)
    staged_csv = null_tmp / Path(null_ctrl["train_csv_path"]).name
    null_meta = stage_shuffled_train_csv(
        src_csv, staged_csv, null_ctrl["target_column"], int(null_ctrl["control_seed"])
    )
    null_meta["train_csv_path"] = null_ctrl["train_csv_path"]
    if overlay_work is not None and repo is not None and src_csv.is_relative_to(repo):
        dst_in_overlay = overlay_work / src_csv.relative_to(repo)
        dst_in_overlay.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(staged_csv, dst_in_overlay)
        null_meta["overlay_overwritten"] = True
    exec_env["KVASIR_NULL_CONTROL"] = "1"
    exec_env["KVASIR_NULL_CONTROL_TRAIN_CSV"] = str(staged_csv.resolve())
    return null_tmp, null_meta


def execute(project, run_id):
    service = EvidenceService(project)
    state = service.state
    my_identity = process_identity(os.getpid())
    with state.locked():
        record = state.read_run(run_id)
        if record["status"] != "starting" or not my_identity or record.get("worker") != my_identity:
            return
        spec, env = record["spec"], record["environment"]
        run_dir = state.path(f"runs/{run_id}")
        forced = "cancelled" if record.get("cancel_requested_at") else None
    process = None
    execution_started = None
    overlay_work = None
    overlay_tmp = None
    replay_dir = None
    null_tmp = None
    repo = None
    overlay_meta = None
    replay_meta = None
    null_meta = None
    overlay_apparatus = None
    finish_apparatus = None

    def _cleanup_overlay():
        for path in (overlay_work, overlay_tmp, replay_dir, null_tmp):
            if path is not None:
                force_rmtree(path)

    try:
        try:
            service.ready()
            if not forced:
                exec_cwd = within(state.project, spec["cwd"], exists=True)
                exec_env = {**os.environ, "KVASIR_RUN_DIR": str(run_dir),
                            "KVASIR_RUN_ID": run_id, "KVASIR_SEED": str(spec["seed"])}
                origin = spec.get("result_origin")
                if isinstance(origin, dict) and origin.get("kind") == "replayed":
                    replay_dir, replay_meta = _stage_replay_source(state, run_dir, origin, exec_env)
                repo = None
                clean_overlay = spec.get("clean_overlay")
                if isinstance(clean_overlay, dict) and clean_overlay.get("enabled"):
                    repo = within(state.project, env["baseline"]["repo_path"], exists=True)
                    if not exec_cwd.is_relative_to(repo):
                        raise EvidenceError("invalid_overlay_cwd", "Run cwd must reside inside baseline.repo_path.")
                    rel_cwd = exec_cwd.relative_to(repo)
                    keep_files = list(clean_overlay["keep_files"])
                    service.validate_overlay_keep_disjoint(env, keep_files, repo=repo)
                    overlay_work = run_dir / "overlay_work"
                    overlay_tmp = run_dir / "overlay_tmp"
                    overlay_tmp.mkdir(parents=True, exist_ok=True)
                    static_audit_cfg = clean_overlay.get("static_audit")
                    audit_on = isinstance(static_audit_cfg, dict) and bool(static_audit_cfg.get("enabled"))
                    static_audit_res = None
                    try:
                        snap = stage_base_snapshot(
                            repo, overlay_work,
                            base_ref=clean_overlay.get("base_ref") or env["baseline"].get("commit"),
                        )
                        overlay_apparatus = compute_apparatus_digest(
                            state.project, env, overlay_work=overlay_work, repo_root=repo,
                        )
                        base_keep_dir = (
                            _snapshot_base_keep(overlay_work, overlay_tmp, keep_files)
                            if (audit_on and snap["method"] == "git_archive")
                            else None
                        )
                        overlay_keep_files(repo, overlay_work, keep_files)
                        keep_hash = hash_keep_files(overlay_work, keep_files)
                        keep_hash_exact = hash_keep_files_exact(overlay_work, keep_files)
                        if audit_on:
                            static_audit_res = scan_keep_files(
                                overlay_work,
                                keep_files,
                                project_root=state.project,
                                token_sources=static_audit_cfg.get("token_sources"),
                                ban_urls=bool(static_audit_cfg.get("ban_urls", True)),
                                literal_cap=int(static_audit_cfg.get("literal_cap", 200)),
                                base_root=base_keep_dir,
                            )
                            if base_keep_dir is not None:
                                force_rmtree(base_keep_dir)
                    except EvidenceError:
                        raise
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
                        "keep_hash_exact": keep_hash_exact,
                    }
                    if static_audit_res is not None:
                        overlay_meta["static_audit"] = static_audit_res
                    overlay_work_resolved = overlay_work.resolve()
                    overlay_tmp_resolved = overlay_tmp.resolve()
                    exec_env.update({
                        "TMPDIR": str(overlay_tmp_resolved),
                        "TMP": str(overlay_tmp_resolved),
                        "TEMP": str(overlay_tmp_resolved),
                        "GIT_CEILING_DIRECTORIES": f"{overlay_work_resolved}{os.pathsep}{overlay_work_resolved.parent}",
                        "KVASIR_CLEAN_OVERLAY": "1",
                    })
                null_ctrl = spec.get("null_control")
                if isinstance(null_ctrl, dict) and null_ctrl.get("enabled"):
                    null_tmp, null_meta = _stage_null_control(state, run_dir, null_ctrl, overlay_work, repo, exec_env)
                with state.locked():
                    record = state.read_run(run_id)
                    if record["status"] != "starting" or record.get("worker") != my_identity:
                        return
                    service.ready()
                    if record.get("cancel_requested_at"):
                        forced = "cancelled"
                    else:
                        process = subprocess.Popen(
                            spec["command"], cwd=exec_cwd,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, env=exec_env,
                        )
                        execution_started = time.monotonic()
                        if overlay_apparatus is not None:
                            record["apparatus"] = overlay_apparatus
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
                    digest, size_bytes = _sha256_file(path)
                    record["artifacts"].append({
                        "path": output,
                        "size_bytes": size_bytes,
                        "sha256": digest,
                    })
                stdout_path = state.path(f"runs/{run_id}/stdout.log")
                stderr_path = state.path(f"runs/{run_id}/stderr.log")
                record["execution_receipt"] = {
                    "command": list(spec["command"]),
                    "exit_code": process.returncode if process else None,
                    "timed_out": forced == "timed_out",
                    "stdout_sha256": _sha256_file(stdout_path)[0] if stdout_path.is_file() else None,
                    "stderr_sha256": _sha256_file(stderr_path)[0] if stderr_path.is_file() else None,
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
            if record["status"] in TERMINAL or record.get("worker") != my_identity:
                return
            record.update(status=forced or ("completed" if process and process.returncode == 0 else "failed"),
                          finished_at=now(), evidence_status="invalid",
                          exit_code=process.returncode if process else None,
                          error_type=exc.kind if isinstance(exc, EvidenceError) else "execution_error")
        finally:
            if overlay_work is not None and repo is not None and isinstance(record.get("environment"), dict):
                try:
                    finish_apparatus = compute_apparatus_digest(
                        state.project, record["environment"], overlay_work=overlay_work, repo_root=repo,
                    )
                except (EvidenceError, OSError):
                    pass
            _cleanup_overlay()
        if overlay_meta is not None:
            record["clean_overlay_result"] = {
                "verified": record.get("evidence_status") == "recorded",
                **overlay_meta,
            }
        if replay_meta is not None:
            record["replay_source"] = replay_meta
        if null_meta is not None:
            record["null_control_result"] = null_meta
        if overlay_apparatus is not None:
            record["apparatus"] = overlay_apparatus
        if finish_apparatus is not None:
            record["apparatus_at_finish"] = finish_apparatus
        elif overlay_work is None and isinstance(record.get("environment"), dict):
            try:
                record["apparatus_at_finish"] = compute_apparatus_digest(state.project, record["environment"])
            except (EvidenceError, OSError):
                pass
        if execution_started is not None:
            record["elapsed_seconds"] = time.monotonic() - execution_started
        if record.get("spec", {}).get("schema_version") == 2:
            record["observations_snapshot"] = service.observations(record)
        with state.locked():
            # Retain stop provenance, while the wrapper owns the actual terminal fact.
            current = state.read_run(run_id)
            if current["status"] in TERMINAL or current.get("worker") != my_identity:
                return
            if current.get("cancel_requested_at"):
                record["cancel_requested_at"] = current["cancel_requested_at"]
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
