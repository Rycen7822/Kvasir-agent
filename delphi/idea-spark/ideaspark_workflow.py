"""Stdlib-only AGY run_workflow supervisor for Delphi Idea-Spark.

Supports all three Idea-Spark modes (`open_discussion`, `breadth_exploration`,
and two-stage `deep_exploration`) while preserving Main Agent ownership of
fuzzy choices and model tier overrides via `args`.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import random
import re
import sqlite3
import sys
import tempfile
from typing import Any, Callable
import uuid


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parents[1] / "_workflow_base.py"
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

DEFAULT_REVIEWERS = (
    "PriorArtBreaker",
    "FeasibilityBreaker",
    "SkepticalAC",
    "ExperimentPlanner",
)

DEFAULT_MODEL_TIERS: dict[str, str] = {
    "default": "inherit",
    "reader": "flash",
    "planner": "flash",
    "portfolio_writer": "flash",
    "ideator_track_b": "inherit",
    "ideator_track_a": "inherit",
    "ideator": "inherit",
    "innovator": "inherit",
    "gap_finder": "inherit",
    "reviewer": "inherit",
    "breadth_reviewer": "inherit",
    "author_advocate": "inherit",
    "adjudicator": "inherit",
    "objection_validator": "pro",
    "feedback_auditor": "pro",
    "auditor": "pro",
    "gatekeeper": "pro",
    "proposal_writer": "pro",
    "proposal_auditor": "pro",
}

_BRIDGE_OP_RE = re.compile(r"\b(?:bridge|synthesis|synthesize|integrate|unify)\b", re.IGNORECASE)
_ALT_OPS = ("replace", "decouple", "subtractive_removal", "diagnostic", "empirical_analysis")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_DISPLAY_MATH_RE = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]", re.DOTALL)
_TRACK_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?(?:track|seed|ideator|agent|slot)\b[^\n]*$", re.I | re.M)
_VALID_GATE_DECISIONS = {"accepted", "rejected", "superseded", "retracted", "needs_more_evidence"}

_STR: dict[str, Any] = {"type": "string"}
_BOOL: dict[str, Any] = {"type": "boolean"}
_INT: dict[str, Any] = {"type": "integer"}
_STR_LIST: dict[str, Any] = {"type": "array", "items": _STR}


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


def _enum(values: list[str]) -> dict[str, Any]:
    return {"type": "string", "enum": values}


DELIVERY_TEXT_SCHEMA = _obj({"summary": _STR, "body": _STR}, ["summary"])
OPEN_REVIEWER_SCHEMA = _obj(
    {
        "has_blocking_objection": _BOOL,
        "defect_classes": _STR_LIST,
        "primary_origins": _STR_LIST,
        "blocking_objections": _STR_LIST,
        "unresolved_questions": _STR_LIST,
        "summary": _STR,
        "body": _STR,
    },
    ["has_blocking_objection", "primary_origins", "summary"],
)
VALIDATOR_SCHEMA = _obj(
    {
        "route_rejection_supported": _BOOL,
        "feedback_candidates": {"type": "array", "items": _obj({"id": _STR, "kind": _STR, "text": _STR}, ["id", "text"])},
        "unresolved_needs": _STR_LIST,
        "summary": _STR,
        "body": _STR,
    },
    ["route_rejection_supported", "feedback_candidates", "summary"],
)
AUDITOR_SCHEMA = _obj(
    {
        "issue_review_assessment": _enum(["upheld", "disputed", "uncertain"]),
        "route_rejection_upheld": _BOOL,
        "bundle_status": _enum(["released", "audit_blocked"]),
        "released_feedback_ids": _STR_LIST,
        "withheld_feedback_ids": _STR_LIST,
        "unresolved_needs": _STR_LIST,
        "summary": _STR,
        "body": _STR,
    },
    ["issue_review_assessment", "route_rejection_upheld", "bundle_status", "released_feedback_ids", "summary"],
)
REREVIEW_SCHEMA = _obj(
    {
        "resolved_issues": _STR_LIST,
        "unresolved_issues": _STR_LIST,
        "bloat_prune_items": _STR_LIST,
        "coverage_complete": _BOOL,
        "recommended_verdict": _STR,
        "summary": _STR,
        "body": _STR,
    },
    ["coverage_complete", "summary"],
)
GATEKEEPER_SCHEMA = _obj(
    {
        "gate_type": _STR,
        "decision": _enum(sorted(_VALID_GATE_DECISIONS)),
        "rationale": _STR,
        "coverage_complete": _BOOL,
        "summary": _STR,
        "body": _STR,
    },
    ["decision", "rationale", "coverage_complete"],
)
BREADTH_PLANNER_SCHEMA = _obj(
    {
        "obvious_blacklist": _STR_LIST,
        "seeds": {
            "type": "array",
            "items": _obj(
                {"id": _STR, "track": _enum(["A", "B"]), "direction": _STR, "op_type": _STR, "input_paths": _STR_LIST},
                ["track", "direction", "op_type"],
            ),
        },
    },
    ["obvious_blacklist", "seeds"],
)
BREADTH_REVIEWER_SCHEMA = _obj(
    {
        "card_evaluations": {
            "type": "array",
            "items": _obj(
                {
                    "card_id": _STR,
                    "scoop_level": _STR,
                    "parsimony": _INT,
                    "provisional_tier": _STR,
                    "weakest_dimension": _STR,
                    "strongest_objection": _STR,
                    "layer1_eliminate": _BOOL,
                    "layer1_reason": _STR,
                },
                ["card_id", "provisional_tier"],
            ),
        },
        "pairwise_comparisons": {
            "type": "array",
            "items": _obj({"card_a": _STR, "card_b": _STR, "winner": _enum(["A", "B", "tie"]), "rationale": _STR}, ["card_a", "card_b", "winner"]),
        },
        "bottom_half_discards": _STR_LIST,
        "summary": _STR,
        "body": _STR,
    },
    ["card_evaluations", "pairwise_comparisons", "summary"],
)
ADJUDICATOR_SCHEMA = _obj(
    {
        "tier1_card_ids": _STR_LIST,
        "tier2_card_ids": _STR_LIST,
        "tier3_card_ids": _STR_LIST,
        "polish_targets": {
            "type": "array",
            "items": _obj({"card_id": _STR, "target_dimension": _STR, "prune_instruction": _STR}, ["card_id", "prune_instruction"]),
        },
        "clusters": {
            "type": "array",
            "items": _obj({"cluster_name": _STR, "card_ids": _STR_LIST, "distilled_lesson": _STR}, ["cluster_name", "card_ids"]),
        },
        "rationale": _STR,
    },
    ["tier1_card_ids", "tier2_card_ids", "tier3_card_ids", "rationale"],
)
GAP_FINDER_SCHEMA = _obj(
    {
        "gaps": {"type": "array", "items": _obj({"gap_id": _STR, "title": _STR, "stakes": _STR}, ["gap_id", "title"])},
        "recommended_gap_id": _STR,
        "summary": _STR,
        "body": _STR,
    },
    ["gaps", "summary"],
)
DEEP_REVIEWER_SCHEMA = _obj(
    {
        "recommendation": _enum(["survive", "revise", "reject"]),
        "has_blocking_objection": _BOOL,
        "defect_classes": _STR_LIST,
        "weakest_dimension": _STR,
        "strongest_objection": _STR,
        "structural_requirement": _STR,
        "summary": _STR,
        "body": _STR,
    },
    ["recommendation", "has_blocking_objection", "summary"],
)
PROPOSAL_AUDITOR_SCHEMA = _obj(
    {
        "recommended_action": _enum(["ready_for_human", "revise_proposal", "return_to_innovator", "return_to_gap_finder", "incomplete"]),
        "coverage_complete": _BOOL,
        "audit_blocked": _BOOL,
        "approved_diagnoses": _STR_LIST,
        "prune_items": _STR_LIST,
        "structural_requirement": _STR,
        "unresolved_needs": _STR_LIST,
        "summary": _STR,
        "body": _STR,
    },
    ["recommended_action", "coverage_complete", "summary"],
)


class IdeaSparkBridge(_base.BaseCliBridge):
    """Async subprocess client for `<kvasir_root>/delphi/cli.py --state-dir ... call --json-file ...`."""

    async def _exec(self, cli_args: list[str], *, timeout: float = 120.0) -> dict[str, Any]:
        return await self.exec_python(self.cli_path, ["--state-dir", str(self.state_dir), *cli_args], timeout=timeout)

    async def call(
        self,
        action: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float = 120.0,
        **fields: Any,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {"project": str(self.project), "workflow": self.workflow, "action": action}
        if self.room_id is not None and action != "open":
            req["room_id"] = self.room_id
        for key, value in fields.items():
            if value is not None:
                req[key] = value
        if action in {"open", "prepare", "collect", "update"} and "request_id" not in req:
            req["request_id"] = f"wf_{uuid.uuid4().hex}"

        call_file = self.tmp_dir / f"call_{uuid.uuid4().hex}.json"
        input_file: Path | None = None
        try:
            if payload is not None:
                input_file = self.tmp_dir / f"input_{uuid.uuid4().hex}.json"
                input_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                req["input_path"] = str(input_file)
            call_file.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
            return await self._exec(["call", "--json-file", str(call_file)], timeout=timeout)
        finally:
            call_file.unlink(missing_ok=True)
            if input_file is not None:
                input_file.unlink(missing_ok=True)

    async def prepare(self, agent_id: str, *, role: str | None = None, payload: dict[str, Any]) -> dict[str, Any]:
        return _require_ok(await self.call("prepare", agent_id=agent_id, role=role, payload=payload), f"prepare({agent_id})")

    async def collect(self, receipt_paths: list[str]) -> dict[str, Any]:
        return _require_ok(await self.call("collect", receipt_paths=receipt_paths), "collect")

    async def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        return _require_ok(await self.call("update", payload=payload), "update")

    async def finish_room(self, payload: dict[str, Any]) -> dict[str, Any]:
        return _require_ok(await self.call("finish", payload=payload), "finish")


def _require_ok(result: dict[str, Any], label: str) -> dict[str, Any]:
    if not isinstance(result, dict) or not result.get("ok"):
        err = result.get("error") if isinstance(result, dict) else str(result)
        raise RuntimeError(f"Idea-Spark CLI {label} failed: {err}")
    return result


def _norm_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def resolve_model_tier(args: dict[str, Any], *role_keys: str) -> str:
    raw_tiers = args.get("model_tiers")
    user_tiers = (
        {_norm_key(k): v.strip() for k, v in raw_tiers.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
        if isinstance(raw_tiers, dict)
        else {}
    )
    for key in role_keys:
        norm = _norm_key(key)
        if norm in user_tiers:
            return user_tiers[norm]
    for key in role_keys:
        norm = _norm_key(key)
        if norm in DEFAULT_MODEL_TIERS:
            return DEFAULT_MODEL_TIERS[norm]
    if "default" in user_tiers:
        return user_tiers["default"]
    fallback = args.get("model")
    return fallback.strip() if isinstance(fallback, str) and fallback.strip() else DEFAULT_MODEL_TIERS["default"]


def _read_room_meta(db_path: str | None, room_id: str) -> dict[str, Any]:
    if not db_path or not Path(db_path).is_file():
        return {}
    try:
        with sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("select title, topic, status, metadata_json from rooms where room_id = ?", (room_id,)).fetchone()
            if not row:
                return {}
            meta = json.loads(row["metadata_json"]) if row["metadata_json"] else {}
            return {
                "title": str(row["title"] or ""),
                "topic": str(row["topic"] or ""),
                "status": str(row["status"] or ""),
                "metadata": meta if isinstance(meta, dict) else {},
            }
    except (OSError, ValueError, sqlite3.Error):
        return {}


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {"summary": value, "body": value}
    return {"summary": str(value or ""), "body": str(value or "")}


def ensure_written(file_path: Path, raw_result: Any, *, fallback_title: str) -> bool:
    """Guarantee a non-empty UTF-8 delivery file exists before `collect`."""
    try:
        if file_path.is_file() and file_path.read_text(encoding="utf-8", errors="replace").strip():
            return False
    except OSError:
        pass
    data = _as_dict(raw_result)
    body = next((data[k].strip() for k in ("body", "markdown", "report_markdown", "content", "rationale", "summary") if isinstance(data.get(k), str) and data[k].strip()), "")
    if not body:
        body = json.dumps(data, ensure_ascii=False, indent=2)
    text = body if body.startswith("#") else f"# {fallback_title}\n\n{body}\n"
    _base.atomic_write_text(file_path, text)
    return True


def _needs_bloat_rewrite(delivery: dict[str, Any], file_path: Path) -> tuple[bool, dict[str, Any]]:
    metrics = delivery.get("bloat_metrics")
    if not isinstance(metrics, dict):
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            metrics = {"word_count": 0, "display_equation_count": 0}
        else:
            stripped = _FENCED_CODE_RE.sub("", text)
            metrics = {
                "word_count": len(re.findall(r"\S+", text)),
                "display_equation_count": len(_DISPLAY_MATH_RE.findall(stripped)),
            }
    return (int(metrics.get("display_equation_count", 0)) > 0 or int(metrics.get("word_count", 0)) > 750), metrics


def _find_artifact(artifacts: list[dict[str, Any]], artifact_id: str | None = None, artifact_type: str | None = None) -> dict[str, Any] | None:
    if artifact_id:
        for item in artifacts:
            if item.get("artifact_id") == artifact_id:
                return item
    if artifact_type:
        for item in artifacts:
            if item.get("artifact_type") == artifact_type:
                return item
    return None


async def _link_artifact(bridge: IdeaSparkBridge, source_id: str, relation: str, target_id: str) -> None:
    if source_id != target_id:
        await bridge.update({"links": [{"source_artifact_id": source_id, "relation": relation, "target_artifact_id": target_id}]})


async def _register_external_card(
    bridge: IdeaSparkBridge,
    src_path: Path,
    *,
    goal: str,
    title: str,
    phase_name: str,
    round_id: str,
) -> tuple[str, str]:
    resolved = src_path.expanduser().resolve()
    if not resolved.is_file():
        raise RuntimeError(f"IdeaCard file does not exist: {resolved}")
    prep = await bridge.prepare(
        "parent",
        role="Parent",
        payload={
            "task": f"Register IdeaCard ({resolved.name}) for goal: {goal}",
            "title": title,
            "artifact_type": "IdeaCard",
            "inputs": [str(resolved)],
            "phase": phase_name,
            "round_id": round_id,
            "auto_covered_sources": False,
        },
    )
    _base.atomic_write_text(Path(prep["file_path"]), resolved.read_text(encoding="utf-8", errors="replace"))
    await bridge.collect([prep["receipt_path"]])
    return str(prep["artifact_id"]), str(prep["file_path"])


async def _run_parallel_agents(
    parallel_fn: Callable[..., Any] | None,
    agent_fn: Callable[..., Any],
    items: list[dict[str, Any]],
) -> list[Any]:
    if not items:
        return []
    if parallel_fn is not None:
        return list(
            await parallel_fn(
                items,
                lambda item: agent_fn(
                    prompt=item["prompt"],
                    schema=item["schema"],
                    role=item["role"],
                    workspace="inherit",
                    model=item["model"],
                ),
            )
        )
    return list(
        await asyncio.gather(
            *[
                _base.await_agent_handle(
                    agent_fn(
                        prompt=item["prompt"],
                        schema=item["schema"],
                        role=item["role"],
                        workspace="inherit",
                        model=item["model"],
                    )
                )
                for item in items
            ]
        )
    )


async def _deliver_batch(
    bridge: IdeaSparkBridge,
    agent_fn: Callable[..., Any],
    parallel_fn: Callable[..., Any] | None,
    specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not specs:
        return []
    prepared: list[dict[str, Any]] = []
    for spec in specs:
        payload: dict[str, Any] = {
            "task": spec["task"],
            "title": spec["title"],
            "artifact_type": spec["artifact_type"],
            "inputs": spec.get("inputs") or [],
            "phase": spec["phase_name"],
            "round_id": spec["round_id"],
        }
        if spec.get("auto_covered_sources") is not None:
            payload["auto_covered_sources"] = spec["auto_covered_sources"]
        prep = await bridge.prepare(spec["agent_id"], role=spec.get("role"), payload=payload)
        prompt = str(prep["instructions"])
        if spec.get("extra_prompt"):
            prompt = f"{prompt}\n\n{spec['extra_prompt']}"
        prompt += "\n\nReturn structured JSON matching the required schema via `finish` (include `body` if writing the file fails)."
        prepared.append({
            "spec": spec,
            "prep": prep,
            "prompt": prompt,
            "schema": spec["schema"],
            "role": spec.get("card_role") or spec.get("role") or spec["agent_id"],
            "model": spec["model"],
        })

    if len(prepared) == 1:
        item = prepared[0]
        raw_outputs = [
            await _base.await_agent_handle(
                agent_fn(
                    prompt=item["prompt"],
                    schema=item["schema"],
                    role=item["role"],
                    workspace="inherit",
                    model=item["model"],
                )
            )
        ]
    else:
        raw_outputs = await _run_parallel_agents(parallel_fn, agent_fn, prepared)

    fallbacks = [ensure_written(Path(item["prep"]["file_path"]), raw, fallback_title=item["spec"]["title"]) for item, raw in zip(prepared, raw_outputs)]
    collected = await bridge.collect([item["prep"]["receipt_path"] for item in prepared])
    deliveries = collected.get("deliveries") or []
    return [
        {
            "spec": item["spec"],
            "agent_id": item["spec"]["agent_id"],
            "role": item["spec"].get("role") or item["spec"]["agent_id"],
            "artifact_id": str(item["prep"]["artifact_id"]),
            "file_path": str(item["prep"]["file_path"]),
            "receipt_path": str(item["prep"]["receipt_path"]),
            "result": _as_dict(raw),
            "delivery": deliveries[idx] if idx < len(deliveries) else {},
            "used_fallback": fallbacks[idx],
        }
        for idx, (item, raw) in enumerate(zip(prepared, raw_outputs))
    ]


async def _deliver_one(bridge: IdeaSparkBridge, agent_fn: Callable[..., Any], **spec: Any) -> dict[str, Any]:
    return (await _deliver_batch(bridge, agent_fn, None, [spec]))[0]


def aggregate_review_origins(review_records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold shared-origin echoes to weight 1 and spotlight unique-origin findings."""
    by_origin: dict[str, list[dict[str, Any]]] = {}
    origin_labels: dict[str, str] = {}
    for rec in review_records:
        seen_for_rec: set[str] = set()
        for raw in rec["result"].get("primary_origins") or []:
            if not isinstance(raw, str) or not raw.strip():
                continue
            label = raw.strip()
            norm = re.sub(r"\s+", " ", label.lower())
            if norm in seen_for_rec:
                continue
            seen_for_rec.add(norm)
            origin_labels.setdefault(norm, label)
            by_origin.setdefault(norm, []).append(rec)

    lone_origins: list[dict[str, Any]] = []
    shared_echoes: list[dict[str, Any]] = []
    alias_links: list[dict[str, str]] = []
    for norm, recs in by_origin.items():
        label = origin_labels[norm]
        if len(recs) == 1:
            rec = recs[0]
            lone_origins.append({
                "origin": label,
                "reviewer": rec["role"],
                "artifact_id": rec["artifact_id"],
                "has_blocking_objection": bool(rec["result"].get("has_blocking_objection")),
            })
        else:
            count = len(recs)
            canonical_id = recs[0]["artifact_id"]
            for dup in recs[1:]:
                if dup["artifact_id"] != canonical_id:
                    alias_links.append({"source_artifact_id": dup["artifact_id"], "relation": "aliases", "target_artifact_id": canonical_id})
            shared_echoes.append({
                "origin": label,
                "reviewers": [r["role"] for r in recs],
                "artifact_ids": [r["artifact_id"] for r in recs],
                "count": count,
                "annotation": f"[shared-origin echo x{count} -> weight 1]",
            })

    lines = ["## Origin-Deduplicated Triage Summary", "### Lone-Origin Spotlight (Unique Specialist Findings — Top Priority)"]
    if lone_origins:
        for item in lone_origins:
            tag = " [BLOCKING]" if item["has_blocking_objection"] else ""
            lines.append(f"- `{item['reviewer']}` (`{item['artifact_id']}`): {item['origin']}{tag}")
    else:
        lines.append("- (none)")
    lines.append("### Folded Shared-Origin Echoes (Collapsed to Weight 1)")
    if shared_echoes:
        for item in shared_echoes:
            lines.append(f"- {item['annotation']} origin=`{item['origin']}` across {', '.join(item['reviewers'])} ({', '.join(item['artifact_ids'])})")
    else:
        lines.append("- (none)")
    return {"lone_origins": lone_origins, "shared_echoes": shared_echoes, "alias_links": alias_links, "markdown": "\n".join(lines)}


