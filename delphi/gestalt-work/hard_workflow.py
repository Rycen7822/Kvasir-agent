"""Zero-LLM-Parent deterministic fleet supervisor for Gestalt-Work hard mode.

Loaded by `hard_workflow.wf` inside Antigravity's `run_workflow` runtime (and
directly importable as standard Python for verification). Uses ONLY Python
standard library modules and invokes `<kvasir_root>/delphi/cli.py` via async
subprocesses so no `delphi.*` local imports are required inside `run_workflow`.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import time
from typing import Any, Callable
import uuid


WORKER_RETIRE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "outcome": {
            "type": "string",
            "enum": ["completed_slice", "no_work", "blocked", "handoff"],
        },
        "completed_task_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
        "merged_commits": {
            "type": "array",
            "items": {"type": "string"},
        },
        "summary": {"type": "string"},
    },
    "required": ["outcome", "completed_task_ids", "merged_commits", "summary"],
}

TERMINAL_WORKER_STATES = frozenset({"ended", "failed", "cancelled", "not_started"})
MAX_CONSECUTIVE_FAILURES = 2
DEFAULT_STAGGER_SLICE_SECONDS = 1.0
DEFAULT_PAUSE_POLL_SECONDS = 5.0
_SLOT_AGENT_RE = re.compile(r"^s(\d+)-g(\d+)$")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _parse_json_stdout(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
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
    plugin_dir = Path(os.environ.get("AGY_PLUGIN_DIR") or (Path.home() / ".gemini/config/plugins/kvasir-agent")).expanduser()
    cfg_path = plugin_dir / "mcp_config.json"
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        cmd = ((data.get("mcpServers") or {}).get("core") or {}).get("command")
        return str(cmd).strip() if isinstance(cmd, str) and cmd.strip() else None
    except (OSError, ValueError, AttributeError):
        return None


async def _resolve_python_bin(args: dict[str, Any]) -> str:
    """Choose a Python interpreter that can run `delphi/cli.py` (needs jsonschema + yaml).

    Antigravity's `run_workflow` runs inside an isolated bundled Python without
    third-party packages, so we probe `args['python']`, `KVASIR_PYTHON`,
    `sys.executable`, the installed AGY plugin's configured interpreter, and
    `python3` on PATH.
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
        resolved = shutil.which(item.strip()) if os.sep not in item.strip() else item.strip()
        if not resolved:
            continue
        try:
            key = str(Path(resolved).expanduser().resolve())
        except OSError:
            key = resolved
        if key not in seen and Path(resolved).is_file():
            seen.add(key)
            candidates.append(resolved)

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


