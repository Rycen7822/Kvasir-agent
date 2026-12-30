"""Keep-hash-bound static diff leakage scan and optional split-file train-only null controls."""
from __future__ import annotations

import csv
import difflib
import math
from pathlib import Path
import random
import re
from typing import Any

from .clean_overlay import hash_keep_files_exact, validate_relative_keep_path
from .comparison import environment_settings
from .evidence_contracts import EvidenceError
from .research_state import within

_TOKEN_RE = re.compile(r"[A-Za-z0-9_.|+\-]+")
_URL_RE = re.compile(r"https?://|\bwww\.|\bdoi\s*:|\b10\.\d{4,9}/", re.IGNORECASE)
_DECIMAL_RE = re.compile(r"(?<![\w.])-?\d+\.\d+(?:[eE][-+]?\d+)?")
_SCOPE_NOTE = (
    "Static scan inspects declared keep_files diffs bound to keep_hash_exact; optional train-only "
    "target permutation checks supervised target/ID memorization scored against unshuffled eval truth "
    "and does not detect unsupervised transductive feature scaling."
)


def _is_number(token: str) -> bool:
    try:
        float(token)
    except ValueError:
        return False
    return True


def _load_forbidden_tokens(project_root: Path, token_sources: list[dict[str, Any]] | None) -> frozenset[str]:
    tokens: set[str] = set()
    for src in token_sources or []:
        if not isinstance(src, dict) or not src.get("path"):
            continue
        min_len = max(2, int(src.get("min_len", 4)))
        target = within(project_root, str(src["path"]), exists=True)
        if not target.is_file():
            raise EvidenceError("input_unavailable", f"token_source is not a file: {src['path']}")
        columns = src.get("columns")
        if columns:
            with target.open(newline="", encoding="utf-8", errors="replace") as handle:
                for row in csv.DictReader(handle):
                    for col in columns:
                        val = str(row.get(col) or "").strip()
                        if len(val) >= min_len and not _is_number(val):
                            tokens.add(val)
        else:
            for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
                val = line.strip()
                if len(val) >= min_len and not _is_number(val):
                    tokens.add(val)
    return frozenset(tokens)


def _added_text(base_file: Path | None, cand_file: Path) -> str:
    after = cand_file.read_text(encoding="utf-8", errors="replace")
    if base_file is None or not base_file.is_file():
        return after
    before_lines = base_file.read_text(encoding="utf-8", errors="replace").splitlines()
    after_lines = after.splitlines()
    added: list[str] = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, before_lines, after_lines, autojunk=False).get_opcodes():
        if tag in ("insert", "replace"):
            added.extend(after_lines[j1:j2])
    return "\n".join(added)


def scan_keep_files(
    root: Path | str,
    keep_files: list[str],
    *,
    project_root: Path | str | None = None,
    token_sources: list[dict[str, Any]] | None = None,
    ban_urls: bool = True,
    literal_cap: int = 200,
    base_root: Path | str | None = None,
) -> dict[str, Any]:
    """Scan declared keep_files (diff-scoped when base_root is given) bound to keep_hash_exact."""
    cand_root = Path(root).resolve()
    proj_root = Path(project_root).resolve() if project_root is not None else cand_root
    base_path = Path(base_root).resolve() if base_root is not None else None
    keep_hash_exact = hash_keep_files_exact(cand_root, keep_files)
    forbidden = _load_forbidden_tokens(proj_root, token_sources)

    findings: list[dict[str, Any]] = []
    total_decimals = 0
    forbidden_hits = 0
    url_hits = 0

    for raw in sorted(keep_files):
        rel = validate_relative_keep_path(raw)
        cand_file = cand_root / rel
        base_file = (base_path / rel) if base_path is not None else None
        text = _added_text(base_file, cand_file)
        if forbidden:
            hits = sorted({tok.strip(".-|+") for tok in _TOKEN_RE.findall(text)} & forbidden)
            if hits:
                forbidden_hits += len(hits)
                findings.append({"file": rel.as_posix(), "kind": "forbidden_token", "count": len(hits), "sample": hits[0][:80]})
        if ban_urls and (match := _URL_RE.search(text)):
            url_hits += 1
            findings.append({"file": rel.as_posix(), "kind": "url_or_doi", "sample": match.group(0)[:80]})
        decimals = len(_DECIMAL_RE.findall(text))
        total_decimals += decimals
        if literal_cap >= 0 and decimals > literal_cap:
            findings.append({"file": rel.as_posix(), "kind": "dense_numeric_table", "count": decimals, "cap": literal_cap})

    return {
        "ok": not findings,
        "keep_hash_exact": keep_hash_exact,
        "diff_scoped": base_path is not None,
        "findings": findings,
        "stats": {
            "files_scanned": len(keep_files),
            "total_decimals": total_decimals,
            "forbidden_hits": forbidden_hits,
            "url_hits": url_hits,
        },
        "scope_note": _SCOPE_NOTE,
    }


