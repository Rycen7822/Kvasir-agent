#!/usr/bin/env python3
"""Fast, fail-safe Antigravity lifecycle hook guard for Kvasir-agent (stdlib-only)."""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import sys
from typing import Any

BIN_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = BIN_DIR.parent
TERMINAL_RUN_STATUSES = {"completed", "failed", "timed_out", "cancelled", "interrupted", "imported"}
MAX_DOCLING_DEPTH = 3
MAX_DOCLING_DIRS = 200
MAX_STOP_GUARD_ENTRIES = 100
MAX_STOP_REMINDERS = 5


def _resolve_source_root() -> Path | None:
    env_root = os.environ.get("KVASIR_SOURCE_ROOT", "").strip()
    if env_root:
        try:
            return Path(env_root).expanduser().resolve()
        except OSError:
            return None
    if len(BIN_DIR.parents) >= 3:
        candidate = BIN_DIR.parents[2]
        if (candidate / "kvasir_agent").is_dir():
            return candidate
    sibling_cfg = PLUGIN_DIR / "mcp_config.json"
    if sibling_cfg.is_file():
        try:
            cfg = json.loads(sibling_cfg.read_text(encoding="utf-8"))
            cfg_root = cfg.get("mcpServers", {}).get("core", {}).get("env", {}).get("KVASIR_SOURCE_ROOT", "")
            if isinstance(cfg_root, str) and cfg_root.strip():
                return Path(cfg_root).expanduser().resolve()
        except (OSError, ValueError, AttributeError):
            pass
    return None


