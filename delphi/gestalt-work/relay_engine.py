"""Stdlib-only decision engine for Gestalt-Work relay_climb mode.

Implements pure algorithmic policies shared between `relay_workflow.py` (which runs
inside AGY's isolated `run_workflow` Python) and tests:
- NanoClimb multi-tier numeric stretch targets (`tight` / `medium` / `bold`) + deterministic fallback
- Anti-crowding-out Top-M structural diversity seed selection during early plastic waves
- Nelson Tapering (wide early exploration waves -> narrow late polishing)
- Zero-prose code-only baton worker prompts
"""
from __future__ import annotations

import json
import math
import sys
from typing import Any


__all__ = [
    "MIN_ABSOLUTE_SCORE_DELTA",
    "MIN_REMAINING_STEP_FRACTION",
    "HINT_TIGHT",
    "HINT_MEDIUM",
    "HINT_BOLD",
    "HINT_TIERS",
    "SELECTIVE_WARMUP_WAVES",
    "SELECTIVE_MIGRATION_INTERVAL_WAVES",
    "STRETCH_HINT_SCHEMA",
    "SLOT_CHARTERS_SCHEMA",
    "RELAY_LEG_SCHEMA",
    "is_better",
    "comparator_phrase",
    "format_score",
    "select_hint_tier",
    "select_target_policy",
    "fallback_stretch_target",
    "build_stretch_hint_prompt",
    "parse_stretch_hint",
    "select_seed_for_slot",
    "select_selective_migration",
    "build_slot_charters_prompt",
    "parse_slot_charters",
    "should_nelson_taper",
    "build_relay_worker_prompt",
]

MIN_ABSOLUTE_SCORE_DELTA: float = 1e-9
MIN_REMAINING_STEP_FRACTION: float = 0.25

HINT_TIGHT: str = "tight"
HINT_MEDIUM: str = "medium"
HINT_BOLD: str = "bold"
HINT_TIERS: tuple[str, str, str] = (HINT_TIGHT, HINT_MEDIUM, HINT_BOLD)

SELECTIVE_WARMUP_WAVES: int = 1
SELECTIVE_MIGRATION_INTERVAL_WAVES: int = 1

STRETCH_HINT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "target": {"type": "number"},
        "direction": {"type": "string", "enum": ["below", "above"]},
        "hint": {"type": "string"},
    },
    "required": ["target", "direction", "hint"],
}

SLOT_CHARTERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "charters": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 2,
            "maxItems": 8,
        },
    },
    "required": ["charters"],
}

RELAY_LEG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "outcome": {
            "type": "string",
            "enum": ["improved", "plateaued", "blocked", "completed"],
        },
        "best_score": {"type": ["number", "null"]},
        "evals_run": {"type": "integer", "minimum": 0},
        "summary": {"type": "string"},
    },
    "required": ["outcome", "summary"],
}


def is_better(candidate: float, incumbent: float, direction: str) -> bool:
    """Return True iff finite `candidate` strictly beats `incumbent` beyond 1e-9."""
    if isinstance(candidate, bool) or isinstance(incumbent, bool):
        return False
    try:
        cand = float(candidate)
        inc = float(incumbent)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(cand) and math.isfinite(inc)):
        return False
    if direction == "minimize":
        return cand < inc - MIN_ABSOLUTE_SCORE_DELTA
    if direction == "maximize":
        return cand > inc + MIN_ABSOLUTE_SCORE_DELTA
    raise ValueError(f"direction must be minimize or maximize, got {direction!r}")


def comparator_phrase(direction: str) -> str:
    if direction == "minimize":
        return "below"
    if direction == "maximize":
        return "above"
    raise ValueError(f"direction must be minimize or maximize, got {direction!r}")


def format_score(score: float) -> str:
    """Format finite numeric score compactly, using scientific notation for tiny/extreme magnitudes."""
    val = float(score)
    if not math.isfinite(val):
        return str(val)
    if abs(val) < 1e-15:
        return "0"
    if abs(val) < 1e-4 or abs(val) >= 1e15:
        return f"{val:.6g}"
    rounded = round(val)
    if abs(val - rounded) < 1e-9:
        return str(int(rounded))
    text = f"{val:.6f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _unit_pad(unit: str) -> str:
    clean = (unit or "").strip()
    return f" {clean}" if clean else ""


