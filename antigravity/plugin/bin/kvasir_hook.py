#!/usr/bin/env python3
"""Fast, fail-safe Antigravity lifecycle hook guard for Kvasir-agent (stdlib-only)."""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Iterator
from urllib.parse import quote

BIN_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = BIN_DIR.parent
TERMINAL_RUN_STATUSES = {"completed", "failed", "timed_out", "cancelled", "interrupted", "imported"}
MAX_DOCLING_DEPTH = 3
MAX_DOCLING_DIRS = 200
MAX_STOP_GUARD_ENTRIES = 100
MAX_STOP_REMINDERS = 5


def _deny(reason: str) -> dict[str, Any]:
    return {"decision": "deny", "reason": reason}


def _resolve_path(raw: Any) -> Path | None:
    if not isinstance(raw, str) or not (trimmed := raw.strip()):
        return None
    try:
        return Path(trimmed).expanduser().resolve()
    except OSError:
        return None


def _parse_json_dict(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        return _parse_json_dict(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def _iter_subdirs(root: Path) -> Iterator[os.DirEntry[str]]:
    try:
        with os.scandir(root) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        yield entry
                except OSError:
                    continue
    except OSError:
        return


def _tool_args(payload: dict[str, Any]) -> dict[str, Any] | None:
    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    return args if isinstance(args, dict) else None


def resolve_source_root(bin_dir: Path | None = None) -> Path | None:
    base = (bin_dir or BIN_DIR).resolve()
    if (env_root := os.environ.get("KVASIR_SOURCE_ROOT", "").strip()):
        return _resolve_path(env_root)
    if len(base.parents) >= 3 and (base.parents[2] / "kvasir_agent").is_dir():
        return base.parents[2]
    cfg = _read_json_dict(base.parent / "mcp_config.json")
    if cfg:
        core_env = ((cfg.get("mcpServers") or {}).get("core") or {}).get("env")
        if isinstance(core_env, dict):
            return _resolve_path(core_env.get("KVASIR_SOURCE_ROOT"))
    return None


def _process_identity(pid: Any) -> dict[str, Any] | None:
    try:
        pid_int = int(pid)
        if pid_int <= 0:
            return None
        text = Path(f"/proc/{pid_int}/stat").read_text(encoding="utf-8")
        fields = text[text.rfind(")") + 2:].split()
        if fields[0] == "Z":
            return None
        return {
            "pid": pid_int,
            "start": fields[19],
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip(),
        }
    except (OSError, ValueError, IndexError, TypeError):
        return None


def _worker_alive(identity: Any) -> bool:
    return bool(isinstance(identity, dict) and identity and _process_identity(identity.get("pid")) == identity)


def _is_cycle_expired(state: dict[str, Any]) -> bool:
    deadline = state.get("deadline")
    if isinstance(deadline, bool) or not isinstance(deadline, (int, float)):
        return False
    return int(time.time() * 1000) >= int(deadline)


def _candidate_roots(payload: dict[str, Any]) -> list[Path]:
    raw_items: list[Any] = [payload.get("cwd")]
    if isinstance(workspaces := payload.get("workspacePaths"), list):
        raw_items.extend(workspaces)
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw in raw_items:
        resolved = _resolve_path(raw)
        if resolved is not None and resolved not in seen and resolved.is_dir():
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
            for entry in _iter_subdirs(current):
                entry_path = Path(entry.path)
                if entry.name == stem or entry.name.lower() == target_lower:
                    candidate = entry_path / "paper.md"
                    if candidate.is_file():
                        if entry.name == stem:
                            return candidate
                        fallback = fallback or candidate
                if depth + 1 < MAX_DOCLING_DEPTH:
                    queue.append((entry_path, depth + 1))
    return fallback


def handle_pre_read_file(payload: dict[str, Any]) -> dict[str, Any]:
    args = _tool_args(payload)
    if args is None:
        return {}
    raw_path = args.get("Path") if isinstance(args.get("Path"), str) else args.get("path")
    if not isinstance(raw_path, str) or not (trimmed := raw_path.strip()).lower().endswith(".pdf"):
        return {}
    stem = Path(trimmed).stem
    if (existing := _find_docling_paper_md(_candidate_roots(payload), stem)) is not None:
        return _deny(
            f"Blocked direct read_file on raw PDF ({trimmed}). "
            f"Parsed Docling Markdown already exists at: {existing} — "
            "read that paper.md (and sibling tables/*.md, figures/*.png) instead."
        )
    source_root = resolve_source_root()
    script_path = source_root / "skills" / "docling" / "scripts" / "read_paper.py" if source_root is not None else None
    script_hint = str(script_path) if script_path is not None and script_path.is_file() else "<docling_skill>/scripts/read_paper.py"
    return _deny(
        f"Blocked direct read_file on raw PDF ({trimmed}) to protect context compaction. "
        f"Parse it first via Docling (`uv run --project \"$DOCLING_ENV\" python {script_hint} "
        f"{trimmed} --out .work/docling/{stem} --pages 1-4`), then read `.work/docling/{stem}/paper.md`."
    )


def _is_forbidden_project_dir(project_dir: Path, tool_name: str | None = None) -> bool:
    env_plugin = _resolve_path(os.environ.get("PLUGIN_ROOT"))
    if any(project_dir.is_relative_to(root) for root in (env_plugin, PLUGIN_DIR) if root is not None):
        return True
    source_root = resolve_source_root()
    if source_root is None or not project_dir.is_relative_to(source_root):
        return False
    import tempfile

    try:
        if project_dir.is_relative_to(Path(tempfile.gettempdir()).resolve()):
            return False
    except OSError:
        pass
    if project_dir == source_root:
        if tool_name == "ka_delphi" and (source_root / ".agents" / "skills" / "delphi-idea-spark").is_dir():
            return False
        return True
    return not any(part in {".work", "tmp", "temp"} for part in project_dir.relative_to(source_root).parts)


def _load_active_cycles(project_dir: Path, phases: set[str], *, include_expired: bool = False) -> list[tuple[float, dict[str, Any]]]:
    cycles_dir = project_dir / "Kvasir-agent" / "research" / "cycles"
    found: list[tuple[float, dict[str, Any]]] = []
    for entry in _iter_subdirs(cycles_dir):
        state_path = Path(entry.path) / "state.json"
        try:
            mtime = state_path.stat().st_mtime
        except OSError:
            continue
        state = _read_json_dict(state_path)
        if state and isinstance(state.get("id"), str) and state.get("status") == "active" and state.get("phase") in phases:
            if not include_expired and _is_cycle_expired(state):
                continue
            found.append((mtime, state))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _check_active_cycle_run_tracker(project_dir: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    idem_key = arguments.get("idempotency_key")
    all_active = _load_active_cycles(project_dir, {"deciding", "executing"}, include_expired=True)
    if not all_active:
        return {}
    matched = next(
        (state for _, state in all_active if isinstance(idem_key, str) and idem_key.startswith(f"{state['id']}-")),
        None,
    )
    if matched is not None and _is_cycle_expired(matched):
        return _deny(
            f"Active research cycle {matched['id']} time budget exhausted (deadline passed); "
            "record_round, stop, or finish the cycle before launching another run."
        )
    live_active = [item for item in all_active if not _is_cycle_expired(item[1])]
    if not live_active:
        return {}
    target_state = matched if matched is not None else live_active[0][1]
    cycle_id = str(target_state["id"])
    round_num = int(target_state.get("round", 0) or 0)
    hint_round = round_num + 1 if target_state.get("phase") == "deciding" and round_num == 0 else max(1, round_num)
    prefix = f"{cycle_id}-"
    if not isinstance(idem_key, str) or not idem_key.startswith(prefix):
        return _deny(
            f"Active research cycle {cycle_id} requires `idempotency_key` to start with "
            f"'{prefix}' (e.g. '{cycle_id}-r{hint_round:04d}-exp1')."
        )

    owned_keys: set[str] = set()
    key_to_run_id: dict[str, str] = {}
    state_run_ids: set[str] = set()
    for req in target_state.get("requests") or []:
        if not isinstance(req, dict):
            continue
        key, rid = req.get("key"), req.get("runId")
        if isinstance(key, str) and key:
            owned_keys.add(key)
            if isinstance(rid, str) and rid:
                key_to_run_id[key] = rid
        if isinstance(rid, str) and rid:
            state_run_ids.add(rid)

    active_runs: list[tuple[str, str, str | None]] = []
    for entry in _iter_subdirs(project_dir / "Kvasir-agent" / "runs"):
        rec = _read_json_dict(Path(entry.path) / "run.json")
        if rec is None:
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
        if status and status not in TERMINAL_RUN_STATUSES and _worker_alive(rec.get("worker")):
            active_runs.append((str(rec_id), status, rec_key if isinstance(rec_key, str) else None))

    existing_run_id = key_to_run_id.get(idem_key)
    for run_id, status, rec_key in active_runs:
        if rec_key != idem_key and (existing_run_id is None or run_id != existing_run_id):
            return _deny(
                f"Active research cycle {cycle_id} already has an in-flight owned experiment "
                f"({run_id}, status={status}); observe or stop it before launching another run."
            )

    used_launches = max(int(target_state.get("launches", 0) or 0), len(owned_keys))
    max_launches = int(target_state.get("maxLaunches", 0) or 0)
    if idem_key not in owned_keys and max_launches > 0 and used_launches >= max_launches:
        return _deny(
            f"Active research cycle {cycle_id} launch budget exhausted "
            f"({used_launches}/{max_launches}); record/finish the cycle or reuse an existing idempotency_key."
        )
    return {}


def handle_pre_mcp_tool(payload: dict[str, Any]) -> dict[str, Any]:
    args = _tool_args(payload)
    if args is None:
        return {}
    allowed_servers = {"kvasir-agent_core", f"{PLUGIN_DIR.name}_core"}
    if (env_plugin := _resolve_path(os.environ.get("PLUGIN_ROOT"))) is not None:
        allowed_servers.add(f"{env_plugin.name}_core")
    server_name = args.get("ServerName")
    if not isinstance(server_name, str) or server_name not in allowed_servers:
        return {}
    arguments = args.get("Arguments")
    if not isinstance(arguments, dict):
        return {}
    project_raw = arguments.get("project")
    if not isinstance(project_raw, str) or not project_raw.strip():
        return _deny(f"{server_name} requires `project` to be an existing absolute directory path.")
    project_path = Path(project_raw)
    if not project_path.is_absolute() or not project_path.is_dir():
        return _deny(f"{server_name} requires `project` to be an existing absolute directory (got: {project_raw}).")
    try:
        project_dir = project_path.resolve()
    except OSError:
        return _deny(f"{server_name} could not resolve `project` directory: {project_raw}.")
    tool_name = args.get("ToolName") if isinstance(args.get("ToolName"), str) else None
    if _is_forbidden_project_dir(project_dir, tool_name=tool_name):
        return _deny(
            f"Blocked {server_name} call: `project` ({project_dir}) points inside the Kvasir "
            "plugin/source installation directory. Pass the target research project directory instead."
        )
    if tool_name == "ka_experiment" and arguments.get("action") == "run":
        return _check_active_cycle_run_tracker(project_dir, arguments)
    return {}


def _gestalt_skip_runs(project_dir: Path) -> set[str]:
    db_path = project_dir / ".kvasir" / "delphi" / "gestalt-work" / "state.sqlite3"
    if not db_path.is_file():
        return set()
    import sqlite3

    skip: set[str] = set()
    conn: sqlite3.Connection | None = None
    try:
        db_uri = f"file:{quote(str(db_path.resolve()), safe='/')}?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=0.5)
        cols = {row[1] for row in conn.execute("pragma table_info(runs)")}
        if "run_id" not in cols or "status" not in cols:
            return set()
        query = (
            "select run_id, mode, status from runs"
            if "mode" in cols
            else "select run_id, 'async_collaboration', status from runs"
        )
        for run_id, mode, status in conn.execute(query):
            if str(mode or "") in {"hard", "relay_climb"} or str(status or "") != "active":
                skip.add(str(run_id))
    except (OSError, sqlite3.Error):
        return set()
    finally:
        if conn is not None:
            conn.close()
    return skip


def _scan_uncollected_delphi(project_dir: Path) -> list[tuple[str, str]]:
    db_path = project_dir / ".kvasir" / "delphi" / "mcp" / "coordination.sqlite3"
    if not db_path.is_file():
        return []
    import sqlite3

    results: list[tuple[str, str]] = []
    conn: sqlite3.Connection | None = None
    gestalt_skip: set[str] | None = None
    try:
        db_uri = f"file:{quote(str(db_path.resolve()), safe='/')}?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=0.5)
        finished_scopes: set[tuple[str, str]] = set()
        try:
            for wf, sc, raw in conn.execute("select workflow, scope, data_json from handoff_events where kind='workflow_change'"):
                if (ev := _parse_json_dict(raw)) and ev.get("action") == "finish":
                    finished_scopes.add((str(wf), str(sc)))
        except sqlite3.Error:
            pass
        for wf, sc, delivery_id, raw in conn.execute("select workflow, scope, delivery_id, data_json from deliveries"):
            wf_str, sc_str = str(wf), str(sc)
            if (wf_str, sc_str) in finished_scopes:
                continue
            if wf_str == "gestalt_work":
                if gestalt_skip is None:
                    gestalt_skip = _gestalt_skip_runs(project_dir)
                if sc_str in gestalt_skip:
                    continue
            item = _parse_json_dict(raw)
            if not item or item.get("collected"):
                continue
            native_status = item.get("native_status")
            allowed_statuses = {"ended", "prepared", "running"} if wf_str == "ponder_forge" else {"ended", "prepared"}
            if native_status not in allowed_statuses:
                continue
            file_path = item.get("file_path")
            if not isinstance(file_path, str) or not file_path:
                continue
            target = Path(file_path)
            try:
                if not target.is_file():
                    continue
                if wf_str == "ponder_forge" and native_status == "running" and target.stat().st_size <= 0:
                    continue
            except OSError:
                continue
            results.append((
                f"delphi:{wf_str}:{sc_str}:{delivery_id}",
                f"Uncollected Delphi deliverable `{wf_str}/{sc_str}/{delivery_id}` exists on disk "
                f"(`{file_path}`); call `ka_delphi(action='collect')` before stopping.",
            ))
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
        return
    finally:
        tmp.unlink(missing_ok=True)


def _read_guard_state(guard_path: Path) -> dict[str, str]:
    raw = _read_json_dict(guard_path)
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)} if raw else {}


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    if (
        payload.get("terminationReason") != "NO_TOOL_CALL"
        or bool(payload.get("continuationActive"))
        or payload.get("fullyIdle") is False
    ):
        return {}

    findings: list[tuple[str, str]] = []
    for root in _candidate_roots(payload):
        for _, state in _load_active_cycles(root, {"deciding"}):
            if state.get("pauseRequested") or state.get("workflow_managed") or state.get("workflowManaged"):
                continue
            cid, rnd = str(state["id"]), int(state.get("round", 0) or 0)
            findings.append((
                f"cycle:{cid}:r{rnd}",
                f"Manual research cycle `{cid}` (round {rnd}) is still active in phase `deciding` — "
                "record_round, finish, or pause it before stopping.",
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
        if guard_path is not None and conv_id in (guard := _read_guard_state(guard_path)):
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
        for key in list(guard)[:-MAX_STOP_GUARD_ENTRIES]:
            guard.pop(key, None)
        _atomic_write_json(guard_path, guard)

    return {"decision": "continue", "reason": " ".join(msg for _, msg in findings[:MAX_STOP_REMINDERS])}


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
    return handle_stop(payload) if event == "Stop" else {}


def main() -> int:
    result: dict[str, Any] = {}
    try:
        if (payload := _parse_json_dict(sys.stdin.read())) is not None:
            result = dispatch_hook(payload)
    except Exception:
        result = {}
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