def _candidate_roots(payload: dict[str, Any]) -> list[Path]:
    raw_paths: list[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        raw_paths.append(cwd.strip())
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for item in workspaces:
            if isinstance(item, str) and item.strip():
                raw_paths.append(item.strip())
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw in raw_paths:
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            continue
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            roots.append(resolved)
    return roots


def _find_docling_paper_md(roots: list[Path], stem: str) -> Path | None:
    if not stem:
        return None
    target_lower = stem.lower()
    fallback: Path | None = None
    for root in roots:
        docling_root = root / ".work" / "docling"
        if not docling_root.is_dir():
            continue
        queue: deque[tuple[Path, int]] = deque([(docling_root, 0)])
        visited = 0
        while queue and visited < MAX_DOCLING_DIRS:
            current, depth = queue.popleft()
            visited += 1
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                entry_path = Path(entry.path)
                if entry.name == stem or entry.name.lower() == target_lower:
                    candidate = entry_path / "paper.md"
                    if candidate.is_file():
                        if entry.name == stem:
                            return candidate
                        if fallback is None:
                            fallback = candidate
                if depth + 1 < MAX_DOCLING_DEPTH:
                    queue.append((entry_path, depth + 1))
    return fallback


def handle_pre_read_file(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    if not isinstance(args, dict):
        return {}
    raw_path = args.get("Path") if isinstance(args.get("Path"), str) else args.get("path")
    if not isinstance(raw_path, str):
        return {}
    trimmed = raw_path.strip()
    if not trimmed.lower().endswith(".pdf"):
        return {}
    stem = Path(trimmed).stem
    existing = _find_docling_paper_md(_candidate_roots(payload), stem)
    if existing is not None:
        return {
            "decision": "deny",
            "reason": (
                f"Blocked direct read_file on raw PDF ({trimmed}). "
                f"Parsed Docling Markdown already exists at: {existing} — "
                "read that paper.md (and sibling tables/*.md, figures/*.png) instead."
            ),
        }
    source_root = _resolve_source_root()
    script_hint = (
        str(source_root / "skills" / "docling" / "scripts" / "read_paper.py")
        if source_root is not None and (source_root / "skills" / "docling" / "scripts" / "read_paper.py").is_file()
        else "<docling_skill>/scripts/read_paper.py"
    )
    return {
        "decision": "deny",
        "reason": (
            f"Blocked direct read_file on raw PDF ({trimmed}) to protect context compaction. "
            f"Parse it first via Docling (`uv run --project \"$DOCLING_ENV\" python {script_hint} "
            f"{trimmed} --out .work/docling/{stem} --pages 1-4`), then read `.work/docling/{stem}/paper.md`."
        ),
    }


def _is_forbidden_project_dir(project_dir: Path) -> bool:
    plugin_roots: list[Path] = []
    env_plugin = os.environ.get("PLUGIN_ROOT", "").strip()
    if env_plugin:
        try:
            plugin_roots.append(Path(env_plugin).expanduser().resolve())
        except OSError:
            pass
    plugin_roots.append(PLUGIN_DIR)
    for root in plugin_roots:
        if project_dir.is_relative_to(root):
            return True
    source_root = _resolve_source_root()
    if source_root is not None and project_dir.is_relative_to(source_root):
        import tempfile

        try:
            tmp_root = Path(tempfile.gettempdir()).resolve()
            if project_dir.is_relative_to(tmp_root):
                return False
        except OSError:
            pass
        if project_dir == source_root:
            return True
        rel_parts = project_dir.relative_to(source_root).parts
        if any(part in {".work", "tmp", "temp"} for part in rel_parts):
            return False
        return True
    return False


def _load_active_cycles(project_dir: Path, phases: set[str]) -> list[tuple[float, dict[str, Any]]]:
    cycles_dir = project_dir / "Kvasir-agent" / "research" / "cycles"
    if not cycles_dir.is_dir():
        return []
    found: list[tuple[float, dict[str, Any]]] = []
    try:
        children = list(os.scandir(cycles_dir))
    except OSError:
        return []
    for entry in children:
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            state_path = Path(entry.path) / "state.json"
            if not state_path.is_file():
                continue
            mtime = state_path.stat().st_mtime
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(state, dict)
            and isinstance(state.get("id"), str)
            and state.get("status") == "active"
            and state.get("phase") in phases
        ):
            found.append((mtime, state))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _check_active_cycle_run_tracker(project_dir: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    active = _load_active_cycles(project_dir, {"deciding", "executing"})
    if not active:
        return {}
    idem_key = arguments.get("idempotency_key")
    target_state: dict[str, Any] | None = None
    if isinstance(idem_key, str):
        for _, state in active:
            if idem_key.startswith(f"{state['id']}-"):
                target_state = state
                break
    if target_state is None:
        target_state = active[0][1]

    cycle_id = str(target_state["id"])
    round_num = int(target_state.get("round", 0) or 0)
    prefix = f"{cycle_id}-"
    if not isinstance(idem_key, str) or not idem_key.startswith(prefix):
        return {
            "decision": "deny",
            "reason": (
                f"Active research cycle {cycle_id} requires `idempotency_key` to start with "
                f"'{prefix}' (e.g. '{cycle_id}-r{round_num:04d}-exp1')."
            ),
        }

    owned_keys: set[str] = set()
    key_to_run_id: dict[str, str] = {}
    state_run_ids: set[str] = set()
    for req in target_state.get("requests") or []:
        if not isinstance(req, dict):
            continue
        key = req.get("key")
        rid = req.get("runId")
        if isinstance(key, str) and key:
            owned_keys.add(key)
            if isinstance(rid, str) and rid:
                key_to_run_id[key] = rid
        if isinstance(rid, str) and rid:
            state_run_ids.add(rid)

    active_runs: list[tuple[str, str, str | None]] = []
    runs_dir = project_dir / "Kvasir-agent" / "runs"
    if runs_dir.is_dir():
        try:
            run_entries = list(os.scandir(runs_dir))
        except OSError:
            run_entries = []
        for entry in run_entries:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                run_file = Path(entry.path) / "run.json"
                if not run_file.is_file():
                    continue
                rec = json.loads(run_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict):
                continue
            rec_key = rec.get("idempotency_key")
            rec_id = rec.get("run_id") or entry.name
            is_owned = (isinstance(rec_key, str) and rec_key.startswith(prefix)) or (
                isinstance(rec_id, str) and rec_id in state_run_ids
            )
            if not is_owned:
                continue
            if isinstance(rec_key, str) and rec_key:
                owned_keys.add(rec_key)
                if isinstance(rec_id, str) and rec_id:
                    key_to_run_id.setdefault(rec_key, rec_id)
            status = str(rec.get("status") or "")
            if status and status not in TERMINAL_RUN_STATUSES:
                active_runs.append((str(rec_id), status, rec_key if isinstance(rec_key, str) else None))

    existing_run_id = key_to_run_id.get(idem_key)
    for run_id, status, rec_key in active_runs:
        if rec_key == idem_key or (existing_run_id is not None and run_id == existing_run_id):
            continue
        return {
            "decision": "deny",
            "reason": (
                f"Active research cycle {cycle_id} already has an in-flight owned experiment "
                f"({run_id}, status={status}); observe or stop it before launching another run."
            ),
        }

    is_existing_key = idem_key in owned_keys
    used_launches = max(int(target_state.get("launches", 0) or 0), len(owned_keys))
    max_launches = int(target_state.get("maxLaunches", 0) or 0)
    if not is_existing_key and max_launches > 0 and used_launches >= max_launches:
        return {
            "decision": "deny",
            "reason": (
                f"Active research cycle {cycle_id} launch budget exhausted "
                f"({used_launches}/{max_launches}); record/finish the cycle or reuse an existing idempotency_key."
            ),
        }
    return {}


def handle_pre_mcp_tool(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    if not isinstance(args, dict):
        return {}
    if args.get("ServerName") != "kvasir-agent_core":
        return {}
    arguments = args.get("Arguments")
    if not isinstance(arguments, dict):
        return {}
    project_raw = arguments.get("project")
    if not isinstance(project_raw, str) or not project_raw.strip():
        return {
            "decision": "deny",
            "reason": "kvasir-agent_core requires `project` to be an existing absolute directory path.",
        }
    project_path = Path(project_raw)
    if not project_path.is_absolute() or not project_path.is_dir():
        return {
            "decision": "deny",
            "reason": f"kvasir-agent_core requires `project` to be an existing absolute directory (got: {project_raw}).",
        }
    try:
        project_dir = project_path.resolve()
    except OSError:
        return {
            "decision": "deny",
            "reason": f"kvasir-agent_core could not resolve `project` directory: {project_raw}.",
        }
    if _is_forbidden_project_dir(project_dir):
        return {
            "decision": "deny",
            "reason": (
                f"Blocked kvasir-agent_core call: `project` ({project_dir}) points inside the Kvasir "
                "plugin/source installation directory. Pass the target research project directory instead."
            ),
        }
    if args.get("ToolName") == "ka_experiment" and arguments.get("action") == "run":
        return _check_active_cycle_run_tracker(project_dir, arguments)
    return {}


def _scan_uncollected_delphi(project_dir: Path) -> list[tuple[str, str]]:
    db_path = project_dir / ".kvasir" / "delphi" / "mcp" / "coordination.sqlite3"
    if not db_path.is_file():
        return []
    import sqlite3

    results: list[tuple[str, str]] = []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        finished_scopes: set[tuple[str, str]] = set()
        try:
            for wf, sc, raw in conn.execute(
                "select workflow, scope, data_json from handoff_events where kind='workflow_change'"
            ):
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("action") == "finish":
                    finished_scopes.add((str(wf), str(sc)))
        except sqlite3.Error:
            pass
        for wf, sc, delivery_id, raw in conn.execute(
            "select workflow, scope, delivery_id, data_json from deliveries"
        ):
            if (str(wf), str(sc)) in finished_scopes:
                continue
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(item, dict) or item.get("collected"):
                continue
            if item.get("native_status") not in {"ended", "prepared"}:
                continue
            file_path = item.get("file_path")
            if not isinstance(file_path, str) or not file_path:
                continue
            if not Path(file_path).is_file():
                continue
            sig = f"delphi:{wf}:{sc}:{delivery_id}"
            msg = (
                f"Uncollected Delphi deliverable `{wf}/{sc}/{delivery_id}` exists on disk "
                f"(`{file_path}`); call `ka_delphi(action='collect')` before stopping."
            )
            results.append((sig, msg))
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            conn.close()
    return results


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    from uuid import uuid4

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        tmp.unlink(missing_ok=True)


def _read_guard_state(guard_path: Path) -> dict[str, str]:
    if not guard_path.is_file():
        return {}
    try:
        raw = json.loads(guard_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError):
        pass
    return {}


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("terminationReason") != "NO_TOOL_CALL" or bool(payload.get("continuationActive")):
        return {}

    findings: list[tuple[str, str]] = []
    for root in _candidate_roots(payload):
        for _, state in _load_active_cycles(root, {"deciding"}):
            if state.get("pauseRequested") or state.get("workflow_managed") or state.get("workflowManaged"):
                continue
            cid = str(state["id"])
            rnd = int(state.get("round", 0) or 0)
            findings.append((
                f"cycle:{cid}:r{rnd}",
                (
                    f"Manual research cycle `{cid}` (round {rnd}) is still active in phase `deciding` — "
                    "record_round, finish, or pause it before stopping."
                ),
            ))
        findings.extend(_scan_uncollected_delphi(root))

    artifact_dir = payload.get("artifactDirectoryPath")
    conv_id = str(payload.get("conversationId") or "default")
    guard_path = (
        Path(artifact_dir).expanduser() / "scratch" / ".kvasir_stop_guard.json"
        if isinstance(artifact_dir, str) and artifact_dir.strip()
        else None
    )

    if not findings:
        if guard_path is not None and guard_path.is_file():
            guard = _read_guard_state(guard_path)
            if conv_id in guard:
                guard.pop(conv_id, None)
                _atomic_write_json(guard_path, guard)
        return {}

    findings.sort(key=lambda item: item[0])
    signature = "|".join(sig for sig, _ in findings)
    if guard_path is not None:
        guard = _read_guard_state(guard_path)
        if guard.get(conv_id) == signature:
            return {}
        guard[conv_id] = signature
        if len(guard) > MAX_STOP_GUARD_ENTRIES:
            for key in list(guard.keys())[:-MAX_STOP_GUARD_ENTRIES]:
                guard.pop(key, None)
        _atomic_write_json(guard_path, guard)

    reason = " ".join(msg for _, msg in findings[:MAX_STOP_REMINDERS])
    return {"decision": "continue", "reason": reason}


def dispatch_hook(payload: dict[str, Any]) -> dict[str, Any]:
    event = payload.get("hookEventName")
    if event == "PreToolUse":
        tool_call = payload.get("toolCall")
        tool_name = tool_call.get("name") if isinstance(tool_call, dict) else None
        if tool_name == "read_file":
            return handle_pre_read_file(payload)
        if tool_name == "call_mcp_tool":
            return handle_pre_mcp_tool(payload)
        return {}
    if event == "Stop":
        return handle_stop(payload)
    return {}


def main() -> int:
    result: dict[str, Any] = {}
    try:
        raw = sys.stdin.read()
        if raw.strip():
            payload = json.loads(raw)
            if isinstance(payload, dict):
                result = dispatch_hook(payload)
    except Exception:
        result = {}
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