def select_hint_tier(
    slot_idx: int,
    wave_1based: int,
    consecutive_stalls: int,
    parallel_portfolio: bool,
) -> str:
    """Select stretch-target aggression tier matching NanoClimb `plan.rs:146-174`.

    - `consecutive_stalls >= 2` -> `"tight"`
    - Serial / isolated (`not parallel_portfolio`) -> `"medium"` when stalls == 0 else `"tight"`
    - Parallel greedy portfolio -> cycles `(slot_idx + wave_1based - 1) % 3` across
      `medium` / `bold` / `tight` when stalls == 0, stepping down to `tight` / `medium` / `tight`
      when stalls == 1.
    """
    stalls = max(0, int(consecutive_stalls))
    if stalls >= 2:
        return HINT_TIGHT
    if not parallel_portfolio:
        return HINT_MEDIUM if stalls == 0 else HINT_TIGHT

    wave_offset = max(int(wave_1based), 1) - 1
    phase = (int(slot_idx) + wave_offset) % 3
    if stalls == 1:
        return HINT_MEDIUM if phase == 1 else HINT_TIGHT
    if phase == 0:
        return HINT_MEDIUM
    if phase == 1:
        return HINT_BOLD
    return HINT_TIGHT


def select_target_policy(
    leg_index_0based: int,
    current_best: float,
    *,
    hint_first_leg: bool,
    targets: list[float],
    baseline_score: float,
    direction: str,
) -> tuple[str, float | None]:
    """Select `('unhinted', None)`, `('milestone', rung)`, or `('dynamic_stretch', None)`."""
    if not math.isfinite(float(current_best)):
        raise ValueError("current_best must be finite")
    if int(leg_index_0based) == 0 and not hint_first_leg:
        return ("unhinted", None)
    if targets:
        anchor = float(baseline_score)
        best = float(current_best)
        for raw_rung in targets:
            rung = float(raw_rung)
            if is_better(rung, best, direction):
                step = abs(rung - anchor)
                remaining = abs(rung - best)
                if step <= MIN_ABSOLUTE_SCORE_DELTA or remaining >= MIN_REMAINING_STEP_FRACTION * step:
                    return ("milestone", rung)
            anchor = rung
    return ("dynamic_stretch", None)


def fallback_stretch_target(direction: str, current_best: float, tier: str) -> float:
    """Overflow-safe deterministic numeric stretch fallback (`tight=2%`, `medium=5%`, `bold=9%`)."""
    if direction not in {"minimize", "maximize"}:
        raise ValueError(f"direction must be minimize or maximize, got {direction!r}")
    if isinstance(current_best, bool):
        raise ValueError("current_best must be finite")
    best = float(current_best)
    if not math.isfinite(best):
        raise ValueError("current_best must be finite")

    frac_map = {
        HINT_TIGHT: 0.02,
        HINT_MEDIUM: 0.05,
        HINT_BOLD: 0.09,
    }
    frac = frac_map.get(tier, 0.05)
    min_step = 2.0 * MIN_ABSOLUTE_SCORE_DELTA
    delta = frac if abs(best) <= MIN_ABSOLUTE_SCORE_DELTA else max(abs(best) * frac, min_step)

    if direction == "minimize":
        target = max(0.0, best - delta) if best > MIN_ABSOLUTE_SCORE_DELTA else (best - delta)
        if not math.isfinite(target):
            return -sys.float_info.max
        return target
    target = best + delta
    if not math.isfinite(target):
        return sys.float_info.max
    return target


