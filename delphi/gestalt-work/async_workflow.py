"""Stdlib-only AGY run_workflow automation for Gestalt-Work async_collaboration mode.

Prepares 2/4 workers, fans them out via `parallel()`, records observed lifecycle
outcomes, recovers missing deliverable files from final replies, releases any
abandoned claims, collects receipts, and returns a structured handoff to the
Main Agent for final code integration and `finish`.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from typing import Any


def _load_common() -> Any:
    key = "_gestalt_work_workflow_common"
    if (cached := sys.modules.get(key)) is not None:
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
_base = _common._base
_POLICY_PATH = Path(__file__).resolve().with_name("policy.md")

ASYNC_WORKER_SCHEMA = _base.schema_obj(
    {"status": _base.schema_enum(("completed", "partial", "blocked")), "file_path": _base.SCHEMA_STR, "summary": _base.SCHEMA_STR, "body": _base.SCHEMA_STR},
    ("status", "file_path", "summary"),
)


class AsyncCliBridge(_common.BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py gestalt-work`."""

    async def prepare_worker(self, agent_id: str, *, task: str | None = None) -> dict[str, Any]:
        return await self.call("prepare", agent_id=agent_id, payload={"task": task} if task else None)

    async def release_abandoned(self, owner_agent_id: str) -> dict[str, Any]:
        return await self.call("update", payload={"op": "release_abandoned", "agent_id": "parent", "owner_agent_id": owner_agent_id})

    async def collect(self, receipt_paths: list[str]) -> dict[str, Any]:
        return await self.call("collect", receipt_paths=receipt_paths)


def _worker_task_override(args: dict[str, Any], agent_id: str, index: int) -> str | None:
    raw = args.get("worker_tasks")
    val = raw.get(agent_id) if isinstance(raw, dict) else (raw[index] if isinstance(raw, list) and 0 <= index < len(raw) else None)
    return val.strip() if isinstance(val, str) and val.strip() else None


def _reconcile_prepared_instructions(
    existing: dict[str, Any],
    *,
    goal: str,
    project: Path,
    run_id: str,
    task_override: str | None,
) -> str:
    raw_anchor = str(existing.get("receipt_path") or existing.get("file_path") or "").strip()
    worker_dir = Path(raw_anchor).parent if raw_anchor else None
    instructions_path = (worker_dir / "instructions.md") if worker_dir is not None else None
    if instructions_path is not None and instructions_path.is_file():
        try:
            persisted = instructions_path.read_text(encoding="utf-8")
        except OSError:
            persisted = ""
        if persisted.strip():
            body = persisted.rstrip() + "\n"
            if task_override:
                marker = f"Current focused contribution: {task_override}"
                if marker not in body:
                    body += f"\n{marker}\n"
            return body
    policy = _POLICY_PATH.read_text(encoding="utf-8") if _POLICY_PATH.is_file() else ""
    call_json = (worker_dir / "call.json") if worker_dir is not None else None
    cli_hint = f"\nFallback CLI call JSON: {call_json}\n" if (call_json is not None and call_json.is_file()) else ""
    task_line = f"\nCurrent focused contribution: {task_override}\n" if task_override else ""
    return (
        f"# Gestalt-Work: {existing['agent_id']}\n\nOriginal task:\n{goal}\n\n"
        f"{policy}\n"
        f"Run ID: {run_id}\n"
        f"Shared source project: {project}\n"
        f"Private workspace: {existing.get('workspace', '')}\n"
        f"Scratch notes: {existing.get('scratch', '')}\n"
        f"Complete contribution: {existing.get('file_path', '')}\n"
        f"{cli_hint}{task_line}"
    )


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
    data = _base.as_dict(result)
    if isinstance(data.get("body"), str) and data["body"].strip():
        return data["body"].rstrip() + "\n"
    if isinstance(data.get("summary"), str) and data["summary"].strip():
        return f"# {agent_id} Contribution (Recovered from Final Reply)\n\n{data['summary'].strip()}\n"
    if isinstance(result, dict):
        return f"# {agent_id} Contribution (Recovered)\n\n```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```\n"
    text = str(result or "").strip()
    return f"{text}\n" if text else f"# {agent_id} Contribution (Recovered)\n\nWorker finished without a written file or text body.\n"


