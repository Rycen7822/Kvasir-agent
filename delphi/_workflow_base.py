"""Stdlib-only shared workflow base primitives for AGY `run_workflow` supervisors.

Loaded via `importlib.util.spec_from_file_location` so `gestalt-work`,
`research-cycle`, `idea-spark`, and `ponder-forge` supervisors share one
dependency-free implementation inside AGY's isolated `run_workflow` runtime.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence, Set as AbstractSet
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
from typing import Any
import uuid

SCHEMA_STR: dict[str, Any] = {"type": "string"}
SCHEMA_BOOL: dict[str, Any] = {"type": "boolean"}
SCHEMA_INT: dict[str, Any] = {"type": "integer"}
SCHEMA_NUM: dict[str, Any] = {"type": "number"}
SCHEMA_STR_LIST: dict[str, Any] = {"type": "array", "items": SCHEMA_STR}


def schema_obj(props: dict[str, Any], required: Sequence[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, **({"required": list(required)} if required is not None else {})}


def schema_enum(values: Sequence[str]) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def schema_array(items: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"type": "array", "items": items, **extra}


def load_module_from_path(path: str | Path, module_key: str) -> Any:
    if (cached := sys.modules.get(module_key)) is not None:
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


def atomic_write_text(path: str | Path, content: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_write_json(path: str | Path, payload: Any, *, indent: int | None = 2) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=indent) + "\n")


def force_rmtree(path: Path) -> None:
    """Make read-only entries owner-writable and remove tree/file safely if it exists."""
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return
    if target.is_symlink():
        target.unlink(missing_ok=True)
        return
    if not target.is_dir():
        try:
            os.chmod(target, stat.S_IMODE(target.stat().st_mode) | 0o200)
        except OSError:
            pass
        target.unlink(missing_ok=True)
        return

    def _make_writable(p: Path, is_dir: bool) -> None:
        try:
            if p.is_symlink():
                return
            mode = stat.S_IMODE(p.lstat().st_mode)
            needed = 0o700 if is_dir else 0o200
            if (mode & needed) != needed:
                os.chmod(p, mode | needed)
        except OSError:
            pass

    _make_writable(target, True)
    for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
        dp = Path(dirpath)
        _make_writable(dp, True)
        for dname in dirnames:
            _make_writable(dp / dname, True)
        for fname in filenames:
            _make_writable(dp / fname, False)

    def _retry(func: Any, fpath: str, _exc: Any) -> None:
        p = Path(fpath)
        _make_writable(p.parent, True)
        _make_writable(p, p.is_dir() and not p.is_symlink())
        try:
            func(fpath)
        except FileNotFoundError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_retry)
        else:
            shutil.rmtree(target, onerror=_retry)
    except FileNotFoundError:
        pass


def reap_process_group(proc: subprocess.Popen[bytes], *, grace_seconds: float = 2.0) -> tuple[bytes, bytes]:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        out, err = proc.communicate(timeout=grace_seconds)
        return out or b"", err or b""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            out, err = proc.communicate(timeout=grace_seconds)
            return out or b"", err or b""
        except subprocess.TimeoutExpired as exc:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
            return (
                exc.output if isinstance(exc.output, bytes) else b"",
                exc.stderr if isinstance(exc.stderr, bytes) else b"",
            )


def has_nonempty_file(path: str | Path | None) -> bool:
    if not path:
        return False
    target = Path(path)
    if not target.is_file():
        return False
    try:
        return bool(target.read_text(encoding="utf-8", errors="replace").strip())
    except OSError:
        return False


def as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {"summary": value, "body": value}
    text = str(value or "")
    return {"summary": text, "body": text}


def ensure_delivery_file(
    file_path: str | Path,
    raw_result: Any,
    *,
    fallback_title: str | None = None,
    body_keys: tuple[str, ...] = ("body", "markdown", "report_markdown", "content", "rationale", "summary"),
    fallback_text: str | None = None,
    allow_empty: bool = False,
) -> bool:
    """Write a UTF-8 fallback delivery file if `file_path` is missing or blank; return whether written."""
    target = Path(file_path)
    if has_nonempty_file(target):
        return False
    if fallback_text is not None:
        text = fallback_text
    else:
        data = as_dict(raw_result)
        body = next((data[k].strip() for k in body_keys if isinstance(data.get(k), str) and data[k].strip()), "")
        if not body:
            if allow_empty:
                return False
            body = json.dumps(data, ensure_ascii=False, indent=2)
        text = body if (body.startswith("#") or not fallback_title) else f"# {fallback_title}\n\n{body}"
    atomic_write_text(target, text if text.endswith("\n") else text + "\n")
    return True


def normalize_role_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def clean_str_list(raw: Any, *, unique: bool = True, allowed: AbstractSet[str] | None = None) -> list[str]:
    if not isinstance(raw, list):
        return []
    items = [s for x in raw if isinstance(x, str) and (s := x.strip()) and (allowed is None or s in allowed)]
    return list(dict.fromkeys(items)) if unique else items


def resolve_model_tier(args: dict[str, Any], *role_keys: str, defaults: dict[str, str] | None = None) -> str:
    raw_tiers = args.get("model_tiers")
    user_tiers = (
        {normalize_role_key(k): v.strip() for k, v in raw_tiers.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
        if isinstance(raw_tiers, dict)
        else {}
    )
    norm_defaults = {
        normalize_role_key(k): v.strip()
        for k, v in (defaults or {}).items()
        if isinstance(k, str) and isinstance(v, str) and v.strip()
    }
    norm_keys = [normalize_role_key(k) for k in role_keys]
    for key in norm_keys:
        if key in user_tiers:
            return user_tiers[key]
    for key in norm_keys:
        if (val := norm_defaults.get(key)) and val != "inherit":
            return val
    if "default" in user_tiers:
        return user_tiers["default"]
    fallback = args.get("model")
    return fallback.strip() if isinstance(fallback, str) and fallback.strip() else norm_defaults.get("default", "inherit")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        if line := raw_line.strip():
            try:
                if isinstance(item := json.loads(line), dict):
                    out.append(item)
            except ValueError:
                continue
    return out


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_index_json(index_path: str | Path | None) -> dict[str, Any]:
    if not index_path or not (path := Path(index_path)).is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_json_stdout(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    if text := (stdout or "").strip():
        for raw in (text, *reversed(text.splitlines())):
            if candidate := raw.strip():
                try:
                    if isinstance(parsed := json.loads(candidate), dict):
                        return parsed
                except ValueError:
                    continue
    detail = (stderr or stdout or f"CLI exited with code {returncode}").strip()
    return {"ok": False, "error_type": "cli_error", "error": detail[-400:], "returncode": returncode}


def _mcp_configured_python() -> str | None:
    plugin_dir = Path(os.environ.get("AGY_PLUGIN_DIR") or (Path.home() / ".gemini/config/plugins/kvasir-agent")).expanduser()
    cfg_path = plugin_dir / "mcp_config.json"
    if not cfg_path.is_file():
        return None
    try:
        cmd = ((json.loads(cfg_path.read_text(encoding="utf-8")).get("mcpServers") or {}).get("core") or {}).get("command")
        return cmd.strip() if isinstance(cmd, str) and cmd.strip() else None
    except (OSError, ValueError, AttributeError):
        return None


async def _terminate_subprocess(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(ProcessLookupError, OSError):
        await proc.wait()


async def resolve_python_bin(args: dict[str, Any]) -> str:
    """Choose a Python interpreter that can run Kvasir/Delphi CLIs (needs jsonschema + yaml)."""
    raw_candidates = (
        args.get("python"),
        os.environ.get("KVASIR_PYTHON"),
        sys.executable,
        _mcp_configured_python(),
        shutil.which("python3"),
        shutil.which("python"),
    )
    candidates: list[str] = []
    seen: set[str] = set()
    for item in raw_candidates:
        if not isinstance(item, str) or not (stripped := item.strip()):
            continue
        resolved = shutil.which(stripped) if os.sep not in stripped and not stripped.startswith("~") else stripped
        if not resolved:
            continue
        candidate_path = os.path.abspath(os.path.expanduser(resolved))
        if candidate_path not in seen and Path(candidate_path).is_file():
            seen.add(candidate_path)
            candidates.append(candidate_path)

    for cand in candidates:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                cand, "-c", "import jsonschema, yaml",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            if await asyncio.wait_for(proc.wait(), timeout=10.0) == 0:
                return cand
        except asyncio.TimeoutError:
            if proc is not None:
                await _terminate_subprocess(proc)
            continue
        except OSError:
            continue
        except BaseException:
            if proc is not None:
                await _terminate_subprocess(proc)
            raise
    return candidates[0] if candidates else sys.executable


async def await_agent_handle(handle: Any) -> Any:
    return await handle


async def run_parallel(
    parallel_fn: Callable[..., Any] | None,
    items: list[Any],
    fn: Callable[[Any], Any],
) -> list[Any]:
    if not items:
        return []
    if parallel_fn is not None:
        return list(await parallel_fn(items, fn))
    return list(await asyncio.gather(*(await_agent_handle(fn(item)) for item in items)))


class SubprocessJsonBridge:
    """Generic async subprocess runner returning parsed JSON objects."""

    def __init__(self, *, python_bin: str = sys.executable, default_timeout: float = 120.0, extra_env: dict[str, str] | None = None) -> None:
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
            await _terminate_subprocess(proc)
            return {"ok": False, "error_type": "timeout", "error": f"CLI timed out after {effective_timeout:.0f}s"}
        except BaseException:
            await _terminate_subprocess(proc)
            raise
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
        return await self.exec_json([self.python_bin, str(script_path), *cli_args], timeout=timeout, cwd=cwd, extra_env=extra_env)


class BaseCliBridge(SubprocessJsonBridge):
    """Generic async subprocess client for `<kvasir_root>/delphi/cli.py [<subcommand>]`."""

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
        request_id_actions: AbstractSet[str] | None = None,
    ) -> None:
        super().__init__(python_bin=python_bin, default_timeout=default_timeout)
        self.kvasir_root = kvasir_root
        self.cli_path = kvasir_root / "delphi" / "cli.py"
        self.project = project
        self.workflow = workflow
        self.cli_subcommand = workflow.replace("_", "-") if cli_subcommand is None else cli_subcommand
        self.run_id = run_id
        self.room_id = room_id
        self.state_dir = state_dir
        self.tmp_dir = tmp_dir
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.request_id_actions = frozenset(request_id_actions) if request_id_actions is not None else None

    async def _exec(self, cli_args: list[str], *, timeout: float | None = None) -> dict[str, Any]:
        prefix = ["--state-dir", str(self.state_dir), *([self.cli_subcommand] if self.cli_subcommand else [])]
        return await self.exec_python(self.cli_path, [*prefix, *cli_args], timeout=timeout)

    async def call(
        self,
        action: str,
        *,
        payload: dict[str, Any] | None = None,
        request_id: str | None = None,
        timeout: float | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {"project": str(self.project), "workflow": self.workflow, "action": action}
        if self.run_id is not None:
            req["run_id"] = self.run_id
        if self.room_id is not None and action != "open":
            req["room_id"] = self.room_id
        req.update({k: v for k, v in fields.items() if v is not None})
        if request_id is not None:
            req["request_id"] = request_id
        elif "request_id" not in req and (
            (self.request_id_actions is None and action != "status")
            or (self.request_id_actions is not None and action in self.request_id_actions)
        ):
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


class DelphiCallBridge(BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py --state-dir ... call --json-file ...`."""

    def __init__(self, *, workflow: str, request_id_actions: AbstractSet[str] = frozenset({"open", "prepare", "collect", "update", "verify"}), **kwargs: Any) -> None:
        super().__init__(workflow=workflow, cli_subcommand="", request_id_actions=request_id_actions, **kwargs)

    def require_ok(self, result: dict[str, Any], label: str) -> dict[str, Any]:
        if not isinstance(result, dict) or not result.get("ok"):
            err = result.get("error") if isinstance(result, dict) else str(result)
            raise RuntimeError(f"Delphi {self.workflow} CLI {label} failed: {err}")
        return result

    async def call_ok(self, action: str, *, label: str | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.require_ok(await self.call(action, **kwargs), label or action)