async def _run_validation_audit_pair(
    bridge: IdeaSparkBridge,
    agent_fn: Callable[..., Any],
    args: dict[str, Any],
    *,
    goal: str,
    target_artifact_ids: list[str],
    input_paths: list[str],
    round_id: str,
    phase_prefix: str,
    context_summary: str,
) -> dict[str, Any]:
    val_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id=f"objection-validator-{round_id}",
        role="ObjectionValidator",
        artifact_type="ObjectionValidation",
        title=f"Objection validation ({round_id})",
        task=(
            f"Independently verify blocking objections for goal: {goal}. "
            "Drop `not_real` allegations and `parameter` nitpicks; separate `impossibility` vs `regime`; "
            "emit exact IDed `feedback_candidates`."
        ),
        inputs=input_paths,
        phase_name=f"{phase_prefix}_validate",
        round_id=round_id,
        schema=VALIDATOR_SCHEMA,
        model=resolve_model_tier(args, "objection_validator", "auditor"),
        extra_prompt=context_summary,
    )
    val_links = [
        {"source_artifact_id": val_rec["artifact_id"], "relation": "validates", "target_artifact_id": tid}
        for tid in target_artifact_ids
        if tid != val_rec["artifact_id"]
    ]
    if val_links:
        await bridge.update({"links": val_links})

    candidates = val_rec["result"].get("feedback_candidates") or []
    candidate_map = {str(item["id"]): str(item["text"]) for item in candidates if isinstance(item, dict) and item.get("id") and item.get("text")}
    aud_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id=f"feedback-auditor-{round_id}",
        role="FeedbackAuditor",
        artifact_type="FeedbackAudit",
        title=f"Feedback audit ({round_id})",
        task=(
            f"Independently audit ObjectionValidation ({val_rec['artifact_id']}) against raw originals for goal: {goal}. "
            "Check all 5 gates on every candidate ID verbatim; approve or withhold whole items only."
        ),
        inputs=[*input_paths, val_rec["file_path"]],
        phase_name=f"{phase_prefix}_audit",
        round_id=round_id,
        schema=AUDITOR_SCHEMA,
        model=resolve_model_tier(args, "feedback_auditor", "auditor"),
        extra_prompt=f"Candidate feedback items to audit verbatim:\n{json.dumps(candidates, ensure_ascii=False, indent=2)}",
    )
    await _link_artifact(bridge, aud_rec["artifact_id"], "audits", val_rec["artifact_id"])

    aud_res = aud_rec["result"]
    assessment = str(aud_res.get("issue_review_assessment") or "uncertain")
    bundle_status = str(aud_res.get("bundle_status") or "audit_blocked")
    is_blocked = bundle_status == "audit_blocked" or assessment in {"disputed", "uncertain"}

    approved_feedback = (
        [f"[{fid}] {candidate_map[str(fid)]}" for fid in (aud_res.get("released_feedback_ids") or []) if str(fid) in candidate_map]
        if not is_blocked
        else []
    )
    route_rejection_upheld = not is_blocked and bool(val_rec["result"].get("route_rejection_supported")) and bool(aud_res.get("route_rejection_upheld"))
    unresolved_needs = [
        str(x).strip()
        for x in [*(val_rec["result"].get("unresolved_needs") or []), *(aud_res.get("unresolved_needs") or [])]
        if isinstance(x, str) and x.strip()
    ]
    return {
        "validator": val_rec,
        "auditor": aud_rec,
        "approved_feedback": approved_feedback,
        "audit_blocked_ids": [aud_rec["artifact_id"]] if is_blocked else [],
        "route_rejection_upheld": route_rejection_upheld,
        "unresolved_needs": list(dict.fromkeys(unresolved_needs)),
    }