def build_stretch_hint_prompt(
    goal: str,
    direction: str,
    unit: str,
    baseline_score: float,
    score_history: list[float],
    current_best: float,
    tier: str,
) -> str:
    """Build a zero-algorithmic-prose prompt that asks only for a concrete numeric stretch target."""
    pad = _unit_pad(unit)
    task_summary = (
        f"{goal.strip()} (metric direction: {direction}{pad}; "
        f"initial repository baseline: {format_score(baseline_score)}{pad})."
    )
    post_baseline = list(score_history or [])
    if post_baseline and abs(float(post_baseline[0]) - float(baseline_score)) <= MIN_ABSOLUTE_SCORE_DELTA:
        post_baseline = post_baseline[1:]

    history_lines = [f"Initial baseline: {format_score(baseline_score)}{pad}"]
    for idx, score in enumerate(post_baseline, start=1):
        history_lines.append(f"Session {idx} best verified score: {format_score(float(score))}{pad}")
    if (
        (not post_baseline or abs(float(post_baseline[-1]) - float(current_best)) > MIN_ABSOLUTE_SCORE_DELTA)
        and abs(float(current_best) - float(baseline_score)) > MIN_ABSOLUTE_SCORE_DELTA
    ):
        history_lines.append(f"Current best verified score: {format_score(current_best)}{pad}")
    history_block = "\n".join(history_lines)

    if tier == HINT_TIGHT:
        tier_guidance = (
            "Aggression tier: TIGHT NEAR-FRONTIER STEP — pick a concrete, physically reachable "
            "structural target modestly past the current solution (roughly a 1.5%–3% step or the "
            "size of one clean structural mechanism, staying realistic near mathematical/hardware "
            "limits while still requiring more than trivial constant tuning)."
        )
    elif tier == HINT_BOLD:
        tier_guidance = (
            "Aggression tier: BOLD PARADIGM-SHIFT STRETCH — pick an aggressive, high-ambition "
            "target (roughly an 8%–12% leap while strictly respecting natural mathematical/physical "
            "bounds) that forces rethinking the core algorithm or data layout from scratch."
        )
    else:
        tier_guidance = (
            "Aggression tier: MEDIUM ARCHITECTURAL STRETCH — pick a solid multi-mechanism target "
            "past the current solution (roughly a 4%–6% jump away from natural bounds) that minor "
            "constant or seed sweeps on the current code cannot reach."
        )

    return (
        "You are setting a numeric stretch goal for one worker in a parallel optimization pool.\n\n"
        f"Task summary:\n{task_summary}\n\n"
        f"Best verified score progression so far:\n{history_block}\n\n"
        f"{tier_guidance}\n\n"
        "Pick ONE concrete numeric stretch target for the next session that:\n"
        f"1. Respects the metric's optimization direction ({direction}) and any natural mathematical "
        "bounds implied by the task (e.g., 0, 100%, positivity), ignoring any huge initial jump "
        "from an unoptimized starter template.\n"
        f"2. Matches the requested aggression tier ({tier}) relative to the current solution "
        f"({format_score(current_best)}{pad}).\n"
        "3. Gives NO algorithmic advice, bottleneck theories, or implementation ideas (so the "
        "fresh session starts completely unanchored to any specific approach).\n\n"
        "Respond with ONLY a single valid JSON object (no markdown fences, no extra text):\n"
        '{"target": <number>, "direction": "below" | "above", "hint": "<one short sentence>"}'
    )


def _extract_json_dict(raw_text: str) -> dict[str, Any] | None:
    if not isinstance(raw_text, str) or "{" not in raw_text:
        return None
    stripped = raw_text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            direct = json.loads(stripped)
            if isinstance(direct, dict):
                return direct
        except ValueError:
            pass
    starts = [idx for idx, ch in enumerate(raw_text) if ch == "{"]
    ends = [idx for idx, ch in enumerate(raw_text) if ch == "}"]
    for start in reversed(starts):
        for end in reversed(ends):
            if end <= start:
                break
            try:
                parsed = json.loads(raw_text[start : end + 1])
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def parse_stretch_hint(
    raw: Any,
    *,
    direction: str,
    current_best: float,
    tier: str,
) -> float:
    """Extract a valid finite stretch target strictly better than `current_best`, else fallback."""
    data: dict[str, Any] | None = None
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str):
        data = _extract_json_dict(raw)

    if isinstance(data, dict) and "target" in data:
        val = data["target"]
        if not isinstance(val, bool):
            try:
                num = float(val)
            except (TypeError, ValueError):
                num = math.nan
            if math.isfinite(num) and is_better(num, current_best, direction):
                return num

    return fallback_stretch_target(direction, current_best, tier)


