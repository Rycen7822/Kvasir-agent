"""Service-derived claim trust graph, scope-separated revocation, and claim-map export."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

try:
    from .planner import require_active_run, task_board
    from .store import new_id
except ImportError:
    from planner import require_active_run, task_board
    from store import new_id

SUBSTANTIVE_EVIDENCE_KINDS = frozenset({"analytical", "verified_code", "empirical", "retrieved"})
EVIDENCE_KINDS = SUBSTANTIVE_EVIDENCE_KINDS | frozenset({"format_contract", "meta_speculation"})
FINDING_SCOPES = frozenset({"record", "application", "draft"})
FINDING_SEVERITIES = frozenset({"error", "gap", "uncertain", "note"})
REPAIR_KINDS = frozenset({"none", "presentation", "research"})
VERDICTS = frozenset({"pass", "revise", "inconclusive"})
CHALLENGE_OUTCOMES = frozenset({"dismiss", "sustain"})
FORBIDDEN_CALLER_TRUST_FIELDS = frozenset({
    "current_trust", "satisfaction", "derived_status", "blocked_by", "laundered_from",
    "distinct_origin_count", "supporter_report_count", "single_origin_echo_risk",
    "superseded_by", "retired", "active",
})
_NON_CORE_WS = re.compile(r"\s+")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_VERIFIER_MODES = frozenset({"final", "local", "check_report"})
_VERIFIER_ROLES = ("final_verifier", "local_verifier", "report_checker")
_SUBSTANTIVE_REPORT_STATUSES = frozenset({"finished", "partial"})
_HEX_64_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_MAX_RECEIPT_FILE_BYTES = 50 * 1024 * 1024
_FIELD_CONFIRMATION_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*|__)?confirmation[\s_-]*status(?:\*\*|__)?\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_FIELD_VERDICT_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*|__)?verdict(?:\*\*|__)?\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_FIELD_REPAIR_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*|__)?repair[\s_-]*kind(?:\*\*|__)?\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_INLINE_REPAIR_RE = re.compile(r"\brepair[\s_-]*kind\s*[:：]\s*([A-Za-z_-]+)", re.IGNORECASE)
_FIELD_CONFIRMED_IDS_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*|__)?confirmed[\s_-]*claim[\s_-]*ids?(?:\*\*|__)?\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)
_SCOPE_FINDINGS_PREFIX_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*|__)?scope[\s_-]*tagged[\s_-]*findings?(?:\*\*|__)?\s*[:：]\s*",
    re.IGNORECASE,
)
_FINDING_LINE_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*`?\[(record|application|draft)\]`?\s*"
    r"`?\((error|gap|uncertain|note)\)`?\s*"
    r"(?:`?\[([A-Za-z0-9_.:-]+)\]`?|([A-Za-z0-9_.:-]+))?\s*"
    r"[:：]\s*(.+?)\s*$",
    re.IGNORECASE,
)
_HEADING_OR_FIELD_RE = re.compile(r"^\s*(?:#{1,6}\s|(?:[-*+]|\d+\.)?\s*(?:\*\*|__)[A-Za-z][^:*_]{1,40}(?:\*\*|__)\s*[:：]|[A-Za-z][A-Za-z\s_-]{1,30}\s*[:：])")
_PLACEHOLDER_TOKENS = frozenset({"none", "n/a", "na", "null", "nil", "-", "[]"})


def _clean_field_token(raw: str) -> str:
    cleaned = raw.strip()
    cleaned = re.split(r"\s*(?:—|--|\(|;|\|)\s*", cleaned, maxsplit=1)[0].strip()
    return cleaned.strip("`*_'\"[]().,;:")


def _normalize_verdict(raw: str) -> str | None:
    token = _clean_field_token(raw).lower().replace("-", "_").replace(" ", "_")
    token = re.sub(r"_+", "_", token).strip("_")
    if token in {"pass", "confirmed", "confirm"}:
        return "pass"
    if token in {"revise", "needs_correction", "need_correction", "incomplete", "fail", "failed", "reject", "rejected"}:
        return "revise"
    if token == "inconclusive":
        return "inconclusive"
    return None


def _normalize_repair_kind(raw: str) -> str | None:
    token = _clean_field_token(raw).lower()
    return token if token in REPAIR_KINDS else None


def _normalize_confirmation_status(raw: str) -> str | None:
    token = _clean_field_token(raw).lower().replace("-", "_").replace(" ", "_")
    token = re.sub(r"_+", "_", token).strip("_")
    if token in {"confirmed", "needs_correction"}:
        return token
    return None


def _parse_confirmed_claim_ids(lines: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()

    def collect_tokens(segment: str) -> None:
        stripped = segment.strip().strip("[]")
        if not stripped or stripped.lower() in _PLACEHOLDER_TOKENS:
            return
        for part in re.split(r"[,;\s]+", stripped):
            tok = part.strip("`*_'\"[]().,;:")
            if tok and tok.lower() not in _PLACEHOLDER_TOKENS and _SAFE_ID.fullmatch(tok) and tok not in seen:
                seen.add(tok)
                out.append(tok)

    idx = 0
    while idx < len(lines):
        match = _FIELD_CONFIRMED_IDS_RE.match(lines[idx])
        if match:
            rest = match.group(1).strip()
            if rest:
                collect_tokens(rest)
            else:
                j = idx + 1
                while j < len(lines):
                    nxt = lines[j].strip()
                    if not nxt or _HEADING_OR_FIELD_RE.match(nxt):
                        break
                    bullet = re.match(r"^(?:[-*+]|\d+\.)\s*(.+)$", nxt)
                    if not bullet:
                        break
                    collect_tokens(bullet.group(1))
                    j += 1
                idx = j - 1
        idx += 1
    return out


def parse_verifier_report(text: str, *, mode: str = "final") -> dict[str, Any]:
    """Deterministically extract structured verdict fields and scope-tagged findings from a verifier report."""
    warnings: list[str] = []
    if not isinstance(text, str) or not text.strip():
        return {
            "parsed_ok": False,
            "verdict": None,
            "repair_kind": None,
            "confirmation_status": None,
            "findings": [],
            "confirmed_claim_ids": [],
            "parse_warnings": ["empty_report"],
        }

    confirmation_status: str | None = None
    conf_matches = _FIELD_CONFIRMATION_RE.findall(text)
    if conf_matches:
        confirmation_status = _normalize_confirmation_status(conf_matches[-1])
        if confirmation_status is None:
            warnings.append(f"unrecognized_confirmation_status:{_clean_field_token(conf_matches[-1])}")

    verdict: str | None = None
    verdict_matches = _FIELD_VERDICT_RE.findall(text)
    if verdict_matches:
        verdict = _normalize_verdict(verdict_matches[-1])
        if verdict is None:
            warnings.append(f"unrecognized_verdict:{_clean_field_token(verdict_matches[-1])}")

    repair_kind: str | None = None
    repair_matches = _FIELD_REPAIR_RE.findall(text)
    if repair_matches:
        repair_kind = _normalize_repair_kind(repair_matches[-1])
        if repair_kind is None:
            warnings.append(f"unrecognized_repair_kind:{_clean_field_token(repair_matches[-1])}")
    else:
        inline_repairs = _INLINE_REPAIR_RE.findall(text)
        if inline_repairs:
            repair_kind = _normalize_repair_kind(inline_repairs[-1])

    lines = text.splitlines()
    findings: list[dict[str, Any]] = []
    for raw_line in lines:
        candidate = _SCOPE_FINDINGS_PREFIX_RE.sub("", raw_line)
        fmatch = _FINDING_LINE_RE.match(candidate)
        if not fmatch:
            continue
        scope = fmatch.group(1).lower()
        severity = fmatch.group(2).lower()
        target_raw = (fmatch.group(3) or fmatch.group(4) or "").strip()
        target_claim_id = None if not target_raw or target_raw.lower() in _PLACEHOLDER_TOKENS else target_raw
        reason = fmatch.group(5).strip()
        if not reason:
            continue
        entry: dict[str, Any] = {"scope": scope, "severity": severity, "reason": reason}
        if target_claim_id is not None:
            entry["target_claim_id"] = target_claim_id
        elif scope == "record" and severity in {"error", "gap"}:
            warnings.append("record_finding_missing_target_claim_id")
        findings.append(entry)

    confirmed_claim_ids = _parse_confirmed_claim_ids(lines)

    if mode == "check_report" and confirmation_status is None and not any(w.startswith("unrecognized_confirmation_status") for w in warnings):
        warnings.append("missing_confirmation_status")
    if verdict is None and not any(w.startswith("unrecognized_verdict") for w in warnings):
        warnings.append("missing_verdict")
    if repair_kind is None and not any(w.startswith("unrecognized_repair_kind") for w in warnings):
        warnings.append("missing_repair_kind")

    blocking = [f for f in findings if f["severity"] in {"error", "gap"}]
    if verdict == "pass" and (repair_kind not in {None, "none"} or blocking):
        warnings.append("verdict_pass_conflicts_with_repair_or_findings")

    parsed_ok = (
        verdict in VERDICTS
        and repair_kind in REPAIR_KINDS
        and (mode != "check_report" or confirmation_status in {"confirmed", "needs_correction"})
    )
    return {
        "parsed_ok": parsed_ok,
        "verdict": verdict,
        "repair_kind": repair_kind,
        "confirmation_status": confirmation_status,
        "findings": findings,
        "confirmed_claim_ids": confirmed_claim_ids,
        "parse_warnings": list(dict.fromkeys(warnings)),
    }
_ARXIV_ID_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", re.I)
_DOI_RE = re.compile(r"(?:(?:dx\.)?doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s<>\"'`)\]]+)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"'`)\]]+", re.I)
_HF_URI_RE = re.compile(r"hf://[^\s<>\"'`)\]]+", re.I)
_TRAILING_PUNCT = ".,;:)]}>\"'"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonicalize_origin(raw: str) -> str:
    """Normalize a source/origin reference so copies of the same primary source share one key."""
    cleaned = raw.strip().rstrip(_TRAILING_PUNCT)
    if not cleaned:
        return ""
    arxiv_match = _ARXIV_ID_RE.search(cleaned)
    if arxiv_match:
        return f"arxiv:{arxiv_match.group(1)}"
    doi_match = _DOI_RE.search(cleaned)
    if doi_match:
        return f"doi:{doi_match.group(1).rstrip(_TRAILING_PUNCT).lower()}"
    if cleaned.lower().startswith(("http://", "https://")):
        parts = urlsplit(cleaned)
        host = parts.netloc.lower()
        path = parts.path.rstrip("/") or ""
        return urlunsplit(("https", host, path, parts.query, ""))
    if cleaned.lower().startswith("hf://"):
        return cleaned.rstrip("/")
    return _NON_CORE_WS.sub(" ", cleaned)


def origin_fingerprint(origin: str) -> str:
    """8-byte (16-hex-char) AgentEcho-style SHA-256 fingerprint of a canonical origin."""
    return sha256_text(canonicalize_origin(origin))[:16]


def unique_canonical_origins(items) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            canon = canonicalize_origin(item)
            if canon and canon not in seen:
                seen.add(canon)
                out.append(canon)
    return out


def extract_origins_from_text(text: str) -> list[str]:
    """Extract and canonicalize unique primary-source origins (URLs, arXiv IDs, DOIs, hf://) from text."""
    if not isinstance(text, str) or not text:
        return []
    matches = (m.group(0) for pattern in (_URL_RE, _ARXIV_ID_RE, _DOI_RE, _HF_URI_RE) for m in pattern.finditer(text))
    return unique_canonical_origins(matches)


def report_origins(report: dict[str, Any]) -> list[str]:
    """Return deduplicated canonical origins associated with a report row."""
    raw = json.loads(report.get("raw_json") or "{}")
    combined: list[str] = []
    for key in ("extracted_origins", "origins", "sources"):
        vals = raw.get(key)
        if isinstance(vals, list):
            combined.extend(vals)
    if not combined:
        return extract_origins_from_text(raw.get("content") or report.get("summary") or "")
    return unique_canonical_origins(combined)


def partition_report_origins(
    reports: list[dict[str, Any]],
) -> tuple[dict[str, list[str]], int, list[dict[str, Any]], list[dict[str, Any]]]:
    """Group canonical origins across reports into shared (>=2 reports) and unique (1 report) buckets."""
    report_origin_map: dict[str, list[str]] = {}
    origin_to_reports: dict[str, list[str]] = {}
    total_mentions = 0
    for row in reports:
        rid = row["report_id"]
        origins = report_origins(row)
        report_origin_map[rid] = origins
        total_mentions += len(origins)
        for origin in origins:
            origin_to_reports.setdefault(origin, []).append(rid)

    shared_origins = [
        {
            "origin": origin,
            "fingerprint": origin_fingerprint(origin),
            "report_count": len(rids),
            "report_ids": rids,
        }
        for origin, rids in sorted(origin_to_reports.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        if len(rids) >= 2
    ]
    unique_origins = [
        {
            "origin": origin,
            "fingerprint": origin_fingerprint(origin),
            "report_id": rids[0],
        }
        for origin, rids in sorted(origin_to_reports.items())
        if len(rids) == 1
    ]
    return report_origin_map, total_mentions, shared_origins, unique_origins


def held_sources_manifest(store, run_id: str, *, max_items: int = 30, conn=None) -> list[dict[str, Any]]:
    """Build a bounded canonical source-holding manifest from collected non-verifier reports and claims."""
    tasks_by_id = {row["task_id"]: row for row in store.list_rows("agent_tasks", run_id, conn=conn)}
    by_origin: dict[str, dict[str, Any]] = {}
    for row in store.list_rows("reports", run_id, conn=conn):
        if _is_verifier_report(row, tasks_by_id):
            continue
        rid = row["report_id"]
        for origin in report_origins(row):
            entry = by_origin.setdefault(origin, {
                "origin": origin,
                "fingerprint": origin_fingerprint(origin),
                "report_ids": [],
            })
            if rid not in entry["report_ids"]:
                entry["report_ids"].append(rid)
    for claim in _load_claims_raw(store, run_id, conn=conn).values():
        for origin in unique_canonical_origins(claim.get("evidence_origins") or []):
            by_origin.setdefault(origin, {
                "origin": origin,
                "fingerprint": origin_fingerprint(origin),
                "report_ids": [claim["report_id"]] if claim.get("report_id") else [],
            })
    items = [{**entry, "report_count": len(entry["report_ids"])} for entry in by_origin.values()]
    items.sort(key=lambda x: (-x["report_count"], x["origin"]))
    return items[:max_items]


def compute_echo_metrics(
    store,
    run_id: str,
    claims: dict[str, dict[str, Any]] | None = None,
    reports: list[dict[str, Any]] | None = None,
    tasks_by_id: dict[str, dict[str, Any]] | None = None,
    *,
    conn=None,
) -> dict[str, Any]:
    """Compute P2 source-echo ratio, duplicate/unique origins, and per-claim single-origin echo risk."""
    claims = claims if claims is not None else _load_claims_raw(store, run_id, conn=conn)
    reports = reports if reports is not None else store.list_rows("reports", run_id, conn=conn)
    tasks_by_id = tasks_by_id if tasks_by_id is not None else {row["task_id"]: row for row in store.list_rows("agent_tasks", run_id, conn=conn)}
    research_reports = [row for row in reports if not _is_verifier_report(row, tasks_by_id)]
    report_origin_map, total_mentions, duplicate_origins, unique_origins = partition_report_origins(research_reports)
    unique_count = len(duplicate_origins) + len(unique_origins)
    source_echo_ratio = round(1.0 - (unique_count / total_mentions), 4) if total_mentions > 0 else 0.0

    per_claim: dict[str, dict[str, Any]] = {}
    single_origin_echo_claims: list[str] = []
    for cid, claim in claims.items():
        supporters = list(dict.fromkeys(
            ([claim["report_id"]] if claim.get("report_id") else [])
            + list(claim.get("supporting_report_ids") or [])
        ))
        explicit = unique_canonical_origins(claim.get("evidence_origins") or [])
        canon_origins = explicit or list(dict.fromkeys(
            o for rid in supporters for o in report_origin_map.get(rid, [])
        ))
        supporter_count = len(supporters)
        distinct_origin_count = len(canon_origins)
        echo_risk = bool(supporter_count >= 2 and distinct_origin_count == 1)
        if echo_risk:
            single_origin_echo_claims.append(cid)
        per_claim[cid] = {
            "evidence_origins": canon_origins,
            "distinct_origin_count": distinct_origin_count,
            "supporter_report_count": supporter_count,
            "single_origin_echo_risk": echo_risk,
        }

    return {
        "total_origin_mentions": total_mentions,
        "unique_origin_count": unique_count,
        "source_echo_ratio": source_echo_ratio,
        "duplicate_origins": duplicate_origins,
        "unique_origins": unique_origins,
        "single_origin_echo_claims": sorted(single_origin_echo_claims),
        "per_claim": per_claim,
    }


def _canonical_text(value: str) -> str:
    return _NON_CORE_WS.sub(" ", value.strip().lower()).strip(" .;,:")


def support_body_hash(
    statement: str,
    evidence_kind: str = "analytical",
    scope: str = "",
    assumptions: list[str] | None = None,
) -> str:
    """Canonical fingerprint of a claim's substantive core (strips metadata/IDs)."""
    norm_assumptions = sorted(_canonical_text(item) for item in (assumptions or []) if isinstance(item, str) and item.strip())
    payload = {
        "statement": _canonical_text(statement),
        "evidence_kind": evidence_kind,
        "scope": _canonical_text(scope),
        "assumptions": norm_assumptions,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_text(encoded)


def _is_verifier_role(role: str | None) -> bool:
    lower = (role or "").lower()
    return any(token in lower for token in _VERIFIER_ROLES)


def _task_verifier_mode(task: dict[str, Any] | None) -> str | None:
    if not task:
        return None
    raw = json.loads(task.get("raw_json") or "{}")
    mode = raw.get("verifier_mode")
    if mode in _VERIFIER_MODES:
        return mode
    lower = (task.get("role") or "").lower()
    if "report_checker" in lower:
        return "check_report"
    if "local_verifier" in lower:
        return "local"
    if "final_verifier" in lower:
        return "final"
    return None


def _report_verifier_mode(report: dict[str, Any], tasks_by_id: dict[str, dict[str, Any]] | None = None) -> str | None:
    raw = json.loads(report.get("raw_json") or "{}")
    mode = raw.get("verifier_mode")
    if mode in _VERIFIER_MODES:
        return mode
    task_id = report.get("task_id")
    if tasks_by_id is not None and task_id in tasks_by_id:
        return _task_verifier_mode(tasks_by_id[task_id])
    lower = (report.get("role") or "").lower()
    if "report_checker" in lower:
        return "check_report"
    if "local_verifier" in lower:
        return "local"
    if "final_verifier" in lower:
        return "final"
    return None


def _is_verifier_report(report: dict[str, Any], tasks_by_id: dict[str, dict[str, Any]] | None = None) -> bool:
    return _report_verifier_mode(report, tasks_by_id) is not None


def _is_substantive_research_report(
    report: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]] | None = None,
) -> bool:
    if _is_verifier_report(report, tasks_by_id):
        return False
    raw = json.loads(report.get("raw_json") or "{}")
    return raw.get("status", "finished") in _SUBSTANTIVE_REPORT_STATUSES


def _supersession_quarantine_error(old_kind: str, new_kind: str) -> str | None:
    if new_kind == "meta_speculation" and old_kind != "meta_speculation":
        return "meta_speculation cannot supersede non-meta_speculation claim"
    if new_kind == "format_contract" and old_kind in SUBSTANTIVE_EVIDENCE_KINDS:
        return "format_contract cannot supersede substantive claim"
    if old_kind == "analytical" and new_kind == "empirical":
        return "empirical cannot supersede analytical claim"
    return None


def _reaches_any(adj: dict[str, list[str]], start: str, targets: set[str]) -> bool:
    if not targets:
        return False
    visited: set[str] = set()
    stack = list(adj.get(start) or [])
    while stack:
        node = stack.pop()
        if node in targets:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(adj.get(node) or [])
    return False


def _require_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value.strip()):
        raise ValueError(f"{label} must be a valid identifier (1..128 chars)")
    return value.strip()


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value.strip()