async def _run_open_discussion(
    bridge: IdeaSparkBridge,
    args: dict[str, Any],
    *,
    goal: str,
    init_status: dict[str, Any],
    agent_fn: Callable[..., Any],
    parallel_fn: Callable[..., Any] | None,
    phase_fn: Callable[[str], Any],
    log_fn: Callable[..., Any],
) -> dict[str, Any]:
    artifacts = list(init_status.get("artifacts") or [])
    seed_inputs = [str(a["file_path"]) for a in artifacts if a.get("file_path") and Path(str(a["file_path"])).is_file()]
    seed_artifact_ids = [str(a["artifact_id"]) for a in artifacts if a.get("artifact_id")]

    seed_idea_path = args.get("seed_idea_path")
    if isinstance(seed_idea_path, str) and seed_idea_path.strip() and not _find_artifact(artifacts, artifact_type="IdeaCard"):
        phase_fn("r0-seed")
        aid, fpath = await _register_external_card(
            bridge,
            Path(seed_idea_path),
            goal=goal,
            title=f"Seed IdeaCard ({Path(seed_idea_path).name})",
            phase_name="seed",
            round_id="r0",
        )
        seed_artifact_ids.append(aid)
        seed_inputs.append(fpath)
        await bridge.update({"checkpoint": {"phase": "seed", "next_action": "r1_review"}})

    raw_reviewers = args.get("reviewers")
    reviewers = [str(r).strip() for r in raw_reviewers if isinstance(r, str) and r.strip()] if isinstance(raw_reviewers, list) and raw_reviewers else list(DEFAULT_REVIEWERS)
    auto_close_gate = bool(args.get("auto_close_gate", True))

    phase_fn("r1-review")
    r1_records = await _deliver_batch(
        bridge,
        agent_fn,
        parallel_fn,
        [
            {
                "agent_id": f"{_norm_key(role_name)}-r1",
                "role": role_name,
                "card_role": f"r1 {role_name}",
                "artifact_type": "MetaReview",
                "title": f"r1 Independent Review ({role_name})",
                "task": (
                    f"Independently critique the research idea for goal: {goal}. "
                    "Evaluate after neutral anonymization (strip hype/acronyms), run dual-channel prior-art checks, "
                    "score Parsimony (0-3), and classify defects into impossibility | regime | parameter."
                ),
                "inputs": seed_inputs,
                "phase_name": "review",
                "round_id": "r1",
                "schema": OPEN_REVIEWER_SCHEMA,
                "model": resolve_model_tier(args, role_name, "reviewer"),
            }
            for role_name in reviewers
        ],
    )
    await bridge.update({"checkpoint": {"phase": "review", "next_action": "r1_5_triage"}})

    phase_fn("r1.5-triage-and-audit")
    origin_triage = aggregate_review_origins(r1_records)
    if origin_triage["alias_links"]:
        await bridge.update({"links": origin_triage["alias_links"]})

    blocking_records = [rec for rec in r1_records if rec["result"].get("has_blocking_objection")]
    audit_result: dict[str, Any] | None = None
    audit_blocked_ids: list[str] = []
    approved_feedback: list[str] = []
    audit_files: list[str] = []
    if blocking_records:
        audit_result = await _run_validation_audit_pair(
            bridge,
            agent_fn,
            args,
            goal=goal,
            target_artifact_ids=[r["artifact_id"] for r in blocking_records],
            input_paths=[*seed_inputs, *[r["file_path"] for r in blocking_records]],
            round_id="r1_5",
            phase_prefix="r1_5",
            context_summary=origin_triage["markdown"],
        )
        audit_blocked_ids = list(audit_result["audit_blocked_ids"])
        approved_feedback = list(audit_result["approved_feedback"])
        audit_files = [audit_result["validator"]["file_path"], audit_result["auditor"]["file_path"]]
        upd: dict[str, Any] = {"checkpoint": {"phase": "r1_5_audit", "audit_blocked_artifact_ids": audit_blocked_ids, "next_action": "r2_rebuttal"}}
        if audit_result["unresolved_needs"]:
            upd["needs"] = [
                {"target_artifact_type": "PriorArtEvidence", "query": item[:240], "rationale": "Unresolved dependency routed from r1.5 audit", "created_by": "parent"}
                for item in audit_result["unresolved_needs"]
            ]
        await bridge.update(upd)

    phase_fn("r2-rebuttal")
    approved_block = (
        "## Approved Verbatim Feedback to Address\n" + "\n".join(f"- {item}" for item in approved_feedback)
        if approved_feedback
        else "## Approved Verbatim Feedback\n- No blocking allegations passed audit; address non-blocking regime/clarity notes without bloating the core mechanism."
    )
    r2_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="author-advocate-r2",
        role="AuthorAdvocate",
        artifact_type="Rebuttal",
        title="r2 Author Rebuttal & Non-Bloating Revision Plan",
        task=f"Respond to validated r1 critiques for goal: {goal} without mechanism bloat or silent scope drift.",
        inputs=[*seed_inputs, *[r["file_path"] for r in r1_records], *audit_files],
        phase_name="rebuttal",
        round_id="r2",
        schema=DELIVERY_TEXT_SCHEMA,
        model=resolve_model_tier(args, "author_advocate", "reviewer"),
        extra_prompt=(
            f"{origin_triage['markdown']}\n\n{approved_block}\n\n"
            "Anti-spin & anti-bloat rule: Do NOT bolt on unmotivated modules/losses for regime edge cases; "
            "do NOT treat narrowing the core claim as a verified repair of the original claim."
        ),
    )
    await bridge.update({"checkpoint": {"phase": "rebuttal", "next_action": "r3_rereview"}})

    phase_fn("r3-rereview")
    r3_inputs = [*seed_inputs, *[r["file_path"] for r in r1_records], *audit_files, r2_rec["file_path"]]
    r3_records = await _deliver_batch(
        bridge,
        agent_fn,
        parallel_fn,
        [
            {
                "agent_id": f"{_norm_key(role_name)}-r3",
                "role": role_name,
                "card_role": f"r3 {role_name}",
                "artifact_type": "MetaReview",
                "title": f"r3 Re-review ({role_name})",
                "task": (
                    f"Re-review r2 rebuttal for goal: {goal}. Separate resolved vs unresolved issues, "
                    "PRUNE any unjustified defensive additions, and state whether coverage is complete."
                ),
                "inputs": r3_inputs,
                "phase_name": "re_review",
                "round_id": "r3",
                "schema": REREVIEW_SCHEMA,
                "model": resolve_model_tier(args, "r3_reviewer", "auditor", role_name, "reviewer"),
                "extra_prompt": origin_triage["markdown"],
            }
            for role_name in reviewers
        ],
    )
    coverage_complete = all(bool(rec["result"].get("coverage_complete", True)) for rec in r3_records)
    unresolved_r3 = list(
        dict.fromkeys(
            str(item).strip()
            for rec in r3_records
            for item in (rec["result"].get("unresolved_issues") or [])
            if isinstance(item, str) and item.strip()
        )
    )
    r3_update: dict[str, Any] = {
        "checkpoint": {
            "phase": "re_review",
            "coverage_complete": coverage_complete,
            "audit_blocked_artifact_ids": audit_blocked_ids,
            "next_action": "r4_gate",
        }
    }
    if unresolved_r3:
        r3_update["needs"] = [
            {"target_artifact_type": "PriorArtEvidence", "query": item[:240], "rationale": "Outstanding unresolved issue from r3 re-review", "created_by": "parent"}
            for item in unresolved_r3[:10]
        ]
    await bridge.update(r3_update)

    phase_fn("r4-gate")
    r4_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="gatekeeper-r4",
        role="Gatekeeper",
        artifact_type="MetaReview",
        title="r4 Terminal Gate Proposal",
        task=(
            f"Propose the terminal gate decision for goal: {goal}. "
            "Respect lone-origin specialist findings and shared-origin echo folding (weight 1). "
            "Never accept when coverage_complete is false or audit_blocked_artifact_ids is non-empty."
        ),
        inputs=[*r3_inputs, *[r["file_path"] for r in r3_records]],
        phase_name="gate",
        round_id="r4",
        schema=GATEKEEPER_SCHEMA,
        model=resolve_model_tier(args, "gatekeeper", "auditor"),
        extra_prompt=f"{origin_triage['markdown']}\n\n- r3_coverage_complete: {coverage_complete}\n- audit_blocked_artifact_ids: {json.dumps(audit_blocked_ids)}",
    )

    gk = r4_rec["result"]
    raw_decision = str(gk.get("decision") or "needs_more_evidence")
    if raw_decision not in _VALID_GATE_DECISIONS:
        raw_decision = "needs_more_evidence"
    effective_coverage = coverage_complete and bool(gk.get("coverage_complete", True))
    rationale = str(gk.get("rationale") or gk.get("summary") or "Gatekeeper proposal").strip()

    gate_downgraded = False
    decision = raw_decision
    guard_reasons = [
        *(["audit_blocked_artifact_ids=" + str(audit_blocked_ids)] if audit_blocked_ids else []),
        *(["coverage_complete=False"] if not effective_coverage else []),
    ]
    if decision == "accepted" and guard_reasons:
        decision = "needs_more_evidence"
        gate_downgraded = True
        rationale = f"{rationale} [Hard-guard downgrade accepted -> needs_more_evidence: {', '.join(guard_reasons)}]"
    elif decision == "rejected" and audit_blocked_ids:
        decision = "needs_more_evidence"
        gate_downgraded = True
        rationale = f"{rationale} [Hard-guard downgrade rejected -> needs_more_evidence: audit_blocked_artifact_ids={audit_blocked_ids}]"

    gate_input_ids = list(dict.fromkeys([*seed_artifact_ids, *[r["artifact_id"] for r in r1_records], r2_rec["artifact_id"], *[r["artifact_id"] for r in r3_records], r4_rec["artifact_id"]]))
    finish_payload = {
        "gate_type": str(gk.get("gate_type") or "overall"),
        "decision": decision,
        "rationale": rationale,
        "input_artifact_ids": gate_input_ids,
        "created_by": "parent",
        "metadata": {
            "round_id": "r4",
            "raw_decision": raw_decision,
            "gate_downgraded": gate_downgraded,
            "coverage_complete": effective_coverage,
            "audit_blocked_artifact_ids": audit_blocked_ids,
        },
    }

    finish_res: dict[str, Any] | None = None
    if auto_close_gate:
        finish_res = await bridge.finish_room(finish_payload)
        log_fn(f"open_discussion closed with decision={decision} (downgraded={gate_downgraded})")
    else:
        await bridge.update({
            "checkpoint": {
                "phase": "gate",
                "coverage_complete": effective_coverage,
                "audit_blocked_artifact_ids": audit_blocked_ids,
                "next_action": "parent_finish",
            }
        })
        log_fn(f"open_discussion paused before gate close (auto_close_gate=False, proposed={decision})")

    return {
        "ok": True,
        "mode": "open_discussion",
        "room_id": bridge.room_id,
        "decision": decision,
        "raw_decision": raw_decision,
        "gate_downgraded": gate_downgraded,
        "coverage_complete": effective_coverage,
        "audit_blocked_artifact_ids": audit_blocked_ids,
        "origin_triage": {"lone_origins": origin_triage["lone_origins"], "shared_echoes": origin_triage["shared_echoes"]},
        "r1_5_ran": audit_result is not None,
        "room_closed": auto_close_gate,
        "proposed_gate": finish_payload,
        "handoff_path": finish_res.get("handoff_path") if finish_res else None,
        "gate_id": finish_res.get("gate_id") if finish_res else None,
    }


