"""Zero-LLM-Parent deterministic clean-code relay swarm supervisor for Gestalt-Work relay_climb mode.

Loaded by `relay_workflow.wf` inside Antigravity's `run_workflow` runtime (and
directly importable as standard Python for verification). Uses ONLY Python
standard library modules, loads sibling stdlib modules via file location, and
invokes `<kvasir_root>/delphi/cli.py` via async subprocesses.
"""
from __future__ import annotations

import asyncio
import difflib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import sys
import tempfile
import time
from typing import Any, Callable
import uuid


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
_referee = _common.load_sibling_module(__file__, "_gestalt_work_referee", "referee.py")
_engine = _common.load_sibling_module(__file__, "_gestalt_relay_engine", "relay_engine.py")

MAX_CONSECUTIVE_FAILURES = _common.MAX_CONSECUTIVE_FAILURES
DEFAULT_STAGGER_SLICE_SECONDS = _common.DEFAULT_STAGGER_SLICE_SECONDS
DEFAULT_PAUSE_POLL_SECONDS = _common.DEFAULT_PAUSE_POLL_SECONDS
_POLICY_PATH = Path(__file__).resolve().with_name("relay-policy.md")

_atomic_write_text = _common.atomic_write_text
_read_jsonl = _common.read_jsonl
_append_jsonl = _common.append_jsonl
_load_index_json = _common.load_index_json
_initial_slot_generations = _common.initial_slot_generations
_await_agent_handle = _common.await_agent_handle


