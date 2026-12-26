"""Zero-LLM-Parent deterministic fleet supervisor for Gestalt-Work hard mode.

Loaded by `hard_workflow.wf` inside Antigravity's `run_workflow` runtime (and
directly importable as standard Python for verification). Uses ONLY Python
standard library modules and invokes `<kvasir_root>/delphi/cli.py` via async
subprocesses so no `delphi.*` local imports are required inside `run_workflow`.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import shlex
import sys
import tempfile
import time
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
_isolation = _common.load_sibling_module(__file__, "_gestalt_work_isolation", "isolation.py")
_referee = _common.load_sibling_module(__file__, "_gestalt_work_referee", "referee.py")

MAX_CONSECUTIVE_FAILURES = _common.MAX_CONSECUTIVE_FAILURES
DEFAULT_STAGGER_SLICE_SECONDS = _common.DEFAULT_STAGGER_SLICE_SECONDS
DEFAULT_PAUSE_POLL_SECONDS = _common.DEFAULT_PAUSE_POLL_SECONDS
_atomic_write_text = _common.atomic_write_text
_append_jsonl = _common.append_jsonl
_load_index_json = _common.load_index_json
_initial_slot_generations = _common.initial_slot_generations
_resolve_python_bin = _common.resolve_python_bin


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


class CliBridge(_common.BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py gestalt-work` (hard mode)."""

    async def release_abandoned(self, owner_agent_id: str) -> dict[str, Any]:
        return await self.call(
            "update",
            payload={
                "op": "release_abandoned",
                "agent_id": "parent",
                "owner_agent_id": owner_agent_id,
            },
        )

    async def claim_recruit(self, assigned_agent_id: str) -> dict[str, Any]:
        return await self.call(
            "update",
            payload={
                "op": "claim_recruit",
                "agent_id": "parent",
                "assigned_agent_id": assigned_agent_id,
            },
        )

    async def _worktree(self, action: str, agent_id: str) -> dict[str, Any]:
        return await self._exec(
            ["worktree", action, "--project", str(self.project), "--run-id", self.run_id, "--agent-id", agent_id],
            timeout=180.0,
        )

    async def worktree_create(self, agent_id: str) -> dict[str, Any]:
        return await self._worktree("create", agent_id)

    async def worktree_cleanup(self, agent_id: str) -> dict[str, Any]:
        return await self._worktree("cleanup", agent_id)

    async def git_status(self) -> dict[str, Any]:
        return await self._exec(
            ["git-status", "--project", str(self.project), "--run-id", self.run_id],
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


def _manual_fetch_cmd(repo: str, branch: str) -> str:
    return f"git fetch {shlex.quote(repo)} {shlex.quote(f'refs/heads/{branch}:refs/heads/{branch}')}"


def _slot_result(
    slot: int,
    *,
    generations: int = 0,
    failed_generations: int = 0,
    referee_resets: int = 0,
    stop_reason: str = "completed",
    error: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "slot": slot,
        "generations": generations,
        "failed_generations": failed_generations,
        "referee_resets": referee_resets,
        "stop_reason": stop_reason,
    }
    if error is not None:
        out["error"] = error
    return out


def _format_directives(directives: list[dict[str, Any]]) -> str:
    if not directives:
        return "- (none)"
    return "\n".join(
        f"- [{str(item.get('priority', 'normal')).upper()}] ({item.get('directive_id', '')}) {item.get('body', '')}"
        for item in directives
    )


def _format_known_coverage(known_coverage: dict[str, Any] | None) -> str:
    if not isinstance(known_coverage, dict):
        return ""
    completed = known_coverage.get("completed_tasks") or []
    fails = known_coverage.get("falsified_fails") or []
    if not completed and not fails:
        return ""
    lines = ["\n### Known Coverage Manifest (Back-Channel — Skip Already-Done & Falsified)"]
    if completed:
        lines.append("- Completed tasks (do NOT redo):")
        for item in completed[:10]:
            commit = f" @ {str(item['merge_commit'])[:10]}" if item.get("merge_commit") else ""
            lines.append(f"  - `{item.get('task_id', '')}`: {item.get('title', '')}{commit}")
    if fails:
        lines.append("- Falsified `FAIL` dead ends (do NOT retry under same conditions):")
        for item in fails[:8]:
            lines.append(f"  - `{item.get('publication_id', '')}`: {item.get('summary', '')}")
    lines.append(
        f"- Distinct `FACT` notes: {known_coverage.get('fact_count', 0)} "
        f"(duplicate echoes folded: {known_coverage.get('folded_echo_count', 0)}). "
        "Publish ONLY new delta `FACT`/`FAIL` observations not already covered."
    )
    return "\n".join(lines) + "\n"


def _format_contention_alerts(alerts: list[dict[str, Any]] | None) -> str:
    if not alerts:
        return ""
    lines = ["\n### Hot-File Contention Alerts (Pre-Rebase Collision Signal)"]
    for item in alerts[:5]:
        peers = ", ".join(item.get("colliding_peers") or [])
        lines.append(
            f"- `{item.get('path', '')}` (peers: {peers}; collisions={item.get('collision_count', 0)}, "
            f"content_conflicts={item.get('content_conflict_count', 0)}): {item.get('recommendation', '')}"
        )
    return "\n".join(lines) + "\n"


def _format_recruit_handoff(ticket: dict[str, Any] | None) -> str:
    if not isinstance(ticket, dict):
        return ""
    task_line = f"- Target `task_id`: `{ticket['task_id']}`\n" if ticket.get("task_id") else ""
    return (
        f"\n### Peer Recruitment Handoff (Recruited by `{ticket.get('recruiter_agent_id', 'peer')}` "
        f"· priority=`{ticket.get('priority', 'normal')}`)\n"
        f"{task_line}"
        f"- Focused handoff note: {ticket.get('handoff_note', '')}\n"
        "- Treat this as an equal-authority starting direction; verify live board state before editing.\n"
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
    isolated_home: Any | None = None,
    recruit_ticket: dict[str, Any] | None = None,
) -> str:
    """Combine prepared Gestalt-Work instructions with runtime slot/workspace/retire bindings."""
    agent_id = str(prep["agent_id"])
    phase_now = str(status_view.get("phase", "exploring"))
    directives = status_view.get("active_directives") or []
    gen_stats = status_view.get("generation_stats") or {}
    ready_ids = status_view.get("ready_task_ids") or []
    open_sugs = status_view.get("open_suggestions") or []
    coverage_block = _format_known_coverage(status_view.get("known_coverage"))
    contention_block = _format_contention_alerts(status_view.get("contention_alerts"))
    recruit_block = _format_recruit_handoff(recruit_ticket)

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

    home_block = ""
    if isolated_home is not None:
        tmp_dir = getattr(isolated_home, "tmp_dir", None)
        claude_dir = getattr(isolated_home, "claude_config_dir", None)
        nanocode_dir = getattr(isolated_home, "nanocode_home", None)
        if isinstance(isolated_home, dict):
            tmp_dir = isolated_home.get("tmp_dir", tmp_dir)
            claude_dir = isolated_home.get("claude_config_dir", claude_dir)
            nanocode_dir = isolated_home.get("nanocode_home", nanocode_dir)
        home_block = (
            "\n\n### Ephemeral Per-Generation Home Isolation\n"
            f"- Disposable `TMPDIR`: `{tmp_dir}`\n"
            f"- Disposable `CLAUDE_CONFIG_DIR`: `{claude_dir}`\n"
            f"- Disposable `NANOCODE_HOME`: `{nanocode_dir}`\n"
            "- Keep temporary files inside `TMPDIR` or your assigned workspace/scratch; "
            "do **not** rely on global host memory, prior-generation state, or scratch files outside "
            f"`{repo_dir}` — this ephemeral home is wiped automatically when the generation exits."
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
        f"- Pinned active directives:\n{_format_directives(directives)}\n{coverage_block}{contention_block}{recruit_block}\n"
        f"### Workspace & Integration Binding\n{ws_block}{home_block}\n\n"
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
    notable_pubs = [p for p in publications if p.get("kind") in {"DONE", "FAIL", "BLOCKED", "SUGGESTION", "FACT"}][-25:]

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
    total_referee_resets = sum(int(slot.get("referee_resets", 0)) for slot in slot_results)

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
        f"- **Plateau Referee Resets**: {total_referee_resets}",
        "",
    ]
    effort = index_data.get("effort_summary") or status_view.get("effort_summary")
    if isinstance(effort, dict):
        mean_fix = effort.get("mean_conflict_fix_seconds")
        fix_str = f"{mean_fix:.1f}s" if isinstance(mean_fix, (int, float)) else "-"
        lines.extend([
            "## Effort & Slot Accounting",
            f"- **Wall / Capacity Hours**: {effort.get('wall_hours', 0.0):.4f}h / {effort.get('slot_capacity_hours', 0.0):.4f}h",
            f"- **Working / Parked Idle Hours**: {effort.get('working_agent_hours', 0.0):.4f}h / {effort.get('parked_idle_hours', 0.0):.4f}h",
            f"- **Coarse Rework Proxy / Net Retired Work**: {effort.get('rework_proxy_hours', 0.0):.4f}h / {effort.get('net_retired_work_hours', 0.0):.4f}h",
            f"- **Merge Conflicts / Rate / Mean Fix**: {effort.get('merge_conflicts', 0)} / {effort.get('merge_conflict_rate', 0.0):.1%} / {fix_str}",
            f"- **Verify Failures / Empty-or-Reset Gens**: {effort.get('verify_failed_count', 0)} / {effort.get('empty_or_reset_generations', 0)}",
            "",
        ])
    lines.extend([
        "### Slot Summary",
        "| Slot | Generations | Failed | Referee Resets | Stop Reason |",
        "| ---: | ---: | ---: | ---: | --- |",
    ])
    for slot in sorted(slot_results, key=lambda item: int(item.get("slot", 0))):
        reason = str(slot.get("stop_reason", "-"))
        if slot.get("error"):
            reason = f"{reason}: {str(slot['error'])[:120]}"
        lines.append(
            f"| {slot.get('slot', '-')} | {slot.get('generations', 0)} | "
            f"{slot.get('failed_generations', 0)} | {slot.get('referee_resets', 0)} | {reason} |"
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
                    _manual_fetch_cmd(repo, branch),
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


def _find_worker_row(status_view: dict[str, Any], agent_id: str) -> dict[str, Any] | None:
    for worker in status_view.get("workers") or []:
        if worker.get("agent_id") == agent_id:
            return worker
    return None


def _build_referee_activity_digest(
    *,
    agent_id: str,
    elapsed_seconds: float,
    consecutive_stalls: int,
    live_status: dict[str, Any],
    live_git: dict[str, Any] | None,
    gen_start_commits: int,
) -> str:
    """Build a compact, budget-redacted progress digest for the Two-Gate plateau referee."""
    lines: list[str] = []
    phase_now = str(live_status.get("phase", "exploring"))
    gen_stats = live_status.get("generation_stats") or {}
    worker_row = _find_worker_row(live_status, agent_id) or {}
    worker_done = int(worker_row.get("tasks_completed", 0))
    ready_ids = live_status.get("ready_task_ids") or []
    open_sugs = live_status.get("open_suggestions") or []

    lines.append(
        f"Worker `{agent_id}`: elapsed={elapsed_seconds:.1f}s, "
        f"phase={phase_now}, worker_completed_tasks={worker_done}, "
        f"slot_consecutive_stalls={consecutive_stalls}"
    )
    lines.append(
        f"Board totals: completed_tasks={gen_stats.get('completed_tasks', 0)}, "
        f"open_tasks={gen_stats.get('open_tasks', 0)}, "
        f"ready_tasks={len(ready_ids)}, open_suggestions={len(open_sugs)}"
    )

    tasks = live_status.get("tasks") or []
    claimed = [t for t in tasks if t.get("owner") == agent_id and t.get("state") == "claimed"]
    if claimed:
        for task in claimed[:3]:
            title = _referee.sanitize_snippet(str(task.get("title") or ""), max_chars=160)
            lines.append(f"Claimed task: `{task.get('task_id', '')}` — {title}")
    else:
        lines.append("Claimed task: (none)")

    index_data = _load_index_json(live_status.get("index_path"))
    pubs = [
        pub
        for pub in (index_data.get("publications") or [])
        if isinstance(pub, dict) and pub.get("agent_id") == agent_id
    ]
    if pubs:
        lines.append(f"Recent publications by `{agent_id}` ({len(pubs)} total):")
        for pub in pubs[-6:]:
            summary = _referee.sanitize_snippet(str(pub.get("summary") or ""), max_chars=200)
            lines.append(f"- [{pub.get('kind', 'NOTE')}] task=`{pub.get('task_id') or '-'}`: {summary}")
    else:
        events = [
            ev
            for ev in (live_status.get("events") or [])
            if isinstance(ev, dict) and ev.get("actor") == agent_id
        ]
        if events:
            lines.append(f"Recent board events by `{agent_id}` ({len(events)}):")
            for ev in events[-6:]:
                summary = _referee.sanitize_snippet(
                    str(ev.get("summary") or ev.get("title") or ev.get("task_id") or ""),
                    max_chars=180,
                )
                lines.append(f"- [{ev.get('kind', 'event')}] {summary}")
        else:
            lines.append(f"Recent publications by `{agent_id}`: (none)")

    if live_git and live_git.get("ok"):
        commit_count = int(live_git.get("commit_count", 0))
        new_commits = max(0, commit_count - gen_start_commits)
        recent = live_git.get("recent_commits") or []
        agent_commits = [c for c in recent if c.get("author") == agent_id]
        lines.append(
            f"Git integration: total_commits={commit_count}, "
            f"new_since_gen_start={new_commits}, by_{agent_id}={len(agent_commits)}"
        )
        for commit in recent[:5]:
            subj = _referee.sanitize_snippet(str(commit.get("subject") or ""), max_chars=160)
            lines.append(f"- commit `{commit.get('short', '')}` ({commit.get('author', '')}): {subj}")

    return "\n".join(lines)


def _compute_actionable_demand(
    status_view: dict[str, Any],
    *,
    has_active_peers: bool,
    any_gen_started: bool,
) -> tuple[int, int, int]:
    """Return (actionable_demand, ready_count, orphaned_suggestion_count)."""
    gen_stats = status_view.get("generation_stats") or {}
    completed_tasks = int(gen_stats.get("completed_tasks", 0))
    open_tasks = int(gen_stats.get("open_tasks", 0))
    total_tasks = completed_tasks + open_tasks
    if "ready_tasks" in gen_stats:
        ready_count = max(0, int(gen_stats["ready_tasks"]))
    else:
        ready_count = len(status_view.get("ready_task_ids") or [])

    live_worker_ids = {
        str(w.get("agent_id"))
        for w in (status_view.get("workers") or [])
        if str(w.get("status") or "") in {"prepared", "running"} and w.get("agent_id")
    }
    claimed_by_live_task_ids = {
        str(t.get("task_id"))
        for t in (status_view.get("tasks") or [])
        if str(t.get("state") or "") == "claimed"
        and str(t.get("owner") or "") in live_worker_ids
        and t.get("task_id")
    }
    orphaned_suggestions = sum(
        1
        for sug in (status_view.get("open_suggestions") or [])
        if str(sug.get("target_agent_id") or "") not in live_worker_ids
        and str(sug.get("target_task_id") or "") not in claimed_by_live_task_ids
    )

    if total_tasks == 0:
        no_live_peers = not has_active_peers and int(gen_stats.get("active_slots", 0)) == 0
        demand = 1 if (not any_gen_started and no_live_peers) else orphaned_suggestions
        return demand, ready_count, orphaned_suggestions
    return ready_count + orphaned_suggestions, ready_count, orphaned_suggestions


def _count_unclaimed_active_slots(
    status_view: dict[str, Any],
    active_agent_by_slot: dict[int, str],
) -> int:
    """Count active slots whose current generation has not yet claimed or completed a task."""
    if not active_agent_by_slot:
        return 0
    claimed_owners = {
        str(t.get("owner"))
        for t in (status_view.get("tasks") or [])
        if str(t.get("state") or "") == "claimed" and t.get("owner")
    }
    completed_by_agent = {
        str(w.get("agent_id")): int(w.get("tasks_completed", 0))
        for w in (status_view.get("workers") or [])
        if w.get("agent_id")
    }
    if status_view.get("tasks_has_more"):
        claimed_total = int((status_view.get("task_counts") or {}).get("claimed", 0))
        done_active = sum(
            1 for aid in active_agent_by_slot.values() if completed_by_agent.get(aid, 0) > 0
        )
        return max(0, len(active_agent_by_slot) - claimed_total - done_active)
    return sum(
        1
        for aid in active_agent_by_slot.values()
        if aid not in claimed_owners and completed_by_agent.get(aid, 0) == 0
    )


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
    referee_poll_slice_seconds: float | None = None,
    wake_poll_seconds: float | None = None,
) -> dict[str, Any]:
    """Execute the deterministic Gestalt-Work hard-mode autonomous fleet."""
    kvasir_root, project, run_id, model, state_dir, python_bin = await _common.resolve_workflow_context(args)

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

        run_dir = state_dir / "gestalt-work" / "runs" / run_id
        init_index = _load_index_json(init_status.get("index_path"))
        run_goal = str((init_index.get("run") or {}).get("goal") or "(goal unavailable)")

        worker_count = int(init_status["worker_count"])
        config = init_status.get("config") or {}
        starting_workers = max(1, min(worker_count, int(config.get("starting_workers", worker_count))))
        max_total_workers = int(config.get("max_total_workers", min(32, worker_count * 4)))
        stagger_seconds = int(config.get("stagger_seconds", 20))
        quick_retire_seconds = int(config.get("quick_retire_seconds", 300))
        workspace_mode = str(config.get("workspace_mode", "files"))
        verify_cmd = config.get("verify_cmd")
        reviewer_on_landing = bool(config.get("reviewer_on_landing", False))
        integration_branch = config.get("integration_branch")
        referee_enabled = bool(config.get("referee_enabled", True))
        referee_interval_seconds = int(config.get("referee_interval_seconds", _referee.DEFAULT_REFEREE_INTERVAL_SECONDS))
        plateau_threshold = int(config.get("plateau_threshold", _referee.DEFAULT_PLATEAU_THRESHOLD))
        worker_home_isolation = bool(config.get("worker_home_isolation", True))
        initial_gen_by_slot = _initial_slot_generations(init_status.get("workers") or [])
        effective_wake_poll = (
            float(wake_poll_seconds)
            if wake_poll_seconds is not None and wake_poll_seconds > 0
            else min(float(pause_poll_seconds), 2.0)
        )
        dispatch_lock = asyncio.Lock()
        wake_state: dict[str, Any] = {"event": asyncio.Event()}
        active_agent_by_slot: dict[int, str] = {}
        fleet_state: dict[str, Any] = {
            "any_gen_started": bool(initial_gen_by_slot),
            "base_slots_alive": starting_workers,
        }

        def _notify_wake() -> None:
            prev = wake_state["event"]
            wake_state["event"] = asyncio.Event()
            prev.set()

        async def _release_slot(slot_idx: int) -> None:
            async with dispatch_lock:
                active_agent_by_slot.pop(slot_idx, None)
                _notify_wake()

        async def slot_loop(slot_idx: int) -> dict[str, Any]:
            is_reserve = slot_idx > starting_workers
            try:
                return await _run_slot_loop(slot_idx, is_reserve)
            finally:
                if not is_reserve:
                    async with dispatch_lock:
                        fleet_state["base_slots_alive"] = max(0, int(fleet_state["base_slots_alive"]) - 1)
                        _notify_wake()

        async def _run_slot_loop(slot_idx: int, is_reserve: bool) -> dict[str, Any]:
            if not is_reserve:
                early_stop = await _common.wait_stagger(
                    bridge,
                    slot_idx=slot_idx,
                    stagger_seconds=stagger_seconds,
                    slice_seconds=stagger_slice_seconds,
                )
                if early_stop is not None:
                    return _slot_result(slot_idx, stop_reason=early_stop)

            prev_agent_id: str | None = None
            gen = initial_gen_by_slot.get(slot_idx, 0)
            generations_run = 0
            failed_generations = 0
            referee_resets = 0
            consecutive_failures = 0
            consecutive_blocked = 0
            last_blocked_progress: tuple[int, int] | None = None
            slot_consecutive_stalls = 0
            stop_reason = "completed"

            while True:
                wait_event: asyncio.Event | None = None
                sleep_seconds: float | None = None
                claimed_ticket: dict[str, Any] | None = None

                async with dispatch_lock:
                    st = await bridge.status()
                    if not st.get("ok"):
                        consecutive_failures += 1
                        log(f"[slot {slot_idx}] status read failed ({consecutive_failures}): {st.get('error')}")
                        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                            stop_reason = "status_error"
                            break
                        sleep_seconds = min(pause_poll_seconds, 2.0)
                    elif st.get("status") != "active":
                        stop_reason = "run_not_active"
                        break
                    else:
                        cur_phase = str(st.get("phase", "exploring"))
                        if cur_phase in {"stopping", "landing"}:
                            stop_reason = cur_phase
                            break
                        if cur_phase == "paused":
                            sleep_seconds = pause_poll_seconds
                        else:
                            gen_stats = st.get("generation_stats") or {}
                            if int(gen_stats.get("total_prepared", 0)) >= max_total_workers:
                                stop_reason = "budget_exhausted"
                                break

                            demand, _, _ = _compute_actionable_demand(
                                st,
                                has_active_peers=bool(active_agent_by_slot),
                                any_gen_started=bool(fleet_state["any_gen_started"]),
                            )
                            effective_demand = max(0, demand - _count_unclaimed_active_slots(st, active_agent_by_slot))
                            open_recruit_count = int(gen_stats.get("open_recruit_count", 0))
                            peers_running = bool(active_agent_by_slot) or int(gen_stats.get("active_slots", 0)) > 0
                            next_agent_id = f"s{slot_idx}-g{gen + 1}"

                            should_claim_recruit = open_recruit_count > 0 and (is_reserve or effective_demand == 0)
                            if should_claim_recruit:
                                rec_claim = await bridge.claim_recruit(next_agent_id)
                                if rec_claim.get("ok") and rec_claim.get("claimed"):
                                    claimed_ticket = rec_claim.get("ticket")
                                    active_agent_by_slot[slot_idx] = next_agent_id
                                    fleet_state["any_gen_started"] = True
                                elif not peers_running and demand == 0:
                                    stop_reason = "quiescent"
                                    _notify_wake()
                                    break
                                else:
                                    wait_event = wake_state["event"]
                            elif not is_reserve and effective_demand > 0:
                                active_agent_by_slot[slot_idx] = next_agent_id
                                fleet_state["any_gen_started"] = True
                            elif (
                                not peers_running
                                and open_recruit_count == 0
                                and (
                                    (not is_reserve and demand == 0)
                                    or (
                                        is_reserve
                                        and bool(fleet_state["any_gen_started"])
                                        and (demand == 0 or int(fleet_state["base_slots_alive"]) == 0)
                                    )
                                )
                            ):
                                stop_reason = "quiescent"
                                _notify_wake()
                                break
                            else:
                                wait_event = wake_state["event"]

                if sleep_seconds is not None:
                    await asyncio.sleep(sleep_seconds)
                    continue
                if wait_event is not None:
                    try:
                        await asyncio.wait_for(wait_event.wait(), timeout=effective_wake_poll)
                    except asyncio.TimeoutError:
                        pass
                    continue

                gen += 1
                agent_id = f"s{slot_idx}-g{gen}"
                started = False
                terminal_status: str | None = None
                worktree_created = False
                had_exception = False
                referee_triggered_reset = False
                referee_reset_reason: str | None = None
                outcome = "failed"
                done_ids: list[str] = []
                commits: list[str] = []
                started_at = time.monotonic()
                gen_start_commits = int(gen_stats.get("merged_commits", 0))
                if workspace_mode == "git" and isinstance(st.get("git_progress"), dict):
                    gen_start_commits = max(gen_start_commits, int(st["git_progress"].get("commit_count", 0)))
                isolated_home_root = project / ".work" / "gestalt-work" / run_id / "homes" / agent_id
                isolated_home: Any | None = None
                worker_task: asyncio.Task[Any] | None = None
                watchdog_task: asyncio.Task[Any] | None = None

                prep = await bridge.prepare(agent_id, followup_of=prev_agent_id)
                if not prep.get("ok"):
                    await _release_slot(slot_idx)
                    log(f"[slot {slot_idx}] prepare({agent_id}) stopped gracefully: {prep.get('error')}")
                    stop_reason = "prepare_stopped"
                    break

                repo_dir = str(prep["workspace"])

                try:
                    if workspace_mode == "git":
                        wt = await bridge.worktree_create(agent_id)
                        if not wt.get("ok"):
                            raise RuntimeError(f"worktree create failed: {wt.get('error', 'unknown error')}")
                        worktree_created = True
                        repo_dir = str(wt["repo_dir"])

                    if worker_home_isolation:
                        isolated_home = _isolation.stage_isolated_agent_home(isolated_home_root)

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
                        isolated_home=isolated_home,
                        recruit_ticket=claimed_ticket,
                    )
                    worker_agent = agent(
                        prompt=prompt,
                        schema=WORKER_RETIRE_SCHEMA,
                        role=f"Gestalt S{slot_idx}·G{gen}",
                        type_name="self",
                        workspace="inherit",
                        model=model,
                    )

                    worker_task = asyncio.create_task(_common.await_agent_handle(worker_agent))

                    if referee_enabled and referee_interval_seconds > 0:
                        referee_events_path = run_dir / "workers" / agent_id / "referee_events.jsonl"
                        first_check_delay = _referee.min_elapsed_before_referee(
                            referee_interval_seconds, slot_consecutive_stalls
                        )

                        async def _sleep_check(duration: float) -> None:
                            if duration <= 0:
                                return
                            if referee_poll_slice_seconds is None or referee_poll_slice_seconds <= 0:
                                await asyncio.sleep(duration)
                                return
                            deadline = time.monotonic() + duration
                            while worker_task is not None and not worker_task.done():
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    break
                                await asyncio.sleep(min(remaining, referee_poll_slice_seconds))

                        async def _referee_watchdog() -> None:
                            nonlocal referee_reset_reason
                            check_idx = 0
                            while worker_task is not None and not worker_task.done():
                                if check_idx == 0:
                                    wait_for = max(0.0, first_check_delay - (time.monotonic() - started_at))
                                else:
                                    wait_for = float(referee_interval_seconds)
                                await _sleep_check(wait_for)
                                if worker_task.done():
                                    break
                                check_idx += 1
                                try:
                                    live_status = await bridge.status()
                                    if not live_status.get("ok"):
                                        log(
                                            f"[{agent_id}] plateau referee status read failed "
                                            f"(check #{check_idx}, ignored): {live_status.get('error')}"
                                        )
                                        continue
                                    live_git: dict[str, Any] | None = None
                                    if workspace_mode == "git":
                                        git_resp = await bridge.git_status()
                                        if git_resp.get("ok"):
                                            live_git = git_resp
                                    if worker_task.done():
                                        break
                                    elapsed_now = time.monotonic() - started_at
                                    digest = _build_referee_activity_digest(
                                        agent_id=agent_id,
                                        elapsed_seconds=elapsed_now,
                                        consecutive_stalls=slot_consecutive_stalls,
                                        live_status=live_status,
                                        live_git=live_git,
                                        gen_start_commits=gen_start_commits,
                                    )
                                    ref_prompt = _referee.build_two_gate_referee_prompt(
                                        mode="hard",
                                        goal=run_goal,
                                        elapsed_seconds=elapsed_now,
                                        activity_digest=digest,
                                        consecutive_stalls=slot_consecutive_stalls,
                                    )
                                    ref_agent = agent(
                                        prompt=ref_prompt,
                                        schema=_referee.REFEREE_VERDICT_SCHEMA,
                                        role=f"Gestalt Referee S{slot_idx}·G{gen}",
                                        type_name="research",
                                        workspace="inherit",
                                        model=model,
                                    )
                                    raw_verdict = await ref_agent
                                    verdict = _referee.parse_referee_verdict(
                                        raw_verdict,
                                        threshold=plateau_threshold,
                                    )
                                    _append_jsonl(
                                        referee_events_path,
                                        {
                                            "timestamp_ns": time.time_ns(),
                                            "run_id": run_id,
                                            "agent_id": agent_id,
                                            "slot": slot_idx,
                                            "generation": gen,
                                            "check_index": check_idx,
                                            "elapsed_seconds": round(elapsed_now, 3),
                                            "consecutive_stalls": slot_consecutive_stalls,
                                            "plateau_score": verdict["plateau_score"],
                                            "threshold": verdict["threshold"],
                                            "decision": verdict["decision"],
                                            "should_reset": verdict["should_reset"],
                                            "reason": verdict["reason"],
                                        },
                                    )
                                    if verdict["should_reset"] and not worker_task.done():
                                        referee_reset_reason = (
                                            f"{verdict['plateau_score']}/{verdict['threshold']}: {verdict['reason']}"
                                        )
                                        log(
                                            f"[{agent_id}] plateau referee triggered RESET "
                                            f"({verdict['plateau_score']}/{verdict['threshold']}): {verdict['reason']}"
                                        )
                                        worker_task.cancel()
                                        break
                                except asyncio.CancelledError:
                                    raise
                                except Exception as ref_exc:
                                    log(
                                        f"[{agent_id}] plateau referee check #{check_idx} failed "
                                        f"(ignored): {str(ref_exc)[:200]}"
                                    )

                        watchdog_task = asyncio.create_task(_referee_watchdog())

                    try:
                        res = await worker_task
                    finally:
                        if watchdog_task is not None:
                            if not watchdog_task.done():
                                watchdog_task.cancel()
                            try:
                                await watchdog_task
                            except asyncio.CancelledError:
                                pass
                            except Exception as wd_exc:
                                log(
                                    f"[{agent_id}] plateau referee watchdog exited with error "
                                    f"(ignored): {str(wd_exc)[:200]}"
                                )
                        if worker_task is not None and not worker_task.done():
                            worker_task.cancel()
                            try:
                                await worker_task
                            except BaseException:
                                pass

                    worker_conv_id = getattr(worker_agent, "conversation_id", None)
                    if isinstance(res, dict):
                        outcome = str(res.get("outcome") or "completed_slice")
                        done_ids = [str(x) for x in (res.get("completed_task_ids") or []) if isinstance(x, str)]
                        commits = [str(x) for x in (res.get("merged_commits") or []) if isinstance(x, str)]
                    else:
                        outcome, done_ids, commits = "completed_slice", [], []

                    terminal_status = "ended"
                    log(
                        f"[{agent_id}] ended outcome={outcome} tasks={len(done_ids)} "
                        f"commits={len(commits)} conv={worker_conv_id or '-'}"
                    )
                except asyncio.CancelledError:
                    current_task = asyncio.current_task()
                    externally_cancelled = bool(
                        current_task is not None and getattr(current_task, "cancelling", lambda: 0)() > 0
                    )
                    if referee_reset_reason is not None and not externally_cancelled:
                        referee_triggered_reset = True
                        outcome = "referee_reset"
                        terminal_status = "cancelled" if started else "not_started"
                    else:
                        had_exception = True
                        failed_generations += 1
                        terminal_status = "cancelled" if started else "not_started"
                        raise
                except Exception as exc:
                    had_exception = True
                    failed_generations += 1
                    terminal_status = "failed" if started else "not_started"
                    log(f"[{agent_id}] generation failed (isolated): {str(exc)[:300]}")
                finally:
                    try:
                        await bridge.record(agent_id, terminal_status or ("failed" if started else "not_started"))
                        if started:
                            rel = await bridge.release_abandoned(agent_id)
                            if rel.get("ok") and rel.get("released_task_ids"):
                                log(f"[{agent_id}] released orphaned claims: {rel['released_task_ids']}")
                        if workspace_mode == "git" and worktree_created:
                            cln = await bridge.worktree_cleanup(agent_id)
                            if cln.get("ok") and cln.get("archived_patch"):
                                log(f"[{agent_id}] archived uncommitted diff: {cln['archived_patch']}")
                    finally:
                        if worker_home_isolation:
                            try:
                                _isolation.cleanup_isolated_home(isolated_home_root)
                            except Exception as home_exc:
                                log(f"[{agent_id}] isolated home cleanup warning: {str(home_exc)[:200]}")
                        await _release_slot(slot_idx)

                generations_run += 1
                if started:
                    prev_agent_id = agent_id

                post = await bridge.status()
                worker_row = _find_worker_row(post, agent_id) if post.get("ok") else None
                db_tasks_completed = int((worker_row or {}).get("tasks_completed", 0))
                post_gen_stats = (post.get("generation_stats") or {}) if post.get("ok") else {}
                post_commits = int(post_gen_stats.get("merged_commits", gen_start_commits))
                post_completed_total = int(post_gen_stats.get("completed_tasks", 0))
                made_commit_progress = post_commits > gen_start_commits or len(commits) > 0

                if referee_triggered_reset:
                    referee_resets += 1
                    consecutive_failures = 0
                    consecutive_blocked = 0
                    if db_tasks_completed > 0:
                        slot_consecutive_stalls = 0
                    elif not made_commit_progress:
                        slot_consecutive_stalls += 1
                elif had_exception:
                    if db_tasks_completed > 0:
                        consecutive_failures = 0
                        consecutive_blocked = 0
                        slot_consecutive_stalls = 0
                    else:
                        if not made_commit_progress:
                            slot_consecutive_stalls += 1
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
                    if db_tasks_completed > 0 or made_commit_progress:
                        consecutive_blocked = 0
                        last_blocked_progress = (post_completed_total, post_commits)
                        if db_tasks_completed > 0:
                            slot_consecutive_stalls = 0
                    else:
                        if outcome == "blocked":
                            cur_progress = (post_completed_total, post_commits)
                            if last_blocked_progress is not None and cur_progress != last_blocked_progress:
                                consecutive_blocked = 1
                            else:
                                consecutive_blocked += 1
                            last_blocked_progress = cur_progress
                            if consecutive_blocked >= MAX_CONSECUTIVE_FAILURES:
                                log(
                                    f"[slot {slot_idx}] closing slot after {consecutive_blocked} "
                                    "consecutive blocked zero-progress generations"
                                )
                                stop_reason = "blocked_livelock"
                                break
                        else:
                            consecutive_blocked = 0
                        post_demand, post_ready, post_orphaned = (
                            _compute_actionable_demand(
                                post,
                                has_active_peers=bool(active_agent_by_slot),
                                any_gen_started=True,
                            )
                            if post.get("ok")
                            else (0, 0, 0)
                        )
                        if post_demand > 0:
                            slot_consecutive_stalls += 1
                            next_headroom = _referee.min_elapsed_before_referee(
                                referee_interval_seconds, slot_consecutive_stalls
                            )
                            log(
                                f"[{agent_id}] premature 0-task exit (outcome={outcome}) while work remains "
                                f"(ready={post_ready}, orphaned_suggestions={post_orphaned}); "
                                f"slot_consecutive_stalls={slot_consecutive_stalls} "
                                f"(next referee delay={next_headroom:.0f}s)"
                            )

            return _slot_result(
                slot_idx,
                generations=generations_run,
                failed_generations=failed_generations,
                referee_resets=referee_resets,
                stop_reason=stop_reason,
            )

        phase("Autonomous Fleet")
        log(
            f"Starting Gestalt-Work hard fleet run={run_id} slots={worker_count} "
            f"max_gens={max_total_workers} workspace_mode={workspace_mode} "
            f"stagger={stagger_seconds}s quick_retire={quick_retire_seconds}s "
            f"referee={referee_enabled}({referee_interval_seconds}s@{plateau_threshold}) "
            f"home_isolation={worker_home_isolation}"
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
                    _slot_result(idx, failed_generations=1, stop_reason="slot_exception", error=str(item)[:300])
                )
            else:
                slot_results.append(item)

        phase("Landing & Summary")
        final_status = await bridge.status()
        if not final_status.get("ok"):
            raise RuntimeError(f"Failed to read final status for {run_id}: {final_status.get('error')}")

        final_status = await _common.cleanup_unfinished_workers(bridge, final_status, release_abandoned=True)

        index_data = _load_index_json(final_status.get("index_path"))
        goal = str((index_data.get("run") or {}).get("goal") or run_goal)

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

        total_referee_resets = sum(int(s.get("referee_resets", 0)) for s in slot_results)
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
            "referee_resets": total_referee_resets,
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
                "manual_merge_cmd": f"{_manual_fetch_cmd(repo, branch)} && git merge {shlex.quote(branch)}",
            }
        if reviewer_on_landing:
            summary["reviewer_ran"] = final_phase != "stopping"

        log(
            f"Finalized run={run_id} status={finish_status} phase={final_phase} "
            f"completed={completed_tasks} open={open_tasks} report={hard_final_path}"
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