def enforce_planner_seeds(raw_seeds: list[dict[str, Any]], candidate_count: int) -> list[dict[str, Any]]:
    """Normalize seeds and enforce the hard `Bridge/Synthesis <= 1` invariant."""
    seeds: list[dict[str, Any]] = []
    bridge_seen = 0
    alt_idx = 0
    for idx, item in enumerate(raw_seeds[:candidate_count], 1):
        track = str(item.get("track") or ("A" if idx % 2 == 1 else "B")).strip().upper()
        if track not in {"A", "B"}:
            track = "A" if idx % 2 == 1 else "B"
        op_type = str(item.get("op_type") or _ALT_OPS[(idx - 1) % len(_ALT_OPS)]).strip()
        if _BRIDGE_OP_RE.search(op_type):
            if bridge_seen >= 1:
                op_type = _ALT_OPS[alt_idx % len(_ALT_OPS)]
                alt_idx += 1
            else:
                bridge_seen += 1
        seeds.append({
            "id": str(item.get("id") or f"seed-{idx}"),
            "track": track,
            "direction": str(item.get("direction") or f"Orthogonal mechanism branch {idx}").strip(),
            "op_type": op_type,
            "input_paths": [str(p) for p in (item.get("input_paths") or []) if isinstance(p, str) and p.strip()],
        })
    while len(seeds) < candidate_count:
        idx = len(seeds) + 1
        seeds.append({
            "id": f"seed-{idx}",
            "track": "A" if idx % 2 == 1 else "B",
            "direction": f"Orthogonal mechanism branch {idx}",
            "op_type": _ALT_OPS[(idx - 1) % len(_ALT_OPS)],
            "input_paths": [],
        })
    return seeds


def _strip_identifying_headers(text: str, anon_id: str) -> str:
    cleaned = _TRACK_LINE_RE.sub("", text).strip()
    lines = cleaned.splitlines()
    if lines and lines[0].lstrip().startswith("#"):
        lines[0] = f"# {anon_id}"
        return "\n".join(lines).strip() + "\n"
    return f"# {anon_id}\n\n{cleaned}\n"


def anonymize_candidates(candidates: list[dict[str, Any]], room_dir: Path, room_id: str) -> tuple[list[dict[str, Any]], Path]:
    """Deterministically anonymize candidates into neutral Card-1..Card-N blind files."""
    indices = list(range(len(candidates)))
    random.Random(room_id).shuffle(indices)
    blind_dir = room_dir / "blind_cards"
    blind_dir.mkdir(parents=True, exist_ok=True)
    anon_cards: list[dict[str, Any]] = []
    mapping: dict[str, Any] = {}
    for pos, idx in enumerate(indices, 1):
        cand = candidates[idx]
        anon_id = f"Card-{pos}"
        raw_text = Path(cand["file_path"]).read_text(encoding="utf-8", errors="replace")
        blind_path = blind_dir / f"{anon_id}.md"
        _base.atomic_write_text(blind_path, _strip_identifying_headers(raw_text, anon_id))
        meta = {
            "artifact_id": cand["artifact_id"],
            "file_path": cand["file_path"],
            "track": cand.get("track", ""),
            "op_type": cand.get("op_type", ""),
            "seed_id": cand.get("seed_id", ""),
        }
        anon_cards.append({"anon_id": anon_id, "blind_file_path": str(blind_path), **meta})
        mapping[anon_id] = meta
    map_path = room_dir / "anonymization_map.json"
    _base.atomic_write_text(map_path, json.dumps(mapping, ensure_ascii=False, indent=2) + "\n")
    return anon_cards, map_path


