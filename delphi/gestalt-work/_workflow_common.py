"""Stdlib-only shared plumbing for Gestalt-Work AGY workflow supervisors (`hard` & `relay_climb`).

Loaded via `importlib.util.spec_from_file_location` relative to `Path(__file__).parent`
so both `hard_workflow.py` and `relay_workflow.py` work inside AGY's isolated `run_workflow`
runtime with zero third-party or `delphi.*` import requirements.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any
import uuid


MAX_CONSECUTIVE_FAILURES = 2
DEFAULT_STAGGER_SLICE_SECONDS = 1.0
DEFAULT_PAUSE_POLL_SECONDS = 5.0
SLOT_AGENT_RE = re.compile(r"^s(\d+)-g(\d+)$")


def load_sibling_module(origin_file: str | Path, module_key: str, filename: str) -> Any:
    cached = sys.modules.get(module_key)
    if cached is not None:
        return cached
    path = Path(origin_file).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(module_key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module {filename} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(module_key, None)
        raise
    return mod


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)


def load_index_json(index_path: str | None) -> dict[str, Any]:
    if not index_path:
        return {}
    path = Path(index_path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def initial_slot_generations(workers: list[dict[str, Any]]) -> dict[int, int]:
    gen_by_slot: dict[int, int] = {}
    for worker in workers:
        match = SLOT_AGENT_RE.match(str(worker.get("agent_id") or ""))
        if match:
            slot_idx, gen = int(match.group(1)), int(match.group(2))
            if gen > gen_by_slot.get(slot_idx, 0):
                gen_by_slot[slot_idx] = gen
    return gen_by_slot


def parse_json_stdout(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    text = (stdout or "").strip()
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            for line in reversed(text.splitlines()):
                candidate = line.strip()
                if not candidate:
                    continue
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError:
                    continue
    detail = (stderr or stdout or f"CLI exited with code {returncode}").strip()
    return {"ok": False, "error_type": "cli_error", "error": detail[-400:], "returncode": returncode}


def _mcp_configured_python() -> str | None:
    plugin_dir = Path(
        os.environ.get("AGY_PLUGIN_DIR") or (Path.home() / ".gemini/config/plugins/kvasir-agent")
    ).expanduser()
    cfg_path = plugin_dir / "mcp_config.json"
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        cmd = ((data.get("mcpServers") or {}).get("core") or {}).get("command")
        return str(cmd).strip() if isinstance(cmd, str) and cmd.strip() else None
    except (OSError, ValueError, AttributeError):
        return None


async def resolve_python_bin(args: dict[str, Any]) -> str:
    """Choose a Python interpreter that can run `delphi/cli.py` (needs jsonschema + yaml).

    Antigravity's `run_workflow` runs inside an isolated bundled Python without
    third-party packages, so we probe `args['python']`, `KVASIR_PYTHON`,
    `sys.executable`, the installed AGY plugin's configured interpreter, and
    `python3` on PATH, preserving venv symlinks via `os.path.abspath`.
    """
    raw_candidates = [
        args.get("python"),
        os.environ.get("KVASIR_PYTHON"),
        sys.executable,
        _mcp_configured_python(),
        shutil.which("python3"),
        shutil.which("python"),
    ]
    candidates: list[str] = []
    seen: set[str] = set()
    for item in raw_candidates:
        if not isinstance(item, str) or not item.strip():
            continue
        stripped = item.strip()
        resolved = shutil.which(stripped) if os.sep not in stripped and not stripped.startswith("~") else stripped
        if not resolved:
            continue
        candidate_path = os.path.abspath(os.path.expanduser(resolved))
        if candidate_path not in seen and Path(candidate_path).is_file():
            seen.add(candidate_path)
            candidates.append(candidate_path)

    for cand in candidates:
        try:
            proc = await asyncio.create_subprocess_exec(
                cand,
                "-c",
                "import jsonschema, yaml",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            rc = await asyncio.wait_for(proc.wait(), timeout=10.0)
            if rc == 0:
                return cand
        except (OSError, asyncio.TimeoutError):
            continue
    return candidates[0] if candidates else sys.executable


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


class BaseCliBridge:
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
        self.kvasir_root = kvasir_root
        self.cli_path = kvasir_root / "delphi" / "cli.py"
        self.project = project
        self.run_id = run_id
        self.state_dir = state_dir
        self.tmp_dir = tmp_dir
        self.python_bin = python_bin

    async def _exec(self, cli_args: list[str], *, timeout: float = 120.0) -> dict[str, Any]:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        cmd = [
            self.python_bin,
            str(self.cli_path),
            "--state-dir",
            str(self.state_dir),
            "gestalt-work",
            *cli_args,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            return {"ok": False, "error_type": "spawn_error", "error": str(exc)[:400]}
        try:
            out_bytes, err_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"ok": False, "error_type": "timeout", "error": f"CLI timed out after {timeout:.0f}s"}
        return parse_json_stdout(
            out_bytes.decode("utf-8", errors="replace"),
            err_bytes.decode("utf-8", errors="replace"),
            int(proc.returncode or 0),
        )

    async def call(
        self,
        action: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float = 120.0,
        **fields: Any,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {
            "project": str(self.project),
            "workflow": "gestalt_work",
            "run_id": self.run_id,
            "action": action,
            **{k: v for k, v in fields.items() if v is not None},
        }
        if action != "status" and "request_id" not in req:
            req["request_id"] = f"wf_{uuid.uuid4().hex}"

        call_file = self.tmp_dir / f"call_{uuid.uuid4().hex}.json"
        input_file: Path | None = None
        try:
            if payload is not None:
                input_file = self.tmp_dir / f"input_{uuid.uuid4().hex}.json"
                input_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                req["input_path"] = str(input_file)
            call_file.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
            return await self._exec(["call", "--json-file", str(call_file)], timeout=timeout)
        finally:
            call_file.unlink(missing_ok=True)
            if input_file is not None:
                input_file.unlink(missing_ok=True)

    async def status(self, *, limit: int = 50) -> dict[str, Any]:
        return await self.call("status", limit=limit)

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

    async def finish(self, file_path: str | Path, *, status: str = "completed", reason: str = "") -> dict[str, Any]:
        payload = {"reason": reason} if status != "completed" else None
        return await self.call("finish", file_path=str(file_path), status=status, payload=payload)


async def await_agent_handle(handle: Any) -> Any:
    return await handle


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
