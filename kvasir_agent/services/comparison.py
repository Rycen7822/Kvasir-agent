"""Explicit paired comparisons over saved managed attempts; no scheduling."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import math

from .evidence_contracts import EvidenceError, validate_document


def file_reference(item):
    """Compare declared paths/versions, never legacy checksum metadata."""
    return {key: item[key] for key in ("path", "version") if key in item}


def environment_settings(environment):
    return {**environment, **{key: sorted(
        [file_reference(item) for item in environment[key]], key=lambda item: item["path"])
        for key in ("protected_files", "datasets")}}


def protocol_settings(protocol):
    return {**{key: value for key, value in protocol.items()
              if key not in {"declared_at", "timing", "environment_digest"}},
            "datasets": [file_reference(item) for item in protocol["datasets"]],
            "evaluator": file_reference(protocol["evaluator"]),
            "method_inputs": {role: [file_reference(item) for item in items]
                              for role, items in protocol["method_inputs"].items()}}


def protocol_issues(protocol, spec, environment):
    validate_document(protocol, "comparison")
    issues = []
    pairs = protocol["pairs"]
    if len({p["pair_id"] for p in pairs}) != len(pairs):
        issues.append("duplicate_pair_id")
    if len({(p["task_id"], p["seed"]) for p in pairs}) != len(pairs):
        issues.append("duplicate_task_seed")
    try:
        declared = datetime.fromisoformat(protocol["declared_at"])
        if declared.tzinfo is None or declared > datetime.now(timezone.utc):
            issues.append("invalid_protocol_time")
    except ValueError:
        issues.append("invalid_protocol_time")
    if protocol.get("environment_id", environment["env_id"]) != environment["env_id"]:
        issues.append("protocol_environment_mismatch")
    if sorted([file_reference(item) for item in protocol["datasets"]], key=lambda x: x["path"]) != environment_settings(environment)["datasets"]:
        issues.append("protocol_dataset_mismatch")
    if file_reference(protocol["evaluator"]) not in [file_reference(item) for item in environment["protected_files"]]:
        issues.append("protocol_evaluator_mismatch")
    metric = environment["primary_metric"]
    if any(protocol["metric"][k] != metric[k] for k in ("name", "direction")):
        issues.append("protocol_metric_mismatch")
    binding = spec.get("comparison", {})
    pair = next((p for p in pairs if p["pair_id"] == binding.get("pair_id")), None)
    if pair is None or pair["seed"] != spec["seed"]:
        issues.append("protocol_pair_mismatch")
    role = "baseline" if spec["purpose"] == "baseline" else "candidate"
    if spec["method_id"] != protocol["methods"][role]:
        issues.append("protocol_method_mismatch")
    if binding.get("metric_unit") != protocol["metric"]["unit"]:
        issues.append("metric_unit_mismatch")
    if binding.get("metric_selection") != protocol["metric"]["selection"]:
        issues.append("metric_selection_mismatch")
    if spec["resources"]["timeout_seconds"] != protocol["budget"]["timeout_seconds"]:
        issues.append("protocol_budget_mismatch")
    return sorted(set(issues))


def compare(service, protocol):
    """Inspect all attempts under the declared protocol ID/version, including failures."""
    validate_document(protocol, "comparison")
    key = (protocol["protocol_id"], protocol.get("version"))
    attempts, issues, slots = [], [], defaultdict(list)
    counts = Counter()
    for path in sorted(service.state.path("runs").glob("*/run.json")):
        try:
            record = service.state.read_run(path.parent.name)
        except EvidenceError:
            # An unreadable record cannot silently vanish from the denominator.
            issues.append(f"{path.parent.name}:unreadable_attempt")
            continue
        saved = record.get("protocol")
        if not isinstance(saved, dict) or (saved.get("protocol_id"), saved.get("version")) != key:
            continue
        spec = record["spec"]
        role = "baseline" if spec["purpose"] == "baseline" else "candidate"
        pair_id = spec["comparison"]["pair_id"]
        failures = service.run_issues(record)
        if protocol_settings(saved) != protocol_settings(protocol):
            failures.append("protocol_snapshot_mismatch")
        origin = spec.get("result_origin", {"kind": "unknown"})
        if origin["kind"] in {"cached", "replayed"}:
            failures.append("reused_result_not_independent")
        failures += protocol_issues(protocol, spec, record["environment"])
        row = {"run_id": record["run_id"], "pair_id": pair_id, "role": role,
               "seed": spec["seed"], "seed_evidence": "declared", "status": record["status"],
               "metric": record.get("metric"), "issues": sorted(set(failures)),
               "idempotency_key": record.get("idempotency_key"), "result_origin": origin,
               "independence": "not_assessed",
               "created_at": record["created_at"], "finished_at": record.get("finished_at"),
               "cost": service.observations(record)["cost"]}
        attempts.append(row)
        counts["attempted"] += 1
        counts[record["status"]] += 1
        if not failures:
            slots[(pair_id, role)].append(record)
            counts["valid"] += 1
        else:
            counts["excluded"] += 1
    deltas, paired = [], []
    for pair in protocol["pairs"]:
        baseline = slots[(pair["pair_id"], "baseline")]
        candidate = slots[(pair["pair_id"], "candidate")]
        if len(baseline) != 1 or len(candidate) != 1:
            reason = "ambiguous_pair" if len(baseline) > 1 or len(candidate) > 1 else "missing_pair"
            issues.append(f"{pair['pair_id']}:{reason}")
            continue
        b, c = baseline[0], candidate[0]
        if c["spec"].get("baseline_run_id") != b["run_id"]:
            issues.append(f"{pair['pair_id']}:baseline_pair_mismatch")
            continue
        delta = c["metric"] - b["metric"]
        improvement = delta if protocol["metric"]["direction"] == "maximize" else -delta
        if not math.isfinite(improvement):
            issues.append(f"{pair['pair_id']}:nonfinite_difference")
            continue
        deltas.append(improvement)
        paired.append({**pair, "baseline_run_id": b["run_id"], "candidate_run_id": c["run_id"],
                       "baseline": b["metric"], "candidate": c["metric"], "difference": delta,
                       "directional_improvement": improvement})
    if not attempts:
        issues.append("protocol_not_referenced")
    counts.update(expected_pairs=len(protocol["pairs"]), paired=len(paired),
                  missing_pairs=len(protocol["pairs"]) - len(paired),
                  declared_reused=sum(r["result_origin"]["kind"] in {"cached", "replayed"} for r in attempts),
                  origin_unknown=sum(r["result_origin"]["kind"] == "unknown" for r in attempts))
    walls = [row["cost"].get("managed_wall_seconds") for row in attempts]
    known_walls = [value for value in walls if value is not None]
    scope_counts = Counter()
    for row in attempts:
        for entry in row["cost"].get("entries", []):
            scope = entry.get("scope")
            if scope in {"run", "search", "selected_candidate"}:
                scope_counts[scope] += 1
    censored_attempts = counts["timed_out"] + counts["failed"] + counts["cancelled"] + counts["interrupted"]
    censoring = {
        "timed_out": counts["timed_out"],
        "failed": counts["failed"],
        "cancelled": counts["cancelled"],
        "interrupted": counts["interrupted"],
        "censored_attempts": censored_attempts,
        "censored_rate": (censored_attempts / counts["attempted"]) if counts["attempted"] else 0.0,
    }
    validation_reuse_warning = (
        "Retrospective protocol or reused/cached results risk validation-set contamination; "
        "confirm on an untouched holdout or fresh runs."
        if protocol["timing"] == "retrospective" or counts["declared_reused"] > 0
        else None
    )
    cost_separation = {
        "run_entries": scope_counts["run"],
        "search_entries": scope_counts["search"],
        "selected_candidate_entries": scope_counts["selected_candidate"],
        "search_cost_reported": scope_counts["search"] > 0,
    }
    evidence = {"protocol_id": protocol["protocol_id"], "protocol": protocol, "attempts": attempts,
                "denominator": dict(counts), "pairs": paired,
                "descriptive": {"mean_directional_improvement": sum(x / len(deltas) for x in deltas) if deltas else None},
                "censoring": censoring,
                "validation_reuse_warning": validation_reuse_warning,
                "cost_separation": cost_separation,
                "budget_basis": "wall_timeout_only", "total_cost": "unknown",
                "managed_attempt_wall_seconds": sum(known_walls),
                "wall_cost_coverage": {"known": len(known_walls), "attempts": len(attempts)},
                "search_cost_completeness": "not_assessed",
                "statistical_support": "not_assessed", "scientific_validity": "not_assessed",
                "registration": "local_snapshot_not_independent_preregistration",
                "timing": protocol["timing"]}
    return sorted(set(issues)), evidence