def _canonical_pair_winners(comparisons: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    winners: dict[tuple[str, str], str] = {}
    for comp in comparisons:
        if not isinstance(comp, dict):
            continue
        a, b = str(comp.get("card_a") or "").strip(), str(comp.get("card_b") or "").strip()
        raw_w = str(comp.get("winner") or "").strip()
        if not a or not b or a == b:
            continue
        pair = (a, b) if a < b else (b, a)
        if raw_w == "A":
            winners[pair] = a
        elif raw_w == "B":
            winners[pair] = b
        elif raw_w == "tie":
            winners[pair] = "tie"
    return winners


def compute_swap_consistency(order_x_result: dict[str, Any], order_y_result: dict[str, Any]) -> dict[str, Any]:
    """Compare pairwise winners across reversed presentation orders X and Y."""
    wx = _canonical_pair_winners(order_x_result.get("pairwise_comparisons") or [])
    wy = _canonical_pair_winners(order_y_result.get("pairwise_comparisons") or [])
    common_pairs = sorted(set(wx) & set(wy))
    consistent = 0
    flipped: list[dict[str, Any]] = []
    wins_by_card: dict[str, int] = {}
    for pair in common_pairs:
        vx, vy = wx[pair], wy[pair]
        if vx == vy:
            consistent += 1
            if vx != "tie":
                wins_by_card[vx] = wins_by_card.get(vx, 0) + 2
        else:
            flipped.append({"pair": list(pair), "order_x_winner": vx, "order_y_winner": vy})
            for v in (vx, vy):
                if v != "tie":
                    wins_by_card[v] = wins_by_card.get(v, 0) + 1
    total = len(common_pairs)
    ratio = (consistent / total) if total else 1.0
    lines = [
        "## Pairwise Swap-Consistency Summary (Order X vs Reversed Order Y)",
        f"- Shared pairs compared: {total} | Swap-consistent: {consistent}/{total} ({ratio:.0%})",
    ]
    if flipped:
        lines.append("- Order-flipped pairs (treat cautiously):")
        lines.extend(f"  - {item['pair'][0]} vs {item['pair'][1]}: Order X -> {item['order_x_winner']}, Order Y -> {item['order_y_winner']}" for item in flipped)
    else:
        lines.append("- Order-flipped pairs: none")
    if wins_by_card:
        ranked = ", ".join(f"{cid} ({cnt})" for cid, cnt in sorted(wins_by_card.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"- Combined pairwise wins: {ranked}")
    return {
        "total_pairs": total,
        "consistent_pairs": consistent,
        "consistency_ratio": ratio,
        "flipped_pairs": flipped,
        "wins_by_card": wins_by_card,
        "markdown": "\n".join(lines),
    }


def sanitize_disjoint_tiers(
    anon_cards: list[dict[str, Any]],
    tier1_raw: list[str],
    tier2_raw: list[str],
    tier3_raw: list[str],
) -> tuple[list[str], list[str], list[str]]:
    """Map anonymized or raw IDs to strictly disjoint artifact_id tier lists."""
    lookup: dict[str, str] = {}
    all_ids: list[str] = []
    for card in anon_cards:
        aid = card["artifact_id"]
        all_ids.append(aid)
        lookup[aid] = aid
        lookup[card["anon_id"]] = aid
        lookup[card["anon_id"].lower()] = aid

    assigned: set[str] = set()

    def _resolve(raw_list: list[str]) -> list[str]:
        out: list[str] = []
        for item in raw_list:
            if not isinstance(item, str):
                continue
            key = item.strip()
            aid = lookup.get(key) or lookup.get(key.lower())
            if aid and aid not in assigned:
                assigned.add(aid)
                out.append(aid)
        return out

    tier1, tier2, tier3 = _resolve(tier1_raw), _resolve(tier2_raw), _resolve(tier3_raw)
    for aid in all_ids:
        if aid not in assigned:
            assigned.add(aid)
            tier2.append(aid)
    return tier1, tier2, tier3


async def _run_breadth_exploration(
    bridge: IdeaSparkBridge,
    args: dict[str, Any],
    *,
    goal: str,
    room_dir: Path,
    agent_fn: Callable[..., Any],
    parallel_fn: Callable[..., Any] | None,
    phase_fn: Callable[[str], Any],
    log_fn: Callable[..., Any],
) -> dict[str, Any]:
    raw_seeds = args.get("seeds")
    valid_seeds = [s for s in raw_seeds if isinstance(s, dict)] if isinstance(raw_seeds, list) else []
    if valid_seeds:
        seeds = enforce_planner_seeds(valid_seeds, len(valid_seeds))
        obvious_blacklist = [str(x) for x in (args.get("obvious_blacklist") or []) if isinstance(x, str) and x.strip()][:10]
    else:
        candidate_count = max(3, min(8, int(args.get("candidate_count", 6))))
        phase_fn("step1-planner")
        planner_prompt = (
            f"Plan {candidate_count} orthogonal breadth_exploration ideation slots for goal:\n{goal}\n\n"
            "Requirements:\n"
            "1. Emit `obvious_blacklist`: 10 obvious next-step extensions/tweaks to reject.\n"
            f"2. Emit {candidate_count} orthogonal `seeds` split across Track A (Subtractive Lineage) and Track B (Blind/Cross-Domain Leap).\n"
            "3. Cap `Bridge/Synthesis` slots at AT MOST 1; assign remaining slots to replace, decouple, subtractive_removal, diagnostic, or empirical_analysis.\n"
            "Return JSON matching the schema via `finish`."
        )
        planned = _as_dict(
            await _base.await_agent_handle(
                agent_fn(prompt=planner_prompt, schema=BREADTH_PLANNER_SCHEMA, role="BreadthPlanner", workspace="inherit", model=resolve_model_tier(args, "planner", "reader"))
            )
        )
        seeds = enforce_planner_seeds([s for s in (planned.get("seeds") or []) if isinstance(s, dict)], candidate_count)
        obvious_blacklist = [str(x) for x in (planned.get("obvious_blacklist") or []) if isinstance(x, str) and x.strip()][:10]

    max_polish_cards = max(0, min(2, int(args.get("max_polish_cards", 1))))
    reviewer_count = max(2, int(args.get("reviewer_count", 2)))

    phase_fn("step2-ideate")
    blacklist_block = (
        "## 10 Obvious Follow-Ups Blacklist (Reject unless counter-intuitive minimalism)\n" + "\n".join(f"- {item}" for item in obvious_blacklist)
        if obvious_blacklist
        else ""
    )
    ideated = await _deliver_batch(
        bridge,
        agent_fn,
        parallel_fn,
        [
            {
                "agent_id": f"ideator-{idx}",
                "role": "Ideator",
                "card_role": f"Ideator {idx} (Track {seed['track']})",
                "artifact_type": "IdeaCard",
                "title": f"Candidate Idea {idx}: {seed['direction'][:80]}",
                "task": (
                    f"Develop ONE concise, math-free Stage-1 IdeaCard (<=500 words, 0 display equations, "
                    f"with Paired Hard-Case Challenge) for goal: {goal}. "
                    f"Assigned Track {seed['track']} | op_type={seed['op_type']} | direction: {seed['direction']}."
                ),
                "inputs": list(seed["input_paths"]),
                "phase_name": "ideate",
                "round_id": "r1",
                "schema": DELIVERY_TEXT_SCHEMA,
                "model": resolve_model_tier(args, f"ideator_track_{seed['track'].lower()}", "ideator"),
                "extra_prompt": "\n\n".join(
                    part
                    for part in (
                        "## Already-Claimed Orthogonal Directions (Do NOT duplicate)\n"
                        + "\n".join(f"- {other['direction']} ({other['op_type']})" for other in seeds if other["id"] != seed["id"]),
                        blacklist_block,
                    )
                    if part
                ),
                "seed": seed,
            }
            for idx, seed in enumerate(seeds, 1)
        ],
    )

    candidates: list[dict[str, Any]] = []
    bloat_rewrite_specs: list[dict[str, Any]] = []
    for idx, rec in enumerate(ideated):
        seed = rec["spec"]["seed"]
        needs_trim, metrics = _needs_bloat_rewrite(rec["delivery"], Path(rec["file_path"]))
        candidates.append({
            "artifact_id": rec["artifact_id"],
            "file_path": rec["file_path"],
            "track": seed["track"],
            "op_type": seed["op_type"],
            "seed_id": seed["id"],
        })
        if needs_trim:
            bloat_rewrite_specs.append({
                "cand_idx": idx,
                "orig_artifact_id": rec["artifact_id"],
                "agent_id": f"ideator-{idx + 1}-trim",
                "role": "Ideator",
                "card_role": f"Ideator {idx + 1} Subtractive Trim",
                "artifact_type": "IdeaCard",
                "title": f"Trimmed Stage-1 IdeaCard {idx + 1}",
                "task": (
                    f"Perform ONE strict subtractive rewrite of Stage-1 IdeaCard ({rec['artifact_id']}) "
                    f"because bloat_metrics exceeded limits (words={metrics.get('word_count')}, "
                    f"display_equations={metrics.get('display_equation_count')}). "
                    "Remove ALL display equations (0 display equations) and trim strictly under 500 words."
                ),
                "inputs": [rec["file_path"]],
                "phase_name": "ideate_trim",
                "round_id": "r1_trim",
                "schema": DELIVERY_TEXT_SCHEMA,
                "model": resolve_model_tier(args, f"ideator_track_{seed['track'].lower()}", "ideator"),
                "auto_covered_sources": False,
            })

    bloat_rewrites_run = 0
    if bloat_rewrite_specs:
        phase_fn("step2-bloat-trim")
        trimmed = await _deliver_batch(bridge, agent_fn, parallel_fn, bloat_rewrite_specs)
        trim_links: list[dict[str, str]] = []
        for rec in trimmed:
            cidx = rec["spec"]["cand_idx"]
            trim_links.append({"source_artifact_id": rec["artifact_id"], "relation": "evolves_from", "target_artifact_id": rec["spec"]["orig_artifact_id"]})
            candidates[cidx]["artifact_id"] = rec["artifact_id"]
            candidates[cidx]["file_path"] = rec["file_path"]
            bloat_rewrites_run += 1
        await bridge.update({"links": trim_links})

    await bridge.update({"checkpoint": {"phase": "ideate", "round_index": 1, "next_action": "blind_review"}})

    phase_fn("step3-4-blind-review")
    anon_cards, map_path = anonymize_candidates(candidates, room_dir, str(bridge.room_id))
    order_x = [c["anon_id"] for c in anon_cards]
    order_y = list(reversed(order_x))
    by_anon = {c["anon_id"]: c for c in anon_cards}

    review_records = await _deliver_batch(
        bridge,
        agent_fn,
        parallel_fn,
        [
            {
                "order_name": "Order X" if r_idx % 2 == 0 else "Order Y",
                "agent_id": f"breadth-reviewer-{r_idx + 1}",
                "role": "Reviewer",
                "card_role": f"BreadthReviewer {r_idx + 1} ({'Order X' if r_idx % 2 == 0 else 'Order Y'})",
                "artifact_type": "MetaReview",
                "title": f"Blind Breadth Review ({'Order X' if r_idx % 2 == 0 else 'Order Y'})",
                "task": (
                    f"Independently screen the anonymized IdeaCards in exact presentation order "
                    f"({'Order X' if r_idx % 2 == 0 else 'Order Y'}) for goal: {goal}. "
                    "Apply Information Firewall, Layer-1 hard floor, and pairwise comparison across surviving pairs."
                ),
                "inputs": [by_anon[cid]["blind_file_path"] for cid in (order_x if r_idx % 2 == 0 else order_y)],
                "phase_name": "review",
                "round_id": "r1",
                "schema": BREADTH_REVIEWER_SCHEMA,
                "model": resolve_model_tier(args, "breadth_reviewer", "reviewer"),
                "extra_prompt": (
                    f"## Presentation Order ({'Order X' if r_idx % 2 == 0 else 'Order Y'})\n"
                    + "\n".join(
                        f"{i}. {cid}: {by_anon[cid]['blind_file_path']}"
                        for i, cid in enumerate(order_x if r_idx % 2 == 0 else order_y, 1)
                    )
                    + (f"\n\n{blacklist_block}" if blacklist_block else "")
                    + "\n\nCompare cards strictly by anonymized IDs (`Card-1`..`Card-N`) and emit every pairwise winner (`A`, `B`, or `tie`)."
                ),
            }
            for r_idx in range(reviewer_count)
        ],
    )
    swap_summary = compute_swap_consistency(review_records[0]["result"], review_records[1]["result"])
    await bridge.update({"checkpoint": {"phase": "review", "round_index": 1, "next_action": "adjudicate"}})

    phase_fn("step5-adjudicate-and-polish")
    adj_prompt = (
        f"Adjudicate the breadth_exploration pool for goal:\n{goal}\n\n"
        f"{swap_summary['markdown']}\n\n## Anonymized Candidates\n"
        + "\n".join(f"- {c['anon_id']} -> artifact_id={c['artifact_id']} (file={c['file_path']})" for c in anon_cards)
        + "\n\n## Reviewer Summaries\n"
        + "\n".join(f"### {r['spec']['order_name']} ({r['file_path']})\n{json.dumps(r['result'], ensure_ascii=False)}" for r in review_records)
        + f"\n\nAssign every card into 3 strictly disjoint tiers (`tier1_card_ids`, `tier2_card_ids`, `tier3_card_ids`), "
        f"group all cards into mutually exclusive mechanism clusters, and list at most {max_polish_cards} Tier-1 `polish_targets` "
        "for ONE bounded subtractive PRUNE pass (zero net bloat). Return JSON via `finish`."
    )
    adjudication = _as_dict(
        await _base.await_agent_handle(
            agent_fn(prompt=adj_prompt, schema=ADJUDICATOR_SCHEMA, role="BreadthAdjudicator", workspace="inherit", model=resolve_model_tier(args, "adjudicator", "reviewer"))
        )
    )
    tier1_ids, tier2_ids, tier3_ids = sanitize_disjoint_tiers(
        anon_cards,
        adjudication.get("tier1_card_ids") or [],
        adjudication.get("tier2_card_ids") or [],
        adjudication.get("tier3_card_ids") or [],
    )

    lookup_id = {**{c["anon_id"]: c["artifact_id"] for c in anon_cards}, **{c["artifact_id"]: c["artifact_id"] for c in anon_cards}}
    path_by_aid = {c["artifact_id"]: c["file_path"] for c in anon_cards}
    polish_specs: list[dict[str, Any]] = []
    seen_polish: set[str] = set()
    for p_idx, item in enumerate(adjudication.get("polish_targets") or [], 1):
        if len(polish_specs) >= max_polish_cards or not isinstance(item, dict):
            break
        aid = lookup_id.get(str(item.get("card_id") or "").strip())
        if not aid or aid not in tier1_ids or aid in seen_polish:
            continue
        seen_polish.add(aid)
        polish_specs.append({
            "orig_artifact_id": aid,
            "agent_id": f"polish-{p_idx}",
            "role": "Ideator",
            "card_role": f"Subtractive Polish {p_idx}",
            "artifact_type": "IdeaCard",
            "title": f"Polished Tier-1 IdeaCard ({aid})",
            "task": (
                f"Perform ONE bounded subtractive PRUNE polish pass on {aid} for goal: {goal}. "
                f"Target dimension: {item.get('target_dimension', 'clarity')}. "
                f"Instruction: {item.get('prune_instruction', 'Apply Component Removal Test and PRUNE non-essential additions.')}. "
                "Zero net increase in modules, auxiliary losses, equations, or compute."
            ),
            "inputs": [path_by_aid[aid], *[r["file_path"] for r in review_records]],
            "phase_name": "polish",
            "round_id": "r2",
            "schema": DELIVERY_TEXT_SCHEMA,
            "model": resolve_model_tier(args, "ideator_track_a", "ideator"),
            "auto_covered_sources": False,
        })

    polished_ids: list[str] = []
    if polish_specs:
        polished = await _deliver_batch(bridge, agent_fn, parallel_fn, polish_specs)
        polish_links: list[dict[str, str]] = []
        for rec in polished:
            orig_id, new_id = rec["spec"]["orig_artifact_id"], rec["artifact_id"]
            polish_links.append({"source_artifact_id": new_id, "relation": "evolves_from", "target_artifact_id": orig_id})
            tier1_ids = [new_id if x == orig_id else x for x in tier1_ids]
            path_by_aid[new_id] = rec["file_path"]
            polished_ids.append(new_id)
        await bridge.update({"links": polish_links})

    await bridge.update({
        "checkpoint": {
            "phase": "adjudicated",
            "round_index": 2 if polished_ids else 1,
            "selected_candidate_artifact_ids": tier1_ids,
            "uncertain_candidate_artifact_ids": tier2_ids,
            "eliminated_candidate_artifact_ids": tier3_ids,
            "next_action": "portfolio",
        }
    })

    phase_fn("step6-portfolio-and-finish")
    all_final_card_paths = [path_by_aid[aid] for aid in [*tier1_ids, *tier2_ids, *tier3_ids] if aid in path_by_aid]
    portfolio_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="portfolio-writer",
        role="PortfolioWriter",
        artifact_type="IdeaPortfolio",
        title="Final Breadth Exploration IdeaPortfolio",
        task=f"Assemble a slim, human-scannable IdeaPortfolio for goal: {goal}, linking every tiered IdeaCard by absolute file path.",
        inputs=[*all_final_card_paths, *[r["file_path"] for r in review_records]],
        phase_name="portfolio",
        round_id="final",
        schema=DELIVERY_TEXT_SCHEMA,
        model=resolve_model_tier(args, "portfolio_writer", "reader"),
        extra_prompt=(
            f"## Final Disjoint Tiers\n"
            f"- Tier 1: {json.dumps([{'artifact_id': aid, 'file_path': path_by_aid.get(aid)} for aid in tier1_ids])}\n"
            f"- Tier 2: {json.dumps([{'artifact_id': aid, 'file_path': path_by_aid.get(aid)} for aid in tier2_ids])}\n"
            f"- Tier 3: {json.dumps([{'artifact_id': aid, 'file_path': path_by_aid.get(aid)} for aid in tier3_ids])}\n\n"
            f"{swap_summary['markdown']}\n\n## Clusters\n{json.dumps(adjudication.get('clusters') or [], ensure_ascii=False, indent=2)}"
        ),
    )

    finish_payload = (
        {
            "status": "completed",
            "final_artifact_id": portfolio_rec["artifact_id"],
            "selected_candidate_artifact_ids": tier1_ids,
            "uncertain_candidate_artifact_ids": tier2_ids,
            "eliminated_candidate_artifact_ids": tier3_ids,
            "coverage_complete": True,
            "termination_reason": "all_scopes_reviewed",
        }
        if tier1_ids
        else {
            "status": "stopped",
            "stop_reason": "no_tier1_candidates_survived_screening",
            "final_artifact_id": portfolio_rec["artifact_id"],
            "uncertain_candidate_artifact_ids": tier2_ids,
            "eliminated_candidate_artifact_ids": tier3_ids,
            "coverage_complete": True,
            "termination_reason": "audited_rejection",
        }
    )
    finish_res = await bridge.finish_room(finish_payload)
    log_fn(f"breadth_exploration finished status={finish_payload['status']} tier1={len(tier1_ids)} tier2={len(tier2_ids)} tier3={len(tier3_ids)}")
    return {
        "ok": True,
        "mode": "breadth_exploration",
        "room_id": bridge.room_id,
        "status": finish_payload["status"],
        "seeds": seeds,
        "obvious_blacklist": obvious_blacklist,
        "bloat_rewrites_run": bloat_rewrites_run,
        "anonymization_map_path": str(map_path),
        "order_x": order_x,
        "order_y": order_y,
        "swap_consistency": {k: swap_summary[k] for k in ("total_pairs", "consistent_pairs", "consistency_ratio", "flipped_pairs")},
        "selected_candidate_artifact_ids": tier1_ids,
        "uncertain_candidate_artifact_ids": tier2_ids,
        "eliminated_candidate_artifact_ids": tier3_ids,
        "polished_artifact_ids": polished_ids,
        "portfolio_artifact_id": portfolio_rec["artifact_id"],
        "handoff_path": finish_res.get("handoff_path"),
    }


async def _deep_gap(
    bridge: IdeaSparkBridge,
    args: dict[str, Any],
    *,
    goal: str,
    artifacts: list[dict[str, Any]],
    agent_fn: Callable[..., Any],
    phase_fn: Callable[[str], Any],
) -> dict[str, Any]:
    phase_fn("deep-gap")
    axis = str(args.get("challenge_axis") or "central methodological bottleneck").strip()
    gap_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="gap-finder",
        role="GapFinder",
        artifact_type="GapAnalysis",
        title=f"GapAnalysis: {axis[:80]}",
        task=f"Produce an age-banded lineage tree and problem-level subtractive gaps (NO solutions yet) along axis '{axis}' for goal: {goal}.",
        inputs=[str(a["file_path"]) for a in artifacts if a.get("file_path") and Path(str(a["file_path"])).is_file()],
        phase_name="gap",
        round_id="gap",
        schema=GAP_FINDER_SCHEMA,
        model=resolve_model_tier(args, "gap_finder", "reviewer"),
    )
    await bridge.update({"checkpoint": {"phase": "gap_ready", "active_gap_artifact_id": gap_rec["artifact_id"], "next_action": "select_gap_and_run_stage1"}})
    return gap_rec