class CliBridge(_common.BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py gestalt-work` (relay_climb mode)."""

    async def relay_status(self) -> dict[str, Any]:
        return await self._exec(
            ["relay-status", "--project", str(self.project), "--run-id", self.run_id],
            timeout=60.0,
        )

    async def relay_stage(
        self,
        agent_id: str,
        *,
        seed_dir: str | None = None,
        seed_score: float | None = None,
        migrant_ref_dir: str | None = None,
    ) -> dict[str, Any]:
        cmd = [
            "relay-stage",
            "--project",
            str(self.project),
            "--run-id",
            self.run_id,
            "--agent-id",
            agent_id,
        ]
        if seed_dir:
            cmd.extend(["--seed-dir", str(seed_dir)])
        if seed_score is not None:
            cmd.extend(["--seed-score", str(seed_score)])
        if migrant_ref_dir:
            cmd.extend(["--migrant-ref-dir", str(migrant_ref_dir)])
        return await self._exec(cmd, timeout=180.0)

    async def relay_harvest(
        self,
        agent_id: str,
        *,
        seed_hash: str | None = None,
        starting_score: float | None = None,
        stop_reason: str = "completed",
        metadata: dict[str, Any] | None = None,
        timeout: float = 360.0,
    ) -> dict[str, Any]:
        cmd = [
            "relay-harvest",
            "--project",
            str(self.project),
            "--run-id",
            self.run_id,
            "--agent-id",
            agent_id,
            "--stop-reason",
            stop_reason,
        ]
        if seed_hash:
            cmd.extend(["--seed-hash", seed_hash])
        if starting_score is not None:
            cmd.extend(["--starting-score", str(starting_score)])
        if metadata is not None:
            cmd.extend(["--metadata-json", json.dumps(metadata, ensure_ascii=False)])
        return await self._exec(cmd, timeout=timeout)

    def relay_eval_command(self, agent_id: str) -> str:
        parts = [
            self.python_bin,
            str(self.cli_path),
            "--state-dir",
            str(self.state_dir),
            "gestalt-work",
            "relay-eval",
            "--project",
            str(self.project),
            "--run-id",
            self.run_id,
            "--agent-id",
            agent_id,
        ]
        return " ".join(shlex.quote(p) for p in parts)


def _slot_result(
    slot: int,
    *,
    waves: int = 0,
    failed_legs: int = 0,
    referee_resets: int = 0,
    stop_reason: str = "completed",
    error: str | None = None,
    combines_accepted: int = 0,
    combines_rejected: int = 0,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "slot": slot,
        "waves": waves,
        "failed_legs": failed_legs,
        "referee_resets": referee_resets,
        "stop_reason": stop_reason,
    }
    if error is not None:
        out["error"] = error
    if combines_accepted or combines_rejected:
        out["combines_accepted"] = combines_accepted
        out["combines_rejected"] = combines_rejected
    return out


def _format_referee_inputs(
    *,
    starting_score: float,
    direction: str,
    unit: str,
    eval_events: list[dict[str, Any]],
    elapsed_seconds: float,
    agent_id: str,
    slot_idx: int,
    wave: int,
    combine_banner: str = "",
) -> tuple[str, str]:
    pad = f" {unit.strip()}" if unit.strip() else ""
    best_so_far = float(starting_score)
    any_imp = False
    entries = [f"inherited_seed={_engine.format_score(starting_score)}"]
    event_improved: list[tuple[int, dict[str, Any], bool, bool]] = []
    for idx, ev in enumerate(eval_events, start=1):
        raw_score = ev.get("score")
        if raw_score is None or isinstance(raw_score, bool):
            continue
        sc = float(raw_score)
        is_rejected = bool(ev.get("promotion_rejected"))
        is_imp = (not is_rejected) and _engine.is_better(sc, best_so_far, direction)
        if is_imp:
            best_so_far = sc
            any_imp = True
        event_improved.append((idx, ev, is_imp, is_rejected))
        tag = " [PROMOTION_REJECTED]" if is_rejected else (" [NEW BEST]" if is_imp else "")
        t_secs = ev.get("elapsed_secs")
        t_tag = f"@{float(t_secs) / 60.0:.1f}m" if isinstance(t_secs, (int, float)) else ""
        entries.append(f"eval#{idx}{t_tag}:{_engine.format_score(sc)}{tag}")

    imp_status = (
        "improved over inherited seed in this leg"
        if any_imp
        else "no verified improvement over inherited seed yet"
    )
    eval_summary = (
        f"Metric direction: {direction}{pad}\n"
        f"Verified evaluations ({len(eval_events)}): {', '.join(entries[-16:])}\n"
        f"Best verified score in leg: {_engine.format_score(best_so_far)}{pad} ({imp_status})"
    )
    if event_improved:
        recent_lines = []
        for idx, ev, is_imp, is_rejected in event_improved[-12:]:
            dur = ev.get("duration_ms", 0)
            kh = str(ev.get("keep_hash") or "-")[:8]
            imp = "PROMOTION_REJECTED" if is_rejected else ("NEW_BEST" if is_imp else "no_gain")
            recent_lines.append(
                f"eval#{idx} hash={kh} score={_engine.format_score(float(ev.get('score', 0.0)))}{pad} "
                f"({imp}, {dur}ms)"
            )
        activity_digest = (
            f"Leg {agent_id} (slot {slot_idx}, wave {wave}, elapsed {elapsed_seconds:.1f}s)\n"
            + "\n".join(recent_lines)
        )
    else:
        activity_digest = (
            f"Leg {agent_id} (slot {slot_idx}, wave {wave}, elapsed {elapsed_seconds:.1f}s): "
            "no relay-eval submissions recorded yet."
        )
    if combine_banner:
        eval_summary = f"{combine_banner}\n{eval_summary}"
        activity_digest = f"{combine_banner}\n{activity_digest}"
    return eval_summary, activity_digest


def _read_text_for_diff(path: Path, max_file_bytes: int) -> tuple[list[str] | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        size = path.stat().st_size
        if size > max_file_bytes:
            return None, f"[binary/large file skipped, {size} bytes]"
        raw = path.read_bytes()
    except OSError:
        return None, None
    if len(raw) > max_file_bytes or b"\x00" in raw:
        return None, f"[binary/large file skipped, {len(raw)} bytes]"
    return raw.decode("utf-8", errors="replace").splitlines(), None


def _diff_keep_dirs(
    src_dir: Path,
    dst_dir: Path,
    keep_files: list[str],
    *,
    src_label: str,
    dst_label: str,
    max_file_bytes: int,
) -> list[str]:
    if not src_dir.is_dir() or not dst_dir.is_dir():
        return []
    blocks: list[str] = []
    for rel in keep_files:
        src_lines, src_skip = _read_text_for_diff(src_dir / rel, max_file_bytes)
        dst_lines, dst_skip = _read_text_for_diff(dst_dir / rel, max_file_bytes)
        if src_skip or dst_skip:
            note = dst_skip or src_skip
            blocks.append(f"--- {src_label}/{rel}\n+++ {dst_label}/{rel}\n{note}")
            continue
        if src_lines is None and dst_lines is None:
            continue
        if src_lines == dst_lines:
            continue
        diff_lines = list(
            difflib.unified_diff(
                src_lines or [],
                dst_lines or [],
                fromfile=f"{src_label}/{rel}",
                tofile=f"{dst_label}/{rel}",
                n=1,
                lineterm="",
            )
        )
        if diff_lines:
            blocks.append("\n".join(diff_lines))
    return blocks


def _build_leg_code_diff(
    seed_snapshot_dir: Path,
    best_cand_dir: Path,
    work_dir: Path,
    keep_files: list[str],
    *,
    max_total_chars: int = 2000,
    max_file_bytes: int = 131072,
) -> str:
    """Build a bounded unified diff covering verified delta + live worktree edits + mtime age."""
    max_mtime: float | None = None
    if work_dir.is_dir():
        for rel in keep_files:
            fp = work_dir / rel
            if fp.is_file():
                try:
                    mt = fp.stat().st_mtime
                except OSError:
                    continue
                if max_mtime is None or mt > max_mtime:
                    max_mtime = mt
    age_line = (
        f"last_edit_age_s={max(0.0, time.time() - max_mtime):.1f}s"
        if max_mtime is not None
        else "last_edit_age_s=unknown"
    )

    sections = [age_line]
    has_best = best_cand_dir.is_dir()
    if has_best:
        verified_blocks = _diff_keep_dirs(
            seed_snapshot_dir,
            best_cand_dir,
            keep_files,
            src_label="seed",
            dst_label="best",
            max_file_bytes=max_file_bytes,
        )
        if verified_blocks:
            sections.append("[Verified delta: seed_snapshot -> best_candidate]\n" + "\n".join(verified_blocks))

    anchor_dir = best_cand_dir if has_best else seed_snapshot_dir
    anchor_label = "best" if has_best else "seed"
    live_blocks = _diff_keep_dirs(
        anchor_dir,
        work_dir,
        keep_files,
        src_label=anchor_label,
        dst_label="work",
        max_file_bytes=max_file_bytes,
    )
    if live_blocks:
        sections.append(f"[Live unverified edits: {anchor_label} -> work_dir]\n" + "\n".join(live_blocks))

    if len(sections) == 1:
        sections.append("(no keep-file code changes from seed_snapshot yet)")

    combined = "\n\n".join(sections)
    limit = int(max_total_chars)
    if limit <= 0:
        return ""
    if len(combined) <= limit:
        return combined
    suffix = "\n... (diff truncated)"
    if limit <= len(suffix):
        return combined[:limit]
    return combined[: limit - len(suffix)] + suffix


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write_json(path: Path, data: Any) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _write_immutable_snapshot(
    src_dir: Path,
    snapshots_root: Path,
    digest: str,
    keep_files: list[str],
) -> Path:
    safe_digest = "".join(ch for ch in str(digest) if ch.isalnum() or ch in {"_", "-"})[:64] or uuid.uuid4().hex[:16]
    snapshots_root.mkdir(parents=True, exist_ok=True)
    target = snapshots_root / safe_digest
    if target.is_dir():
        return target
    tmp_dir = snapshots_root / f".tmp-{safe_digest[:12]}-{uuid.uuid4().hex[:8]}"
    try:
        _copy_keep_files_local(src_dir, tmp_dir, keep_files)
        try:
            os.replace(tmp_dir, target)
        except OSError:
            if target.is_dir():
                return target
            raise
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
    return target


def _build_keep_excerpts(
    base_dir: Path,
    keep_files: list[str],
    *,
    max_chars_per_file: int = 1500,
    max_read_bytes: int = 131072,
) -> dict[str, str]:
    excerpts: dict[str, str] = {}
    for rel in keep_files:
        fp = base_dir / rel
        if not fp.is_file():
            continue
        try:
            size = fp.stat().st_size
            with fp.open("rb") as stream:
                raw = stream.read(max_read_bytes)
        except OSError:
            continue
        if b"\x00" in raw:
            excerpts[rel] = f"[binary file skipped, {size} bytes]"
            continue
        text = raw.decode("utf-8", errors="replace")
        if len(text) > max_chars_per_file:
            suffix = "\n... (truncated)"
            text = text[: max(0, max_chars_per_file - len(suffix))] + suffix
        excerpts[rel] = text
    return excerpts


def _copy_keep_files_local(src_dir: Path, dst_dir: Path, keep_files: list[str]) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for rel in keep_files:
        src = src_dir / rel
        if not src.is_file():
            continue
        dst = dst_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


def _force_rmtree_local(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return
    if not path.is_dir():
        try:
            os.chmod(path, stat.S_IMODE(path.stat().st_mode) | 0o200)
        except OSError:
            pass
        path.unlink(missing_ok=True)
        return

    def _make_writable(target: Path, is_dir: bool) -> None:
        try:
            if target.is_symlink():
                return
            mode = stat.S_IMODE(target.lstat().st_mode)
            needed = 0o700 if is_dir else 0o200
            if (mode & needed) != needed:
                os.chmod(target, mode | needed)
        except OSError:
            pass

    _make_writable(path, True)
    for dirpath, dirnames, filenames in os.walk(path, topdown=True, followlinks=False):
        dp = Path(dirpath)
        _make_writable(dp, True)
        for dname in dirnames:
            _make_writable(dp / dname, True)
        for fname in filenames:
            _make_writable(dp / fname, False)
    shutil.rmtree(path, ignore_errors=True)


def _wipe_partial_leg_dirs(relay_dir: Path, agent_id: str, host_leg_dir: Path | None = None) -> None:
    eff_host_leg = host_leg_dir if host_leg_dir is not None else (relay_dir / "host-legs" / agent_id)
    for partial in (
        relay_dir / "legs" / agent_id,
        eff_host_leg / "verify_tmp",
        eff_host_leg / "seed_snapshot",
    ):
        _force_rmtree_local(partial)


def _worker_slot_idx(worker: dict[str, Any], agent_id: str) -> int | None:
    ordinal = worker.get("ordinal")
    if isinstance(ordinal, int) and ordinal >= 1:
        return ordinal
    match = _common.SLOT_AGENT_RE.match(agent_id)
    return int(match.group(1)) if match else None


def _collect_referee_audit(relay_dir: Path) -> list[dict[str, Any]]:
    host_legs = relay_dir / "host-legs"
    if not host_legs.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for leg_dir in sorted(host_legs.iterdir(), key=lambda p: p.name):
        if not leg_dir.is_dir():
            continue
        events = _read_jsonl(leg_dir / "referee_events.jsonl")
        records.extend(events)
    return records


def render_relay_final_md(
    *,
    run_id: str,
    goal: str,
    project: Path,
    config: dict[str, Any],
    final_phase: str,
    finish_status: str,
    finish_reason: str,
    relay_summary: dict[str, Any],
    workers: list[dict[str, Any]],
    slot_results: list[dict[str, Any]],
    referee_events: list[dict[str, Any]],
    slot_charters: list[str] | None = None,
    charter_fallback: str | None = None,
) -> str:
    """Render deterministic `<run_dir>/relay_final.md` report."""
    direction = str(config.get("direction", "minimize"))
    unit = str(config.get("unit", ""))
    pad = f" {unit.strip()}" if unit.strip() else ""
    keep_files = list(config.get("keep_files") or [])
    swarm_mode = str(config.get("swarm_mode", "greedy"))

    baseline = relay_summary.get("baseline_score")
    incumbent = relay_summary.get("incumbent_score")
    incumbent_agent = relay_summary.get("incumbent_agent_id") or "baseline"
    incumbent_hash = relay_summary.get("incumbent_hash") or "-"
    eval_count = int(relay_summary.get("eval_count", 0))
    stalls = int(relay_summary.get("pool_consecutive_stalls", 0))
    top_candidates = relay_summary.get("top_candidates") or []
    score_history = relay_summary.get("score_history") or []
    best_dir = str(relay_summary.get("best_dir") or config.get("best_dir") or "")

    delta_str = "-"
    if baseline is not None and incumbent is not None:
        diff = float(incumbent) - float(baseline)
        if abs(float(baseline)) > 1e-12:
            pct = (diff / abs(float(baseline))) * 100.0
            delta_str = f"{diff:+.6g}{pad} ({pct:+.2f}%)"
        else:
            delta_str = f"{diff:+.6g}{pad}"

    tapered_slots = [s for s in slot_results if s.get("stop_reason") == "nelson_tapered"]
    total_ref_resets = sum(int(s.get("referee_resets", 0)) for s in slot_results)

    lines = [
        f"# Gestalt-Work Relay-Climb Final Report (`{run_id}`)",
        "",
        "## Overview",
        f"- **Goal**: {goal}",
        f"- **Mode**: `relay_climb` (swarm_mode=`{swarm_mode}`, direction=`{direction}`{pad})",
        f"- **Submission File(s)**: {', '.join(f'`{f}`' for f in keep_files)}",
        f"- **Final Phase**: `{final_phase}`",
        f"- **Run Outcome**: `{finish_status}`" + (f" — {finish_reason}" if finish_reason else ""),
        "",
        "## Score Progression",
        f"- **Baseline Score**: {_engine.format_score(float(baseline)) if baseline is not None else '-'}{pad}",
        f"- **Final Incumbent Score**: {_engine.format_score(float(incumbent)) if incumbent is not None else '-'}{pad} (delta: {delta_str})",
        f"- **Incumbent Source**: `{incumbent_agent}` (hash `{incumbent_hash}`)",
        f"- **Total Verified Evals**: {eval_count}",
        f"- **Pool Consecutive Stalls**: {stalls}",
        "- **Trajectory**: "
        + (" -> ".join(f"{_engine.format_score(float(s))}{pad}" for s in score_history) if score_history else "(none)"),
        "",
        f"## Top Diverse Candidates (diversity_top_m={config.get('diversity_top_m', 2)})",
    ]

    if top_candidates:
        lines.extend(
            [
                "| Rank | Keep Hash | Score | Agent | Slot | Wave | Snapshot Path |",
                "| ---: | --- | ---: | --- | ---: | ---: | --- |",
            ]
        )
        for rank, cand in enumerate(top_candidates[:10], start=1):
            lines.append(
                f"| {rank} | `{cand.get('keep_hash', '-')}` | "
                f"{_engine.format_score(float(cand.get('score', 0.0)))}{pad} | "
                f"`{cand.get('agent_id', '-')}` | {cand.get('slot_idx', 0)} | "
                f"{cand.get('wave', 0)} | `{cand.get('snapshot_dir', '-')}` |"
            )
    else:
        lines.append("- (no candidates recorded)")

    lines.extend(
        [
            "",
            "## Slot Summary & Nelson Tapering",
            f"- **Nelson Tapering**: enabled={bool(config.get('nelson_taper', True))}, "
            f"taper_after_waves={config.get('taper_after_waves', 2)}, "
            f"taper_width={config.get('taper_width', 1)}, "
            f"tapered_slots={len(tapered_slots)}",
            f"- **Total Referee Plateau Resets**: {total_ref_resets}",
            "",
            "| Slot | Waves | Failed | Referee Resets | Stop Reason |",
            "| ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for slot in sorted(slot_results, key=lambda item: int(item.get("slot", 0))):
        reason = str(slot.get("stop_reason", "-"))
        if slot.get("error"):
            reason = f"{reason}: {str(slot['error'])[:120]}"
        lines.append(
            f"| {slot.get('slot', '-')} | {slot.get('waves', 0)} | "
            f"{slot.get('failed_legs', 0)} | {slot.get('referee_resets', 0)} | {reason} |"
        )

    if swarm_mode == "selective":
        total_acc = sum(int(s.get("combines_accepted", 0)) for s in slot_results)
        total_rej = sum(int(s.get("combines_rejected", 0)) for s in slot_results)
        lines.extend(
            [
                "",
                "## Selective Mode Telemetry (Experimental)",
                f"- **Charter Status**: `{charter_fallback or ('active' if slot_charters else 'none')}`",
                f"- **Combine Legs**: accepted={total_acc}, rejected={total_rej}",
            ]
        )
        if slot_charters:
            for idx, charter in enumerate(slot_charters, start=1):
                lines.append(f"- **Slot {idx} Charter**: {charter}")

    if workers:
        lines.extend(
            [
                "",
                "## Per-Leg Telemetry",
                "| Agent | Slot | Wave | Status | Seed Score | Leg Best | Hint Tier | Target | Ref Checks | Stop Reason |",
                "| --- | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: | --- |",
            ]
        )
        for w in workers:
            try:
                meta = json.loads(w.get("metadata_json") or "{}")
                if not isinstance(meta, dict):
                    meta = {}
            except ValueError:
                meta = {}
            seed_s = meta.get("seed_score")
            leg_best = meta.get("leg_best_score")
            target_h = meta.get("target_hint")
            lines.append(
                f"| `{w.get('agent_id', '-')}` | {w.get('ordinal', '-')} | {w.get('generation', 1)} | "
                f"`{w.get('status', '-')}` | "
                f"{_engine.format_score(float(seed_s)) if seed_s is not None else '-'} | "
                f"{_engine.format_score(float(leg_best)) if leg_best is not None else '-'} | "
                f"`{meta.get('hint_tier') or '-'}` | "
                f"{_engine.format_score(float(target_h)) if target_h is not None else '-'} | "
                f"{int(meta.get('referee_checks', 0))} | "
                f"`{w.get('retired_reason') or meta.get('stop_reason') or '-'}` |"
            )

    lines.extend(["", f"## Referee Audit ({len(referee_events)} check(s))"])
    if referee_events:
        for ev in referee_events[-25:]:
            action_tag = "RESET" if ev.get("should_reset") else "CONTINUE"
            lines.append(
                f"- `{ev.get('agent_id', '-')}` @{ev.get('elapsed_seconds', 0)}s "
                f"(evals={ev.get('eval_count', 0)}, stalls={ev.get('consecutive_stalls', 0)}): "
                f"**{action_tag}** (score={ev.get('plateau_score', '-')}/{ev.get('threshold', 80)}) — "
                f"{str(ev.get('reason') or '')[:200]}"
            )
    else:
        lines.append("- (no referee checks fired)")

    lines.extend(
        [
            "",
            "## Safe Manual Copy-Back Commands (Project Working Tree Was Not Modified)",
            f"- Verified global best snapshot directory: `{best_dir}`",
            "```bash",
        ]
    )
    for rel in keep_files:
        src = Path(best_dir) / rel
        dst = project / rel
        lines.append(f"cp {shlex.quote(str(src))} {shlex.quote(str(dst))}")
    lines.append("```")
    return "\n".join(lines).rstrip() + "\n"