def stage_shuffled_train_csv(
    src_csv: Path,
    dst_csv: Path,
    target_column: str,
    control_seed: int,
) -> dict[str, Any]:
    """Deterministically permute target_column in a declared train-split CSV into dst_csv."""
    with src_csv.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        if target_column not in fieldnames:
            raise EvidenceError("invalid_null_control", f"Target column {target_column!r} not found in train CSV.")
        rows = list(reader)
    if len(rows) < 2:
        raise EvidenceError("invalid_null_control", "Train CSV must contain at least 2 rows for target permutation.")
    original = [row[target_column] for row in rows]
    distinct_targets = len(set(original))
    if distinct_targets < 2:
        raise EvidenceError("invalid_null_control", "Train CSV target column must contain at least 2 distinct values for permutation.")
    rng = random.Random(int(control_seed))
    shuffled = list(original)
    rng.shuffle(shuffled)
    if shuffled == original:
        shuffled = shuffled[1:] + shuffled[:1]
    changed_rows = sum(a != b for a, b in zip(original, shuffled))
    if changed_rows == 0:
        raise EvidenceError("invalid_null_control", "Target permutation changed zero rows.")
    dst_csv.parent.mkdir(parents=True, exist_ok=True)
    with dst_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row, new_target in zip(rows, shuffled):
            writer.writerow({**row, target_column: new_target})
    return {
        "row_count": len(rows),
        "target_column": target_column,
        "control_seed": int(control_seed),
        "distinct_targets": distinct_targets,
        "changed_rows": changed_rows,
    }


