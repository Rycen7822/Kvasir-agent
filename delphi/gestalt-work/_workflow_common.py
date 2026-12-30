"""Stdlib-only shared plumbing for Gestalt-Work AGY workflow supervisors (`hard` & `relay_climb`).

Loads generic stdlib primitives from `delphi/_workflow_base.py` via
`importlib.util.spec_from_file_location` and re-exports them alongside
Gestalt-Work-specific helpers so `hard_workflow.py` and `relay_workflow.py`
work inside AGY's isolated `run_workflow` runtime with zero duplication.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parents[1] / "_workflow_base.py"
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load _workflow_base.py from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    return mod


_base = _load_workflow_base()

load_module_from_path = _base.load_module_from_path
load_sibling_module = _base.load_sibling_module
atomic_write_text = _base.atomic_write_text
read_jsonl = _base.read_jsonl
append_jsonl = _base.append_jsonl
load_index_json = _base.load_index_json
parse_json_stdout = _base.parse_json_stdout
resolve_python_bin = _base.resolve_python_bin
await_agent_handle = _base.await_agent_handle
SubprocessJsonBridge = _base.SubprocessJsonBridge

MAX_CONSECUTIVE_FAILURES = 2
DEFAULT_STAGGER_SLICE_SECONDS = 1.0
DEFAULT_PAUSE_POLL_SECONDS = 5.0
SLOT_AGENT_RE = re.compile(r"^s(\d+)-g(\d+)$")
FAILED_SLOT_STOP_REASONS = frozenset(
    {"consecutive_failures", "slot_exception", "status_error", "recruit_error"}
)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract the rightmost valid outer JSON object embedded in `text`, or None."""
    if not isinstance(text, str) or "{" not in text:
        return None
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            direct = json.loads(stripped)
            if isinstance(direct, dict):
                return direct
        except ValueError:
            pass
    decoder = json.JSONDecoder()
    outer_objects: list[dict[str, Any]] = []
    covered_until = 0
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("{", idx)
        if start == -1:
            break
        if start < covered_until:
            idx = covered_until
            continue
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            idx = start + 1
            continue
        if isinstance(obj, dict):
            outer_objects.append(obj)
            covered_until = end
            idx = end
        else:
            idx = start + 1
    return outer_objects[-1] if outer_objects else None


async def run_monitored_worker(
    worker_handle: Any,
    *,
    started_at: float,
    referee_enabled: bool,
    referee_interval_seconds: float,
    first_check_delay: float,
    check_referee: Callable[[int, float], Any] | None = None,
    poll_slice_seconds: float | None = None,
    log: Callable[..., Any] | None = None,
    label: str = "",
) -> tuple[Any, str | None]:
    """Await `worker_handle` under an optional plateau-referee watchdog."""
    worker_task: asyncio.Task[Any] = asyncio.create_task(await_agent_handle(worker_handle))
    watchdog_task: asyncio.Task[None] | None = None
    referee_reset_reason: str | None = None

    async def _sleep_check(duration: float) -> None:
        if duration <= 0:
            return
        if poll_slice_seconds is None or poll_slice_seconds <= 0:
            await asyncio.sleep(duration)
            return
        deadline = time.monotonic() + duration
        while not worker_task.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(remaining, poll_slice_seconds))

    if referee_enabled and referee_interval_seconds > 0 and check_referee is not None:
        async def _referee_watchdog() -> None:
            nonlocal referee_reset_reason
            check_idx = 0
            while not worker_task.done():
                wait_for = (
                    max(0.0, float(first_check_delay) - (time.monotonic() - started_at))
                    if check_idx == 0
                    else max(float(referee_interval_seconds), 0.1)
                )
                await _sleep_check(wait_for)
                if worker_task.done():
                    break
                check_idx += 1
                try:
                    elapsed_now = time.monotonic() - started_at
                    verdict = await check_referee(check_idx, elapsed_now)
                    if worker_task.done() or not isinstance(verdict, dict):
                        continue
                    if verdict.get("should_reset") and not worker_task.done():
                        referee_reset_reason = str(
                            verdict.get("reset_reason") or verdict.get("reason") or "plateau_reset"
                        )
                        worker_task.cancel()
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if log is not None:
                        tag = f"[{label}] " if label else ""
                        log(f"{tag}plateau referee check #{check_idx} failed (ignored): {str(exc)[:200]}")

        watchdog_task = asyncio.create_task(_referee_watchdog())

    try:
        try:
            res = await worker_task
            return res, None
        except asyncio.CancelledError:
            current_task = asyncio.current_task()
            externally_cancelled = bool(
                current_task is not None and getattr(current_task, "cancelling", lambda: 0)() > 0
            )
            if referee_reset_reason is not None and not externally_cancelled:
                return None, referee_reset_reason
            raise
    finally:
        if watchdog_task is not None:
            if not watchdog_task.done():
                watchdog_task.cancel()
            try:
                await watchdog_task
            except asyncio.CancelledError:
                pass
            except Exception as wd_exc:
                if log is not None:
                    tag = f"[{label}] " if label else ""
                    log(f"{tag}plateau referee watchdog exited with error (ignored): {str(wd_exc)[:200]}")
        if not worker_task.done():
            worker_task.cancel()
            try:
                await worker_task
            except BaseException:
                pass