def _worker_record(agent_id: str, status: str, src: dict[str, Any], *, fallback_written: bool = False, summary: str = "", **extra: Any) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "status": status,
        "file_path": str(src.get("file_path") or ""),
        "receipt_path": str(src.get("receipt_path") or ""),
        "workspace": str(src.get("workspace") or ""),
        "fallback_written": fallback_written,
        "summary": summary,
        **extra,
    }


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
            kvasir_root=kvasir_root, project=project, run_id=run_id, state_dir=state_dir, tmp_dir=Path(tmp_str), python_bin=python_bin
        )

        phase("Prepare")
        initial = await bridge.status()
        if not initial.get("ok"):
            raise RuntimeError(f"Unable to read Gestalt-Work status for {run_id}: {initial.get('error')}")
        if initial.get("mode", "async_collaboration") != "async_collaboration":
            raise ValueError(f"async_workflow requires mode='async_collaboration', got {initial.get('mode')!r}")
        if initial.get("status") != "active":
            raise RuntimeError(f"Run {run_id} is not active (status={initial.get('status')!r})")

        init_index = _common.load_index_json(initial.get("index_path"))
        init_run_meta = init_index.get("run") if isinstance(init_index.get("run"), dict) else {}
        init_goal = str(init_run_meta.get("goal") or initial.get("goal") or "")
        init_workers = init_index.get("workers") if isinstance(init_index.get("workers"), list) else (initial.get("workers") or [])
        existing_by_id = {str(w["agent_id"]): w for w in init_workers if isinstance(w, dict) and w.get("agent_id")}
        prepared: list[dict[str, Any]] = []
        prior_records: list[dict[str, Any]] = []
        for idx in range(int(initial.get("worker_count") or 2)):
            agent_id = f"worker-{idx + 1}"
            existing = existing_by_id.get(agent_id)
            task_override = _worker_task_override(args, agent_id, idx)
            if existing:
                w_status = str(existing.get("status") or "")
                if w_status in {"ended", "failed", "cancelled", "not_started"}:
                    prior_records.append(_worker_record(agent_id, w_status, existing, summary="Previously terminated before workflow run."))
                    continue
                if w_status == "prepared":
                    prepared.append(
                        {
                            **existing,
                            "instructions": _reconcile_prepared_instructions(
                                existing,
                                goal=init_goal,
                                project=project,
                                run_id=run_id,
                                task_override=task_override,
                            ),
                        }
                    )
                    continue
                if w_status == "running":
                    if _base.has_nonempty_file(existing.get("file_path")):
                        await _common.record_terminal_outcome(bridge, agent_id, "ended", log=log)
                        await bridge.release_abandoned(agent_id)
                        prior_records.append(
                            _worker_record(agent_id, "ended", existing, summary="Recovered deliverable from previously running worker.")
                        )
                    else:
                        await _common.record_terminal_outcome(bridge, agent_id, "failed", log=log)
                        await bridge.release_abandoned(agent_id)
                        prior_records.append(
                            _worker_record(agent_id, "failed", existing, summary="Reconciled abandoned running worker from prior interrupted run.")
                        )
                    continue
            prep = await bridge.prepare_worker(agent_id, task=task_override)
            if not prep.get("ok"):
                raise RuntimeError(f"prepare({agent_id}) failed: {prep.get('error')}")
            prepared.append(prep)

        log(f"Prepared {len(prepared)} async_collaboration worker(s) for {run_id} (reused/skipped {len(prior_records)} prior)")

        async def _run_worker(prep: dict[str, Any]) -> dict[str, Any]:
            agent_id, file_path = str(prep["agent_id"]), str(prep["file_path"])
            started = False
            terminal_status: str | None = None
            fallback_written = False
            try:
                rec = await bridge.record(agent_id, "started", host_agent_id=f"wf:{conversation_id}:{step_index}:{agent_id}"[:1024])
                if not rec.get("ok"):
                    terminal_status = "not_started"
                    return _worker_record(agent_id, "not_started", prep, error=str(rec.get("error") or "record(started) failed")[:300])
                started = True
                worker_out = await _base.await_agent_handle(
                    agent(prompt=_build_worker_prompt(prep), schema=ASYNC_WORKER_SCHEMA, role=f"Gestalt {agent_id}", type_name="self", workspace="inherit", model=model)
                )
                parsed_out = _base.as_dict(worker_out)
                if _base.ensure_delivery_file(file_path, parsed_out, fallback_text=_fallback_body(parsed_out, agent_id)):
                    fallback_written = True
                    log(f"[{agent_id}] wrote write-failure fallback deliverable to {file_path}")
                terminal_status = "ended"
                return _worker_record(
                    agent_id,
                    "ended",
                    prep,
                    fallback_written=fallback_written,
                    summary=str(parsed_out.get("summary") or "").strip()[:300],
                    worker_status=str(parsed_out.get("status") or "completed"),
                )
            except asyncio.CancelledError:
                terminal_status = "cancelled" if started else "not_started"
                raise
            except Exception as exc:
                terminal_status = "failed" if started else "not_started"
                log(f"[{agent_id}] failed: {exc}")
                return _worker_record(agent_id, terminal_status, prep, fallback_written=fallback_written, error=str(exc)[:300])
            finally:
                final_st = terminal_status or ("failed" if started else "not_started")
                try:
                    recorded_ok, recorded_st = await _common.record_terminal_outcome(
                        bridge, agent_id, final_st, log=log
                    )
                    if started or (recorded_ok and recorded_st == "cancelled"):
                        await bridge.release_abandoned(agent_id)
                except Exception as cleanup_exc:
                    log(f"[{agent_id}] cleanup warning: {cleanup_exc}")

        phase("Collaborate")
        if parallel is not None:
            try:
                worker_records = prior_records + await _base.run_parallel(parallel, prepared, _run_worker)
            except asyncio.CancelledError:
                try:
                    st_cancel = await bridge.status()
                    if st_cancel.get("ok"):
                        by_id = {
                            str(w["agent_id"]): w
                            for w in (st_cancel.get("workers") or [])
                            if isinstance(w, dict) and w.get("agent_id")
                        }
                        for prep_item in prepared:
                            aid = str(prep_item["agent_id"])
                            w_st = str((by_id.get(aid) or {}).get("status") or "")
                            if w_st in {"running", "prepared"}:
                                recorded_ok, recorded_st = await _common.record_terminal_outcome(
                                    bridge,
                                    aid,
                                    "cancelled" if w_st == "running" else "not_started",
                                    log=log,
                                )
                                if w_st == "running" or (recorded_ok and recorded_st == "cancelled"):
                                    await bridge.release_abandoned(aid)
                            elif w_st in {"cancelled", "failed", "ended"}:
                                await bridge.release_abandoned(aid)
                except Exception as cancel_exc:
                    log(f"Cancellation cleanup warning: {cancel_exc}")
                raise
        else:
            worker_tasks = [asyncio.create_task(_run_worker(p)) for p in prepared]
            try:
                worker_records = prior_records + list(await asyncio.gather(*worker_tasks))
            except BaseException:
                for task in worker_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*worker_tasks, return_exceptions=True)
                raise

        phase("Collect")
        refreshed = await _common.cleanup_unfinished_workers(bridge, await bridge.status(), release_abandoned=True)
        receipt_paths = [
            rec["receipt_path"]
            for rec in worker_records
            if rec["status"] in {"ended", "failed", "cancelled"} and rec.get("receipt_path") and _base.has_nonempty_file(rec.get("file_path"))
        ]
        collection = await bridge.collect(receipt_paths) if receipt_paths else {"ok": True, "success": True, "deliveries": []}
        post_status = st if (st := await bridge.status()).get("ok") else refreshed

        deliveries_by_agent = {str(d["agent_id"]): d for d in (collection.get("deliveries") or []) if isinstance(d, dict) and d.get("agent_id")}
        deliverables = [
            {
                "agent_id": rec["agent_id"],
                "publication_id": d.get("publication_id"),
                "file_path": rec["file_path"],
                "receipt_path": rec["receipt_path"],
                "workspace": rec["workspace"],
                "fallback_written": rec["fallback_written"],
                "summary": rec["summary"],
            }
            for rec in worker_records
            if (d := deliveries_by_agent.get(rec["agent_id"])) and d.get("success")
        ]

        index_data = _common.load_index_json(post_status.get("index_path") or initial.get("index_path"))
        raw_tasks = index_data.get("tasks") if isinstance(index_data.get("tasks"), list) else (post_status.get("tasks") or [])
        tasks = [t for t in raw_tasks if isinstance(t, dict)]
        completed_tasks = [{k: t.get(k) for k in ("task_id", "title", "owner")} for t in tasks if t.get("state") == "done"]
        open_tasks = [{k: t.get(k) for k in ("task_id", "title", "state", "owner")} for t in tasks if t.get("state") != "done"]
        run_meta = index_data.get("run") if isinstance(index_data.get("run"), dict) else {}
        goal_text = str(run_meta.get("goal") or init_goal or post_status.get("goal") or "")
        publications = index_data.get("publications") if isinstance(index_data.get("publications"), list) else (post_status.get("publications") or [])

        handoff: dict[str, Any] = {
            "ok": bool(collection.get("ok", True)) and bool(collection.get("success", True)) and all(r["status"] == "ended" for r in worker_records),
            "mode": "async_collaboration",
            "run_id": run_id,
            "project": str(project),
            "goal": goal_text,
            "workers": worker_records,
            "collection": {
                "ok": bool(collection.get("ok", True)),
                "success": bool(collection.get("success", True)),
                "deliveries": collection.get("deliveries") or [],
            },
            "deliverables": deliverables,
            "completed_tasks": completed_tasks,
            "open_tasks": open_tasks,
            "publication_count": len(publications),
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
