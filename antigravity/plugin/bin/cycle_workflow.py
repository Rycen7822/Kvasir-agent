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
import tempfile
from typing import Any, Callable


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    if (cached := sys.modules.get(key)) is not None:
        return cached
    here = Path(__file__).resolve()
    candidates = [here.parents[3] / "delphi" / "_workflow_base.py"] if len(here.parents) >= 4 else []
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

DEFAULT_RUN_POLL_SECONDS = 5.0
SELECTED_EVIDENCE_MAX_ITEMS = 8
SELECTED_EVIDENCE_MAX_FILE_BYTES = 256 * 1024
SELECTED_EVIDENCE_MAX_ITEM_CHARS = 4_000
SELECTED_EVIDENCE_MAX_TOTAL_CHARS = 16_000

TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled", "timed_out", "interrupted", "imported"}
VALID_INTENTS = {
    "explore_new", "refine_incumbent", "discriminate", "verify_robustness",
    "challenge_probe", "surgical_repair", "explain_fixed",
}
VALID_OUTCOMES = {"completed", "established", "exploratory", "inconclusive", "refuted", "stalled", "failed", "partial"}
VALID_DECISIONS = {"continue", "supplement", "pivot", "stop_inconclusive", "stop_refuted"}
VALID_SCOPE_STATUSES = {"original", "narrowed_diagnostic", "secondary_only"}
TERMINAL_CYCLE_STATUSES = {"stopped", "completed", "limited"}
GUARDRAIL_ERROR_TYPES = {
    "pivot_not_allowed",
    "pivot_limit_reached",
    "supplement_limit_reached",
    "scope_narrowed_incumbent",
    "replayed_incumbent_forbidden",
}

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^][A-Za-z0-9._/~^-]{0,63}$")
_SELECTED_EVIDENCE_HEADING_RE = re.compile(r"^##\s+Selected Evidence\b[^\n]*\n([\s\S]*)", re.IGNORECASE | re.MULTILINE)
_NEXT_H2_RE = re.compile(r"^##\s", re.MULTILINE)
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")
_TOKEN_SPLIT_RE = re.compile(r"[\s—–|()]")
_EVIDENCE_SPEC_RE = re.compile(r"^([^:\s][^:]*?)(?::(\d+)(?:-(\d+))?)?$")

_STR: dict[str, Any] = {"type": "string"}
_STR_ARRAY: dict[str, Any] = {"type": "array", "items": _STR}
_RECORD_FIELD_LIMITS = (("metric", 200), ("run_id", 80), ("candidate_path", 1024), ("git_ref", 64))