async def _deep_stage1(
    bridge: IdeaSparkBridge,
    args: dict[str, Any],
    *,
    goal: str,
    stage: str,
    gap_artifact_id: str | None,
    gap_file_path: str | None,
    revision_count: int,
    audit_blocked_ids: list[str],
    agent_fn: Callable[..., Any],
    phase_fn: Callable[[str], Any],
) -> dict[str, Any]:
    phase_fn("deep-stage1-innovator")
    gap_inputs = [gap_file_path] if gap_file_path and Path(gap_file_path).is_file() else []
    card_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="innovator-c1",
        role="Innovator",
        artifact_type="IdeaCard",
        title="Stage-1 IdeaCard (C1)",
        task=(
            f"Develop ONE concise, math-free Stage-1 IdeaCard (<=500 words, 0 display equations, "
            f"single core mechanism, Naive-Baseline 3-Branch Audit) for selected gap `{gap_artifact_id or 'primary'}` and goal: {goal}."
        ),
        inputs=gap_inputs,
        phase_name="stage1_ideate",
        round_id="C1",
        schema=DELIVERY_TEXT_SCHEMA,
        model=resolve_model_tier(args, "innovator", "ideator"),
    )
    active_card_id, active_card_path, active_label = card_rec["artifact_id"], card_rec["file_path"], "C1"

    needs_trim, metrics = _needs_bloat_rewrite(card_rec["delivery"], Path(active_card_path))
    if needs_trim:
        trim_rec = await _deliver_one(
            bridge,
            agent_fn,
            agent_id="innovator-c1-trim",
            role="Innovator",
            artifact_type="IdeaCard",
            title="Stage-1 IdeaCard (C1 trimmed)",
            task=(
                f"Perform ONE subtractive rewrite of {active_card_id} to eliminate display equations "
                f"(count={metrics.get('display_equation_count')}) and trim under 500 words (words={metrics.get('word_count')})."
            ),
            inputs=[active_card_path, *gap_inputs],
            phase_name="stage1_trim",
            round_id="C1_trim",
            schema=DELIVERY_TEXT_SCHEMA,
            model=resolve_model_tier(args, "innovator", "ideator"),
            auto_covered_sources=False,
        )
        await _link_artifact(bridge, trim_rec["artifact_id"], "evolves_from", active_card_id)
        active_card_id, active_card_path = trim_rec["artifact_id"], trim_rec["file_path"]

    phase_fn("deep-stage1-review")
    rev_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="reviewer-c1",
        role="Reviewer",
        artifact_type="MetaReview",
        title="Stage-1 Independent Review (C1)",
        task=(
            f"Review Stage-1 IdeaCard ({active_card_id}) against GapAnalysis for goal: {goal}. "
            "Check dual-channel single-primitive scoop, Parsimony (0-3), Naive-Baseline depth, and impossibility/regime/parameter triage."
        ),
        inputs=[active_card_path, *gap_inputs],
        phase_name="stage1_review",
        round_id="C1",
        schema=DEEP_REVIEWER_SCHEMA,
        model=resolve_model_tier(args, "reviewer"),
    )
    review_files = [rev_rec["file_path"]]
    rev_res = rev_rec["result"]
    decision = str(rev_res.get("recommendation") or "survive")
    approved_feedback: list[str] = []
    structural_req = str(rev_res.get("structural_requirement") or "").strip()

    if decision == "reject" or bool(rev_res.get("has_blocking_objection")):
        phase_fn("deep-stage1-audit")
        audit_out = await _run_validation_audit_pair(
            bridge,
            agent_fn,
            args,
            goal=goal,
            target_artifact_ids=[rev_rec["artifact_id"], active_card_id],
            input_paths=[active_card_path, *gap_inputs, rev_rec["file_path"]],
            round_id="C1",
            phase_prefix="stage1",
            context_summary=f"Reviewer recommendation={decision}; objection={rev_res.get('strongest_objection', '')}",
        )
        review_files.extend([audit_out["validator"]["file_path"], audit_out["auditor"]["file_path"]])
        audit_blocked_ids = list(dict.fromkeys([*audit_blocked_ids, *audit_out["audit_blocked_ids"]]))
        approved_feedback = list(audit_out["approved_feedback"])
        if decision == "reject" and not audit_out["route_rejection_upheld"]:
            decision = "revise" if approved_feedback else "survive"

    if decision == "revise":
        phase_fn("deep-stage1-polish")
        polish_guidance = (
            "Approved verbatim feedback:\n" + "\n".join(f"- {x}" for x in approved_feedback)
            if approved_feedback
            else f"Weakest dimension: {rev_res.get('weakest_dimension', 'clarity')}; objection: {rev_res.get('strongest_objection', '')}"
        )
        c2_rec = await _deliver_one(
            bridge,
            agent_fn,
            agent_id="innovator-c2",
            role="Innovator",
            artifact_type="IdeaCard",
            title="Stage-1 IdeaCard (C2 polished)",
            task=(
                f"Execute AT MOST 1 bounded subtractive / equivalent-swap polish pass on {active_card_id} "
                "preserving the core mechanism with zero net bloat (apply Component Removal Test and PRUNE)."
            ),
            inputs=[active_card_path, *gap_inputs, *review_files],
            phase_name="stage1_polish",
            round_id="C2",
            schema=DELIVERY_TEXT_SCHEMA,
            model=resolve_model_tier(args, "innovator", "ideator"),
            extra_prompt=polish_guidance,
            auto_covered_sources=False,
        )
        await _link_artifact(bridge, c2_rec["artifact_id"], "evolves_from", active_card_id)
        active_card_id, active_card_path, active_label = c2_rec["artifact_id"], c2_rec["file_path"], "C2"
        revision_count += 1

        c2_rev = await _deliver_one(
            bridge,
            agent_fn,
            agent_id="reviewer-c2",
            role="Reviewer",
            artifact_type="MetaReview",
            title="Stage-1 Re-review (C2)",
            task=f"Verify C2 ({active_card_id}) resolved the targeted diagnosis with zero net bloat.",
            inputs=[active_card_path, *gap_inputs, *review_files],
            phase_name="stage1_rereview",
            round_id="C2",
            schema=DEEP_REVIEWER_SCHEMA,
            model=resolve_model_tier(args, "reviewer"),
        )
        review_files.append(c2_rev["file_path"])
        if str(c2_rev["result"].get("recommendation") or "") == "reject":
            decision = "reject"
            structural_req = str(c2_rev["result"].get("structural_requirement") or structural_req).strip()

    if decision == "reject":
        await bridge.update({
            "checkpoint": {
                "phase": "stage1_rejected",
                "active_gap_artifact_id": gap_artifact_id,
                "active_candidate_artifact_id": active_card_id,
                "candidate_label": active_label,
                "revision_count": revision_count,
                "audit_blocked_artifact_ids": audit_blocked_ids,
                "termination_reason": "audited_rejection",
                "next_action": "regenerate_or_stop",
            }
        })
        finish_res = (
            await bridge.finish_room({
                "status": "stopped",
                "stop_reason": f"stage1_audited_rejection: {structural_req or 'core mechanism rejected'}",
                "coverage_complete": True,
                "termination_reason": "audited_rejection",
            })
            if stage == "full"
            else None
        )
        return {
            "rejected": True,
            "response": {
                "ok": True,
                "mode": "deep_exploration",
                "stage": stage,
                "room_id": bridge.room_id,
                "status": "stopped" if finish_res else "open",
                "stage1_decision": "reject",
                "structural_requirement": structural_req,
                "candidate_artifact_id": active_card_id,
                "handoff_path": finish_res.get("handoff_path") if finish_res else None,
            },
        }

    await bridge.update({
        "checkpoint": {
            "phase": "stage1_locked",
            "active_gap_artifact_id": gap_artifact_id,
            "active_candidate_artifact_id": active_card_id,
            "candidate_label": active_label,
            "revision_count": revision_count,
            "audit_blocked_artifact_ids": audit_blocked_ids,
            "next_action": "confirm_and_run_stage2",
        }
    })
    return {
        "rejected": False,
        "locked_card_id": active_card_id,
        "locked_card_path": active_card_path,
        "review_files": review_files,
        "revision_count": revision_count,
        "audit_blocked_ids": audit_blocked_ids,
    }


