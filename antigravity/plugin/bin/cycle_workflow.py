"""Deterministic AGY run_workflow supervisor for Kvasir bounded research cycles.

Loaded by `cycle_workflow.wf` inside Antigravity's `run_workflow` runtime (and
directly importable as standard Python for verification). Uses ONLY Python
standard library modules, loads `delphi/_workflow_base.py` via `importlib.util`,
and invokes `kvasir_mcp.py --smoke call` / `ka_admin.py` via async subprocesses.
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


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    candidates: list[Path] = []
    here = Path(__file__).resolve()
    if len(here.parents) >= 4:
        candidates.append(here.parents[3] / "delphi" / "_workflow_base.py")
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

DEFAULT_RUN_POLL_SECONDS = 5.0
SELECTED_EVIDENCE_MAX_ITEMS = 8
SELECTED_EVIDENCE_MAX_ITEM_CHARS = 4_000
SELECTED_EVIDENCE_MAX_TOTAL_CHARS = 16_000

TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled", "timed_out", "interrupted", "imported"}
VALID_INTENTS = {
    "explore_new",
    "refine_incumbent",
    "discriminate",
    "verify_robustness",
    "challenge_probe",
    "surgical_repair",
    "explain_fixed",
}
VALID_OUTCOMES = {"completed", "established", "exploratory", "inconclusive", "refuted", "stalled", "failed", "partial"}
VALID_DECISIONS = {"continue", "supplement", "pivot", "stop_inconclusive", "stop_refuted"}
VALID_SCOPE_STATUSES = {"original", "narrowed_diagnostic", "secondary_only"}
GUARDRAIL_ERROR_TYPES = {
    "pivot_not_allowed",
    "pivot_limit_reached",
    "supplement_limit_reached",
    "scope_narrowed_incumbent",
}

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SELECTED_EVIDENCE_HEADING_RE = re.compile(r"^##\s+Selected Evidence\b[^\n]*\n([\s\S]*)", re.IGNORECASE | re.MULTILINE)
_NEXT_H2_RE = re.compile(r"^##\s", re.MULTILINE)
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")
_TOKEN_SPLIT_RE = re.compile(r"[\s—–|()]")
_EVIDENCE_SPEC_RE = re.compile(r"^([^:\s][^:]*?)(?::(\d+)(?:-(\d+))?)?$")

_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "metric": {"type": "string"},
        "run_id": {"type": "string"},
        "candidate_path": {"type": "string"},
        "git_ref": {"type": "string"},
    },
    "required": ["summary"],
}

_DIAGNOSTIC_LEAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **_RECORD_SCHEMA["properties"],
        "scope": {"type": "string"},
    },
    "required": ["summary"],
}

_NEGATIVE_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "record_id": {"type": "string"},
        "title": {"type": "string"},
        "observation": {"type": "string"},
        "scope": {"type": "string"},
        "explanation": {"type": "string"},
        "direction_id": {"type": "string"},
        "comparator": {"type": "string"},
        "falsified_prediction": {"type": "string"},
        "run_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "observation", "scope", "explanation"],
}

CRITIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "assessment_markdown": {"type": "string"},
        "selected_evidence": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["assessment_markdown"],
}

ACTOR_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["execute", "finish"]},
        "work_order": {"type": "string"},
        "summary": {"type": "string"},
        "direction": {"type": "string"},
        "intent": {"type": "string"},
        "decision": {"type": "string"},
        "scope_status": {"type": "string"},
        "prev_outcome": {"type": "string"},
        "metric": {"type": "string"},
        "incumbent": _RECORD_SCHEMA,
        "diagnostic_lead": _DIAGNOSTIC_LEAD_SCHEMA,
        "clean_reset": {"type": "boolean"},
        "stretch_target": {"type": "string"},
        "negative_result": _NEGATIVE_RESULT_SCHEMA,
    },
    "required": ["action"],
}

EXEC_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "body": {"type": "string"},
        "outcome": {"type": "string"},
        "metric": {"type": "string"},
        "artifact_path": {"type": "string"},
        "run_ids": {"type": "array", "items": {"type": "string"}},
        "request_keys": {"type": "array", "items": {"type": "string"}},
        "incumbent": _RECORD_SCHEMA,
        "diagnostic_lead": _DIAGNOSTIC_LEAD_SCHEMA,
        "negative_result": _NEGATIVE_RESULT_SCHEMA,
    },
    "required": ["summary"],
}


class CycleMcpBridge(_base.SubprocessJsonBridge):
    """Async subprocess client calling Kvasir MCP tools and admin registration."""

    def __init__(
        self,
        *,
        kvasir_root: Path,
        project: Path,
        cycle_id: str,
        python_bin: str = sys.executable,
        default_timeout: float = 120.0,
    ) -> None:
        super().__init__(
            python_bin=python_bin,
            default_timeout=default_timeout,
            extra_env={"KVASIR_SOURCE_ROOT": str(kvasir_root)},
        )
        self.kvasir_root = kvasir_root
        self.project = project
        self.cycle_id = cycle_id
        self.mcp_script = kvasir_root / "antigravity" / "plugin" / "bin" / "kvasir_mcp.py"
        self.admin_script = kvasir_root / "scripts" / "ka_admin.py"

    async def call_mcp(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return await self.exec_python(
            self.mcp_script,
            ["--smoke", "call", tool_name, json.dumps(tool_args, ensure_ascii=False)],
            timeout=timeout,
        )

    async def cycle(self, action: str, *, timeout: float | None = None, **fields: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "project": str(self.project),
            "action": action,
            "cycle_id": self.cycle_id,
        }
        for key, value in fields.items():
            if value is not None:
                payload[key] = value
        return await self.call_mcp("ka_research_cycle", payload, timeout=timeout)

    async def research_status(self, *, run_id: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"project": str(self.project)}
        if run_id:
            payload["run_id"] = run_id
        return await self.call_mcp("ka_research_status", payload, timeout=timeout)

    async def stop_run(self, run_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        return await self.call_mcp(
            "ka_experiment",
            {"project": str(self.project), "action": "stop", "run_id": run_id},
            timeout=timeout,
        )

    async def register_negative_result(self, spec_rel_path: str, *, timeout: float | None = None) -> dict[str, Any]:
        return await self.exec_python(
            self.admin_script,
            ["research-register", "--project", str(self.project), "--spec-path", spec_rel_path],
            timeout=timeout,
        )


def parse_selected_evidence_specs(assessment: str) -> list[dict[str, Any]]:
    """Parse up to 8 project-relative path[:start[-end]] specs from `## Selected Evidence`."""
    header = _SELECTED_EVIDENCE_HEADING_RE.search(assessment or "")
    if not header:
        return []
    body = header.group(1)
    next_heading = _NEXT_H2_RE.search(body)
    block = body[: next_heading.start()] if next_heading else body
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_line in block.splitlines():
        line = _BULLET_PREFIX_RE.sub("", raw_line).strip()
        if not line:
            continue
        if line.startswith("`"):
            token = line[1:].split("`", 1)[0]
        else:
            token = _TOKEN_SPLIT_RE.split(line, maxsplit=1)[0]
        match = _EVIDENCE_SPEC_RE.match(token.rstrip(".,;"))
        if not match:
            continue
        rel_path = match.group(1).removeprefix("./")
        start_raw, end_raw = match.group(2), match.group(3)
        key = f"{rel_path}:{start_raw or ''}-{end_raw or ''}"
        if not rel_path or key in seen:
            continue
        seen.add(key)
        start = int(start_raw) if start_raw else None
        end = int(end_raw) if end_raw else start
        specs.append({"rel_path": rel_path, "start": start, "end": end})
        if len(specs) >= SELECTED_EVIDENCE_MAX_ITEMS:
            break
    return specs


def _safe_project_file(canonical_project: Path, rel_path: str) -> Path | None:
    if not rel_path or "\\" in rel_path or "\x00" in rel_path:
        return None
    rel = Path(rel_path)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    cursor = canonical_project / rel
    while cursor != canonical_project:
        if cursor.is_symlink():
            return None
        parent = cursor.parent
        if parent == cursor:
            return None
        cursor = parent
    try:
        resolved = (canonical_project / rel).resolve()
    except OSError:
        return None
    if resolved == canonical_project or not resolved.is_relative_to(canonical_project):
        return None
    return resolved if resolved.is_file() else None


def load_selected_evidence(project: Path, assessment: str, fallback_evidence: str = "") -> str:
    """Slice bounded original excerpts referenced in Critic's `## Selected Evidence` section."""
    specs = parse_selected_evidence_specs(assessment)
    if not specs:
        return fallback_evidence
    canonical = project.resolve()
    curated = ""
    for spec in specs:
        if len(curated) >= SELECTED_EVIDENCE_MAX_TOTAL_CHARS:
            break
        target = _safe_project_file(canonical, str(spec["rel_path"]))
        if target is None:
            continue
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        excerpt = text
        label = str(spec["rel_path"])
        if spec.get("start") is not None:
            lines = text.splitlines()
            start_line = max(1, int(spec["start"]))
            end_line = min(len(lines), max(start_line, int(spec.get("end") or start_line)))
            excerpt = "\n".join(lines[start_line - 1 : end_line])
            label = f"{spec['rel_path']}:{start_line}-{end_line}"
        budget = min(SELECTED_EVIDENCE_MAX_ITEM_CHARS, SELECTED_EVIDENCE_MAX_TOTAL_CHARS - len(curated))
        curated += f"\n### Selected evidence {label}\n{excerpt[:budget]}\n"
    return curated or fallback_evidence


