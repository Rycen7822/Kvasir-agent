"""Stdlib-only shared plumbing for Gestalt-Work AGY workflow supervisors (`hard` & `relay_climb`).

Loads generic stdlib primitives from `delphi/_workflow_base.py` via
`importlib.util.spec_from_file_location` and re-exports them alongside
Gestalt-Work-specific helpers so `hard_workflow.py` and `relay_workflow.py`
work inside AGY's isolated `run_workflow` runtime with zero duplication.
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import re
import sys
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
            await bridge.record(w_id, "failed" if w_status == "running" else "not_started")
            if release_abandoned and w_status == "running":
                await bridge.release_abandoned(w_id)
            cleaned_any = True
    if cleaned_any:
        refreshed = await bridge.status()
        if refreshed.get("ok"):
            return refreshed
    return final_status