def _obj_schema(str_fields: tuple[str, ...], extra: dict[str, Any] | None = None, *, required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": {**{k: _STR for k in str_fields}, **(extra or {})}, "required": required}


_RECORD_SCHEMA = _obj_schema(("summary", "metric", "run_id", "candidate_path", "git_ref"), required=["summary"])
_INCUMBENT_SCHEMA = _obj_schema(
    ("summary", "metric", "run_id", "candidate_path", "git_ref"),
    {"confirmation_run_ids": _STR_ARRAY},
    required=["summary"],
)
_DIAGNOSTIC_LEAD_SCHEMA = _obj_schema(
    ("summary", "metric", "run_id", "candidate_path", "git_ref", "scope"),
    required=["summary"],
)
_NEGATIVE_RESULT_SCHEMA = _obj_schema(
    ("record_id", "title", "observation", "scope", "explanation", "direction_id", "comparator", "falsified_prediction"),
    {"run_ids": _STR_ARRAY},
    required=["title", "observation", "scope", "explanation"],
)
_SHARED_RECORD_FIELDS = {
    "incumbent": _INCUMBENT_SCHEMA,
    "screening_lead": _RECORD_SCHEMA,
    "diagnostic_lead": _DIAGNOSTIC_LEAD_SCHEMA,
    "negative_result": _NEGATIVE_RESULT_SCHEMA,
}

CRITIC_SCHEMA = _obj_schema(("assessment_markdown",), {"selected_evidence": _STR_ARRAY}, required=["assessment_markdown"])
ACTOR_DECISION_SCHEMA = _obj_schema(
    ("work_order", "summary", "direction", "intent", "decision", "scope_status", "prev_outcome", "metric", "stretch_target"),
    {"action": {"type": "string", "enum": ["execute", "finish"]}, "clean_reset": {"type": "boolean"}, **_SHARED_RECORD_FIELDS},
    required=["action"],
)
EXEC_RESULT_SCHEMA = _obj_schema(
    ("summary", "body", "outcome", "metric", "artifact_path"),
    {"run_ids": _STR_ARRAY, "request_keys": _STR_ARRAY, **_SHARED_RECORD_FIELDS},
    required=["summary"],
)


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

    async def call_mcp(self, tool_name: str, tool_args: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        payload_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix="kvasir_mcp_", suffix=".json", delete=False
            ) as fh:
                json.dump(tool_args, fh, ensure_ascii=False)
                payload_path = Path(fh.name)
            return await self.exec_python(
                self.mcp_script,
                ["--smoke", "call", tool_name, "--json-file", str(payload_path)],
                timeout=timeout,
            )
        finally:
            if payload_path is not None:
                payload_path.unlink(missing_ok=True)

    async def cycle(self, action: str, *, timeout: float | None = None, **fields: Any) -> dict[str, Any]:
        payload = {
            "project": str(self.project),
            "action": action,
            "cycle_id": self.cycle_id,
            **{k: v for k, v in fields.items() if v is not None},
        }
        return await self.call_mcp("ka_research_cycle", payload, timeout=timeout)

    async def research_status(self, *, run_id: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        return await self.call_mcp(
            "ka_research_status",
            {"project": str(self.project), **({"run_id": run_id} if run_id else {})},
            timeout=timeout,
        )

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


def _read_text(path: Path, *, strip: bool = False) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text.strip() if strip else text


def _clean_str(value: Any, *, max_len: int | None = None) -> str | None:
    if not isinstance(value, str) or not (trimmed := value.strip()):
        return None
    return trimmed[:max_len] if max_len is not None else trimmed


def _valid_choice(value: Any, allowed: set[str]) -> str | None:
    text = _clean_str(value)
    return text if text in allowed else None


def _append_summary_note(base: str, note: str, *, max_len: int = 100_000) -> str:
    sep = "\n\n"
    if len(base) + len(sep) + len(note) <= max_len:
        return f"{base}{sep}{note}"
    keep_note = note[: max(1, max_len - len(sep) - 1)] if len(note) >= max_len - len(sep) else note
    keep_base = max(0, max_len - len(sep) - len(keep_note))
    prefix = base[:keep_base].rstrip()
    return (f"{prefix}{sep}{keep_note}" if prefix else keep_note)[:max_len]


def _sanitize_record(
    raw: Any,
    *,
    allow_scope: bool = False,
    allow_confirm_ids: bool = False,
    valid_run_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not (summary := _clean_str(raw.get("summary"), max_len=500)):
        return None
    limits = (*_RECORD_FIELD_LIMITS, ("scope", 300)) if allow_scope else _RECORD_FIELD_LIMITS
    out: dict[str, Any] = {"summary": summary, **{k: v for k, lim in limits if (v := _clean_str(raw.get(k), max_len=lim))}}
    if "run_id" in out:
        rid = out["run_id"]
        if not _SAFE_ID_RE.fullmatch(rid) or (valid_run_ids is not None and rid not in valid_run_ids):
            out.pop("run_id", None)
    if "git_ref" in out and not _SAFE_GIT_REF_RE.fullmatch(out["git_ref"]):
        out.pop("git_ref", None)
    if allow_confirm_ids and isinstance(raw.get("confirmation_run_ids"), list):
        primary_rid = out.get("run_id")
        cids = list(
            dict.fromkeys(
                t
                for item in raw["confirmation_run_ids"]
                if isinstance(item, str)
                and _SAFE_ID_RE.fullmatch(t := item.strip())
                and t != primary_rid
                and (valid_run_ids is None or t in valid_run_ids)
            )
        )[:20]
        if cids:
            out["confirmation_run_ids"] = cids
    return out


def _resolve_role_model(args: dict[str, Any], role: str) -> str:
    overrides = args.get("model_overrides")
    if isinstance(overrides, dict) and (override := _clean_str(overrides.get(role))):
        return override
    return _clean_str(args.get("model")) or "inherit"


def _parse_agent_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and (text := raw.strip()).startswith("{"):
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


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
        token = line[1:].split("`", 1)[0] if line.startswith("`") else _TOKEN_SPLIT_RE.split(line, maxsplit=1)[0]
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
        specs.append({"rel_path": rel_path, "start": start, "end": int(end_raw) if end_raw else start})
        if len(specs) >= SELECTED_EVIDENCE_MAX_ITEMS:
            break
    return specs


def _safe_project_file(canonical_project: Path, rel_path: str) -> Path | None:
    if not rel_path or "\\" in rel_path or "\x00" in rel_path:
        return None
    rel = Path(rel_path)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    try:
        cursor = canonical_project / rel
        while cursor != canonical_project:
            if cursor.is_symlink() or cursor.parent == cursor:
                return None
            cursor = cursor.parent
        resolved = (canonical_project / rel).resolve()
        if resolved == canonical_project or not resolved.is_relative_to(canonical_project) or not resolved.is_file():
            return None
    except (OSError, RuntimeError):
        return None
    return resolved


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
        if target is None or target.suffix.lower() == ".pdf":
            continue
        try:
            with target.open("rb") as fh:
                raw = fh.read(SELECTED_EVIDENCE_MAX_FILE_BYTES)
        except OSError:
            continue
        if b"\x00" in raw:
            continue
        text = raw.decode("utf-8", errors="replace")
        excerpt, label = text, str(spec["rel_path"])
        if spec.get("start") is not None:
            lines = text.splitlines()
            start_line = max(1, int(spec["start"]))
            end_line = min(len(lines), max(start_line, int(spec.get("end") or start_line)))
            excerpt = "\n".join(lines[start_line - 1 : end_line])
            label = f"{spec['rel_path']}:{start_line}-{end_line}"
        budget = min(SELECTED_EVIDENCE_MAX_ITEM_CHARS, SELECTED_EVIDENCE_MAX_TOTAL_CHARS - len(curated))
        curated += f"\n### Selected evidence {label}\n{excerpt[:budget]}\n"
    return curated or fallback_evidence


def _index_project_runs(project: Path) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    runs_dir = project / "Kvasir-agent" / "runs"
    if not runs_dir.is_dir():
        return {}, {}
    key_to_run: dict[str, str] = {}
    runs_by_id: dict[str, dict[str, Any]] = {}
    for run_file in sorted(runs_dir.glob("*/run.json")):
        try:
            rec = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("run_id") or run_file.parent.name).strip()
        if not rid or not _SAFE_ID_RE.fullmatch(rid):
            continue
        runs_by_id[rid] = rec
        key = rec.get("idempotency_key")
        if isinstance(key, str) and key:
            key_to_run[key] = rid
    return key_to_run, runs_by_id


def _scan_cycle_runs(project: Path, prefix: str) -> list[dict[str, Any]]:
    _, runs_by_id = _index_project_runs(project)
    matched: list[dict[str, Any]] = []
    for rid, rec in runs_by_id.items():
        key = rec.get("idempotency_key")
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        matched.append({"run_id": rid, "key": key, "status": str(rec.get("status") or "").strip()})
    return matched


def scan_round_runs(project: Path, prefix: str) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Scan `<project>/Kvasir-agent/runs/*/run.json` matching `prefix`."""
    entries = _scan_cycle_runs(project, prefix)
    request_keys = list(dict.fromkeys(e["key"] for e in entries))
    run_ids = list(dict.fromkeys(e["run_id"] for e in entries))
    active_runs = [e for e in entries if e["status"] not in TERMINAL_RUN_STATUSES]
    return request_keys, run_ids, active_runs


def _normalize_critic_output(raw: Any) -> str:
    default_msg = "Critic returned empty assessment; decide from actual files and results."
    if (parsed := _parse_agent_dict(raw)) is not None:
        md = _clean_str(parsed.get("assessment_markdown")) or ""
        extra_paths = [s for item in (parsed.get("selected_evidence") or []) if isinstance(item, str) and (s := item.strip())]
        if extra_paths and not _SELECTED_EVIDENCE_HEADING_RE.search(md):
            bullets = "\n".join(f"- `{p}`" for p in extra_paths[:SELECTED_EVIDENCE_MAX_ITEMS])
            md = f"{md}\n\n## Selected Evidence\n{bullets}".strip()
        return md or default_msg
    return raw.strip() if isinstance(raw, str) and raw.strip() else default_msg


def _build_critic_prompt(policy_text: str, observation_text: str) -> str:
    return "\n\n".join(
        p
        for p in (
            policy_text,
            observation_text,
            "Return a JSON object matching the required schema with `assessment_markdown` (Markdown including a "
            "`## Selected Evidence` section listing up to 8 key project-relative paths with optional `:start-end` ranges) "
            "and optional `selected_evidence` array.",
        )
        if p
    )


def _build_actor_prompt(
    policy_text: str,
    observation_text: str,
    assessment_md: str,
    assessment_path: str,
    curated_evidence: str,
) -> str:
    return "\n\n".join(
        p
        for p in (
            policy_text,
            observation_text,
            f"## Advisory critique\n{assessment_md}\n\nCritique file: {assessment_path}",
            f"## Original selected evidence\n{curated_evidence.strip()}" if curated_evidence.strip() else "",
            "Return a JSON object matching the required schema: set `action` to `\"execute\"` (with a complete "
            "`work_order`, `direction`, `intent`, `decision`, `scope_status`, optional `clean_reset`, optional pure-numeric "
            "`stretch_target`, optional `incumbent`/`diagnostic_lead`/`negative_result`) or `\"finish\"` (with a factual "
            "`summary` and optional `incumbent`/`diagnostic_lead`/`negative_result`).",
        )
        if p
    )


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
    sections = [policy_text] if policy_text else []
    brief_text = _read_text(Path(clean_brief_path), strip=True) if clean_reset and clean_brief_path else ""
    if brief_text:
        sections.append(brief_text)
    else:
        inc = status_view.get("incumbent")
        inc_line = (
            f"Protected incumbent (do not silently overwrite without restore path): {json.dumps(inc, ensure_ascii=False)}"
            if isinstance(inc, dict)
            else "Protected incumbent: none recorded yet."
        )
        direction_line = " | ".join(
            f"{label}: {actor_decision[key]}"
            for label, key in (("Direction", "direction"), ("Intent", "intent"), ("Decision", "decision"), ("Scope", "scope_status"))
            if actor_decision.get(key)
        )
        header_lines = [
            f"Project: {status_view.get('project') or Path(prep['round_dir']).parents[4]}",
            f"Cycle: {prep['cycle_id']}; round: {prep['round']}",
            *([direction_line] if direction_line else []),
            f"Request keys MUST begin with {prep['request_key_prefix']}",
            inc_line,
            f"Output directory: {prep['round_dir']}",
            f"Main artifact: {prep['artifact_path']}",
            *([f"Stretch target (pure quantitative target — zero prescribed method): {stretch_target}"] if stretch_target else []),
        ]
        sections.append("\n".join(header_lines))
        if goal_text := _clean_str(status_view.get("goal")):
            sections.append(f"Goal and hard constraints:\n{goal_text}")
    sections.extend([
        f"Work order file: {work_order_path}\n\n{work_order_text}",
        "Write your complete handover to the main artifact path above, then return a JSON object matching the required "
        "schema (`summary`, optional full `body` fallback if writing fails, `outcome`, `metric`, `run_ids`, "
        "`request_keys`, optional `incumbent`/`diagnostic_lead`/`negative_result`).",
    ])
    return "\n\n".join(sections)


def _merge_round_identifiers(
    project: Path,
    cycle_id: str,
    scanned_keys: list[str],
    scanned_ids: list[str],
    exec_result: dict[str, Any],
) -> tuple[list[str], list[str]]:
    key_to_run, runs_by_id = _index_project_runs(project)
    keys = dict.fromkeys(scanned_keys)
    run_ids = dict.fromkeys(scanned_ids)
    for raw in exec_result.get("request_keys") or []:
        if isinstance(raw, str) and (t := raw.strip()).startswith(f"{cycle_id}-") and len(t) <= 120 and t in key_to_run:
            keys[t] = None
            run_ids[key_to_run[t]] = None
    for raw in exec_result.get("run_ids") or []:
        if isinstance(raw, str) and _SAFE_ID_RE.fullmatch(t := raw.strip()) and t in runs_by_id:
            run_ids[t] = None
    return list(keys)[:100], list(run_ids)[:100]


class _CycleRunner:
    def __init__(
        self,
        *,
        bridge: CycleMcpBridge,
        agent: Callable[..., Any],
        phase: Callable[[str], Any],
        log: Callable[..., Any],
        models: dict[str, str],
        policies: dict[str, str],
        effective_poll: float,
        allow_auto_negative: bool,
    ) -> None:
        self.bridge = bridge
        self.agent = agent
        self.phase = phase
        self.log = log
        self.models = models
        self.policies = policies
        self.effective_poll = effective_poll
        self.allow_auto_negative = allow_auto_negative
        self.registered_negatives: list[dict[str, Any]] = []

    async def _invoke(self, prompt: str, schema: dict[str, Any], role: str, type_name: str, model: str) -> Any:
        return await _base.await_agent_handle(
            self.agent(prompt=prompt, schema=schema, role=role, type_name=type_name, workspace="inherit", model=model)
        )

    async def _check_pause(self, status_doc: dict[str, Any], pause_reason: str) -> tuple[dict[str, Any], str] | None:
        if not status_doc.get("pause_requested") and status_doc.get("status") == "active":
            return None
        final = status_doc
        if status_doc.get("status") == "active":
            reason = None if status_doc.get("error") else pause_reason
            paused = await self.bridge.cycle("pause", reason=reason)
            if paused.get("ok"):
                final = paused
        if status_doc.get("pause_requested") or final.get("status") == "paused":
            return final, "paused"
        return final, str(final.get("status") or "stopped")

    async def _pause_on_error(self, fallback: dict[str, Any], reason: str) -> dict[str, Any]:
        paused = await self.bridge.cycle("pause", reason=reason)
        return paused if paused.get("ok") else fallback

    async def _wait_for_runs(
        self,
        round_prefix: str,
        *,
        pre_existing_keys: set[str] | None = None,
        pre_existing_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        cycle_prefix = f"{self.bridge.cycle_id}-"
        prev_keys = pre_existing_keys or set()
        prev_ids = pre_existing_ids or set()
        stopped = False
        timed_out = False
        while True:
            _, _, active_runs = scan_round_runs(self.bridge.project, cycle_prefix)
            if not active_runs:
                break
            still_active: list[str] = []
            for item in active_runs:
                rid = item["run_id"]
                st = await self.bridge.research_status(run_id=rid)
                run_info = st.get("run") if isinstance(st.get("run"), dict) else {}
                live_status = str(st.get("status") or run_info.get("status") or item.get("status") or "")
                if live_status not in TERMINAL_RUN_STATUSES:
                    still_active.append(rid)
            if not still_active:
                break
            cycle_st = await self.bridge.cycle("status")
            if cycle_st.get("ok"):
                stopped = cycle_st.get("status") == "stopped"
                timed_out = not stopped and int(cycle_st.get("remaining_ms") or 0) <= 0
            if stopped or timed_out:
                for rid in still_active:
                    res = await self.bridge.stop_run(rid)
                    if not res.get("ok"):
                        self.log(f"Warning: failed to stop managed run {rid}: {res.get('error')}")
                break
            await asyncio.sleep(max(0.01, self.effective_poll))
        entries = _scan_cycle_runs(self.bridge.project, cycle_prefix)
        round_entries = [
            e
            for e in entries
            if e["key"].startswith(round_prefix) or e["key"] not in prev_keys or e["run_id"] not in prev_ids
        ]
        keys = list(dict.fromkeys(e["key"] for e in round_entries))
        run_ids = list(dict.fromkeys(e["run_id"] for e in round_entries))
        return {"request_keys": keys, "run_ids": run_ids, "stopped": stopped, "timed_out": timed_out}

    async def _maybe_register_negative(
        self,
        round_dir: Path,
        round_num: int,
        raw_negative: Any,
        default_direction: str | None,
        default_run_ids: list[str],
    ) -> None:
        if not self.allow_auto_negative or not isinstance(raw_negative, dict):
            return
        req = {k: _clean_str(raw_negative.get(k), max_len=4096) for k in ("title", "observation", "scope", "explanation")}
        if not all(req.values()):
            return
        raw_id = _clean_str(raw_negative.get("record_id"))
        record_id = raw_id if raw_id and _SAFE_ID_RE.fullmatch(raw_id) else f"neg_{self.bridge.cycle_id}_r{round_num:04d}"
        md_path, spec_path = round_dir / "negative-result.md", round_dir / "negative-result.json"

        opt = {k: v for k in ("comparator", "falsified_prediction") if (v := _clean_str(raw_negative.get(k), max_len=4096))}
        md_lines = [
            f"# {req['title']}",
            "",
            f"- **Observation**: {req['observation']}",
            f"- **Scope**: {req['scope']}",
            f"- **Explanation**: {req['explanation']}",
            *(f"- **{lbl}**: {opt[k]}" for k, lbl in (("comparator", "Comparator"), ("falsified_prediction", "Falsified prediction")) if k in opt),
        ]
        _base.atomic_write_text(md_path, "\n".join(md_lines) + "\n")

        metadata: dict[str, Any] = {k: req[k] for k in ("observation", "scope", "explanation")}
        raw_dir = _clean_str(raw_negative.get("direction_id")) or default_direction
        if raw_dir and _SAFE_ID_RE.fullmatch(raw_dir):
            metadata["direction_id"] = raw_dir
        metadata.update(opt)

        canonical = self.bridge.project.resolve()
        rel_md = md_path.resolve().relative_to(canonical).as_posix()
        rel_spec = spec_path.resolve().relative_to(canonical).as_posix()
        spec_doc: dict[str, Any] = {
            "schema_version": 1,
            "record_id": record_id,
            "kind": "negative_result",
            "title": req["title"],
            "content": {"path": rel_md},
            "dependencies": [],
            "metadata": metadata,
        }
        _, runs_by_id = _index_project_runs(self.bridge.project)
        raw_rids = raw_negative.get("run_ids") if isinstance(raw_negative.get("run_ids"), list) else default_run_ids
        unique_rids = list(
            dict.fromkeys(
                t
                for r in raw_rids
                if isinstance(r, str) and _SAFE_ID_RE.fullmatch(t := r.strip()) and t in runs_by_id
            )
        )[:100]
        if unique_rids:
            spec_doc["run_ids"] = unique_rids

        _base.atomic_write_text(spec_path, json.dumps(spec_doc, indent=2, ensure_ascii=False) + "\n")
        res = await self.bridge.register_negative_result(rel_spec)
        if not res.get("ok"):
            self.log(f"Warning: negative_result registration failed for {record_id}: {res.get('error')}")
            self.registered_negatives.append({"ok": False, "record_id": record_id, "error": res.get("error")})
        else:
            self.registered_negatives.append({"ok": True, "record_id": record_id, "spec_path": str(spec_path), "result": res})

    async def _call_with_guardrail_retry(
        self,
        action: str,
        kwargs: dict[str, Any],
        *,
        max_retries: int = 4,
    ) -> dict[str, Any]:
        payload = dict(kwargs)
        seen_errors: set[str] = set()
        res: dict[str, Any] = {}
        for _ in range(max_retries + 1):
            res = await self.bridge.cycle(action, **payload)
            err_type = str(res.get("error_type") or "")
            if res.get("ok") or err_type not in GUARDRAIL_ERROR_TYPES or err_type in seen_errors:
                return res
            seen_errors.add(err_type)
            err_msg = str(res.get("error") or err_type)
            self.log(f"Guardrail blocked {action} ({err_type}); retrying with adjusted metadata.")
            if err_type == "scope_narrowed_incumbent":
                demoted = payload.pop("incumbent", None)
                if isinstance(demoted, dict) and not payload.get("diagnostic_lead"):
                    clean_demoted = {k: v for k, v in demoted.items() if k != "confirmation_run_ids"}
                    payload["diagnostic_lead"] = {**clean_demoted, "scope": str(payload.get("scope_status") or "narrowed")[:300]}
            elif err_type == "replayed_incumbent_forbidden":
                demoted = payload.pop("incumbent", None)
                if isinstance(demoted, dict) and not payload.get("screening_lead"):
                    payload["screening_lead"] = {k: v for k, v in demoted.items() if k != "confirmation_run_ids"}
            else:
                payload.pop("decision", None)
            if action in {"record_round", "finish"}:
                base_summary = str(payload.get("summary") or ("Research cycle completed." if action == "finish" else "Completed round"))
                payload["summary"] = _append_summary_note(base_summary, f"[guardrail:{err_type}] {err_msg}")
        return res

    async def _record_round_resilient(self, record_kwargs: dict[str, Any]) -> dict[str, Any]:
        return await self._call_with_guardrail_retry("record_round", record_kwargs)

    async def _finish(self, round_dir: Path, round_num: int, actor_decision: dict[str, Any]) -> dict[str, Any]:
        await self._maybe_register_negative(
            round_dir, round_num, actor_decision.get("negative_result"), _clean_str(actor_decision.get("direction"), max_len=80), []
        )
        _, runs_by_id = _index_project_runs(self.bridge.project)
        valid_ids = set(runs_by_id)
        finish_kwargs = {
            "summary": _clean_str(actor_decision.get("summary"), max_len=100_000) or "Research cycle completed.",
            "direction": _clean_str(actor_decision.get("direction"), max_len=80),
            "scope_status": _valid_choice(actor_decision.get("scope_status"), VALID_SCOPE_STATUSES),
            "prev_outcome": _valid_choice(actor_decision.get("prev_outcome"), VALID_OUTCOMES),
            "incumbent": _sanitize_record(actor_decision.get("incumbent"), allow_confirm_ids=True, valid_run_ids=valid_ids),
            "screening_lead": _sanitize_record(actor_decision.get("screening_lead"), valid_run_ids=valid_ids),
            "diagnostic_lead": _sanitize_record(actor_decision.get("diagnostic_lead"), allow_scope=True, valid_run_ids=valid_ids),
        }
        fin = await self._call_with_guardrail_retry("finish", {k: v for k, v in finish_kwargs.items() if v is not None})
        if not fin.get("ok"):
            if fin.get("error_type") == "invalid_state":
                st = await self.bridge.cycle("status")
                if st.get("ok") and st.get("status") in TERMINAL_CYCLE_STATUSES:
                    return st
            raise RuntimeError(f"finish failed: {fin.get('error')}")
        self.log(f"Cycle {self.bridge.cycle_id} finished: report={fin.get('report_path')}")
        return fin

    async def _run_cleanup(self, label: str, coro: Any) -> None:
        task = asyncio.create_task(coro)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        except Exception as exc:
            self.log(f"Warning: {label} failed: {str(exc)[:200]}")

    async def _stop_active_cycle_runs(self) -> None:
        _, _, active_runs = scan_round_runs(self.bridge.project, f"{self.bridge.cycle_id}-")
        for item in active_runs:
            rid = item["run_id"]
            try:
                res = await self.bridge.stop_run(rid)
                if not res.get("ok"):
                    self.log(f"Warning: failed to stop managed run {rid} on abort: {res.get('error')}")
            except Exception as exc:
                self.log(f"Warning: error stopping managed run {rid} on abort: {str(exc)[:200]}")

    async def _execute_and_record(
        self,
        prep: dict[str, Any],
        cur_status: dict[str, Any],
        actor_decision: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None, bool]:
        round_num = int(prep["round"])
        round_dir, work_order_path, artifact_path = Path(prep["round_dir"]), Path(prep["work_order_path"]), Path(prep["artifact_path"])
        clean_reset = bool(actor_decision.get("clean_reset", False))
        stretch_target = _clean_str(actor_decision.get("stretch_target"), max_len=160)
        clean_work_dir: str | None = None
        clean_brief_path: str | None = None

        pre_keys, pre_ids, _ = scan_round_runs(self.bridge.project, f"{self.bridge.cycle_id}-")
        _, pre_runs_by_id = _index_project_runs(self.bridge.project)
        pre_valid_ids = set(pre_runs_by_id)
        pre_exec_kwargs = {
            k: v
            for k, v in (
                ("prev_outcome", _valid_choice(actor_decision.get("prev_outcome"), VALID_OUTCOMES)),
                ("incumbent", _sanitize_record(actor_decision.get("incumbent"), allow_confirm_ids=True, valid_run_ids=pre_valid_ids)),
                ("screening_lead", _sanitize_record(actor_decision.get("screening_lead"), valid_run_ids=pre_valid_ids)),
                ("diagnostic_lead", _sanitize_record(actor_decision.get("diagnostic_lead"), allow_scope=True, valid_run_ids=pre_valid_ids)),
                ("clean_reset", True if clean_reset else None),
                ("stretch_target", stretch_target if clean_reset else None),
            )
            if v is not None
        }
        exec_started = await self._call_with_guardrail_retry("begin_execution", pre_exec_kwargs)
        if not exec_started.get("ok"):
            st = await self.bridge.cycle("status")
            if st.get("ok") and st.get("status") != "active":
                return st, str(st.get("status")), False
            if clean_reset:
                err_msg = f"stage_clean_reset failed: {exec_started.get('error')}"
                self.log(f"Round {round_num} {err_msg}; pausing cycle.")
                paused = await self._pause_on_error(st if st.get("ok") else cur_status, err_msg)
                return paused, "clean_reset_error", False
            raise RuntimeError(f"begin_execution failed for round {round_num}: {exec_started.get('error')}")
        if exec_started.get("budget_exhausted") or exec_started.get("status") != "active":
            reason = "budget_exhausted" if exec_started.get("budget_exhausted") else str(exec_started.get("status"))
            return exec_started, reason, False
        if clean_reset:
            clean_work_dir, clean_brief_path = exec_started.get("clean_work_dir"), exec_started.get("clean_brief_path")

        in_executing = True
        try:
            work_order_text = (
                _clean_str(actor_decision.get("work_order"))
                or _clean_str(actor_decision.get("summary"))
                or f"Execute bounded investigation for round {round_num}."
            )
            _base.atomic_write_text(work_order_path, work_order_text.rstrip() + "\n")

            self.phase(f"round-{round_num:04d}-executor")
            exec_prompt = _build_executor_prompt(
                policy_text=self.policies["executor"],
                prep=prep,
                status_view={**cur_status, **exec_started, "project": str(self.bridge.project)},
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
                raw_exec = await self._invoke(exec_prompt, EXEC_RESULT_SCHEMA, f"R{round_num} Executor", "self", self.models["executor"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                exec_error = str(exc)[:600]
                self.log(f"Round {round_num} executor failed: {exec_error[:200]}")

            exec_result = _parse_agent_dict(raw_exec) or {}
            if not exec_result and isinstance(raw_exec, str) and raw_exec.strip():
                exec_result = {"summary": raw_exec.strip().splitlines()[0][:500], "body": raw_exec.strip()}
            if exec_error and not exec_result:
                exec_result = {"summary": f"Executor failed: {exec_error[:240]}", "body": exec_error, "outcome": "partial"}

            if not _read_text(artifact_path, strip=True):
                fallback_body = (
                    _clean_str(exec_result.get("body"))
                    or _clean_str(exec_result.get("summary"))
                    or exec_error
                    or f"Round {round_num} executor finished without writing artifact.md."
                )
                _base.atomic_write_text(artifact_path, fallback_body.rstrip() + "\n")

            wait_info = await self._wait_for_runs(
                str(prep["request_key_prefix"]),
                pre_existing_keys=set(pre_keys),
                pre_existing_ids=set(pre_ids),
            )
            post_exec = await self.bridge.cycle("status")
            if wait_info["stopped"] or (post_exec.get("ok") and post_exec.get("status") in TERMINAL_CYCLE_STATUSES):
                in_executing = False
                final_st = post_exec if post_exec.get("ok") else cur_status
                return final_st, str(final_st.get("status") or "stopped"), False

            request_keys, run_ids = _merge_round_identifiers(
                self.bridge.project, self.bridge.cycle_id, wait_info["request_keys"], wait_info["run_ids"], exec_result
            )
            _, runs_by_id = _index_project_runs(self.bridge.project)
            valid_ids = set(runs_by_id)

            direction = _clean_str(actor_decision.get("direction"), max_len=80)
            round_summary = (
                _clean_str(exec_result.get("summary"), max_len=100_000)
                or _clean_str(actor_decision.get("summary"), max_len=100_000)
                or f"Completed round {round_num}."
            )
            if clean_work_dir:
                round_summary = _append_summary_note(round_summary, f"Clean workspace: {clean_work_dir}")

            record_kwargs = {
                "summary": round_summary,
                "direction": direction,
                "intent": _valid_choice(actor_decision.get("intent"), VALID_INTENTS),
                "decision": _valid_choice(actor_decision.get("decision"), VALID_DECISIONS),
                "scope_status": _valid_choice(actor_decision.get("scope_status"), VALID_SCOPE_STATUSES),
                "outcome": (
                    _valid_choice(exec_result.get("outcome"), VALID_OUTCOMES)
                    or ("partial" if (exec_error or wait_info["timed_out"] or wait_info["stopped"]) else "completed")
                ),
                "metric": _clean_str(exec_result.get("metric"), max_len=200) or _clean_str(actor_decision.get("metric"), max_len=200),
                "assessment_path": str(prep["assessment_path"]),
                "work_order_path": str(work_order_path),
                "artifact_path": str(artifact_path),
                "request_keys": request_keys or None,
                "run_ids": run_ids or None,
                "incumbent": _sanitize_record(exec_result.get("incumbent"), allow_confirm_ids=True, valid_run_ids=valid_ids),
                "screening_lead": _sanitize_record(exec_result.get("screening_lead"), valid_run_ids=valid_ids),
                "diagnostic_lead": _sanitize_record(exec_result.get("diagnostic_lead"), allow_scope=True, valid_run_ids=valid_ids),
                "clean_reset": True if clean_reset else None,
                "stretch_target": stretch_target,
            }
            rec = await self._record_round_resilient({k: v for k, v in record_kwargs.items() if v is not None})
            if not rec.get("ok"):
                if rec.get("error_type") == "invalid_state":
                    st = await self.bridge.cycle("status")
                    if st.get("ok") and st.get("status") in TERMINAL_CYCLE_STATUSES:
                        in_executing = False
                        return st, str(st.get("status")), False
                raise RuntimeError(f"record_round failed for round {round_num}: {rec.get('error')}")
            in_executing = False
        except BaseException:
            if in_executing:
                await self._run_cleanup("stop active cycle runs", self._stop_active_cycle_runs())
            raise

        neg = exec_result.get("negative_result") or actor_decision.get("negative_result")
        await self._maybe_register_negative(round_dir, round_num, neg, direction, run_ids)

        if wait_info["stopped"] or rec.get("status") == "stopped":
            return rec, "stopped", True
        if rec.get("pause_requested") or rec.get("status") == "paused":
            return rec, "paused", True
        if rec.get("exhausted") or rec.get("status") == "limited":
            return rec, "budget_exhausted", True
        return rec, None, True

    async def run(self, conversation_id: str, step_index: Any) -> dict[str, Any]:
        init_status = await self.bridge.cycle("status")
        if not init_status.get("ok"):
            raise RuntimeError(f"Failed to read cycle status for {self.bridge.cycle_id}: {init_status.get('error')}")
        if init_status.get("status") != "active" or init_status.get("pause_requested"):
            return {
                "ok": True,
                "cycle_id": self.bridge.cycle_id,
                "status": init_status.get("status"),
                "exit_reason": "not_active",
                "rounds_executed": 0,
                "conversation_id": conversation_id,
                "step_index": step_index,
            }

        managed_set = await self.bridge.cycle("set_workflow_managed", workflow_managed=True)
        if not managed_set.get("ok"):
            self.log(f"Warning: could not set workflow_managed=true: {managed_set.get('error')}")

        rounds_executed = 0
        exit_reason = "completed"
        final_payload: dict[str, Any] = dict(init_status)

        try:
            while True:
                cur_status = await self.bridge.cycle("status")
                if not cur_status.get("ok"):
                    raise RuntimeError(f"Failed to poll cycle status: {cur_status.get('error')}")
                final_payload = cur_status
                if stop := await self._check_pause(cur_status, "Pause requested during research cycle workflow."):
                    final_payload, exit_reason = stop
                    break

                self.phase("prepare-round")
                prep = await self.bridge.cycle("prepare_round")
                if not prep.get("ok"):
                    if prep.get("error_type") == "invalid_state":
                        st = await self.bridge.cycle("status")
                        if st.get("ok") and st.get("status") != "active":
                            final_payload, exit_reason = st, str(st.get("status"))
                            break
                    raise RuntimeError(f"prepare_round failed: {prep.get('error')}")
                final_payload = prep
                if prep.get("budget_exhausted") or prep.get("status") != "active":
                    exit_reason = "budget_exhausted" if prep.get("budget_exhausted") else str(prep.get("status"))
                    break

                round_num = int(prep["round"])
                round_tag = f"{round_num:04d}"
                assessment_path = Path(prep["assessment_path"])
                observation_text = _read_text(Path(prep["observation_path"]))

                self.phase(f"round-{round_tag}-critic")
                try:
                    raw_critic = await self._invoke(
                        _build_critic_prompt(self.policies["critic"], observation_text),
                        CRITIC_SCHEMA,
                        f"R{round_num} Critic",
                        "research",
                        self.models["critic"],
                    )
                    assessment_md = _normalize_critic_output(raw_critic)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    assessment_md = f"Critic unavailable; decide from actual files and results.\n{str(exc)[:400]}"
                    self.log(f"Round {round_num} critic failed: {str(exc)[:200]}")

                curated_evidence = load_selected_evidence(self.bridge.project, assessment_md)
                _base.atomic_write_text(assessment_path, assessment_md.rstrip() + "\n\n## Original evidence\n" + curated_evidence)

                self.phase(f"round-{round_tag}-actor")
                try:
                    raw_actor = await self._invoke(
                        _build_actor_prompt(
                            self.policies["actor"], observation_text, assessment_md, str(assessment_path), curated_evidence
                        ),
                        ACTOR_DECISION_SCHEMA,
                        f"R{round_num} Actor",
                        "research",
                        self.models["actor"],
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.log(f"Round {round_num} actor failed; pausing cycle: {str(exc)[:200]}")
                    final_payload = await self._pause_on_error(final_payload, f"Actor failed in round {round_num}: {str(exc)[:240]}")
                    exit_reason = "actor_error"
                    break

                actor_decision = _parse_agent_dict(raw_actor)
                actor_action = _clean_str(actor_decision.get("action")) if actor_decision else None
                if actor_decision is None or actor_action not in {"execute", "finish"}:
                    self.log(f"Round {round_num} actor returned invalid decision; pausing cycle.")
                    final_payload = await self._pause_on_error(final_payload, "Actor returned without a valid execute/finish decision.")
                    exit_reason = "actor_invalid_decision"
                    break

                if actor_action == "finish":
                    pre_finish = await self.bridge.cycle("status")
                    if pre_finish.get("ok") and (stop := await self._check_pause(pre_finish, "Pause requested before cycle finish.")):
                        final_payload, exit_reason = stop
                        break
                    self.phase(f"round-{round_tag}-finish")
                    final_payload = await self._finish(Path(prep["round_dir"]), round_num, actor_decision)
                    exit_reason = "finished" if final_payload.get("status") == "completed" else str(final_payload.get("status") or "stopped")
                    break

                pre_exec = await self.bridge.cycle("status")
                if pre_exec.get("ok") and (stop := await self._check_pause(pre_exec, "Pause requested before executor launch.")):
                    final_payload, exit_reason = stop
                    break

                final_payload, round_exit, executed = await self._execute_and_record(prep, cur_status, actor_decision)
                if executed:
                    rounds_executed += 1
                if round_exit is not None:
                    exit_reason = round_exit
                    break
        finally:
            await self._run_cleanup(
                "clear workflow_managed",
                self.bridge.cycle("set_workflow_managed", workflow_managed=False),
            )

        return {
            "ok": True,
            "cycle_id": self.bridge.cycle_id,
            "status": final_payload.get("status"),
            "exit_reason": exit_reason,
            "rounds_executed": rounds_executed,
            "round": final_payload.get("round"),
            "launches": final_payload.get("launches"),
            "ledger_path": final_payload.get("ledger_path"),
            "conversation_id": conversation_id,
            "step_index": step_index,
            "model_overrides": self.models,
            "registered_negative_results": self.registered_negatives,
            **{
                k: final_payload[k]
                for k in ("report_path", "claim_map_path", "claim_map_verification", "incumbent", "promotion_diagnostics")
                if k in final_payload
            },
            **({"error": final_payload["error"]} if final_payload.get("error") else {}),
        }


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
    bridge = CycleMcpBridge(
        kvasir_root=kvasir_root,
        project=project,
        cycle_id=cycle_id,
        python_bin=await _base.resolve_python_bin(args),
    )
    runner = _CycleRunner(
        bridge=bridge,
        agent=agent,
        phase=phase,
        log=log,
        models={r: _resolve_role_model(args, r) for r in ("critic", "actor", "executor")},
        policies={r: _read_text(kvasir_root / "policies" / f"{r}.md", strip=True) for r in ("critic", "actor", "executor")},
        effective_poll=float(args.get("run_poll_seconds", DEFAULT_RUN_POLL_SECONDS) if run_poll_seconds is None else run_poll_seconds),
        allow_auto_negative=bool(args.get("allow_auto_negative_result", True)),
    )
    return await runner.run(conversation_id, step_index)
