"""Zero-LLM-Parent deterministic clean-code relay swarm supervisor for Gestalt-Work relay_climb mode.

Loaded by `relay_workflow.wf` inside Antigravity's `run_workflow` runtime (and
directly importable as standard Python for verification). Uses ONLY Python
standard library modules, loads sibling stdlib modules via file location, and
invokes `<kvasir_root>/delphi/cli.py` via async subprocesses.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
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
_resolve_python_bin = _common.resolve_python_bin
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
) -> tuple[str, str]:
    pad = f" {unit.strip()}" if unit.strip() else ""
    best_so_far = float(starting_score)
    any_imp = False
    entries = [f"inherited_seed={_engine.format_score(starting_score)}"]
    for idx, ev in enumerate(eval_events, start=1):
        raw_score = ev.get("score")
        if raw_score is None or isinstance(raw_score, bool):
            continue
        sc = float(raw_score)
        is_imp = _engine.is_better(sc, best_so_far, direction)
        if is_imp:
            best_so_far = sc
            any_imp = True
        is_best = is_imp or bool(ev.get("improved"))
        tag = " [NEW BEST]" if is_best else ""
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
    if eval_events:
        recent_lines = []
        for idx, ev in enumerate(eval_events[-12:], start=max(1, len(eval_events) - 11)):
            dur = ev.get("duration_ms", 0)
            kh = str(ev.get("keep_hash") or "-")[:8]
            imp = "NEW_BEST" if ev.get("improved") else "no_gain"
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
    return eval_summary, activity_digest


def _copy_keep_files_local(src_dir: Path, dst_dir: Path, keep_files: list[str]) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for rel in keep_files:
        src = src_dir / rel
        if not src.is_file():
            continue
        dst = dst_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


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
        baseline_score = float(config["baseline_score"])
        baseline_hash = str(config.get("baseline_hash") or "")
        relay_dir = Path(str(config.get("relay_dir") or (project / ".work" / "gestalt-work" / run_id / "relay")))
        best_dir = Path(str(config.get("best_dir") or (relay_dir / "best")))

        index_init = _load_index_json(init_status.get("index_path"))
        goal = str((index_init.get("run") or {}).get("goal") or "(goal unavailable)")
        initial_gen_by_slot = _initial_slot_generations(init_status.get("workers") or [])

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
            consecutive_failures = 0
            stop_reason = "completed"

            island_dir = relay_dir / "islands" / f"slot-{slot_idx:02d}" / "best"
            island_best: dict[str, Any] | None = None
            island_score_history: list[float] = [baseline_score]
            island_stalls = 0
            if swarm_mode == "isolated":
                _copy_keep_files_local(best_dir, island_dir, keep_files)
                island_best = {
                    "seed_dir": str(island_dir),
                    "score": baseline_score,
                    "keep_hash": baseline_hash,
                }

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
                eval_count = int(relay_st.get("eval_count", 0))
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

                seed_choice = _engine.select_seed_for_slot(
                    slot_idx,
                    next_wave,
                    swarm_mode=swarm_mode,
                    top_candidates=valid_top_cands,
                    best_dir=live_best_dir,
                    incumbent_score=incumbent_score,
                    incumbent_hash=incumbent_hash,
                    island_best=island_best,
                    taper_after_waves=taper_after_waves,
                    diversity_top_m=diversity_top_m,
                )
                seed_dir = str(seed_choice["seed_dir"])
                if not Path(seed_dir).is_dir():
                    seed_dir = live_best_dir
                starting_score = float(seed_choice["score"])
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

                # Compute stretch target policy (Leg 1 unhinted unless hint_first_leg).
                leg_idx_0based = (
                    0
                    if (next_wave == 1 and eval_count == 0 and not improved_over_baseline)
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
                        await bridge.record(agent_id, "not_started")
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
                referee_reset_reason = ""
                started_at = time.monotonic()

                try:
                    staged = await bridge.relay_stage(
                        agent_id,
                        seed_dir=seed_dir,
                        seed_score=starting_score,
                    )
                    if not staged.get("ok"):
                        raise RuntimeError(f"relay-stage failed: {staged.get('error', 'unknown error')}")
                    work_dir = str(staged["work_dir"])
                    leg_tmp_dir = str(staged["tmp_dir"])
                    host_leg_dir = Path(str(staged["host_leg_dir"]))
                    staged_seed_hash = str(staged.get("seed_hash") or "")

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
                    )

                    worker_handle = agent(
                        prompt=prompt,
                        schema=_engine.RELAY_LEG_SCHEMA,
                        role=f"Relay S{slot_idx}·W{next_wave}",
                        type_name="self",
                        workspace="inherit",
                        model=model,
                    )
                    worker_task = asyncio.create_task(_await_agent_handle(worker_handle))

                    watchdog_task: asyncio.Task[None] | None = None
                    if referee_enabled and referee_interval_seconds > 0:
                        async def _referee_watchdog() -> None:
                            nonlocal referee_triggered_reset, referee_reset_reason
                            first_floor = _referee.min_elapsed_before_referee(
                                referee_interval_seconds,
                                wave_stalls,
                            )
                            next_check_at = first_floor
                            step_sleep = (
                                float(referee_poll_seconds)
                                if referee_poll_seconds is not None
                                else min(0.25, max(0.05, referee_interval_seconds / 4.0))
                            )
                            while not worker_task.done():
                                elapsed = time.monotonic() - started_at
                                if elapsed < next_check_at:
                                    await asyncio.sleep(min(step_sleep, max(0.02, next_check_at - elapsed)))
                                    continue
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
                                )
                                ref_prompt = _referee.build_two_gate_referee_prompt(
                                    mode="relay_climb",
                                    goal=goal,
                                    elapsed_seconds=elapsed,
                                    activity_digest=activity_digest,
                                    eval_summary=eval_summary,
                                    consecutive_stalls=wave_stalls,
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
                                if verdict["should_reset"]:
                                    referee_triggered_reset = True
                                    referee_reset_reason = verdict["reason"]
                                    worker_task.cancel()
                                    return
                                next_check_at = (time.monotonic() - started_at) + max(
                                    float(referee_interval_seconds),
                                    0.1,
                                )

                        watchdog_task = asyncio.create_task(_referee_watchdog())

                    try:
                        res = await worker_task
                    except asyncio.CancelledError:
                        if referee_triggered_reset:
                            terminal_status = "cancelled"
                            leg_stop_reason = "plateau_reset"
                            referee_resets += 1
                            log(f"[{agent_id}] reset cleanly by plateau referee: {referee_reset_reason}")
                        else:
                            terminal_status = "cancelled" if started else "not_started"
                            leg_stop_reason = "cancelled"
                            had_exception = True
                            failed_legs += 1
                            raise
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
                    finally:
                        if watchdog_task is not None and not watchdog_task.done():
                            watchdog_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await watchdog_task
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    had_exception = True
                    failed_legs += 1
                    terminal_status = "failed" if started else "not_started"
                    leg_stop_reason = "leg_error"
                    log(f"[{agent_id}] leg failed (isolated): {str(exc)[:300]}")
                finally:
                    await bridge.record(agent_id, terminal_status or ("failed" if started else "not_started"))
                    leg_meta_patch = {
                        "hint_tier": hint_tier,
                        "target_hint": target_hint,
                        "seed_score": starting_score,
                        "seed_source": seed_choice.get("source"),
                        "referee_checks": len(referee_checks),
                        "referee_reset": referee_triggered_reset,
                    }
                    harvested = await bridge.relay_harvest(
                        agent_id,
                        seed_hash=staged_seed_hash,
                        starting_score=starting_score,
                        stop_reason=leg_stop_reason,
                        metadata=leg_meta_patch,
                    )
                    if not harvested.get("ok"):
                        log(f"[{agent_id}] warning: relay-harvest failed: {harvested.get('error')}")
                    elif swarm_mode == "isolated" and island_best is not None:
                        leg_best = harvested.get("leg_best_score")
                        cp_dir = host_leg_dir / "best_candidate"
                        if (
                            leg_best is not None
                            and cp_dir.is_dir()
                            and _engine.is_better(float(leg_best), float(island_best["score"]), direction)
                        ):
                            _copy_keep_files_local(cp_dir, island_dir, keep_files)
                            island_best = {
                                "seed_dir": str(island_dir),
                                "score": float(leg_best),
                                "keep_hash": "",
                            }
                            island_score_history.append(float(leg_best))
                            island_stalls = 0
                        else:
                            island_stalls += 1

                waves_run += 1
                if started:
                    prev_agent_id = agent_id

                if had_exception:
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
            )

        phase("Relay-Climb Swarm")
        log(
            f"Starting Gestalt-Work relay_climb run={run_id} slots={worker_count} "
            f"max_legs={max_total_workers} swarm_mode={swarm_mode} direction={direction} "
            f"baseline={_engine.format_score(baseline_score)} diversity_top_m={diversity_top_m} "
            f"nelson_taper={nelson_taper}"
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
                    _slot_result(idx, failed_legs=1, stop_reason="slot_exception", error=str(item)[:300])
                )
            else:
                slot_results.append(item)

        phase("Landing & Summary")
        final_status = await bridge.status()
        if not final_status.get("ok"):
            raise RuntimeError(f"Failed to read final status for {run_id}: {final_status.get('error')}")

        final_status = await _common.cleanup_unfinished_workers(bridge, final_status, release_abandoned=False)

        final_relay = await bridge.relay_status()
        if not final_relay.get("ok"):
            final_relay = final_status.get("relay_progress") or {}

        index_data = _load_index_json(final_status.get("index_path"))
        workers_all = index_data.get("workers") or final_status.get("workers") or []
        final_phase = str(final_status.get("phase", "exploring"))
        referee_events = _collect_referee_audit(relay_dir)

        failed_slots = [
            s
            for s in slot_results
            if s.get("stop_reason") in {"consecutive_failures", "slot_exception", "status_error"}
        ]
        if final_phase == "stopping":
            finish_status = "stopped"
            finish_reason = "Run stopped via phase=stopping."
        elif failed_slots and int(final_relay.get("eval_count", 0)) == 0:
            finish_status = "partial"
            finish_reason = f"{len(failed_slots)} slot(s) failed with zero verified evaluations."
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
        )
        _atomic_write_text(relay_final_path, report_md)

        final_delivery_path = str(relay_final_path)
        finish_ok = True
        finish_error: str | None = None
        if final_status.get("status") == "active":
            finish_res = await bridge.finish(relay_final_path, status=finish_status, reason=finish_reason)
            if finish_res.get("ok"):
                final_delivery_path = str(finish_res.get("file_path") or relay_final_path)
            else:
                finish_ok = False
                finish_error = str(finish_res.get("error") or "finish failed")
                log(f"Warning: finish() returned error: {finish_error}")
        else:
            finish_status = str(final_status.get("status"))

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
