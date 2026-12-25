"""Keep-hash-bound static diff leakage scan and optional split-file train-only null controls."""
from __future__ import annotations

import csv
import difflib
from pathlib import Path
import random
import re
from typing import Any

from .clean_overlay import hash_keep_files_exact, validate_relative_keep_path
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
    for line in difflib.unified_diff(before_lines, after_lines, n=0, lineterm=""):
        if line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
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
    rng = random.Random(int(control_seed))
    shuffled = list(original)
    rng.shuffle(shuffled)
    if distinct_targets > 1 and shuffled == original:
        shuffled = shuffled[1:] + shuffled[:1]
    dst_csv.parent.mkdir(parents=True, exist_ok=True)
    with dst_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row, new_target in zip(rows, shuffled):
            writer.writerow({**row, target_column: new_target})
    changed_rows = sum(a != b for a, b in zip(original, shuffled))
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
    direction = spec.get("direction") or cand.get("environment", {}).get("primary_metric", {}).get("direction", "maximize")
    null_reports: list[dict[str, Any]] = []
    seen_seeds: set[int] = set()

    for nid in null_ids:
        try:
            nrec = service.state.read_run(nid)
        except EvidenceError as exc:
            issues.append(f"null:{nid}:{exc.kind}")
            continue
        n_issues = service.run_issues(nrec)
        issues.extend(f"null:{nid}:{item}" for item in n_issues)
        n_ctrl = nrec.get("spec", {}).get("null_control")
        if not isinstance(n_ctrl, dict) or not n_ctrl.get("enabled"):
            issues.append(f"null:{nid}:missing_null_control_spec")
        else:
            cseed = int(n_ctrl["control_seed"])
            if cseed in seen_seeds:
                issues.append(f"null:{nid}:duplicate_control_seed")
            seen_seeds.add(cseed)
        n_overlay = nrec.get("clean_overlay_result")
        n_exact = n_overlay.get("keep_hash_exact") if isinstance(n_overlay, dict) else None
        if not isinstance(n_exact, str) or n_exact != cand_exact:
            issues.append(f"null:{nid}:decoy_swap_keep_hash_mismatch")
        metric_val = nrec.get("metric")
        collapsed: bool | None = None
        if null_bound is not None and isinstance(metric_val, (int, float)) and not isinstance(metric_val, bool):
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