def select_seed_for_slot(
    slot_idx: int,
    wave_1based: int,
    *,
    swarm_mode: str,
    top_candidates: list[dict[str, Any]],
    best_dir: str,
    incumbent_score: float,
    incumbent_hash: str,
    island_best: dict[str, Any] | None,
    taper_after_waves: int,
    diversity_top_m: int,
    nelson_taper: bool = True,
) -> dict[str, Any]:
    """Select the clean starting seed for `slot_idx` (1-based) in `wave_1based`.

    - In `isolated` and `selective` modes: always continues from the slot's own `island_best`
      if available (never falling through to `global_incumbent`).
    - In `greedy` mode during early plastic waves (or all waves when `nelson_taper=False`)
      with `diversity_top_m > 1` and multiple structurally distinct candidates: rotates slots
      across `top_candidates[:diversity_top_m]` to prevent Wave-1 greedy crowding-out.
    - Otherwise: converges onto the global incumbent (`best_dir`).
    """
    if swarm_mode in {"isolated", "selective"} and isinstance(island_best, dict) and island_best.get("seed_dir"):
        return {
            "seed_dir": str(island_best["seed_dir"]),
            "score": float(island_best["score"]),
            "keep_hash": str(island_best.get("keep_hash") or ""),
            "exact_keep_digest": str(island_best.get("exact_keep_digest") or ""),
            "source": "island_best",
        }

    if (
        swarm_mode == "greedy"
        and (not nelson_taper or int(wave_1based) <= int(taper_after_waves))
        and int(diversity_top_m) > 1
        and len(top_candidates) > 1
    ):
        pool = top_candidates[: int(diversity_top_m)]
        rank_idx = (max(int(slot_idx), 1) - 1) % len(pool)
        chosen = pool[rank_idx]
        chosen_dir = str(chosen.get("snapshot_dir") or chosen.get("seed_dir") or best_dir)
        return {
            "seed_dir": chosen_dir,
            "score": float(chosen["score"]),
            "keep_hash": str(chosen.get("keep_hash") or ""),
            "source": "diversity_pool",
            "pool_rank": rank_idx + 1,
        }

    return {
        "seed_dir": str(best_dir),
        "score": float(incumbent_score),
        "keep_hash": str(incumbent_hash or ""),
        "source": "global_incumbent",
    }


def select_selective_migration(
    slot_idx: int,
    wave_1based: int,
    *,
    local_island: dict[str, Any] | None,
    peer_islands: dict[int, dict[str, Any]],
    seen_digests: set[str] | frozenset[str],
    direction: str,
    charters_active: bool,
) -> dict[str, Any]:
    """Deterministic zero-LLM `rule_combine` selector for experimental `swarm_mode='selective'`."""
    if not charters_active or not isinstance(local_island, dict):
        return {"action": "ignore"}
    local_dir = str(local_island.get("snapshot_dir") or local_island.get("seed_dir") or "")
    local_score_raw = local_island.get("score")
    if not local_dir or local_score_raw is None or isinstance(local_score_raw, bool):
        return {"action": "ignore"}
    local_score = float(local_score_raw)
    if not math.isfinite(local_score):
        return {"action": "ignore"}

    wave_num = int(wave_1based)
    if wave_num <= SELECTIVE_WARMUP_WAVES:
        return {"action": "ignore"}
    if (wave_num - SELECTIVE_WARMUP_WAVES) % SELECTIVE_MIGRATION_INTERVAL_WAVES != 0:
        return {"action": "ignore"}

    local_digest = str(local_island.get("exact_keep_digest") or "")
    best_peer_slot: int | None = None
    best_peer: dict[str, Any] | None = None
    best_peer_score: float | None = None

    for peer_slot in sorted(peer_islands):
        if int(peer_slot) == int(slot_idx):
            continue
        peer = peer_islands[peer_slot]
        if not isinstance(peer, dict):
            continue
        peer_dir = str(peer.get("snapshot_dir") or peer.get("seed_dir") or "")
        peer_digest = str(peer.get("exact_keep_digest") or "")
        peer_score_raw = peer.get("score")
        if not peer_dir or not peer_digest or peer_score_raw is None or isinstance(peer_score_raw, bool):
            continue
        if peer_digest == local_digest or peer_digest in seen_digests:
            continue
        peer_score = float(peer_score_raw)
        if not math.isfinite(peer_score) or not is_better(peer_score, local_score, direction):
            continue
        if best_peer_score is None or is_better(peer_score, best_peer_score, direction):
            best_peer_slot = int(peer_slot)
            best_peer = peer
            best_peer_score = peer_score

    if best_peer is None or best_peer_slot is None or best_peer_score is None:
        return {"action": "ignore"}

    return {
        "action": "combine",
        "peer_slot": best_peer_slot,
        "seed_dir": str(best_peer.get("snapshot_dir") or best_peer["seed_dir"]),
        "seed_score": best_peer_score,
        "seed_keep_hash": str(best_peer.get("keep_hash") or ""),
        "seed_exact_digest": str(best_peer["exact_keep_digest"]),
        "migrant_ref_dir": local_dir,
        "migrant_ref_score": local_score,
    }


