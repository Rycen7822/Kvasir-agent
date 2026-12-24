"""Stdlib-only AGY run_workflow automation for Gestalt-Work async_collaboration mode.

Prepares 2/4 workers, fans them out via `parallel()`, records observed lifecycle
outcomes, recovers missing deliverable files from final replies, releases any
abandoned claims, collects receipts, and returns a structured handoff to the
Main Agent for final code integration and `finish`.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Callable


def _load_common() -> Any:
    key = "_gestalt_work_workflow_common"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().with_name("_workflow_common.py")
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load _workflow_common.py from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    return mod


_common = _load_common()

ASYNC_WORKER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["completed", "partial", "blocked"]},
        "file_path": {"type": "string"},
        "summary": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["status", "file_path", "summary"],
}


class AsyncCliBridge(_common.BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py gestalt-work`."""

    async def prepare_worker(self, agent_id: str, *, task: str | None = None) -> dict[str, Any]:
        payload = {"task": task} if task else None
        return await self.call("prepare", agent_id=agent_id, payload=payload)

    async def release_abandoned(self, owner_agent_id: str) -> dict[str, Any]:
        return await self.call(
            "update",
            payload={
                "op": "release_abandoned",
                "agent_id": "parent",
                "owner_agent_id": owner_agent_id,
            },
        )

    async def collect(self, receipt_paths: list[str]) -> dict[str, Any]:
        return await self.call("collect", receipt_paths=receipt_paths)


def _worker_task_override(args: dict[str, Any], agent_id: str, index: int) -> str | None:
    raw = args.get("worker_tasks")
    if isinstance(raw, dict):
        val = raw.get(agent_id)
        return val.strip() if isinstance(val, str) and val.strip() else None
    if isinstance(raw, list) and 0 <= index < len(raw):
        val = raw[index]
        return val.strip() if isinstance(val, str) and val.strip() else None
    return None


def _build_worker_prompt(prep: dict[str, Any]) -> str:
    return (
        f"{prep['instructions']}\n"
        "## Workflow Finish Contract\n"
        f"- Write your complete contribution Markdown to `{prep['file_path']}` before finishing.\n"
        "- Never overwrite shared project source directly; keep edits in your private workspace.\n"
        "- Finish by returning JSON with `status` (`completed`|`partial`|`blocked`), `file_path`, "
        "`summary`, and (if writing `file_path` failed) the complete contribution in `body`.\n"
    )


def _fallback_body(result: Any, agent_id: str) -> str:
    if isinstance(result, dict):
        body = result.get("body")
        if isinstance(body, str) and body.strip():
            return body.rstrip() + "\n"
        summary = result.get("summary")
        if isinstance(summary, str) and summary.strip():
            return f"# {agent_id} Contribution (Recovered from Final Reply)\n\n{summary.strip()}\n"
        return f"# {agent_id} Contribution (Recovered)\n\n```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```\n"
    text = str(result or "").strip()
    if text:
        return text + "\n"
    return f"# {agent_id} Contribution (Recovered)\n\nWorker finished without a written file or text body.\n"


def _has_nonempty_file(path_str: str | None) -> bool:
    if not path_str:
        return False
    path = Path(path_str)
    if not path.is_file():
        return False
    try:
        return bool(path.read_text(encoding="utf-8", errors="replace").strip())
    except OSError:
        return False