async def _deep_stage2(
    bridge: IdeaSparkBridge,
    args: dict[str, Any],
    *,
    goal: str,
    stage: str,
    gap_artifact_id: str | None,
    gap_file_path: str | None,
    locked_card_id: str,
    locked_card_path: str,
    review_files: list[str],
    audit_blocked_ids: list[str],
    agent_fn: Callable[..., Any],
    phase_fn: Callable[[str], Any],
    log_fn: Callable[..., Any],
) -> dict[str, Any]:
    phase_fn("deep-stage2-proposal")
    stage2_inputs = list(dict.fromkeys([p for p in [gap_file_path, locked_card_path, *review_files] if p and Path(p).is_file()]))
    prop_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="proposal-writer-1",
        role="ProposalWriter",
        artifact_type="ResearchProposal",
        title="Stage-2 Fixed-Mechanism ResearchProposal (P1)",
        task=(
            f"Write a fixed-mechanism ResearchProposal from locked IdeaCard ({locked_card_id}) for goal: {goal}. "
            "Keep core mechanism and resource ceiling frozen; include explicit `Additions Relative to Original IdeaCard`."
        ),
        inputs=stage2_inputs,
        phase_name="stage2_proposal",
        round_id="P1",
        schema=DELIVERY_TEXT_SCHEMA,
        model=resolve_model_tier(args, "proposal_writer", "auditor"),
    )
    active_prop_id, active_prop_path = prop_rec["artifact_id"], prop_rec["file_path"]

    phase_fn("deep-stage2-audit")
    audit_rec = await _deliver_one(
        bridge,
        agent_fn,
        agent_id="proposal-auditor-1",
        role="ProposalAuditor",
        artifact_type="ProposalAudit",
        title="Stage-2 Proposal Audit (P1)",
        task=(
            f"Audit complete ResearchProposal ({active_prop_id}) against locked IdeaCard ({locked_card_id}) "
            f"and goal: {goal} across all 4 pillars (fixed-mechanism fidelity, PRUNE bloat check, assumptions, evaluation)."
        ),
        inputs=[active_prop_path, *stage2_inputs],
        phase_name="stage2_audit",
        round_id="P1",
        schema=PROPOSAL_AUDITOR_SCHEMA,
        model=resolve_model_tier(args, "proposal_auditor", "auditor"),
    )
    await _link_artifact(bridge, audit_rec["artifact_id"], "audits", active_prop_id)
    audit_res = audit_rec["result"]
    action = str(audit_res.get("recommended_action") or "incomplete")
    proposal_revisions = 0

    if action == "revise_proposal":
        phase_fn("deep-stage2-revise")
        diagnoses = audit_res.get("approved_diagnoses") or []
        prunes = audit_res.get("prune_items") or []
        revise_guidance = "## Approved Diagnoses & PRUNE Removals (Bounded 1-Pass Revision)\n" + "\n".join(
            [*(f"- Diagnosis: {d}" for d in diagnoses), *(f"- PRUNE: {p}" for p in prunes)]
        )
        p2_rec = await _deliver_one(
            bridge,
            agent_fn,
            agent_id="proposal-writer-2",
            role="ProposalWriter",
            artifact_type="ResearchProposal",
            title="Stage-2 Fixed-Mechanism ResearchProposal (P2 revised)",
            task=f"Revise ResearchProposal ({active_prop_id}) addressing ONLY approved diagnoses and PRUNE removals while keeping the locked core mechanism frozen.",
            inputs=[active_prop_path, audit_rec["file_path"], *stage2_inputs],
            phase_name="stage2_proposal_revise",
            round_id="P2",
            schema=DELIVERY_TEXT_SCHEMA,
            model=resolve_model_tier(args, "proposal_writer", "auditor"),
            extra_prompt=revise_guidance,
        )
        await _link_artifact(bridge, p2_rec["artifact_id"], "evolves_from", active_prop_id)
        active_prop_id, active_prop_path, proposal_revisions = p2_rec["artifact_id"], p2_rec["file_path"], 1

        audit_rec = await _deliver_one(
            bridge,
            agent_fn,
            agent_id="proposal-auditor-2",
            role="ProposalAuditor",
            artifact_type="ProposalAudit",
            title="Stage-2 Proposal Audit (P2)",
            task=f"Re-audit revised ResearchProposal ({active_prop_id}) for fixed-mechanism fidelity and PRUNE completion.",
            inputs=[active_prop_path, *stage2_inputs],
            phase_name="stage2_audit_2",
            round_id="P2",
            schema=PROPOSAL_AUDITOR_SCHEMA,
            model=resolve_model_tier(args, "proposal_auditor", "auditor"),
        )
        await _link_artifact(bridge, audit_rec["artifact_id"], "audits", active_prop_id)
        audit_res = audit_rec["result"]
        action = str(audit_res.get("recommended_action") or "incomplete")

    cov_complete = bool(audit_res.get("coverage_complete", False))
    if bool(audit_res.get("audit_blocked", False)):
        audit_blocked_ids = list(dict.fromkeys([*audit_blocked_ids, audit_rec["artifact_id"]]))

    base_finish = {
        "final_artifact_id": active_prop_id,
        "active_candidate_artifact_id": locked_card_id,
        "audit_blocked_artifact_ids": audit_blocked_ids,
        **({"active_gap_artifact_id": gap_artifact_id} if gap_artifact_id else {}),
    }
    if action in {"return_to_innovator", "return_to_gap_finder"}:
        finish_payload = {
            **base_finish,
            "status": "stopped",
            "stop_reason": f"proposal_auditor_{action}",
            "coverage_complete": cov_complete,
            "termination_reason": "audited_rejection" if action == "return_to_innovator" else "review_inconclusive",
        }
    elif action == "ready_for_human" and not audit_blocked_ids:
        finish_payload = {
            **base_finish,
            "status": "completed",
            "coverage_complete": cov_complete,
            "termination_reason": "all_scopes_reviewed" if cov_complete else "execution_incomplete",
        }
    else:
        finish_payload = {
            **base_finish,
            "status": "stopped",
            "stop_reason": f"proposal_audit_{action}",
            "coverage_complete": False,
            "termination_reason": "execution_incomplete" if audit_blocked_ids else "review_inconclusive",
        }

    finish_res = await bridge.finish_room(finish_payload)
    log_fn(f"deep_exploration stage={stage} finished status={finish_payload['status']} action={action}")
    return {
        "ok": True,
        "mode": "deep_exploration",
        "stage": stage,
        "room_id": bridge.room_id,
        "status": finish_payload["status"],
        "recommended_action": action,
        "coverage_complete": finish_payload["coverage_complete"],
        "audit_blocked_artifact_ids": audit_blocked_ids,
        "structural_requirement": str(audit_res.get("structural_requirement") or "").strip(),
        "proposal_revisions": proposal_revisions,
        "proposal_artifact_id": active_prop_id,
        "proposal_file_path": active_prop_path,
        "audit_artifact_id": audit_rec["artifact_id"],
        "handoff_path": finish_res.get("handoff_path"),
    }


