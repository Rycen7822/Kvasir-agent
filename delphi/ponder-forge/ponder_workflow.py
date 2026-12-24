"""Stdlib-only AGY run_workflow Controller-in-Loop supervisor for Delphi Ponder-Forge.

Loaded by `ponder_workflow.wf` inside Antigravity's isolated `run_workflow`
runtime (and directly importable as standard Python for deterministic tests).
Uses ONLY Python standard library modules, loads `delphi/_workflow_base.py` via
`importlib.util.spec_from_file_location`, and invokes `delphi/cli.py
--state-dir <project>/.kvasir/delphi call --json-file ...` via async subprocess.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable
import uuid


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    candidates: list[Path] = []
    here = Path(__file__).resolve()
    if len(here.parents) >= 2:
        candidates.append(here.parents[1] / "_workflow_base.py")
    env_root = os.environ.get("KVASIR_SOURCE_ROOT", "").strip()
    if env_root:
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
_RESOLUTIONS = frozenset({"open", "in_progress", "resolved", "cancelled"})
_SUBSTANTIVE_EVIDENCE_KINDS = frozenset({"analytical", "verified_code", "empirical", "retrieved"})
_EVIDENCE_KINDS = _SUBSTANTIVE_EVIDENCE_KINDS | frozenset({"format_contract", "meta_speculation"})
_REPORT_OUTCOMES = frozenset({"supported", "refuted", "inconclusive", "not_tested"})
_FINDING_SCOPES = frozenset({"record", "application", "draft"})
_FINDING_SEVERITIES = frozenset({"error", "gap", "uncertain", "note"})
_VERDICTS = frozenset({"pass", "revise", "inconclusive"})
_REPAIR_KINDS = frozenset({"none", "presentation", "research"})
_CONFIRMATION_STATUSES = frozenset({"confirmed", "needs_correction"})
_BLOCKED_TRUST_STATES = frozenset({"revoked", "suspended", "stale_dependency"})
_FORBIDDEN_CLAIM_TRUST_FIELDS = frozenset({
    "current_trust",
    "satisfaction",
    "derived_status",
    "blocked_by",
    "laundered_from",
    "distinct_origin_count",
    "supporter_report_count",
    "single_origin_echo_risk",
})

_VERDICT_STRICTNESS = {"pass": 0, "inconclusive": 1, "revise": 2}
_REPAIR_STRICTNESS = {"none": 0, "presentation": 1, "research": 2}
_GOAL_LINE_RE = re.compile(r"^Original question:\s*(.+)$", re.MULTILINE)
_PROFILE_LINE_RE = re.compile(r"^Profile:\s*(.+)$", re.MULTILINE)
_CONSTRAINTS_LINE_RE = re.compile(r"^Constraints:\s*(.+)$", re.MULTILINE)

_BOARD_TASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "description": {"type": "string"},
        "owners": {"type": "array", "items": {"type": "string"}},
        "replace_owners": {"type": "boolean"},
        "resolution": {"type": "string", "enum": ["open", "in_progress", "resolved", "cancelled"]},
        "notes": {"type": "string"},
    },
}

PLANNER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "minItems": 1,
            "maxItems": 15,
            "items": _BOARD_TASK_SCHEMA,
        },
        "rationale": {"type": "string"},
    },
    "required": ["tasks"],
}

COORDINATOR_ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["dispatch_wave", "local_verify", "draft_and_verify", "partial_finish"],
        },
        "rationale": {"type": "string"},
        "board_updates": {
            "type": "array",
            "items": _BOARD_TASK_SCHEMA,
        },
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string"},
                    "system_prompt": {"type": "string"},
                    "prompt": {"type": "string"},
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["agent", "prompt"],
            },
        },
        "conflict": {"type": "string"},
        "report_ids": {"type": "array", "items": {"type": "string"}},
        "task_ids": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["action"],
}

_EXTRACTED_CLAIM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claim_id": {"type": "string"},
        "statement": {"type": "string"},
        "evidence_kind": {
            "type": "string",
            "enum": ["analytical", "verified_code", "empirical", "retrieved", "format_contract", "meta_speculation"],
        },
        "scope": {"type": "string"},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "supporting_report_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_origins": {"type": "array", "items": {"type": "string"}},
        "board_task_id": {"type": "string"},
        "depends_on": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["claim_id", "statement"],
}

WORKER_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "body": {"type": "string"},
        "title": {"type": "string"},
        "confidence": {"type": "number"},
        "evidence_kind": {
            "type": "string",
            "enum": ["analytical", "verified_code", "empirical", "retrieved", "format_contract", "meta_speculation"],
        },
        "outcome": {"type": "string", "enum": ["supported", "refuted", "inconclusive", "not_tested"]},
        "evidence_origins": {"type": "array", "items": {"type": "string"}},
        "claims_extracted": {"type": "array", "items": _EXTRACTED_CLAIM_SCHEMA},
    },
    "required": ["summary"],
}

SYNTHESIZER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "draft_markdown": {"type": "string"},
        "claim_map": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim_id": {"type": "string"},
                    "location": {"type": "string"},
                    "report_id": {"type": "string"},
                    "statement": {"type": "string"},
                    "evidence_kind": {"type": "string"},
                },
                "required": ["claim_id", "location"],
            },
        },
        "editorial_gaps": {"type": "array", "items": {"type": "string"}},
        "embedded_receipts": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["summary"],
}

_FINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": {"type": "string", "enum": ["record", "application", "draft"]},
        "severity": {"type": "string", "enum": ["error", "gap", "uncertain", "note"]},
        "target_claim_id": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["scope", "severity", "reason"],
}

VERIFIER_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "revise", "inconclusive"]},
        "repair_kind": {"type": "string", "enum": ["none", "presentation", "research"]},
        "rationale": {"type": "string"},
        "findings": {"type": "array", "items": _FINDING_SCHEMA},
        "confirmed_claim_ids": {"type": "array", "items": {"type": "string"}},
        "body": {"type": "string"},
    },
    "required": ["verdict", "repair_kind", "rationale"],
}

CHECK_REPORT_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "confirmation_status": {"type": "string", "enum": ["confirmed", "needs_correction"]},
        "verdict": {"type": "string", "enum": ["pass", "revise", "inconclusive"]},
        "repair_kind": {"type": "string", "enum": ["none", "presentation", "research"]},
        "rationale": {"type": "string"},
        "findings": {"type": "array", "items": _FINDING_SCHEMA},
        "confirmed_claim_ids": {"type": "array", "items": {"type": "string"}},
        "body": {"type": "string"},
    },
    "required": ["confirmation_status", "verdict", "repair_kind", "rationale"],
}


class PonderCliBridge(_base.SubprocessJsonBridge):
    """Async subprocess bridge invoking `delphi/cli.py --state-dir ... call --json-file ...`."""

    def __init__(
        self,
        *,
        kvasir_root: Path,
        project: Path,
        run_id: str,
        state_dir: Path,
        tmp_dir: Path,
        python_bin: str = sys.executable,
        default_timeout: float = 120.0,
    ) -> None:
        super().__init__(python_bin=python_bin, default_timeout=default_timeout)
        self.kvasir_root = kvasir_root
        self.cli_path = kvasir_root / "delphi" / "cli.py"
        self.project = project
        self.run_id = run_id
        self.state_dir = state_dir
        self.tmp_dir = tmp_dir
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    async def call(
        self,
        action: str,
        *,
        payload: dict[str, Any] | None = None,
        request_id: str | None = None,
        timeout: float | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {
            "project": str(self.project),
            "workflow": "ponder_forge",
            "action": action,
            "run_id": self.run_id,
        }
        for key, value in fields.items():
            if value is not None:
                req[key] = value
        if action in _ACTIONS_REQUIRING_REQUEST_ID:
            req["request_id"] = request_id or f"wf_{uuid.uuid4().hex}"
        elif request_id is not None and action == "collect":
            req["request_id"] = request_id

        call_file = self.tmp_dir / f"call_{uuid.uuid4().hex}.json"
        input_file: Path | None = None
        try:
            if payload is not None:
                input_file = self.tmp_dir / f"input_{uuid.uuid4().hex}.json"
                input_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                req["input_path"] = str(input_file)
            call_file.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
            return await self.exec_python(
                self.cli_path,
                ["--state-dir", str(self.state_dir), "call", "--json-file", str(call_file)],
                timeout=timeout,
            )
        finally:
            call_file.unlink(missing_ok=True)
            if input_file is not None:
                input_file.unlink(missing_ok=True)

    async def status(self, *, limit: int = 50, task_id: str | None = None) -> dict[str, Any]:
        return await self.call("status", limit=limit, task_id=task_id)

    async def plan(self, tasks: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.call("plan", payload={"tasks": tasks})

    async def prepare(self, tasks: list[dict[str, Any]], *, request_id: str | None = None) -> dict[str, Any]:
        return await self.call("prepare", payload={"tasks": tasks}, request_id=request_id)

    async def record(
        self,
        task_id: str,
        status: str,
        *,
        host_agent_id: str | None = None,
    ) -> dict[str, Any]:
        extra = {"host_agent_id": host_agent_id} if status == "started" and host_agent_id else {}
        return await self.call("record", task_id=task_id, status=status, **extra)

    async def collect_receipts(self, receipt_paths: list[str]) -> dict[str, Any]:
        return await self.call("collect", receipt_paths=receipt_paths)

    async def collect_single(
        self,
        task_id: str,
        file_path: str | Path,
        *,
        metadata: dict[str, Any] | None = None,
        status: str = "finished",
    ) -> dict[str, Any]:
        return await self.call(
            "collect",
            task_id=task_id,
            file_path=str(file_path),
            status=status,
            payload=metadata if metadata else None,
        )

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
        payload: dict[str, Any] = {}
        if status == "partial":
            payload["reason"] = reason.strip() or "partial_completion"
        if claim_map:
            payload["claim_map"] = claim_map
        if editorial_gaps:
            payload["editorial_gaps"] = editorial_gaps
        if embedded_receipts:
            payload["embedded_receipts"] = embedded_receipts
        return await self.call(
            "finish",
            file_path=str(file_path),
            status=status,
            payload=payload or None,
        )


def _positive_int(value: Any, default: int, label: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _resolve_model_tiers(raw: Any) -> dict[str, str]:
    tiers = dict(DEFAULT_MODEL_TIERS)
    if isinstance(raw, dict):
        for role_key, tier_val in raw.items():
            if isinstance(role_key, str) and isinstance(tier_val, str) and tier_val.strip():
                tiers[role_key.strip()] = tier_val.strip()
    tiers.setdefault("planner", tiers["coordinator"])
    tiers.setdefault("synthesizer", tiers["coordinator"])
    return tiers


def _resolve_config(
    args: dict[str, Any],
    initial_status: dict[str, Any],
    state_dir: Path,
    run_id: str,
) -> dict[str, Any]:
    raw_effort = str(args.get("effort") or initial_status.get("effort") or "max").strip().lower()
    effort = raw_effort if raw_effort in {"high", "max"} else "max"
    max_waves = _positive_int(args.get("max_waves"), DEFAULT_MAX_WAVES[effort], "max_waves")
    max_verify_rounds = _positive_int(
        args.get("max_verify_rounds"),
        DEFAULT_MAX_VERIFY_ROUNDS,
        "max_verify_rounds",
    )
    raw_stage2 = args.get("enable_stage2_check_report")
    if raw_stage2 is None:
        enable_stage2 = effort == "max"
    elif isinstance(raw_stage2, bool):
        enable_stage2 = raw_stage2
    else:
        raise ValueError("enable_stage2_check_report must be a boolean")
    model_tiers = _resolve_model_tiers(args.get("model_tiers"))
    history_path = initial_status.get("history_index_path")
    run_dir = (
        Path(str(history_path)).expanduser().resolve().parent
        if isinstance(history_path, str) and history_path.strip()
        else (state_dir / "ponder_forge" / "runs" / run_id).resolve()
    )
    draft_path = (
        Path(str(args["draft_path"])).expanduser().resolve()
        if args.get("draft_path")
        else (run_dir / "draft.md").resolve()
    )
    return {
        "effort": effort,
        "max_waves": max_waves,
        "max_verify_rounds": max_verify_rounds,
        "enable_stage2_check_report": enable_stage2,
        "model_tiers": model_tiers,
        "run_dir": run_dir,
        "draft_path": draft_path,
    }


def _extract_run_context(run_dir: Path, args: dict[str, Any]) -> dict[str, str]:
    controller_path = run_dir / "controller.md"
    goal = str(args.get("goal") or "").strip()
    profile = ""
    constraints = ""
    if controller_path.is_file():
        text = controller_path.read_text(encoding="utf-8", errors="replace")
        if not goal:
            match = _GOAL_LINE_RE.search(text)
            if match:
                goal = match.group(1).strip()
        pmatch = _PROFILE_LINE_RE.search(text)
        if pmatch:
            profile = pmatch.group(1).strip()
        cmatch = _CONSTRAINTS_LINE_RE.search(text)
        if cmatch:
            constraints = cmatch.group(1).strip()
    return {
        "goal": goal or "(inspect controller.md for original question)",
        "profile": profile,
        "constraints": constraints,
        "controller_path": str(controller_path) if controller_path.is_file() else "",
    }


def _load_full_board_and_claims(
    status: dict[str, Any],
    run_dir: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    history = _base.load_index_json(status.get("history_index_path"))
    raw_board = history.get("task_board")
    task_board = raw_board if isinstance(raw_board, list) else list(status.get("task_board") or [])
    claims_path = run_dir / "claims.json"
    claims: list[dict[str, Any]] = []
    if claims_path.is_file():
        try:
            loaded = json.loads(claims_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                claims = [item for item in loaded if isinstance(item, dict)]
        except (OSError, ValueError):
            claims = []
    return task_board, claims


def _normalize_board_updates(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        if isinstance(item.get("id"), str) and item["id"].strip():
            entry["id"] = item["id"].strip()
        if isinstance(item.get("description"), str) and item["description"].strip():
            entry["description"] = item["description"].strip()
        if not entry.get("id") and not entry.get("description"):
            continue
        if isinstance(item.get("owners"), list):
            owners = [x.strip() for x in item["owners"] if isinstance(x, str) and x.strip()]
            if owners:
                entry["owners"] = list(dict.fromkeys(owners))
        if isinstance(item.get("replace_owners"), bool):
            entry["replace_owners"] = item["replace_owners"]
        res = item.get("resolution")
        if isinstance(res, str) and res.strip() in _RESOLUTIONS:
            entry["resolution"] = res.strip()
        if isinstance(item.get("notes"), str):
            entry["notes"] = item["notes"]
        cleaned.append(entry)
    return cleaned


def _normalize_claims(
    raw_claims: Any,
    *,
    default_report_id: str | None,
    default_board_task_id: str | None,
    default_origins: list[str],
    valid_board_ids: set[str],
    valid_report_ids: set[str],
) -> list[dict[str, Any]]:
    if not isinstance(raw_claims, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_claims:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("claim_id") or "").strip()
        statement = str(item.get("statement") or "").strip()
        if not cid or not statement or cid in seen:
            continue
        seen.add(cid)
        ek = str(item.get("evidence_kind") or "analytical").strip()
        if ek not in _EVIDENCE_KINDS:
            ek = "analytical"
        record: dict[str, Any] = {
            "claim_id": cid,
            "statement": statement,
            "evidence_kind": ek,
        }
        if isinstance(item.get("scope"), str) and item["scope"].strip():
            record["scope"] = item["scope"].strip()
        if isinstance(item.get("assumptions"), list):
            assumptions = [x.strip() for x in item["assumptions"] if isinstance(x, str) and x.strip()]
            if assumptions:
                record["assumptions"] = assumptions
        rid = item.get("report_id") or default_report_id
        if isinstance(rid, str) and rid in valid_report_ids:
            record["report_id"] = rid
        if isinstance(item.get("supporting_report_ids"), list):
            sup = [r for r in item["supporting_report_ids"] if isinstance(r, str) and r in valid_report_ids]
            if sup:
                record["supporting_report_ids"] = list(dict.fromkeys(sup))
        origins_raw = item.get("evidence_origins")
        if isinstance(origins_raw, list):
            origins = [o.strip() for o in origins_raw if isinstance(o, str) and o.strip()]
        else:
            origins = list(default_origins)
        if origins:
            record["evidence_origins"] = list(dict.fromkeys(origins))
        btid = item.get("board_task_id") or default_board_task_id
        if isinstance(btid, str) and btid in valid_board_ids:
            record["board_task_id"] = btid
        if isinstance(item.get("depends_on"), list):
            deps = [d.strip() for d in item["depends_on"] if isinstance(d, str) and d.strip() and d.strip() != cid]
            if deps:
                record["depends_on"] = list(dict.fromkeys(deps))
        for forbidden in _FORBIDDEN_CLAIM_TRUST_FIELDS:
            record.pop(forbidden, None)
        out.append(record)
    return out


def _extract_worker_metadata(output: dict[str, Any]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if isinstance(output.get("title"), str) and output["title"].strip():
        meta["title"] = output["title"].strip()[:160]
    conf = output.get("confidence")
    if isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0.0 <= float(conf) <= 1.0:
        meta["confidence"] = float(conf)
    ek = output.get("evidence_kind")
    if isinstance(ek, str) and ek in _EVIDENCE_KINDS:
        meta["evidence_kind"] = ek
    outcome = output.get("outcome")
    if isinstance(outcome, str) and outcome in _REPORT_OUTCOMES:
        meta["outcome"] = outcome
    origins_raw = output.get("evidence_origins")
    if isinstance(origins_raw, list):
        origins = [o.strip() for o in origins_raw if isinstance(o, str) and o.strip()]
        if origins:
            meta["origins"] = list(dict.fromkeys(origins))
    return meta


def _render_verifier_fallback_markdown(result: dict[str, Any], *, mode: str) -> str:
    body = str(result.get("body") or "").strip()
    if body:
        return body
    lines = [f"# Verification Report ({mode})"]
    if mode == "check_report" and result.get("confirmation_status"):
        lines.append(f"- **Confirmation Status**: `{result['confirmation_status']}`")
    if result.get("verdict"):
        lines.append(f"- **Verdict**: `{result['verdict']}`")
    if result.get("repair_kind"):
        lines.append(f"- **Repair Kind**: `{result['repair_kind']}`")
    findings = result.get("findings") if isinstance(result.get("findings"), list) else []
    if findings:
        lines.append("- **Scope-Tagged Findings**:")
        for item in findings:
            if not isinstance(item, dict):
                continue
            scope = item.get("scope", "draft")
            sev = item.get("severity", "note")
            target = item.get("target_claim_id")
            reason = str(item.get("reason") or "").strip()
            if not reason:
                continue
            target_part = f" [{target}]" if target else ""
            lines.append(f"  - [{scope}] ({sev}){target_part}: {reason}")
    else:
        lines.append("- **Scope-Tagged Findings**: none")
    confirmed = result.get("confirmed_claim_ids") if isinstance(result.get("confirmed_claim_ids"), list) else []
    if confirmed:
        lines.append(f"- **Confirmed Claim IDs**: {', '.join(str(c) for c in confirmed)}")
    rationale = str(result.get("rationale") or "").strip()
    if rationale:
        lines.append(f"- **Justification**: {rationale}")
    return "\n".join(lines) + "\n"


def _normalize_finding_list(raw_findings: Any, registered_claim_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_findings, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None, str]] = set()
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        scope = str(item.get("scope") or "draft").strip().lower()
        if scope not in _FINDING_SCOPES:
            scope = "draft"
        severity = str(item.get("severity") or "error").strip().lower()
        if severity not in _FINDING_SEVERITIES:
            severity = "error"
        reason = str(item.get("reason") or "").strip()
        if not reason:
            continue
        target_raw = item.get("target_claim_id")
        target = str(target_raw).strip() if isinstance(target_raw, str) and target_raw.strip() else None
        if target is not None and target not in registered_claim_ids:
            target = None
        if scope == "record" and severity in {"error", "gap"} and target is None:
            scope = "draft"
        sig = (scope, severity, target, reason)
        if sig in seen:
            continue
        seen.add(sig)
        entry: dict[str, Any] = {"scope": scope, "severity": severity, "reason": reason}
        if target is not None:
            entry["target_claim_id"] = target
        cleaned.append(entry)
    return cleaned


def _reconcile_verdict(
    structured: dict[str, Any],
    parsed_suggestion: dict[str, Any] | None,
    *,
    mode: str,
    registered_claim_ids: set[str],
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    verdict = str(structured.get("verdict") or "").strip().lower()
    if verdict not in _VERDICTS:
        verdict = "revise"
    repair_kind = str(structured.get("repair_kind") or "").strip().lower()
    if repair_kind not in _REPAIR_KINDS:
        repair_kind = "presentation" if verdict == "revise" else "none"
    rationale = str(structured.get("rationale") or "").strip() or f"{mode} verifier summary"

    findings = _normalize_finding_list(structured.get("findings"), registered_claim_ids)
    confirmed_raw = structured.get("confirmed_claim_ids") if isinstance(structured.get("confirmed_claim_ids"), list) else []
    confirmed = list(dict.fromkeys(
        str(c).strip() for c in confirmed_raw if isinstance(c, str) and c.strip() in registered_claim_ids
    ))

    conf_status: str | None = None
    if mode == "check_report":
        raw_cs = str(structured.get("confirmation_status") or "").strip().lower()
        conf_status = raw_cs if raw_cs in _CONFIRMATION_STATUSES else "needs_correction"

    if isinstance(parsed_suggestion, dict) and parsed_suggestion.get("parsed_ok"):
        p_verdict = parsed_suggestion.get("verdict")
        p_repair = parsed_suggestion.get("repair_kind")
        if p_verdict in _VERDICTS and _VERDICT_STRICTNESS[p_verdict] > _VERDICT_STRICTNESS[verdict]:
            warnings.append(f"cross_check_upgraded_verdict:{verdict}->{p_verdict}")
            verdict = p_verdict
        if p_repair in _REPAIR_KINDS and _REPAIR_STRICTNESS[p_repair] > _REPAIR_STRICTNESS[repair_kind]:
            warnings.append(f"cross_check_upgraded_repair_kind:{repair_kind}->{p_repair}")
            repair_kind = p_repair
        if mode == "check_report":
            p_cs = parsed_suggestion.get("confirmation_status")
            if p_cs == "needs_correction" and conf_status != "needs_correction":
                warnings.append("cross_check_upgraded_confirmation_status:confirmed->needs_correction")
                conf_status = "needs_correction"
        p_findings = _normalize_finding_list(parsed_suggestion.get("findings"), registered_claim_ids)
        if p_findings:
            existing_sigs = {
                (f["scope"], f["severity"], f.get("target_claim_id"), f["reason"])
                for f in findings
            }
            for pf in p_findings:
                sig = (pf["scope"], pf["severity"], pf.get("target_claim_id"), pf["reason"])
                if sig not in existing_sigs and pf["severity"] in {"error", "gap"}:
                    findings.append(pf)
                    existing_sigs.add(sig)
                    warnings.append("cross_check_added_blocking_finding")
        if not confirmed and isinstance(parsed_suggestion.get("confirmed_claim_ids"), list):
            confirmed = list(dict.fromkeys(
                str(c).strip()
                for c in parsed_suggestion["confirmed_claim_ids"]
                if isinstance(c, str) and c.strip() in registered_claim_ids
            ))

    revoked_ids = {
        f["target_claim_id"]
        for f in findings
        if f["scope"] == "record" and f["severity"] in {"error", "gap"} and f.get("target_claim_id")
    }
    confirmed = [cid for cid in confirmed if cid not in revoked_ids]
    blocking_findings = [f for f in findings if f["severity"] in {"error", "gap"}]

    if verdict == "pass" and (repair_kind != "none" or blocking_findings):
        warnings.append("fail_closed_pass_with_blocking_findings")
        verdict = "revise"
        if repair_kind not in {"presentation", "research"}:
            repair_kind = "research" if revoked_ids else "presentation"
    if verdict == "revise" and repair_kind not in {"presentation", "research"}:
        repair_kind = "research" if revoked_ids else "presentation"
    if verdict == "inconclusive" and repair_kind not in {"none", "research"}:
        repair_kind = "research" if blocking_findings else "none"
    if mode == "check_report" and conf_status == "confirmed" and blocking_findings:
        warnings.append("fail_closed_confirmed_with_blocking_findings")
        conf_status = "needs_correction"

    reconciled: dict[str, Any] = {
        "verdict": verdict,
        "repair_kind": repair_kind,
        "rationale": rationale,
        "findings": findings,
        "confirmed_claim_ids": confirmed,
    }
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
    blocked_claims = [c["claim_id"] for c in claims if c.get("current_trust") in _BLOCKED_TRUST_STATES]
    if not blocked_claims:
        blocked_states = [s for s in sorted(_BLOCKED_TRUST_STATES) if claim_counts.get(s, 0) > 0]
        if blocked_states:
            blocked_claims = blocked_states

    latest_final = stage1_verdict.get("latest_final_verdict") or cs.get("latest_final_verdict") or {
        "verdict": stage1_verdict.get("verdict"),
        "repair_kind": stage1_verdict.get("repair_kind"),
    }
    latest_conf = (
        stage2_verdict.get("latest_confirmation")
        if isinstance(stage2_verdict, dict) and stage2_verdict.get("latest_confirmation")
        else (
            {
                "confirmation_status": stage2_verdict.get("confirmation_status"),
                "verdict": stage2_verdict.get("verdict"),
                "repair_kind": stage2_verdict.get("repair_kind"),
            }
            if isinstance(stage2_verdict, dict)
            else None
        )
    )

    conf_needs_correction = bool(latest_conf and latest_conf.get("confirmation_status") == "needs_correction")
    effective_repair = (
        latest_conf.get("repair_kind")
        if conf_needs_correction and latest_conf
        else latest_final.get("repair_kind")
    )
    honest_inconclusive = bool(
        latest_final.get("verdict") == "inconclusive"
        and latest_final.get("repair_kind") == "none"
        and not conf_needs_correction
    )
    unverified_substantive = (
        []
        if honest_inconclusive
        else [
            c["claim_id"]
            for c in claims
            if c.get("current_trust") == "unverified"
            and c.get("evidence_kind") in _SUBSTANTIVE_EVIDENCE_KINDS
        ]
    )

    blockers: list[str] = []
    if pending_tasks:
        blockers.append(f"pending_board_tasks:{len(pending_tasks)}")
    if open_challenges_count > 0:
        blockers.append(f"open_challenges:{open_challenges_count}")
    if blocked_claims:
        blockers.append(f"blocked_claims:{','.join(blocked_claims)}")
    if needs_research_repair:
        blockers.append("needs_research_repair")
    if unverified_substantive:
        blockers.append(f"unverified_claims:{','.join(unverified_substantive)}")
    if conf_needs_correction:
        blockers.append("check_report_needs_correction")
    elif latest_final.get("verdict") == "revise":
        blockers.append(f"final_verdict_revise:{latest_final.get('repair_kind')}")
    elif latest_final.get("verdict") == "inconclusive" and latest_final.get("repair_kind") == "research":
        blockers.append("inconclusive_needs_research")

    if not blockers:
        route = "pass"
    elif (
        effective_repair == "research"
        or needs_research_repair
        or bool(blocked_claims)
        or open_challenges_count > 0
        or bool(pending_tasks)
    ):
        route = "research"
    else:
        route = "presentation"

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


def _compact_status_view(
    status: dict[str, Any],
    task_board: list[dict[str, Any]],
    claims: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "run_id": status.get("run_id"),
        "status": status.get("status"),
        "effort": status.get("effort"),
        "task_board": [
            {
                "id": t.get("id"),
                "description": str(t.get("description") or "")[:240],
                "resolution": t.get("resolution"),
                "owners": t.get("owners", []),
                "notes": str(t.get("notes") or "")[:200],
            }
            for t in task_board
        ],
        "claims_summary": status.get("claims_summary") or {},
        "claims": [
            {
                "claim_id": c.get("claim_id"),
                "statement": str(c.get("statement") or "")[:240],
                "evidence_kind": c.get("evidence_kind"),
                "current_trust": c.get("current_trust"),
                "blocked_by": c.get("blocked_by", []),
                "single_origin_echo_risk": c.get("single_origin_echo_risk", False),
            }
            for c in claims[:50]
        ],
        "echo_summary": status.get("echo_summary") or {},
        "reports": [
            {
                "report_id": r.get("report_id"),
                "task_id": r.get("task_id"),
                "role": r.get("role"),
                "title": r.get("title"),
                "file_path": r.get("file_path"),
            }
            for r in (status.get("reports") or [])
        ],
    }


def _build_partial_markdown(
    run_ctx: dict[str, str],
    status: dict[str, Any],
    task_board: list[dict[str, Any]],
    *,
    reason: str,
    summary: str = "",
) -> str:
    lines = [
        "# Partial Research Summary",
        "",
        f"**Original question**: {run_ctx['goal']}",
        f"**Stop reason**: {reason}",
        "",
    ]
    if summary.strip():
        lines.extend(["## Coordinator Summary", summary.strip(), ""])
    lines.append("## Task Board Snapshot")
    if task_board:
        for t in task_board:
            lines.append(f"- [{t.get('resolution', 'open')}] `{t.get('id', '')}` {t.get('description', '')}")
    else:
        lines.append("- No sub-questions planned.")
    reports = status.get("reports") or []
    lines.extend(["", "## Collected Reports"])
    if reports:
        for r in reports:
            lines.append(f"- `{r.get('report_id')}` ({r.get('role')}): {r.get('title')} — `{r.get('file_path')}`")
    else:
        lines.append("- No worker reports collected.")
    lines.extend([
        "",
        "## Claims & Echo Summary",
        "```json",
        json.dumps(
            {
                "claims_summary": status.get("claims_summary") or {},
                "echo_summary": status.get("echo_summary") or {},
            },
            ensure_ascii=False,
            indent=2,
        ),
        "```",
        "",
    ])
    return "\n".join(lines)


async def _run_parallel(
    parallel_fn: Callable[..., Any] | None,
    items: list[Any],
    fn: Callable[[Any], Any],
) -> list[Any]:
    if not items:
        return []
    if parallel_fn is not None:
        return list(await parallel_fn(items, fn))
    return list(await asyncio.gather(*(fn(item) for item in items)))


async def _collect_assignment(
    bridge: PonderCliBridge,
    assignment: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if metadata:
        res = await bridge.collect_single(
            assignment["task_id"],
            assignment["file_path"],
            metadata=metadata,
            status="finished",
        )
        return res
    batch = await bridge.collect_receipts([assignment["receipt_path"]])
    deliveries = batch.get("deliveries")
    if isinstance(deliveries, list) and deliveries:
        return deliveries[0]
    return batch


async def _run_planner(
    bridge: PonderCliBridge,
    *,
    agent: Callable[..., Any],
    run_ctx: dict[str, str],
    effort: str,
    model: str,
    log: Callable[..., Any],
) -> dict[str, Any]:
    prompt = (
        f"You are the Ponder-Forge Planner (effort={effort}).\n"
        f"Original question: {run_ctx['goal']}\n"
        + (f"Profile: {run_ctx['profile']}\n" if run_ctx["profile"] else "")
        + (f"Constraints: {run_ctx['constraints']}\n" if run_ctx["constraints"] else "")
        + (f"Controller policy file: {run_ctx['controller_path']}\n" if run_ctx["controller_path"] else "")
        + "\nDecompose the research question into concise, independent, verifiable sub-questions "
        "for the Ponder task board. Return structured JSON matching the schema."
    )
    handle = agent(
        prompt=prompt,
        schema=PLANNER_SCHEMA,
        role="Wave 0 Planner",
        type_name="self",
        workspace="inherit",
        model=model,
    )
    planned_raw = await _base.await_agent_handle(handle)
    tasks = _normalize_board_updates((planned_raw or {}).get("tasks") if isinstance(planned_raw, dict) else [])
    if not tasks:
        tasks = [{"description": run_ctx["goal"], "owners": [], "resolution": "open"}]
    res = await bridge.plan(tasks)
    if not res.get("ok"):
        raise RuntimeError(f"Wave 0 plan failed: {res.get('error')}")
    log(f"Wave 0 planned {len(res.get('task_board') or tasks)} board task(s).")
    return res


async def _run_coordinator(
    *,
    agent: Callable[..., Any],
    run_ctx: dict[str, str],
    compact_status: dict[str, Any],
    waves_used: int,
    max_waves: int,
    effort: str,
    model: str,
    research_repair_context: dict[str, Any] | None,
) -> dict[str, Any]:
    waves_remaining = max(0, max_waves - waves_used)
    repair_block = ""
    if research_repair_context:
        repair_block = (
            "\n# MANDATORY RESEARCH REPAIR CONTEXT (DO NOT PROSE-PATCH)\n"
            + json.dumps(research_repair_context, ensure_ascii=False, indent=2)
            + "\nYou must dispatch targeted research (`dispatch_wave`) or conflict arbitration (`local_verify`) "
            "to resolve the failing claims/gaps before entering `draft_and_verify`.\n"
        )
    budget_note = (
        f"Wave budget: {waves_used}/{max_waves} used ({waves_remaining} remaining). "
        + (
            "No research waves remain; choose `draft_and_verify` if evidence is sufficient or `partial_finish` otherwise."
            if waves_remaining == 0
            else "You may choose `dispatch_wave`, `local_verify`, `draft_and_verify`, or `partial_finish`."
        )
    )
    prompt = (
        f"You are the fresh Ponder-Forge Coordinator (effort={effort}).\n"
        f"Original question: {run_ctx['goal']}\n"
        + (f"Constraints: {run_ctx['constraints']}\n" if run_ctx["constraints"] else "")
        + (f"Controller policy file: {run_ctx['controller_path']}\n" if run_ctx["controller_path"] else "")
        + f"{budget_note}\n"
        + "Anti-echo rule: count distinct primary origins, never worker headcount; "
        "follow-up waves automatically receive the Already-Held Sources Manifest; "
        "mark resolved board questions via `board_updates` before `draft_and_verify`.\n"
        + repair_block
        + "\n# Compact Run Status\n"
        + json.dumps(compact_status, ensure_ascii=False, indent=2)
        + "\n\nReturn the next structured coordinator action."
    )
    handle = agent(
        prompt=prompt,
        schema=COORDINATOR_ACTION_SCHEMA,
        role=f"Coordinator (W{waves_used + 1})",
        type_name="self",
        workspace="inherit",
        model=model,
    )
    out = await _base.await_agent_handle(handle)
    return out if isinstance(out, dict) else {"action": "partial_finish", "reason": "invalid_coordinator_output"}


async def _run_dispatch_wave(
    bridge: PonderCliBridge,
    *,
    agent: Callable[..., Any],
    parallel: Callable[..., Any] | None,
    tasks_raw: list[dict[str, Any]],
    wave_index: int,
    worker_model: str,
    conversation_id: str,
    step_index: int,
    valid_board_ids: set[str],
    log: Callable[..., Any],
) -> dict[str, Any]:
    prepared_tasks: list[dict[str, Any]] = []
    seen_agents: set[str] = set()
    for item in tasks_raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("agent") or "").strip()
        prompt_text = str(item.get("prompt") or "").strip()
        if not name or not prompt_text or name in seen_agents:
            continue
        seen_agents.add(name)
        tids = [t for t in (item.get("task_ids") or []) if isinstance(t, str) and t in valid_board_ids]
        prepared_tasks.append({
            "agent": name,
            "system_prompt": str(item.get("system_prompt") or ""),
            "prompt": prompt_text,
            "task_ids": tids,
        })
    if not prepared_tasks:
        return {"ok": False, "error": "dispatch_wave contained no valid tasks", "collected": [], "claims_registered": []}

    prep = await bridge.prepare(prepared_tasks)
    if not prep.get("ok"):
        raise RuntimeError(f"Wave {wave_index} prepare failed: {prep.get('error')}")
    assignments = list(prep.get("assignments") or [])

    async def _run_worker(assignment: dict[str, Any]) -> dict[str, Any]:
        worker_prompt = (
            assignment["instructions"]
            + "\n\n# Structured Return\n"
            "Write your complete report to the assigned output file path above. "
            "Return JSON with a concise `summary`, optional `body` (fallback if file writing failed), "
            "optional `evidence_kind`, `outcome`, `confidence`, `evidence_origins`, and `claims_extracted` "
            "(never include service-derived trust fields)."
        )
        handle = agent(
            prompt=worker_prompt,
            schema=WORKER_RESULT_SCHEMA,
            role=f"W{wave_index} {assignment['agent']}",
            type_name="self",
            workspace="inherit",
            model=worker_model,
        )
        try:
            output = await _base.await_agent_handle(handle)
            return {
                "ok": True,
                "output": output if isinstance(output, dict) else {"summary": str(output)},
                "conversation_id": getattr(handle, "conversation_id", None),
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc)[:400],
                "conversation_id": getattr(handle, "conversation_id", None),
            }

    outcomes = await _run_parallel(parallel, assignments, _run_worker)

    collected: list[dict[str, Any]] = []
    pending_claims: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for assignment, outcome in zip(assignments, outcomes):
        task_id = assignment["task_id"]
        out_path = Path(assignment["file_path"])
        conv_id = outcome.get("conversation_id") or f"{conversation_id}:{step_index}:{task_id}"

        if not outcome.get("ok"):
            await bridge.record(task_id, "cancelled")
            log(f"Wave {wave_index} worker {assignment['agent']} failed: {outcome.get('error')}")
            continue

        await bridge.record(task_id, "started", host_agent_id=f"wf:{conv_id}")
        output = outcome["output"]
        existing_text = out_path.read_text(encoding="utf-8", errors="replace").strip() if out_path.is_file() else ""
        if not existing_text:
            fallback_body = str(output.get("body") or output.get("summary") or "").strip()
            if fallback_body:
                _base.atomic_write_text(out_path, fallback_body + "\n")
            else:
                await bridge.record(task_id, "cancelled")
                log(f"Wave {wave_index} worker {assignment['agent']} produced empty output; cancelled.")
                continue

        meta = _extract_worker_metadata(output)
        delivery = await _collect_assignment(bridge, assignment, meta or None)
        if not delivery.get("ok"):
            log(f"Wave {wave_index} collect failed for {assignment['agent']}: {delivery.get('error')}")
            continue
        collected.append(delivery)
        if isinstance(output.get("claims_extracted"), list) and output["claims_extracted"]:
            pending_claims.append((assignment, output, delivery))

    claims_registered: list[str] = []
    if pending_claims:
        refreshed = await bridge.status(limit=50)
        valid_report_ids = {r["report_id"] for r in (refreshed.get("reports") or []) if r.get("report_id")}
        for delivery in collected:
            if delivery.get("report_id"):
                valid_report_ids.add(delivery["report_id"])
        for assignment, output, delivery in pending_claims:
            default_btid = assignment["task_ids"][0] if len(assignment.get("task_ids") or []) == 1 else None
            default_origins = [
                o.strip()
                for o in (output.get("evidence_origins") or [])
                if isinstance(o, str) and o.strip()
            ]
            normalized = _normalize_claims(
                output.get("claims_extracted"),
                default_report_id=delivery.get("report_id"),
                default_board_task_id=default_btid,
                default_origins=default_origins,
                valid_board_ids=valid_board_ids,
                valid_report_ids=valid_report_ids,
            )
            if not normalized:
                continue
            reg = await bridge.update({"op": "register_claims", "claims": normalized})
            if reg.get("ok"):
                claims_registered.extend(reg.get("registered") or [])
            else:
                log(f"Wave {wave_index} register_claims warning for {assignment['agent']}: {reg.get('error')}")

    log(
        f"Wave {wave_index} collected {len(collected)}/{len(assignments)} report(s), "
        f"registered {len(claims_registered)} claim(s)."
    )
    return {"ok": True, "collected": collected, "claims_registered": claims_registered}


async def _run_local_verify(
    bridge: PonderCliBridge,
    *,
    agent: Callable[..., Any],
    conflict: str,
    report_ids: list[str],
    task_ids: list[str],
    wave_index: int,
    local_verifier_model: str,
    conversation_id: str,
    step_index: int,
    registered_claim_ids: set[str],
    log: Callable[..., Any],
) -> dict[str, Any]:
    ver_payload: dict[str, Any] = {
        "mode": "local",
        "conflict": conflict.strip(),
        "report_ids": list(dict.fromkeys(r for r in report_ids if isinstance(r, str) and r.strip())),
    }
    if task_ids:
        ver_payload["task_ids"] = task_ids
    prep = await bridge.verify(ver_payload)
    if not prep.get("ok"):
        raise RuntimeError(f"Wave {wave_index} local verify prepare failed: {prep.get('error')}")
    assignment = prep["assignments"][0]
    prompt = (
        assignment["instructions"]
        + "\n\n# Strict Firewall & Structured Output\n"
        "Judge strictly from the frozen reports supplied above and primary sources (no peer exchange, no scratchpads). "
        "Write your complete arbitration report to the assigned output file path and return JSON matching the schema."
    )
    handle = agent(
        prompt=prompt,
        schema=VERIFIER_RESULT_SCHEMA,
        role=f"W{wave_index} Local Verifier",
        type_name="self",
        workspace="inherit",
        model=local_verifier_model,
    )
    output = await _base.await_agent_handle(handle)
    if not isinstance(output, dict):
        output = {"verdict": "inconclusive", "repair_kind": "none", "rationale": str(output)}
    conv_id = getattr(handle, "conversation_id", None) or f"{conversation_id}:{step_index}:{assignment['task_id']}"
    await bridge.record(assignment["task_id"], "started", host_agent_id=f"wf:{conv_id}")

    out_path = Path(assignment["file_path"])
    if not out_path.is_file() or not out_path.read_text(encoding="utf-8", errors="replace").strip():
        _base.atomic_write_text(out_path, _render_verifier_fallback_markdown(output, mode="local"))

    delivery = await _collect_assignment(bridge, assignment)
    if not delivery.get("ok"):
        raise RuntimeError(f"Wave {wave_index} local verify collect failed: {delivery.get('error')}")

    verdict_recorded = None
    if output.get("verdict") in _VERDICTS:
        reconciled, warnings = _reconcile_verdict(
            output,
            delivery.get("parsed_verdict_suggestion"),
            mode="local",
            registered_claim_ids=registered_claim_ids,
        )
        for w in warnings:
            log(f"Wave {wave_index} local_verifier cross-check: {w}")
        v_res = await bridge.update({
            "op": "record_verdict",
            "verifier_mode": "local",
            "verifier_task_id": assignment["task_id"],
            "target_report_ids": ver_payload["report_ids"],
            **reconciled,
        })
        if v_res.get("ok"):
            verdict_recorded = v_res
    log(f"Wave {wave_index} local_verify collected report {delivery.get('report_id')}.")
    return {"ok": True, "delivery": delivery, "verdict": verdict_recorded}


async def _run_single_verifier_stage(
    bridge: PonderCliBridge,
    *,
    agent: Callable[..., Any],
    mode: str,
    verify_payload: dict[str, Any],
    role_title: str,
    model: str,
    schema: dict[str, Any],
    conversation_id: str,
    step_index: int,
    registered_claim_ids: set[str],
    confirmation_of: str | None,
    log: Callable[..., Any],
) -> dict[str, Any]:
    prep = await bridge.verify(verify_payload)
    if not prep.get("ok"):
        raise RuntimeError(f"verify(mode={mode}) failed: {prep.get('error')}")
    assignment = prep["assignments"][0]
    prompt = (
        assignment["instructions"]
        + "\n\n# Strict Verifier Firewall & Structured Output\n"
        "Judge strictly from the frozen draft/inputs supplied above. Write the complete Markdown report "
        "(including Verdict, Repair Kind, Scope-Tagged Findings, Confirmed Claim IDs"
        + (", Confirmation Status" if mode == "check_report" else "")
        + ") to the assigned output file path, and return matching structured JSON."
    )
    handle = agent(
        prompt=prompt,
        schema=schema,
        role=role_title,
        type_name="self",
        workspace="inherit",
        model=model,
    )
    output = await _base.await_agent_handle(handle)
    if not isinstance(output, dict):
        output = {"verdict": "revise", "repair_kind": "presentation", "rationale": str(output)}
    conv_id = getattr(handle, "conversation_id", None) or f"{conversation_id}:{step_index}:{assignment['task_id']}"
    await bridge.record(assignment["task_id"], "started", host_agent_id=f"wf:{conv_id}")

    out_path = Path(assignment["file_path"])
    if not out_path.is_file() or not out_path.read_text(encoding="utf-8", errors="replace").strip():
        _base.atomic_write_text(out_path, _render_verifier_fallback_markdown(output, mode=mode))

    delivery = await _collect_assignment(bridge, assignment)
    if not delivery.get("ok"):
        raise RuntimeError(f"collect failed for {mode} verifier: {delivery.get('error')}")

    reconciled, warnings = _reconcile_verdict(
        output,
        delivery.get("parsed_verdict_suggestion"),
        mode=mode,
        registered_claim_ids=registered_claim_ids,
    )
    for w in warnings:
        log(f"{role_title} cross-check warning: {w}")

    update_payload: dict[str, Any] = {
        "op": "record_verdict",
        "verifier_mode": mode,
        "verifier_task_id": assignment["task_id"],
        **reconciled,
    }
    if confirmation_of:
        update_payload["confirmation_of"] = confirmation_of

    verdict_res = await bridge.update(update_payload)
    if not verdict_res.get("ok"):
        raise RuntimeError(f"record_verdict(mode={mode}) failed: {verdict_res.get('error')}")
    return {
        "assignment": assignment,
        "delivery": delivery,
        "reconciled": reconciled,
        "verdict_res": verdict_res,
        "cross_check_warnings": warnings,
    }


def _filter_claim_map(
    raw_claim_map: Any,
    registered_claim_ids: set[str],
    valid_report_ids: set[str],
) -> list[dict[str, Any]] | None:
    if not isinstance(raw_claim_map, list):
        return None
    cleaned: list[dict[str, Any]] = []
    for row in raw_claim_map:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("claim_id") or "").strip()
        loc = str(row.get("location") or "").strip()
        if not cid or not loc:
            continue
        if cid in registered_claim_ids:
            cleaned.append({"claim_id": cid, "location": loc})
        elif isinstance(row.get("report_id"), str) and row["report_id"] in valid_report_ids:
            entry = {"claim_id": cid, "location": loc, "report_id": row["report_id"]}
            if isinstance(row.get("statement"), str):
                entry["statement"] = row["statement"]
            if isinstance(row.get("evidence_kind"), str) and row["evidence_kind"] in _EVIDENCE_KINDS:
                entry["evidence_kind"] = row["evidence_kind"]
            cleaned.append(entry)
    return cleaned or None


async def _finish_partial(
    bridge: PonderCliBridge,
    *,
    run_ctx: dict[str, str],
    draft_path: Path,
    run_dir: Path,
    reason: str,
    summary: str,
    waves_used: int,
    verify_rounds_used: int,
    verdict_history: list[dict[str, Any]],
    config: dict[str, Any],
    conversation_id: str,
    step_index: int,
    log: Callable[..., Any],
) -> dict[str, Any]:
    status = await bridge.status(limit=50)
    task_board, _ = _load_full_board_and_claims(status, run_dir)
    if not draft_path.is_file() or not draft_path.read_text(encoding="utf-8", errors="replace").strip():
        _base.atomic_write_text(
            draft_path,
            _build_partial_markdown(run_ctx, status, task_board, reason=reason, summary=summary),
        )
    fin = await bridge.finish(draft_path, status="partial", reason=reason)
    if not fin.get("ok"):
        raise RuntimeError(f"finish(partial) failed: {fin.get('error')}")
    log(f"Ponder workflow finished partial ({reason}); artifacts at {fin.get('artifact_paths', {}).get('final.md')}.")
    return {
        "ok": True,
        "run_id": bridge.run_id,
        "status": "partial",
        "reason": reason,
        "effort": config["effort"],
        "waves_used": waves_used,
        "verify_rounds_used": verify_rounds_used,
        "draft_path": str(draft_path),
        "final_file_path": (fin.get("artifact_paths") or {}).get("final.md"),
        "claim_map_path": fin.get("claim_map_path"),
        "claim_map_verification": fin.get("claim_map_verification"),
        "verdicts": verdict_history,
        "model_tiers": config["model_tiers"],
        "enable_stage2_check_report": config["enable_stage2_check_report"],
        "conversation_id": conversation_id,
        "step_index": step_index,
    }


async def _run_synthesis_and_verify(
    bridge: PonderCliBridge,
    *,
    agent: Callable[..., Any],
    phase_fn: Callable[[str], Any],
    run_ctx: dict[str, str],
    config: dict[str, Any],
    waves_used: int,
    verify_rounds_used: int,
    verdict_history: list[dict[str, Any]],
    conversation_id: str,
    step_index: int,
    log: Callable[..., Any],
) -> dict[str, Any]:
    draft_path: Path = config["draft_path"]
    run_dir: Path = config["run_dir"]
    model_tiers: dict[str, str] = config["model_tiers"]
    max_verify_rounds: int = config["max_verify_rounds"]
    enable_stage2: bool = config["enable_stage2_check_report"]
    presentation_feedback: dict[str, Any] | None = None

    for local_round in range(1, max_verify_rounds + 1):
        verify_rounds_used += 1
        phase_fn(f"Synthesis & Verify Round {verify_rounds_used}")
        status = await bridge.status(limit=50)
        task_board, claims = _load_full_board_and_claims(status, run_dir)
        compact = _compact_status_view(status, task_board, claims)
        registered_ids = {c["claim_id"] for c in claims if c.get("claim_id")}
        valid_report_ids = {r["report_id"] for r in (status.get("reports") or []) if r.get("report_id")}

        if presentation_feedback is None:
            synth_mode_note = (
                "Synthesize a complete, evidence-grounded Markdown answer into the draft path below.\n"
                "Anti-echo rules: collapse repeated shared-origin claims to weight 1; explicitly spotlight "
                "lone-origin evidence and counterexamples; state honest uncertainty/inconclusiveness where warranted."
            )
        else:
            synth_mode_note = (
                "PRESENTATION-ONLY REVISION: revise ONLY wording, citations, scoping, and claim mapping "
                "in the existing draft to address the verifier findings below. "
                "Do NOT invent new unverified facts or fabricate research.\n"
                + json.dumps(presentation_feedback, ensure_ascii=False, indent=2)
            )
        synth_prompt = (
            f"You are the Ponder-Forge Synthesizer (round {verify_rounds_used}, effort={config['effort']}).\n"
            f"Original question: {run_ctx['goal']}\n"
            + (f"Constraints: {run_ctx['constraints']}\n" if run_ctx["constraints"] else "")
            + f"Target draft file path: {draft_path}\n\n"
            + f"{synth_mode_note}\n\n"
            + "# Compact Status, Claims, Echo Summary & Report Paths\n"
            + json.dumps(compact, ensure_ascii=False, indent=2)
            + "\n\nWrite the complete draft to the target file path and return JSON with `summary` "
            "(and `draft_markdown` as fallback if file writing failed)."
        )
        before_draft_bytes = draft_path.read_bytes() if draft_path.is_file() else None
        synth_handle = agent(
            prompt=synth_prompt,
            schema=SYNTHESIZER_SCHEMA,
            role=f"V{verify_rounds_used} Synthesizer",
            type_name="self",
            workspace="inherit",
            model=model_tiers["synthesizer"],
        )
        synth_out = await _base.await_agent_handle(synth_handle)
        if not isinstance(synth_out, dict):
            synth_out = {"summary": str(synth_out), "draft_markdown": str(synth_out)}
        draft_markdown = str(synth_out.get("draft_markdown") or "").strip()
        fallback_draft = draft_markdown or str(synth_out.get("summary") or "").strip()
        after_draft_bytes = draft_path.read_bytes() if draft_path.is_file() else None
        if after_draft_bytes is None or not after_draft_bytes.strip():
            if not fallback_draft:
                raise RuntimeError("Synthesizer produced an empty draft")
            _base.atomic_write_text(draft_path, fallback_draft + "\n")
        elif after_draft_bytes == before_draft_bytes and draft_markdown:
            candidate_bytes = (draft_markdown + "\n").encode("utf-8")
            if candidate_bytes != before_draft_bytes:
                _base.atomic_write_text(draft_path, draft_markdown + "\n")

        stage1 = await _run_single_verifier_stage(
            bridge,
            agent=agent,
            mode="final",
            verify_payload={"mode": "final", "draft_path": str(draft_path)},
            role_title=f"V{verify_rounds_used} Final Verifier",
            model=model_tiers["final_verifier"],
            schema=VERIFIER_RESULT_SCHEMA,
            conversation_id=conversation_id,
            step_index=step_index,
            registered_claim_ids=registered_ids,
            confirmation_of=None,
            log=log,
        )
        s1_res = stage1["verdict_res"]
        verdict_history.append({
            "round": verify_rounds_used,
            "mode": "final",
            "verdict_id": s1_res.get("verdict_id"),
            "verdict": s1_res.get("verdict"),
            "repair_kind": s1_res.get("repair_kind"),
            "cross_check_warnings": stage1["cross_check_warnings"],
        })

        stage2 = None
        if enable_stage2:
            stage2 = await _run_single_verifier_stage(
                bridge,
                agent=agent,
                mode="check_report",
                verify_payload={
                    "mode": "check_report",
                    "draft_path": str(draft_path),
                    "first_report_id": stage1["delivery"]["report_id"],
                },
                role_title=f"V{verify_rounds_used} Report Checker",
                model=model_tiers["report_checker"],
                schema=CHECK_REPORT_RESULT_SCHEMA,
                conversation_id=conversation_id,
                step_index=step_index,
                registered_claim_ids=registered_ids,
                confirmation_of=s1_res["verdict_id"],
                log=log,
            )
            s2_res = stage2["verdict_res"]
            verdict_history.append({
                "round": verify_rounds_used,
                "mode": "check_report",
                "verdict_id": s2_res.get("verdict_id"),
                "confirmation_status": stage2["reconciled"].get("confirmation_status"),
                "verdict": s2_res.get("verdict"),
                "repair_kind": s2_res.get("repair_kind"),
                "cross_check_warnings": stage2["cross_check_warnings"],
            })

        post_status = await bridge.status(limit=50)
        post_board, post_claims = _load_full_board_and_claims(post_status, run_dir)
        gate = _evaluate_gate_routing(
            post_status,
            post_board,
            post_claims,
            stage1_verdict=s1_res,
            stage2_verdict=stage2["verdict_res"] if stage2 else None,
        )

        if gate["route"] == "pass":
            receipts: list[dict[str, Any]] = [{"kind": "verdict", "verdict_id": s1_res["verdict_id"]}]
            if stage2 and stage2["verdict_res"].get("verdict_id"):
                receipts.append({"kind": "verdict", "verdict_id": stage2["verdict_res"]["verdict_id"]})
            if isinstance(synth_out.get("embedded_receipts"), list):
                receipts.extend(r for r in synth_out["embedded_receipts"] if isinstance(r, dict))
            gaps = [
                g.strip()
                for g in (synth_out.get("editorial_gaps") or [])
                if isinstance(g, str) and g.strip()
            ] or None
            claim_map = _filter_claim_map(synth_out.get("claim_map"), registered_ids, valid_report_ids)
            fin = await bridge.finish(
                draft_path,
                status="completed",
                claim_map=claim_map,
                editorial_gaps=gaps,
                embedded_receipts=receipts,
            )
            if fin.get("ok"):
                log(
                    f"Ponder workflow completed on verify round {verify_rounds_used} "
                    f"(claim_map_verification={fin.get('claim_map_verification')})."
                )
                return {
                    "outcome": "completed",
                    "verify_rounds_used": verify_rounds_used,
                    "result": {
                        "ok": True,
                        "run_id": bridge.run_id,
                        "status": "completed",
                        "effort": config["effort"],
                        "waves_used": waves_used,
                        "verify_rounds_used": verify_rounds_used,
                        "draft_path": str(draft_path),
                        "final_file_path": (fin.get("artifact_paths") or {}).get("final.md"),
                        "claim_map_path": fin.get("claim_map_path"),
                        "claim_map_verification": fin.get("claim_map_verification"),
                        "verdicts": verdict_history,
                        "model_tiers": model_tiers,
                        "enable_stage2_check_report": enable_stage2,
                        "conversation_id": conversation_id,
                        "step_index": step_index,
                    },
                }
            err_msg = str(fin.get("error") or "")
            log(f"finish(completed) rejected by backend gate: {err_msg}")
            is_research_err = any(
                tok in err_msg
                for tok in ("needs_research_repair", "blocked_claims", "open_challenges", "pending_board_tasks")
            )
            gate["route"] = "research" if is_research_err else "presentation"
            gate["blockers"].append(err_msg)

        active_findings = (
            stage2["reconciled"]["findings"]
            if stage2 and stage2["reconciled"].get("confirmation_status") == "needs_correction"
            else stage1["reconciled"]["findings"]
        )
        active_rationale = (
            stage2["reconciled"]["rationale"]
            if stage2 and stage2["reconciled"].get("confirmation_status") == "needs_correction"
            else stage1["reconciled"]["rationale"]
        )

        if gate["route"] == "research":
            log(f"Gate blocked requiring research repair ({', '.join(gate['blockers'])}); routing back to wave loop.")
            return {
                "outcome": "research_repair",
                "verify_rounds_used": verify_rounds_used,
                "feedback": {
                    "blockers": gate["blockers"],
                    "effective_repair_kind": gate["effective_repair_kind"],
                    "rationale": active_rationale,
                    "findings": active_findings,
                    "blocked_claims": gate["blocked_claims"],
                    "stale_board_task_ids": gate["stale_board_task_ids"],
                },
            }

        if local_round < max_verify_rounds:
            log(
                f"Gate blocked with presentation repair ({', '.join(gate['blockers'])}); "
                f"revising draft ({local_round}/{max_verify_rounds})."
            )
            presentation_feedback = {
                "blockers": gate["blockers"],
                "rationale": active_rationale,
                "findings": active_findings,
                "unverified_claims": gate["unverified_claims"],
            }
            continue

        return {
            "outcome": "verify_budget_exhausted",
            "verify_rounds_used": verify_rounds_used,
            "reason": "verify_budget_exhausted",
            "summary": active_rationale,
        }

    return {
        "outcome": "verify_budget_exhausted",
        "verify_rounds_used": verify_rounds_used,
        "reason": "verify_budget_exhausted",
        "summary": "",
    }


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

    phase_fn = phase or (lambda _name: None)
    log_fn = log or (lambda *_items: None)

    kvasir_root = Path(str(args["kvasir_root"])).expanduser().resolve()
    project = Path(str(args["project"])).expanduser().resolve()
    run_id = str(args["run_id"]).strip()
    state_dir = Path(
        str(args.get("state_dir") or os.environ.get("DELPHI_HOME") or (project / ".kvasir" / "delphi"))
    ).expanduser().resolve()
    python_bin = await _base.resolve_python_bin(args)
    tmp_dir = state_dir / "ponder_forge" / "runs" / run_id / "_wf_tmp"

    bridge = PonderCliBridge(
        kvasir_root=kvasir_root,
        project=project,
        run_id=run_id,
        state_dir=state_dir,
        tmp_dir=tmp_dir,
        python_bin=python_bin,
    )

    initial_status = await bridge.status(limit=50)
    if not initial_status.get("ok"):
        raise RuntimeError(f"Initial status failed for run {run_id}: {initial_status.get('error')}")
    if initial_status.get("status") in {"completed", "partial"}:
        log_fn(f"Run {run_id} is already closed ({initial_status.get('status')}).")
        return {
            "ok": True,
            "run_id": run_id,
            "status": initial_status.get("status"),
            "already_closed": True,
            "final_file_path": initial_status.get("final_file_path"),
            "waves_used": 0,
            "verify_rounds_used": 0,
        }

    config = _resolve_config(args, initial_status, state_dir, run_id)
    run_dir: Path = config["run_dir"]
    draft_path: Path = config["draft_path"]
    run_ctx = _extract_run_context(run_dir, args)
    model_tiers: dict[str, str] = config["model_tiers"]
    max_waves: int = config["max_waves"]
    max_verify_rounds: int = config["max_verify_rounds"]

    task_board, _ = _load_full_board_and_claims(initial_status, run_dir)
    if not task_board:
        phase_fn("Wave 0: Plan")
        await _run_planner(
            bridge,
            agent=agent,
            run_ctx=run_ctx,
            effort=config["effort"],
            model=model_tiers["planner"],
            log=log_fn,
        )

    waves_used = 0
    verify_rounds_used = 0
    total_verify_cap = max_verify_rounds * (max_waves + 1)
    verdict_history: list[dict[str, Any]] = []
    research_repair_context: dict[str, Any] | None = None

    async def _partial(reason: str, summary: str = "") -> dict[str, Any]:
        return await _finish_partial(
            bridge,
            run_ctx=run_ctx,
            draft_path=draft_path,
            run_dir=run_dir,
            reason=reason,
            summary=summary,
            waves_used=waves_used,
            verify_rounds_used=verify_rounds_used,
            verdict_history=verdict_history,
            config=config,
            conversation_id=conversation_id,
            step_index=step_index,
            log=log_fn,
        )

    while True:
        phase_fn(f"Wave {waves_used + 1}: Coordinate")
        status = await bridge.status(limit=50)
        if not status.get("ok"):
            raise RuntimeError(f"status failed: {status.get('error')}")
        task_board, claims = _load_full_board_and_claims(status, run_dir)
        compact = _compact_status_view(status, task_board, claims)
        coord = await _run_coordinator(
            agent=agent,
            run_ctx=run_ctx,
            compact_status=compact,
            waves_used=waves_used,
            max_waves=max_waves,
            effort=config["effort"],
            model=model_tiers["coordinator"],
            research_repair_context=research_repair_context,
        )

        board_updates = _normalize_board_updates(coord.get("board_updates"))
        if board_updates:
            plan_res = await bridge.plan(board_updates)
            if not plan_res.get("ok"):
                log_fn(f"Coordinator board_updates warning: {plan_res.get('error')}")
            else:
                status = await bridge.status(limit=50)
                task_board, claims = _load_full_board_and_claims(status, run_dir)

        action = str(coord.get("action") or "partial_finish").strip()
        rationale = str(coord.get("rationale") or "")

        if action == "partial_finish":
            return await _partial(
                str(coord.get("reason") or "coordinator_requested_partial_finish"),
                str(coord.get("summary") or rationale),
            )

        if action in {"dispatch_wave", "local_verify"}:
            if waves_used >= max_waves:
                stop_reason = (
                    "budget_exhausted_during_research_repair"
                    if research_repair_context is not None
                    else "wave_budget_exhausted"
                )
                return await _partial(stop_reason, rationale)
            waves_used += 1
            valid_board_ids = {t["id"] for t in task_board if t.get("id")}
            if action == "dispatch_wave":
                phase_fn(f"Wave {waves_used}: Dispatch Workers")
                wave_res = await _run_dispatch_wave(
                    bridge,
                    agent=agent,
                    parallel=parallel,
                    tasks_raw=coord.get("tasks") if isinstance(coord.get("tasks"), list) else [],
                    wave_index=waves_used,
                    worker_model=model_tiers["worker"],
                    conversation_id=conversation_id,
                    step_index=step_index,
                    valid_board_ids=valid_board_ids,
                    log=log_fn,
                )
                if wave_res.get("ok") and wave_res.get("collected"):
                    research_repair_context = None
            else:
                phase_fn(f"Wave {waves_used}: Local Verify")
                registered_ids = {c["claim_id"] for c in claims if c.get("claim_id")}
                tids = [t for t in (coord.get("task_ids") or []) if isinstance(t, str) and t in valid_board_ids]
                await _run_local_verify(
                    bridge,
                    agent=agent,
                    conflict=str(coord.get("conflict") or "Resolve conflict between reports"),
                    report_ids=coord.get("report_ids") if isinstance(coord.get("report_ids"), list) else [],
                    task_ids=tids,
                    wave_index=waves_used,
                    local_verifier_model=model_tiers["local_verifier"],
                    conversation_id=conversation_id,
                    step_index=step_index,
                    registered_claim_ids=registered_ids,
                    log=log_fn,
                )
                research_repair_context = None
            continue

        if action == "draft_and_verify":
            cs_now = status.get("claims_summary") or {}
            if cs_now.get("needs_research_repair"):
                reason = (
                    "budget_exhausted_during_research_repair"
                    if waves_used >= max_waves
                    else "research_repair_unresolved_before_draft"
                )
                return await _partial(reason, rationale)
            if verify_rounds_used >= total_verify_cap:
                return await _partial("verify_budget_exhausted", rationale)
            verify_out = await _run_synthesis_and_verify(
                bridge,
                agent=agent,
                phase_fn=phase_fn,
                run_ctx=run_ctx,
                config=config,
                waves_used=waves_used,
                verify_rounds_used=verify_rounds_used,
                verdict_history=verdict_history,
                conversation_id=conversation_id,
                step_index=step_index,
                log=log_fn,
            )
            verify_rounds_used = verify_out["verify_rounds_used"]
            if verify_out["outcome"] == "completed":
                return verify_out["result"]
            if verify_out["outcome"] == "research_repair":
                if waves_used < max_waves:
                    research_repair_context = verify_out["feedback"]
                    continue
                return await _partial(
                    "budget_exhausted_during_research_repair",
                    str(verify_out["feedback"].get("rationale") or ""),
                )
            return await _partial(
                str(verify_out.get("reason") or "verify_budget_exhausted"),
                str(verify_out.get("summary") or ""),
            )

        return await _partial(f"unsupported_coordinator_action:{action}", rationale)