class CliBridge:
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
        return _parse_json_stdout(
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

    async def release_abandoned(self, owner_agent_id: str) -> dict[str, Any]:
        return await self.call(
            "update",
            payload={
                "op": "release_abandoned",
                "agent_id": "parent",
                "owner_agent_id": owner_agent_id,
            },
        )

    async def finish(self, file_path: str | Path, *, status: str = "completed", reason: str = "") -> dict[str, Any]:
        payload = {"reason": reason} if status != "completed" else None
        return await self.call("finish", file_path=str(file_path), status=status, payload=payload)

    async def worktree_create(self, agent_id: str) -> dict[str, Any]:
        return await self._exec(
            [
                "worktree",
                "create",
                "--project",
                str(self.project),
                "--run-id",
                self.run_id,
                "--agent-id",
                agent_id,
            ],
            timeout=180.0,
        )

    async def worktree_cleanup(self, agent_id: str) -> dict[str, Any]:
        return await self._exec(
            [
                "worktree",
                "cleanup",
                "--project",
                str(self.project),
                "--run-id",
                self.run_id,
                "--agent-id",
                agent_id,
            ],
            timeout=180.0,
        )

    async def git_status(self) -> dict[str, Any]:
        return await self._exec(
            [
                "git-status",
                "--project",
                str(self.project),
                "--run-id",
                self.run_id,
            ],
            timeout=120.0,
        )

    def merge_command(self, agent_id: str, repo_dir: str, verify_cmd: str | None = None) -> str:
        parts = [
            self.python_bin,
            str(self.cli_path),
            "--state-dir",
            str(self.state_dir),
            "gestalt-work",
            "merge",
            "--project",
            str(self.project),
            "--run-id",
            self.run_id,
            "--agent-id",
            agent_id,
            "--repo-dir",
            repo_dir,
            "--task-id",
            "TASK_ID",
        ]
        if verify_cmd:
            parts.extend(["--verify-cmd", verify_cmd])
        return " ".join(shlex.quote(p) for p in parts)


def _format_directives(directives: list[dict[str, Any]]) -> str:
    if not directives:
        return "- (none)"
    return "\n".join(
        f"- [{str(item.get('priority', 'normal')).upper()}] ({item.get('directive_id', '')}) {item.get('body', '')}"
        for item in directives
    )


def build_worker_prompt(
    prep: dict[str, Any],
    status_view: dict[str, Any],
    *,
    bridge: CliBridge,
    slot_idx: int,
    gen: int,
    repo_dir: str,
    workspace_mode: str,
    verify_cmd: str | None,
    integration_branch: str | None,
) -> str:
    """Combine prepared Gestalt-Work instructions with runtime slot/workspace/retire bindings."""
    agent_id = str(prep["agent_id"])
    phase_now = str(status_view.get("phase", "exploring"))
    directives = status_view.get("active_directives") or []
    gen_stats = status_view.get("generation_stats") or {}
    ready_ids = status_view.get("ready_task_ids") or []
    open_sugs = status_view.get("open_suggestions") or []

    cli_cmd = prep.get("cli_command") or []
    cli_cmd_str = " ".join(shlex.quote(str(x)) for x in cli_cmd) if cli_cmd else ""
    cli_call_path = prep.get("cli_call_path") or ""

    if workspace_mode == "git":
        branch = integration_branch or f"gestalt/{bridge.run_id}"
        merge_cmd = bridge.merge_command(agent_id, repo_dir, verify_cmd=verify_cmd)
        verify_line = f"- Configured `verify_cmd`: `{verify_cmd}`\n" if verify_cmd else ""
        ws_block = (
            f"- Mode: `git` | Integration branch: `{branch}`\n"
            f"- Isolated worktree (`repo_dir`): `{repo_dir}`\n"
            f"- **NEVER** modify `{bridge.project}` directly; perform all edits, tests, and commits inside `{repo_dir}`.\n"
            f"{verify_line}"
            f"- **REQUIRED Git merge command** (run after committing in `{repo_dir}`; replace `TASK_ID` or omit `--task-id`):\n"
            f"  ```bash\n  {merge_cmd}\n  ```\n"
            f"- If `merge` returns `needs_rebase: true`, run `git fetch origin && git rebase origin/{branch}`, "
            "resolve conflicts, re-run verification tests, and re-run `merge`. Pass the returned `commit` SHA as `merge_commit` in `op=\"done\"`."
        )
    else:
        ws_block = (
            "- Mode: `files`\n"
            f"- Private workspace (`repo_dir`): `{repo_dir}`\n"
            f"- **NEVER** modify `{bridge.project}` directly; write deliverables inside `{repo_dir}` and snapshot stable files via `paths`."
        )

    schema_hint = (
        '{"outcome": "completed_slice|no_work|blocked|handoff", '
        '"completed_task_ids": ["task_..."], "merged_commits": ["<sha>"], "summary": "..."}'
    )
    base_instructions = str(prep.get("instructions") or "").rstrip()
    runtime_section = (
        f"\n\n## Runtime Execution Binding (Slot {slot_idx} · Gen {gen} · `{agent_id}`)\n\n"
        f"### Live Board Snapshot\n"
        f"- Current `phase`: `{phase_now}`\n"
        f"- Progress: completed={gen_stats.get('completed_tasks', 0)}, open={gen_stats.get('open_tasks', 0)}, "
        f"ready={len(ready_ids)} ({', '.join(ready_ids[:8]) if ready_ids else 'none'}), "
        f"open_suggestions={len(open_sugs)}\n"
        f"- Pinned active directives:\n{_format_directives(directives)}\n\n"
        f"### Workspace & Integration Binding\n{ws_block}\n\n"
        f"### Board Tool Access\n"
        f"- For board `status` / `update`, use `ka_delphi` MCP (`call_mcp_tool(ServerName=\"kvasir-agent_core\", ToolName=\"ka_delphi\", ...)`) "
        f"OR the CLI fallback by editing `{cli_call_path}` and running `{cli_cmd_str}`.\n"
        f"- Always pass `{{\"agent_id\": \"{agent_id}\"}}` on `status` reads to receive compact `alerts`.\n"
        + ("- For Git merges, you **MUST** use the `delphi/cli.py ... gestalt-work merge` command above.\n" if workspace_mode == "git" else "")
        + "\n### Mandatory Exit Sequence\n"
        "1. Complete (`op=\"done\"` with concrete observed evidence) or release (`op=\"release\"`) EVERY claimed task.\n"
        "2. Call `op=\"retire\"` on the board with `outcome` (`completed_slice | no_work | blocked | handoff`) and a concise `summary`.\n"
        f"3. Call the AGY `finish` tool with a JSON object matching `{schema_hint}`.\n"
    )
    return base_instructions + runtime_section


def _load_index_json(index_path: str | None) -> dict[str, Any]:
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


def build_reviewer_prompt(
    *,
    goal: str,
    status_view: dict[str, Any],
    index_data: dict[str, Any],
    git_info: dict[str, Any] | None,
    project: Path,
    run_id: str,
    workspace_mode: str,
) -> str:
    """Build a strictly read-only independent reviewer prompt for landing."""
    gen_stats = status_view.get("generation_stats") or {}
    tasks = index_data.get("tasks") or status_view.get("tasks") or []
    publications = index_data.get("publications") or []
    directives = status_view.get("active_directives") or []
    open_sugs = status_view.get("open_suggestions") or []

    done_tasks = [t for t in tasks if t.get("state") == "done"]
    open_tasks = [t for t in tasks if t.get("state") != "done"]
    notable_pubs = [p for p in publications if p.get("kind") in {"DONE", "FAIL", "BLOCKED", "SUGGESTION"}][-25:]

    lines = [
        f"# Independent Landing Review (READ-ONLY) — Gestalt-Work `{run_id}`",
        "",
        "You are an independent read-only Reviewer. **Do NOT edit any files, commit, push, or modify SQLite state.**",
        "Inspect the delivered state and return a concise Markdown review via the `finish` tool (`schema: string`).",
        "",
        f"## Goal\n{goal}",
        "",
        f"## Summary Stats\n- Project: `{project}`\n- Workspace mode: `{workspace_mode}`\n"
        f"- Phase: `{status_view.get('phase', 'exploring')}`\n"
        f"- Generations prepared: {gen_stats.get('total_prepared', 0)}/{gen_stats.get('max_total_workers', 0)}\n"
        f"- Tasks: {gen_stats.get('completed_tasks', 0)} done, {gen_stats.get('open_tasks', 0)} open\n"
        f"- Open suggestions: {len(open_sugs)}",
        "",
        f"## Active Directives\n{_format_directives(directives)}",
    ]

    if workspace_mode == "git" and git_info:
        repo = git_info.get("integration_repo", "")
        branch = git_info.get("integration_branch", f"gestalt/{run_id}")
        base = git_info.get("base_commit", "")
        head = git_info.get("head_commit", "")
        commits = git_info.get("recent_commits") or []
        commit_lines = "\n".join(
            f"- `{c.get('short', '')}` ({c.get('author', '')}): {c.get('subject', '')}"
            for c in commits[:15]
        ) or "- (no new commits)"
        lines.extend(
            [
                "",
                "## Git Integration State (Read-Only Inspection Allowed)",
                f"- Integration repo: `{repo}`",
                f"- Branch: `{branch}` (`{base[:12]}`..`{head[:12]}`, commits={git_info.get('commit_count', 0)})",
                f"- Inspect diffs read-only via: `git -C {shlex.quote(str(repo))} diff {shlex.quote(str(base))}..{shlex.quote(str(head))}`",
                "### Recent Commits",
                commit_lines,
                "### Diff Stat",
                "```text",
                str(git_info.get("diff_stat") or "(empty diff)"),
                "```",
            ]
        )

    done_lines = "\n".join(
        f"- `{t.get('task_id')}` **{t.get('title')}** (owner=`{t.get('owner')}`, commit=`{(t.get('merge_commit') or '-')[:12]}`)"
        for t in done_tasks[:30]
    ) or "- (none)"
    open_lines = "\n".join(
        f"- `{t.get('task_id')}` [{t.get('state')}] **{t.get('title')}** (owner=`{t.get('owner') or '-'}`)"
        for t in open_tasks[:30]
    ) or "- (none)"
    pub_lines = "\n".join(
        f"- [{p.get('kind')}] `{p.get('agent_id')}` (task=`{p.get('task_id') or p.get('target_task_id') or '-'}`): "
        f"{str(p.get('summary') or '')[:220]}"
        for p in notable_pubs
    ) or "- (none)"

    lines.extend(
        [
            "",
            f"## Completed Tasks ({len(done_tasks)})\n{done_lines}",
            "",
            f"## Remaining Open Tasks ({len(open_tasks)})\n{open_lines}",
            "",
            f"## Recent Key Publications ({len(notable_pubs)})\n{pub_lines}",
            "",
            "## Review Output Required",
            "Return concise Markdown with four short subsections: "
            "**Goal Alignment**, **Verification & Quality Gaps**, **Unresolved Risks/Blockers**, and **Merge Recommendation**.",
        ]
    )
    return "\n".join(lines)


def render_hard_final_md(
    *,
    run_id: str,
    goal: str,
    workspace_mode: str,
    final_phase: str,
    finish_status: str,
    finish_reason: str,
    status_view: dict[str, Any],
    index_data: dict[str, Any],
    git_info: dict[str, Any] | None,
    slot_results: list[dict[str, Any]],
    review_markdown: str | None,
) -> str:
    """Render deterministic `<run_dir>/hard_final.md` landing report."""
    gen_stats = status_view.get("generation_stats") or {}
    tasks = index_data.get("tasks") or status_view.get("tasks") or []
    workers = index_data.get("workers") or status_view.get("workers") or []
    publications = index_data.get("publications") or []
    directives = index_data.get("directives") or status_view.get("active_directives") or []
    open_suggestions = status_view.get("open_suggestions") or []

    pub_by_id = {p["publication_id"]: p for p in publications if isinstance(p, dict) and p.get("publication_id")}
    done_tasks = [t for t in tasks if t.get("state") == "done"]
    open_tasks = [t for t in tasks if t.get("state") != "done"]
    blocked_pubs = [p for p in publications if p.get("kind") == "BLOCKED"]
    fail_pubs = [p for p in publications if p.get("kind") == "FAIL"]

    lines = [
        f"# Gestalt-Work Hard Mode Final Report (`{run_id}`)",
        "",
        "## Overview",
        f"- **Goal**: {goal}",
        "- **Mode**: `hard` (zero-LLM-parent autonomous fleet)",
        f"- **Workspace Mode**: `{workspace_mode}`",
        f"- **Final Phase**: `{final_phase}`",
        f"- **Run Outcome**: `{finish_status}`" + (f" — {finish_reason}" if finish_reason else ""),
        "",
        "## Fleet & Generation Stats",
        f"- **Configured Slots**: {gen_stats.get('worker_count', status_view.get('worker_count', 0))}",
        f"- **Generations Prepared**: {gen_stats.get('total_prepared', len(workers))} / {gen_stats.get('max_total_workers', 0)}",
        f"- **Tasks**: {gen_stats.get('completed_tasks', len(done_tasks))} completed, {gen_stats.get('open_tasks', len(open_tasks))} open",
        f"- **Merged Commits**: {gen_stats.get('merged_commits', 0)}",
        f"- **Open Suggestions**: {len(open_suggestions)}",
        "",
        "### Slot Summary",
        "| Slot | Generations | Failed | Stop Reason |",
        "| ---: | ---: | ---: | --- |",
    ]
    for slot in sorted(slot_results, key=lambda item: int(item.get("slot", 0))):
        reason = str(slot.get("stop_reason", "-"))
        if slot.get("error"):
            reason = f"{reason}: {str(slot['error'])[:120]}"
        lines.append(
            f"| {slot.get('slot', '-')} | {slot.get('generations', 0)} | "
            f"{slot.get('failed_generations', 0)} | {reason} |"
        )

    if workers:
        lines.extend(
            [
                "",
                "### Worker Generations",
                "| Agent | Slot | Gen | Status | Retired Reason | Tasks Done |",
                "| --- | ---: | ---: | --- | --- | ---: |",
            ]
        )
        for w in workers:
            lines.append(
                f"| `{w.get('agent_id', '-')}` | {w.get('ordinal', '-')} | {w.get('generation', 1)} | "
                f"`{w.get('status', '-')}` | `{w.get('retired_reason') or '-'}` | {w.get('tasks_completed', 0)} |"
            )

    if workspace_mode == "git":
        lines.extend(["", "## Git Integration Progress"])
        if git_info and git_info.get("integration_branch"):
            repo = str(git_info.get("integration_repo", ""))
            branch = str(git_info.get("integration_branch", f"gestalt/{run_id}"))
            base_commit = str(git_info.get("base_commit", ""))
            head_commit = str(git_info.get("head_commit", ""))
            commit_count = int(git_info.get("commit_count", 0))
            recent_commits = git_info.get("recent_commits") or []
            diff_stat = str(git_info.get("diff_stat") or "").strip()

            lines.extend(
                [
                    f"- **Integration Repo**: `{repo}`",
                    f"- **Integration Branch**: `{branch}`",
                    f"- **Base Commit**: `{base_commit}`",
                    f"- **Head Commit**: `{head_commit}`",
                    f"- **Commit Count**: {commit_count}",
                    "",
                    "### Recent Commits",
                ]
            )
            if recent_commits:
                for commit in recent_commits:
                    lines.append(
                        f"- `{commit.get('short', '')}` ({commit.get('author', '')}, {commit.get('timestamp', '')}): "
                        f"{commit.get('subject', '')}"
                    )
            else:
                lines.append("- (no new commits merged beyond base)")

            lines.extend(
                [
                    "",
                    "### Diff Stat",
                    "```text",
                    diff_stat or "(no changes)",
                    "```",
                    "",
                    "### Manual Integration Commands (Run in Project Workspace After Review)",
                    "```bash",
                    f"git fetch {shlex.quote(repo)} {shlex.quote(f'refs/heads/{branch}:refs/heads/{branch}')}",
                    f"git diff HEAD..{shlex.quote(branch)}",
                    f"git merge {shlex.quote(branch)}",
                    "```",
                ]
            )
        else:
            lines.append("- Git progress summary unavailable.")

    lines.extend(["", f"## Completed Tasks ({len(done_tasks)})"])
    if done_tasks:
        for task in done_tasks:
            pub = pub_by_id.get(task.get("publication_id")) or {}
            summary = str(pub.get("summary") or "").strip()
            commit = task.get("merge_commit") or ""
            commit_tag = f", commit `{commit[:12]}`" if commit else ""
            summary_tail = f" — {summary[:260]}" if summary else ""
            lines.append(
                f"- **{task.get('title', '')}** (`{task.get('task_id', '')}`, owner `{task.get('owner') or '-'}`{commit_tag}){summary_tail}"
            )
    else:
        lines.append("- (none)")

    lines.extend(["", f"## Remaining Open Tasks ({len(open_tasks)})"])
    if open_tasks:
        for task in open_tasks:
            missing = task.get("missing_inputs") or []
            missing_tail = (
                f", waiting on {', '.join(m.get('task_id', '') for m in missing)}"
                if missing
                else ""
            )
            lines.append(
                f"- [{task.get('state', 'queued')}] **{task.get('title', '')}** "
                f"(`{task.get('task_id', '')}`, owner `{task.get('owner') or '-'}`{missing_tail})"
            )
    else:
        lines.append("- (none)")

    lines.extend(["", f"## Open Suggestions ({len(open_suggestions)})"])
    if open_suggestions:
        for sug in open_suggestions:
            target = sug.get("target_task_id") or sug.get("target_agent_id") or "general"
            evidence = str(sug.get("evidence") or "").strip()
            ev_tail = f" | evidence: {evidence[:180]}" if evidence else ""
            lines.append(
                f"- `{sug.get('publication_id', '')}` from `{sug.get('from', sug.get('agent_id', ''))}` "
                f"(target `{target}`): {str(sug.get('summary') or '')[:240]}{ev_tail}"
            )
    else:
        lines.append("- (none)")

    lines.extend(["", f"## Directives ({len(directives)})"])
    if directives:
        for item in directives:
            status_tag = item.get("status", "active")
            priority = str(item.get("priority", "normal")).upper()
            lines.append(f"- [{priority} / {status_tag}] (`{item.get('directive_id', '')}`) {item.get('body', '')}")
    else:
        lines.append("- (none)")

    lines.extend(["", f"## Blocked Items & Key Failures (blocked={len(blocked_pubs)}, fail={len(fail_pubs)})"])
    if blocked_pubs or fail_pubs:
        for pub in blocked_pubs:
            lines.append(
                f"- [BLOCKED] `{pub.get('agent_id', '')}` (task `{pub.get('task_id') or '-'}`): "
                f"{str(pub.get('summary') or '')[:260]}"
            )
        for pub in fail_pubs:
            lines.append(
                f"- [FAIL] `{pub.get('agent_id', '')}` (task `{pub.get('task_id') or '-'}`): "
                f"{str(pub.get('summary') or '')[:260]}"
            )
    else:
        lines.append("- (none)")

    if review_markdown is not None:
        lines.extend(["", "## Independent Landing Review", review_markdown.strip() or "(empty review)"])

    return "\n".join(lines).rstrip() + "\n"


def _initial_slot_generations(workers: list[dict[str, Any]]) -> dict[int, int]:
    gen_by_slot: dict[int, int] = {}
    for worker in workers:
        match = _SLOT_AGENT_RE.match(str(worker.get("agent_id") or ""))
        if match:
            slot_idx, gen = int(match.group(1)), int(match.group(2))
            if gen > gen_by_slot.get(slot_idx, 0):
                gen_by_slot[slot_idx] = gen
    return gen_by_slot


def _find_worker_row(status_view: dict[str, Any], agent_id: str) -> dict[str, Any] | None:
    for worker in status_view.get("workers") or []:
        if worker.get("agent_id") == agent_id:
            return worker
    return None


async def run_hard_workflow(
    args: dict[str, Any],
    *,
    agent: Callable[..., Any],
    phase: Callable[[str], Any],
    log: Callable[..., Any],
    conversation_id: str,
    step_index: Any,
    stagger_slice_seconds: float = DEFAULT_STAGGER_SLICE_SECONDS,
    pause_poll_seconds: float = DEFAULT_PAUSE_POLL_SECONDS,
) -> dict[str, Any]:
    """Execute the deterministic Gestalt-Work hard-mode autonomous fleet."""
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

    python_bin = await _resolve_python_bin(args)

    with tempfile.TemporaryDirectory(prefix=f"gestalt_wf_{run_id[:16]}_") as tmp_root:
        bridge = CliBridge(
            kvasir_root=kvasir_root,
            project=project,
            run_id=run_id,
            state_dir=state_dir,
            tmp_dir=Path(tmp_root),
            python_bin=python_bin,
        )

        init_status = await bridge.status()
        if not init_status.get("ok"):
            raise RuntimeError(f"Failed to read initial run status for {run_id}: {init_status.get('error')}")
        if init_status.get("mode") != "hard":
            raise RuntimeError(f"Run {run_id} is mode={init_status.get('mode')!r}; expected mode='hard'")

        worker_count = int(init_status["worker_count"])
        config = init_status.get("config") or {}
        max_total_workers = int(config.get("max_total_workers", min(32, worker_count * 4)))
        stagger_seconds = int(config.get("stagger_seconds", 20))
        quick_retire_seconds = int(config.get("quick_retire_seconds", 300))
        workspace_mode = str(config.get("workspace_mode", "files"))
        verify_cmd = config.get("verify_cmd")
        reviewer_on_landing = bool(config.get("reviewer_on_landing", False))
        integration_branch = config.get("integration_branch")
        initial_gen_by_slot = _initial_slot_generations(init_status.get("workers") or [])

        async def slot_loop(slot_idx: int) -> dict[str, Any]:
            if slot_idx > 1 and stagger_seconds > 0:
                total_slices = stagger_seconds * (slot_idx - 1)
                for _ in range(total_slices):
                    st_wait = await bridge.status()
                    if st_wait.get("ok"):
                        if st_wait.get("status") != "active":
                            return {
                                "slot": slot_idx,
                                "generations": 0,
                                "failed_generations": 0,
                                "stop_reason": "run_not_active",
                            }
                        wait_phase = st_wait.get("phase", "exploring")
                        if wait_phase == "stopping":
                            return {
                                "slot": slot_idx,
                                "generations": 0,
                                "failed_generations": 0,
                                "stop_reason": "stopping",
                            }
                        if wait_phase == "landing":
                            return {
                                "slot": slot_idx,
                                "generations": 0,
                                "failed_generations": 0,
                                "stop_reason": "landing",
                            }
                    await asyncio.sleep(stagger_slice_seconds)

            prev_agent_id: str | None = None
            gen = initial_gen_by_slot.get(slot_idx, 0)
            generations_run = 0
            failed_generations = 0
            consecutive_failures = 0
            stop_reason = "completed"

            while True:
                st = await bridge.status()
                if not st.get("ok"):
                    consecutive_failures += 1
                    log(f"[slot {slot_idx}] status read failed ({consecutive_failures}): {st.get('error')}")
                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        stop_reason = "status_error"
                        break
                    await asyncio.sleep(min(pause_poll_seconds, 2.0))
                    continue

                if st.get("status") != "active":
                    stop_reason = "run_not_active"
                    break

                cur_phase = str(st.get("phase", "exploring"))
                if cur_phase == "stopping":
                    stop_reason = "stopping"
                    break
                if cur_phase == "paused":
                    await asyncio.sleep(pause_poll_seconds)
                    continue
                if cur_phase == "landing":
                    stop_reason = "landing"
                    break

                gen_stats = st.get("generation_stats") or {}
                if int(gen_stats.get("total_prepared", 0)) >= max_total_workers:
                    stop_reason = "budget_exhausted"
                    break

                gen += 1
                agent_id = f"s{slot_idx}-g{gen}"
                prep = await bridge.prepare(agent_id, followup_of=prev_agent_id)
                if not prep.get("ok"):
                    log(f"[slot {slot_idx}] prepare({agent_id}) stopped gracefully: {prep.get('error')}")
                    stop_reason = "prepare_stopped"
                    break

                started = False
                recorded_terminal = False
                worktree_created = False
                had_exception = False
                outcome = "failed"
                repo_dir = str(prep["workspace"])
                started_at = time.monotonic()

                try:
                    if workspace_mode == "git":
                        wt = await bridge.worktree_create(agent_id)
                        if not wt.get("ok"):
                            raise RuntimeError(f"worktree create failed: {wt.get('error', 'unknown error')}")
                        worktree_created = True
                        repo_dir = str(wt["repo_dir"])

                    host_agent_id = f"wf:{conversation_id}:{step_index}:{agent_id}"[:1024]
                    rec = await bridge.record(agent_id, "started", host_agent_id=host_agent_id)
                    if not rec.get("ok"):
                        raise RuntimeError(f"record(started) failed: {rec.get('error', 'unknown error')}")
                    started = True
                    started_at = time.monotonic()

                    prompt = build_worker_prompt(
                        prep,
                        st,
                        bridge=bridge,
                        slot_idx=slot_idx,
                        gen=gen,
                        repo_dir=repo_dir,
                        workspace_mode=workspace_mode,
                        verify_cmd=verify_cmd,
                        integration_branch=integration_branch,
                    )
                    worker_agent = agent(
                        prompt=prompt,
                        schema=WORKER_RETIRE_SCHEMA,
                        role=f"Gestalt S{slot_idx}·G{gen}",
                        type_name="self",
                        workspace="inherit",
                        model=model,
                    )
                    res = await worker_agent
                    worker_conv_id = getattr(worker_agent, "conversation_id", None)
                    if isinstance(res, dict):
                        outcome = str(res.get("outcome") or "completed_slice")
                        done_ids = [str(x) for x in (res.get("completed_task_ids") or []) if isinstance(x, str)]
                        commits = [str(x) for x in (res.get("merged_commits") or []) if isinstance(x, str)]
                    else:
                        outcome, done_ids, commits = "completed_slice", [], []

                    await bridge.record(agent_id, "ended")
                    recorded_terminal = True
                    log(
                        f"[{agent_id}] ended outcome={outcome} tasks={len(done_ids)} "
                        f"commits={len(commits)} conv={worker_conv_id or '-'}"
                    )
                except asyncio.CancelledError:
                    had_exception = True
                    failed_generations += 1
                    if not recorded_terminal:
                        await bridge.record(agent_id, "cancelled" if started else "not_started")
                        recorded_terminal = True
                    raise
                except Exception as exc:
                    had_exception = True
                    failed_generations += 1
                    log(f"[{agent_id}] generation failed (isolated): {str(exc)[:300]}")
                    if not recorded_terminal:
                        await bridge.record(agent_id, "failed" if started else "not_started")
                        recorded_terminal = True
                finally:
                    if not recorded_terminal:
                        await bridge.record(agent_id, "failed" if started else "not_started")
                        recorded_terminal = True
                    if started:
                        rel = await bridge.release_abandoned(agent_id)
                        if rel.get("ok") and rel.get("released_task_ids"):
                            log(f"[{agent_id}] released orphaned claims: {rel['released_task_ids']}")
                    if workspace_mode == "git" and worktree_created:
                        cln = await bridge.worktree_cleanup(agent_id)
                        if cln.get("ok") and cln.get("archived_patch"):
                            log(f"[{agent_id}] archived uncommitted diff: {cln['archived_patch']}")

                elapsed = time.monotonic() - started_at
                generations_run += 1
                if started:
                    prev_agent_id = agent_id

                post = await bridge.status()
                worker_row = _find_worker_row(post, agent_id) if post.get("ok") else None
                db_tasks_completed = int((worker_row or {}).get("tasks_completed", 0))

                if had_exception:
                    if db_tasks_completed > 0:
                        consecutive_failures = 0
                    else:
                        consecutive_failures += 1
                        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                            log(
                                f"[slot {slot_idx}] closing slot after {consecutive_failures} "
                                "consecutive failed generations"
                            )
                            stop_reason = "consecutive_failures"
                            break
                else:
                    consecutive_failures = 0
                    if (
                        post.get("ok")
                        and outcome == "no_work"
                        and db_tasks_completed == 0
                        and elapsed < quick_retire_seconds
                        and not post.get("ready_task_ids")
                        and not post.get("open_suggestions")
                        and not post.get("tasks_has_more")
                    ):
                        log(
                            f"[slot {slot_idx}] quick-retire ({elapsed:.1f}s < {quick_retire_seconds}s, "
                            "no work left); closing slot"
                        )
                        stop_reason = "quick_retire"
                        break

            return {
                "slot": slot_idx,
                "generations": generations_run,
                "failed_generations": failed_generations,
                "stop_reason": stop_reason,
            }

        phase("Autonomous Fleet")
        log(
            f"Starting Gestalt-Work hard fleet run={run_id} slots={worker_count} "
            f"max_gens={max_total_workers} workspace_mode={workspace_mode} "
            f"stagger={stagger_seconds}s quick_retire={quick_retire_seconds}s"
        )
        raw_results = await asyncio.gather(
            *[slot_loop(i) for i in range(1, worker_count + 1)],
            return_exceptions=True,
        )
        slot_results: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_results, start=1):
            if isinstance(item, BaseException):
                log(f"[slot {idx}] slot exited with isolated exception: {str(item)[:300]}")
                slot_results.append(
                    {
                        "slot": idx,
                        "generations": 0,
                        "failed_generations": 1,
                        "stop_reason": "slot_exception",
                        "error": str(item)[:300],
                    }
                )
            else:
                slot_results.append(item)

        phase("Landing & Summary")
        final_status = await bridge.status()
        if not final_status.get("ok"):
            raise RuntimeError(f"Failed to read final status for {run_id}: {final_status.get('error')}")

        # Defense-in-depth: ensure no prepared/running workers block finish().
        if final_status.get("status") == "active":
            cleaned_any = False
            for worker in final_status.get("workers") or []:
                w_status = worker.get("status")
                w_id = worker.get("agent_id")
                if w_id and w_status in {"prepared", "running"}:
                    await bridge.record(w_id, "failed" if w_status == "running" else "not_started")
                    if w_status == "running":
                        await bridge.release_abandoned(w_id)
                    cleaned_any = True
            if cleaned_any:
                refreshed = await bridge.status()
                if refreshed.get("ok"):
                    final_status = refreshed

        index_data = _load_index_json(final_status.get("index_path"))
        goal = str((index_data.get("run") or {}).get("goal") or "(goal unavailable)")

        git_info: dict[str, Any] | None = None
        if workspace_mode == "git":
            git_resp = await bridge.git_status()
            if git_resp.get("ok"):
                git_info = git_resp
            elif isinstance(final_status.get("git_progress"), dict):
                git_info = final_status["git_progress"]

        final_phase = str(final_status.get("phase", "exploring"))
        review_markdown: str | None = None
        if reviewer_on_landing:
            if final_phase == "stopping":
                review_markdown = "_Independent landing reviewer skipped because run phase is `stopping`._"
                log("Skipping landing reviewer (phase=stopping)")
            else:
                log("Running independent read-only landing reviewer")
                reviewer_prompt = build_reviewer_prompt(
                    goal=goal,
                    status_view=final_status,
                    index_data=index_data,
                    git_info=git_info,
                    project=project,
                    run_id=run_id,
                    workspace_mode=workspace_mode,
                )
                try:
                    reviewer_agent = agent(
                        prompt=reviewer_prompt,
                        schema={"type": "string"},
                        role="Gestalt Landing Reviewer",
                        type_name="self",
                        workspace="inherit",
                        model=model,
                    )
                    review_res = await reviewer_agent
                    review_markdown = str(review_res or "").strip() or "_Reviewer returned an empty review._"
                    log("Independent landing reviewer completed")
                except Exception as exc:
                    review_markdown = f"_Independent landing reviewer failed: {str(exc)[:300]}_"
                    log(f"Independent landing reviewer failed (non-fatal): {str(exc)[:300]}")

        gen_stats = final_status.get("generation_stats") or {}
        open_tasks = int(gen_stats.get("open_tasks", 0))
        completed_tasks = int(gen_stats.get("completed_tasks", 0))
        open_suggestions = final_status.get("open_suggestions") or []
        failed_slots = [
            s
            for s in slot_results
            if s.get("stop_reason") in {"consecutive_failures", "slot_exception", "status_error"}
        ]
        any_failed_gen = any(int(s.get("failed_generations", 0)) > 0 for s in slot_results)

        if final_phase == "stopping":
            finish_status = "stopped"
            finish_reason = "Run stopped via phase=stopping."
        elif open_tasks > 0 or open_suggestions or failed_slots or (completed_tasks == 0 and any_failed_gen):
            finish_status = "partial"
            parts = []
            if open_tasks > 0:
                parts.append(f"{open_tasks} open task(s)")
            if open_suggestions:
                parts.append(f"{len(open_suggestions)} unresolved suggestion(s)")
            if failed_slots:
                parts.append(f"{len(failed_slots)} failed slot(s)")
            elif completed_tasks == 0 and any_failed_gen:
                parts.append("generation failures with 0 completed tasks")
            finish_reason = "Unresolved work or failures remaining: " + ", ".join(parts) + "."
        else:
            finish_status = "completed"
            finish_reason = ""

        run_dir = state_dir / "gestalt-work" / "runs" / run_id
        hard_final_path = run_dir / "hard_final.md"
        report_md = render_hard_final_md(
            run_id=run_id,
            goal=goal,
            workspace_mode=workspace_mode,
            final_phase=final_phase,
            finish_status=finish_status,
            finish_reason=finish_reason,
            status_view=final_status,
            index_data=index_data,
            git_info=git_info,
            slot_results=slot_results,
            review_markdown=review_markdown,
        )
        _atomic_write_text(hard_final_path, report_md)

        final_delivery_path = str(hard_final_path)
        finish_ok = True
        finish_error: str | None = None
        if final_status.get("status") == "active":
            finish_res = await bridge.finish(hard_final_path, status=finish_status, reason=finish_reason)
            if finish_res.get("ok"):
                final_delivery_path = str(finish_res.get("file_path") or hard_final_path)
            else:
                finish_ok = False
                finish_error = str(finish_res.get("error") or "finish failed")
                log(f"Warning: finish() returned error: {finish_error}")
        else:
            log(f"Run {run_id} already finalized with status={final_status.get('status')}; skipped finish()")
            finish_status = str(final_status.get("status"))

        summary: dict[str, Any] = {
            "ok": finish_ok,
            "run_id": run_id,
            "mode": "hard",
            "status": finish_status,
            "phase": final_phase,
            "workspace_mode": workspace_mode,
            "hard_final_path": str(hard_final_path),
            "final_delivery_path": final_delivery_path,
            "generation_stats": gen_stats,
            "slot_results": slot_results,
        }
        if finish_reason:
            summary["reason"] = finish_reason
        if finish_error:
            summary["finish_error"] = finish_error
        if workspace_mode == "git" and git_info:
            branch = str(git_info.get("integration_branch", f"gestalt/{run_id}"))
            repo = str(git_info.get("integration_repo", ""))
            summary["git"] = {
                "integration_repo": repo,
                "integration_branch": branch,
                "base_commit": git_info.get("base_commit"),
                "head_commit": git_info.get("head_commit"),
                "commit_count": git_info.get("commit_count", 0),
                "manual_merge_cmd": (
                    f"git fetch {shlex.quote(repo)} {shlex.quote(f'refs/heads/{branch}:refs/heads/{branch}')} "
                    f"&& git merge {shlex.quote(branch)}"
                ),
            }
        if reviewer_on_landing:
            summary["reviewer_ran"] = final_phase != "stopping"

        log(
            f"Finalized run={run_id} status={finish_status} phase={final_phase} "
            f"completed={completed_tasks} open={open_tasks} report={hard_final_path}"
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