def build_slot_charters_prompt(
    goal: str,
    keep_files: list[str],
    keep_excerpts: dict[str, str],
    direction: str,
    unit: str,
    worker_count: int,
) -> str:
    """Build a flat, tool-free, score-blind `t=0` methodological partitioning prompt."""
    pad = _unit_pad(unit)
    files_list = ", ".join(f"`{path}`" for path in keep_files)
    excerpt_blocks: list[str] = []
    for rel in keep_files:
        snippet = (keep_excerpts.get(rel) or "").strip()
        if snippet:
            excerpt_blocks.append(f"### `{rel}`\n```\n{snippet}\n```")
    excerpts_section = "\n\n".join(excerpt_blocks) if excerpt_blocks else "(no starter file excerpts available)"

    return (
        f"Partition an optimization problem into exactly {int(worker_count)} mutually orthogonal "
        "methodological charters for parallel independent worker slots.\n\n"
        f"Goal: {goal.strip()}\n"
        f"Metric direction: `{direction}`{pad}\n"
        f"Submission file(s): {files_list}\n\n"
        "Starter code excerpts (for understanding problem structure only):\n"
        f"{excerpts_section}\n\n"
        "Requirements:\n"
        f"1. Produce exactly {int(worker_count)} distinct, genuinely orthogonal algorithmic/structural "
        "directions — vary the core (representation, construction, improvement) mechanisms across slots "
        "so different slots explore disjoint basins from wave 1 and generate complementary building blocks "
        "that can later be combined cleanly.\n"
        "2. Do NOT prescribe numeric score targets, parameter sweeps, or trivial hyperparameter variants "
        "of the same algorithm.\n"
        "3. Keep each charter concise (1–3 sentences, actionable, self-contained, no markdown fences).\n\n"
        "Respond with ONLY a single valid JSON object (no markdown fences, no extra text):\n"
        '{"charters": ["<slot 1 charter>", "<slot 2 charter>", ...]}'
    )


def parse_slot_charters(raw: Any, worker_count: int) -> list[str] | None:
    """Parse and validate `t=0` slot charters fail-closed (returns None on any mismatch)."""
    expected = int(worker_count)
    if expected < 2:
        return None
    data: dict[str, Any] | None = None
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str):
        data = _extract_json_dict(raw)
    if not isinstance(data, dict):
        return None
    items = data.get("charters")
    if not isinstance(items, list) or len(items) != expected:
        return None
    cleaned: list[str] = []
    seen_lower: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            return None
        text = " ".join(item.split()).strip()
        if not text:
            return None
        if len(text) > 600:
            text = text[:597].rstrip() + "..."
        key = text.lower()
        if key in seen_lower:
            return None
        seen_lower.add(key)
        cleaned.append(text)
    return cleaned


def should_nelson_taper(
    slot_idx: int,
    wave_1based: int,
    *,
    nelson_taper: bool,
    taper_after_waves: int,
    taper_width: int,
    worker_count: int,
    improved_over_baseline: bool,
    swarm_mode: str,
) -> bool:
    """Return True iff excess slot should retire cleanly under Nelson Tapering."""
    return bool(
        nelson_taper
        and swarm_mode == "greedy"
        and int(worker_count) > int(taper_width)
        and int(slot_idx) > int(taper_width)
        and int(wave_1based) > int(taper_after_waves)
        and improved_over_baseline
    )