async def _run_deep_exploration(
    bridge: IdeaSparkBridge,
    args: dict[str, Any],
    *,
    goal: str,
    init_status: dict[str, Any],
    agent_fn: Callable[..., Any],
    phase_fn: Callable[[str], Any],
    log_fn: Callable[..., Any],
) -> dict[str, Any]:
    stage = str(args.get("stage") or "gap").strip().lower()
    if stage not in {"gap", "stage1", "stage2", "full"}:
        raise ValueError(f"Unsupported deep_exploration stage={stage!r}; expected gap, stage1, stage2, or full")

    checkpoint = dict(init_status.get("checkpoint") or {})
    artifacts = list(init_status.get("artifacts") or [])
    gap_artifact_id: str | None = args.get("selected_gap_artifact_id") or checkpoint.get("active_gap_artifact_id")
    gap_row = _find_artifact(artifacts, artifact_id=str(gap_artifact_id) if gap_artifact_id else None, artifact_type="GapAnalysis" if stage != "gap" else None)
    if gap_row and not gap_artifact_id:
        gap_artifact_id = str(gap_row["artifact_id"])
    gap_file_path = str(gap_row["file_path"]) if gap_row and gap_row.get("file_path") else None

    if stage in {"gap", "full"}:
        gap_rec = await _deep_gap(bridge, args, goal=goal, artifacts=artifacts, agent_fn=agent_fn, phase_fn=phase_fn)
        gap_artifact_id, gap_file_path = gap_rec["artifact_id"], gap_rec["file_path"]
        if stage == "gap":
            log_fn(f"deep_exploration stage=gap completed ({gap_artifact_id}); awaiting gap selection")
            return {
                "ok": True,
                "mode": "deep_exploration",
                "stage": "gap",
                "room_id": bridge.room_id,
                "completed": False,
                "gap_artifact_id": gap_artifact_id,
                "gap_file_path": gap_file_path,
                "gaps": list(gap_rec["result"].get("gaps") or []),
                "recommended_gap_id": gap_rec["result"].get("recommended_gap_id"),
                "next_stage_args": {
                    "kvasir_root": str(bridge.kvasir_root),
                    "project": str(bridge.project),
                    "room_id": bridge.room_id,
                    "mode": "deep_exploration",
                    "stage": "stage1",
                    "selected_gap_artifact_id": gap_artifact_id,
                },
            }

    locked_card_id: str | None = args.get("locked_ideacard_artifact_id") or checkpoint.get("active_candidate_artifact_id")
    locked_card_path: str | None = None
    review_files: list[str] = []
    audit_blocked_ids: list[str] = list(checkpoint.get("audit_blocked_artifact_ids") or [])
    revision_count = int(checkpoint.get("revision_count") or 0)

    if stage in {"stage1", "full"}:
        s1 = await _deep_stage1(
            bridge,
            args,
            goal=goal,
            stage=stage,
            gap_artifact_id=gap_artifact_id,
            gap_file_path=gap_file_path,
            revision_count=revision_count,
            audit_blocked_ids=audit_blocked_ids,
            agent_fn=agent_fn,
            phase_fn=phase_fn,
        )
        if s1["rejected"]:
            return s1["response"]
        locked_card_id, locked_card_path = s1["locked_card_id"], s1["locked_card_path"]
        review_files, revision_count, audit_blocked_ids = s1["review_files"], s1["revision_count"], s1["audit_blocked_ids"]
        if stage == "stage1":
            log_fn(f"deep_exploration stage=stage1 locked IdeaCard {locked_card_id}; awaiting stage2 handoff")
            return {
                "ok": True,
                "mode": "deep_exploration",
                "stage": "stage1",
                "room_id": bridge.room_id,
                "completed": False,
                "gap_artifact_id": gap_artifact_id,
                "locked_ideacard_artifact_id": locked_card_id,
                "locked_ideacard_file_path": locked_card_path,
                "revision_count": revision_count,
                "audit_blocked_artifact_ids": audit_blocked_ids,
                "next_stage_args": {
                    "kvasir_root": str(bridge.kvasir_root),
                    "project": str(bridge.project),
                    "room_id": bridge.room_id,
                    "mode": "deep_exploration",
                    "stage": "stage2",
                    "selected_gap_artifact_id": gap_artifact_id,
                    "locked_ideacard_artifact_id": locked_card_id,
                },
            }

    if not locked_card_path:
        card_row = _find_artifact(artifacts, artifact_id=locked_card_id, artifact_type="IdeaCard")
        if card_row:
            locked_card_id = str(card_row["artifact_id"])
            locked_card_path = str(card_row.get("file_path") or "") or None
        elif isinstance(args.get("locked_ideacard_path"), str) and Path(args["locked_ideacard_path"]).expanduser().is_file():
            ext_path = Path(args["locked_ideacard_path"])
            locked_card_id, locked_card_path = await _register_external_card(
                bridge, ext_path, goal=goal, title=f"Locked IdeaCard ({ext_path.name})", phase_name="stage1_locked", round_id="C_locked"
            )
    if not locked_card_id or not locked_card_path:
        raise RuntimeError("deep_exploration stage2 requires locked_ideacard_artifact_id (or locked_ideacard_path)")

    if not review_files:
        review_files = [
            str(a["file_path"])
            for a in artifacts
            if a.get("artifact_type") in {"MetaReview", "ObjectionValidation", "FeedbackAudit"} and a.get("file_path") and Path(str(a["file_path"])).is_file()
        ]
    return await _deep_stage2(
        bridge,
        args,
        goal=goal,
        stage=stage,
        gap_artifact_id=gap_artifact_id,
        gap_file_path=gap_file_path,
        locked_card_id=locked_card_id,
        locked_card_path=locked_card_path,
        review_files=review_files,
        audit_blocked_ids=audit_blocked_ids,
        agent_fn=agent_fn,
        phase_fn=phase_fn,
        log_fn=log_fn,
    )


async def run_ideaspark_workflow(
    args: dict[str, Any],
    *,
    agent: Callable[..., Any],
    parallel: Callable[..., Any] | None = None,
    phase: Callable[[str], Any] | None = None,
    log: Callable[..., Any] | None = None,
    conversation_id: str = "",
    step_index: Any = None,
) -> dict[str, Any]:
    """Execute the deterministic Idea-Spark AGY workflow for open/breadth/deep modes."""
    phase_fn = phase or (lambda _name: None)
    log_fn = log or (lambda *_a: None)

    kvasir_root = Path(args["kvasir_root"]).expanduser().resolve()
    project = Path(args["project"]).expanduser().resolve()
    room_id = str(args["room_id"]).strip()
    if not room_id:
        raise ValueError("args['room_id'] must be a nonempty string")
    state_dir = project / ".kvasir" / "delphi"
    python_bin = await _base.resolve_python_bin(args)

    with tempfile.TemporaryDirectory(prefix=f"ideaspark_wf_{room_id[:16]}_") as tmp_root:
        bridge = IdeaSparkBridge(
            kvasir_root=kvasir_root,
            project=project,
            state_dir=state_dir,
            tmp_dir=Path(tmp_root),
            python_bin=python_bin,
            workflow="idea_spark",
            cli_subcommand="call",
            room_id=room_id,
        )
        init_status = _require_ok(await bridge.status(limit=50), "status")
        index_path = init_status.get("artifact_index_path")
        if index_path and Path(str(index_path)).is_file():
            try:
                all_arts = json.loads(Path(str(index_path)).read_text(encoding="utf-8"))
                if isinstance(all_arts, list):
                    init_status = {**init_status, "artifacts": all_arts}
            except (OSError, ValueError):
                pass
        if init_status.get("is_terminal"):
            return {
                "ok": True,
                "room_id": room_id,
                "mode": init_status.get("mode"),
                "status": init_status.get("status"),
                "already_terminal": True,
                "conversation_id": conversation_id,
                "step_index": step_index,
            }

        mode = str(args.get("mode") or init_status.get("mode") or "open_discussion")
        room_meta = _read_room_meta(init_status.get("database_path"), room_id)
        goal = str(args.get("goal") or room_meta.get("topic") or room_meta.get("title") or "(goal unavailable)")
        room_dir = state_dir / "idea-spark" / "rooms" / room_id

        if mode == "open_discussion":
            outcome = await _run_open_discussion(
                bridge, args, goal=goal, init_status=init_status, agent_fn=agent, parallel_fn=parallel, phase_fn=phase_fn, log_fn=log_fn
            )
        elif mode == "breadth_exploration":
            outcome = await _run_breadth_exploration(
                bridge, args, goal=goal, room_dir=room_dir, agent_fn=agent, parallel_fn=parallel, phase_fn=phase_fn, log_fn=log_fn
            )
        elif mode == "deep_exploration":
            outcome = await _run_deep_exploration(
                bridge, args, goal=goal, init_status=init_status, agent_fn=agent, phase_fn=phase_fn, log_fn=log_fn
            )
        else:
            raise ValueError(f"Unsupported Idea-Spark mode: {mode!r}")

        outcome["conversation_id"] = conversation_id
        outcome["step_index"] = step_index
        return outcome