async def run_async_workflow(
    args: dict[str, Any],
    *,
    agent: Callable[..., Any],
    parallel: Callable[..., Any] | None = None,
    phase: Callable[[str], Any],
    log: Callable[..., Any],
    conversation_id: str = "wf",
    step_index: int = 0,
) -> dict[str, Any]:
    kvasir_root, project, run_id, model, state_dir, python_bin = await _common.resolve_workflow_context(args)

    with tempfile.TemporaryDirectory(prefix=f"gestalt_async_{run_id}_") as tmp_str:
        bridge = AsyncCliBridge(
            kvasir_root=kvasir_root,
            project=project,
            run_id=run_id,
            state_dir=state_dir,
            tmp_dir=Path(tmp_str),
            python_bin=python_bin,
        )

        phase("Prepare")
        initial = await bridge.status()
        if not initial.get("ok"):
            raise RuntimeError(f"Unable to read Gestalt-Work status for {run_id}: {initial.get('error')}")
        if initial.get("mode", "async_collaboration") != "async_collaboration":
            raise ValueError(f"async_workflow requires mode='async_collaboration', got {initial.get('mode')!r}")
        if initial.get("status") != "active":
            raise RuntimeError(f"Run {run_id} is not active (status={initial.get('status')!r})")

        worker_count = int(initial.get("worker_count") or 2)
        existing_by_id = {
            str(w.get("agent_id")): w for w in (initial.get("workers") or []) if isinstance(w, dict) and w.get("agent_id")
        }

        prepared: list[dict[str, Any]] = []
        prior_records: list[dict[str, Any]] = []
        for idx in range(worker_count):
            agent_id = f"worker-{idx + 1}"
            existing = existing_by_id.get(agent_id)
            if existing and existing.get("status") in {"ended", "failed", "cancelled", "not_started"}:
                prior_records.append(
                    {
                        "agent_id": agent_id,
                        "status": str(existing["status"]),
                        "file_path": str(existing.get("file_path") or ""),
                        "receipt_path": str(existing.get("receipt_path") or ""),
                        "workspace": str(existing.get("workspace") or ""),
                        "fallback_written": False,
                        "summary": "Previously terminated before workflow run.",
                    }
                )
                continue
            task_override = _worker_task_override(args, agent_id, idx)
            prep = await bridge.prepare_worker(agent_id, task=task_override)
            if not prep.get("ok"):
                raise RuntimeError(f"prepare({agent_id}) failed: {prep.get('error')}")
            prepared.append(prep)

        log(f"Prepared {len(prepared)} async_collaboration worker(s) for {run_id} (skipped {len(prior_records)} terminal)")

        async def _run_worker(prep: dict[str, Any]) -> dict[str, Any]:
            agent_id = str(prep["agent_id"])
            file_path = str(prep["file_path"])
            receipt_path = str(prep["receipt_path"])
            workspace = str(prep.get("workspace") or "")
            host_agent_id = f"wf:{conversation_id}:{step_index}:{agent_id}"[:1024]

            rec = await bridge.record(agent_id, "started", host_agent_id=host_agent_id)
            if not rec.get("ok"):
                await bridge.record(agent_id, "not_started")
                return {
                    "agent_id": agent_id,
                    "status": "not_started",
                    "file_path": file_path,
                    "receipt_path": receipt_path,
                    "workspace": workspace,
                    "fallback_written": False,
                    "summary": "",
                    "error": str(rec.get("error") or "record(started) failed")[:300],
                }

            fallback_written = False
            try:
                handle = agent(
                    prompt=_build_worker_prompt(prep),
                    schema=ASYNC_WORKER_SCHEMA,
                    role=f"Gestalt {agent_id}",
                    type_name="self",
                    workspace="inherit",
                    model=model,
                )
                worker_out = await _common.await_agent_handle(handle)
                if not _has_nonempty_file(file_path):
                    _common.atomic_write_text(Path(file_path), _fallback_body(worker_out, agent_id))
                    fallback_written = True
                    log(f"[{agent_id}] wrote write-failure fallback deliverable to {file_path}")
                await bridge.record(agent_id, "ended")
                await bridge.release_abandoned(agent_id)
                summary_text = (
                    str(worker_out.get("summary") or "").strip()
                    if isinstance(worker_out, dict)
                    else str(worker_out or "").strip()[:300]
                )
                return {
                    "agent_id": agent_id,
                    "status": "ended",
                    "worker_status": str(worker_out.get("status") or "completed") if isinstance(worker_out, dict) else "completed",
                    "file_path": file_path,
                    "receipt_path": receipt_path,
                    "workspace": workspace,
                    "fallback_written": fallback_written,
                    "summary": summary_text,
                }
            except Exception as exc:
                await bridge.record(agent_id, "failed")
                await bridge.release_abandoned(agent_id)
                log(f"[{agent_id}] failed: {exc}")
                return {
                    "agent_id": agent_id,
                    "status": "failed",
                    "file_path": file_path,
                    "receipt_path": receipt_path,
                    "workspace": workspace,
                    "fallback_written": fallback_written,
                    "summary": "",
                    "error": str(exc)[:300],
                }

        phase("Collaborate")
        ran_records: list[dict[str, Any]] = []
        if prepared:
            if parallel is not None:
                ran_records = list(await parallel(prepared, _run_worker))
            else:
                ran_records = list(await asyncio.gather(*(_run_worker(item) for item in prepared)))

        worker_records = prior_records + ran_records

        phase("Collect")
        refreshed = await bridge.status()
        refreshed = await _common.cleanup_unfinished_workers(bridge, refreshed, release_abandoned=True)

        receipt_paths = [
            rec["receipt_path"]
            for rec in worker_records
            if rec["status"] in {"ended", "failed", "cancelled"}
            and rec.get("receipt_path")
            and _has_nonempty_file(rec.get("file_path"))
        ]
        if receipt_paths:
            collection = await bridge.collect(receipt_paths)
        else:
            collection = {"ok": True, "success": True, "deliveries": []}

        post_status = await bridge.status()
        if not post_status.get("ok"):
            post_status = refreshed

        deliveries_by_agent = {
            str(item.get("agent_id")): item
            for item in (collection.get("deliveries") or [])
            if isinstance(item, dict) and item.get("agent_id")
        }
        deliverables = []
        for rec in worker_records:
            delivery = deliveries_by_agent.get(rec["agent_id"])
            if delivery and delivery.get("success"):
                deliverables.append(
                    {
                        "agent_id": rec["agent_id"],
                        "publication_id": delivery.get("publication_id"),
                        "file_path": rec["file_path"],
                        "receipt_path": rec["receipt_path"],
                        "workspace": rec["workspace"],
                        "fallback_written": rec["fallback_written"],
                        "summary": rec["summary"],
                    }
                )

        tasks = [t for t in (post_status.get("tasks") or []) if isinstance(t, dict)]
        completed_tasks = [
            {"task_id": t.get("task_id"), "title": t.get("title"), "owner": t.get("owner")}
            for t in tasks
            if t.get("state") == "completed"
        ]
        open_tasks = [
            {"task_id": t.get("task_id"), "title": t.get("title"), "state": t.get("state"), "owner": t.get("owner")}
            for t in tasks
            if t.get("state") != "completed"
        ]

        handoff: dict[str, Any] = {
            "ok": bool(collection.get("ok", True))
            and bool(collection.get("success", True))
            and all(rec["status"] == "ended" for rec in worker_records),
            "mode": "async_collaboration",
            "run_id": run_id,
            "project": str(project),
            "goal": str(post_status.get("goal") or initial.get("goal") or ""),
            "workers": worker_records,
            "collection": {
                "ok": bool(collection.get("ok", True)),
                "success": bool(collection.get("success", True)),
                "deliveries": collection.get("deliveries") or [],
            },
            "deliverables": deliverables,
            "completed_tasks": completed_tasks,
            "open_tasks": open_tasks,
            "publication_count": len(post_status.get("publications") or []),
            "next_step": (
                "Review collected deliverables, integrate approved edits into the shared project workspace, "
                "and call ka_delphi(workflow='gestalt_work', action='finish', ...) with your final report."
            ),
        }
        log(
            f"Collected {len(deliverables)}/{len(worker_records)} deliverable(s) for {run_id}; "
            f"tasks completed={len(completed_tasks)}, open={len(open_tasks)}. Ready for Main Agent integration & finish."
        )
        print(json.dumps(handoff, ensure_ascii=False))
        return handoff