def audit_leakage_runs(service: Any, spec: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """Verify static keep-file scan and optional keep_hash_exact-bound detached null controls."""
    issues: list[str] = []
    cand_id = spec["candidate_run_id"]
    try:
        cand = service.state.read_run(cand_id)
    except EvidenceError as exc:
        return [f"candidate:{exc.kind}"], []

    cand_issues = service.run_issues(cand)
    issues.extend(f"candidate:{item}" for item in cand_issues)

    overlay = cand.get("clean_overlay_result")
    cand_exact = overlay.get("keep_hash_exact") if isinstance(overlay, dict) else None
    if not isinstance(cand_exact, str) or len(cand_exact) != 64:
        issues.append("candidate:missing_keep_hash_exact")

    static_audit = overlay.get("static_audit") if isinstance(overlay, dict) else None
    if isinstance(static_audit, dict):
        if static_audit.get("keep_hash_exact") != cand_exact:
            issues.append("candidate:static_audit_hash_mismatch")
        if not static_audit.get("ok"):
            for finding in static_audit.get("findings") or []:
                issues.append(f"static_audit:{finding.get('kind', 'violation')}:{finding.get('file', '')}")

    null_ids = list(spec.get("null_run_ids") or [])
    null_bound = spec.get("null_bound")
    has_valid_null_bound = (
        null_bound is not None
        and not isinstance(null_bound, bool)
        and isinstance(null_bound, (int, float))
        and math.isfinite(float(null_bound))
    )
    if null_ids and not has_valid_null_bound:
        issues.append("missing_null_bound")

    cand_env = cand.get("environment")
    cand_env_settings = None
    if isinstance(cand_env, dict):
        try:
            cand_env_settings = environment_settings(cand_env)
        except (KeyError, TypeError):
            cand_env_settings = None
    cand_spec = cand.get("spec") if isinstance(cand.get("spec"), dict) else {}
    cand_origin = cand_spec.get("result_origin")
    if isinstance(cand_origin, dict) and cand_origin.get("kind") in {"replayed", "cached"}:
        issues.append("candidate:reused_result_not_independent")
    cand_null = cand_spec.get("null_control")
    if (isinstance(cand_null, dict) and cand_null.get("enabled")) or isinstance(cand.get("null_control_result"), dict):
        issues.append("candidate:null_control_enabled")
    cand_cmd = cand_spec.get("command")
    cand_base_ref = overlay.get("base_ref") if isinstance(overlay, dict) else None

    def _norm_cwd(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        try:
            return str(within(service.state.project, value))
        except EvidenceError:
            return value

    cand_cwd_norm = _norm_cwd(cand_spec.get("cwd"))
    env_metric = (
        cand_env.get("primary_metric")
        if isinstance(cand_env, dict) and isinstance(cand_env.get("primary_metric"), dict)
        else {}
    )
    env_direction = env_metric.get("direction")
    spec_direction = spec.get("direction")
    if spec_direction is not None and env_direction in {"maximize", "minimize"} and spec_direction != env_direction:
        issues.append("direction_mismatch")
    direction = env_direction if env_direction in {"maximize", "minimize"} else (spec_direction or "maximize")
    null_reports: list[dict[str, Any]] = []
    seen_seeds: set[int] = set()

    for nid in null_ids:
        if nid == cand_id:
            issues.append(f"null:{nid}:null_run_same_as_candidate")
            continue
        try:
            nrec = service.state.read_run(nid)
        except EvidenceError as exc:
            issues.append(f"null:{nid}:{exc.kind}")
            continue
        n_issues = service.run_issues(nrec)
        issues.extend(f"null:{nid}:{item}" for item in n_issues)
        n_spec = nrec.get("spec") if isinstance(nrec.get("spec"), dict) else {}
        n_origin = n_spec.get("result_origin")
        if isinstance(n_origin, dict) and n_origin.get("kind") in {"replayed", "cached"}:
            issues.append(f"null:{nid}:reused_result_not_independent")
        n_env = nrec.get("environment")
        n_env_settings = None
        if isinstance(n_env, dict):
            try:
                n_env_settings = environment_settings(n_env)
            except (KeyError, TypeError):
                n_env_settings = None
        if cand_env_settings is None or n_env_settings != cand_env_settings:
            issues.append(f"null:{nid}:environment_mismatch")
        if n_spec.get("command") != cand_cmd:
            issues.append(f"null:{nid}:command_mismatch")
        if cand_cwd_norm is None or _norm_cwd(n_spec.get("cwd")) != cand_cwd_norm:
            issues.append(f"null:{nid}:cwd_mismatch")
        n_ctrl = n_spec.get("null_control")
        if not isinstance(n_ctrl, dict) or not n_ctrl.get("enabled"):
            issues.append(f"null:{nid}:missing_null_control_spec")
        else:
            cseed = int(n_ctrl["control_seed"])
            if cseed in seen_seeds:
                issues.append(f"null:{nid}:duplicate_control_seed")
            seen_seeds.add(cseed)
        n_res = nrec.get("null_control_result")
        changed_rows = n_res.get("changed_rows") if isinstance(n_res, dict) else None
        distinct_targets = n_res.get("distinct_targets") if isinstance(n_res, dict) else None
        if (
            not isinstance(n_res, dict)
            or type(changed_rows) is not int
            or changed_rows <= 0
            or type(distinct_targets) is not int
            or distinct_targets <= 1
            or (isinstance(n_ctrl, dict) and n_ctrl.get("enabled") and n_res.get("control_seed") != int(n_ctrl["control_seed"]))
        ):
            issues.append(f"null:{nid}:invalid_null_control_result")
        n_overlay = nrec.get("clean_overlay_result")
        n_exact = n_overlay.get("keep_hash_exact") if isinstance(n_overlay, dict) else None
        if not isinstance(n_exact, str) or n_exact != cand_exact:
            issues.append(f"null:{nid}:decoy_swap_keep_hash_mismatch")
        n_base_ref = n_overlay.get("base_ref") if isinstance(n_overlay, dict) else None
        if not isinstance(overlay, dict) or not isinstance(n_overlay, dict) or n_base_ref != cand_base_ref:
            issues.append(f"null:{nid}:overlay_base_ref_mismatch")
        metric_val = nrec.get("metric")
        collapsed: bool | None = None
        if has_valid_null_bound and isinstance(metric_val, (int, float)) and not isinstance(metric_val, bool):
            collapsed = (float(metric_val) <= float(null_bound)) if direction == "maximize" else (float(metric_val) >= float(null_bound))
            if not collapsed:
                issues.append(f"null:{nid}:null_control_failed_to_collapse")
        null_reports.append({
            "run_id": nid,
            "keep_hash_exact": n_exact,
            "matches_candidate_hash": bool(isinstance(n_exact, str) and n_exact == cand_exact),
            "control_seed": n_ctrl.get("control_seed") if isinstance(n_ctrl, dict) else None,
            "metric": metric_val,
            "collapsed": collapsed,
        })

    if static_audit is None and not null_ids:
        issues.append("no_static_audit_or_null_controls")

    evidence_entry = {
        "candidate_run_id": cand_id,
        "keep_hash_exact": cand_exact,
        "static_audit": static_audit,
        "null_controls": null_reports,
        "null_bound": null_bound,
        "direction": direction,
        "scope_note": _SCOPE_NOTE,
    }
    return sorted(set(issues)), [evidence_entry]