def scan_round_runs(project: Path, prefix: str) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Scan `<project>/Kvasir-agent/runs/*/run.json` matching `prefix`."""
    runs_dir = project / "Kvasir-agent" / "runs"
    if not runs_dir.is_dir():
        return [], [], []
    request_keys: list[str] = []
    run_ids: list[str] = []
    active_runs: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_ids: set[str] = set()
    for run_file in sorted(runs_dir.glob("*/run.json")):
        try:
            rec = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        key = rec.get("idempotency_key")
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        rid = str(rec.get("run_id") or run_file.parent.name).strip()
        status = str(rec.get("status") or "").strip()
        if key not in seen_keys:
            seen_keys.add(key)
            request_keys.append(key)
        if rid and _SAFE_ID_RE.fullmatch(rid) and rid not in seen_ids:
            seen_ids.add(rid)
            run_ids.append(rid)
        if rid and status not in TERMINAL_RUN_STATUSES:
            active_runs.append({"run_id": rid, "key": key, "status": status})
    return request_keys, run_ids, active_runs


def _clean_str(value: Any, *, max_len: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    return trimmed[:max_len] if max_len is not None else trimmed


def _valid_choice(value: Any, allowed: set[str]) -> str | None:
    text = _clean_str(value)
    return text if text in allowed else None


def _sanitize_record(raw: Any, *, allow_scope: bool = False) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    summary = _clean_str(raw.get("summary"), max_len=500)
    if not summary:
        return None
    out: dict[str, Any] = {"summary": summary}
    field_limits = (
        ("metric", 200),
        ("run_id", 80),
        ("candidate_path", 1024),
        ("git_ref", 64),
    )
    for key, limit in field_limits:
        val = _clean_str(raw.get(key), max_len=limit)
        if val:
            out[key] = val
    if allow_scope:
        scope = _clean_str(raw.get("scope"), max_len=300)
        if scope:
            out["scope"] = scope
    return out


def _resolve_role_model(args: dict[str, Any], role: str) -> str:
    default_model = _clean_str(args.get("model")) or "inherit"
    overrides = args.get("model_overrides")
    if isinstance(overrides, dict):
        override = _clean_str(overrides.get(role))
        if override:
            return override
    return default_model


def _read_policy(kvasir_root: Path, filename: str) -> str:
    path = kvasir_root / "policies" / filename
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _parse_agent_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                return None
    return None


def _normalize_critic_output(raw: Any) -> str:
    parsed = _parse_agent_dict(raw)
    if parsed is not None:
        md = _clean_str(parsed.get("assessment_markdown")) or ""
        extra_paths = [
            item.strip()
            for item in (parsed.get("selected_evidence") or [])
            if isinstance(item, str) and item.strip()
        ]
        if extra_paths and not _SELECTED_EVIDENCE_HEADING_RE.search(md):
            bullets = "\n".join(f"- `{p}`" for p in extra_paths[:SELECTED_EVIDENCE_MAX_ITEMS])
            md = f"{md}\n\n## Selected Evidence\n{bullets}".strip()
        return md or "Critic returned empty assessment; decide from actual files and results."
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "Critic returned empty assessment; decide from actual files and results."


def _build_critic_prompt(policy_text: str, observation_text: str) -> str:
    parts = [p for p in (policy_text, observation_text) if p]
    parts.append(
        "Return a JSON object matching the required schema with `assessment_markdown` (Markdown including a "
        "`## Selected Evidence` section listing up to 8 key project-relative paths with optional `:start-end` ranges) "
        "and optional `selected_evidence` array."
    )
    return "\n\n".join(parts)


def _build_actor_prompt(
    *,
    policy_text: str,
    observation_text: str,
    assessment_md: str,
    assessment_path: str,
    curated_evidence: str,
) -> str:
    sections = []
    if policy_text:
        sections.append(policy_text)
    sections.append(observation_text)
    sections.append(f"## Advisory critique\n{assessment_md}\n\nCritique file: {assessment_path}")
    if curated_evidence.strip():
        sections.append(f"## Original selected evidence\n{curated_evidence.strip()}")
    sections.append(
        "Return a JSON object matching the required schema: set `action` to `\"execute\"` (with a complete "
        "`work_order`, `direction`, `intent`, `decision`, `scope_status`, optional `clean_reset`, optional pure-numeric "
        "`stretch_target`, optional `incumbent`/`diagnostic_lead`/`negative_result`) or `\"finish\"` (with a factual "
        "`summary` and optional `incumbent`/`diagnostic_lead`/`negative_result`)."
    )
    return "\n\n".join(sections)


def _build_executor_prompt(
    *,
    policy_text: str,
    prep: dict[str, Any],
    status_view: dict[str, Any],
    actor_decision: dict[str, Any],
    work_order_text: str,
    work_order_path: str,
    clean_reset: bool,
    clean_brief_path: str | None,
    stretch_target: str | None,
) -> str:
    sections: list[str] = []
    if policy_text:
        sections.append(policy_text)
    if clean_reset and clean_brief_path and Path(clean_brief_path).is_file():
        brief_text = Path(clean_brief_path).read_text(encoding="utf-8", errors="replace").strip()
        sections.append(brief_text)
        sections.append(f"Work order file: {work_order_path}\n\n{work_order_text}")
    else:
        inc = status_view.get("incumbent")
        inc_line = (
            f"Protected incumbent (do not silently overwrite without restore path): {json.dumps(inc, ensure_ascii=False)}"
            if isinstance(inc, dict)
            else "Protected incumbent: none recorded yet."
        )
        direction_bits = [
            f"Direction: {actor_decision['direction']}" if actor_decision.get("direction") else "",
            f"Intent: {actor_decision['intent']}" if actor_decision.get("intent") else "",
            f"Decision: {actor_decision['decision']}" if actor_decision.get("decision") else "",
            f"Scope: {actor_decision['scope_status']}" if actor_decision.get("scope_status") else "",
        ]
        direction_line = " | ".join(bit for bit in direction_bits if bit)
        header_lines = [
            f"Project: {status_view.get('project') or Path(prep['round_dir']).parents[4]}",
            f"Cycle: {prep['cycle_id']}; round: {prep['round']}",
            f"Request keys MUST begin with {prep['request_key_prefix']}",
            inc_line,
            f"Output directory: {prep['round_dir']}",
            f"Main artifact: {prep['artifact_path']}",
        ]
        if direction_line:
            header_lines.insert(2, direction_line)
        if stretch_target:
            header_lines.append(f"Stretch target (pure quantitative target — zero prescribed method): {stretch_target}")
        sections.append("\n".join(header_lines))
        goal_text = _clean_str(status_view.get("goal"))
        if goal_text:
            sections.append(f"Goal and hard constraints:\n{goal_text}")
        sections.append(f"Work order file: {work_order_path}\n\n{work_order_text}")
    sections.append(
        "Write your complete handover to the main artifact path above, then return a JSON object matching the required "
        "schema (`summary`, optional full `body` fallback if writing fails, `outcome`, `metric`, `run_ids`, "
        "`request_keys`, optional `incumbent`/`diagnostic_lead`/`negative_result`)."
    )
    return "\n\n".join(sections)


def _merge_round_identifiers(
    *,
    cycle_id: str,
    scanned_keys: list[str],
    scanned_ids: list[str],
    exec_result: dict[str, Any],
) -> tuple[list[str], list[str]]:
    keys = list(scanned_keys)
    seen_keys = set(keys)
    for raw_key in exec_result.get("request_keys") or []:
        if isinstance(raw_key, str):
            trimmed = raw_key.strip()
            if trimmed.startswith(f"{cycle_id}-") and len(trimmed) <= 120 and trimmed not in seen_keys:
                seen_keys.add(trimmed)
                keys.append(trimmed)
    run_ids = list(scanned_ids)
    seen_ids = set(run_ids)
    for raw_id in exec_result.get("run_ids") or []:
        if isinstance(raw_id, str):
            trimmed = raw_id.strip()
            if _SAFE_ID_RE.fullmatch(trimmed) and trimmed not in seen_ids:
                seen_ids.add(trimmed)
                run_ids.append(trimmed)
    return keys[:100], run_ids[:100]


async def _wait_for_managed_runs(
    bridge: CycleMcpBridge,
    *,
    prefix: str,
    poll_seconds: float,
    log: Callable[..., Any],
) -> dict[str, Any]:
    stopped = False
    timed_out = False
    while True:
        _, _, active_runs = scan_round_runs(bridge.project, prefix)
        if not active_runs:
            break
        still_active: list[str] = []
        for item in active_runs:
            rid = item["run_id"]
            st = await bridge.research_status(run_id=rid)
            run_info = st.get("run") if isinstance(st.get("run"), dict) else {}
            live_status = str(run_info.get("status") or st.get("status") or item.get("status") or "")
            if live_status not in TERMINAL_RUN_STATUSES:
                still_active.append(rid)
        if not still_active:
            break
        cycle_st = await bridge.cycle("status")
        if cycle_st.get("ok"):
            if cycle_st.get("status") == "stopped":
                stopped = True
            elif int(cycle_st.get("remaining_ms") or 0) <= 0:
                timed_out = True
        if stopped or timed_out:
            for rid in still_active:
                res = await bridge.stop_run(rid)
                if not res.get("ok"):
                    log(f"Warning: failed to stop managed run {rid}: {res.get('error')}")
            break
        await asyncio.sleep(max(0.01, poll_seconds))
    keys, run_ids, _ = scan_round_runs(bridge.project, prefix)
    return {"request_keys": keys, "run_ids": run_ids, "stopped": stopped, "timed_out": timed_out}


async def _maybe_register_negative_result(
    bridge: CycleMcpBridge,
    *,
    round_dir: Path,
    round_num: int,
    raw_negative: Any,
    default_direction: str | None,
    default_run_ids: list[str],
    log: Callable[..., Any],
) -> dict[str, Any] | None:
    if not isinstance(raw_negative, dict):
        return None
    title = _clean_str(raw_negative.get("title"), max_len=4096)
    observation = _clean_str(raw_negative.get("observation"), max_len=4096)
    scope = _clean_str(raw_negative.get("scope"), max_len=4096)
    explanation = _clean_str(raw_negative.get("explanation"), max_len=4096)
    if not (title and observation and scope and explanation):
        return None

    raw_id = _clean_str(raw_negative.get("record_id"))
    record_id = raw_id if raw_id and _SAFE_ID_RE.fullmatch(raw_id) else f"neg_{bridge.cycle_id}_r{round_num:04d}"
    md_path = round_dir / "negative-result.md"
    spec_path = round_dir / "negative-result.json"

    md_lines = [
        f"# {title}",
        "",
        f"- **Observation**: {observation}",
        f"- **Scope**: {scope}",
        f"- **Explanation**: {explanation}",
    ]
    comparator = _clean_str(raw_negative.get("comparator"), max_len=4096)
    falsified = _clean_str(raw_negative.get("falsified_prediction"), max_len=4096)
    if comparator:
        md_lines.append(f"- **Comparator**: {comparator}")
    if falsified:
        md_lines.append(f"- **Falsified prediction**: {falsified}")
    _base.atomic_write_text(md_path, "\n".join(md_lines) + "\n")

    metadata: dict[str, Any] = {
        "observation": observation,
        "scope": scope,
        "explanation": explanation,
    }
    raw_dir = _clean_str(raw_negative.get("direction_id")) or default_direction
    if raw_dir and _SAFE_ID_RE.fullmatch(raw_dir):
        metadata["direction_id"] = raw_dir
    if comparator:
        metadata["comparator"] = comparator
    if falsified:
        metadata["falsified_prediction"] = falsified

    canonical_project = bridge.project.resolve()
    rel_md = md_path.resolve().relative_to(canonical_project).as_posix()
    rel_spec = spec_path.resolve().relative_to(canonical_project).as_posix()
    spec_doc: dict[str, Any] = {
        "schema_version": 1,
        "record_id": record_id,
        "kind": "negative_result",
        "title": title,
        "content": {"path": rel_md},
        "dependencies": [],
        "metadata": metadata,
    }
    neg_run_ids = [
        rid.strip()
        for rid in (raw_negative.get("run_ids") if isinstance(raw_negative.get("run_ids"), list) else default_run_ids)
        if isinstance(rid, str) and _SAFE_ID_RE.fullmatch(rid.strip())
    ]
    unique_run_ids = list(dict.fromkeys(neg_run_ids))[:100]
    if unique_run_ids:
        spec_doc["run_ids"] = unique_run_ids

    _base.atomic_write_text(spec_path, json.dumps(spec_doc, indent=2, ensure_ascii=False) + "\n")
    res = await bridge.register_negative_result(rel_spec)
    if not res.get("ok"):
        log(f"Warning: negative_result registration failed for {record_id}: {res.get('error')}")
        return {"ok": False, "record_id": record_id, "error": res.get("error")}
    return {"ok": True, "record_id": record_id, "spec_path": str(spec_path), "result": res}


async def _record_round_resilient(
    bridge: CycleMcpBridge,
    record_kwargs: dict[str, Any],
    log: Callable[..., Any],
) -> dict[str, Any]:
    rec = await bridge.cycle("record_round", **record_kwargs)
    if rec.get("ok") or rec.get("error_type") not in GUARDRAIL_ERROR_TYPES:
        return rec
    err_type = str(rec.get("error_type"))
    err_msg = str(rec.get("error") or err_type)
    log(f"Direction guardrail blocked record_round ({err_type}); preserving round with adjusted metadata.")
    retry_kwargs = dict(record_kwargs)
    if err_type == "scope_narrowed_incumbent" and "incumbent" in retry_kwargs:
        demoted = retry_kwargs.pop("incumbent")
        if isinstance(demoted, dict) and "diagnostic_lead" not in retry_kwargs:
            retry_kwargs["diagnostic_lead"] = {**demoted, "scope": str(retry_kwargs.get("scope_status") or "narrowed")}
    if err_type in {"pivot_not_allowed", "pivot_limit_reached", "supplement_limit_reached"}:
        retry_kwargs.pop("decision", None)
    base_summary = str(retry_kwargs.get("summary") or "Completed round")
    retry_kwargs["summary"] = f"{base_summary}\n\n[guardrail:{err_type}] {err_msg}"
    return await bridge.cycle("record_round", **retry_kwargs)


async def run_cycle_workflow(
    args: dict[str, Any],
    *,
    agent: Callable[..., Any],
    phase: Callable[[str], Any],
    log: Callable[..., Any],
    conversation_id: str,
    step_index: Any,
    run_poll_seconds: float | None = None,
) -> dict[str, Any]:
    """Drive the bounded AGY research-cycle state machine with fresh per-round contexts."""
    if not isinstance(args, dict):
        raise ValueError("Workflow Args must be a JSON object")
    for required_key in ("kvasir_root", "project", "cycle_id"):
        if not args.get(required_key):
            raise ValueError(f"Missing required workflow Arg: {required_key}")

    kvasir_root = Path(str(args["kvasir_root"])).expanduser().resolve()
    project = Path(str(args["project"])).expanduser().resolve()
    cycle_id = str(args["cycle_id"]).strip()
    python_bin = await _base.resolve_python_bin(args)

    critic_model = _resolve_role_model(args, "critic")
    actor_model = _resolve_role_model(args, "actor")
    executor_model = _resolve_role_model(args, "executor")
    allow_auto_negative = bool(args.get("allow_auto_negative_result", True))
    effective_poll = (
        float(run_poll_seconds)
        if run_poll_seconds is not None
        else float(args.get("run_poll_seconds", DEFAULT_RUN_POLL_SECONDS))
    )

    bridge = CycleMcpBridge(
        kvasir_root=kvasir_root,
        project=project,
        cycle_id=cycle_id,
        python_bin=python_bin,
    )

    init_status = await bridge.cycle("status")
    if not init_status.get("ok"):
        raise RuntimeError(f"Failed to read cycle status for {cycle_id}: {init_status.get('error')}")

    critic_policy = _read_policy(kvasir_root, "critic.md")
    actor_policy = _read_policy(kvasir_root, "actor.md")
    executor_policy = _read_policy(kvasir_root, "executor.md")

    rounds_executed = 0
    registered_negatives: list[dict[str, Any]] = []
    exit_reason = "completed"
    final_payload: dict[str, Any] = dict(init_status)

    if init_status.get("status") != "active" or init_status.get("pause_requested"):
        return {
            "ok": True,
            "cycle_id": cycle_id,
            "status": init_status.get("status"),
            "exit_reason": "not_active",
            "rounds_executed": 0,
            "conversation_id": conversation_id,
            "step_index": step_index,
        }

    managed_set = await bridge.cycle("set_workflow_managed", workflow_managed=True)
    if not managed_set.get("ok"):
        log(f"Warning: could not set workflow_managed=true: {managed_set.get('error')}")

    try:
        while True:
            cur_status = await bridge.cycle("status")
            if not cur_status.get("ok"):
                raise RuntimeError(f"Failed to poll cycle status: {cur_status.get('error')}")
            final_payload = cur_status
            if cur_status.get("pause_requested") or cur_status.get("status") == "paused":
                if cur_status.get("status") == "active":
                    paused = await bridge.cycle("pause", reason="Pause requested during research cycle workflow.")
                    if paused.get("ok"):
                        final_payload = paused
                exit_reason = "paused"
                break
            if cur_status.get("status") != "active":
                exit_reason = str(cur_status.get("status") or "stopped")
                break

            phase("prepare-round")
            prep = await bridge.cycle("prepare_round")
            if not prep.get("ok"):
                raise RuntimeError(f"prepare_round failed: {prep.get('error')}")
            final_payload = prep
            if prep.get("budget_exhausted") or prep.get("status") != "active":
                exit_reason = "budget_exhausted" if prep.get("budget_exhausted") else str(prep.get("status"))
                break

            round_num = int(prep["round"])
            round_tag = f"{round_num:04d}"
            round_dir = Path(prep["round_dir"])
            obs_path = Path(prep["observation_path"])
            assessment_path = Path(prep["assessment_path"])
            work_order_path = Path(prep["work_order_path"])
            artifact_path = Path(prep["artifact_path"])
            request_key_prefix = str(prep["request_key_prefix"])
            observation_text = obs_path.read_text(encoding="utf-8", errors="replace") if obs_path.is_file() else ""

            phase(f"round-{round_tag}-critic")
            critic_prompt = _build_critic_prompt(critic_policy, observation_text)
            try:
                raw_critic = await _base.await_agent_handle(
                    agent(
                        prompt=critic_prompt,
                        schema=CRITIC_SCHEMA,
                        role=f"R{round_num} Critic",
                        type_name="research",
                        workspace="inherit",
                        model=critic_model,
                    )
                )
                assessment_md = _normalize_critic_output(raw_critic)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                assessment_md = f"Critic unavailable; decide from actual files and results.\n{str(exc)[:400]}"
                log(f"Round {round_num} critic failed: {str(exc)[:200]}")

            curated_evidence = load_selected_evidence(project, assessment_md)
            _base.atomic_write_text(
                assessment_path,
                assessment_md.rstrip() + "\n\n## Original evidence\n" + curated_evidence,
            )

            phase(f"round-{round_tag}-actor")
            actor_prompt = _build_actor_prompt(
                policy_text=actor_policy,
                observation_text=observation_text,
                assessment_md=assessment_md,
                assessment_path=str(assessment_path),
                curated_evidence=curated_evidence,
            )
            try:
                raw_actor = await _base.await_agent_handle(
                    agent(
                        prompt=actor_prompt,
                        schema=ACTOR_DECISION_SCHEMA,
                        role=f"R{round_num} Actor",
                        type_name="research",
                        workspace="inherit",
                        model=actor_model,
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log(f"Round {round_num} actor failed; pausing cycle: {str(exc)[:200]}")
                paused = await bridge.cycle("pause", reason=f"Actor failed in round {round_num}: {str(exc)[:240]}")
                if paused.get("ok"):
                    final_payload = paused
                exit_reason = "actor_error"
                break

            actor_decision = _parse_agent_dict(raw_actor)
            actor_action = _clean_str(actor_decision.get("action")) if actor_decision else None
            if actor_decision is None or actor_action not in {"execute", "finish"}:
                log(f"Round {round_num} actor returned invalid decision; pausing cycle.")
                paused = await bridge.cycle("pause", reason="Actor returned without a valid execute/finish decision.")
                if paused.get("ok"):
                    final_payload = paused
                exit_reason = "actor_invalid_decision"
                break

            if actor_action == "finish":
                phase(f"round-{round_tag}-finish")
                if allow_auto_negative and actor_decision.get("negative_result"):
                    reg = await _maybe_register_negative_result(
                        bridge,
                        round_dir=round_dir,
                        round_num=round_num,
                        raw_negative=actor_decision.get("negative_result"),
                        default_direction=_clean_str(actor_decision.get("direction"), max_len=80),
                        default_run_ids=[],
                        log=log,
                    )
                    if reg is not None:
                        registered_negatives.append(reg)
                finish_summary = _clean_str(actor_decision.get("summary"), max_len=100_000) or "Research cycle completed."
                finish_kwargs: dict[str, Any] = {
                    "summary": finish_summary,
                    "direction": _clean_str(actor_decision.get("direction"), max_len=80),
                    "scope_status": _valid_choice(actor_decision.get("scope_status"), VALID_SCOPE_STATUSES),
                    "incumbent": _sanitize_record(actor_decision.get("incumbent")),
                    "diagnostic_lead": _sanitize_record(actor_decision.get("diagnostic_lead"), allow_scope=True),
                }
                fin = await bridge.cycle("finish", **finish_kwargs)
                if not fin.get("ok"):
                    raise RuntimeError(f"finish failed: {fin.get('error')}")
                final_payload = fin
                exit_reason = "finished"
                log(f"Cycle {cycle_id} finished: report={fin.get('report_path')}")
                break

            pre_exec_status = await bridge.cycle("status")
            if pre_exec_status.get("ok") and (
                pre_exec_status.get("pause_requested") or pre_exec_status.get("status") != "active"
            ):
                final_payload = pre_exec_status
                if pre_exec_status.get("status") == "active":
                    paused = await bridge.cycle("pause", reason="Pause requested before executor launch.")
                    if paused.get("ok"):
                        final_payload = paused
                exit_reason = "paused" if final_payload.get("status") == "paused" else str(final_payload.get("status"))
                break

            clean_reset = bool(actor_decision.get("clean_reset", False))
            stretch_target = _clean_str(actor_decision.get("stretch_target"), max_len=160)
            clean_work_dir: str | None = None
            clean_brief_path: str | None = None
            if clean_reset:
                staged = await bridge.cycle("stage_clean_reset", stretch_target=stretch_target)
                if not staged.get("ok"):
                    log(f"Round {round_num} stage_clean_reset failed; pausing cycle: {staged.get('error')}")
                    paused = await bridge.cycle("pause", reason=f"stage_clean_reset failed: {staged.get('error')}")
                    if paused.get("ok"):
                        final_payload = paused
                    exit_reason = "clean_reset_error"
                    break
                clean_work_dir = staged.get("clean_work_dir")
                clean_brief_path = staged.get("clean_brief_path")

            work_order_text = (
                _clean_str(actor_decision.get("work_order"))
                or _clean_str(actor_decision.get("summary"))
                or f"Execute bounded investigation for round {round_num}."
            )
            _base.atomic_write_text(work_order_path, work_order_text.rstrip() + "\n")

            phase(f"round-{round_tag}-executor")
            exec_prompt = _build_executor_prompt(
                policy_text=executor_policy,
                prep=prep,
                status_view={**cur_status, "project": str(project)},
                actor_decision=actor_decision,
                work_order_text=work_order_text,
                work_order_path=str(work_order_path),
                clean_reset=clean_reset,
                clean_brief_path=clean_brief_path,
                stretch_target=stretch_target,
            )
            exec_error: str | None = None
            raw_exec: Any = None
            try:
                raw_exec = await _base.await_agent_handle(
                    agent(
                        prompt=exec_prompt,
                        schema=EXEC_RESULT_SCHEMA,
                        role=f"R{round_num} Executor",
                        type_name="self",
                        workspace="inherit",
                        model=executor_model,
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                exec_error = str(exc)[:600]
                log(f"Round {round_num} executor failed: {exec_error[:200]}")

            exec_result = _parse_agent_dict(raw_exec) or {}
            if not exec_result and isinstance(raw_exec, str) and raw_exec.strip():
                exec_result = {"summary": raw_exec.strip().splitlines()[0][:500], "body": raw_exec.strip()}
            if exec_error and not exec_result:
                exec_result = {"summary": f"Executor failed: {exec_error[:240]}", "body": exec_error, "outcome": "partial"}

            existing_artifact = (
                artifact_path.read_text(encoding="utf-8", errors="replace").strip()
                if artifact_path.is_file()
                else ""
            )
            if not existing_artifact:
                fallback_body = (
                    _clean_str(exec_result.get("body"))
                    or _clean_str(exec_result.get("summary"))
                    or exec_error
                    or f"Round {round_num} executor finished without writing artifact.md."
                )
                _base.atomic_write_text(artifact_path, fallback_body.rstrip() + "\n")

            wait_info = await _wait_for_managed_runs(
                bridge,
                prefix=request_key_prefix,
                poll_seconds=effective_poll,
                log=log,
            )
            request_keys, run_ids = _merge_round_identifiers(
                cycle_id=cycle_id,
                scanned_keys=wait_info["request_keys"],
                scanned_ids=wait_info["run_ids"],
                exec_result=exec_result,
            )

            direction = _clean_str(actor_decision.get("direction"), max_len=80)
            intent = _valid_choice(actor_decision.get("intent"), VALID_INTENTS)
            decision = _valid_choice(actor_decision.get("decision"), VALID_DECISIONS)
            scope_status = _valid_choice(actor_decision.get("scope_status"), VALID_SCOPE_STATUSES)
            outcome = (
                _valid_choice(exec_result.get("outcome"), VALID_OUTCOMES)
                or ("partial" if (exec_error or wait_info["timed_out"] or wait_info["stopped"]) else "completed")
            )
            metric = _clean_str(exec_result.get("metric"), max_len=200) or _clean_str(actor_decision.get("metric"), max_len=200)
            incumbent = _sanitize_record(exec_result.get("incumbent")) or _sanitize_record(actor_decision.get("incumbent"))
            diagnostic_lead = _sanitize_record(exec_result.get("diagnostic_lead"), allow_scope=True) or _sanitize_record(
                actor_decision.get("diagnostic_lead"), allow_scope=True
            )
            round_summary = (
                _clean_str(exec_result.get("summary"), max_len=100_000)
                or _clean_str(actor_decision.get("summary"), max_len=100_000)
                or f"Completed round {round_num}."
            )
            if clean_work_dir:
                round_summary = f"{round_summary}\n\nClean workspace: {clean_work_dir}"

            record_kwargs: dict[str, Any] = {
                "summary": round_summary,
                "direction": direction,
                "intent": intent,
                "decision": decision,
                "scope_status": scope_status,
                "outcome": outcome,
                "metric": metric,
                "assessment_path": str(assessment_path),
                "work_order_path": str(work_order_path),
                "artifact_path": str(artifact_path),
                "request_keys": request_keys or None,
                "run_ids": run_ids or None,
                "incumbent": incumbent,
                "diagnostic_lead": diagnostic_lead,
            }
            if clean_reset:
                record_kwargs["clean_reset"] = True
            if stretch_target:
                record_kwargs["stretch_target"] = stretch_target

            rec = await _record_round_resilient(bridge, record_kwargs, log)
            if not rec.get("ok"):
                raise RuntimeError(f"record_round failed for round {round_num}: {rec.get('error')}")
            rounds_executed += 1
            final_payload = rec

            if allow_auto_negative:
                neg_candidate = exec_result.get("negative_result") or actor_decision.get("negative_result")
                if neg_candidate:
                    reg = await _maybe_register_negative_result(
                        bridge,
                        round_dir=round_dir,
                        round_num=round_num,
                        raw_negative=neg_candidate,
                        default_direction=direction,
                        default_run_ids=run_ids,
                        log=log,
                    )
                    if reg is not None:
                        registered_negatives.append(reg)

            if wait_info["stopped"] or rec.get("status") == "stopped":
                exit_reason = "stopped"
                break
            if rec.get("pause_requested") or rec.get("status") == "paused":
                exit_reason = "paused"
                break
            if rec.get("exhausted") or rec.get("status") == "limited":
                exit_reason = "budget_exhausted"
                break
    finally:
        try:
            await bridge.cycle("set_workflow_managed", workflow_managed=False)
        except Exception as exc:
            log(f"Warning: failed to clear workflow_managed on exit: {str(exc)[:200]}")

    result: dict[str, Any] = {
        "ok": True,
        "cycle_id": cycle_id,
        "status": final_payload.get("status"),
        "exit_reason": exit_reason,
        "rounds_executed": rounds_executed,
        "round": final_payload.get("round"),
        "launches": final_payload.get("launches"),
        "ledger_path": final_payload.get("ledger_path"),
        "conversation_id": conversation_id,
        "step_index": step_index,
        "model_overrides": {
            "critic": critic_model,
            "actor": actor_model,
            "executor": executor_model,
        },
        "registered_negative_results": registered_negatives,
    }
    for key in ("report_path", "claim_map_path", "claim_map_verification", "incumbent"):
        if key in final_payload:
            result[key] = final_payload[key]
    return result
