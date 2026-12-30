"""Role-partitioned runtime apparatus digest over declared evaluator/protected files."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .evidence_contracts import EvidenceError
from .research_state import within

_CHUNK_BYTES = 1_048_576


def _sha256_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            size += len(chunk)
            hasher.update(chunk)
    return hasher.hexdigest(), size


def compute_apparatus_digest(
    project: Path | str,
    environment: dict[str, Any],
    *,
    overlay_work: Path | str | None = None,
    repo_root: Path | str | None = None,
) -> dict[str, Any]:
    """Hash declared protected_files bytes only (never candidate code, keep_files, or plugin code)."""
    project_root = Path(project).resolve()
    overlay_resolved = Path(overlay_work).resolve() if overlay_work is not None else None
    repo_resolved = Path(repo_root).resolve() if repo_root is not None else None
    declared = sorted(
        {item["path"]: item for item in (environment.get("protected_files") or []) if isinstance(item, dict) and item.get("path")}.items()
    )
    files: list[dict[str, Any]] = []
    combined = hashlib.sha256()
    for rel_path, item in declared:
        if overlay_resolved is not None and repo_resolved is not None:
            proj_target = within(project_root, rel_path)
            if proj_target.is_relative_to(repo_resolved):
                repo_rel = proj_target.relative_to(repo_resolved).as_posix()
                overlay_target = within(overlay_resolved, repo_rel)
                target = overlay_target if overlay_target.exists() else within(project_root, rel_path, exists=True)
            else:
                target = within(project_root, rel_path, exists=True)
        else:
            target = within(project_root, rel_path, exists=True)
        if not target.is_file():
            raise EvidenceError("input_unavailable", f"Declared protected file is not a file: {rel_path}")
        digest, size = _sha256_file(target)
        entry: dict[str, Any] = {"path": rel_path, "sha256": digest, "size_bytes": size}
        if item.get("version"):
            entry["version"] = item["version"]
        files.append(entry)
        combined.update(rel_path.encode("utf-8"))
        combined.update(b"\x00")
        combined.update(digest.encode("ascii"))
        combined.update(b"\x00")
    return {
        "digest": combined.hexdigest(),
        "scope": "protected_files_only",
        "excludes": ["candidate_code", "keep_files", "plugin_code"],
        "files": files,
    }


def _digest_of(mapping: Any) -> str | None:
    return mapping["digest"] if isinstance(mapping, dict) and isinstance(mapping.get("digest"), str) else None


def summarize_apparatus_drift(
    records: list[dict[str, Any]],
    *,
    protocol: dict[str, Any] | None = None,
    current_digest: str | None = None,
) -> dict[str, Any]:
    """Diagnostic-only apparatus drift summary across managed runs (never a blocking hash gate)."""
    digests_observed: list[str] = []
    seen_digests: set[str] = set()
    mid_run_drifted: list[str] = []
    missing_digest_runs: list[str] = []
    amendment_reasons: list[str] = []
    pair_digests: dict[str, dict[str, set[str]]] = {}

    if isinstance(protocol, dict):
        reason = protocol.get("apparatus_amendment_reason")
        if isinstance(reason, str) and reason.strip():
            amendment_reasons.append(reason.strip())

    for rec in records:
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("run_id") or "")
        digest = _digest_of(rec.get("apparatus"))
        if digest:
            if digest not in seen_digests:
                seen_digests.add(digest)
                digests_observed.append(digest)
        elif rid:
            missing_digest_runs.append(rid)

        finish_digest = _digest_of(rec.get("apparatus_at_finish"))
        if digest and finish_digest and finish_digest != digest and rid:
            mid_run_drifted.append(rid)

        spec = rec.get("spec") if isinstance(rec.get("spec"), dict) else {}
        run_reason = spec.get("apparatus_amendment_reason")
        if isinstance(run_reason, str) and run_reason.strip() and run_reason.strip() not in amendment_reasons:
            amendment_reasons.append(run_reason.strip())

        comp = spec.get("comparison") if isinstance(spec.get("comparison"), dict) else None
        pair_id = comp.get("pair_id") if comp else None
        role = "baseline" if spec.get("purpose") == "baseline" else "candidate"
        if isinstance(pair_id, str) and digest:
            pair_digests.setdefault(pair_id, {"baseline": set(), "candidate": set()})[role].add(digest)

    drifted_pairs = sorted(
        pair_id
        for pair_id, sides in pair_digests.items()
        if sides["baseline"] and sides["candidate"] and sides["baseline"] != sides["candidate"]
    )
    current_drifted = bool(
        current_digest and digests_observed and any(d != current_digest for d in digests_observed)
    )
    apparatus_drifted = len(digests_observed) > 1 or bool(mid_run_drifted) or bool(drifted_pairs) or current_drifted

    return {
        "scope": "protected_files_only",
        "apparatus_drifted": apparatus_drifted,
        "digests_observed": digests_observed,
        "current_digest": current_digest,
        "current_drifted": current_drifted,
        "drifted_pairs": drifted_pairs,
        "mid_run_drifted_runs": sorted(set(mid_run_drifted)),
        "missing_digest_runs": sorted(set(missing_digest_runs)),
        "amended": bool(amendment_reasons),
        "amendment_reasons": amendment_reasons,
    }