def _check_no_cycles(edges: dict[str, list[str]]) -> None:
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def dfs(node: str) -> None:
        state[node] = 1
        for dep in edges.get(node, []):
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                raise ValueError(f"claim dependency cycle involving {node} -> {dep}")
            if dep_state == 0 and dep in edges:
                dfs(dep)
        state[node] = 2

    for node in edges:
        if state.get(node, 0) == 0:
            dfs(node)


def _load_claims_raw(store, run_id: str, *, conn=None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    prefix = f"{run_id}::"
    for row in store.list_rows("assertions", run_id, conn=conn):
        raw = json.loads(row.get("raw_json") or "{}")
        cid = raw.get("claim_id") or row["assertion_id"]
        evidence_kind = raw.get("evidence_kind") or row.get("assertion_type") or "analytical"
        scope = raw.get("scope", "")
        assumptions = raw.get("assumptions") if isinstance(raw.get("assumptions"), list) else []
        supersedes = list(raw.get("supersedes") or [])
        sup_aid = row.get("supersedes_assertion_id")
        if isinstance(sup_aid, str) and sup_aid:
            sup_cid = sup_aid[len(prefix):] if sup_aid.startswith(prefix) else sup_aid
            if sup_cid not in supersedes:
                supersedes.insert(0, sup_cid)
        out[cid] = {
            "claim_id": cid,
            "statement": row["text"],
            "evidence_kind": evidence_kind,
            "scope": scope,
            "assumptions": assumptions,
            "report_id": row.get("report_id"),
            "supporting_report_ids": list(raw.get("supporting_report_ids") or []),
            "evidence_origins": list(raw.get("evidence_origins") or []),
            "board_task_id": raw.get("board_task_id"),
            "depends_on": list(raw.get("depends_on") or []),
            "supersedes": supersedes,
            "support_body_hash": raw.get("support_body_hash") or support_body_hash(
                row["text"], evidence_kind, scope, assumptions
            ),
            "created_at": row["created_at"],
        }
    return out


def register_claims(store, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    items = payload.get("claims")
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ValueError("register_claims requires 1 to 100 claim objects")
    with store.connect(immediate=True) as conn:
        run = require_active_run(store, run_id, conn=conn)
        existing = _load_claims_raw(store, run_id, conn=conn)
        board_ids = {row["id"] for row in task_board(store, run_id, conn=conn)}
        report_ids = {row["report_id"] for row in store.list_rows("reports", run_id, conn=conn)}
        batch_ids: set[str] = set()
        staged: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("each claim must be an object")
            forbidden = FORBIDDEN_CALLER_TRUST_FIELDS & item.keys()
            if forbidden:
                raise ValueError(f"claim trust fields are service-derived and cannot be supplied: {', '.join(sorted(forbidden))}")
            cid = _require_id(item.get("claim_id"), "claim_id")
            if cid in batch_ids:
                raise ValueError(f"duplicate claim_id in batch: {cid}")
            batch_ids.add(cid)
            statement = _require_text(item.get("statement"), "statement")
            evidence_kind = item.get("evidence_kind", "analytical")
            if evidence_kind not in EVIDENCE_KINDS:
                raise ValueError(f"evidence_kind must be one of {', '.join(sorted(EVIDENCE_KINDS))}")
            scope = item.get("scope", "")
            if not isinstance(scope, str):
                raise ValueError("scope must be text")
            assumptions = item.get("assumptions", [])
            if not isinstance(assumptions, list) or any(not isinstance(a, str) or not a.strip() for a in assumptions):
                raise ValueError("assumptions must be a list of nonempty strings")
            report_id = item.get("report_id")
            if report_id is not None and (not isinstance(report_id, str) or report_id not in report_ids):
                raise ValueError(f"report_id does not belong to this run: {report_id}")
            supporting_raw = item.get("supporting_report_ids", [])
            if not isinstance(supporting_raw, list) or any(not isinstance(r, str) or r not in report_ids for r in supporting_raw):
                raise ValueError("supporting_report_ids must list valid report_ids in this run")
            supporting_report_ids = list(dict.fromkeys(supporting_raw))
            origins_raw = item.get("evidence_origins", [])
            if not isinstance(origins_raw, list) or any(not isinstance(o, str) or not o.strip() for o in origins_raw):
                raise ValueError("evidence_origins must be a list of nonempty strings")
            evidence_origins = unique_canonical_origins(origins_raw)
            board_task_id = item.get("board_task_id")
            if board_task_id is not None and (not isinstance(board_task_id, str) or board_task_id not in board_ids):
                raise ValueError(f"board_task_id does not belong to this run: {board_task_id}")
            deps_raw = item.get("depends_on", [])
            if not isinstance(deps_raw, list) or any(not isinstance(d, str) or not d.strip() for d in deps_raw):
                raise ValueError("depends_on must be a list of claim_id strings")
            deps = list(dict.fromkeys(d.strip() for d in deps_raw))
            if cid in deps:
                raise ValueError(f"claim cannot depend on itself: {cid}")
            sup_raw = item.get("supersedes", [])
            if isinstance(sup_raw, str):
                sup_raw = [sup_raw]
            if not isinstance(sup_raw, list) or any(not isinstance(s, str) or not s.strip() for s in sup_raw):
                raise ValueError("supersedes must be a claim_id string or list of claim_id strings")
            supersedes = list(dict.fromkeys(s.strip() for s in sup_raw))
            if cid in supersedes:
                raise ValueError(f"claim cannot supersede itself: {cid}")
            body_hash = support_body_hash(statement, evidence_kind, scope, assumptions)
            record = {
                "claim_id": cid,
                "statement": statement,
                "evidence_kind": evidence_kind,
                "scope": scope.strip(),
                "assumptions": [a.strip() for a in assumptions],
                "report_id": report_id,
                "supporting_report_ids": supporting_report_ids,
                "evidence_origins": evidence_origins,
                "board_task_id": board_task_id,
                "depends_on": deps,
                "supersedes": supersedes,
                "support_body_hash": body_hash,
            }
            if cid in existing:
                prior = existing[cid]
                if prior["support_body_hash"] != body_hash or prior["depends_on"] != deps or prior.get("supersedes", []) != supersedes:
                    raise ValueError(f"changed mathematical core or dependencies require a new claim_id: {cid}")
                continue
            staged.append(record)

        all_ids = set(existing) | {item["claim_id"] for item in staged}
        all_kinds = {cid: row["evidence_kind"] for cid, row in existing.items()}
        for item in staged:
            all_kinds[item["claim_id"]] = item["evidence_kind"]
        adj: dict[str, list[str]] = {cid: list(row["depends_on"]) for cid, row in existing.items()}
        sup_adj: dict[str, list[str]] = {cid: list(row.get("supersedes") or []) for cid, row in existing.items()}
        for item in staged:
            unknown = [dep for dep in item["depends_on"] if dep not in all_ids]
            if unknown:
                raise ValueError(f"claim {item['claim_id']} references unknown depends_on: {', '.join(unknown)}")
            unknown_sup = [sup for sup in item["supersedes"] if sup not in all_ids]
            if unknown_sup:
                raise ValueError(f"claim {item['claim_id']} references unknown supersedes: {', '.join(unknown_sup)}")
            for sup in item["supersedes"]:
                if q_err := _supersession_quarantine_error(all_kinds[sup], item["evidence_kind"]):
                    raise ValueError(f"claim {item['claim_id']} cannot supersede {sup}: {q_err}")
            adj[item["claim_id"]] = list(item["depends_on"])
            sup_adj[item["claim_id"]] = list(item["supersedes"])
        _check_no_cycles(adj)
        _check_no_cycles(sup_adj)
        for item in staged:
            if item["supersedes"] and _reaches_any(adj, item["claim_id"], set(item["supersedes"])):
                raise ValueError(f"claim {item['claim_id']} cannot depend on a claim it supersedes")

        for item in staged:
            store.create_assertion(
                run_id=run_id,
                report_id=item["report_id"],
                profile=run["profile"],
                assertion_type=item["evidence_kind"],
                text=item["statement"],
                raw={
                    "claim_id": item["claim_id"],
                    "evidence_kind": item["evidence_kind"],
                    "scope": item["scope"],
                    "assumptions": item["assumptions"],
                    "supporting_report_ids": item["supporting_report_ids"],
                    "evidence_origins": item["evidence_origins"],
                    "board_task_id": item["board_task_id"],
                    "depends_on": item["depends_on"],
                    "supersedes": item["supersedes"],
                    "support_body_hash": item["support_body_hash"],
                },
                assertion_id=f"{run_id}::{item['claim_id']}",
                supersedes_assertion_id=(f"{run_id}::{item['supersedes'][0]}" if item["supersedes"] else None),
                conn=conn,
            )
            for dep in item["depends_on"]:
                store.create_edge(
                    run_id=run_id,
                    src_type="assertion",
                    src_id=f"{run_id}::{item['claim_id']}",
                    dst_type="assertion",
                    dst_id=f"{run_id}::{dep}",
                    edge_type="depends_on",
                    raw={"relation": "depends_on", "src_claim_id": item["claim_id"], "dst_claim_id": dep},
                    conn=conn,
                )
            for sup in item["supersedes"]:
                store.create_edge(
                    run_id=run_id,
                    src_type="assertion",
                    src_id=f"{run_id}::{item['claim_id']}",
                    dst_type="assertion",
                    dst_id=f"{run_id}::{sup}",
                    edge_type="supersedes",
                    raw={"relation": "supersedes", "src_claim_id": item["claim_id"], "dst_claim_id": sup},
                    conn=conn,
                )
        trust = evaluate_claim_trust(store, run_id, conn=conn)
    return {"run_id": run_id, "op": "register_claims", "registered": [item["claim_id"] for item in staged], **trust}


def retire_claims(store, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    raw_ids = payload.get("claim_ids")
    if raw_ids is None and payload.get("claim_id") is not None:
        raw_ids = [payload["claim_id"]]
    if not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= 100:
        raise ValueError("retire_claims requires 1 to 100 claim_ids")
    claim_ids = list(dict.fromkeys(_require_id(cid, "claim_id") for cid in raw_ids))
    reason = _require_text(payload.get("reason"), "reason")
    superseded_by = payload.get("superseded_by")
    if superseded_by is not None:
        superseded_by = _require_id(superseded_by, "superseded_by")
        if superseded_by in claim_ids:
            raise ValueError("superseded_by cannot be one of the retired claim_ids")

    with store.connect(immediate=True) as conn:
        run = require_active_run(store, run_id, conn=conn)
        claims = _load_claims_raw(store, run_id, conn=conn)
        missing = [cid for cid in claim_ids if cid not in claims]
        if missing:
            raise ValueError(f"unknown claim_id for run: {', '.join(missing)}")
        if superseded_by is not None and superseded_by not in claims:
            raise ValueError(f"unknown superseded_by claim_id for run: {superseded_by}")

        prior_trust = evaluate_claim_trust(store, run_id, conn=conn)
        open_challenged = {c["claim_id"] for c in prior_trust["open_challenges"]}
        blocked_open = [cid for cid in claim_ids if cid in open_challenged]
        if blocked_open:
            raise ValueError(f"cannot retire claim with open challenge; resolve challenge first: {', '.join(blocked_open)}")

        verdicts = store.list_rows("verification_verdicts", run_id, conn=conn)
        already_retired = {
            row["target_id"]: row
            for row in verdicts
            if row["target_type"] == "claim_retirement"
        }
        by_id = {c["claim_id"]: c for c in prior_trust["claims"]}
        if superseded_by is not None:
            rep_claim = by_id[superseded_by]
            if not rep_claim.get("active", True) or rep_claim.get("retired"):
                raise ValueError(f"superseded_by claim '{superseded_by}' is retired or inactive and cannot supersede")
            if rep_claim["current_trust"] in {"revoked", "suspended", "stale_dependency"}:
                raise ValueError(f"superseded_by claim '{superseded_by}' is {rep_claim['current_trust']} and cannot supersede")
            dep_adj = {cid: list(row["depends_on"]) for cid, row in claims.items()}
            if _reaches_any(dep_adj, superseded_by, set(claim_ids)):
                raise ValueError(f"superseded_by claim '{superseded_by}' depends on a claim being retired")
            sup_graph: dict[str, list[str]] = {}
            for new_cid, row in claims.items():
                for old_cid in row.get("supersedes") or []:
                    sup_graph.setdefault(old_cid, []).append(new_cid)
            for old_cid, ret_row in already_retired.items():
                ret_sup = json.loads(ret_row.get("raw_json") or "{}").get("superseded_by")
                if isinstance(ret_sup, str) and ret_sup:
                    sup_graph.setdefault(old_cid, []).append(ret_sup)
            if _reaches_any(sup_graph, superseded_by, set(claim_ids)):
                raise ValueError(f"superseded_by claim '{superseded_by}' creates a supersession cycle")
            rep_kind = claims[superseded_by]["evidence_kind"]
            for cid in claim_ids:
                if q_err := _supersession_quarantine_error(claims[cid]["evidence_kind"], rep_kind):
                    raise ValueError(f"claim {superseded_by} cannot supersede {cid}: {q_err}")

        to_insert: list[str] = []
        for cid in claim_ids:
            existing_ret = already_retired.get(cid)
            if by_id[cid].get("retired") and existing_ret is not None:
                raw_ret = json.loads(existing_ret.get("raw_json") or "{}")
                if existing_ret["rationale"] != reason or raw_ret.get("superseded_by") != superseded_by:
                    raise ValueError(f"claim already retired with different parameters: {cid}")
                continue
            to_insert.append(cid)

        for cid in to_insert:
            store.create_verdict(
                run_id=run_id,
                profile=run["profile"],
                target_type="claim_retirement",
                target_id=cid,
                reviewer_role="coordinator",
                reviewer_task_id=None,
                verifier_mode="claim_retirement",
                independent_from_task_id=None,
                verdict="retired",
                rationale=reason,
                raw={"claim_id": cid, "superseded_by": superseded_by},
                conn=conn,
            )
            store.queue_event_jsonl(
                conn,
                run_id,
                {"event_type": "claim_retired", "run_id": run_id, "claim_id": cid, "superseded_by": superseded_by, "reason": reason},
            )
        trust = evaluate_claim_trust(store, run_id, conn=conn)
    return {
        "run_id": run_id,
        "op": "retire_claims",
        "retired": claim_ids,
        **({"superseded_by": superseded_by} if superseded_by else {}),
        **({"idempotent": True} if not to_insert else {}),
        **trust,
    }


def _find_challenge_row(verdicts: list[dict[str, Any]], target_type: str, challenge_id: str) -> dict[str, Any] | None:
    return next(
        (row for row in verdicts
         if row["target_type"] == target_type
         and json.loads(row.get("raw_json") or "{}").get("challenge_id") == challenge_id),
        None,
    )


def challenge_claim(store, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    claim_id = _require_id(payload.get("claim_id"), "claim_id")
    reason = _require_text(payload.get("reason"), "reason")
    challenge_id = _require_id(payload.get("challenge_id") or new_id("challenge"), "challenge_id")
    evidence_report_id = payload.get("evidence_report_id")
    with store.connect(immediate=True) as conn:
        run = require_active_run(store, run_id, conn=conn)
        claims = _load_claims_raw(store, run_id, conn=conn)
        if claim_id not in claims:
            raise ValueError(f"unknown claim_id for run: {claim_id}")
        if evidence_report_id is not None:
            report = store.get_report(evidence_report_id, conn=conn)
            if not report or report["run_id"] != run_id:
                raise ValueError("evidence_report_id does not belong to this run")
        existing = _find_challenge_row(store.list_rows("verification_verdicts", run_id, conn=conn), "challenge", challenge_id)
        if existing:
            prior_raw = json.loads(existing.get("raw_json") or "{}")
            if existing["target_id"] != claim_id or existing["rationale"] != reason:
                raise ValueError("challenge_id already belongs to a different challenge")
            trust = evaluate_claim_trust(store, run_id, conn=conn)
            return {"run_id": run_id, "op": "challenge_claim", "challenge_id": challenge_id, "idempotent": True,
                    "support_body_hash": prior_raw.get("support_body_hash"), **trust}

        claim = claims[claim_id]
        store.create_verdict(
            run_id=run_id,
            profile=run["profile"],
            target_type="challenge",
            target_id=claim_id,
            reviewer_role=str(payload.get("challenger") or "challenger"),
            reviewer_task_id=None,
            verifier_mode="challenge",
            independent_from_task_id=None,
            verdict="suspended",
            rationale=reason,
            raw={
                "challenge_id": challenge_id,
                "support_body_hash": claim["support_body_hash"],
                "evidence_report_id": evidence_report_id,
                "status": "pending",
            },
            conn=conn,
        )
        trust = evaluate_claim_trust(store, run_id, conn=conn)
    return {"run_id": run_id, "op": "challenge_claim", "challenge_id": challenge_id,
            "claim_id": claim_id, "support_body_hash": claim["support_body_hash"], **trust}


def resolve_challenge(store, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    challenge_id = _require_id(payload.get("challenge_id"), "challenge_id")
    outcome = payload.get("outcome")
    if outcome not in CHALLENGE_OUTCOMES:
        raise ValueError(f"challenge outcome must be one of {', '.join(sorted(CHALLENGE_OUTCOMES))}")
    rationale = _require_text(payload.get("rationale"), "rationale")
    reviewer_task_id = payload.get("reviewer_task_id")
    with store.connect(immediate=True) as conn:
        run = require_active_run(store, run_id, conn=conn)
        if reviewer_task_id is not None:
            task = store.get_task(reviewer_task_id, conn=conn)
            if not task or task["run_id"] != run_id:
                raise ValueError("reviewer_task_id does not belong to this run")

        verdicts = store.list_rows("verification_verdicts", run_id, conn=conn)
        challenge_row = _find_challenge_row(verdicts, "challenge", challenge_id)
        if challenge_row is None:
            raise ValueError(f"unknown challenge_id: {challenge_id}")
        prior_res = _find_challenge_row(verdicts, "challenge_resolution", challenge_id)
        if prior_res is not None:
            if prior_res["verdict"] != outcome or prior_res["rationale"] != rationale:
                raise ValueError("challenge already resolved with a different outcome")
            trust = evaluate_claim_trust(store, run_id, conn=conn)
            return {"run_id": run_id, "op": "resolve_challenge", "challenge_id": challenge_id,
                    "outcome": outcome, "idempotent": True, **trust}

        challenge_raw = json.loads(challenge_row.get("raw_json") or "{}")
        store.create_verdict(
            run_id=run_id,
            profile=run["profile"],
            target_type="challenge_resolution",
            target_id=challenge_row["target_id"],
            reviewer_role="challenge_reviewer",
            reviewer_task_id=reviewer_task_id,
            verifier_mode="challenge_resolution",
            independent_from_task_id=None,
            verdict=outcome,
            rationale=rationale,
            raw={
                "challenge_id": challenge_id,
                "scope": "record" if outcome == "sustain" else None,
                "support_body_hash": challenge_raw.get("support_body_hash"),
            },
            conn=conn,
        )
        trust = evaluate_claim_trust(store, run_id, conn=conn)
    return {"run_id": run_id, "op": "resolve_challenge", "challenge_id": challenge_id,
            "claim_id": challenge_row["target_id"], "outcome": outcome, **trust}


def record_verdict(store, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    verifier_mode = payload.get("verifier_mode", "final")
    if verifier_mode not in {"final", "local", "check_report"}:
        raise ValueError("verifier_mode must be final, local, or check_report")
    verdict = payload.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(sorted(VERDICTS))}")
    repair_kind = payload.get("repair_kind")
    if repair_kind not in REPAIR_KINDS:
        raise ValueError(f"repair_kind must be one of {', '.join(sorted(REPAIR_KINDS))}")
    rationale = _require_text(payload.get("rationale", payload.get("summary", "")), "rationale")
    verdict_id = _require_id(payload.get("verdict_id"), "verdict_id") if payload.get("verdict_id") is not None else None

    with store.connect(immediate=True) as conn:
        run = require_active_run(store, run_id, conn=conn)
        verdicts = store.list_rows("verification_verdicts", run_id, conn=conn)
        if verdict_id is not None:
            existing_verdict = next((row for row in verdicts if row["verdict_id"] == verdict_id), None)
            if existing_verdict is not None:
                existing_raw = json.loads(existing_verdict.get("raw_json") or "{}")
                if (
                    existing_verdict["verifier_mode"] != verifier_mode
                    or existing_verdict["verdict"] != verdict
                    or existing_raw.get("repair_kind") != repair_kind
                    or existing_verdict["rationale"] != rationale
                    or (
                        verifier_mode == "check_report"
                        and (
                            existing_raw.get("confirmation_of") != payload.get("confirmation_of")
                            or existing_raw.get("confirmation_status") != payload.get("confirmation_status")
                        )
                    )
                ):
                    raise ValueError("verdict_id already belongs to a different verdict")
                trust = evaluate_claim_trust(store, run_id, conn=conn)
                return {
                    "run_id": run_id, "op": "record_verdict", "verdict_id": verdict_id,
                    "verifier_mode": verifier_mode, "verdict": verdict, "repair_kind": repair_kind,
                    "idempotent": True, **trust,
                }

        verifier_task_id = payload.get("verifier_task_id")
        reviewer_role = verifier_mode + "_verifier"
        draft_sha256 = payload.get("draft_sha256")
        task_raw: dict[str, Any] = {}
        if verifier_task_id is not None:
            task = store.get_task(verifier_task_id, conn=conn)
            if not task or task["run_id"] != run_id:
                raise ValueError("verifier_task_id does not belong to this run")
            task_mode = _task_verifier_mode(task)
            if task_mode is None:
                raise ValueError("verifier_task_id must refer to a verifier assignment")
            if verifier_mode == "check_report" and isinstance(payload.get("confirmation_of"), str):
                prior_for_task = next((row for row in verdicts if row["verdict_id"] == payload["confirmation_of"]), None)
                if prior_for_task is not None and prior_for_task.get("reviewer_task_id") == verifier_task_id:
                    raise ValueError("Stage-2 check_report must use a distinct independent verifier_task_id")
            if task_mode != verifier_mode:
                raise ValueError(f"verifier_task_id mode '{task_mode}' does not match verifier_mode '{verifier_mode}'")
            reviewer_role = task["role"]
            task_raw = json.loads(task.get("raw_json") or "{}")
            frozen_hash = (task_raw.get("frozen_inputs") or {}).get("draft_sha256")
            if frozen_hash and draft_sha256 and draft_sha256 != frozen_hash:
                raise ValueError("draft_sha256 does not match the verifier task's frozen draft")
            if frozen_hash and not draft_sha256:
                draft_sha256 = frozen_hash

        claims = _load_claims_raw(store, run_id, conn=conn)
        findings_raw = payload.get("findings", [])
        if not isinstance(findings_raw, list):
            raise ValueError("findings must be a list")
        findings: list[dict[str, Any]] = []
        revoked_claim_ids: set[str] = set()
        for index, item in enumerate(findings_raw):
            if not isinstance(item, dict):
                raise ValueError("each finding must be an object")
            scope = item.get("scope")
            if scope not in FINDING_SCOPES:
                raise ValueError(f"finding scope must be one of {', '.join(sorted(FINDING_SCOPES))}")
            severity = item.get("severity", "error")
            if severity not in FINDING_SEVERITIES:
                raise ValueError(f"finding severity must be one of {', '.join(sorted(FINDING_SEVERITIES))}")
            reason = _require_text(item.get("reason"), f"findings[{index}].reason")
            target_claim_id = item.get("target_claim_id")
            body_hash = None
            if target_claim_id is not None:
                target_claim_id = _require_id(target_claim_id, f"findings[{index}].target_claim_id")
                if target_claim_id not in claims:
                    raise ValueError(f"finding references unknown claim_id: {target_claim_id}")
                body_hash = claims[target_claim_id]["support_body_hash"]
            if scope == "record" and severity in {"error", "gap"}:
                if not target_claim_id:
                    raise ValueError("scope=record blocking findings require target_claim_id")
                revoked_claim_ids.add(target_claim_id)
            findings.append({
                "id": str(item.get("id") or f"f{index + 1}"),
                "scope": scope,
                "severity": severity,
                "target_claim_id": target_claim_id,
                "support_body_hash": body_hash,
                "reason": reason,
            })

        blocking_findings = [f for f in findings if f["severity"] in {"error", "gap"}]
        if verdict == "pass" and (repair_kind != "none" or blocking_findings):
            raise ValueError("verdict=pass requires repair_kind=none and no error/gap findings")
        if verdict == "revise" and repair_kind not in {"presentation", "research"}:
            raise ValueError("verdict=revise requires repair_kind=presentation or research")
        if verdict == "inconclusive" and repair_kind not in {"none", "research"}:
            raise ValueError("verdict=inconclusive requires repair_kind=none or research")
        if verifier_mode == "final" and verdict == "pass":
            prior_trust = evaluate_claim_trust(store, run_id, conn=conn)
            if prior_trust["needs_research_repair"]:
                raise ValueError(
                    "cannot record final verdict=pass while prior repair_kind=research remains unresolved; "
                    "collect a new worker report or overturn via check_report"
                )

        confirmed_ids = payload.get("confirmed_claim_ids", [])
        if not isinstance(confirmed_ids, list) or any(not isinstance(c, str) or c not in claims for c in confirmed_ids):
            raise ValueError("confirmed_claim_ids must list registered claim_ids in this run")
        confirmed_ids = list(dict.fromkeys(confirmed_ids))
        if set(confirmed_ids) & revoked_claim_ids:
            raise ValueError("a claim cannot be simultaneously confirmed and record-revoked in one verdict")

        confirmation_of = payload.get("confirmation_of")
        confirmation_status = payload.get("confirmation_status")
        if verifier_mode == "check_report":
            if not isinstance(confirmation_of, str) or not confirmation_of.strip():
                raise ValueError("check_report verdict requires confirmation_of naming a Stage-1 verdict_id")
            prior = next((row for row in verdicts if row["verdict_id"] == confirmation_of), None)
            if prior is None or prior["verifier_mode"] != "final":
                raise ValueError("confirmation_of must reference a Stage-1 final verdict in this run")
            if verifier_task_id and prior.get("reviewer_task_id") and verifier_task_id == prior["reviewer_task_id"]:
                raise ValueError("Stage-2 check_report must use a distinct independent verifier_task_id")
            existing_check = next(
                (
                    row for row in verdicts
                    if row.get("verifier_mode") == "check_report"
                    and json.loads(row.get("raw_json") or "{}").get("confirmation_of") == confirmation_of
                ),
                None,
            )
            if existing_check is not None:
                raise ValueError(
                    f"Stage-1 verdict '{confirmation_of}' already has a check_report verdict "
                    f"('{existing_check['verdict_id']}'); run a new Stage-1 verification instead of overwriting"
                )
            if confirmation_status not in {"confirmed", "needs_correction"}:
                raise ValueError("check_report requires confirmation_status=confirmed or needs_correction")
            prior_raw = json.loads(prior.get("raw_json") or "{}")
            prior_verdict = prior["verdict"]
            prior_repair_kind = prior_raw.get("repair_kind")
            if confirmation_status == "confirmed":
                if verdict != prior_verdict or repair_kind != prior_repair_kind:
                    raise ValueError(
                        f"confirmation_status=confirmed must match Stage-1 verdict/repair_kind "
                        f"({prior_verdict}/{prior_repair_kind}); use confirmation_status=needs_correction to override"
                    )
                if prior_verdict == "pass" and blocking_findings:
                    raise ValueError("confirmation_status=confirmed for a passing Stage-1 verdict cannot carry blocking findings")
            prior_draft_sha = prior_raw.get("draft_sha256")
            if draft_sha256 and prior_draft_sha and draft_sha256 != prior_draft_sha:
                raise ValueError("check_report draft_sha256 does not match Stage-1 verdict's draft_sha256")
            frozen_first_tid = (task_raw.get("frozen_inputs") or {}).get("first_verifier_task_id")
            if frozen_first_tid and frozen_first_tid != prior.get("reviewer_task_id"):
                raise ValueError("check_report task was prepared for a different Stage-1 verifier task")
            if not draft_sha256:
                draft_sha256 = prior_draft_sha

        target_report_ids = payload.get("target_report_ids", [])
        if not isinstance(target_report_ids, list):
            raise ValueError("target_report_ids must be a list")
        reports = store.list_rows("reports", run_id, conn=conn)
        all_reports = {row["report_id"] for row in reports}
        if any(not isinstance(rid, str) or rid not in all_reports for rid in target_report_ids):
            raise ValueError("target_report_ids must belong to this run")

        tasks_by_id = {row["task_id"]: row for row in store.list_rows("agent_tasks", run_id, conn=conn)}
        verdict_row = store.create_verdict(
            run_id=run_id,
            profile=run["profile"],
            target_type="final_draft" if verifier_mode in {"final", "check_report"} else "local_conflict",
            target_id=confirmation_of or draft_sha256 or (target_report_ids[0] if target_report_ids else run_id),
            reviewer_role=reviewer_role,
            reviewer_task_id=verifier_task_id,
            verifier_mode=verifier_mode,
            independent_from_task_id=None,
            verdict=verdict,
            rationale=rationale,
            required_actions=[f["reason"] for f in blocking_findings],
            verdict_id=verdict_id,
            raw={
                "repair_kind": repair_kind,
                "draft_sha256": draft_sha256,
                "target_report_ids": target_report_ids,
                "confirmed_claim_ids": confirmed_ids,
                "findings": findings,
                "confirmation_of": confirmation_of,
                "confirmation_status": confirmation_status,
                "evidence_outcome": payload.get("evidence_outcome"),
                "report_count_at_verdict": len([
                    row for row in reports
                    if _is_substantive_research_report(row, tasks_by_id)
                ]),
            },
            conn=conn,
        )
        trust = evaluate_claim_trust(store, run_id, conn=conn)
    return {"run_id": run_id, "op": "record_verdict", "verdict_id": verdict_row["verdict_id"],
            "verifier_mode": verifier_mode, "verdict": verdict, "repair_kind": repair_kind, **trust}


def evaluate_claim_trust(store, run_id: str, *, conn=None) -> dict[str, Any]:
    """Derive current_trust, cascading dependencies, anti-laundering, and repair routing."""
    claims = _load_claims_raw(store, run_id, conn=conn)
    verdicts = store.list_rows("verification_verdicts", run_id, conn=conn)
    reports = store.list_rows("reports", run_id, conn=conn)
    tasks_by_id = {row["task_id"]: row for row in store.list_rows("agent_tasks", run_id, conn=conn)}

    challenges: dict[str, dict[str, Any]] = {}
    resolutions: dict[str, dict[str, Any]] = {}
    retirements: dict[str, dict[str, Any]] = {}
    final_verdicts: list[dict[str, Any]] = []
    confirmations: dict[str, dict[str, Any]] = {}
    parsed_verdicts: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in verdicts:
        raw = json.loads(row.get("raw_json") or "{}")
        parsed_verdicts.append((row, raw))
        cid = raw.get("challenge_id")
        if row["target_type"] == "challenge" and cid:
            challenges[cid] = {
                "challenge_id": cid,
                "claim_id": row["target_id"],
                "reason": row["rationale"],
                "support_body_hash": raw.get("support_body_hash"),
            }
        elif row["target_type"] == "challenge_resolution" and cid:
            resolutions[cid] = {
                "challenge_id": cid,
                "claim_id": row["target_id"],
                "outcome": row["verdict"],
                "rationale": row["rationale"],
                "support_body_hash": raw.get("support_body_hash"),
            }
        elif row["target_type"] == "claim_retirement":
            retirements[row["target_id"]] = {
                "claim_id": row["target_id"],
                "reason": row["rationale"],
                "superseded_by": raw.get("superseded_by"),
            }
        mode = row.get("verifier_mode")
        if mode == "final":
            final_verdicts.append({
                "verdict_id": row["verdict_id"],
                "verdict": row["verdict"],
                "repair_kind": raw.get("repair_kind"),
                "draft_sha256": raw.get("draft_sha256"),
                "findings": raw.get("findings") or [],
                "report_count_at_verdict": raw.get("report_count_at_verdict", 0),
                "created_at": row["created_at"],
            })
        elif mode == "check_report" and raw.get("confirmation_of"):
            confirmations.setdefault(raw["confirmation_of"], {
                "verdict_id": row["verdict_id"],
                "verdict": row["verdict"],
                "confirmation_status": raw.get("confirmation_status"),
                "repair_kind": raw.get("repair_kind"),
                "draft_sha256": raw.get("draft_sha256"),
                "report_count_at_verdict": raw.get("report_count_at_verdict"),
            })

    open_challenges = [c for cid, c in challenges.items() if cid not in resolutions]
    revoked_claim_ids: set[str] = set()
    revoked_hashes: dict[str, str] = {}
    suspended_claim_ids: set[str] = set()
    suspended_hashes: dict[str, str] = {}
    confirmed_by: dict[str, list[str]] = {}
    application_issues: dict[str, list[dict[str, Any]]] = {}

    for c in open_challenges:
        suspended_claim_ids.add(c["claim_id"])
        if c.get("support_body_hash"):
            suspended_hashes.setdefault(c["support_body_hash"], c["claim_id"])
    for res in resolutions.values():
        if res["outcome"] == "sustain":
            revoked_claim_ids.add(res["claim_id"])
            if res.get("support_body_hash"):
                revoked_hashes.setdefault(res["support_body_hash"], res["claim_id"])

    overturned_final_ids = {
        fv_id for fv_id, conf in confirmations.items()
        if conf.get("confirmation_status") == "needs_correction"
    }
    active_conf_ids = {conf["verdict_id"] for conf in confirmations.values()}
    for row, raw in parsed_verdicts:
        mode = row.get("verifier_mode")
        if mode not in {"final", "local", "check_report"}:
            continue
        if mode == "check_report" and raw.get("confirmation_of") and row["verdict_id"] not in active_conf_ids:
            continue
        if mode == "final" and row["verdict_id"] in overturned_final_ids:
            conf = confirmations[row["verdict_id"]]
            if conf.get("verdict") == "pass":
                for cid in raw.get("confirmed_claim_ids") or []:
                    confirmed_by.setdefault(cid, []).append(row["verdict_id"])
            continue
        for cid in raw.get("confirmed_claim_ids") or []:
            confirmed_by.setdefault(cid, []).append(row["verdict_id"])
        for finding in raw.get("findings") or []:
            scope = finding.get("scope")
            target_id = finding.get("target_claim_id")
            if scope == "record" and finding.get("severity") in {"error", "gap"} and target_id:
                revoked_claim_ids.add(target_id)
                body_hash = finding.get("support_body_hash") or (
                    claims[target_id]["support_body_hash"] if target_id in claims else None
                )
                if body_hash:
                    revoked_hashes.setdefault(body_hash, target_id)
            elif scope == "application" and target_id:
                application_issues.setdefault(target_id, []).append(finding)

    echo = compute_echo_metrics(store, run_id, claims=claims, reports=reports, tasks_by_id=tasks_by_id, conn=conn)
    base_trust: dict[str, str] = {}
    derived: dict[str, dict[str, Any]] = {}
    for cid, claim in claims.items():
        bhash = claim["support_body_hash"]
        laundered_from = None
        if cid in revoked_claim_ids:
            trust = "revoked"
        elif bhash in revoked_hashes:
            trust = "revoked"
            laundered_from = revoked_hashes[bhash]
        elif cid in suspended_claim_ids:
            trust = "suspended"
        elif bhash in suspended_hashes:
            trust = "suspended"
            laundered_from = suspended_hashes[bhash]
        elif confirmed_by.get(cid):
            trust = "empirical_confirmed" if claim["evidence_kind"] == "empirical" else "supported"
        else:
            trust = "unverified"
        base_trust[cid] = trust
        derived[cid] = {
            **claim,
            **echo["per_claim"][cid],
            "current_trust": trust,
            "blocked_by": [],
            "laundered_from": laundered_from,
            "confirmed_verdict_ids": confirmed_by.get(cid, []),
            "application_issues": application_issues.get(cid, []),
            "superseded_by": [],
            "retired": False,
            "active": True,
        }

    bare_retired: set[str] = {
        cid for cid, ret_info in retirements.items()
        if cid in derived and not ret_info.get("superseded_by")
    }
    supersedes_rev: dict[str, list[str]] = {}
    for new_cid, new_entry in derived.items():
        for old_cid in new_entry.get("supersedes") or []:
            if (
                old_cid in derived
                and _supersession_quarantine_error(derived[old_cid]["evidence_kind"], new_entry["evidence_kind"]) is None
            ):
                supersedes_rev.setdefault(old_cid, []).append(new_cid)

    effective_retired: set[str] = {
        cid
        for cid, ret_info in retirements.items()
        if cid in derived
        and (
            not ret_info.get("superseded_by")
            or (
                ret_info["superseded_by"] in derived
                and _supersession_quarantine_error(
                    derived[cid]["evidence_kind"], derived[ret_info["superseded_by"]]["evidence_kind"]
                )
                is None
            )
        )
    }
    blocked_trust = {"revoked", "suspended", "stale_dependency"}

    def _reaches_target(
        start_cid: str,
        first_hop: str,
        retired_set: set[str],
        targets: set[str],
    ) -> bool:
        if start_cid not in derived or first_hop not in derived:
            return False
        start_kind = derived[start_cid]["evidence_kind"]
        if _supersession_quarantine_error(start_kind, derived[first_hop]["evidence_kind"]) is not None:
            return False
        visited = {start_cid}
        stack = [first_hop]
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            node_kind = derived[node]["evidence_kind"]
            if node in targets and _supersession_quarantine_error(start_kind, node_kind) is None:
                return True
            if node in retired_set:
                nxt = retirements[node].get("superseded_by")
                if (
                    nxt
                    and nxt in derived
                    and nxt not in visited
                    and _supersession_quarantine_error(node_kind, derived[nxt]["evidence_kind"]) is None
                ):
                    stack.append(nxt)
            for nxt in supersedes_rev.get(node, ()):
                if nxt not in visited:
                    stack.append(nxt)
        return False

    def _active_termini(retired_set: set[str]) -> set[str]:
        candidates = {
            cid for cid in derived
            if cid not in retired_set and derived[cid]["current_trust"] not in blocked_trust
        }
        active_set = {
            cid for cid in candidates
            if not any(_reaches_target(cid, nxt, retired_set, candidates - {cid}) for nxt in supersedes_rev.get(cid, ()))
        }
        while True:
            added = {
                cid for cid in candidates - active_set
                if not any(_reaches_target(cid, nxt, retired_set, active_set) for nxt in supersedes_rev.get(cid, ()))
            }
            if not added:
                return active_set
            active_set |= added

    while True:
        superseded_set: set[str] = set()
        seen_superseded: set[frozenset[str]] = set()
        while True:
            for cid, entry in derived.items():
                entry["current_trust"] = base_trust[cid]
                entry["blocked_by"] = []
            changed = True
            while changed:
                changed = False
                for cid, entry in derived.items():
                    if entry["current_trust"] in {"revoked", "suspended"}:
                        continue
                    blockers: list[str] = []
                    for dep_id in entry["depends_on"]:
                        dep = derived.get(dep_id)
                        if dep is None:
                            blockers.append(f"missing:{dep_id}")
                        elif dep["current_trust"] in blocked_trust:
                            blockers.append(f"{dep['current_trust']}:{dep_id}")
                        elif dep_id in effective_retired:
                            blockers.append(f"retired:{dep_id}")
                        elif dep_id in superseded_set:
                            blockers.append(f"superseded:{dep_id}")
                        elif dep["evidence_kind"] == "meta_speculation" and entry["evidence_kind"] != "meta_speculation":
                            blockers.append(f"meta_speculation_cannot_certify:{dep_id}")
                        elif dep["evidence_kind"] == "format_contract" and entry["evidence_kind"] in SUBSTANTIVE_EVIDENCE_KINDS:
                            blockers.append(f"format_contract_cannot_certify_substantive:{dep_id}")
                        elif entry["evidence_kind"] == "analytical" and dep["evidence_kind"] == "empirical":
                            blockers.append(f"empirical_cannot_certify_analytical:{dep_id}")
                    if blockers and (entry["current_trust"] != "stale_dependency" or entry["blocked_by"] != blockers):
                        entry["current_trust"] = "stale_dependency"
                        entry["blocked_by"] = blockers
                        changed = True
            active_termini = _active_termini(effective_retired)
            next_superseded = {
                old_cid
                for old_cid, nexts in supersedes_rev.items()
                if old_cid not in active_termini
                and old_cid not in effective_retired
                and any(_reaches_target(old_cid, nxt, effective_retired, active_termini) for nxt in nexts)
            }
            if next_superseded == superseded_set:
                break
            seen_superseded.add(frozenset(superseded_set))
            if frozenset(next_superseded) in seen_superseded:
                break
            superseded_set = next_superseded
        next_effective: set[str] = set()
        deferred_drops: set[str] = set()
        for cid in effective_retired:
            sup_by = retirements[cid].get("superseded_by")
            if not sup_by or _reaches_target(cid, sup_by, effective_retired, active_termini):
                next_effective.add(cid)
            elif sup_by in effective_retired and sup_by not in bare_retired:
                deferred_drops.add(cid)
        if next_effective | deferred_drops != effective_retired:
            next_effective |= deferred_drops
        elif deferred_drops:
            frontier = {
                cid for cid in deferred_drops
                if retirements[cid].get("superseded_by") not in deferred_drops
            }
            if frontier:
                next_effective |= deferred_drops - frontier
        if next_effective == effective_retired:
            break
        effective_retired = next_effective

    final_active = active_termini
    superseded_by_map: dict[str, list[str]] = {}
    for new_cid, new_entry in derived.items():
        for old_cid in new_entry.get("supersedes") or []:
            if old_cid in final_active:
                continue
            if _reaches_target(old_cid, new_cid, effective_retired, final_active):
                superseded_by_map.setdefault(old_cid, []).append(new_cid)
    for cid in effective_retired:
        sup_by = retirements[cid].get("superseded_by")
        if sup_by and sup_by in derived:
            superseded_by_map.setdefault(cid, []).append(sup_by)
    for cid, entry in derived.items():
        sup_list = list(dict.fromkeys(superseded_by_map.get(cid, [])))
        is_retired = cid in effective_retired
        entry["superseded_by"] = sup_list
        entry["retired"] = is_retired
        entry["active"] = not (bool(sup_list) or is_retired)

    stale_board_task_ids = sorted({
        entry["board_task_id"]
        for entry in derived.values()
        if entry["active"] and entry.get("board_task_id") and entry["current_trust"] in {"revoked", "suspended", "stale_dependency"}
    })

    latest_final = final_verdicts[-1] if final_verdicts else None
    latest_confirmation = confirmations.get(latest_final["verdict_id"]) if latest_final else None
    research_reports = [row for row in reports if _is_substantive_research_report(row, tasks_by_id)]
    needs_research_repair = False
    for fv in final_verdicts:
        conf = confirmations.get(fv["verdict_id"])
        conf_overturn = bool(conf and conf.get("confirmation_status") == "needs_correction")
        effective_repair = conf.get("repair_kind") if conf_overturn else fv.get("repair_kind")
        baseline_count = (
            conf.get("report_count_at_verdict")
            if conf_overturn and conf.get("report_count_at_verdict") is not None
            else fv.get("report_count_at_verdict", 0)
        )
        if effective_repair == "research" and len(research_reports) <= baseline_count:
            needs_research_repair = True
            break

    echo_public = {k: v for k, v in echo.items() if k != "per_claim"}
    claim_states = [
        entry["current_trust"] if entry["active"] else ("superseded" if entry["superseded_by"] else "retired")
        for entry in derived.values()
    ]
    return {
        "claims": list(derived.values()),
        "claim_counts": {state: sum(s == state for s in claim_states) for state in sorted(set(claim_states))},
        "open_challenges": open_challenges,
        "stale_board_task_ids": stale_board_task_ids,
        "latest_final_verdict": latest_final,
        "latest_confirmation": latest_confirmation,
        "needs_research_repair": needs_research_repair,
        "echo_metrics": echo_public,
    }


def _resolve_confined_receipt_file(root: Path, path_str: Any) -> tuple[Path, str]:
    if not isinstance(path_str, str) or not path_str.strip() or "\x00" in path_str or "\\" in path_str:
        raise ValueError("file_hash path must be a valid path")
    raw = Path(path_str)
    if ".." in raw.parts:
        raise ValueError("file_hash path cannot contain parent traversal")
    root_resolved = root.resolve()
    candidate = raw if raw.is_absolute() else (root_resolved / raw)
    rel_candidate: Path | None = None
    for base in (root, root_resolved):
        if candidate.is_relative_to(base):
            rel_candidate = candidate.relative_to(base)
            break
    if rel_candidate is None:
        raise ValueError("file_hash path must stay within project directory")
    cur = root_resolved
    for part in rel_candidate.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("file_hash path cannot traverse symlinks")
    try:
        target = cur.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"file_hash file not found: {path_str}") from exc
    if not target.is_relative_to(root_resolved) or not target.is_file():
        raise ValueError("file_hash path must refer to a regular file within project directory")
    return target, target.relative_to(root_resolved).as_posix()


def _stream_sha256(path: Path, *, max_bytes: int = _MAX_RECEIPT_FILE_BYTES) -> str:
    if path.stat().st_size > max_bytes:
        raise ValueError(f"file_hash exceeds size cap ({max_bytes} bytes)")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"file_hash exceeds size cap ({max_bytes} bytes)")
            digest.update(chunk)
    return digest.hexdigest()


def validate_embedded_receipts(
    store,
    run_id: str,
    receipts: Any,
    *,
    project: str | Path | None = None,
    conn=None,
) -> list[dict[str, Any]]:
    """Reject bare 'passed' strings; require structured command/hash/verdict bindings."""
    if receipts is None:
        return []
    if not isinstance(receipts, list):
        raise ValueError("embedded_receipts must be a list of receipt objects")
    valid_verdicts = {row["verdict_id"] for row in store.list_rows("verification_verdicts", run_id, conn=conn)}
    confinement_root = (
        Path(project).expanduser().resolve()
        if project is not None
        else (store.home.resolve() if getattr(store, "home", None) is not None else store.state_dir.resolve())
    )
    kvasir_initialized = project is not None and (confinement_root / "Kvasir-agent" / "research.yaml").is_file()
    evidence_service = None
    validated: list[dict[str, Any]] = []
    for index, item in enumerate(receipts):
        if not isinstance(item, dict):
            raise ValueError(f"embedded_receipts[{index}] must be an object")
        kind = item.get("kind")
        if kind == "verdict":
            vid = item.get("verdict_id")
            if not isinstance(vid, str) or vid not in valid_verdicts:
                raise ValueError(f"embedded_receipts[{index}] references unknown verdict_id")
            validated.append({"kind": "verdict", "verdict_id": vid, "verified": True})
        elif kind == "managed_run":
            rid = item.get("run_id")
            ev_status = item.get("evidence_status")
            exit_code = item.get("exit_code")
            ev_clean = ev_status.strip() if isinstance(ev_status, str) else ""
            if (
                not isinstance(rid, str)
                or not rid.strip()
                or ev_clean not in {"recorded", "verified"}
                or item.get("status") != "completed"
                or isinstance(exit_code, bool)
                or not isinstance(exit_code, int)
                or exit_code != 0
            ):
                raise ValueError(f"embedded_receipts[{index}] lacks completed managed_run execution evidence")
            raw_stdout = item.get("stdout_sha256")
            stdout_sha: str | None = None
            if raw_stdout is not None:
                if not isinstance(raw_stdout, str) or not _HEX_64_RE.fullmatch(raw_stdout):
                    raise ValueError(f"embedded_receipts[{index}] managed_run stdout_sha256 must be 64-char hex")
                stdout_sha = raw_stdout.lower()
            raw_artifact = item.get("artifact_sha256")
            artifact_sha: str | None = None
            if raw_artifact is not None:
                if not isinstance(raw_artifact, str) or not _HEX_64_RE.fullmatch(raw_artifact):
                    raise ValueError(f"embedded_receipts[{index}] managed_run artifact_sha256 must be 64-char hex")
                artifact_sha = raw_artifact.lower()
            metric = item.get("metric")
            if metric is not None:
                if isinstance(metric, bool) or not isinstance(metric, (int, float)) or not math.isfinite(metric):
                    raise ValueError(f"embedded_receipts[{index}] managed_run metric must be a finite number")
            if stdout_sha is None and artifact_sha is None and metric is None:
                raise ValueError(f"embedded_receipts[{index}] bare status without metric or hash receipt is rejected")
            rid_clean = rid.strip()
            canonical_ev = ev_clean
            canonical_metric = metric
            if kvasir_initialized:
                from kvasir_agent.services.evidence import EvidenceService
                from kvasir_agent.services.research_state import EvidenceError

                if evidence_service is None:
                    evidence_service = EvidenceService(str(confinement_root))
                try:
                    run_record = evidence_service.state.read_run(rid_clean)
                    run_issues = evidence_service._verify_run_receipt(run_record)
                except (EvidenceError, OSError, ValueError) as exc:
                    raise ValueError(
                        f"embedded_receipts[{index}] managed_run '{rid_clean}' failed Kvasir verification: {exc}"
                    ) from exc
                if run_issues:
                    raise ValueError(
                        f"embedded_receipts[{index}] managed_run '{rid_clean}' failed Kvasir verification: {', '.join(run_issues)}"
                    )
                rec_ev = run_record.get("evidence_status")
                if not isinstance(rec_ev, str) or rec_ev not in {"recorded", "verified"} or ev_clean != rec_ev:
                    raise ValueError(
                        f"embedded_receipts[{index}] managed_run '{rid_clean}' evidence_status does not match Kvasir record"
                    )
                canonical_ev = rec_ev
                rec_exec = run_record.get("execution_receipt")
                rec_stdout = rec_exec.get("stdout_sha256") if isinstance(rec_exec, dict) else None
                if stdout_sha is not None and (not isinstance(rec_stdout, str) or rec_stdout.lower() != stdout_sha):
                    raise ValueError(
                        f"embedded_receipts[{index}] managed_run '{rid_clean}' stdout_sha256 does not match Kvasir record"
                    )
                if artifact_sha is not None:
                    rec_artifacts = run_record.get("artifacts")
                    rec_art_shas = {
                        art["sha256"].lower()
                        for art in (rec_artifacts if isinstance(rec_artifacts, list) else [])
                        if isinstance(art, dict)
                        and isinstance(art.get("sha256"), str)
                        and _HEX_64_RE.fullmatch(art["sha256"])
                    }
                    if artifact_sha not in rec_art_shas:
                        raise ValueError(
                            f"embedded_receipts[{index}] managed_run '{rid_clean}' artifact_sha256 does not match Kvasir record"
                        )
                if metric is not None:
                    rec_metric = run_record.get("metric")
                    if (
                        isinstance(rec_metric, bool)
                        or not isinstance(rec_metric, (int, float))
                        or not math.isfinite(rec_metric)
                        or metric != rec_metric
                    ):
                        raise ValueError(
                            f"embedded_receipts[{index}] managed_run '{rid_clean}' metric does not match Kvasir record"
                        )
                    canonical_metric = rec_metric
            canonical_entry: dict[str, Any] = {
                "kind": "managed_run",
                "run_id": rid_clean,
                "status": "completed",
                "evidence_status": canonical_ev,
                "exit_code": 0,
                "verified": True,
            }
            if stdout_sha is not None:
                canonical_entry["stdout_sha256"] = stdout_sha
            if artifact_sha is not None:
                canonical_entry["artifact_sha256"] = artifact_sha
            if canonical_metric is not None:
                canonical_entry["metric"] = canonical_metric
            validated.append(canonical_entry)
        elif kind == "file_hash":
            path_str, expected_sha = item.get("path"), item.get("sha256")
            if not isinstance(path_str, str) or not isinstance(expected_sha, str) or not _HEX_64_RE.fullmatch(expected_sha):
                raise ValueError(f"embedded_receipts[{index}] file_hash requires path and 64-char hex sha256")
            try:
                target, rel_posix = _resolve_confined_receipt_file(confinement_root, path_str)
                actual = _stream_sha256(target)
            except (OSError, ValueError) as exc:
                raise ValueError(f"embedded_receipts[{index}] {exc}") from exc
            if actual != expected_sha.lower():
                raise ValueError(f"embedded_receipts[{index}] sha256 mismatch for {rel_posix}")
            validated.append({"kind": "file_hash", "path": rel_posix, "sha256": actual, "verified": True})
        else:
            raise ValueError(f"embedded_receipts[{index}] kind must be verdict, managed_run, or file_hash")
    return validated


def build_claim_map(
    store,
    run_id: str,
    draft: str,
    *,
    caller_claim_map: list[dict[str, Any]] | None = None,
    editorial_gaps: list[str] | None = None,
    embedded_receipts: list[dict[str, Any]] | None = None,
    trust: dict[str, Any] | None = None,
    deliverable_path: str | None = None,
    allow_untrusted: bool = False,
    project: str | Path | None = None,
    conn=None,
) -> dict[str, Any]:
    trust = trust if trust is not None else evaluate_claim_trust(store, run_id, conn=conn)
    draft_sha = sha256_text(draft)
    by_id = {c["claim_id"]: c for c in trust["claims"]}
    reports = {r["report_id"]: r for r in store.list_rows("reports", run_id, conn=conn)}
    receipts = validate_embedded_receipts(store, run_id, embedded_receipts, project=project, conn=conn)

    latest_final = trust["latest_final_verdict"]
    latest_conf = trust["latest_confirmation"]
    conf_overturn = bool(latest_conf and latest_conf.get("confirmation_status") == "needs_correction")
    effective_verdict = latest_conf.get("verdict") if conf_overturn else (latest_final.get("verdict") if latest_final else None)
    effective_repair = latest_conf.get("repair_kind") if conf_overturn else (latest_final.get("repair_kind") if latest_final else None)
    governing_verdict_id = (
        (latest_conf.get("verdict_id") if conf_overturn else (latest_final.get("verdict_id") if latest_final else None))
        if effective_verdict in {"pass", "inconclusive"} and effective_repair == "none"
        else None
    )

    def _registered_entry(claim: dict[str, Any], location: str) -> dict[str, Any]:
        vid = (
            claim["confirmed_verdict_ids"][0]
            if claim["confirmed_verdict_ids"]
            else (governing_verdict_id if claim["current_trust"] not in {"revoked", "suspended", "stale_dependency"} else None)
        )
        return {
            "claim_id": claim["claim_id"],
            "location": location,
            "statement": claim["statement"],
            "evidence_kind": claim["evidence_kind"],
            "current_trust": claim["current_trust"],
            "blocked_by": claim["blocked_by"],
            "report_id": claim["report_id"],
            "evidence_origins": claim.get("evidence_origins", []),
            "distinct_origin_count": claim.get("distinct_origin_count", 0),
            "supporter_report_count": claim.get("supporter_report_count", 0),
            "single_origin_echo_risk": claim.get("single_origin_echo_risk", False),
            "confirmed_verdict_ids": claim["confirmed_verdict_ids"],
            **({"verdict_id": vid} if vid else {}),
            "support_body_hash": claim["support_body_hash"],
        }

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if caller_claim_map is not None:
        if not isinstance(caller_claim_map, list):
            raise ValueError("claim_map must be a list of claim binding objects")
        for idx, row in enumerate(caller_claim_map):
            if not isinstance(row, dict):
                raise ValueError(f"claim_map[{idx}] must be an object")
            cid = _require_id(row.get("claim_id"), f"claim_map[{idx}].claim_id")
            location = _require_text(row.get("location"), f"claim_map[{idx}].location")
            if cid in by_id:
                claim = by_id[cid]
                if not allow_untrusted and (
                    not claim.get("active", True) or claim["current_trust"] in {"revoked", "suspended", "stale_dependency"}
                ):
                    raise ValueError(f"claim_map[{idx}] cannot cite inactive or untrusted claim '{cid}' ({claim['current_trust']})")
                entries.append(_registered_entry(claim, location))
            else:
                rid = row.get("report_id")
                if not isinstance(rid, str) or rid not in reports:
                    raise ValueError(f"claim_map[{idx}] claim_id '{cid}' must be registered or bind a valid report_id")
                entries.append({
                    "claim_id": cid,
                    "location": location,
                    "statement": str(row.get("statement") or ""),
                    "evidence_kind": str(row.get("evidence_kind") or "retrieved"),
                    "current_trust": "unregistered_report_bound",
                    "blocked_by": [],
                    "report_id": rid,
                    "confirmed_verdict_ids": [],
                    **({"verdict_id": governing_verdict_id} if governing_verdict_id else {}),
                    "support_body_hash": None,
                })
            seen_ids.add(cid)

    for cid, claim in by_id.items():
        if cid not in seen_ids and claim.get("active", True):
            entries.append(_registered_entry(claim, "unmapped_in_draft"))

    gaps = list(editorial_gaps or [])
    if any(not isinstance(g, str) or not g.strip() for g in gaps):
        raise ValueError("editorial_gaps must be a list of nonempty strings")
    for entry in entries:
        if entry["current_trust"] in {"revoked", "suspended", "stale_dependency"}:
            gaps.append(f"claim:{entry['claim_id']}:trust={entry['current_trust']}")
    if trust["needs_research_repair"]:
        gaps.append("unresolved_research_repair_required")

    return {
        "schema_version": 1,
        "run_id": run_id,
        **({"partial": True} if allow_untrusted else {}),
        "draft_sha256": draft_sha,
        **({"deliverable_path": deliverable_path, "deliverable_sha256": draft_sha} if deliverable_path else {}),
        "claims": entries,
        "verification": {
            "latest_final_verdict": trust["latest_final_verdict"],
            "latest_confirmation": trust["latest_confirmation"],
            "open_challenges": trust["open_challenges"],
            "needs_research_repair": trust["needs_research_repair"],
        },
        "echo_metrics": trust.get("echo_metrics", {}),
        "embedded_receipts": receipts,
        "editorial_gaps": list(dict.fromkeys(gaps)),
    }


_UPDATE_HANDLERS = {
    "register_claims": register_claims,
    "retire_claims": retire_claims,
    "record_verdict": record_verdict,
    "challenge_claim": challenge_claim,
    "resolve_challenge": resolve_challenge,
}
UPDATE_OPS = frozenset(_UPDATE_HANDLERS)


def dispatch_update(store, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    op = payload.get("op")
    handler = _UPDATE_HANDLERS.get(op) if isinstance(op, str) else None
    if handler is None:
        raise ValueError(f"update op must be one of {', '.join(sorted(UPDATE_OPS))}")
    return handler(store, run_id, payload)
