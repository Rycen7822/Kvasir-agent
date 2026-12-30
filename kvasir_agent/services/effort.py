"""Stdlib-only equal-effort slot accounting and collective-bar attribution diagnostics."""
from __future__ import annotations

import json
import math
import time
from typing import Any

_NS_PER_SEC = 1_000_000_000.0
_SEC_PER_HOUR = 3600.0
_PROXY_NOTE = (
    "rework_proxy_hours is a coarse upper-bound proxy summing per-agent merge_needs_rebase->code_merged "
    "intervals plus zero-output/plateau-reset generation wall time; it may include interleaved edits or "
    "verify_cmd reruns, and agent-hours can diverge from token spend when verification dominates runtime."
)
_CEILING_NOTE = (
    "High net retired work with high shared_failure_overlap indicates a common-mode barrier; "
    "inspect task specifications and failing tests to distinguish an external specification/evaluator "
    "defect from a shared model-capability ceiling."
)


def _event_payload(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("payload_json")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return event


def _pos_int(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def _int_or(value: Any, default: int = 0) -> int:
    return value if type(value) is int else default


def _worker_metadata(worker: dict[str, Any]) -> dict[str, Any]:
    raw = worker.get("metadata_json")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    meta = worker.get("metadata")
    return meta if isinstance(meta, dict) else {}


def summarize_gestalt_effort(
    workers: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    run_created_ns: int | None = None,
    run_end_ns: int | None = None,
    worker_count: int | None = None,
) -> dict[str, Any]:
    """Partition gestalt-work slot hours into parked idle, coarse upper-bound rework proxy, and net retired work."""
    now_ns = time.time_ns()
    all_ts = [
        ts
        for ts in (
            _pos_int(run_created_ns),
            _pos_int(run_end_ns),
            *(_pos_int(w.get(k)) for w in workers for k in ("started_ns", "ended_ns")),
            *(_pos_int(ev.get("created_ns")) for ev in events),
        )
        if ts is not None
    ]
    start_ns = _pos_int(run_created_ns) or (min(all_ts) if all_ts else now_ns)
    end_ns = _pos_int(run_end_ns) or (max(all_ts) if all_ts else start_ns)
    wall_seconds = max(0.0, (end_ns - start_ns) / _NS_PER_SEC)

    worker_end_by_id: dict[str, int] = {}
    worker_dur_by_id: dict[str, float] = {}
    working_seconds = 0.0
    for w in workers:
        aid = str(w.get("agent_id") or "")
        s_ns = _pos_int(w.get("started_ns"))
        if s_ns is None:
            continue
        e_ns = _pos_int(w.get("ended_ns")) or end_ns
        dur = max(0.0, (e_ns - s_ns) / _NS_PER_SEC)
        working_seconds += dur
        if aid:
            worker_end_by_id[aid] = e_ns
            worker_dur_by_id[aid] = dur

    sorted_events = sorted(
        (ev for ev in events if isinstance(ev, dict)),
        key=lambda ev: (_int_or(ev.get("sequence"), 0), _int_or(ev.get("created_ns"), 0)),
    )
    pending_conflict_ns: dict[str, int] = {}
    conflict_fix_durations: list[float] = []
    rework_sec_by_agent: dict[str, float] = {}
    merged_by_agent: dict[str, int] = {}
    productive_agents: set[str] = set()
    merge_conflicts = 0
    merge_successes = 0
    verify_failed_count = 0

    for ev in sorted_events:
        kind = str(ev.get("kind") or "")
        payload = _event_payload(ev)
        actor = str(ev.get("actor") or payload.get("agent_id") or "")
        ts = ev.get("created_ns")
        if kind == "merge_needs_rebase":
            merge_conflicts += 1
            if actor and type(ts) is int and actor not in pending_conflict_ns:
                pending_conflict_ns[actor] = ts
        elif kind == "code_merged":
            merge_successes += 1
            if actor:
                merged_by_agent[actor] = merged_by_agent.get(actor, 0) + 1
                start_conflict = pending_conflict_ns.pop(actor, None)
                if start_conflict is not None and type(ts) is int and ts >= start_conflict:
                    fix_sec = (ts - start_conflict) / _NS_PER_SEC
                    conflict_fix_durations.append(fix_sec)
                    rework_sec_by_agent[actor] = rework_sec_by_agent.get(actor, 0.0) + fix_sec
        elif kind == "verify_failed":
            verify_failed_count += 1
        elif kind in {"relay_incumbent", "collected_publication"}:
            if actor:
                productive_agents.add(actor)
        elif kind == "relay_leg_completed":
            if actor and str(payload.get("stop_reason") or "") != "plateau_reset" and (
                payload.get("improved_global") is True
                or _int_or(payload.get("non_baseline_eval_count"), 0) > 0
                or _int_or(payload.get("leg_eval_count"), 0) > 0
            ):
                productive_agents.add(actor)

    for actor, start_conflict in pending_conflict_ns.items():
        bound_end = worker_end_by_id.get(actor, end_ns)
        if bound_end >= start_conflict:
            fix_sec = (bound_end - start_conflict) / _NS_PER_SEC
            rework_sec_by_agent[actor] = rework_sec_by_agent.get(actor, 0.0) + fix_sec

    empty_or_reset_generations = 0
    for w in workers:
        aid = str(w.get("agent_id") or "")
        dur = worker_dur_by_id.get(aid)
        if dur is None:
            continue
        is_terminal = str(w.get("status") or "") in {"ended", "failed", "cancelled"}
        retired_reason = str(w.get("retired_reason") or "")
        meta = _worker_metadata(w)
        collected_pub = w.get("collected_publication")
        has_collected = isinstance(collected_pub, str) and bool(collected_pub.strip())
        has_relay_output = (aid in productive_agents) or (
            str(meta.get("stop_reason") or "") != "plateau_reset"
            and (
                meta.get("improved_global") is True
                or _int_or(meta.get("non_baseline_eval_count"), 0) > 0
                or _int_or(meta.get("leg_eval_count"), 0) > 0
            )
        )
        no_output = (
            _int_or(w.get("tasks_completed"), 0) == 0
            and merged_by_agent.get(aid, 0) == 0
            and not has_collected
            and not has_relay_output
        )
        if (is_terminal and no_output) or retired_reason == "plateau_reset":
            empty_or_reset_generations += 1
            rework_sec_by_agent[aid] = max(rework_sec_by_agent.get(aid, 0.0), dur)

    rework_seconds = sum(
        min(sec, worker_dur_by_id.get(aid, sec))
        for aid, sec in rework_sec_by_agent.items()
    )
    rework_seconds = min(working_seconds, rework_seconds)
    net_retired_seconds = max(0.0, working_seconds - rework_seconds)

    eff_slots = worker_count if type(worker_count) is int and worker_count > 0 else max(1, len({w.get("ordinal") for w in workers if w.get("ordinal") is not None}))
    slot_capacity_seconds = max(working_seconds, wall_seconds * eff_slots)
    parked_idle_seconds = max(0.0, slot_capacity_seconds - working_seconds)

    merge_attempts = merge_successes + merge_conflicts
    merge_conflict_rate = (merge_conflicts / merge_attempts) if merge_attempts else 0.0
    mean_fix_sec = (sum(conflict_fix_durations) / len(conflict_fix_durations)) if conflict_fix_durations else None
    rework_share = (rework_seconds / working_seconds) if working_seconds > 0.0 else 0.0
    net_work_share = (net_retired_seconds / working_seconds) if working_seconds > 0.0 else 0.0

    return {
        "worker_count": eff_slots,
        "generations_started": len(worker_dur_by_id),
        "wall_hours": round(wall_seconds / _SEC_PER_HOUR, 6),
        "slot_capacity_hours": round(slot_capacity_seconds / _SEC_PER_HOUR, 6),
        "working_agent_hours": round(working_seconds / _SEC_PER_HOUR, 6),
        "parked_idle_hours": round(parked_idle_seconds / _SEC_PER_HOUR, 6),
        "rework_proxy_hours": round(rework_seconds / _SEC_PER_HOUR, 6),
        "net_retired_work_hours": round(net_retired_seconds / _SEC_PER_HOUR, 6),
        "rework_share": round(rework_share, 4),
        "net_work_share": round(net_work_share, 4),
        "merge_attempts": merge_attempts,
        "merge_conflicts": merge_conflicts,
        "merge_conflict_rate": round(merge_conflict_rate, 4),
        "mean_conflict_fix_seconds": round(mean_fix_sec, 3) if mean_fix_sec is not None else None,
        "verify_failed_count": verify_failed_count,
        "empty_or_reset_generations": empty_or_reset_generations,
        "proxy_note": _PROXY_NOTE,
    }


def _coerce_metric(mapping: dict[str, Any] | None, key: str, default: float) -> float:
    if not isinstance(mapping, dict):
        return default
    val = mapping.get(key)
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def normalize_test_outcomes(raw: Any) -> dict[str, bool]:
    """Normalize per-test outcomes from {test: bool}, {passed:[...], failed:[...]}, or {tests:{...}}."""
    if not isinstance(raw, dict):
        raise ValueError("Test outcomes payload must be a JSON object.")
    if isinstance(raw.get("tests"), dict):
        raw = raw["tests"]
    if isinstance(raw.get("passed"), list) or isinstance(raw.get("failed"), list):
        passed_raw = raw.get("passed")
        failed_raw = raw.get("failed")
        if (passed_raw is not None and not isinstance(passed_raw, list)) or (
            failed_raw is not None and not isinstance(failed_raw, list)
        ):
            raise ValueError("Test outcomes 'passed' and 'failed' must be lists.")
        passed_ids: set[str] = set()
        failed_ids: set[str] = set()
        for target_set, items in ((failed_ids, failed_raw or []), (passed_ids, passed_raw or [])):
            for tid in items:
                if not isinstance(tid, str) or not tid.strip():
                    raise ValueError("Test outcome IDs must be non-empty strings.")
                target_set.add(tid.strip())
        overlap = passed_ids & failed_ids
        if overlap:
            raise ValueError(f"Overlapping test IDs in passed and failed: {sorted(overlap)[:3]}")
        out = {tid: False for tid in failed_ids}
        out.update({tid: True for tid in passed_ids})
        if not out:
            raise ValueError("Test outcomes payload contains no valid test entries.")
        return out
    out = {}
    for tid, val in raw.items():
        if not isinstance(tid, str) or not tid.strip():
            raise ValueError("Test outcome IDs must be non-empty strings.")
        if not isinstance(val, bool):
            raise ValueError(f"Test outcome for {tid.strip()!r} must be a boolean.")
        clean_id = tid.strip()
        if clean_id in out and out[clean_id] != val:
            raise ValueError(f"Conflicting duplicate test outcome for {clean_id!r}.")
        out[clean_id] = val
    if not out:
        raise ValueError("Test outcomes payload contains no valid boolean test entries.")
    return out


def evaluate_collective_bar(
    team_outcomes: dict[str, bool],
    independent_runs: list[dict[str, bool]],
    *,
    effort_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare a team's per-test outcomes against independent Mean@k, Best@k, Union@k, and failure overlap."""
    if not isinstance(team_outcomes, dict) or not team_outcomes or not isinstance(independent_runs, list) or not independent_runs:
        raise ValueError("Both team_outcomes and independent_runs must be non-empty.")
    if any(not isinstance(run, dict) or not run for run in independent_runs):
        raise ValueError("Each independent run must be a non-empty test outcome mapping.")
    all_tests = sorted(set(team_outcomes) | {tid for run in independent_runs for tid in run})
    total = len(all_tests)
    team_passed = {tid for tid in all_tests if team_outcomes.get(tid) is True}
    team_failed = {tid for tid in all_tests if not team_outcomes.get(tid, False)}
    team_rate = len(team_passed) / total

    ind_rates = [sum(1 for tid in all_tests if run.get(tid) is True) / total for run in independent_runs]
    union_passed = {tid for tid in all_tests if any(run.get(tid) is True for run in independent_runs)}
    union_rate = len(union_passed) / total
    mean_at_k = sum(ind_rates) / len(ind_rates)
    best_at_k = max(ind_rates)
    beats_union = team_rate > union_rate + 1e-12

    all_ind_failed = {tid for tid in all_tests if all(not run.get(tid, False) for run in independent_runs)}
    shared_failures = sorted(team_failed & all_ind_failed)
    shared_failure_overlap = (len(shared_failures) / len(team_failed)) if team_failed else 0.0

    rework_share = _coerce_metric(effort_summary, "rework_share", 0.0)
    net_work_share = _coerce_metric(effort_summary, "net_work_share", 1.0)
    conflict_rate = _coerce_metric(effort_summary, "merge_conflict_rate", 0.0)

    ceiling_note: str | None = None
    if beats_union:
        attribution = "collective_gain"
    elif effort_summary is not None and (rework_share >= 0.30 or conflict_rate >= 0.25):
        attribution = "coordination_thrashing"
    elif team_failed and shared_failure_overlap >= 0.75 and (effort_summary is None or net_work_share >= 0.50):
        attribution = "common_mode_ceiling"
        ceiling_note = _CEILING_NOTE
    else:
        attribution = "mixed_or_inconclusive"

    return {
        "k": len(independent_runs),
        "total_tests": total,
        "team_pass_rate": round(team_rate, 6),
        "mean_at_k": round(mean_at_k, 6),
        "best_at_k": round(best_at_k, 6),
        "union_at_k": round(union_rate, 6),
        "delta_vs_union_at_k": round(team_rate - union_rate, 6),
        "beats_union_at_k": beats_union,
        "team_failed_count": len(team_failed),
        "shared_failure_count": len(shared_failures),
        "shared_failure_overlap": round(shared_failure_overlap, 4),
        "attribution": attribution,
        "ceiling_note": ceiling_note,
    }
