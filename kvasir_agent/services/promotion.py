"""Stdlib-only variance-aware promotion gating shared across Kvasir loops."""
from __future__ import annotations

import math
import statistics
from typing import Any


def _finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number.")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} must be finite.")
    return num


def _directional_delta(candidate: float, incumbent: float, direction: str) -> float:
    if direction == "maximize":
        return candidate - incumbent
    if direction == "minimize":
        return incumbent - candidate
    raise ValueError(f"Unsupported direction: {direction!r}")


def _meets_gate(value: float, threshold: float, direction: str) -> bool:
    if direction == "maximize":
        return value >= threshold
    if direction == "minimize":
        return value <= threshold
    raise ValueError(f"Unsupported gate direction: {direction!r}")


def _canonical_gates(raw: Any) -> tuple[tuple[str, Any], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        return (("__raw__", repr(raw)),)
    items: list[tuple[str, Any]] = []
    for k, v in sorted(raw.items()):
        key = str(k)
        if isinstance(v, bool):
            items.append((key, ("bool", v)))
        elif isinstance(v, (int, float)):
            fv = float(v)
            items.append((key, round(fv, 12) if math.isfinite(fv) else ("nonfinite", repr(v))))
        elif v is None:
            items.append((key, None))
        else:
            items.append((key, repr(v)))
    return tuple(items)


def deduplicate_observations(observations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Deduplicate identical deterministic repeats only when code digest, score, output, and gates match."""
    distinct: list[dict[str, Any]] = []
    seen: set[tuple[str, float, str, tuple[tuple[str, Any], ...]]] = set()
    for obs in observations:
        score = _finite(obs["score"], "score")
        code_digest = obs.get("code_digest")
        output_digest = str(obs.get("output_digest") or "")
        if isinstance(code_digest, str) and code_digest:
            key = (code_digest, round(score, 12), output_digest, _canonical_gates(obs.get("gates")))
            if key in seen:
                continue
            seen.add(key)
        distinct.append({**obs, "score": score})
    is_deterministic = len(observations) >= 2 and len(distinct) == 1 and bool(observations[0].get("code_digest"))
    return distinct, is_deterministic


def pooled_within_sd(groups: list[list[float]]) -> float | None:
    """Pool within-candidate sample standard deviation across groups with >= 2 distinct scores."""
    df = sum(len(g) - 1 for g in groups if len(g) > 1)
    if df <= 0:
        return None
    ss = sum((len(g) - 1) * statistics.variance(g) for g in groups if len(g) > 1)
    return math.sqrt(ss / df)


def _gate_values(observations: list[dict[str, Any]], name: str, label: str) -> list[float]:
    return [
        _finite(obs["gates"][name], label)
        for obs in observations
        if isinstance(obs.get("gates"), dict) and name in obs["gates"] and obs["gates"][name] is not None
    ]


def check_gate_regressions(
    candidate_obs: list[dict[str, Any]],
    incumbent_obs: list[dict[str, Any]],
    must_not_regress_gates: dict[str, dict[str, Any]] | None,
) -> tuple[list[str], list[str]]:
    """Return (reliable_gates, regressed_gates) over optional secondary gate constraints."""
    if not must_not_regress_gates:
        return [], []
    reliable: list[str] = []
    regressed: list[str] = []
    for name, spec in sorted(must_not_regress_gates.items()):
        direction = str(spec.get("direction", "maximize"))
        threshold = _finite(spec["threshold"], f"gate {name} threshold")
        inc_vals = _gate_values(incumbent_obs, name, f"incumbent gate {name}")
        if not inc_vals or len(inc_vals) != len(incumbent_obs) or not all(_meets_gate(v, threshold, direction) for v in inc_vals):
            continue
        reliable.append(name)
        cand_vals = _gate_values(candidate_obs, name, f"candidate gate {name}")
        if not cand_vals or len(cand_vals) != len(candidate_obs) or any(not _meets_gate(v, threshold, direction) for v in cand_vals):
            regressed.append(name)
    return reliable, regressed


def evaluate_promotion(
    candidate_obs: list[dict[str, Any]],
    incumbent_obs: list[dict[str, Any]],
    *,
    direction: str = "maximize",
    paired_deltas: list[float] | None = None,
    pooled_sd: float | None = None,
    prior_spread: float = 0.0,
    se_floor: float = 1e-9,
    min_se_multiple: float = 1.0,
    require_confirmation: bool = True,
    allow_deterministic_skip: bool = True,
    fresh_obs: list[dict[str, Any]] | None = None,
    fresh_paired_deltas: list[float] | None = None,
    must_not_regress_gates: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Decoupled screening_lead -> confirmed_incumbent promotion gate."""
    if not candidate_obs or not incumbent_obs:
        raise ValueError("Both candidate_obs and incumbent_obs must be non-empty.")
    if direction not in {"maximize", "minimize"}:
        raise ValueError(f"Unsupported direction: {direction!r}")
    if pooled_sd is not None:
        pooled_sd = _finite(pooled_sd, "pooled_sd")
        if pooled_sd < 0.0:
            raise ValueError("pooled_sd must be >= 0.")
    prior_spread = _finite(prior_spread, "prior_spread")
    if prior_spread < 0.0:
        raise ValueError("prior_spread must be >= 0.")
    se_floor = _finite(se_floor, "se_floor")
    if se_floor < 0.0:
        raise ValueError("se_floor must be >= 0.")
    min_se_multiple = _finite(min_se_multiple, "min_se_multiple")
    if min_se_multiple < 0.0:
        raise ValueError("min_se_multiple must be >= 0.")
    cand_distinct, det_c = deduplicate_observations(candidate_obs)
    inc_distinct, det_i = deduplicate_observations(incumbent_obs)
    cand_scores = [obs["score"] for obs in cand_distinct]
    inc_scores = [obs["score"] for obs in inc_distinct]
    cand_mean = statistics.fmean(cand_scores)
    inc_mean = statistics.fmean(inc_scores)

    clean_pairs = [_finite(d, "paired_delta") for d in (paired_deltas or [])]
    paired = len(clean_pairs) >= 2
    if paired:
        gain = statistics.fmean(clean_pairs)
        raw_se = statistics.stdev(clean_pairs) / math.sqrt(len(clean_pairs))
        sigma_used: float | None = statistics.stdev(clean_pairs)
    else:
        gain = _directional_delta(cand_mean, inc_mean, direction)
        sample_sd = pooled_within_sd([cand_scores, inc_scores])
        if pooled_sd is not None and pooled_sd > 0.0:
            sigma = pooled_sd
        elif sample_sd is not None and sample_sd > 0.0:
            sigma = sample_sd
        else:
            sigma = prior_spread
        sigma_used = sigma if sigma > 0.0 else None
        var_c = 0.0 if det_c else (sigma ** 2) / len(cand_scores)
        var_i = 0.0 if det_i else (sigma ** 2) / len(inc_scores)
        raw_se = math.sqrt(var_c + var_i)

    se = max(raw_se, float(se_floor)) if (raw_se > 0.0 or se_floor > 0.0) else 0.0
    z_score = (gain / se) if se > 0.0 else (math.inf if gain > 0.0 else (-math.inf if gain < 0.0 else 0.0))
    clears_se = (gain > min_se_multiple * se) if se > 0.0 else (gain > 0.0)

    reliable_gates, regressed_gates = check_gate_regressions(
        [*candidate_obs, *(fresh_obs or [])], incumbent_obs, must_not_regress_gates
    )

    fresh_gain: float | None = None
    fresh_count = 0
    if fresh_paired_deltas is not None and len(fresh_paired_deltas) > 0:
        clean_fresh = [_finite(d, "fresh_paired_delta") for d in fresh_paired_deltas]
        fresh_gain = statistics.fmean(clean_fresh)
        fresh_count = len(clean_fresh)
    elif fresh_obs is not None and len(fresh_obs) > 0:
        fresh_distinct, _ = deduplicate_observations(fresh_obs)
        fresh_mean = statistics.fmean(obs["score"] for obs in fresh_distinct)
        fresh_gain = _directional_delta(fresh_mean, inc_mean, direction)
        fresh_count = len(fresh_distinct)

    reasons: list[str] = []
    skipped_reason: str | None = None
    if regressed_gates:
        reasons.extend(f"gate_regression:{g}" for g in regressed_gates)
    if gain <= 0.0:
        reasons.append("non_positive_gain")

    if reasons:
        status = "reject"
    elif require_confirmation and fresh_gain is None:
        if allow_deterministic_skip and det_c and det_i and clears_se:
            status = "promote"
            skipped_reason = "deterministic_verified"
        else:
            status = "stage_screening_lead"
            reasons.append("fresh_confirmation_required")
    else:
        if not clears_se:
            reasons.append("gain_within_se")
        if fresh_gain is not None and fresh_gain <= 0.0:
            reasons.append("fresh_confirmation_below_incumbent")
        status = "promote" if not reasons else "reject"

    return {
        "status": status,
        "reasons": reasons,
        "direction": direction,
        "paired": paired,
        "gain": round(gain, 6),
        "se": round(se, 6),
        "z": round(z_score, 4) if math.isfinite(z_score) else ("inf" if z_score > 0 else "-inf"),
        "min_se_multiple": float(min_se_multiple),
        "clears_se": clears_se,
        "sigma": round(sigma_used, 6) if sigma_used is not None else None,
        "candidate_mean": round(cand_mean, 6),
        "incumbent_mean": round(inc_mean, 6),
        "candidate_runs": len(candidate_obs),
        "candidate_distinct": len(cand_distinct),
        "incumbent_runs": len(incumbent_obs),
        "incumbent_distinct": len(inc_distinct),
        "deterministic_candidate": det_c,
        "deterministic_incumbent": det_i,
        "fresh_confirmation_runs": fresh_count,
        "fresh_gain": round(fresh_gain, 6) if fresh_gain is not None else None,
        "confirmation_skipped_reason": skipped_reason,
        "reliable_gates": reliable_gates,
        "regressed_gates": regressed_gates,
    }