def build_relay_worker_prompt(
    *,
    goal: str,
    keep_files: list[str],
    direction: str,
    unit: str,
    starting_score: float,
    work_dir: str,
    tmp_dir: str,
    eval_command_cli: str,
    agent_id: str,
    slot_idx: int,
    wave: int,
    stretch_target: float | None = None,
    hint_tier: str | None = None,
    active_directives: list[dict[str, Any]] | None = None,
    policy_text: str = "",
    phase: str = "exploring",
    slot_charter: str | None = None,
    migrant_ref_dir: str | None = None,
    migrant_ref_score: float | None = None,
) -> str:
    """Build a crisp code-only baton prompt with zero peer chat or narrative handover prose."""
    files_str = ", ".join(f"`{path}`" for path in keep_files)
    pad = _unit_pad(unit)
    start_str = format_score(starting_score)
    comp = comparator_phrase(direction)

    if stretch_target is not None:
        target_str = format_score(stretch_target)
        tier_tag = f" [{hint_tier}]" if hint_tier else ""
        target_block = (
            f"Stretch target{tier_tag}: push for a valid solution scoring {comp} {target_str}{pad} "
            f"(every verified improvement over {start_str}{pad} is automatically checkpointed and promoted "
            f"by `relay-eval`; keep optimizing further past {target_str}{pad} if you beat it)."
        )
    else:
        target_block = (
            f"Objective: {direction} the valid score as far as possible{pad}, "
            "and keep iterating until this leg ends."
        )

    sections = [
        f"# Gestalt-Work Relay-Climb Leg: `{agent_id}` (Slot {slot_idx} · Wave {wave})",
        f"Task: {goal.strip()}",
        f"Submission file(s): {files_str} (current verified seed score: {start_str}{pad}; direction: `{direction}`).",
        target_block,
        (
            "## Isolated Workspace & Evaluation Command\n"
            f"- Working copy (`work_dir`): `{work_dir}` (edit ONLY files inside this directory; NEVER edit the shared source project).\n"
            f"- Isolated temp dir (`TMPDIR`): `{tmp_dir}` (export `TMPDIR={tmp_dir}` for temporary files).\n"
            "- Official host-isolated clean-overlay evaluator (runs against a fresh base checkout with ONLY submission files overlaid):\n"
            f"  ```bash\n  {eval_command_cli}\n  ```\n"
            "- You may also evaluate an alternate file or directory without overwriting `work_dir` by appending `--candidate <path>`.\n"
            "- Run `relay-eval` early to confirm your starting score and immediately after EVERY promising candidate — "
            "this leg can reset at any moment, and all scratch files outside verified submissions are discarded."
        ),
    ]

    if slot_charter and slot_charter.strip():
        sections.append(
            "## Assigned Slot Charter (Persistent Across Waves)\n"
            f"{slot_charter.strip()}\n"
            "Stay anchored to this methodological direction across waves, resets, and combines."
        )

    if migrant_ref_dir and str(migrant_ref_dir).strip():
        ref_score_note = (
            f" (verified score: {format_score(float(migrant_ref_score))}{pad})"
            if migrant_ref_score is not None and not isinstance(migrant_ref_score, bool)
            else ""
        )
        sections.append(
            "## Dual-Code Reference Baton (`migrant_ref/`)\n"
            f"- Your `work_dir` is seeded with a stronger peer solution ({start_str}{pad}).\n"
            f"- Your slot's own prior best solution{ref_score_note} is mounted read-only at `{migrant_ref_dir}`.\n"
            "- Inspect both codebases directly and synthesize a clean, self-contained hybrid in `work_dir` "
            "that fuses their complementary mechanisms without copying bloat or dead code.\n"
            f"- Combine gate: your slot's island only advances if you strictly beat {start_str}{pad} "
            "with a genuinely modified implementation (leaving the peer seed unchanged will not advance your island)."
        )

    if active_directives:
        dir_lines = "\n".join(
            f"- [{str(item.get('priority', 'normal')).upper()}] {item.get('body', '')}"
            for item in active_directives
        )
        sections.append(f"## Pinned Human Directives (Highest Priority)\n{dir_lines}")

    if phase and phase != "exploring":
        sections.append(
            f"## Run Phase: `{phase}`\n"
            "Wrap up cleanly: evaluate your best self-contained candidate with `relay-eval` and finish promptly."
        )

    if policy_text.strip():
        sections.append(policy_text.strip())

    schema_hint = (
        '{"outcome": "improved|plateaued|blocked|completed", '
        '"best_score": <number|null>, "evals_run": <int>, "summary": "<concise summary>"}'
    )
    sections.append(
        "## Mandatory Exit\n"
        "1. Ensure your best self-contained edits in the submission file(s) have been verified via `relay-eval`.\n"
        f"2. Call the AGY `finish` tool with a JSON object matching `{schema_hint}`. Do not spawn sub-agents."
    )
    return "\n\n".join(sections) + "\n"