async def run_relay_workflow(
    args: dict[str, Any],
    *,
    agent: Callable[..., Any],
    phase: Callable[[str], Any],
    log: Callable[..., Any],
    conversation_id: str,
    step_index: Any,
    stagger_slice_seconds: float = DEFAULT_STAGGER_SLICE_SECONDS,
    pause_poll_seconds: float = DEFAULT_PAUSE_POLL_SECONDS,
    referee_poll_seconds: float | None = None,
) -> dict[str, Any]:
    """Execute the deterministic Gestalt-Work relay_climb clean-code optimization swarm."""
    kvasir_root, project, run_id, model, state_dir, python_bin = await _common.resolve_workflow_context(args)
    policy_text = _POLICY_PATH.read_text(encoding="utf-8") if _POLICY_PATH.is_file() else ""

    with tempfile.TemporaryDirectory(prefix=f"gestalt_relay_{run_id[:16]}_") as tmp_root:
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
        if init_status.get("mode") != "relay_climb":
            raise RuntimeError(f"Run {run_id} is mode={init_status.get('mode')!r}; expected mode='relay_climb'")
        if init_status.get("status") != "active":
            raise RuntimeError(f"Run {run_id} is not active (status={init_status.get('status')!r})")

        worker_count = int(init_status["worker_count"])
        config = dict(init_status.get("config") or {})
        keep_files = list(config["keep_files"])
        direction = str(config["direction"])
        unit = str(config.get("unit", ""))
        max_total_workers = int(config.get("max_total_workers", min(32, worker_count * 4)))
        swarm_mode = str(config.get("swarm_mode", "greedy"))
        hint_first_leg = bool(config.get("hint_first_leg", False))
        targets = [float(x) for x in (config.get("targets") or [])]
        referee_enabled = bool(config.get("referee_enabled", True))
        referee_interval_seconds = int(config.get("referee_interval_seconds", 720))
        plateau_threshold = int(config.get("plateau_threshold", 80))
        nelson_taper = bool(config.get("nelson_taper", True))
        taper_after_waves = int(config.get("taper_after_waves", 2))
        taper_width = int(config.get("taper_width", 1))
        diversity_top_m = int(config.get("diversity_top_m", 2))
        stagger_seconds = int(config.get("stagger_seconds", 5))
        eval_timeout_seconds = int(config.get("eval_timeout_seconds", 300))
        promo_gate = config.get("promotion_gate")
        confirm_runs = int(promo_gate.get("confirm_runs", 2)) if isinstance(promo_gate, dict) else 0
        harvest_timeout = max(360.0, float(eval_timeout_seconds) * (1 + confirm_runs) * 2 + 60.0)
        baseline_score = float(config["baseline_score"])
        baseline_hash = str(config.get("baseline_hash") or "")
        baseline_exact_digest = str(config.get("baseline_exact_digest") or baseline_hash or "baseline")
        relay_dir = Path(str(config.get("relay_dir") or (project / ".work" / "gestalt-work" / run_id / "relay")))
        base_dir = Path(str(config.get("base_dir") or (relay_dir / "base")))
        best_dir = Path(str(config.get("best_dir") or (relay_dir / "best")))

        index_init = _load_index_json(init_status.get("index_path"))
        goal = str((index_init.get("run") or {}).get("goal") or "(goal unavailable)")
        initial_gen_by_slot = _initial_slot_generations(
            index_init.get("workers") or init_status.get("workers") or []
        )

        island_lock = asyncio.Lock()
        islands_state: dict[int, dict[str, Any]] = {}
        if swarm_mode in {"isolated", "selective"}:
            bootstrap_src = base_dir if base_dir.is_dir() else best_dir
            is_selective = swarm_mode == "selective"
            for s_idx in range(1, worker_count + 1):
                slot_root = relay_dir / "islands" / f"slot-{s_idx:02d}"
                meta_path = slot_root / "meta.json"
                saved_meta = _read_json_dict(meta_path)
                saved_dir = str(
                    (saved_meta.get("snapshot_dir") or saved_meta.get("seed_dir"))
                    if is_selective
                    else saved_meta.get("seed_dir") or ""
                )
                if saved_meta and saved_dir and Path(saved_dir).is_dir() and saved_meta.get("score") is not None:
                    state_entry: dict[str, Any] = {
                        "seed_dir": saved_dir,
                        "score": float(saved_meta["score"]),
                        "keep_hash": str(saved_meta.get("keep_hash") or ""),
                        "exact_keep_digest": str(saved_meta.get("exact_keep_digest") or ""),
                        "score_history": [
                            float(x) for x in (saved_meta.get("score_history") or [float(saved_meta["score"])])
                        ],
                        "stalls": int(saved_meta.get("stalls", 0)),
                    }
                    if is_selective:
                        state_entry["snapshot_dir"] = saved_dir
                        state_entry["seen_digests"] = [
                            str(x) for x in (saved_meta.get("seen_digests") or []) if str(x)
                        ]
                    islands_state[s_idx] = state_entry
                else:
                    if is_selective:
                        init_dir = _write_immutable_snapshot(
                            bootstrap_src, slot_root / "snapshots", baseline_exact_digest, keep_files
                        )
                    else:
                        init_dir = slot_root / "best"
                        _copy_keep_files_local(bootstrap_src, init_dir, keep_files)
                    state_entry = {
                        "seed_dir": str(init_dir),
                        "score": baseline_score,
                        "keep_hash": baseline_hash,
                        "exact_keep_digest": baseline_exact_digest,
                        "score_history": [baseline_score],
                        "stalls": 0,
                    }
                    if is_selective:
                        state_entry["snapshot_dir"] = str(init_dir)
                        state_entry["seen_digests"] = []
                    islands_state[s_idx] = state_entry
                    _atomic_write_json(meta_path, state_entry)

        async def _apply_harvest_to_island(
            *,
            slot_idx: int | None,
            host_leg_dir: Path,
            harvested: dict[str, Any],
            starting_score: float,
            leg_stop_reason: str,
            had_exception: bool,
            is_combine_leg: bool = False,
            combine_peer_exact_digest: str | None = None,
        ) -> tuple[int, int]:
            if swarm_mode not in {"isolated", "selective"} or slot_idx is None or slot_idx not in islands_state:
                return 0, 0
            slot_root = relay_dir / "islands" / f"slot-{slot_idx:02d}"
            island_dir = slot_root / "best"
            slot_meta_path = slot_root / "meta.json"
            leg_best = harvested.get("leg_best_score")
            leg_best_hash = str(harvested.get("leg_best_hash") or "")
            leg_best_exact = str(harvested.get("leg_best_exact_digest") or "")
            non_baseline_evals = int(harvested.get("non_baseline_eval_count", 0))
            cp_dir = host_leg_dir / "best_candidate"
            acc_delta = 0
            rej_delta = 0
            async with island_lock:
                cur_state = islands_state[slot_idx]
                if swarm_mode == "selective" and is_combine_leg and combine_peer_exact_digest:
                    if (leg_stop_reason != "plateau_reset" and not had_exception) or non_baseline_evals >= 1:
                        seen_list = list(cur_state.get("seen_digests") or [])
                        if combine_peer_exact_digest not in seen_list:
                            seen_list.append(combine_peer_exact_digest)
                            cur_state["seen_digests"] = seen_list

                if swarm_mode == "selective" and is_combine_leg:
                    accepted = bool(
                        leg_best is not None
                        and cp_dir.is_dir()
                        and _engine.is_better(float(leg_best), float(starting_score), direction)
                        and bool(leg_best_exact)
                        and leg_best_exact != combine_peer_exact_digest
                    )
                else:
                    accepted = bool(
                        leg_best is not None
                        and cp_dir.is_dir()
                        and _engine.is_better(float(leg_best), float(cur_state["score"]), direction)
                    )

                if accepted and leg_best is not None:
                    if swarm_mode == "selective":
                        snap_digest = leg_best_exact or leg_best_hash or uuid.uuid4().hex[:16]
                        next_dir = _write_immutable_snapshot(
                            cp_dir, slot_root / "snapshots", snap_digest, keep_files
                        )
                        cur_state["snapshot_dir"] = str(next_dir)
                        cur_state["exact_keep_digest"] = snap_digest
                    else:
                        _copy_keep_files_local(cp_dir, island_dir, keep_files)
                        next_dir = island_dir
                        cur_state["exact_keep_digest"] = leg_best_exact
                    cur_state["seed_dir"] = str(next_dir)
                    cur_state["score"] = float(leg_best)
                    cur_state["keep_hash"] = leg_best_hash
                    cur_state["score_history"].append(float(leg_best))
                    cur_state["stalls"] = 0
                    if is_combine_leg:
                        acc_delta = 1
                else:
                    cur_state["stalls"] = int(cur_state.get("stalls", 0)) + 1
                    if is_combine_leg:
                        rej_delta = 1
                _atomic_write_json(slot_meta_path, cur_state)
            return acc_delta, rej_delta

        stale_workers = _common.find_stale_workers(init_status, index_init)
        for stale in stale_workers:
            w_id = str(stale["agent_id"])
            w_status = str(stale.get("status") or "")
            w_host_leg = relay_dir / "host-legs" / w_id
            target_st = "failed" if w_status == "running" else "not_started"
            recorded_ok, recorded_st = await _common.record_terminal_outcome(bridge, w_id, target_st, log=log)
            was_running = w_status == "running" or (recorded_ok and recorded_st == "cancelled")
            if was_running:
                leg_meta = _read_json_dict(w_host_leg / "leg_meta.json")
                stale_seed_hash = str(leg_meta.get("seed_hash") or "") or None
                raw_seed_score = leg_meta.get("seed_score")
                stale_start_score = (
                    float(raw_seed_score)
                    if raw_seed_score is not None and not isinstance(raw_seed_score, bool)
                    else None
                )
                try:
                    harvested = await bridge.relay_harvest(
                        w_id,
                        seed_hash=stale_seed_hash,
                        starting_score=stale_start_score,
                        stop_reason="reconciled_resume",
                        metadata={"reconciled_on_resume": True},
                        timeout=harvest_timeout,
                    )
                except Exception as harv_exc:
                    harvested = {"ok": False, "error": str(harv_exc)[:300]}
                    log(f"[{w_id}] resume relay-harvest raised: {harvested['error']}")
                if not harvested.get("ok"):
                    log(f"[{w_id}] resume relay-harvest failed: {harvested.get('error')}")
                    try:
                        _wipe_partial_leg_dirs(relay_dir, w_id, w_host_leg)
                    except Exception:
                        pass
                else:
                    w_slot = _worker_slot_idx(stale, w_id)
                    stale_is_combine = bool(swarm_mode == "selective" and leg_meta.get("migrant_ref_dir"))
                    stale_peer_exact = str(leg_meta.get("seed_exact_digest") or "") if stale_is_combine else None
                    eff_start = (
                        stale_start_score
                        if stale_start_score is not None
                        else (float(islands_state[w_slot]["score"]) if w_slot in islands_state else baseline_score)
                    )
                    await _apply_harvest_to_island(
                        slot_idx=w_slot,
                        host_leg_dir=w_host_leg,
                        harvested=harvested,
                        starting_score=eff_start,
                        leg_stop_reason="reconciled_resume",
                        had_exception=True,
                        is_combine_leg=stale_is_combine,
                        combine_peer_exact_digest=stale_peer_exact,
                    )
            else:
                try:
                    _wipe_partial_leg_dirs(relay_dir, w_id, w_host_leg)
                except Exception as wipe_exc:
                    log(f"[{w_id}] resume partial leg cleanup warning: {str(wipe_exc)[:300]}")
            log(f"Reconciled stale {w_status} leg {w_id} -> {recorded_st} before relay resume")

        if stale_workers:
            refreshed = await bridge.status()
            if not refreshed.get("ok"):
                raise RuntimeError(f"Failed to refresh status after relay resume reconciliation for {run_id}: {refreshed.get('error')}")
            init_status = refreshed
            index_init = _load_index_json(init_status.get("index_path"))
            initial_gen_by_slot = _initial_slot_generations(
                index_init.get("workers") or init_status.get("workers") or []
            )

        slot_charters: list[str] | None = None
        charter_fallback: str | None = None
        if swarm_mode == "selective":
            charters_path = relay_dir / "slot_charters.json"
            if charters_path.is_file():
                saved_charters = _read_json_dict(charters_path)
                parsed_saved = _engine.parse_slot_charters(saved_charters, worker_count)
                if parsed_saved is not None:
                    slot_charters = parsed_saved
                    charter_fallback = None
                else:
                    slot_charters = None
                    charter_fallback = str(saved_charters.get("charter_fallback") or "isolated_no_migration")
            else:
                excerpt_root = base_dir if base_dir.is_dir() else best_dir
                keep_excerpts = _build_keep_excerpts(excerpt_root, keep_files, max_chars_per_file=1500)
                charters_prompt = _engine.build_slot_charters_prompt(
                    goal=goal,
                    keep_files=keep_files,
                    keep_excerpts=keep_excerpts,
                    direction=direction,
                    unit=unit,
                    worker_count=worker_count,
                )
                try:
                    raw_charters = await _await_agent_handle(
                        agent(
                            prompt=charters_prompt,
                            schema=_engine.SLOT_CHARTERS_SCHEMA,
                            role="Relay Slot Charters",
                            type_name="research",
                            workspace="inherit",
                            model=model,
                        )
                    )
                    parsed_charters = _engine.parse_slot_charters(raw_charters, worker_count)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log(f"Warning: t=0 slot charter generation failed ({str(exc)[:200]}); falling back to isolated_no_migration")
                    parsed_charters = None
                if parsed_charters is not None:
                    slot_charters = parsed_charters
                    charter_fallback = None
                    _atomic_write_json(charters_path, {"charters": slot_charters, "charter_fallback": None})
                else:
                    slot_charters = None
                    charter_fallback = "isolated_no_migration"
                    log("Warning: invalid t=0 slot charters; disabling selective migration (isolated_no_migration)")
                    _atomic_write_json(charters_path, {"charters": None, "charter_fallback": charter_fallback})
        charters_active = bool(slot_charters is not None and len(slot_charters) == worker_count)

        async def slot_loop(slot_idx: int) -> dict[str, Any]:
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
            waves_run = 0
            failed_legs = 0
            referee_resets = 0
            combines_accepted = 0
            combines_rejected = 0
            consecutive_failures = 0
            stop_reason = "completed"
            slot_charter_text = (
                slot_charters[slot_idx - 1] if (swarm_mode == "selective" and charters_active and slot_charters) else None
            )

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

                relay_st = await bridge.relay_status()
                if not relay_st.get("ok"):
                    relay_st = st.get("relay_progress") or {}

                incumbent_score = float(
                    relay_st.get("incumbent_score")
                    if relay_st.get("incumbent_score") is not None
                    else baseline_score
                )
                incumbent_hash = str(relay_st.get("incumbent_hash") or baseline_hash)
                live_best_dir = str(relay_st.get("best_dir") or best_dir)
                pool_stalls = int(relay_st.get("pool_consecutive_stalls", 0))
                raw_top_cands = list(relay_st.get("top_candidates") or [])
                valid_top_cands = [
                    c for c in raw_top_cands
                    if isinstance(c, dict) and c.get("snapshot_dir") and Path(str(c["snapshot_dir"])).is_dir()
                ]

                next_wave = gen + 1
                improved_over_baseline = _engine.is_better(incumbent_score, baseline_score, direction)
                if _engine.should_nelson_taper(
                    slot_idx,
                    next_wave,
                    nelson_taper=nelson_taper,
                    taper_after_waves=taper_after_waves,
                    taper_width=taper_width,
                    worker_count=worker_count,
                    improved_over_baseline=improved_over_baseline,
                    swarm_mode=swarm_mode,
                ):
                    log(
                        f"[slot {slot_idx}] Nelson tapering retired slot before wave {next_wave} "
                        f"(taper_after_waves={taper_after_waves}, taper_width={taper_width})"
                    )
                    stop_reason = "nelson_tapered"
                    break

                gen_stats = st.get("generation_stats") or {}
                if int(gen_stats.get("total_prepared", 0)) >= max_total_workers:
                    stop_reason = "budget_exhausted"
                    break

                island_best_snap: dict[str, Any] | None = None
                island_score_history: list[float] = [baseline_score]
                island_stalls = 0
                combine_peer_slot: int | None = None
                combine_peer_exact_digest: str | None = None
                combine_migrant_ref_dir: str | None = None
                combine_migrant_ref_score: float | None = None

                if swarm_mode in {"isolated", "selective"}:
                    async with island_lock:
                        cur_local = dict(islands_state[slot_idx])
                        island_best_snap = cur_local
                        island_score_history = list(cur_local.get("score_history") or [baseline_score])
                        island_stalls = int(cur_local.get("stalls", 0))
                        if swarm_mode == "selective":
                            peer_snaps = {k: dict(v) for k, v in islands_state.items() if k != slot_idx}
                            local_seen = set(cur_local.get("seen_digests") or [])
                            mig = _engine.select_selective_migration(
                                slot_idx,
                                next_wave,
                                local_island=cur_local,
                                peer_islands=peer_snaps,
                                seen_digests=local_seen,
                                direction=direction,
                                charters_active=charters_active,
                            )
                        else:
                            mig = {"action": "ignore"}
                else:
                    mig = {"action": "ignore"}

                seed_choice = _engine.select_seed_for_slot(
                    slot_idx,
                    next_wave,
                    swarm_mode=swarm_mode,
                    top_candidates=valid_top_cands,
                    best_dir=live_best_dir,
                    incumbent_score=incumbent_score,
                    incumbent_hash=incumbent_hash,
                    island_best=island_best_snap,
                    taper_after_waves=taper_after_waves,
                    diversity_top_m=diversity_top_m,
                    nelson_taper=nelson_taper,
                )
                if (
                    swarm_mode == "selective"
                    and mig.get("action") == "combine"
                    and Path(str(mig.get("seed_dir") or "")).is_dir()
                    and Path(str(mig.get("migrant_ref_dir") or "")).is_dir()
                ):
                    seed_choice = {
                        "seed_dir": str(mig["seed_dir"]),
                        "score": float(mig["seed_score"]),
                        "keep_hash": str(mig.get("seed_keep_hash") or ""),
                        "exact_keep_digest": str(mig.get("seed_exact_digest") or ""),
                        "source": "selective_combine",
                    }
                    combine_peer_slot = int(mig["peer_slot"])
                    combine_peer_exact_digest = str(mig["seed_exact_digest"])
                    combine_migrant_ref_dir = str(mig["migrant_ref_dir"])
                    combine_migrant_ref_score = float(mig["migrant_ref_score"])

                seed_dir = str(seed_choice["seed_dir"])
                starting_score = float(seed_choice["score"])
                if not Path(seed_dir).is_dir():
                    if swarm_mode in {"isolated", "selective"}:
                        if base_dir.is_dir():
                            seed_dir = str(base_dir)
                            starting_score = baseline_score
                            seed_choice = {
                                "seed_dir": seed_dir,
                                "score": baseline_score,
                                "keep_hash": baseline_hash,
                                "exact_keep_digest": baseline_exact_digest,
                                "source": "base_fallback",
                            }
                        else:
                            seed_dir = live_best_dir
                            starting_score = incumbent_score
                            seed_choice = {
                                "seed_dir": seed_dir,
                                "score": incumbent_score,
                                "keep_hash": incumbent_hash,
                                "source": "global_incumbent_fallback",
                            }
                    elif Path(live_best_dir).is_dir():
                        seed_dir = live_best_dir
                        starting_score = incumbent_score
                        seed_choice = {
                            "seed_dir": seed_dir,
                            "score": incumbent_score,
                            "keep_hash": incumbent_hash,
                            "source": "global_incumbent",
                        }
                    elif base_dir.is_dir():
                        seed_dir = str(base_dir)
                        starting_score = baseline_score
                        seed_choice = {
                            "seed_dir": seed_dir,
                            "score": baseline_score,
                            "keep_hash": baseline_hash,
                            "exact_keep_digest": baseline_exact_digest,
                            "source": "base_fallback",
                        }
                wave_stalls = (
                    pool_stalls // max(worker_count, 1)
                    if swarm_mode == "greedy"
                    else island_stalls
                )
                score_history = (
                    list(relay_st.get("score_history") or [baseline_score, starting_score])
                    if swarm_mode == "greedy"
                    else list(island_score_history)
                )

                gen = next_wave
                agent_id = f"s{slot_idx}-g{gen}"
                prep = await bridge.prepare(agent_id, followup_of=prev_agent_id)
                if not prep.get("ok"):
                    err_text = str(prep.get("error") or "")
                    log(f"[slot {slot_idx}] prepare({agent_id}) stopped gracefully: {err_text}")
                    stop_reason = "budget_exhausted" if "budget" in err_text.lower() else "prepare_stopped"
                    break

                leg_idx_0based = (
                    0
                    if (
                        next_wave == 1
                        and (
                            swarm_mode != "greedy"
                            or not _engine.is_better(starting_score, baseline_score, direction)
                        )
                    )
                    else max(next_wave - 1, 1)
                )
                policy_kind, milestone_val = _engine.select_target_policy(
                    leg_idx_0based,
                    starting_score,
                    hint_first_leg=hint_first_leg,
                    targets=targets,
                    baseline_score=baseline_score,
                    direction=direction,
                )
                if swarm_mode == "selective" and policy_kind == "dynamic_stretch":
                    policy_kind = "unhinted"
                hint_tier: str | None = None
                target_hint: float | None = None
                if policy_kind == "milestone":
                    target_hint = milestone_val
                elif policy_kind == "dynamic_stretch":
                    parallel_portfolio = swarm_mode == "greedy" and worker_count > 1
                    hint_tier = _engine.select_hint_tier(
                        slot_idx - 1,
                        next_wave,
                        wave_stalls,
                        parallel_portfolio,
                    )
                    hint_prompt = _engine.build_stretch_hint_prompt(
                        goal=goal,
                        direction=direction,
                        unit=unit,
                        baseline_score=baseline_score,
                        score_history=score_history,
                        current_best=starting_score,
                        tier=hint_tier,
                    )
                    try:
                        raw_hint = await _await_agent_handle(
                            agent(
                                prompt=hint_prompt,
                                schema=_engine.STRETCH_HINT_SCHEMA,
                                role=f"Relay Hint {agent_id}",
                                type_name="research",
                                workspace="inherit",
                                model=model,
                            )
                        )
                        target_hint = _engine.parse_stretch_hint(
                            raw_hint,
                            direction=direction,
                            current_best=starting_score,
                            tier=hint_tier,
                        )
                    except asyncio.CancelledError:
                        await _common.record_terminal_outcome(bridge, agent_id, "not_started", log=log)
                        raise
                    except Exception:
                        target_hint = _engine.fallback_stretch_target(direction, starting_score, hint_tier)

                started = False
                terminal_status: str | None = None
                had_exception = False
                leg_stop_reason = "completed"
                staged_seed_hash: str | None = None
                host_leg_dir = relay_dir / "host-legs" / agent_id
                referee_checks: list[dict[str, Any]] = []
                referee_triggered_reset = False
                started_at = time.monotonic()

                is_combine_leg = seed_choice.get("source") == "selective_combine"
                work_dir = ""
                staged_migrant_ref_dir: str | None = None
                seed_snapshot_dir = host_leg_dir / "seed_snapshot"
                try:
                    staged = await bridge.relay_stage(
                        agent_id,
                        seed_dir=seed_dir,
                        seed_score=starting_score,
                        migrant_ref_dir=combine_migrant_ref_dir if is_combine_leg else None,
                    )
                    if not staged.get("ok"):
                        raise RuntimeError(f"relay-stage failed: {staged.get('error', 'unknown error')}")
                    work_dir = str(staged["work_dir"])
                    leg_tmp_dir = str(staged["tmp_dir"])
                    host_leg_dir = Path(str(staged["host_leg_dir"]))
                    staged_seed_hash = str(staged.get("seed_hash") or "")
                    staged_migrant_ref_dir = staged.get("migrant_ref_dir")
                    seed_snapshot_dir = Path(str(staged.get("seed_snapshot_dir") or (host_leg_dir / "seed_snapshot")))

                    host_agent_id = f"wf:{conversation_id}:{step_index}:{agent_id}"[:1024]
                    rec = await bridge.record(agent_id, "started", host_agent_id=host_agent_id)
                    if not rec.get("ok"):
                        raise RuntimeError(f"record(started) failed: {rec.get('error', 'unknown error')}")
                    started = True
                    started_at = time.monotonic()

                    prompt = _engine.build_relay_worker_prompt(
                        goal=goal,
                        keep_files=keep_files,
                        direction=direction,
                        unit=unit,
                        starting_score=starting_score,
                        work_dir=work_dir,
                        tmp_dir=leg_tmp_dir,
                        eval_command_cli=bridge.relay_eval_command(agent_id),
                        agent_id=agent_id,
                        slot_idx=slot_idx,
                        wave=next_wave,
                        stretch_target=target_hint,
                        hint_tier=hint_tier,
                        active_directives=st.get("active_directives") or [],
                        policy_text=policy_text,
                        phase=cur_phase,
                        slot_charter=slot_charter_text,
                        migrant_ref_dir=staged_migrant_ref_dir,
                        migrant_ref_score=combine_migrant_ref_score if staged_migrant_ref_dir else None,
                    )

                    worker_handle = agent(
                        prompt=prompt,
                        schema=_engine.RELAY_LEG_SCHEMA,
                        role=f"Relay S{slot_idx}·W{next_wave}",
                        type_name="self",
                        workspace="inherit",
                        model=model,
                    )

                    pad_unit = f" {unit.strip()}" if unit.strip() else ""
                    combine_banner = (
                        f"[COMBINE_LEG] Merging peer seed ({_engine.format_score(starting_score)}{pad_unit}) "
                        f"with local island_best ({_engine.format_score(float(combine_migrant_ref_score))}{pad_unit}) "
                        "in read-only migrant_ref/"
                        if is_combine_leg and combine_migrant_ref_score is not None
                        else ""
                    )

                    first_floor = _referee.min_elapsed_before_referee(
                        referee_interval_seconds,
                        wave_stalls,
                    )

                    async def _check_relay_referee(_check_idx: int, elapsed: float) -> dict[str, Any] | None:
                        eval_events = _read_jsonl(host_leg_dir / "eval_events.jsonl")
                        eval_summary, activity_digest = _format_referee_inputs(
                            starting_score=starting_score,
                            direction=direction,
                            unit=unit,
                            eval_events=eval_events,
                            elapsed_seconds=elapsed,
                            agent_id=agent_id,
                            slot_idx=slot_idx,
                            wave=next_wave,
                            combine_banner=combine_banner,
                        )
                        code_diff = await asyncio.to_thread(
                            _build_leg_code_diff,
                            seed_snapshot_dir,
                            host_leg_dir / "best_candidate",
                            Path(work_dir),
                            keep_files,
                        )
                        ref_prompt = _referee.build_two_gate_referee_prompt(
                            mode="relay_climb",
                            goal=goal,
                            elapsed_seconds=elapsed,
                            activity_digest=activity_digest,
                            eval_summary=eval_summary,
                            consecutive_stalls=wave_stalls,
                            code_diff=code_diff,
                        )
                        try:
                            ref_raw = await _await_agent_handle(
                                agent(
                                    prompt=ref_prompt,
                                    schema=_referee.REFEREE_VERDICT_SCHEMA,
                                    role=f"Relay Referee {agent_id}",
                                    type_name="research",
                                    workspace="inherit",
                                    model=model,
                                )
                            )
                            verdict = _referee.parse_referee_verdict(
                                ref_raw,
                                threshold=plateau_threshold,
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            verdict = _referee.parse_referee_verdict(
                                None,
                                threshold=plateau_threshold,
                            )
                            verdict["reason"] = _referee.sanitize_snippet(
                                f"referee call error ({exc}); defaulting to CONTINUE",
                                220,
                            )
                        _append_jsonl(
                            host_leg_dir / "referee_events.jsonl",
                            {
                                "agent_id": agent_id,
                                "slot_idx": slot_idx,
                                "wave": next_wave,
                                "elapsed_seconds": round(elapsed, 2),
                                "eval_count": len(eval_events),
                                "consecutive_stalls": wave_stalls,
                                **verdict,
                                "ts_ns": time.time_ns(),
                            },
                        )
                        referee_checks.append(verdict)
                        log(
                            f"[{agent_id}] referee check #{len(referee_checks)} at {elapsed:.1f}s: "
                            f"decision={verdict['decision']} score={verdict['plateau_score']}/{verdict['threshold']}"
                        )
                        return verdict

                    res, reset_reason = await _common.run_monitored_worker(
                        worker_handle,
                        started_at=started_at,
                        referee_enabled=referee_enabled,
                        referee_interval_seconds=float(referee_interval_seconds),
                        first_check_delay=first_floor,
                        check_referee=_check_relay_referee,
                        poll_slice_seconds=referee_poll_seconds,
                        log=log,
                        label=agent_id,
                    )
                    if reset_reason is not None:
                        referee_triggered_reset = True
                        terminal_status = "cancelled"
                        leg_stop_reason = "plateau_reset"
                        referee_resets += 1
                        log(f"[{agent_id}] reset cleanly by plateau referee: {reset_reason}")
                    else:
                        terminal_status = "ended"
                        if isinstance(res, dict) and res.get("outcome"):
                            leg_stop_reason = str(res["outcome"])
                        else:
                            leg_stop_reason = "completed"
                        log(
                            f"[{agent_id}] leg ended outcome={leg_stop_reason} "
                            f"seed={_engine.format_score(starting_score)} tier={hint_tier or '-'}"
                        )
                except asyncio.CancelledError:
                    terminal_status = "cancelled" if started else "not_started"
                    leg_stop_reason = "cancelled"
                    had_exception = True
                    failed_legs += 1
                    raise
                except Exception as exc:
                    had_exception = True
                    failed_legs += 1
                    terminal_status = "failed" if started else "not_started"
                    leg_stop_reason = "leg_error"
                    log(f"[{agent_id}] leg failed (isolated): {str(exc)[:300]}")
                finally:
                    bridge_cleanup_failed = False
                    final_status = terminal_status or ("failed" if started else "not_started")
                    recorded_terminal, _ = await _common.record_terminal_outcome(
                        bridge, agent_id, final_status, log=log
                    )
                    if not recorded_terminal:
                        bridge_cleanup_failed = True

                    if not started:
                        try:
                            _wipe_partial_leg_dirs(relay_dir, agent_id, host_leg_dir)
                        except Exception as wipe_exc:
                            log(f"[{agent_id}] warning: partial leg cleanup failed: {str(wipe_exc)[:300]}")
                    else:
                        leg_meta_patch: dict[str, Any] = {
                            "hint_tier": hint_tier,
                            "target_hint": target_hint,
                            "seed_score": starting_score,
                            "seed_source": seed_choice.get("source"),
                            "referee_checks": len(referee_checks),
                            "referee_reset": referee_triggered_reset,
                        }
                        if swarm_mode == "selective":
                            leg_meta_patch["migration_action"] = "combine" if is_combine_leg else "ignore"
                            if is_combine_leg:
                                leg_meta_patch["migration_peer_slot"] = combine_peer_slot
                                leg_meta_patch["migrant_ref_score"] = combine_migrant_ref_score
                            if charter_fallback:
                                leg_meta_patch["charter_fallback"] = charter_fallback

                        try:
                            harvested = await bridge.relay_harvest(
                                agent_id,
                                seed_hash=staged_seed_hash,
                                starting_score=starting_score,
                                stop_reason=leg_stop_reason,
                                metadata=leg_meta_patch,
                                timeout=harvest_timeout,
                            )
                        except Exception as harv_exc:
                            bridge_cleanup_failed = True
                            harvested = {"ok": False, "error": str(harv_exc)[:300]}
                            log(f"[{agent_id}] warning: relay-harvest raised: {harvested['error']}")

                        if not harvested.get("ok"):
                            bridge_cleanup_failed = True
                            log(f"[{agent_id}] warning: relay-harvest failed: {harvested.get('error')}")
                            try:
                                _wipe_partial_leg_dirs(relay_dir, agent_id, host_leg_dir)
                            except Exception:
                                pass
                        else:
                            acc_d, rej_d = await _apply_harvest_to_island(
                                slot_idx=slot_idx,
                                host_leg_dir=host_leg_dir,
                                harvested=harvested,
                                starting_score=starting_score,
                                leg_stop_reason=leg_stop_reason,
                                had_exception=had_exception,
                                is_combine_leg=is_combine_leg,
                                combine_peer_exact_digest=combine_peer_exact_digest,
                            )
                            combines_accepted += acc_d
                            combines_rejected += rej_d

                if started:
                    waves_run += 1
                    prev_agent_id = agent_id

                if had_exception or bridge_cleanup_failed:
                    consecutive_failures += 1
                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        log(f"[slot {slot_idx}] closing slot after {consecutive_failures} consecutive failed legs")
                        stop_reason = "consecutive_failures"
                        break
                else:
                    consecutive_failures = 0

            return _slot_result(
                slot_idx,
                waves=waves_run,
                failed_legs=failed_legs,
                referee_resets=referee_resets,
                stop_reason=stop_reason,
                combines_accepted=combines_accepted,
                combines_rejected=combines_rejected,
            )

        phase("Relay-Climb Swarm")
        log(
            f"Starting Gestalt-Work relay_climb run={run_id} slots={worker_count} "
            f"max_legs={max_total_workers} swarm_mode={swarm_mode} direction={direction} "
            f"baseline={_engine.format_score(baseline_score)} diversity_top_m={diversity_top_m} "
            f"nelson_taper={nelson_taper}"
        )
        slot_results = await _common.gather_slot_results(
            [slot_loop(i) for i in range(1, worker_count + 1)],
            error_factory=lambda idx, err: _slot_result(
                idx, failed_legs=1, stop_reason="slot_exception", error=err
            ),
            log=log,
        )

        phase("Landing & Summary")
        final_status, index_data = await _common.load_landing_status(
            bridge, run_id, release_abandoned=False
        )

        final_relay = await bridge.relay_status()
        if not final_relay.get("ok"):
            final_relay = final_status.get("relay_progress") or {}

        workers_all = index_data.get("workers") or final_status.get("workers") or []
        final_phase = str(final_status.get("phase", "exploring"))
        referee_events = _collect_referee_audit(relay_dir)

        eval_count = int(final_relay.get("eval_count", 0))
        total_waves = sum(int(s.get("waves", 0)) for s in slot_results)
        total_failed_legs = sum(int(s.get("failed_legs", 0)) for s in slot_results)
        failed_slots = [
            s
            for s in slot_results
            if s.get("stop_reason") in _common.FAILED_SLOT_STOP_REASONS
        ]
        prepare_stopped_slots = [
            s for s in slot_results if s.get("stop_reason") == "prepare_stopped"
        ]
        if final_phase == "stopping":
            finish_status = "stopped"
            finish_reason = "Run stopped via phase=stopping."
        elif failed_slots and (len(failed_slots) == len(slot_results) or eval_count == 0):
            finish_status = "partial"
            if len(failed_slots) == len(slot_results):
                finish_reason = f"All {len(failed_slots)} slot(s) failed."
            else:
                finish_reason = f"{len(failed_slots)} slot(s) failed with zero verified evaluations."
        elif total_waves == 0 and (prepare_stopped_slots or total_failed_legs > 0):
            finish_status = "partial"
            parts: list[str] = []
            if prepare_stopped_slots:
                parts.append(f"{len(prepare_stopped_slots)} slot(s) stopped during prepare")
            if total_failed_legs > 0:
                parts.append(f"{total_failed_legs} failed leg(s)")
            finish_reason = "Zero waves completed: " + ", ".join(parts) + "."
        elif eval_count == 0 and (total_failed_legs > 0 or prepare_stopped_slots):
            finish_status = "partial"
            parts = []
            if total_failed_legs > 0:
                parts.append(f"{total_failed_legs} failed leg(s)")
            if prepare_stopped_slots:
                parts.append(f"{len(prepare_stopped_slots)} slot(s) stopped during prepare")
            finish_reason = "Zero verified evaluations: " + ", ".join(parts) + "."
        else:
            finish_status = "completed"
            finish_reason = ""

        run_dir = state_dir / "gestalt-work" / "runs" / run_id
        relay_final_path = run_dir / "relay_final.md"
        report_md = render_relay_final_md(
            run_id=run_id,
            goal=goal,
            project=project,
            config=config,
            final_phase=final_phase,
            finish_status=finish_status,
            finish_reason=finish_reason,
            relay_summary=final_relay,
            workers=workers_all,
            slot_results=slot_results,
            referee_events=referee_events,
            slot_charters=slot_charters,
            charter_fallback=charter_fallback,
        )
        finish_ok, finish_status, final_delivery_path, finish_error = await _common.finalize_landing(
            bridge,
            run_id=run_id,
            final_status=final_status,
            report_path=relay_final_path,
            report_md=report_md,
            finish_status=finish_status,
            finish_reason=finish_reason,
            log=log,
        )

        summary: dict[str, Any] = {
            "ok": finish_ok,
            "run_id": run_id,
            "mode": "relay_climb",
            "status": finish_status,
            "phase": final_phase,
            "baseline_score": final_relay.get("baseline_score", baseline_score),
            "incumbent_score": final_relay.get("incumbent_score", baseline_score),
            "incumbent_agent_id": final_relay.get("incumbent_agent_id"),
            "incumbent_hash": final_relay.get("incumbent_hash"),
            "eval_count": int(final_relay.get("eval_count", 0)),
            "best_dir": str(final_relay.get("best_dir") or best_dir),
            "relay_final_path": str(relay_final_path),
            "final_delivery_path": final_delivery_path,
            "slot_results": slot_results,
            "referee_checks": len(referee_events),
        }
        if finish_reason:
            summary["reason"] = finish_reason
        if finish_error:
            summary["finish_error"] = finish_error

        log(
            f"Finalized relay_climb run={run_id} status={finish_status} "
            f"baseline={_engine.format_score(float(summary['baseline_score']))} "
            f"incumbent={_engine.format_score(float(summary['incumbent_score']))} "
            f"evals={summary['eval_count']} report={relay_final_path}"
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
