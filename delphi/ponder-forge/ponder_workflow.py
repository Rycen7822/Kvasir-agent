"""Stdlib-only AGY run_workflow Controller-in-Loop supervisor for Delphi Ponder-Forge.

Loaded by `ponder_workflow.wf` inside Antigravity's isolated `run_workflow`
runtime (and directly importable as standard Python for deterministic tests).
Uses ONLY Python standard library modules, loads `delphi/_workflow_base.py` via
`importlib.util.spec_from_file_location`, and invokes `delphi/cli.py
--state-dir <project>/.kvasir/delphi call --json-file ...` via async subprocess.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    if (cached := sys.modules.get(key)) is not None:
        return cached
    here = Path(__file__).resolve()
    candidates = [here.parents[1] / "_workflow_base.py"] if len(here.parents) >= 2 else []
    if env_root := os.environ.get("KVASIR_SOURCE_ROOT", "").strip():
        candidates.append(Path(env_root).expanduser().resolve() / "delphi" / "_workflow_base.py")
    path = next((p for p in candidates if p.is_file()), candidates[0])
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load _workflow_base.py from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    return mod


_base = _load_workflow_base()
_S, _B, _N, _SL = _base.SCHEMA_STR, _base.SCHEMA_BOOL, _base.SCHEMA_NUM, _base.SCHEMA_STR_LIST
_obj, _enum, _arr = _base.schema_obj, _base.schema_enum, _base.schema_array

DEFAULT_MAX_WAVES: dict[str, int] = {"high": 3, "max": 5}
DEFAULT_MAX_VERIFY_ROUNDS = 2
DEFAULT_MODEL_TIERS: dict[str, str] = {
    "coordinator": "inherit",
    "worker": "inherit",
    "local_verifier": "inherit",
    "final_verifier": "inherit",
    "report_checker": "inherit",
}

_ACTIONS_REQUIRING_REQUEST_ID = frozenset({"open", "prepare", "verify", "update"})
_RESOLUTIONS = ("open", "in_progress", "resolved", "cancelled")
_SUBSTANTIVE_EVIDENCE_KINDS = frozenset({"analytical", "verified_code", "empirical", "retrieved"})
_EVIDENCE_KINDS = ("analytical", "verified_code", "empirical", "retrieved", "format_contract", "meta_speculation")
_REPORT_OUTCOMES = ("supported", "refuted", "inconclusive", "not_tested")
_FINDING_SCOPES = ("record", "application", "draft")
_FINDING_SEVERITIES = ("error", "gap", "uncertain", "note")
_VERDICTS = ("pass", "revise", "inconclusive")
_REPAIR_KINDS = ("none", "presentation", "research")
_CONFIRMATION_STATUSES = ("confirmed", "needs_correction")
_BLOCKED_TRUST_STATES = frozenset({"revoked", "suspended", "stale_dependency"})
_FORBIDDEN_CLAIM_TRUST_FIELDS = frozenset({
    "current_trust", "satisfaction", "derived_status", "blocked_by",
    "laundered_from", "distinct_origin_count", "supporter_report_count", "single_origin_echo_risk",
    "superseded_by", "retired", "active",
})
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_HEX_64_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_MAX_RECEIPT_FILE_BYTES = 50 * 1024 * 1024
_NON_CORE_WS = re.compile(r"\s+")
_ATTACH_RE = re.compile(r'<attach\s+agent=[\"\']([^\"\']+)[\"\']\s*/>')
_CLAIM_REGISTER_CHUNK = 100

_VERDICT_STRICTNESS = {"pass": 0, "inconclusive": 1, "revise": 2}
_REPAIR_STRICTNESS = {"none": 0, "presentation": 1, "research": 2}
_GOAL_LINE_RE = re.compile(r"^Original question:\s*(.+)$", re.MULTILINE)
_PROFILE_LINE_RE = re.compile(r"^Profile:\s*(.+)$", re.MULTILINE)
_CONSTRAINTS_LINE_RE = re.compile(r"^Constraints:\s*(.+)$", re.MULTILINE)

_NEW_BOARD_TASK_SCHEMA = _obj({"description": _S, "owners": _SL, "resolution": _enum(_RESOLUTIONS), "notes": _S}, ("description",))
_BOARD_TASK_SCHEMA = _obj({"id": _S, "description": _S, "owners": _SL, "replace_owners": _B, "resolution": _enum(_RESOLUTIONS), "notes": _S})
PLANNER_SCHEMA = _obj({"tasks": _arr(_NEW_BOARD_TASK_SCHEMA, minItems=1, maxItems=15), "rationale": _S}, ("tasks",))
COORDINATOR_ACTION_SCHEMA = _obj(
    {
        "action": _enum(("dispatch_wave", "local_verify", "draft_and_verify", "partial_finish")),
        "rationale": _S,
        "board_updates": _arr(_BOARD_TASK_SCHEMA),
        "tasks": _arr(_obj({"agent": _S, "system_prompt": _S, "prompt": _S, "task_ids": _SL}, ("agent", "prompt"))),
        "conflict": _S,
        "report_ids": _SL,
        "task_ids": _SL,
        "reason": _S,
        "summary": _S,
    },
    ("action",),
)
_EXTRACTED_CLAIM_SCHEMA = _obj(
    {"claim_id": _S, "statement": _S, "evidence_kind": _enum(_EVIDENCE_KINDS), "scope": _S, "assumptions": _SL, "supporting_report_ids": _SL, "evidence_origins": _SL, "board_task_id": _S, "depends_on": _SL, "supersedes": _SL},
    ("claim_id", "statement"),
)
WORKER_RESULT_SCHEMA = _obj(
    {"summary": _S, "body": _S, "title": _S, "confidence": _N, "evidence_kind": _enum(_EVIDENCE_KINDS), "outcome": _enum(_REPORT_OUTCOMES), "evidence_origins": _SL, "claims_extracted": _arr(_EXTRACTED_CLAIM_SCHEMA)},
    ("summary",),
)
SYNTHESIZER_SCHEMA = _obj(
    {
        "summary": _S,
        "draft_markdown": _S,
        "claim_map": _arr(_obj({"claim_id": _S, "location": _S, "report_id": _S, "statement": _S, "evidence_kind": _S}, ("claim_id", "location"))),
        "editorial_gaps": _SL,
        "embedded_receipts": _arr({"type": "object"}),
    },
    ("summary",),
)
_FINDING_SCHEMA = _obj({"scope": _enum(_FINDING_SCOPES), "severity": _enum(_FINDING_SEVERITIES), "target_claim_id": _S, "reason": _S}, ("scope", "severity", "reason"))
_VERIFIER_COMMON_PROPS = {"verdict": _enum(_VERDICTS), "repair_kind": _enum(_REPAIR_KINDS), "rationale": _S, "findings": _arr(_FINDING_SCHEMA), "confirmed_claim_ids": _SL, "body": _S}
VERIFIER_RESULT_SCHEMA = _obj(_VERIFIER_COMMON_PROPS, ("verdict", "repair_kind", "rationale"))
CHECK_REPORT_RESULT_SCHEMA = _obj({"confirmation_status": _enum(_CONFIRMATION_STATUSES), **_VERIFIER_COMMON_PROPS}, ("confirmation_status", "verdict", "repair_kind", "rationale"))


class PonderCliBridge(_base.DelphiCallBridge):
    """Async subprocess bridge invoking Delphi Ponder-Forge CLI actions."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("workflow", "ponder_forge")
        kwargs.setdefault("request_id_actions", _ACTIONS_REQUIRING_REQUEST_ID)
        super().__init__(**kwargs)

    async def plan(self, tasks: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.call("plan", payload={"tasks": tasks})

    async def prepare(self, tasks: list[dict[str, Any]], *, request_id: str | None = None) -> dict[str, Any]:
        return await self.call("prepare", payload={"tasks": tasks}, request_id=request_id)

    async def record(self, task_id: str, status: str, *, host_agent_id: str | None = None) -> dict[str, Any]:
        extra = {"host_agent_id": host_agent_id} if status == "started" and host_agent_id else {}
        return await self.call("record", task_id=task_id, status=status, **extra)

    async def collect_receipts(self, receipt_paths: list[str]) -> dict[str, Any]:
        return await self.call("collect", receipt_paths=receipt_paths)

    async def collect_single(self, task_id: str, file_path: str | Path, *, metadata: dict[str, Any] | None = None, status: str = "finished") -> dict[str, Any]:
        return await self.call("collect", task_id=task_id, file_path=str(file_path), status=status, payload=metadata or None)

    async def verify(self, payload: dict[str, Any], *, request_id: str | None = None) -> dict[str, Any]:
        return await self.call("verify", payload=payload, request_id=request_id)

    async def update(self, payload: dict[str, Any], *, request_id: str | None = None) -> dict[str, Any]:
        return await self.call("update", payload=payload, request_id=request_id)

    async def finish(
        self,
        file_path: str | Path,
        *,
        status: str = "completed",
        reason: str = "",
        claim_map: list[dict[str, Any]] | None = None,
        editorial_gaps: list[str] | None = None,
        embedded_receipts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload = {
            **({"reason": reason.strip() or "partial_completion"} if status == "partial" else {}),
            **({"claim_map": claim_map} if claim_map else {}),
            **({"editorial_gaps": editorial_gaps} if editorial_gaps else {}),
            **({"embedded_receipts": embedded_receipts} if embedded_receipts else {}),
        }
        return await self.call("finish", file_path=str(file_path), status=status, payload=payload or None)


def _positive_int(value: Any, default: int, label: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _resolve_model_tiers(args: dict[str, Any]) -> dict[str, str]:
    tiers = {role: _base.resolve_model_tier(args, role, defaults=DEFAULT_MODEL_TIERS) for role in DEFAULT_MODEL_TIERS}
    if isinstance(raw := args.get("model_tiers"), dict):
        for role_key, tier_val in raw.items():
            if isinstance(role_key, str) and isinstance(tier_val, str) and tier_val.strip():
                if norm := _base.normalize_role_key(role_key):
                    tiers[norm] = tier_val.strip()
    tiers.setdefault("planner", tiers["coordinator"])
    tiers.setdefault("synthesizer", tiers["coordinator"])
    return tiers


def _resolve_config(args: dict[str, Any], initial_status: dict[str, Any], state_dir: Path, run_id: str) -> dict[str, Any]:
    raw_effort = str(args.get("effort") or initial_status.get("effort") or "max").strip().lower()
    effort = raw_effort if raw_effort in {"high", "max"} else "max"
    raw_stage2 = args.get("enable_stage2_check_report")
    if raw_stage2 is not None and not isinstance(raw_stage2, bool):
        raise ValueError("enable_stage2_check_report must be a boolean")
    history_path = initial_status.get("history_index_path")
    run_dir = Path(str(history_path)).expanduser().resolve().parent if isinstance(history_path, str) and history_path.strip() else (state_dir / "ponder_forge" / "runs" / run_id).resolve()
    draft_path = Path(str(args["draft_path"])).expanduser().resolve() if args.get("draft_path") else (run_dir / "draft.md").resolve()
    return {
        "effort": effort,
        "max_waves": _positive_int(args.get("max_waves"), DEFAULT_MAX_WAVES[effort], "max_waves"),
        "max_verify_rounds": _positive_int(args.get("max_verify_rounds"), DEFAULT_MAX_VERIFY_ROUNDS, "max_verify_rounds"),
        "enable_stage2_check_report": (effort == "max") if raw_stage2 is None else raw_stage2,
        "model_tiers": _resolve_model_tiers(args),
        "run_dir": run_dir,
        "draft_path": draft_path,
    }


def _extract_run_context(run_dir: Path, args: dict[str, Any]) -> dict[str, str]:
    controller_path = run_dir / "controller.md"
    goal, profile, constraints = str(args.get("goal") or "").strip(), "", ""
    if controller_path.is_file():
        text = controller_path.read_text(encoding="utf-8", errors="replace")
        if not goal and (m := _GOAL_LINE_RE.search(text)):
            goal = m.group(1).strip()
        if m := _PROFILE_LINE_RE.search(text):
            profile = m.group(1).strip()
        if m := _CONSTRAINTS_LINE_RE.search(text):
            constraints = m.group(1).strip()
    return {"goal": goal or "(inspect controller.md for original question)", "profile": profile, "constraints": constraints, "controller_path": str(controller_path) if controller_path.is_file() else ""}


def _load_full_reports(status: dict[str, Any]) -> list[dict[str, Any]]:
    raw_reports = _base.load_index_json(status.get("history_index_path")).get("reports")
    return [r for r in raw_reports if isinstance(r, dict)] if isinstance(raw_reports, list) else list(status.get("reports") or [])


def _load_full_board_and_claims(status: dict[str, Any], run_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    index = _base.load_index_json(status.get("history_index_path"))
    raw_board = index.get("task_board")
    task_board = raw_board if isinstance(raw_board, list) else list(status.get("task_board") or [])
    raw_claims = index.get("claims")
    if isinstance(raw_claims, list):
        return task_board, [item for item in raw_claims if isinstance(item, dict)]
    claims: list[dict[str, Any]] = []
    if (claims_path := run_dir / "claims.json").is_file():
        try:
            if isinstance(loaded := json.loads(claims_path.read_text(encoding="utf-8")), list):
                claims = [item for item in loaded if isinstance(item, dict)]
        except (OSError, ValueError):
            pass
    return task_board, claims


def _canonical_text(value: str) -> str:
    return _NON_CORE_WS.sub(" ", value.strip().lower()).strip(" .;,:")


def _support_body_hash(
    statement: str,
    evidence_kind: str = "analytical",
    scope: str = "",
    assumptions: list[str] | None = None,
) -> str:
    norm_assumptions = sorted(_canonical_text(item) for item in (assumptions or []) if isinstance(item, str) and item.strip())
    payload = {
        "statement": _canonical_text(statement),
        "evidence_kind": evidence_kind,
        "scope": _canonical_text(scope),
        "assumptions": norm_assumptions,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _sanitize_claim_id(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    candidate = (cleaned or fallback)[:128]
    return candidate if _SAFE_ID.fullmatch(candidate) else fallback[:128]


def _disambiguate_claim_id(base: str, taken: set[str], *, agent_token: str = "") -> str:
    if agent_token:
        stem = f"{base[:max(1, 127 - len(agent_token))]}_{agent_token}"
        if stem not in taken and _SAFE_ID.fullmatch(stem):
            return stem
    idx = 2
    prefix = f"{base[:max(1, 118 - len(agent_token))]}_{agent_token}" if agent_token else base[:118]
    while True:
        candidate = f"{prefix}_{idx}"[:128]
        if candidate not in taken and _SAFE_ID.fullmatch(candidate):
            return candidate
        idx += 1


def _can_reach(adj: dict[str, list[str]], start: str, target: str) -> bool:
    if start == target:
        return True
    visited: set[str] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        if node in visited:
            continue
        visited.add(node)
        for nxt in adj.get(node, ()):
            if nxt == target:
                return True
            if nxt not in visited:
                stack.append(nxt)
    return False


def _toposort_claims(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {r["claim_id"]: r for r in records}
    ordered: list[dict[str, Any]] = []
    state: dict[str, int] = {}

    def visit(cid: str) -> None:
        if state.get(cid, 0) != 0:
            return
        state[cid] = 1
        rec = by_id[cid]
        for ref in (*(rec.get("depends_on") or ()), *(rec.get("supersedes") or ())):
            if ref in by_id and state.get(ref, 0) == 0:
                visit(ref)
        state[cid] = 2
        ordered.append(rec)

    for rec in records:
        visit(rec["claim_id"])
    return ordered


def _normalize_board_updates(raw_items: Any, *, valid_board_ids: set[str] | None = None) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        if isinstance(raw_id := item.get("id"), str) and (tid := raw_id.strip()):
            if valid_board_ids is None or tid in valid_board_ids:
                entry["id"] = tid
        if isinstance(raw_desc := item.get("description"), str) and (desc := raw_desc.strip()):
            entry["description"] = desc
        if not entry:
            continue
        if owners := _base.clean_str_list(item.get("owners")):
            entry["owners"] = owners
        if isinstance(item.get("replace_owners"), bool):
            entry["replace_owners"] = item["replace_owners"]
        if isinstance(item.get("resolution"), str) and item["resolution"].strip() in _RESOLUTIONS:
            entry["resolution"] = item["resolution"].strip()
        if isinstance(item.get("notes"), str):
            entry["notes"] = item["notes"]
        cleaned.append(entry)
    return cleaned


def _supersession_quarantine_error(old_kind: str, new_kind: str) -> str | None:
    if new_kind == "meta_speculation" and old_kind != "meta_speculation":
        return "meta_speculation cannot supersede non-meta_speculation claim"
    if new_kind == "format_contract" and old_kind in _SUBSTANTIVE_EVIDENCE_KINDS:
        return "format_contract cannot supersede substantive claim"
    if old_kind == "analytical" and new_kind == "empirical":
        return "empirical cannot supersede analytical claim"
    return None


def _normalize_claims(
    raw_claims: Any,
    *,
    default_report_id: str | None,
    default_board_task_id: str | None,
    default_origins: list[str],
    valid_board_ids: set[str],
    valid_report_ids: set[str],
    valid_claim_ids: set[str] | None = None,
    existing_claims: dict[str, dict[str, Any]] | None = None,
    agent_prefix: str = "",
) -> list[dict[str, Any]]:
    if not isinstance(raw_claims, list):
        return []
    existing_map = existing_claims or {}
    known_ids: set[str] = set(existing_map) | (set(valid_claim_ids) if valid_claim_ids is not None else set())
    agent_token = re.sub(r"[^A-Za-z0-9.-]+", "_", agent_prefix.strip()).strip("_")[:24] if agent_prefix else ""

    staged: list[dict[str, Any]] = []
    raw_to_final: dict[str, str] = {}
    taken_in_batch: set[str] = set()
    for idx, item in enumerate(raw_claims):
        if not isinstance(item, dict):
            continue
        raw_cid = str(item.get("claim_id") or "").strip()
        statement = str(item.get("statement") or "").strip()
        if not raw_cid or not statement:
            continue
        sanitized = _sanitize_claim_id(raw_cid, f"C{idx + 1}")
        ek_raw = str(item.get("evidence_kind") or "analytical").strip()
        ek = ek_raw if ek_raw in _EVIDENCE_KINDS else "analytical"
        scope = item["scope"].strip() if isinstance(item.get("scope"), str) and item["scope"].strip() else ""
        assumptions = _base.clean_str_list(item.get("assumptions"), unique=False)
        body_hash = _support_body_hash(statement, ek, scope, assumptions)

        if raw_cid in raw_to_final:
            prev_entry = next((s for s in staged if s["claim_id"] == raw_to_final[raw_cid]), None)
            if prev_entry is not None and prev_entry["body_hash"] == body_hash:
                continue

        prior = existing_map.get(sanitized)
        collides_existing = prior is not None and prior.get("support_body_hash") != body_hash
        if sanitized in taken_in_batch or collides_existing:
            final_cid = _disambiguate_claim_id(sanitized, known_ids | taken_in_batch, agent_token=agent_token)
        else:
            final_cid = sanitized
        taken_in_batch.add(final_cid)
        raw_to_final.setdefault(raw_cid, final_cid)
        raw_to_final.setdefault(sanitized, final_cid)

        sup_raw = item.get("supersedes")
        if isinstance(sup_raw, str):
            sup_raw = [sup_raw]
        staged.append({
            "raw_cid": raw_cid,
            "sanitized": sanitized,
            "claim_id": final_cid,
            "statement": statement,
            "evidence_kind": ek,
            "scope": scope,
            "assumptions": assumptions,
            "body_hash": body_hash,
            "report_id": item.get("report_id") or default_report_id,
            "supporting_report_ids": item.get("supporting_report_ids"),
            "evidence_origins": item.get("evidence_origins"),
            "board_task_id": item.get("board_task_id") or default_board_task_id,
            "raw_depends_on": _base.clean_str_list(item.get("depends_on")),
            "raw_supersedes": _base.clean_str_list(sup_raw),
        })

    if not staged:
        return []

    def _resolve_refs() -> None:
        batch_ids = {s["claim_id"] for s in staged}
        batch_kinds = {s["claim_id"]: s["evidence_kind"] for s in staged}
        allowed_all = (known_ids | batch_ids) if (valid_claim_ids is not None or existing_claims is not None) else None
        for s in staged:
            cid = s["claim_id"]
            deps: list[str] = []
            for raw_dep in s["raw_depends_on"]:
                mapped = raw_to_final.get(raw_dep) or raw_to_final.get(_sanitize_claim_id(raw_dep, raw_dep)) or raw_dep
                if mapped != cid and (allowed_all is None or mapped in allowed_all) and mapped not in deps:
                    deps.append(mapped)
            s["depends_on"] = deps
            sups: list[str] = []
            for raw_sup in s["raw_supersedes"]:
                mapped = (
                    raw_sup
                    if raw_sup in existing_map
                    else (raw_to_final.get(raw_sup) or raw_to_final.get(_sanitize_claim_id(raw_sup, raw_sup)) or raw_sup)
                )
                if mapped != cid and (allowed_all is None or mapped in allowed_all) and mapped not in sups:
                    old_kind = (existing_map.get(mapped) or {}).get("evidence_kind") or batch_kinds.get(mapped)
                    if old_kind and _supersession_quarantine_error(str(old_kind), s["evidence_kind"]) is not None:
                        continue
                    sups.append(mapped)
            s["supersedes"] = sups

    for _ in range(len(staged) + 1):
        _resolve_refs()
        renamed = False
        for s in staged:
            cid = s["claim_id"]
            prior = existing_map.get(cid)
            if prior is None:
                continue
            prior_deps = list(prior.get("depends_on") or [])
            prior_sup = list(prior.get("supersedes") or [])
            if prior.get("support_body_hash") != s["body_hash"] or prior_deps != s["depends_on"] or prior_sup != s["supersedes"]:
                new_cid = _disambiguate_claim_id(s["sanitized"], known_ids | taken_in_batch, agent_token=agent_token)
                taken_in_batch.add(new_cid)
                s["claim_id"] = new_cid
                raw_to_final[s["raw_cid"]] = new_cid
                raw_to_final[s["sanitized"]] = new_cid
                renamed = True
        if not renamed:
            break

    dep_adj: dict[str, list[str]] = {cid: list(c.get("depends_on") or []) for cid, c in existing_map.items()}
    sup_adj: dict[str, list[str]] = {cid: list(c.get("supersedes") or []) for cid, c in existing_map.items()}
    for s in staged:
        cid = s["claim_id"]
        acyclic_deps: list[str] = []
        for dep in s["depends_on"]:
            if dep != cid and not _can_reach(dep_adj, dep, cid):
                acyclic_deps.append(dep)
                dep_adj.setdefault(cid, []).append(dep)
        s["acyclic_deps"] = acyclic_deps
    out: list[dict[str, Any]] = []
    for s in staged:
        cid = s["claim_id"]
        acyclic_deps = s["acyclic_deps"]
        acyclic_sups: list[str] = []
        for sup in s["supersedes"]:
            if sup != cid and not _can_reach(sup_adj, sup, cid) and not _can_reach(dep_adj, cid, sup):
                acyclic_sups.append(sup)
                sup_adj.setdefault(cid, []).append(sup)

        record: dict[str, Any] = {"claim_id": cid, "statement": s["statement"], "evidence_kind": s["evidence_kind"]}
        if s["scope"]:
            record["scope"] = s["scope"]
        if s["assumptions"]:
            record["assumptions"] = s["assumptions"]
        if isinstance(s["report_id"], str) and s["report_id"] in valid_report_ids:
            record["report_id"] = s["report_id"]
        if sup_rids := _base.clean_str_list(s["supporting_report_ids"], allowed=valid_report_ids):
            record["supporting_report_ids"] = sup_rids
        if origins := (_base.clean_str_list(s["evidence_origins"]) if isinstance(s["evidence_origins"], list) else list(dict.fromkeys(default_origins))):
            record["evidence_origins"] = origins
        if isinstance(s["board_task_id"], str) and s["board_task_id"] in valid_board_ids:
            record["board_task_id"] = s["board_task_id"]
        if acyclic_deps:
            record["depends_on"] = acyclic_deps
        if acyclic_sups:
            record["supersedes"] = acyclic_sups
        for forbidden in _FORBIDDEN_CLAIM_TRUST_FIELDS:
            record.pop(forbidden, None)
        out.append(record)
    return _toposort_claims(out)


def _extract_worker_metadata(output: dict[str, Any]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if isinstance(output.get("title"), str) and output["title"].strip():
        meta["title"] = output["title"].strip()[:160]
    conf = output.get("confidence")
    if isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0.0 <= float(conf) <= 1.0:
        meta["confidence"] = float(conf)
    if isinstance(output.get("evidence_kind"), str) and output["evidence_kind"] in _EVIDENCE_KINDS:
        meta["evidence_kind"] = output["evidence_kind"]
    if isinstance(output.get("outcome"), str) and output["outcome"] in _REPORT_OUTCOMES:
        meta["outcome"] = output["outcome"]
    if origins := _base.clean_str_list(output.get("evidence_origins")):
        meta["origins"] = origins
    return meta


def _render_verifier_fallback_markdown(result: dict[str, Any], *, mode: str) -> str:
    if body := str(result.get("body") or "").strip():
        return body
    lines = [f"# Verification Report ({mode})"]
    if mode == "check_report" and result.get("confirmation_status"):
        lines.append(f"- **Confirmation Status**: `{result['confirmation_status']}`")
    for label, key in (("Verdict", "verdict"), ("Repair Kind", "repair_kind")):
        if result.get(key):
            lines.append(f"- **{label}**: `{result[key]}`")
    findings = [f for f in (result.get("findings") or []) if isinstance(f, dict) and str(f.get("reason") or "").strip()]
    if findings:
        lines.append("- **Scope-Tagged Findings**:")
        for f in findings:
            target = f" [{f['target_claim_id']}]" if f.get("target_claim_id") else ""
            lines.append(f"  - [{f.get('scope', 'draft')}] ({f.get('severity', 'note')}){target}: {str(f['reason']).strip()}")
    else:
        lines.append("- **Scope-Tagged Findings**: none")
    if confirmed := [str(c) for c in (result.get("confirmed_claim_ids") or [])]:
        lines.append(f"- **Confirmed Claim IDs**: {', '.join(confirmed)}")
    if rationale := str(result.get("rationale") or "").strip():
        lines.append(f"- **Justification**: {rationale}")
    return "\n".join(lines) + "\n"


def _normalize_finding_list(raw_findings: Any, registered_claim_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_findings, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None, str]] = set()
    for item in raw_findings:
        if not isinstance(item, dict) or not (reason := str(item.get("reason") or "").strip()):
            continue
        scope = s if (s := str(item.get("scope") or "draft").strip().lower()) in _FINDING_SCOPES else "draft"
        severity = sev if (sev := str(item.get("severity") or "error").strip().lower()) in _FINDING_SEVERITIES else "error"
        target_raw = item.get("target_claim_id")
        target = target_raw.strip() if isinstance(target_raw, str) and target_raw.strip() in registered_claim_ids else None
        if scope == "record" and severity in {"error", "gap"} and target is None:
            scope = "draft"
        sig = (scope, severity, target, reason)
        if sig not in seen:
            seen.add(sig)
            cleaned.append({"scope": scope, "severity": severity, "reason": reason, **({"target_claim_id": target} if target is not None else {})})
    return cleaned


def _reconcile_verdict(
    structured: dict[str, Any],
    parsed_suggestion: dict[str, Any] | None,
    *,
    mode: str,
    registered_claim_ids: set[str],
    stage1_verdict: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    raw_v = str(structured.get("verdict") or "").strip().lower()
    p_verdict_init = parsed_suggestion.get("verdict") if isinstance(parsed_suggestion, dict) else None
    verdict = raw_v if raw_v in _VERDICTS else (p_verdict_init if p_verdict_init in _VERDICTS else "revise")
    initial_verdict = verdict
    raw_rk = str(structured.get("repair_kind") or "").strip().lower()
    repair_kind = raw_rk if raw_rk in _REPAIR_KINDS else "none"
    rationale = str(structured.get("rationale") or "").strip() or f"{mode} verifier summary"

    findings = _normalize_finding_list(structured.get("findings"), registered_claim_ids)
    confirmed = _base.clean_str_list(structured.get("confirmed_claim_ids"), allowed=registered_claim_ids)
    conf_status: str | None = (
        cs if (cs := str(structured.get("confirmation_status") or "").strip().lower()) in _CONFIRMATION_STATUSES else "needs_correction"
    ) if mode == "check_report" else None

    if isinstance(parsed_suggestion, dict):
        p_verdict, p_repair = parsed_suggestion.get("verdict"), parsed_suggestion.get("repair_kind")
        if p_verdict in _VERDICTS and _VERDICT_STRICTNESS[p_verdict] > _VERDICT_STRICTNESS[verdict]:
            warnings.append(f"cross_check_upgraded_verdict:{verdict}->{p_verdict}")
            verdict = p_verdict
        if p_repair in _REPAIR_KINDS and _REPAIR_STRICTNESS[p_repair] > _REPAIR_STRICTNESS[repair_kind]:
            warnings.append(f"cross_check_upgraded_repair_kind:{repair_kind}->{p_repair}")
            repair_kind = p_repair
        if mode == "check_report" and parsed_suggestion.get("confirmation_status") == "needs_correction" and conf_status != "needs_correction":
            warnings.append("cross_check_upgraded_confirmation_status:confirmed->needs_correction")
            conf_status = "needs_correction"
        existing_sigs = {(f["scope"], f["severity"], f.get("target_claim_id"), f["reason"]) for f in findings}
        for pf in _normalize_finding_list(parsed_suggestion.get("findings"), registered_claim_ids):
            sig = (pf["scope"], pf["severity"], pf.get("target_claim_id"), pf["reason"])
            if sig not in existing_sigs and pf["severity"] in {"error", "gap"}:
                findings.append(pf)
                existing_sigs.add(sig)
                warnings.append("cross_check_added_blocking_finding")
        if not confirmed:
            confirmed = _base.clean_str_list(parsed_suggestion.get("confirmed_claim_ids"), allowed=registered_claim_ids)

    revoked_ids = {f["target_claim_id"] for f in findings if f["scope"] == "record" and f["severity"] in {"error", "gap"} and f.get("target_claim_id")}
    confirmed = [cid for cid in confirmed if cid not in revoked_ids]
    blocking = [f for f in findings if f["severity"] in {"error", "gap"}]

    if verdict == "pass" and (repair_kind != "none" or blocking):
        warnings.append("fail_closed_pass_with_blocking_findings")
        verdict = "revise"
        if repair_kind not in {"presentation", "research"}:
            repair_kind = "research" if revoked_ids else "presentation"
    if verdict == "revise" and repair_kind not in {"presentation", "research"}:
        repair_kind = "research" if revoked_ids else "presentation"
    if verdict == "inconclusive" and repair_kind not in {"none", "research"}:
        repair_kind = "research" if blocking else "none"
    if mode == "check_report" and conf_status == "confirmed":
        if stage1_verdict is not None:
            s1_v, s1_rk = stage1_verdict.get("verdict"), stage1_verdict.get("repair_kind")
            if s1_v in _VERDICTS and s1_rk in _REPAIR_KINDS:
                s1_vs, s2_vs = _VERDICT_STRICTNESS[s1_v], _VERDICT_STRICTNESS[verdict]
                s1_rs, s2_rs = _REPAIR_STRICTNESS[s1_rk], _REPAIR_STRICTNESS[repair_kind]
                if s2_vs > s1_vs or s2_rs > s1_rs or (s1_v == "pass" and blocking):
                    if s1_vs > s2_vs:
                        verdict = s1_v
                    if s1_rs > s2_rs:
                        repair_kind = s1_rk
                    warnings.append(
                        "fail_closed_confirmed_disagrees_with_stage1"
                        if (s2_vs > s1_vs or s2_rs > s1_rs)
                        else "fail_closed_confirmed_with_blocking_findings"
                    )
                    conf_status = "needs_correction"
                elif s2_vs < s1_vs or s2_rs < s1_rs:
                    warnings.append(f"fail_closed_confirmed_adopted_stage1:{verdict}/{repair_kind}->{s1_v}/{s1_rk}")
                    verdict, repair_kind = s1_v, s1_rk
            elif verdict != s1_v or repair_kind != s1_rk:
                warnings.append("fail_closed_confirmed_disagrees_with_stage1")
                conf_status = "needs_correction"
            elif s1_v == "pass" and blocking:
                warnings.append("fail_closed_confirmed_with_blocking_findings")
                conf_status = "needs_correction"
        elif initial_verdict == "pass" and blocking:
            warnings.append("fail_closed_confirmed_with_blocking_findings")
            conf_status = "needs_correction"

    reconciled: dict[str, Any] = {"verdict": verdict, "repair_kind": repair_kind, "rationale": rationale, "findings": findings, "confirmed_claim_ids": confirmed}
    if mode == "check_report":
        reconciled["confirmation_status"] = conf_status
    return reconciled, warnings


def _evaluate_gate_routing(
    status: dict[str, Any],
    task_board: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    *,
    stage1_verdict: dict[str, Any],
    stage2_verdict: dict[str, Any] | None,
) -> dict[str, Any]:
    pending_tasks = [t for t in task_board if t.get("resolution") not in {"resolved", "cancelled"}]
    cs = status.get("claims_summary") or {}
    claim_counts = cs.get("claim_counts") or {}
    open_challenges_count = int(cs.get("open_challenges_count") or 0)
    needs_research_repair = bool(cs.get("needs_research_repair"))
    active_claims = [c for c in claims if c.get("active", True)]
    blocked_claims = (
        [c["claim_id"] for c in active_claims if c.get("current_trust") in _BLOCKED_TRUST_STATES]
        if claims
        else [s for s in sorted(_BLOCKED_TRUST_STATES) if claim_counts.get(s, 0) > 0]
    )

    latest_final = stage1_verdict.get("latest_final_verdict") or cs.get("latest_final_verdict") or {"verdict": stage1_verdict.get("verdict"), "repair_kind": stage1_verdict.get("repair_kind")}
    latest_conf = stage2_verdict.get("latest_confirmation") or {k: stage2_verdict.get(k) for k in ("confirmation_status", "verdict", "repair_kind")} if isinstance(stage2_verdict, dict) else None
    conf_needs_correction = bool(latest_conf and latest_conf.get("confirmation_status") == "needs_correction")
    effective_verdict = latest_conf.get("verdict") if conf_needs_correction and latest_conf else latest_final.get("verdict")
    effective_repair = latest_conf.get("repair_kind") if conf_needs_correction and latest_conf else latest_final.get("repair_kind")
    honest_inconclusive = bool(effective_verdict == "inconclusive" and effective_repair == "none")
    unverified_substantive = [] if honest_inconclusive else [c["claim_id"] for c in active_claims if c.get("current_trust") == "unverified" and c.get("evidence_kind") in _SUBSTANTIVE_EVIDENCE_KINDS]

    blockers = [
        *([] if not pending_tasks else [f"pending_board_tasks:{len(pending_tasks)}"]),
        *([] if open_challenges_count <= 0 else [f"open_challenges:{open_challenges_count}"]),
        *([] if not blocked_claims else [f"blocked_claims:{','.join(blocked_claims)}"]),
        *([] if not needs_research_repair else ["needs_research_repair"]),
        *([] if not unverified_substantive else [f"unverified_claims:{','.join(unverified_substantive)}"]),
    ]
    if effective_verdict == "revise":
        prefix = "check_report_revise" if conf_needs_correction else "final_verdict_revise"
        blockers.append(f"{prefix}:{effective_repair}")
    elif effective_verdict == "inconclusive" and effective_repair == "research":
        blockers.append("inconclusive_needs_research")
    elif conf_needs_correction and effective_verdict not in {"pass", "inconclusive"}:
        blockers.append("check_report_needs_correction")

    route = (
        "pass"
        if not blockers
        else ("research" if (effective_repair == "research" or needs_research_repair or blocked_claims or open_challenges_count > 0 or pending_tasks) else "presentation")
    )
    return {
        "route": route,
        "blockers": blockers,
        "effective_repair_kind": effective_repair,
        "honest_inconclusive": honest_inconclusive,
        "pending_tasks": pending_tasks,
        "blocked_claims": blocked_claims,
        "unverified_claims": unverified_substantive,
        "stale_board_task_ids": list(cs.get("stale_board_task_ids") or []),
    }


def _compact_status_view(status: dict[str, Any], task_board: list[dict[str, Any]], claims: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "run_id": status.get("run_id"),
        "status": status.get("status"),
        "effort": status.get("effort"),
        "task_board": [{"id": t.get("id"), "description": str(t.get("description") or "")[:240], "resolution": t.get("resolution"), "owners": t.get("owners", []), "notes": str(t.get("notes") or "")[:200]} for t in task_board],
        "claims_summary": status.get("claims_summary") or {},
        "claims": [{
            "claim_id": c.get("claim_id"),
            "statement": str(c.get("statement") or "")[:240],
            "evidence_kind": c.get("evidence_kind"),
            "current_trust": c.get("current_trust"),
            "active": c.get("active", True),
            "superseded_by": c.get("superseded_by", []),
            "blocked_by": c.get("blocked_by", []),
            "single_origin_echo_risk": c.get("single_origin_echo_risk", False),
        } for c in claims[:50]],
        "echo_summary": status.get("echo_summary") or {},
        "reports": [{k: r.get(k) for k in ("report_id", "task_id", "role", "title", "file_path")} for r in (status.get("reports") or [])],
    }


def _build_partial_markdown(run_ctx: dict[str, str], status: dict[str, Any], task_board: list[dict[str, Any]], *, reason: str, summary: str = "") -> str:
    lines = ["# Partial Research Summary", "", f"**Original question**: {run_ctx['goal']}", f"**Stop reason**: {reason}", ""]
    if summary.strip():
        lines.extend(["## Coordinator Summary", summary.strip(), ""])
    lines.extend([
        "## Task Board Snapshot",
        *([f"- [{t.get('resolution', 'open')}] `{t.get('id', '')}` {t.get('description', '')}" for t in task_board] or ["- No sub-questions planned."]),
        "",
        "## Collected Reports",
        *([f"- `{r.get('report_id')}` ({r.get('role')}): {r.get('title')} — `{r.get('file_path')}`" for r in (status.get("reports") or [])] or ["- No worker reports collected."]),
        "",
        "## Claims & Echo Summary",
        "```json",
        json.dumps({"claims_summary": status.get("claims_summary") or {}, "echo_summary": status.get("echo_summary") or {}}, ensure_ascii=False, indent=2),
        "```",
        "",
    ])
    return "\n".join(lines)


def _filter_claim_map(
    raw_claim_map: Any,
    registered_claim_ids: set[str],
    valid_report_ids: set[str],
    *,
    inactive_claim_ids: set[str] | None = None,
) -> list[dict[str, Any]] | None:
    if not isinstance(raw_claim_map, list):
        return None
    blocked_ids = inactive_claim_ids or set()
    cleaned: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for row in raw_claim_map:
        if not isinstance(row, dict):
            continue
        cid, loc = str(row.get("claim_id") or "").strip(), str(row.get("location") or "").strip()
        if not cid or not loc or not _SAFE_ID.fullmatch(cid) or cid in seen_cids or cid in blocked_ids:
            continue
        if cid in registered_claim_ids:
            cleaned.append({"claim_id": cid, "location": loc})
            seen_cids.add(cid)
        elif isinstance(row.get("report_id"), str) and row["report_id"] in valid_report_ids:
            entry = {"claim_id": cid, "location": loc, "report_id": row["report_id"]}
            if isinstance(row.get("statement"), str):
                entry["statement"] = row["statement"]
            if isinstance(row.get("evidence_kind"), str) and row["evidence_kind"] in _EVIDENCE_KINDS:
                entry["evidence_kind"] = row["evidence_kind"]
            cleaned.append(entry)
            seen_cids.add(cid)
    return cleaned or None


def _filter_embedded_receipts(
    raw_receipts: Any,
    *,
    valid_verdict_ids: set[str],
    project: Path | None = None,
    log_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(raw_receipts, list):
        return []
    warn = log_fn or (lambda *_args: None)
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    project_resolved = project.resolve() if project is not None else None
    for idx, item in enumerate(raw_receipts):
        if not isinstance(item, dict):
            warn(f"Dropped malformed embedded_receipt[{idx}]: not an object")
            continue
        kind = item.get("kind")
        entry: dict[str, Any] | None = None
        if kind == "verdict":
            vid = item.get("verdict_id")
            if isinstance(vid, str) and vid in valid_verdict_ids:
                entry = {"kind": "verdict", "verdict_id": vid}
            else:
                warn(f"Dropped invalid verdict embedded_receipt[{idx}]: unknown verdict_id")
        elif kind == "managed_run":
            exit_code = item.get("exit_code")
            raw_rid = item.get("run_id")
            rid = raw_rid.strip() if isinstance(raw_rid, str) else ""
            raw_ev = item.get("evidence_status")
            ev_clean = raw_ev.strip() if isinstance(raw_ev, str) else ""
            raw_stdout = item.get("stdout_sha256")
            raw_artifact = item.get("artifact_sha256")
            metric = item.get("metric")
            stdout_ok = raw_stdout is None or (isinstance(raw_stdout, str) and bool(_HEX_64_RE.fullmatch(raw_stdout)))
            artifact_ok = raw_artifact is None or (isinstance(raw_artifact, str) and bool(_HEX_64_RE.fullmatch(raw_artifact)))
            metric_ok = metric is None or (
                not isinstance(metric, bool) and isinstance(metric, (int, float)) and math.isfinite(metric)
            )
            stdout_sha = raw_stdout.lower() if isinstance(raw_stdout, str) and stdout_ok else None
            artifact_sha = raw_artifact.lower() if isinstance(raw_artifact, str) and artifact_ok else None
            if (
                rid
                and ev_clean in {"recorded", "verified"}
                and item.get("status") == "completed"
                and isinstance(exit_code, int)
                and not isinstance(exit_code, bool)
                and exit_code == 0
                and stdout_ok
                and artifact_ok
                and metric_ok
                and (stdout_sha is not None or artifact_sha is not None or metric is not None)
            ):
                canonical_ev = ev_clean
                canonical_metric = metric
                if project_resolved is not None and (project_resolved / "Kvasir-agent" / "research.yaml").is_file():
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", rid):
                        warn(f"Dropped invalid managed_run embedded_receipt[{idx}]: invalid run_id")
                        continue
                    run_json = project_resolved / "Kvasir-agent" / "runs" / rid / "run.json"
                    try:
                        if run_json.is_symlink() or not run_json.is_file():
                            raise ValueError("missing run.json")
                        run_rec = json.loads(run_json.read_text(encoding="utf-8"))
                        rec_exec = run_rec.get("execution_receipt") if isinstance(run_rec, dict) else None
                        rec_exit = (
                            rec_exec.get("exit_code")
                            if isinstance(rec_exec, dict)
                            else (run_rec.get("exit_code") if isinstance(run_rec, dict) else None)
                        )
                        rec_ev = run_rec.get("evidence_status") if isinstance(run_rec, dict) else None
                        if (
                            not isinstance(run_rec, dict)
                            or run_rec.get("run_id") != rid
                            or run_rec.get("status") != "completed"
                            or rec_ev not in {"recorded", "verified"}
                            or ev_clean != rec_ev
                            or isinstance(rec_exit, bool)
                            or not isinstance(rec_exit, int)
                            or rec_exit != 0
                            or (isinstance(rec_exec, dict) and rec_exec.get("timed_out"))
                        ):
                            raise ValueError("unbacked managed_run")
                        rec_stdout = rec_exec.get("stdout_sha256") if isinstance(rec_exec, dict) else None
                        if stdout_sha is not None and (not isinstance(rec_stdout, str) or rec_stdout.lower() != stdout_sha):
                            raise ValueError("stdout_sha256 mismatch")
                        if artifact_sha is not None:
                            rec_artifacts = run_rec.get("artifacts")
                            rec_art_shas = {
                                art["sha256"].lower()
                                for art in (rec_artifacts if isinstance(rec_artifacts, list) else [])
                                if isinstance(art, dict)
                                and isinstance(art.get("sha256"), str)
                                and _HEX_64_RE.fullmatch(art["sha256"])
                            }
                            if artifact_sha not in rec_art_shas:
                                raise ValueError("artifact_sha256 mismatch")
                        if metric is not None:
                            rec_metric = run_rec.get("metric")
                            if (
                                isinstance(rec_metric, bool)
                                or not isinstance(rec_metric, (int, float))
                                or not math.isfinite(rec_metric)
                                or metric != rec_metric
                            ):
                                raise ValueError("metric mismatch")
                            canonical_metric = rec_metric
                        canonical_ev = rec_ev
                        entry = {
                            "kind": "managed_run",
                            "run_id": rid,
                            "status": "completed",
                            "evidence_status": canonical_ev,
                            "exit_code": 0,
                        }
                        if stdout_sha is not None:
                            entry["stdout_sha256"] = stdout_sha
                        if artifact_sha is not None:
                            entry["artifact_sha256"] = artifact_sha
                        if canonical_metric is not None:
                            entry["metric"] = canonical_metric
                    except (OSError, ValueError):
                        warn(f"Dropped unbacked managed_run embedded_receipt[{idx}]: {rid}")
                else:
                    entry = {
                        "kind": "managed_run",
                        "run_id": rid,
                        "status": "completed",
                        "evidence_status": canonical_ev,
                        "exit_code": 0,
                    }
                    if stdout_sha is not None:
                        entry["stdout_sha256"] = stdout_sha
                    if artifact_sha is not None:
                        entry["artifact_sha256"] = artifact_sha
                    if canonical_metric is not None:
                        entry["metric"] = canonical_metric
            else:
                warn(f"Dropped invalid managed_run embedded_receipt[{idx}]: incomplete execution receipt")
        elif kind == "file_hash":
            path_str, expected_sha = item.get("path"), item.get("sha256")
            if (
                isinstance(path_str, str)
                and path_str.strip()
                and "\x00" not in path_str
                and "\\" not in path_str
                and ".." not in Path(path_str).parts
                and isinstance(expected_sha, str)
                and _HEX_64_RE.fullmatch(expected_sha)
            ):
                raw_path = Path(path_str)
                try:
                    if project_resolved is not None:
                        cand = raw_path if raw_path.is_absolute() else (project_resolved / raw_path)
                        rel_cand = cand.relative_to(project) if project is not None and cand.is_relative_to(project) else (cand.relative_to(project_resolved) if cand.is_relative_to(project_resolved) else None)
                        if rel_cand is None:
                            raise ValueError("outside project")
                        cur = project_resolved
                        for part in rel_cand.parts:
                            cur = cur / part
                            if cur.is_symlink():
                                raise ValueError("symlink")
                        target = cur.resolve(strict=True)
                        if not target.is_relative_to(project_resolved) or not target.is_file():
                            raise ValueError("outside project")
                        stored_path = target.relative_to(project_resolved).as_posix()
                    else:
                        if raw_path.is_symlink():
                            raise ValueError("symlink")
                        target = raw_path.resolve(strict=True)
                        if not target.is_file():
                            raise ValueError("not a file")
                        stored_path = path_str
                    if target.stat().st_size > _MAX_RECEIPT_FILE_BYTES:
                        raise ValueError("oversized")
                    h = hashlib.sha256()
                    total = 0
                    with target.open("rb") as fh:
                        while chunk := fh.read(65536):
                            total += len(chunk)
                            if total > _MAX_RECEIPT_FILE_BYTES:
                                raise ValueError("oversized")
                            h.update(chunk)
                    actual_sha = h.hexdigest()
                    if actual_sha == expected_sha.lower():
                        entry = {"kind": "file_hash", "path": stored_path, "sha256": actual_sha}
                    else:
                        warn(f"Dropped invalid file_hash embedded_receipt[{idx}]: sha256 mismatch")
                except (OSError, RuntimeError, ValueError):
                    warn(f"Dropped invalid file_hash embedded_receipt[{idx}]: invalid or unreadable file")
            else:
                warn(f"Dropped invalid file_hash embedded_receipt[{idx}]: missing path or 64-char hex sha256")
        else:
            warn(f"Dropped unsupported embedded_receipt[{idx}]: kind={kind!r}")
        if entry is not None:
            sig = json.dumps(entry, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            if sig not in seen:
                seen.add(sig)
                validated.append(entry)
    return validated


class _PonderRunner:
    def __init__(
        self,
        *,
        bridge: PonderCliBridge,
        agent: Callable[..., Any],
        parallel: Callable[..., Any] | None,
        phase_fn: Callable[[str], Any],
        log_fn: Callable[..., Any],
        run_ctx: dict[str, str],
        config: dict[str, Any],
        conversation_id: str,
        step_index: int,
    ) -> None:
        self.bridge, self.agent, self.parallel = bridge, agent, parallel
        self.phase, self.log = phase_fn, log_fn
        self.run_ctx, self.config = run_ctx, config
        self.tiers: dict[str, str] = config["model_tiers"]
        self.run_dir: Path = config["run_dir"]
        self.draft_path: Path = config["draft_path"]
        self.conversation_id, self.step_index = conversation_id, step_index
        self.waves_used = self.verify_rounds_used = 0
        self.verdict_history: list[dict[str, Any]] = []
        self.research_repair_context: dict[str, Any] | None = None

    async def _invoke(self, prompt: str, schema: dict[str, Any], role: str, model: str) -> tuple[Any, str | None]:
        handle = self.agent(prompt=prompt, schema=schema, role=role, type_name="self", workspace="inherit", model=model)
        return await _base.await_agent_handle(handle), getattr(handle, "conversation_id", None)

    async def _collect_assignment(self, assignment: dict[str, Any], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        if metadata:
            return await self.bridge.collect_single(assignment["task_id"], assignment["file_path"], metadata=metadata, status="finished")
        batch = await self.bridge.collect_receipts([assignment["receipt_path"]])
        return batch["deliveries"][0] if isinstance(batch.get("deliveries"), list) and batch["deliveries"] else batch

    def _record_verdict_history(self, mode: str, stage: dict[str, Any]) -> None:
        res = stage["verdict_res"]
        entry = {
            "round": self.verify_rounds_used,
            "mode": mode,
            "verdict_id": res.get("verdict_id"),
            "verdict": res.get("verdict"),
            "repair_kind": res.get("repair_kind"),
            "cross_check_warnings": stage["cross_check_warnings"],
        }
        if mode == "check_report":
            entry["confirmation_status"] = stage["reconciled"].get("confirmation_status")
        self.verdict_history.append(entry)

    def _build_result(self, status: str, fin: dict[str, Any], *, reason: str | None = None) -> dict[str, Any]:
        return {
            "ok": True,
            "run_id": self.bridge.run_id,
            "status": status,
            **({"reason": reason} if reason is not None else {}),
            "effort": self.config["effort"],
            "waves_used": self.waves_used,
            "verify_rounds_used": self.verify_rounds_used,
            "draft_path": str(self.draft_path),
            "final_file_path": (fin.get("artifact_paths") or {}).get("final.md"),
            "claim_map_path": fin.get("claim_map_path"),
            "claim_map_verification": fin.get("claim_map_verification"),
            "verdicts": self.verdict_history,
            "model_tiers": self.tiers,
            "enable_stage2_check_report": self.config["enable_stage2_check_report"],
            "conversation_id": self.conversation_id,
            "step_index": self.step_index,
        }

    async def _run_planner(self) -> None:
        self.phase("Wave 0: Plan")
        prompt = (
            f"You are the Ponder-Forge Planner (effort={self.config['effort']}).\nOriginal question: {self.run_ctx['goal']}\n"
            + (f"Profile: {self.run_ctx['profile']}\n" if self.run_ctx["profile"] else "")
            + (f"Constraints: {self.run_ctx['constraints']}\n" if self.run_ctx["constraints"] else "")
            + (f"Controller policy file: {self.run_ctx['controller_path']}\n" if self.run_ctx["controller_path"] else "")
            + "\nDecompose the research question into concise, independent, verifiable sub-questions for the Ponder task board (omit `id`; the service assigns board task IDs). Return structured JSON matching the schema."
        )
        planned_raw, _ = await self._invoke(prompt, PLANNER_SCHEMA, "Wave 0 Planner", self.tiers["planner"])
        tasks = _normalize_board_updates(planned_raw.get("tasks") if isinstance(planned_raw, dict) else [], valid_board_ids=set()) or [{"description": self.run_ctx["goal"], "owners": [], "resolution": "open"}]
        res = await self.bridge.plan(tasks)
        if not res.get("ok"):
            raise RuntimeError(f"Wave 0 plan failed: {res.get('error')}")
        self.log(f"Wave 0 planned {len(res.get('task_board') or tasks)} board task(s).")

    async def _run_coordinator(self, compact_status: dict[str, Any]) -> dict[str, Any]:
        max_waves = self.config["max_waves"]
        waves_remaining = max(0, max_waves - self.waves_used)
        repair_block = (
            "\n# MANDATORY RESEARCH REPAIR CONTEXT (DO NOT PROSE-PATCH)\n"
            + json.dumps(self.research_repair_context, ensure_ascii=False, indent=2)
            + "\nClearing `needs_research_repair` requires at least one new non-verifier worker report via `dispatch_wave` "
            "(`local_verify` alone does NOT clear `needs_research_repair`). When registering replacement claims that fix "
            "revoked/stale claims, set `supersedes` on the new claim before entering `draft_and_verify`.\n"
            if self.research_repair_context
            else ""
        )
        budget_note = f"Wave budget: {self.waves_used}/{max_waves} used ({waves_remaining} remaining). " + (
            "No research waves remain; choose `draft_and_verify` if evidence is sufficient or `partial_finish` otherwise."
            if waves_remaining == 0
            else "You may choose `dispatch_wave`, `local_verify`, `draft_and_verify`, or `partial_finish`."
        )
        prompt = (
            f"You are the fresh Ponder-Forge Coordinator (effort={self.config['effort']}).\nOriginal question: {self.run_ctx['goal']}\n"
            + (f"Constraints: {self.run_ctx['constraints']}\n" if self.run_ctx["constraints"] else "")
            + (f"Controller policy file: {self.run_ctx['controller_path']}\n" if self.run_ctx["controller_path"] else "")
            + f"{budget_note}\nAnti-echo rule: count distinct primary origins, never worker headcount; follow-up waves automatically receive the Already-Held Sources Manifest; mark resolved board questions via `board_updates` (use existing `task_board` `id` values to update tasks, omit `id` to add new tasks) before `draft_and_verify`.\n"
            + repair_block
            + "\n# Compact Run Status\n"
            + json.dumps(compact_status, ensure_ascii=False, indent=2)
            + "\n\nReturn the next structured coordinator action."
        )
        out, _ = await self._invoke(prompt, COORDINATOR_ACTION_SCHEMA, f"Coordinator (W{self.waves_used + 1})", self.tiers["coordinator"])
        return out if isinstance(out, dict) else {"action": "partial_finish", "reason": "invalid_coordinator_output"}

    async def _run_dispatch_wave(
        self,
        tasks_raw: list[dict[str, Any]],
        valid_board_ids: set[str],
        *,
        batch_limit: int = 20,
        collected_agents: set[str] | None = None,
    ) -> dict[str, Any]:
        wave_index = self.waves_used
        effective_limit = max(1, min(20, int(batch_limit or 20)))
        known_attach_agents = collected_agents if collected_agents is not None else set()
        prepared_tasks: list[dict[str, Any]] = []
        seen_agents: set[str] = set()
        for item in tasks_raw:
            if not isinstance(item, dict):
                continue
            name, prompt_text = str(item.get("agent") or "").strip(), str(item.get("prompt") or "").strip()
            if name and prompt_text and name not in seen_agents:
                if len(prepared_tasks) >= effective_limit:
                    self.log(f"Wave {wave_index} truncated dispatch_wave tasks to batch limit {effective_limit}.")
                    break
                if collected_agents is not None:
                    def _strip_unresolved(match: re.Match[str]) -> str:
                        target_agent = match.group(1)
                        if target_agent in known_attach_agents:
                            return match.group(0)
                        self.log(f"Wave {wave_index} stripped unresolved <attach agent=\"{target_agent}\"/> for {name}.")
                        return ""
                    prompt_text = _ATTACH_RE.sub(_strip_unresolved, prompt_text).strip()
                    if not prompt_text:
                        continue
                seen_agents.add(name)
                prepared_tasks.append({"agent": name, "system_prompt": str(item.get("system_prompt") or ""), "prompt": prompt_text, "task_ids": _base.clean_str_list(item.get("task_ids"), unique=False, allowed=valid_board_ids)})
        if not prepared_tasks:
            return {"ok": False, "error": "dispatch_wave contained no valid tasks", "collected": [], "claims_registered": []}

        prep = await self.bridge.prepare(prepared_tasks)
        if not prep.get("ok"):
            err = str(prep.get("error") or "prepare_failed")
            self.log(f"Wave {wave_index} prepare failed: {err}")
            return {"ok": False, "error": err, "collected": [], "claims_registered": []}
        assignments = list(prep.get("assignments") or [])

        async def _run_worker(assignment: dict[str, Any]) -> dict[str, Any]:
            worker_prompt = (
                assignment["instructions"]
                + "\n\n# Structured Return\nWrite your complete report to the assigned output file path above. "
                "Return JSON with a concise `summary`, optional `body` (fallback if file writing failed), "
                "optional `evidence_kind`, `outcome`, `confidence`, `evidence_origins`, and `claims_extracted` "
                "(use `supersedes` when replacing a revoked/stale claim; never include service-derived trust fields)."
            )
            handle = self.agent(prompt=worker_prompt, schema=WORKER_RESULT_SCHEMA, role=f"W{wave_index} {assignment['agent']}", type_name="self", workspace="inherit", model=self.tiers["worker"])
            try:
                output = await _base.await_agent_handle(handle)
                return {"ok": True, "output": output if isinstance(output, dict) else {"summary": str(output)}, "conversation_id": getattr(handle, "conversation_id", None)}
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:400], "conversation_id": getattr(handle, "conversation_id", None)}

        outcomes = await _base.run_parallel(self.parallel, assignments, _run_worker)
        collected: list[dict[str, Any]] = []
        pending_claims: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        for assignment, outcome in zip(assignments, outcomes):
            task_id, out_path = assignment["task_id"], Path(assignment["file_path"])
            conv_id = outcome.get("conversation_id") or f"{self.conversation_id}:{self.step_index}"
            if not outcome.get("ok"):
                rec = await self.bridge.record(task_id, "cancelled")
                if not rec.get("ok"):
                    self.log(f"Wave {wave_index} record(cancelled) warning for {assignment['agent']}: {rec.get('error')}")
                self.log(f"Wave {wave_index} worker {assignment['agent']} failed: {outcome.get('error')}")
                continue
            rec = await self.bridge.record(task_id, "started", host_agent_id=f"wf:{conv_id}:{task_id}")
            if not rec.get("ok"):
                self.log(f"Wave {wave_index} record(started) warning for {assignment['agent']}: {rec.get('error')}")
            output = outcome["output"]
            if not _base.has_nonempty_file(out_path) and not _base.ensure_delivery_file(out_path, output, body_keys=("body", "summary"), allow_empty=True):
                rec = await self.bridge.record(task_id, "cancelled")
                if not rec.get("ok"):
                    self.log(f"Wave {wave_index} record(cancelled) warning for {assignment['agent']}: {rec.get('error')}")
                self.log(f"Wave {wave_index} worker {assignment['agent']} produced empty output; cancelled.")
                continue
            delivery = await self._collect_assignment(assignment, _extract_worker_metadata(output) or None)
            if not delivery.get("ok"):
                rec = await self.bridge.record(task_id, "cancelled")
                if not rec.get("ok"):
                    self.log(f"Wave {wave_index} record(cancelled) warning for {assignment['agent']}: {rec.get('error')}")
                self.log(f"Wave {wave_index} collect failed for {assignment['agent']}: {delivery.get('error')}")
                continue
            collected.append(delivery)
            if isinstance(output.get("claims_extracted"), list) and output["claims_extracted"]:
                pending_claims.append((assignment, output, delivery))

        claims_registered: list[str] = []
        if pending_claims:
            refreshed = await self.bridge.status(limit=50)
            _, existing_claims = _load_full_board_and_claims(refreshed, self.run_dir)
            existing_claims_by_id = {c["claim_id"]: c for c in existing_claims if c.get("claim_id")}
            known_claim_ids = set(existing_claims_by_id)
            valid_report_ids = {r["report_id"] for r in _load_full_reports(refreshed) if r.get("report_id")} | {d["report_id"] for d in collected if d.get("report_id")}
            for assignment, output, delivery in pending_claims:
                normalized = _normalize_claims(
                    output.get("claims_extracted"),
                    default_report_id=delivery.get("report_id"),
                    default_board_task_id=assignment["task_ids"][0] if len(assignment.get("task_ids") or []) == 1 else None,
                    default_origins=_base.clean_str_list(output.get("evidence_origins"), unique=False),
                    valid_board_ids=valid_board_ids,
                    valid_report_ids=valid_report_ids,
                    valid_claim_ids=known_claim_ids,
                    existing_claims=existing_claims_by_id,
                    agent_prefix=assignment["agent"],
                )
                if not normalized:
                    continue
                for start in range(0, len(normalized), _CLAIM_REGISTER_CHUNK):
                    chunk = normalized[start:start + _CLAIM_REGISTER_CHUNK]
                    reg = await self.bridge.update({"op": "register_claims", "claims": chunk})
                    if reg.get("ok"):
                        registered = list(reg.get("registered") or [])
                        claims_registered.extend(registered)
                        known_claim_ids.update(registered)
                        for rec_item in chunk:
                            cid = rec_item["claim_id"]
                            existing_claims_by_id[cid] = {
                                "claim_id": cid,
                                "evidence_kind": rec_item.get("evidence_kind", "analytical"),
                                "depends_on": list(rec_item.get("depends_on") or []),
                                "supersedes": list(rec_item.get("supersedes") or []),
                                "support_body_hash": _support_body_hash(
                                    rec_item["statement"],
                                    rec_item.get("evidence_kind", "analytical"),
                                    rec_item.get("scope", ""),
                                    rec_item.get("assumptions"),
                                ),
                            }
                            known_claim_ids.add(cid)
                    else:
                        self.log(f"Wave {wave_index} register_claims warning for {assignment['agent']}: {reg.get('error')}")
                        break

        self.log(f"Wave {wave_index} collected {len(collected)}/{len(assignments)} report(s), registered {len(claims_registered)} claim(s).")
        return {"ok": True, "collected": collected, "claims_registered": claims_registered}

    async def _run_verifier_stage(
        self,
        *,
        mode: str,
        verify_payload: dict[str, Any],
        role_title: str,
        model: str,
        schema: dict[str, Any],
        registered_claim_ids: set[str],
        confirmation_of: str | None = None,
        stage1_verdict: dict[str, Any] | None = None,
        target_report_ids: list[str] | None = None,
        strict_record: bool = True,
    ) -> dict[str, Any]:
        prep = await self.bridge.verify(verify_payload)
        if not prep.get("ok"):
            raise RuntimeError(f"verify(mode={mode}) failed: {prep.get('error')}")
        assignment = prep["assignments"][0]
        firewall_note = (
            "Judge strictly from the frozen reports supplied above and primary sources (no peer exchange, no scratchpads). Write your complete arbitration report to the assigned output file path and return JSON matching the schema."
            if mode == "local"
            else (
                "Judge strictly from the frozen draft/inputs supplied above. Write the complete Markdown report "
                "(including Verdict, Repair Kind, Scope-Tagged Findings, Confirmed Claim IDs"
                + (", Confirmation Status" if mode == "check_report" else "")
                + ") to the assigned output file path, and return matching structured JSON."
            )
        )
        output, handle_conv = await self._invoke(assignment["instructions"] + "\n\n# Strict Verifier Firewall & Structured Output\n" + firewall_note, schema, role_title, model)
        if not isinstance(output, dict):
            output = {"verdict": "inconclusive", "repair_kind": "none", "rationale": str(output)} if mode == "local" else {"verdict": "revise", "repair_kind": "presentation", "rationale": str(output)}
        conv_id = handle_conv or f"{self.conversation_id}:{self.step_index}"
        rec = await self.bridge.record(assignment["task_id"], "started", host_agent_id=f"wf:{conv_id}:{assignment['task_id']}")
        if not rec.get("ok"):
            self.log(f"{role_title} record(started) warning: {rec.get('error')}")
        _base.ensure_delivery_file(assignment["file_path"], output, fallback_text=_render_verifier_fallback_markdown(output, mode=mode))

        delivery = await self._collect_assignment(assignment)
        if not delivery.get("ok"):
            await self.bridge.record(assignment["task_id"], "cancelled")
            raise RuntimeError(f"collect failed for {mode} verifier: {delivery.get('error')}")

        reconciled: dict[str, Any] = {}
        warnings: list[str] = []
        verdict_res: dict[str, Any] | None = None
        parsed_sugg = delivery.get("parsed_verdict_suggestion")
        has_parsed_suggestion = isinstance(parsed_sugg, dict) and bool(
            parsed_sugg.get("verdict") in _VERDICTS
            or parsed_sugg.get("repair_kind") in _REPAIR_KINDS
            or parsed_sugg.get("findings")
            or parsed_sugg.get("confirmed_claim_ids")
        )
        norm_verdict = str(output.get("verdict") or "").strip().lower()
        has_structured_findings = bool(output.get("findings") or output.get("confirmed_claim_ids"))
        if strict_record or norm_verdict in _VERDICTS or has_structured_findings or has_parsed_suggestion:
            reconciled, warnings = _reconcile_verdict(
                output,
                parsed_sugg,
                mode=mode,
                registered_claim_ids=registered_claim_ids,
                stage1_verdict=stage1_verdict,
            )
            for w in warnings:
                self.log(f"{role_title} cross-check warning: {w}")
            update_payload: dict[str, Any] = {
                "op": "record_verdict",
                "verifier_mode": mode,
                "verifier_task_id": assignment["task_id"],
                **reconciled,
                **({"confirmation_of": confirmation_of} if confirmation_of else {}),
                **({"target_report_ids": target_report_ids} if target_report_ids else {}),
            }
            res = await self.bridge.update(update_payload)
            if not res.get("ok"):
                if strict_record:
                    raise RuntimeError(f"record_verdict(mode={mode}) failed: {res.get('error')}")
                self.log(f"{role_title} record_verdict warning: {res.get('error')}")
            else:
                verdict_res = res

        return {"assignment": assignment, "delivery": delivery, "reconciled": reconciled, "verdict_res": verdict_res, "cross_check_warnings": warnings}

    async def _run_local_verify(
        self,
        *,
        conflict: str,
        report_ids: list[str],
        report_producers: dict[str, str],
        task_ids: list[str],
        registered_claim_ids: set[str],
    ) -> bool:
        dedup_reports = _base.clean_str_list(report_ids, allowed=set(report_producers))
        if len(dedup_reports) < 2 or len({report_producers[rid] for rid in dedup_reports}) < 2:
            self.log(f"Wave {self.waves_used} local_verify skipped: requires >=2 valid reports from different assignments.")
            return False
        conflict_text = conflict.strip() or "Resolve conflict between reports"
        stage = await self._run_verifier_stage(
            mode="local",
            verify_payload={"mode": "local", "conflict": conflict_text, "report_ids": dedup_reports, **({"task_ids": task_ids} if task_ids else {})},
            role_title=f"W{self.waves_used} Local Verifier",
            model=self.tiers["local_verifier"],
            schema=VERIFIER_RESULT_SCHEMA,
            registered_claim_ids=registered_claim_ids,
            target_report_ids=dedup_reports,
            strict_record=False,
        )
        self.log(f"Wave {self.waves_used} local_verify collected report {stage['delivery'].get('report_id')}.")
        return True

    async def _finish_partial(self, reason: str, summary: str = "") -> dict[str, Any]:
        status = await self.bridge.status(limit=50)
        task_board, _ = _load_full_board_and_claims(status, self.run_dir)
        _base.ensure_delivery_file(self.draft_path, None, fallback_text=_build_partial_markdown(self.run_ctx, status, task_board, reason=reason, summary=summary))
        fin = await self.bridge.finish(self.draft_path, status="partial", reason=reason)
        if not fin.get("ok"):
            raise RuntimeError(f"finish(partial) failed: {fin.get('error')}")
        self.log(f"Ponder workflow finished partial ({reason}); artifacts at {fin.get('artifact_paths', {}).get('final.md')}.")
        return self._build_result("partial", fin, reason=reason)

    async def _run_synthesis_and_verify(self) -> dict[str, Any]:
        max_verify_rounds: int = self.config["max_verify_rounds"]
        enable_stage2: bool = self.config["enable_stage2_check_report"]
        presentation_feedback: dict[str, Any] | None = None

        for local_round in range(1, max_verify_rounds + 1):
            self.verify_rounds_used += 1
            self.phase(f"Synthesis & Verify Round {self.verify_rounds_used}")
            status = await self.bridge.status(limit=50)
            task_board, claims = _load_full_board_and_claims(status, self.run_dir)
            registered_ids = {c["claim_id"] for c in claims if c.get("claim_id")}
            valid_report_ids = {r["report_id"] for r in _load_full_reports(status) if r.get("report_id")}

            synth_mode_note = (
                "Synthesize a complete, evidence-grounded Markdown answer into the draft path below.\n"
                "Anti-echo rules: collapse repeated shared-origin claims to weight 1; explicitly spotlight lone-origin evidence and counterexamples; state honest uncertainty/inconclusiveness where warranted."
                if presentation_feedback is None
                else (
                    "PRESENTATION-ONLY REVISION: revise ONLY wording, citations, scoping, and claim mapping in the existing draft to address the verifier findings below. "
                    "Do NOT invent new unverified facts or fabricate research.\n"
                    + json.dumps(presentation_feedback, ensure_ascii=False, indent=2)
                )
            )
            synth_prompt = (
                f"You are the Ponder-Forge Synthesizer (round {self.verify_rounds_used}, effort={self.config['effort']}).\n"
                f"Original question: {self.run_ctx['goal']}\n"
                + (f"Constraints: {self.run_ctx['constraints']}\n" if self.run_ctx["constraints"] else "")
                + f"Target draft file path: {self.draft_path}\n\n{synth_mode_note}\n\n# Compact Status, Claims, Echo Summary & Report Paths\n"
                + json.dumps(_compact_status_view(status, task_board, claims), ensure_ascii=False, indent=2)
                + "\n\nWrite the complete draft to the target file path and return JSON with `summary` (and `draft_markdown` as fallback if file writing failed)."
            )
            before_bytes = self.draft_path.read_bytes() if self.draft_path.is_file() else None
            synth_out, _ = await self._invoke(synth_prompt, SYNTHESIZER_SCHEMA, f"V{self.verify_rounds_used} Synthesizer", self.tiers["synthesizer"])
            if not isinstance(synth_out, dict):
                synth_out = {"summary": str(synth_out), "draft_markdown": str(synth_out)}
            draft_markdown = str(synth_out.get("draft_markdown") or "").strip()
            fallback_draft = draft_markdown or str(synth_out.get("summary") or "").strip()
            after_bytes = self.draft_path.read_bytes() if self.draft_path.is_file() else None
            if after_bytes is None or not after_bytes.strip():
                if not fallback_draft:
                    raise RuntimeError("Synthesizer produced an empty draft")
                _base.atomic_write_text(self.draft_path, fallback_draft + "\n")
            elif after_bytes == before_bytes and draft_markdown and (draft_markdown + "\n").encode("utf-8") != before_bytes:
                _base.atomic_write_text(self.draft_path, draft_markdown + "\n")

            stage1 = await self._run_verifier_stage(
                mode="final",
                verify_payload={"mode": "final", "draft_path": str(self.draft_path)},
                role_title=f"V{self.verify_rounds_used} Final Verifier",
                model=self.tiers["final_verifier"],
                schema=VERIFIER_RESULT_SCHEMA,
                registered_claim_ids=registered_ids,
            )
            self._record_verdict_history("final", stage1)

            stage2 = None
            if enable_stage2:
                stage2 = await self._run_verifier_stage(
                    mode="check_report",
                    verify_payload={"mode": "check_report", "draft_path": str(self.draft_path), "first_report_id": stage1["delivery"]["report_id"]},
                    role_title=f"V{self.verify_rounds_used} Report Checker",
                    model=self.tiers["report_checker"],
                    schema=CHECK_REPORT_RESULT_SCHEMA,
                    registered_claim_ids=registered_ids,
                    confirmation_of=stage1["verdict_res"]["verdict_id"],
                    stage1_verdict=stage1["reconciled"],
                )
                self._record_verdict_history("check_report", stage2)

            post_status = await self.bridge.status(limit=50)
            post_board, post_claims = _load_full_board_and_claims(post_status, self.run_dir)
            gate = _evaluate_gate_routing(
                post_status, post_board, post_claims, stage1_verdict=stage1["verdict_res"], stage2_verdict=stage2["verdict_res"] if stage2 else None
            )

            if gate["route"] == "pass":
                valid_verdict_ids = {v["verdict_id"] for v in self.verdict_history if v.get("verdict_id")}
                if stage1["verdict_res"].get("verdict_id"):
                    valid_verdict_ids.add(stage1["verdict_res"]["verdict_id"])
                if stage2 and stage2["verdict_res"].get("verdict_id"):
                    valid_verdict_ids.add(stage2["verdict_res"]["verdict_id"])
                receipts = _filter_embedded_receipts(
                    [
                        {"kind": "verdict", "verdict_id": stage1["verdict_res"]["verdict_id"]},
                        *([{"kind": "verdict", "verdict_id": stage2["verdict_res"]["verdict_id"]}] if stage2 and stage2["verdict_res"].get("verdict_id") else []),
                        *(synth_out.get("embedded_receipts") if isinstance(synth_out.get("embedded_receipts"), list) else []),
                    ],
                    valid_verdict_ids=valid_verdict_ids,
                    project=self.bridge.project,
                    log_fn=self.log,
                )
                active_reg_ids = {
                    c["claim_id"]
                    for c in post_claims
                    if c.get("claim_id") and c.get("active", True) and c.get("current_trust") not in _BLOCKED_TRUST_STATES
                }
                inactive_reg_ids = {
                    c["claim_id"]
                    for c in post_claims
                    if c.get("claim_id") and (not c.get("active", True) or c.get("current_trust") in _BLOCKED_TRUST_STATES)
                }
                fin = await self.bridge.finish(
                    self.draft_path,
                    status="completed",
                    claim_map=_filter_claim_map(
                        synth_out.get("claim_map"),
                        active_reg_ids,
                        valid_report_ids,
                        inactive_claim_ids=inactive_reg_ids,
                    ),
                    editorial_gaps=_base.clean_str_list(synth_out.get("editorial_gaps"), unique=False) or None,
                    embedded_receipts=receipts,
                )
                if fin.get("ok"):
                    self.log(f"Ponder workflow completed on verify round {self.verify_rounds_used} (claim_map_verification={fin.get('claim_map_verification')}).")
                    return {"outcome": "completed", "result": self._build_result("completed", fin)}
                err_msg = str(fin.get("error") or "")
                self.log(f"finish(completed) rejected by backend gate: {err_msg}")
                gate["route"] = "research" if any(t in err_msg for t in ("needs_research_repair", "blocked_claims", "open_challenges", "pending_board_tasks")) else "presentation"
                gate["blockers"].append(err_msg)

            active = stage2["reconciled"] if stage2 and stage2["reconciled"].get("confirmation_status") == "needs_correction" else stage1["reconciled"]
            if gate["route"] == "research":
                self.log(f"Gate blocked requiring research repair ({', '.join(gate['blockers'])}); routing back to wave loop.")
                return {"outcome": "research_repair", "feedback": {"blockers": gate["blockers"], "effective_repair_kind": gate["effective_repair_kind"], "rationale": active["rationale"], "findings": active["findings"], "blocked_claims": gate["blocked_claims"], "stale_board_task_ids": gate["stale_board_task_ids"]}}

            if local_round < max_verify_rounds:
                self.log(f"Gate blocked with presentation repair ({', '.join(gate['blockers'])}); revising draft ({local_round}/{max_verify_rounds}).")
                presentation_feedback = {"blockers": gate["blockers"], "rationale": active["rationale"], "findings": active["findings"], "unverified_claims": gate["unverified_claims"]}
                continue

            return {"outcome": "verify_budget_exhausted", "reason": "verify_budget_exhausted", "summary": active["rationale"]}

        return {"outcome": "verify_budget_exhausted", "reason": "verify_budget_exhausted", "summary": ""}

    async def run(self, initial_status: dict[str, Any]) -> dict[str, Any]:
        task_board, _ = _load_full_board_and_claims(initial_status, self.run_dir)
        if not task_board:
            await self._run_planner()

        max_waves: int = self.config["max_waves"]
        total_verify_cap = self.config["max_verify_rounds"] * (max_waves + 1)

        while True:
            self.phase(f"Wave {self.waves_used + 1}: Coordinate")
            status = await self.bridge.status(limit=50)
            if not status.get("ok"):
                raise RuntimeError(f"status failed: {status.get('error')}")
            task_board, claims = _load_full_board_and_claims(status, self.run_dir)
            coord = await self._run_coordinator(_compact_status_view(status, task_board, claims))

            valid_board_ids = {t["id"] for t in task_board if t.get("id")}
            if board_updates := _normalize_board_updates(coord.get("board_updates"), valid_board_ids=valid_board_ids):
                plan_res = await self.bridge.plan(board_updates)
                if not plan_res.get("ok"):
                    self.log(f"Coordinator board_updates warning: {plan_res.get('error')}")
                else:
                    status = await self.bridge.status(limit=50)
                    task_board, claims = _load_full_board_and_claims(status, self.run_dir)
                    valid_board_ids = {t["id"] for t in task_board if t.get("id")}

            action, rationale = str(coord.get("action") or "partial_finish").strip(), str(coord.get("rationale") or "")

            if action == "partial_finish":
                return await self._finish_partial(str(coord.get("reason") or "coordinator_requested_partial_finish"), str(coord.get("summary") or rationale))

            if action in {"dispatch_wave", "local_verify"}:
                if self.waves_used >= max_waves:
                    return await self._finish_partial("budget_exhausted_during_research_repair" if self.research_repair_context is not None else "wave_budget_exhausted", rationale)
                self.waves_used += 1
                if action == "dispatch_wave":
                    self.phase(f"Wave {self.waves_used}: Dispatch Workers")
                    collected_agents = {str(r.get("role") or "").strip() for r in _load_full_reports(status) if r.get("role")}
                    wave_res = await self._run_dispatch_wave(
                        coord.get("tasks") if isinstance(coord.get("tasks"), list) else [],
                        valid_board_ids,
                        batch_limit=int(status.get("delegate_batch_size") or 20),
                        collected_agents=collected_agents,
                    )
                    if wave_res.get("ok") and wave_res.get("collected") and self.research_repair_context is not None:
                        post_wave = await self.bridge.status(limit=50)
                        if post_wave.get("ok") and not (post_wave.get("claims_summary") or {}).get("needs_research_repair"):
                            self.research_repair_context = None
                else:
                    self.phase(f"Wave {self.waves_used}: Local Verify")
                    report_producers = {r["report_id"]: str(r.get("task_id") or "") for r in _load_full_reports(status) if r.get("report_id")}
                    ran_local = await self._run_local_verify(
                        conflict=str(coord.get("conflict") or "").strip() or "Resolve conflict between reports",
                        report_ids=coord.get("report_ids") if isinstance(coord.get("report_ids"), list) else [],
                        report_producers=report_producers,
                        task_ids=_base.clean_str_list(coord.get("task_ids"), unique=False, allowed=valid_board_ids),
                        registered_claim_ids={c["claim_id"] for c in claims if c.get("claim_id")},
                    )
                    if ran_local and self.research_repair_context is not None:
                        post_local = await self.bridge.status(limit=50)
                        if post_local.get("ok") and not (post_local.get("claims_summary") or {}).get("needs_research_repair"):
                            self.research_repair_context = None
                continue

            if action == "draft_and_verify":
                if (status.get("claims_summary") or {}).get("needs_research_repair"):
                    return await self._finish_partial("budget_exhausted_during_research_repair" if self.waves_used >= max_waves else "research_repair_unresolved_before_draft", rationale)
                if self.verify_rounds_used >= total_verify_cap:
                    return await self._finish_partial("verify_budget_exhausted", rationale)
                verify_out = await self._run_synthesis_and_verify()
                if verify_out["outcome"] == "completed":
                    return verify_out["result"]
                if verify_out["outcome"] == "research_repair":
                    if self.waves_used < max_waves:
                        self.research_repair_context = verify_out["feedback"]
                        continue
                    return await self._finish_partial("budget_exhausted_during_research_repair", str(verify_out["feedback"].get("rationale") or ""))
                return await self._finish_partial(str(verify_out.get("reason") or "verify_budget_exhausted"), str(verify_out.get("summary") or ""))

            return await self._finish_partial(f"unsupported_coordinator_action:{action}", rationale)


async def run_ponder_workflow(
    args: dict[str, Any],
    *,
    agent: Callable[..., Any],
    parallel: Callable[..., Any] | None = None,
    phase: Callable[[str], Any] | None = None,
    log: Callable[..., Any] | None = None,
    conversation_id: str = "wf",
    step_index: int = 0,
) -> dict[str, Any]:
    """Run the Ponder-Forge Controller-in-Loop state machine inside AGY `run_workflow`."""
    if not isinstance(args, dict):
        raise ValueError("Workflow args must be a JSON object")
    for required_key in ("kvasir_root", "project", "run_id"):
        if not args.get(required_key):
            raise ValueError(f"Missing required workflow arg: {required_key}")

    phase_fn, log_fn = phase or (lambda _name: None), log or (lambda *_items: None)
    kvasir_root = Path(str(args["kvasir_root"])).expanduser().resolve()
    project = Path(str(args["project"])).expanduser().resolve()
    run_id = str(args["run_id"]).strip()
    state_dir = Path(str(args.get("state_dir") or os.environ.get("DELPHI_HOME") or (project / ".kvasir" / "delphi"))).expanduser().resolve()
    python_bin = await _base.resolve_python_bin(args)

    with tempfile.TemporaryDirectory(prefix=f"ponder_wf_{run_id}_") as raw_tmp_dir:
        bridge = PonderCliBridge(kvasir_root=kvasir_root, project=project, run_id=run_id, state_dir=state_dir, tmp_dir=Path(raw_tmp_dir), python_bin=python_bin)
        initial_status = await bridge.status(limit=50)
        if not initial_status.get("ok"):
            raise RuntimeError(f"Initial status failed for run {run_id}: {initial_status.get('error')}")
        if initial_status.get("status") in {"completed", "partial"}:
            log_fn(f"Run {run_id} is already closed ({initial_status.get('status')}).")
            return {"ok": True, "run_id": run_id, "status": initial_status.get("status"), "already_closed": True, "final_file_path": initial_status.get("final_file_path"), "waves_used": 0, "verify_rounds_used": 0}
        config = _resolve_config(args, initial_status, state_dir, run_id)
        return await _PonderRunner(
            bridge=bridge,
            agent=agent,
            parallel=parallel,
            phase_fn=phase_fn,
            log_fn=log_fn,
            run_ctx=_extract_run_context(config["run_dir"], args),
            config=config,
            conversation_id=conversation_id,
            step_index=step_index,
        ).run(initial_status)