async def gather_slot_results(
    slot_coros: list[Any],
    *,
    error_factory: Callable[[int, str], dict[str, Any]],
    log: Callable[..., Any],
) -> list[dict[str, Any]]:
    raw_results = await asyncio.gather(*slot_coros, return_exceptions=True)
    slot_results: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_results, start=1):
        if isinstance(item, BaseException):
            err = str(item)[:300]
            log(f"[slot {idx}] slot exited with isolated exception: {err}")
            slot_results.append(error_factory(idx, err))
        else:
            slot_results.append(item)
    return slot_results


async def load_landing_status(
    bridge: Any,
    run_id: str,
    *,
    release_abandoned: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    final_status = await bridge.status()
    if not final_status.get("ok"):
        raise RuntimeError(f"Failed to read final status for {run_id}: {final_status.get('error')}")
    final_status = await cleanup_unfinished_workers(
        bridge,
        final_status,
        release_abandoned=release_abandoned,
    )
    index_data = load_index_json(final_status.get("index_path"))
    return final_status, index_data


async def record_terminal_outcome(
    bridge: Any,
    agent_id: str,
    status: str,
    *,
    log: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Record a terminal worker status with one retry and `not_started` -> `cancelled` fallback."""

    async def _try_record(target: str) -> bool:
        for attempt in range(2):
            try:
                res = await bridge.record(agent_id, target)
                if isinstance(res, dict) and res.get("ok"):
                    return True
                err = res.get("error") if isinstance(res, dict) else res
                if log is not None:
                    log(f"[{agent_id}] warning: record({target}) failed: {err}")
            except Exception as exc:
                if log is not None:
                    log(f"[{agent_id}] warning: record({target}) raised: {str(exc)[:300]}")
            if attempt == 0:
                await asyncio.sleep(0.05)
        return False

    if await _try_record(status):
        return True, status
    if status == "not_started" and await _try_record("cancelled"):
        return True, "cancelled"
    return False, status


def find_stale_workers(
    status_view: dict[str, Any],
    index_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return pre-existing `prepared`/`running` workers, preferring live status over index."""
    live_workers = status_view.get("workers") or []
    index_workers = (index_data.get("workers") or []) if isinstance(index_data, dict) else []
    live_by_id = {
        str(w["agent_id"]): w
        for w in live_workers
        if isinstance(w, dict) and w.get("agent_id")
    }
    stale: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in (live_workers, index_workers):
        for worker in source:
            if not isinstance(worker, dict) or not worker.get("agent_id"):
                continue
            aid = str(worker["agent_id"])
            if aid in seen:
                continue
            effective = live_by_id.get(aid, worker)
            if str(effective.get("status") or "") in {"prepared", "running"}:
                seen.add(aid)
                stale.append(effective)
    return stale


async def finalize_landing(
    bridge: Any,
    *,
    run_id: str,
    final_status: dict[str, Any],
    report_path: Path,
    report_md: str,
    finish_status: str,
    finish_reason: str,
    log: Callable[..., Any],
) -> tuple[bool, str, str, str | None]:
    final_delivery_path = str(report_path)
    finish_ok = True
    finish_error: str | None = None
    if final_status.get("status") == "active":
        atomic_write_text(report_path, report_md)
        finish_res = await bridge.finish(report_path, status=finish_status, reason=finish_reason)
        if finish_res.get("ok"):
            final_delivery_path = str(finish_res.get("file_path") or report_path)
        else:
            finish_ok = False
            finish_error = str(finish_res.get("error") or "finish failed")
            log(f"Warning: finish() returned error: {finish_error}")
    else:
        if not report_path.is_file():
            atomic_write_text(report_path, report_md)
        log(f"Run {run_id} already finalized with status={final_status.get('status')}; skipped finish()")
        finish_status = str(final_status.get("status"))
    return finish_ok, finish_status, final_delivery_path, finish_error


def initial_slot_generations(workers: list[dict[str, Any]]) -> dict[int, int]:
    gen_by_slot: dict[int, int] = {}
    for worker in workers:
        match = SLOT_AGENT_RE.match(str(worker.get("agent_id") or ""))
        if match:
            slot_idx, gen = int(match.group(1)), int(match.group(2))
            if gen > gen_by_slot.get(slot_idx, 0):
                gen_by_slot[slot_idx] = gen
    return gen_by_slot


async def resolve_workflow_context(args: dict[str, Any]) -> tuple[Path, Path, str, str, Path, str]:
    """Validate required workflow Args and return `(kvasir_root, project, run_id, model, state_dir, python_bin)`."""
    if not isinstance(args, dict):
        raise ValueError("Workflow Args must be a JSON object")
    for required_key in ("kvasir_root", "project", "run_id"):
        if not args.get(required_key):
            raise ValueError(f"Missing required workflow Arg: {required_key}")

    kvasir_root = Path(str(args["kvasir_root"])).expanduser().resolve()
    project = Path(str(args["project"])).expanduser().resolve()
    run_id = str(args["run_id"])
    model = str(args.get("model") or "inherit")
    state_dir = Path(
        str(args.get("state_dir") or os.environ.get("DELPHI_HOME") or (project / ".kvasir" / "delphi"))
    ).expanduser().resolve()
    python_bin = await resolve_python_bin(args)
    return kvasir_root, project, run_id, model, state_dir, python_bin


class BaseCliBridge(_base.BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py gestalt-work`."""

    def __init__(
        self,
        *,
        kvasir_root: Path,
        project: Path,
        run_id: str,
        state_dir: Path,
        tmp_dir: Path,
        python_bin: str = sys.executable,
    ) -> None:
        super().__init__(
            kvasir_root=kvasir_root,
            project=project,
            state_dir=state_dir,
            tmp_dir=tmp_dir,
            python_bin=python_bin,
            workflow="gestalt_work",
            cli_subcommand="gestalt-work",
            run_id=run_id,
        )

    async def prepare(self, agent_id: str, *, followup_of: str | None = None) -> dict[str, Any]:
        payload = {"followup_of": followup_of} if followup_of else None
        return await self.call("prepare", agent_id=agent_id, payload=payload)

    async def record(
        self,
        agent_id: str,
        status: str,
        *,
        host_agent_id: str | None = None,
    ) -> dict[str, Any]:
        extra = {"host_agent_id": host_agent_id} if status == "started" and host_agent_id else {}
        return await self.call("record", agent_id=agent_id, status=status, **extra)


async def wait_stagger(
    bridge: BaseCliBridge,
    *,
    slot_idx: int,
    stagger_seconds: int,
    slice_seconds: float,
) -> str | None:
    """Wait staggered startup slices for slots > 1; return early stop_reason if run stops/lands."""
    if slot_idx <= 1 or stagger_seconds <= 0:
        return None
    for _ in range(stagger_seconds * (slot_idx - 1)):
        st_wait = await bridge.status()
        if st_wait.get("ok"):
            if st_wait.get("status") != "active":
                return "run_not_active"
            wait_phase = st_wait.get("phase", "exploring")
            if wait_phase in {"stopping", "landing"}:
                return str(wait_phase)
        await asyncio.sleep(slice_seconds)
    return None


async def cleanup_unfinished_workers(
    bridge: Any,
    final_status: dict[str, Any],
    *,
    release_abandoned: bool = False,
) -> dict[str, Any]:
    """Defense-in-depth terminal cleanup before finish() so no prepared/running workers block landing."""
    if final_status.get("status") != "active":
        return final_status
    cleaned_any = False
    for worker in final_status.get("workers") or []:
        w_status = worker.get("status")
        w_id = worker.get("agent_id")
        if w_id and w_status in {"prepared", "running"}:
            recorded_ok, recorded_st = await record_terminal_outcome(
                bridge, str(w_id), "failed" if w_status == "running" else "not_started"
            )
            if release_abandoned and (w_status == "running" or (recorded_ok and recorded_st == "cancelled")):
                await bridge.release_abandoned(w_id)
            cleaned_any = True
    if cleaned_any:
        refreshed = await bridge.status()
        if refreshed.get("ok"):
            return refreshed
    return final_status
