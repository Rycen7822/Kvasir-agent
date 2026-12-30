#!/usr/bin/env python3
"""Sequential batch runner for managed Kvasir experiments and optional comparison check."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import signal
import sys
import threading
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kvasir_agent.services.evidence import EvidenceService, TERMINAL
from kvasir_agent.services.evidence_contracts import EvidenceError, read_json


class _BatchTerminated(BaseException):
    def __init__(self, signum: int) -> None:
        super().__init__(f"Batch terminated by signal {signum}")
        self.signum = signum


def _load_manifest(manifest_path: Path) -> tuple[list[dict[str, str]], str | None]:
    raw = read_json(manifest_path, limit=5_000_000)
    comparison_spec_path: str | None = None
    if isinstance(raw, list):
        raw_jobs = raw
    elif isinstance(raw, dict):
        raw_jobs = raw.get("jobs")
        comp = raw.get("comparison_spec_path")
        if comp is not None:
            if not isinstance(comp, str) or not comp.strip():
                raise ValueError("comparison_spec_path must be a nonempty string when provided.")
            comparison_spec_path = comp.strip()
    else:
        raise ValueError("Batch manifest must be a JSON object with a 'jobs' list or a JSON list of jobs.")

    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise ValueError("Batch manifest must contain at least one job.")

    jobs: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for idx, item in enumerate(raw_jobs, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Job #{idx} must be a JSON object.")
        spec_path = item.get("spec_path")
        if not isinstance(spec_path, str) or not spec_path.strip():
            raise ValueError(f"Job #{idx} requires a nonempty 'spec_path'.")
        key = item.get("idempotency_key")
        if key is None:
            key = f"batch-{idx:03d}-{Path(spec_path).stem}"
        elif not isinstance(key, str) or not key.strip():
            raise ValueError(f"Job #{idx} 'idempotency_key' must be a nonempty string.")
        key = key.strip()
        if key in seen_keys:
            raise ValueError(f"Duplicate idempotency_key in batch manifest: {key}")
        seen_keys.add(key)
        jobs.append({"spec_path": spec_path.strip(), "idempotency_key": key})
    return jobs, comparison_spec_path


def run_batch(
    project: str,
    jobs: list[dict[str, str]],
    *,
    comparison_spec_path: str | None = None,
    poll_seconds: float = 2.0,
    stop_on_error: bool = False,
) -> dict[str, Any]:
    if not math.isfinite(poll_seconds) or poll_seconds < 0:
        raise ValueError("poll_seconds must be a finite number >= 0.")
    service = EvidenceService(project)
    service.ready()
    results: list[dict[str, Any]] = []
    active_run_id: str | None = None
    active_key: str | None = None
    is_main = threading.current_thread() is threading.main_thread()
    prev_handlers: dict[int, Any] = {}

    def _find_run_by_key(key: str) -> str | None:
        runs_dir = service.state.path("runs")
        if not runs_dir.is_dir():
            return None
        for path in sorted(runs_dir.glob("*/run.json")):
            try:
                rec = service.state.read_run(path.parent.name)
            except EvidenceError:
                continue
            if rec.get("idempotency_key") == key and isinstance(rec.get("run_id"), str):
                return rec["run_id"]
        return None

    def _stop_active() -> None:
        nonlocal active_run_id, active_key
        rid = active_run_id or (_find_run_by_key(active_key) if active_key else None)
        active_run_id = None
        active_key = None
        if not rid:
            return
        saved_handlers: dict[int, Any] = {}
        if is_main:
            for sig in (signal.SIGINT, signal.SIGTERM):
                saved_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, signal.SIG_IGN)
        try:
            service.stop(rid)
        except Exception:
            pass
        finally:
            for sig, handler in saved_handlers.items():
                signal.signal(sig, handler)

    def _handle_signal(signum: int, _frame: Any) -> None:
        raise _BatchTerminated(signum)

    if is_main:
        for sig in (signal.SIGINT, signal.SIGTERM):
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _handle_signal)

    try:
        for idx, job in enumerate(jobs, start=1):
            spec_path = job["spec_path"]
            key = job["idempotency_key"]
            active_key = key
            active_run_id = None
            try:
                receipt = service.run(spec_path, key)
                run_id = receipt.get("run_id")
                active_run_id = run_id if isinstance(run_id, str) else None
                while run_id and receipt.get("status") not in TERMINAL:
                    if poll_seconds > 0:
                        time.sleep(poll_seconds)
                    receipt = service.status(run_id)
                active_run_id = None
                active_key = None
                entry: dict[str, Any] = {
                    "index": idx,
                    "spec_path": spec_path,
                    "idempotency_key": key,
                    "ok": receipt.get("status") == "completed",
                    "run_id": run_id,
                    "status": receipt.get("status"),
                    "evidence_status": receipt.get("evidence_status"),
                    "metric": receipt.get("metric"),
                    "record_path": receipt.get("record_path"),
                }
                if receipt.get("error_type"):
                    entry["error_type"] = receipt["error_type"]
            except EvidenceError as exc:
                failed_run_id = active_run_id
                if active_run_id:
                    _stop_active()
                else:
                    active_run_id = None
                    active_key = None
                entry = {
                    "index": idx,
                    "spec_path": spec_path,
                    "idempotency_key": key,
                    "ok": False,
                    "run_id": failed_run_id,
                    "status": "error",
                    "error_type": exc.kind,
                    "error": str(exc)[:240],
                }
            results.append(entry)
            if not entry["ok"] and stop_on_error:
                break
    except BaseException:
        _stop_active()
        raise
    finally:
        for sig, handler in prev_handlers.items():
            signal.signal(sig, handler)

    comparison: dict[str, Any] | None = None
    if comparison_spec_path:
        try:
            comparison = service.check(comparison_spec_path)
        except EvidenceError as exc:
            comparison = {
                "ok": False,
                "status": "error",
                "error_type": exc.kind,
                "error": str(exc)[:240],
            }

    completed_jobs = sum(1 for item in results if item["ok"])
    failed_jobs = len(results) - completed_jobs
    comparison_ok = True if comparison is None else (bool(comparison.get("ok")) and comparison.get("status") == "passed")
    summary: dict[str, Any] = {
        "ok": len(results) == len(jobs) and failed_jobs == 0 and comparison_ok,
        "project": str(service.state.project),
        "total_jobs": len(jobs),
        "completed_jobs": completed_jobs,
        "failed_jobs": failed_jobs,
        "jobs": results,
    }
    if comparison is not None:
        summary["comparison"] = comparison
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Absolute path to an initialized Kvasir research project.")
    parser.add_argument("--manifest", required=True, help="Path to JSON batch manifest listing RunSpec jobs.")
    parser.add_argument(
        "--comparison-spec-path",
        default=None,
        help="Optional CheckSpec (target=comparison) path overriding manifest comparison_spec_path.",
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=2.0,
        help="Polling interval in seconds while waiting for each managed run to terminate (default: 2.0).",
    )
    parser.add_argument(
        "--stop-on-error",
        action="store_true",
        help="Stop launching remaining jobs after the first failed or non-completed run.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not math.isfinite(args.poll_seconds) or args.poll_seconds < 0:
        print(json.dumps({"ok": False, "error_type": "invalid_arguments", "error": "--poll-seconds must be a finite number >= 0"}))
        return 2
    try:
        jobs, manifest_comp = _load_manifest(Path(args.manifest).expanduser().resolve())
        comparison_spec = args.comparison_spec_path or manifest_comp
        result = run_batch(
            args.project,
            jobs,
            comparison_spec_path=comparison_spec,
            poll_seconds=args.poll_seconds,
            stop_on_error=args.stop_on_error,
        )
    except _BatchTerminated as exc:
        print(json.dumps({"ok": False, "error_type": "interrupted", "error": str(exc), "signal": exc.signum}, ensure_ascii=False))
        return 128 + exc.signum
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "error_type": "interrupted", "error": "Batch interrupted", "signal": signal.SIGINT}, ensure_ascii=False))
        return 128 + signal.SIGINT
    except (EvidenceError, ValueError, OSError) as exc:
        result = {
            "ok": False,
            "error_type": exc.kind if isinstance(exc, EvidenceError) else "invalid_manifest",
            "error": str(exc)[:240],
        }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
