#!/usr/bin/env python3
"""Install or update Kvasir-agent for Antigravity (AGY) without initializing project state."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
from uuid import uuid4

SOURCE_ROOT = Path(__file__).resolve().parents[1]
SHARED_SKILLS_SRC = SOURCE_ROOT / "skills"
AGY_ROOT = SOURCE_ROOT / "antigravity"
PLUGIN_SRC = AGY_ROOT / "plugin"
AGY_ONLY_SKILLS_SRC = AGY_ROOT / "skills"
REF_SRC = AGY_ROOT / "references" / "AGY_HOSTS.md"

SHARED_SKILL_NAMES = ("kvasir-agent", "research-search", "docling", "paper-draw", "delphi-idea-spark", "delphi-ponder-forge", "delphi-gestalt-work")
SELF_CONTAINED_SKILL_PAYLOADS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "paper-draw": (("scripts", "references", "assets", "env_template"), ("NOTICE",)),
}
AGY_SPECIFIC_SKILL_NAMES = ("research-cycle",)
EXPECTED_TOOLS = {"ka_research_status", "ka_experiment", "ka_evidence", "ka_delphi", "ka_research_cycle"}
PLACEHOLDER = "{{KVASIR_SOURCE_ROOT}}"
REMOTE_AUTH_ENV = (("huggingface", "HF_TOKEN"), ("alphaxiv", "ALPHAXIV_API_KEY"))


def _atomic_write_bytes(target: Path, data: bytes, mode: int = 0o644) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write(target: Path, content: str, mode: int = 0o644) -> None:
    _atomic_write_bytes(target, content.encode("utf-8"), mode)


def _sync_skill_payload(src_skill_dir: Path, dst_skill_dir: Path, subdirs: tuple[str, ...], extra_files: tuple[str, ...]) -> None:
    """Copy self-contained skill files into dst_skill_dir without deleting local .venv or user assets."""
    for rel_file in extra_files:
        src = src_skill_dir / rel_file
        if src.is_file():
            mode = 0o755 if os.access(src, os.X_OK) else 0o644
            _atomic_write_bytes(dst_skill_dir / rel_file, src.read_bytes(), mode)
    for subdir in subdirs:
        root = src_skill_dir / subdir
        if not root.is_dir():
            continue
        for src in sorted(root.rglob("*")):
            if not src.is_file() or "__pycache__" in src.parts or ".venv" in src.parts or src.suffix in {".pyc", ".pyo"}:
                continue
            rel = src.relative_to(src_skill_dir)
            mode = 0o755 if os.access(src, os.X_OK) else 0o644
            _atomic_write_bytes(dst_skill_dir / rel, src.read_bytes(), mode)


def _check_python(python_bin: str) -> str:
    try:
        proc = subprocess.run(
            [python_bin, "-c", "import sys, jsonschema, yaml; assert sys.version_info >= (3, 10); print(sys.executable)"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except OSError as exc:
        raise SystemExit(
            f"Python check failed for '{python_bin}' (requires Python >=3.10, PyYAML, jsonschema).\n"
            f"Detail: {exc}"
        ) from exc
    if proc.returncode != 0:
        raise SystemExit(
            f"Python check failed for '{python_bin}' (requires Python >=3.10, PyYAML, jsonschema).\n"
            f"Run: {python_bin} -m pip install -e {SOURCE_ROOT}\n"
            f"Detail: {(proc.stderr or proc.stdout).strip()}"
        )
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    resolved = lines[-1] if lines else ""
    if not resolved or not Path(resolved).is_absolute():
        raise SystemExit(f"Python check failed for '{python_bin}': could not resolve absolute sys.executable.")
    return resolved


def _load_existing_headers(mcp_config_path: Path) -> dict[str, dict[str, str]]:
    if not mcp_config_path.is_file():
        return {}
    try:
        existing = json.loads(mcp_config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = existing.get("mcpServers") if isinstance(existing, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {
        name: {str(k): str(v) for k, v in entry["headers"].items()}
        for name, _ in REMOTE_AUTH_ENV
        if isinstance(entry := servers.get(name), dict) and isinstance(entry.get("headers"), dict) and entry["headers"]
    }


def _build_mcp_config(
    *,
    python_bin: str,
    source_root: Path,
    existing_headers: dict[str, dict[str, str]],
    no_remote_mcp: bool,
    skip_alphaxiv: bool,
) -> tuple[dict[str, Any], dict[str, bool]]:
    template = json.loads((PLUGIN_SRC / "mcp_config.template.json").read_text(encoding="utf-8"))
    servers: dict[str, Any] = template["mcpServers"]
    servers["core"]["command"] = python_bin
    servers["core"]["env"]["KVASIR_SOURCE_ROOT"] = str(source_root)
    if no_remote_mcp:
        for remote in ("huggingface", "paperswithcode", "alphaxiv"):
            servers.pop(remote, None)
        return template, {}
    if skip_alphaxiv:
        servers.pop("alphaxiv", None)

    auth_configured: dict[str, bool] = {}
    for server_name, env_var in REMOTE_AUTH_ENV:
        if server_name not in servers:
            continue
        token = os.environ.get(env_var, "").strip()
        if token:
            servers[server_name]["headers"] = {"Authorization": f"Bearer {token}"}
        elif server_name in existing_headers:
            servers[server_name]["headers"] = existing_headers[server_name]
        auth_configured[server_name] = "headers" in servers[server_name]
    return template, auth_configured


def _render_template(path: Path, source_root: Path) -> str:
    rendered = path.read_text(encoding="utf-8").replace(PLACEHOLDER, str(source_root))
    if PLACEHOLDER in rendered:
        raise SystemExit(f"Unrendered placeholder remained in {path}")
    return rendered


def _agy_binding_block(skill_name: str, source_root: Path, target_skill_dir: Path | None = None) -> str:
    if skill_name == "paper-draw":
        skill_dir = target_skill_dir or (source_root / "skills" / "paper-draw")
        return (
            "> **Antigravity (AGY) Host Binding**: Manual-only (`/paper-draw`). Run skill-local scripts strictly from "
            f"`{skill_dir}/scripts/` via `run_command` (bootstrap `{skill_dir}/.venv` with `setup_env.sh`; never "
            "install globally). Dispatch Helpers/Planners/Artists via `invoke_subagent` (`TypeName=\"self\"`), "
            "Proofreaders via read-only `invoke_subagent`, continue turns with `send_message`, inspect 3x PNGs "
            "via `read_file`, and use `image-generator` for optional small white-background illustrations."
        )
    if skill_name == "docling":
        skill_dir = source_root / "skills" / "docling"
        return (
            "> **Antigravity (AGY) Host Binding**: Run `setup_env.sh`, `read_paper.py`, and `docling` via "
            "`run_command`; inspect extracted plots and page renders (`figures/*.png`, `pages/*.png`) visually "
            f"with `read_file`. Skill scripts and reference manuals live under `{skill_dir}`."
        )
    if skill_name == "research-search":
        return (
            "> **Antigravity (AGY) Host Binding**: Invoke these read-only MCP servers via `call_mcp_tool` using "
            "ServerNames `kvasir-agent_alphaxiv`, `kvasir-agent_paperswithcode`, and `kvasir-agent_huggingface`. "
            "Read each target tool's schema under `<appDataDir>/mcp/<serverName>/<toolName>.json` before its first "
            "call in a session."
        )
    if skill_name == "kvasir-agent":
        return (
            '> **Antigravity (AGY) Host Binding**: Invoke `ka_research_status`, `ka_experiment`, and `ka_evidence` '
            'via `call_mcp_tool(ServerName="kvasir-agent_core", ToolName=..., Arguments=...)`. '
            "Use Antigravity native tools (`read_file`, `write_file`, `edit_file`, `run_command`, `schedule`, "
            "`search_web`, plus optional `kvasir-agent_huggingface`, `kvasir-agent_paperswithcode`, and "
            "`kvasir-agent_alphaxiv` MCP servers) wherever the base instructions below mention Pi. "
            "If `ka_research_status` reports `not_initialized` and the user explicitly asks to initialize research "
            f"state, run `bash {source_root}/scripts/init_project.sh /absolute/project/path`."
        )
    extra_by_skill = {
        "delphi-idea-spark": (
            ' For hands-off top-level automation, launch `run_workflow(ScriptPath=opened["workflow_script_path"], '
            'Args=opened["workflow_args"], WaitMsBeforeAsync=0)` strictly from the top-level host conversation '
            "(never from a swarm worker; pass optional `model_tiers`/`seeds`/`stage` in `Args`)."
        ),
        "delphi-ponder-forge": (
            ' For hands-off top-level automation, launch `run_workflow(ScriptPath=opened["workflow_script_path"], '
            'Args=opened["workflow_args"], WaitMsBeforeAsync=0)` strictly from the top-level host conversation '
            "(never from a swarm worker; pass optional `model_tiers`/`max_waves`/`max_verify_rounds` in `Args`)."
        ),
        "delphi-gestalt-work": (
            ' For hands-off top-level automation (`async_collaboration`, `hard`, or `relay_climb`), launch '
            '`run_workflow(ScriptPath=opened["workflow_script_path"], Args=opened["workflow_args"], WaitMsBeforeAsync=0)` '
            "strictly from the top-level host conversation (never from a swarm worker) so the main chat stays free "
            "for `status`/`git-status`/`relay-status` checks, `directive`, and `set_phase` (`async_collaboration` "
            "returns collected deliverables for Main Agent integration & `finish`; manual `async_collaboration` "
            'workers use `TypeName="self"` or `define_subagent` with `EnableWriteTools=true`, `EnableMCPTools=true`, '
            "and the supplied `cli_command`)."
        ),
    }
    extra = extra_by_skill.get(skill_name, "")
    return (
        '> **Antigravity (AGY) Host Binding**: Invoke `[DELPHI]` (`ka_delphi`) via '
        '`call_mcp_tool(ServerName="kvasir-agent_core", ToolName="ka_delphi", Arguments=...)`. '
        "Map `[HOST]` operations to Antigravity native subagents: `invoke_subagent` (bind returned "
        "`conversationId` as `host_agent_id`), optional `define_subagent`, `send_message` for serial "
        "follow-ups or targeted messages, reactive wakeup (stop calling tools; never poll in a loop), "
        f"and `manage_subagents` for listing/cancellation.{extra} "
        "Full AGY tool mappings and CLI fallback: [AGY_HOSTS.md](../../references/AGY_HOSTS.md)."
    )


def _adapt_shared_skill(
    skill_name: str, src_path: Path, source_root: Path, target_skill_dir: Path | None = None
) -> str:
    """Package a shared root skills/<name>/SKILL.md for Antigravity without duplicating it in git."""
    text = src_path.read_text(encoding="utf-8")
    self_contained = skill_name in SELF_CONTAINED_SKILL_PAYLOADS

    def _rewrite_link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        if target == "../../delphi/HOSTS.md":
            return "[AGY_HOSTS.md](../../references/AGY_HOSTS.md)"
        if target.startswith(("http://", "https://", "file://", "customization://", "#")):
            return match.group(0)
        resolved = (src_path.parent / target).resolve()
        if not resolved.exists() or not resolved.is_relative_to(source_root):
            raise SystemExit(f"Shared skill {src_path} links to missing or external target: {target}")
        if self_contained and resolved.is_relative_to(src_path.parent.resolve()):
            return match.group(0)
        return f"[{label}](file://{resolved})"

    skill_dir_value = str(target_skill_dir) if (self_contained and target_skill_dir is not None) else str(src_path.parent.resolve())
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _rewrite_link, text).replace(
        "`delphi/gestalt-work/README.md`",
        f"[gestalt-work/README.md](file://{source_root / 'delphi/gestalt-work/README.md'})",
    ).replace("<SKILL_DIR>", skill_dir_value)

    binding = _agy_binding_block(skill_name, source_root, target_skill_dir=target_skill_dir)
    out: list[str] = []
    inserted = False
    in_frontmatter = False
    for idx, line in enumerate(text.splitlines()):
        out.append(line)
        if idx == 0 and line.strip() == "---":
            in_frontmatter = True
        elif in_frontmatter:
            in_frontmatter = line.strip() != "---"
        elif not inserted and line.startswith("# "):
            out.extend(["", binding])
            inserted = True
    if not inserted:
        raise SystemExit(f"Expected top-level '# ' heading in shared skill {src_path}")
    return "\n".join(out).rstrip() + "\n"


def _collect_packaged_skills(source_root: Path, skills_target_root: Path | None = None) -> list[tuple[str, str, str]]:
    packaged: list[tuple[str, str, str]] = []
    for name in SHARED_SKILL_NAMES:
        src = SHARED_SKILLS_SRC / name / "SKILL.md"
        if not src.is_file():
            raise SystemExit(f"Missing shared skill source: {src}")
        target_skill_dir = (skills_target_root / "skills" / name) if skills_target_root is not None else None
        kind = "self_contained_skill_bundle" if name in SELF_CONTAINED_SKILL_PAYLOADS else "packaged_from_root_skills"
        packaged.append((name, kind, _adapt_shared_skill(name, src, source_root, target_skill_dir=target_skill_dir)))
    for name in AGY_SPECIFIC_SKILL_NAMES:
        src = AGY_ONLY_SKILLS_SRC / name / "SKILL.md"
        if not src.is_file():
            raise SystemExit(f"Missing Antigravity-specific skill template: {src}")
        packaged.append((name, "agy_specific_template", _render_template(src, source_root)))
    return sorted(packaged, key=lambda item: item[0])


def _smoke_check(python_bin: str, plugin_dir: Path, source_root: Path) -> list[str]:
    script = str(plugin_dir / "bin" / "kvasir_mcp.py")
    env = {**os.environ, "KVASIR_SOURCE_ROOT": str(source_root), "PYTHONDONTWRITEBYTECODE": "1"}

    def _smoke(cmd: str) -> dict[str, Any]:
        proc = subprocess.run([python_bin, script, "--smoke", cmd], env=env, capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            raise SystemExit(f"MCP {cmd} smoke check failed: {(proc.stderr or proc.stdout).strip()}")
        return json.loads(proc.stdout)

    init_payload = _smoke("initialize")
    if init_payload.get("serverInfo", {}).get("name") != "kvasir-agent":
        raise SystemExit(f"Unexpected MCP serverInfo: {init_payload}")
    tools = [item["name"] for item in _smoke("tools/list").get("tools", [])]
    missing = sorted(EXPECTED_TOOLS - set(tools))
    if missing:
        raise SystemExit(f"MCP server missing expected tools: {missing}")
    return tools


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install or update Kvasir-agent for Antigravity (AGY).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  bash scripts/install_agy.sh /absolute/existing/research-project\n"
            "  bash scripts/install_agy.sh --global-skills\n"
            "  bash scripts/install_agy.sh --plugin-only\n"
        ),
    )
    parser.add_argument("project", nargs="?", help="Absolute path to an existing research project (writes skills to <project>/.agents/).")
    parser.add_argument(
        "--plugin-dir",
        default=os.environ.get("AGY_PLUGIN_DIR") or str(Path.home() / ".gemini/config/plugins/kvasir-agent"),
        help="Target Antigravity plugin directory (default: ~/.gemini/config/plugins/kvasir-agent).",
    )
    parser.add_argument("--global-skills", action="store_true", help="Bundle skills and AGY_HOSTS.md inside the plugin directory.")
    parser.add_argument("--plugin-only", action="store_true", help="Install or update only the MCP plugin bundle.")
    parser.add_argument(
        "--python",
        dest="python_bin",
        default=os.environ.get("KVASIR_PYTHON") or "python3",
        help="Python interpreter for dependency check and core MCP server (default: $KVASIR_PYTHON or python3).",
    )
    parser.add_argument("--skip-alphaxiv", action="store_true", help="Omit the alphaXiv MCP server from mcp_config.json.")
    parser.add_argument("--no-remote-mcp", action="store_true", help="Configure only the local core MCP server.")
    parser.add_argument("--no-hooks", action="store_true", help="Do not install Antigravity lifecycle hooks (removes hooks.json if present).")
    parser.add_argument("--setup-docling", action="store_true", help="Also create/update the isolated Docling uv environment.")
    parser.add_argument("--docling-env", default=None, help="Target directory for the isolated Docling uv env (used with --setup-docling).")
    parser.add_argument("--dry-run", action="store_true", help="Print planned actions without writing files.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output machine-readable JSON summary.")
    args = parser.parse_args(argv)

    if int(bool(args.project)) + int(bool(args.global_skills)) + int(bool(args.plugin_only)) != 1:
        parser.error("Specify exactly one of: /absolute/existing/project, --global-skills, or --plugin-only.")
    if args.project and (not Path(args.project).is_absolute() or not Path(args.project).is_dir()):
        parser.error(f"Project path must be an existing absolute directory: {args.project}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    resolved_python = _check_python(args.python_bin)

    source_root = SOURCE_ROOT.resolve()
    plugin_dir = Path(args.plugin_dir).expanduser().resolve()
    mcp_config_path = plugin_dir / "mcp_config.json"

    if args.project:
        skills_target_root, skills_scope = Path(args.project).resolve() / ".agents", "project"
    elif args.global_skills:
        skills_target_root, skills_scope = plugin_dir, "global_plugin"
    else:
        skills_target_root, skills_scope = None, "none"

    packaged_skills = _collect_packaged_skills(source_root, skills_target_root)

    mcp_config, auth_configured = _build_mcp_config(
        python_bin=resolved_python,
        source_root=source_root,
        existing_headers=_load_existing_headers(mcp_config_path),
        no_remote_mcp=args.no_remote_mcp,
        skip_alphaxiv=args.skip_alphaxiv,
    )

    docling_env: Path | None = None
    if args.setup_docling:
        if args.docling_env:
            docling_env = Path(args.docling_env).expanduser().resolve()
        elif args.project and (Path(args.project).resolve() / ".agents" / "envs" / "docling").is_dir():
            docling_env = Path(args.project).resolve() / ".agents" / "envs" / "docling"
        else:
            docling_env = Path(os.environ.get("KVASIR_DOCLING_ENV") or (Path.home() / ".cache/kvasir-agent/docling-env")).expanduser().resolve()

    installed_skills = [name for name, _, _ in packaged_skills] if skills_target_root else []
    summary: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "source_root": str(source_root),
        "python": resolved_python,
        "plugin_dir": str(plugin_dir),
        "plugin_install_name": plugin_dir.name,
        "mcp_servers": list(mcp_config["mcpServers"].keys()),
        "auth_headers_configured": auth_configured,
        "hooks_installed": not args.no_hooks,
        "skills_scope": skills_scope,
        "skills_target_root": str(skills_target_root) if skills_target_root else None,
        "skills": installed_skills,
        "skill_sources": {name: kind for name, kind, _ in packaged_skills} if skills_target_root else {},
        "docling_env": str(docling_env) if docling_env else None,
    }
    if args.dry_run:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    plugin_files: list[tuple[str, int]] = [
        ("plugin.json", 0o644),
        ("bin/kvasir_mcp.py", 0o755),
        ("bin/cycle_store.py", 0o644),
        ("bin/cycle_workflow.wf", 0o644),
        ("bin/cycle_workflow.py", 0o644),
        ("bin/kvasir_hook.py", 0o755),
    ]
    if not args.no_hooks:
        plugin_files.append(("hooks.json", 0o644))
    for rel, mode in plugin_files:
        _atomic_write(plugin_dir / rel, (PLUGIN_SRC / rel).read_text(encoding="utf-8"), mode)
    if args.no_hooks:
        (plugin_dir / "hooks.json").unlink(missing_ok=True)
    _atomic_write(mcp_config_path, json.dumps(mcp_config, indent=2, ensure_ascii=False) + "\n", 0o600)

    if skills_target_root is not None:
        _atomic_write(skills_target_root / "references" / "AGY_HOSTS.md", _render_template(REF_SRC, source_root), 0o644)
        for name, _, rendered in packaged_skills:
            dst_skill_dir = skills_target_root / "skills" / name
            if name in SELF_CONTAINED_SKILL_PAYLOADS:
                subdirs, extra_files = SELF_CONTAINED_SKILL_PAYLOADS[name]
                _sync_skill_payload(SHARED_SKILLS_SRC / name, dst_skill_dir, subdirs, extra_files)
            _atomic_write(dst_skill_dir / "SKILL.md", rendered, 0o644)

    summary["tools"] = _smoke_check(resolved_python, plugin_dir, source_root)
    if docling_env is not None:
        setup_proc = subprocess.run(
            ["bash", str(source_root / "skills" / "docling" / "scripts" / "setup_env.sh"), str(docling_env)],
            capture_output=True,
            text=True,
        )
        if setup_proc.returncode != 0:
            raise SystemExit(f"Docling environment setup failed: {(setup_proc.stderr or setup_proc.stdout).strip()}")
    if args.as_json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    print(f"Installed Kvasir-agent Antigravity plugin at: {plugin_dir}")
    print(f"  MCP servers: {', '.join(summary['mcp_servers'])}")
    print(f"  Lifecycle hooks: {'enabled (hooks.json)' if summary['hooks_installed'] else 'disabled (--no-hooks)'}")
    print(f"  Core tools verified ({len(summary['tools'])}): {', '.join(summary['tools'])}")
    if skills_target_root is not None:
        print(f"Installed {len(installed_skills)} AGY skills ({skills_scope}) at: {skills_target_root}")
        print(f"  Skills: {', '.join(installed_skills)}")
        print(f"  Host contract: {skills_target_root / 'references' / 'AGY_HOSTS.md'}")
    if docling_env is not None:
        print(f"Prepared isolated Docling uv environment at: {docling_env}")
    print(
        f"Next: ensure the plugin is enabled in Antigravity Customizations (customization://{plugin_dir.name}). "
        "Research state (<project>/Kvasir-agent/research.yaml) is NOT auto-initialized; run scripts/init_project.sh only when requested."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
