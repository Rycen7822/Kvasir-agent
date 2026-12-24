"""Stdlib-only shared workflow base primitives for AGY `run_workflow` supervisors.

Loaded via `importlib.util.spec_from_file_location` so `gestalt-work`,
`research-cycle`, `idea-spark`, and `ponder-forge` supervisors share one
dependency-free implementation inside AGY's isolated `run_workflow` runtime.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any
import uuid


def load_module_from_path(path: str | Path, module_key: str) -> Any:
    cached = sys.modules.get(module_key)
    if cached is not None:
        return cached
    resolved = Path(path).resolve()
    spec = importlib.util.spec_from_file_location(module_key, resolved)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module {module_key} from {resolved}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(module_key, None)
        raise
    return mod


def load_sibling_module(origin_file: str | Path, module_key: str, filename: str) -> Any:
    return load_module_from_path(Path(origin_file).resolve().parent / filename, module_key)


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


def load_index_json(index_path: str | Path | None) -> dict[str, Any]:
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
    """Choose a Python interpreter that can run Kvasir/Delphi CLIs (needs jsonschema + yaml).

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


async def await_agent_handle(handle: Any) -> Any:
    return await handle


class SubprocessJsonBridge:
    """Generic async subprocess runner returning parsed JSON objects."""

    def __init__(
        self,
        *,
        python_bin: str = sys.executable,
        default_timeout: float = 120.0,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.python_bin = python_bin
        self.default_timeout = default_timeout
        self.extra_env = dict(extra_env or {})

    async def exec_json(
        self,
        cmd: list[str],
        *,
        timeout: float | None = None,
        cwd: str | Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        effective_timeout = self.default_timeout if timeout is None else timeout
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **self.extra_env, **(extra_env or {})}
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd) if cwd is not None else None,
                env=env,
            )
        except OSError as exc:
            return {"ok": False, "error_type": "spawn_error", "error": str(exc)[:400]}
        try:
            out_bytes, err_bytes = await asyncio.wait_for(proc.communicate(), timeout=effective_timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"ok": False, "error_type": "timeout", "error": f"CLI timed out after {effective_timeout:.0f}s"}
        return parse_json_stdout(
            out_bytes.decode("utf-8", errors="replace"),
            err_bytes.decode("utf-8", errors="replace"),
            int(proc.returncode or 0),
        )

    async def exec_python(
        self,
        script_path: str | Path,
        cli_args: list[str],
        *,
        timeout: float | None = None,
        cwd: str | Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return await self.exec_json(
            [self.python_bin, str(script_path), *cli_args],
            timeout=timeout,
            cwd=cwd,
            extra_env=extra_env,
        )


class BaseCliBridge(SubprocessJsonBridge):
    """Generic async subprocess client for `<kvasir_root>/delphi/cli.py <subcommand>`."""

    def __init__(
        self,
        *,
        kvasir_root: Path,
        project: Path,
        state_dir: Path,
        tmp_dir: Path,
        python_bin: str = sys.executable,
        workflow: str = "gestalt_work",
        cli_subcommand: str | None = None,
        run_id: str | None = None,
        room_id: str | None = None,
        default_timeout: float = 120.0,
    ) -> None:
        super().__init__(python_bin=python_bin, default_timeout=default_timeout)
        self.kvasir_root = kvasir_root
        self.cli_path = kvasir_root / "delphi" / "cli.py"
        self.project = project
        self.workflow = workflow
        self.cli_subcommand = cli_subcommand or workflow.replace("_", "-")
        self.run_id = run_id
        self.room_id = room_id
        self.state_dir = state_dir
        self.tmp_dir = tmp_dir

    async def _exec(self, cli_args: list[str], *, timeout: float = 120.0) -> dict[str, Any]:
        return await self.exec_python(
            self.cli_path,
            ["--state-dir", str(self.state_dir), self.cli_subcommand, *cli_args],
            timeout=timeout,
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
            "workflow": self.workflow,
            "action": action,
        }
        if self.run_id is not None:
            req["run_id"] = self.run_id
        if self.room_id is not None:
            req["room_id"] = self.room_id
        for key, value in fields.items():
            if value is not None:
                req[key] = value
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

    async def status(self, *, limit: int = 50, **fields: Any) -> dict[str, Any]:
        return await self.call("status", limit=limit, **fields)

    async def finish(
        self,
        file_path: str | Path,
        *,
        status: str = "completed",
        reason: str = "",
        payload: dict[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        effective_payload = payload if payload is not None else ({"reason": reason} if status != "completed" else None)
        return await self.call("finish", file_path=str(file_path), status=status, payload=effective_payload, **fields)
