"""Stdlib-only AGY run_workflow supervisor for Delphi Idea-Spark.

Supports all three Idea-Spark modes (`open_discussion`, `breadth_exploration`,
and two-stage `deep_exploration`) while preserving Main Agent ownership of
fuzzy choices and model tier overrides via `args`.
"""
from __future__ import annotations

from collections.abc import Callable
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import sys
import tempfile
from typing import Any


def _load_workflow_base() -> Any:
    key = "_delphi_workflow_base"
    if (cached := sys.modules.get(key)) is not None:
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
_S, _B, _I, _SL = _base.SCHEMA_STR, _base.SCHEMA_BOOL, _base.SCHEMA_INT, _base.SCHEMA_STR_LIST
_obj, _enum, _arr = _base.schema_obj, _base.schema_enum, _base.schema_array

DEFAULT_REVIEWERS = ("PriorArtBreaker", "FeasibilityBreaker", "SkepticalAC", "ExperimentPlanner")

DEFAULT_MODEL_TIERS: dict[str, str] = {
    "default": "inherit",
    "reader": "flash",
    "planner": "flash",
    "portfolio_writer": "flash",
    "objection_validator": "pro",
    "feedback_auditor": "pro",
    "auditor": "pro",
    "gatekeeper": "pro",
    "proposal_writer": "pro",
    "proposal_auditor": "pro",
}

_ROOM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_OPEN_SEED_TYPES = frozenset({"ResearchGoal", "IdeaCard", "EvaluationRubric", "AtomicClaim", "Assumption", "GapAnalysis"})

_BRIDGE_OP_RE = re.compile(r"\b(?:bridge|synthesis|synthesize|integrate|unify)\b", re.IGNORECASE)
_ALT_OPS = ("replace", "decouple", "subtractive_removal", "diagnostic", "empirical_analysis")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_DISPLAY_MATH_RE = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]", re.DOTALL)
_TRACK_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?(?:track|seed|ideator|agent|slot)\b[^\n]*$", re.I | re.M)
_VALID_GATE_DECISIONS = ("accepted", "needs_more_evidence", "rejected", "retracted", "superseded")

DELIVERY_TEXT_SCHEMA = _obj({"summary": _S, "body": _S}, ("summary",))
OPEN_REVIEWER_SCHEMA = _obj(
    {"has_blocking_objection": _B, "defect_classes": _SL, "primary_origins": _SL, "blocking_objections": _SL, "unresolved_questions": _SL, "summary": _S, "body": _S},
    ("has_blocking_objection", "primary_origins", "summary"),
)
VALIDATOR_SCHEMA = _obj(
    {
        "route_rejection_supported": _B,
        "feedback_candidates": _arr(_obj({"id": _S, "kind": _S, "text": _S}, ("id", "text"))),
        "unresolved_needs": _SL,
        "summary": _S,
        "body": _S,
    },
    ("route_rejection_supported", "feedback_candidates", "summary"),
)
AUDITOR_SCHEMA = _obj(
    {
        "issue_review_assessment": _enum(("upheld", "disputed", "uncertain")),
        "route_rejection_upheld": _B,
        "bundle_status": _enum(("released", "audit_blocked")),
        "released_feedback_ids": _SL,
        "withheld_feedback_ids": _SL,
        "unresolved_needs": _SL,
        "summary": _S,
        "body": _S,
    },
    ("issue_review_assessment", "route_rejection_upheld", "bundle_status", "released_feedback_ids", "summary"),
)
REREVIEW_SCHEMA = _obj(
    {"resolved_issues": _SL, "unresolved_issues": _SL, "bloat_prune_items": _SL, "coverage_complete": _B, "recommended_verdict": _S, "summary": _S, "body": _S},
    ("coverage_complete", "summary"),
)
GATEKEEPER_SCHEMA = _obj(
    {"gate_type": _S, "decision": _enum(_VALID_GATE_DECISIONS), "rationale": _S, "coverage_complete": _B, "summary": _S, "body": _S},
    ("decision", "rationale", "coverage_complete"),
)
BREADTH_PLANNER_SCHEMA = _obj(
    {"obvious_blacklist": _SL, "seeds": _arr(_obj({"id": _S, "track": _enum(("A", "B")), "direction": _S, "op_type": _S, "input_paths": _SL}, ("track", "direction", "op_type")))},
    ("obvious_blacklist", "seeds"),
)
BREADTH_REVIEWER_SCHEMA = _obj(
    {
        "card_evaluations": _arr(
            _obj(
                {"card_id": _S, "scoop_level": _S, "parsimony": _I, "provisional_tier": _S, "weakest_dimension": _S, "strongest_objection": _S, "layer1_eliminate": _B, "layer1_reason": _S},
                ("card_id", "provisional_tier"),
            )
        ),
        "pairwise_comparisons": _arr(_obj({"card_a": _S, "card_b": _S, "winner": _enum(("A", "B", "tie")), "rationale": _S}, ("card_a", "card_b", "winner"))),
        "bottom_half_discards": _SL,
        "summary": _S,
        "body": _S,
    },
    ("card_evaluations", "pairwise_comparisons", "summary"),
)
ADJUDICATOR_SCHEMA = _obj(
    {
        "tier1_card_ids": _SL,
        "tier2_card_ids": _SL,
        "tier3_card_ids": _SL,
        "polish_targets": _arr(_obj({"card_id": _S, "target_dimension": _S, "prune_instruction": _S}, ("card_id", "prune_instruction"))),
        "clusters": _arr(_obj({"cluster_name": _S, "card_ids": _SL, "distilled_lesson": _S}, ("cluster_name", "card_ids"))),
        "rationale": _S,
    },
    ("tier1_card_ids", "tier2_card_ids", "tier3_card_ids", "rationale"),
)
GAP_FINDER_SCHEMA = _obj(
    {"gaps": _arr(_obj({"gap_id": _S, "title": _S, "stakes": _S}, ("gap_id", "title"))), "recommended_gap_id": _S, "summary": _S, "body": _S},
    ("gaps", "summary"),
)
DEEP_REVIEWER_SCHEMA = _obj(
    {"recommendation": _enum(("survive", "revise", "reject")), "has_blocking_objection": _B, "defect_classes": _SL, "weakest_dimension": _S, "strongest_objection": _S, "structural_requirement": _S, "summary": _S, "body": _S},
    ("recommendation", "has_blocking_objection", "summary"),
)
PROPOSAL_AUDITOR_SCHEMA = _obj(
    {
        "recommended_action": _enum(("ready_for_human", "revise_proposal", "return_to_innovator", "return_to_gap_finder", "incomplete")),
        "coverage_complete": _B,
        "audit_blocked": _B,
        "approved_diagnoses": _SL,
        "prune_items": _SL,
        "structural_requirement": _S,
        "unresolved_needs": _SL,
        "summary": _S,
        "body": _S,
    },
    ("recommended_action", "coverage_complete", "summary"),
)


class IdeaSparkBridge(_base.DelphiCallBridge):
    """Async subprocess client for Delphi Idea-Spark CLI actions."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("workflow", "idea_spark")
        kwargs.setdefault("request_id_actions", frozenset({"open", "prepare", "collect", "update"}))
        super().__init__(**kwargs)

    async def prepare(self, agent_id: str, *, role: str | None = None, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.call_ok("prepare", label=f"prepare({agent_id})", agent_id=agent_id, role=role, payload=payload)

    async def collect(self, receipt_paths: list[str]) -> dict[str, Any]:
        return await self.call_ok("collect", receipt_paths=receipt_paths)

    async def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.call_ok("update", payload=payload)

    async def finish_room(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.call_ok("finish", payload=payload)


def resolve_model_tier(args: dict[str, Any], *role_keys: str) -> str:
    return _base.resolve_model_tier(args, *role_keys, defaults=DEFAULT_MODEL_TIERS)


def ensure_written(file_path: Path, raw_result: Any, *, fallback_title: str) -> bool:
    return _base.ensure_delivery_file(file_path, raw_result, fallback_title=fallback_title)


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _validate_room_id(room_id: str) -> str:
    if not isinstance(room_id, str) or not _ROOM_ID_RE.fullmatch(room_id) or ".." in room_id:
        raise ValueError("args['room_id'] must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ without '..'")
    return room_id


def _read_room_meta(db_path: str | None, room_id: str) -> dict[str, Any]:
    if not db_path or not Path(db_path).is_file():
        return {}
    try:
        with contextlib.closing(
            sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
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


def _needs_bloat_rewrite(delivery: dict[str, Any], file_path: Path) -> tuple[bool, dict[str, Any]]:
    metrics = delivery.get("bloat_metrics")
    if not isinstance(metrics, dict):
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            metrics = {"word_count": 0, "display_equation_count": 0}
        else:
            metrics = {
                "word_count": len(re.findall(r"\S+", text)),
                "display_equation_count": len(_DISPLAY_MATH_RE.findall(_FENCED_CODE_RE.sub("", text))),
            }
    return (int(metrics.get("display_equation_count", 0)) > 0 or int(metrics.get("word_count", 0)) > 750), metrics


def _find_artifact(
    artifacts: list[dict[str, Any]],
    artifact_id: str | None = None,
    artifact_type: str | None = None,
    *,
    strict_id: bool = False,
) -> dict[str, Any] | None:
    if artifact_id:
        for item in artifacts:
            if item.get("artifact_id") == artifact_id:
                if artifact_type and item.get("artifact_type") != artifact_type:
                    raise ValueError(f"Artifact {artifact_id} has type {item.get('artifact_type')!r}, expected {artifact_type!r}")
                return item
        if strict_id:
            raise ValueError(f"Artifact {artifact_id!r} not found in room")
        return None
    if artifact_type:
        for item in artifacts:
            if item.get("artifact_type") == artifact_type:
                return item
    return None


def _existing_paths(artifacts: list[dict[str, Any]], *, types: set[str] | None = None) -> list[str]:
    return [
        str(a["file_path"])
        for a in artifacts
        if (types is None or a.get("artifact_type") in types) and a.get("file_path") and Path(str(a["file_path"])).is_file()
    ]


def _need_items(queries: list[str], rationale: str) -> list[dict[str, str]]:
    return [{"target_artifact_type": "PriorArtEvidence", "query": q[:240], "rationale": rationale, "created_by": "parent"} for q in queries]


def aggregate_review_origins(review_records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold shared-origin echoes to weight 1 and spotlight unique-origin findings."""
    by_origin: dict[str, list[dict[str, Any]]] = {}
    origin_labels: dict[str, str] = {}
    for rec in review_records:
        seen_for_rec: set[str] = set()
        for label in _base.clean_str_list(rec["result"].get("primary_origins"), unique=False):
            norm = re.sub(r"\s+", " ", label.lower())
            if norm not in seen_for_rec:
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
            lone_origins.append({"origin": label, "reviewer": rec["role"], "artifact_id": rec["artifact_id"], "has_blocking_objection": bool(rec["result"].get("has_blocking_objection"))})
        else:
            canonical_id = recs[0]["artifact_id"]
            alias_links.extend(
                {"source_artifact_id": d["artifact_id"], "relation": "aliases", "target_artifact_id": canonical_id}
                for d in recs[1:]
                if d["artifact_id"] != canonical_id
            )
            shared_echoes.append({"origin": label, "reviewers": [r["role"] for r in recs], "artifact_ids": [r["artifact_id"] for r in recs], "count": len(recs), "annotation": f"[shared-origin echo x{len(recs)} -> weight 1]"})

    lines = [
        "## Origin-Deduplicated Triage Summary",
        "### Lone-Origin Spotlight (Unique Specialist Findings — Top Priority)",
        *([f"- `{i['reviewer']}` (`{i['artifact_id']}`): {i['origin']}{' [BLOCKING]' if i['has_blocking_objection'] else ''}" for i in lone_origins] or ["- (none)"]),
        "### Folded Shared-Origin Echoes (Collapsed to Weight 1)",
        *([f"- {i['annotation']} origin=`{i['origin']}` across {', '.join(i['reviewers'])} ({', '.join(i['artifact_ids'])})" for i in shared_echoes] or ["- (none)"]),
    ]
    return {"lone_origins": lone_origins, "shared_echoes": shared_echoes, "alias_links": alias_links, "markdown": "\n".join(lines)}


def enforce_planner_seeds(raw_seeds: list[dict[str, Any]], candidate_count: int) -> list[dict[str, Any]]:
    """Normalize seeds and enforce the hard `Bridge/Synthesis <= 1` invariant."""
    seeds: list[dict[str, Any]] = []
    bridge_seen = alt_idx = 0
    for idx in range(1, candidate_count + 1):
        item = raw_seeds[idx - 1] if idx - 1 < len(raw_seeds) else {}
        default_track = "A" if idx % 2 == 1 else "B"
        track = str(item.get("track") or default_track).strip().upper()
        op_type = str(item.get("op_type") or _ALT_OPS[(idx - 1) % len(_ALT_OPS)]).strip()
        if _BRIDGE_OP_RE.search(op_type):
            if bridge_seen >= 1:
                op_type = _ALT_OPS[alt_idx % len(_ALT_OPS)]
                alt_idx += 1
            else:
                bridge_seen += 1
        seeds.append({
            "id": str(item.get("id") or f"seed-{idx}"),
            "track": track if track in {"A", "B"} else default_track,
            "direction": str(item.get("direction") or f"Orthogonal mechanism branch {idx}").strip(),
            "op_type": op_type,
            "input_paths": _base.clean_str_list(item.get("input_paths"), unique=False),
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
        blind_path = blind_dir / f"{anon_id}.md"
        _base.atomic_write_text(blind_path, _strip_identifying_headers(Path(cand["file_path"]).read_text(encoding="utf-8", errors="replace"), anon_id))
        meta = {k: cand.get(k, "") for k in ("artifact_id", "file_path", "track", "op_type", "seed_id")}
        anon_cards.append({"anon_id": anon_id, "blind_file_path": str(blind_path), **meta})
        mapping[anon_id] = meta
    map_path = room_dir / "anonymization_map.json"
    _base.atomic_write_text(map_path, json.dumps(mapping, ensure_ascii=False, indent=2) + "\n")
    return anon_cards, map_path


def _anon_id_lookup(anon_cards: list[dict[str, Any]], *, target: str = "artifact_id") -> dict[str, str]:
    lookup: dict[str, str] = {}
    for card in anon_cards:
        val = card[target]
        for key in (card["artifact_id"], card["anon_id"]):
            lookup[key] = lookup[key.lower()] = val
    return lookup


def _canonical_pair_winners(comparisons: Any, valid_lookup: dict[str, str] | None = None) -> dict[tuple[str, str], str]:
    winners: dict[tuple[str, str], str] = {}
    for comp in _as_list(comparisons):
        if not isinstance(comp, dict):
            continue
        raw_a, raw_b = str(comp.get("card_a") or "").strip(), str(comp.get("card_b") or "").strip()
        raw_w = str(comp.get("winner") or "").strip()
        if valid_lookup is not None:
            a = valid_lookup.get(raw_a) or valid_lookup.get(raw_a.lower()) or ""
            b = valid_lookup.get(raw_b) or valid_lookup.get(raw_b.lower()) or ""
        else:
            a, b = raw_a, raw_b
        w_norm = raw_w.upper() if raw_w.lower() in {"a", "b"} else raw_w.lower()
        if a and b and a != b and w_norm in {"A", "B", "tie"}:
            winners[(a, b) if a < b else (b, a)] = a if w_norm == "A" else (b if w_norm == "B" else "tie")
    return winners


def compute_swap_consistency(
    order_x_result: dict[str, Any],
    order_y_result: dict[str, Any],
    *extra_results: dict[str, Any],
    anon_cards: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare pairwise winners across blind reviewer presentation orders."""
    results = [order_x_result, order_y_result, *extra_results]
    if anon_cards is not None:
        valid_lookup: dict[str, str] | None = _anon_id_lookup(anon_cards, target="anon_id")
    else:
        valid_lookup = {}
        for res in results:
            for comp in _as_list(res.get("pairwise_comparisons") if isinstance(res, dict) else None):
                if not isinstance(comp, dict):
                    continue
                for field in ("card_a", "card_b"):
                    val = str(comp.get(field) or "").strip()
                    if val:
                        key = val.lower()
                        if key not in valid_lookup or (val != key and valid_lookup[key] == key):
                            valid_lookup[key] = val
                        valid_lookup[val] = valid_lookup[key]
    winner_maps = [_canonical_pair_winners(res.get("pairwise_comparisons") if isinstance(res, dict) else None, valid_lookup) for res in results]
    total = consistent = 0
    flipped: list[dict[str, Any]] = []
    wins_by_card: dict[str, int] = {}
    for i in range(len(winner_maps)):
        for j in range(i + 1, len(winner_maps)):
            wx, wy = winner_maps[i], winner_maps[j]
            for pair in sorted(set(wx) & set(wy)):
                total += 1
                vx, vy = wx[pair], wy[pair]
                if vx == vy:
                    consistent += 1
                    if vx != "tie":
                        wins_by_card[vx] = wins_by_card.get(vx, 0) + 2
                else:
                    entry: dict[str, Any] = {"pair": list(pair), "order_x_winner": vx, "order_y_winner": vy}
                    if len(winner_maps) > 2:
                        entry["reviewers"] = [i + 1, j + 1]
                    flipped.append(entry)
                    for v in (vx, vy):
                        if v != "tie":
                            wins_by_card[v] = wins_by_card.get(v, 0) + 1
    ratio: float | None = (consistent / total) if total else None
    ratio_label = f"{ratio:.0%}" if ratio is not None else "N/A"
    lines = [
        "## Pairwise Swap-Consistency Summary (Order X vs Reversed Order Y)",
        f"- Shared pairs compared: {total} | Swap-consistent: {consistent}/{total} ({ratio_label})",
        *(
            ["- Order-flipped pairs (treat cautiously):", *(f"  - {i['pair'][0]} vs {i['pair'][1]}: Order X -> {i['order_x_winner']}, Order Y -> {i['order_y_winner']}" for i in flipped)]
            if flipped
            else ["- Order-flipped pairs: none"]
        ),
    ]
    if wins_by_card:
        ranked = ", ".join(f"{cid} ({cnt})" for cid, cnt in sorted(wins_by_card.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"- Combined pairwise wins: {ranked}")
    return {"total_pairs": total, "consistent_pairs": consistent, "consistency_ratio": ratio, "flipped_pairs": flipped, "wins_by_card": wins_by_card, "markdown": "\n".join(lines)}


def sanitize_disjoint_tiers(
    anon_cards: list[dict[str, Any]],
    tier1_raw: list[str],
    tier2_raw: list[str],
    tier3_raw: list[str],
) -> tuple[list[str], list[str], list[str]]:
    """Map anonymized or raw IDs to strictly disjoint artifact_id tier lists."""
    lookup = _anon_id_lookup(anon_cards, target="artifact_id")
    all_ids = [c["artifact_id"] for c in anon_cards]
    assigned: set[str] = set()

    def _resolve(raw_list: Any) -> list[str]:
        out: list[str] = []
        for item in _as_list(raw_list):
            if isinstance(item, str) and (aid := lookup.get(item.strip()) or lookup.get(item.strip().lower())) and aid not in assigned:
                assigned.add(aid)
                out.append(aid)
        return out

    tier1, tier2, tier3 = _resolve(tier1_raw), _resolve(tier2_raw), _resolve(tier3_raw)
    tier2.extend(aid for aid in all_ids if aid not in assigned)
    return tier1, tier2, tier3


class _IdeaSparkRunner:
    def __init__(
        self,
        *,
        bridge: IdeaSparkBridge,
        args: dict[str, Any],
        goal: str,
        agent_fn: Callable[..., Any],
        parallel_fn: Callable[..., Any] | None,
        phase_fn: Callable[[str], Any],
        log_fn: Callable[..., Any],
    ) -> None:
        self.bridge, self.args, self.goal = bridge, args, goal
        self.agent_fn, self.parallel_fn, self.phase, self.log = agent_fn, parallel_fn, phase_fn, log_fn

    def model(self, *role_keys: str) -> str:
        return resolve_model_tier(self.args, *role_keys)

    async def invoke(self, prompt: str, schema: dict[str, Any], role: str, model: str) -> dict[str, Any]:
        return _base.as_dict(await _base.await_agent_handle(self.agent_fn(prompt=prompt, schema=schema, role=role, workspace="inherit", model=model)))

    async def add_links(self, pairs: list[tuple[str, str, str]]) -> None:
        if links := [{"source_artifact_id": s, "relation": rel, "target_artifact_id": t} for s, rel, t in pairs if s != t]:
            await self.bridge.update({"links": links})

    async def checkpoint(self, **fields: Any) -> None:
        await self.bridge.update({"checkpoint": fields})

    async def register_external_card(self, src_path: Path, *, title: str, phase_name: str, round_id: str) -> tuple[str, str]:
        resolved = src_path.expanduser().resolve()
        if not resolved.is_file():
            raise RuntimeError(f"IdeaCard file does not exist: {resolved}")
        prep = await self.bridge.prepare(
            "parent",
            role="Parent",
            payload={"task": f"Register IdeaCard ({resolved.name}) for goal: {self.goal}", "title": title, "artifact_type": "IdeaCard", "inputs": [str(resolved)], "phase": phase_name, "round_id": round_id, "auto_covered_sources": False},
        )
        _base.atomic_write_text(Path(prep["file_path"]), resolved.read_text(encoding="utf-8", errors="replace"))
        await self.bridge.collect([prep["receipt_path"]])
        return str(prep["artifact_id"]), str(prep["file_path"])

    def _spec(
        self,
        agent_id: str,
        role: str,
        artifact_type: str,
        title: str,
        task: str,
        *,
        inputs: list[str],
        phase_name: str,
        round_id: str,
        schema: dict[str, Any],
        model: str,
        card_role: str | None = None,
        extra_prompt: str = "",
        auto_covered_sources: bool | None = None,
        **meta: Any,
    ) -> dict[str, Any]:
        return {
            "agent_id": agent_id,
            "role": role,
            "card_role": card_role,
            "artifact_type": artifact_type,
            "title": title,
            "task": task,
            "inputs": inputs,
            "phase_name": phase_name,
            "round_id": round_id,
            "schema": schema,
            "model": model,
            "extra_prompt": extra_prompt,
            "auto_covered_sources": auto_covered_sources,
            **meta,
        }

    def _trim_spec(
        self,
        orig_rec: dict[str, Any],
        metrics: dict[str, Any],
        *,
        agent_id: str,
        role: str,
        title: str,
        phase_name: str,
        round_id: str,
        model: str,
        card_role: str | None = None,
        extra_inputs: list[str] | None = None,
        **meta: Any,
    ) -> dict[str, Any]:
        return self._spec(
            agent_id,
            role,
            "IdeaCard",
            title,
            (
                f"Perform ONE strict subtractive rewrite of Stage-1 IdeaCard ({orig_rec['artifact_id']}) "
                f"because bloat_metrics exceeded limits (words={metrics.get('word_count')}, "
                f"display_equations={metrics.get('display_equation_count')}). "
                "Remove ALL display equations (0 display equations) and trim strictly under 500 words."
            ),
            inputs=[orig_rec["file_path"], *(extra_inputs or [])],
            phase_name=phase_name,
            round_id=round_id,
            schema=DELIVERY_TEXT_SCHEMA,
            model=model,
            card_role=card_role,
            auto_covered_sources=False,
            orig_artifact_id=orig_rec["artifact_id"],
            **meta,
        )

    async def deliver_batch(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
            prep = await self.bridge.prepare(spec["agent_id"], role=spec.get("role"), payload=payload)
            prompt = str(prep["instructions"]) + (f"\n\n{spec['extra_prompt']}" if spec.get("extra_prompt") else "")
            prompt += "\n\nReturn structured JSON matching the required schema via `finish` (include `body` if writing the file fails)."
            prepared.append({"spec": spec, "prep": prep, "prompt": prompt, "schema": spec["schema"], "role": spec.get("card_role") or spec.get("role") or spec["agent_id"], "model": spec["model"]})

        def _spawn(item: dict[str, Any]) -> Any:
            return self.agent_fn(prompt=item["prompt"], schema=item["schema"], role=item["role"], workspace="inherit", model=item["model"])

        raw_outputs = [await _base.await_agent_handle(_spawn(prepared[0]))] if len(prepared) == 1 else await _base.run_parallel(self.parallel_fn, prepared, _spawn)
        fallbacks = [ensure_written(Path(i["prep"]["file_path"]), raw, fallback_title=i["spec"]["title"]) for i, raw in zip(prepared, raw_outputs)]
        deliveries = (await self.bridge.collect([i["prep"]["receipt_path"] for i in prepared])).get("deliveries") or []
        return [
            {
                "spec": i["spec"],
                "agent_id": i["spec"]["agent_id"],
                "role": i["spec"].get("role") or i["spec"]["agent_id"],
                "artifact_id": str(i["prep"]["artifact_id"]),
                "file_path": str(i["prep"]["file_path"]),
                "receipt_path": str(i["prep"]["receipt_path"]),
                "result": _base.as_dict(raw),
                "delivery": deliveries[idx] if idx < len(deliveries) else {},
                "used_fallback": fallbacks[idx],
            }
            for idx, (i, raw) in enumerate(zip(prepared, raw_outputs))
        ]

    async def deliver_one(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return (await self.deliver_batch([self._spec(*args, **kwargs)]))[0]

    async def validation_audit_pair(
        self,
        *,
        target_artifact_ids: list[str],
        input_paths: list[str],
        round_id: str,
        phase_prefix: str,
        context_summary: str,
    ) -> dict[str, Any]:
        val_rec = await self.deliver_one(
            f"objection-validator-{round_id}",
            "ObjectionValidator",
            "ObjectionValidation",
            f"Objection validation ({round_id})",
            f"Independently verify blocking objections for goal: {self.goal}. Drop `not_real` allegations and `parameter` nitpicks; separate `impossibility` vs `regime`; emit exact IDed `feedback_candidates`.",
            inputs=input_paths,
            phase_name=f"{phase_prefix}_validate",
            round_id=round_id,
            schema=VALIDATOR_SCHEMA,
            model=self.model("objection_validator", "auditor"),
            extra_prompt=context_summary,
        )
        await self.add_links([(val_rec["artifact_id"], "validates", tid) for tid in target_artifact_ids])

        candidates = _as_list(val_rec["result"].get("feedback_candidates"))
        candidate_map = {str(c["id"]): str(c["text"]) for c in candidates if isinstance(c, dict) and c.get("id") and c.get("text")}
        aud_rec = await self.deliver_one(
            f"feedback-auditor-{round_id}",
            "FeedbackAuditor",
            "FeedbackAudit",
            f"Feedback audit ({round_id})",
            f"Independently audit ObjectionValidation ({val_rec['artifact_id']}) against raw originals for goal: {self.goal}. Check all 5 gates on every candidate ID verbatim; approve or withhold whole items only.",
            inputs=[*input_paths, val_rec["file_path"]],
            phase_name=f"{phase_prefix}_audit",
            round_id=round_id,
            schema=AUDITOR_SCHEMA,
            model=self.model("feedback_auditor", "auditor"),
            extra_prompt=f"Candidate feedback items to audit verbatim:\n{json.dumps(candidates, ensure_ascii=False, indent=2)}",
        )
        await self.add_links([(aud_rec["artifact_id"], "audits", val_rec["artifact_id"])])

        aud_res = aud_rec["result"]
        is_blocked = str(aud_res.get("bundle_status") or "") != "released" or str(aud_res.get("issue_review_assessment") or "") != "upheld"
        approved_feedback = [] if is_blocked else [f"[{fid}] {candidate_map[str(fid)]}" for fid in _as_list(aud_res.get("released_feedback_ids")) if str(fid) in candidate_map]
        return {
            "validator": val_rec,
            "auditor": aud_rec,
            "approved_feedback": approved_feedback,
            "audit_blocked_ids": [aud_rec["artifact_id"]] if is_blocked else [],
            "route_rejection_upheld": not is_blocked and bool(val_rec["result"].get("route_rejection_supported")) and bool(aud_res.get("route_rejection_upheld")),
            "unresolved_needs": _base.clean_str_list([*_as_list(val_rec["result"].get("unresolved_needs")), *_as_list(aud_res.get("unresolved_needs"))]),
        }

    async def run_open_discussion(self, init_status: dict[str, Any]) -> dict[str, Any]:
        artifacts = list(init_status.get("artifacts") or [])
        seed_artifacts = [a for a in artifacts if a.get("artifact_type") in _OPEN_SEED_TYPES]
        seed_inputs = _existing_paths(seed_artifacts)
        seed_artifact_ids = [str(a["artifact_id"]) for a in seed_artifacts if a.get("artifact_id")]

        seed_idea_path = self.args.get("seed_idea_path")
        if isinstance(seed_idea_path, str) and seed_idea_path.strip() and not _find_artifact(artifacts, artifact_type="IdeaCard"):
            self.phase("r0-seed")
            aid, fpath = await self.register_external_card(Path(seed_idea_path), title=f"Seed IdeaCard ({Path(seed_idea_path).name})", phase_name="seed", round_id="r0")
            seed_artifact_ids.append(aid)
            seed_inputs.append(fpath)
            await self.checkpoint(phase="seed", next_action="r1_review")

        reviewers = _base.clean_str_list(self.args.get("reviewers"), unique=False) or list(DEFAULT_REVIEWERS)
        auto_close_gate = bool(self.args.get("auto_close_gate", True))

        self.phase("r1-review")
        r1_records = await self.deliver_batch([
            self._spec(
                f"{_base.normalize_role_key(role)}-r1",
                role,
                "MetaReview",
                f"r1 Independent Review ({role})",
                f"Independently critique the research idea for goal: {self.goal}. Evaluate after neutral anonymization (strip hype/acronyms), run dual-channel prior-art checks, score Parsimony (0-3), and classify defects into impossibility | regime | parameter.",
                inputs=seed_inputs,
                phase_name="review",
                round_id="r1",
                schema=OPEN_REVIEWER_SCHEMA,
                model=self.model(role, "reviewer"),
                card_role=f"r1 {role}",
            )
            for role in reviewers
        ])
        await self.checkpoint(phase="review", next_action="r1_5_triage")

        self.phase("r1.5-triage-and-audit")
        origin_triage = aggregate_review_origins(r1_records)
        if origin_triage["alias_links"]:
            await self.bridge.update({"links": origin_triage["alias_links"]})

        blocking_records = [r for r in r1_records if r["result"].get("has_blocking_objection")]
        audit_result: dict[str, Any] | None = None
        audit_blocked_ids: list[str] = []
        approved_feedback: list[str] = []
        audit_files: list[str] = []
        if blocking_records:
            audit_result = await self.validation_audit_pair(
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
                upd["needs"] = _need_items(audit_result["unresolved_needs"], "Unresolved dependency routed from r1.5 audit")
            await self.bridge.update(upd)

        self.phase("r2-rebuttal")
        approved_block = (
            "## Approved Verbatim Feedback to Address\n" + "\n".join(f"- {item}" for item in approved_feedback)
            if approved_feedback
            else "## Approved Verbatim Feedback\n- No blocking allegations passed audit; address non-blocking regime/clarity notes without bloating the core mechanism."
        )
        r2_review_records = (
            [r for r in r1_records if not r["result"].get("has_blocking_objection")]
            if audit_result is not None
            else r1_records
        )
        r2_review_files = [r["file_path"] for r in r2_review_records]
        r2_origin_triage_md = (
            aggregate_review_origins(r2_review_records)["markdown"]
            if audit_result is not None
            else origin_triage["markdown"]
        )
        r2_rec = await self.deliver_one(
            "author-advocate-r2",
            "AuthorAdvocate",
            "Rebuttal",
            "r2 Author Rebuttal & Non-Bloating Revision Plan",
            f"Respond to validated r1 critiques for goal: {self.goal} without mechanism bloat or silent scope drift.",
            inputs=[*seed_inputs, *r2_review_files],
            phase_name="rebuttal",
            round_id="r2",
            schema=DELIVERY_TEXT_SCHEMA,
            model=self.model("author_advocate", "reviewer"),
            extra_prompt=(
                f"{r2_origin_triage_md}\n\n{approved_block}\n\n"
                "Anti-spin & anti-bloat rule: Do NOT bolt on unmotivated modules/losses for regime edge cases; "
                "do NOT treat narrowing the core claim as a verified repair of the original claim."
            ),
            auto_covered_sources=False,
        )
        await self.checkpoint(phase="rebuttal", next_action="r3_rereview")

        self.phase("r3-rereview")
        r3_inputs = [*seed_inputs, *[r["file_path"] for r in r1_records], *audit_files, r2_rec["file_path"]]
        r3_records = await self.deliver_batch([
            self._spec(
                f"{_base.normalize_role_key(role)}-r3",
                role,
                "MetaReview",
                f"r3 Re-review ({role})",
                f"Re-review r2 rebuttal for goal: {self.goal}. Separate resolved vs unresolved issues, PRUNE any unjustified defensive additions, and state whether coverage is complete.",
                inputs=r3_inputs,
                phase_name="re_review",
                round_id="r3",
                schema=REREVIEW_SCHEMA,
                model=self.model("r3_reviewer", "auditor", role, "reviewer"),
                card_role=f"r3 {role}",
                extra_prompt=origin_triage["markdown"],
            )
            for role in reviewers
        ])
        coverage_complete = bool(r3_records) and all(r["result"].get("coverage_complete") is True for r in r3_records)
        unresolved_r3 = _base.clean_str_list([item for r in r3_records for item in _as_list(r["result"].get("unresolved_issues"))])
        r3_update: dict[str, Any] = {"checkpoint": {"phase": "re_review", "coverage_complete": coverage_complete, "audit_blocked_artifact_ids": audit_blocked_ids, "next_action": "r4_gate"}}
        if unresolved_r3:
            r3_update["needs"] = _need_items(unresolved_r3[:10], "Outstanding unresolved issue from r3 re-review")
        await self.bridge.update(r3_update)

        self.phase("r4-gate")
        r4_rec = await self.deliver_one(
            "gatekeeper-r4",
            "Gatekeeper",
            "MetaReview",
            "r4 Terminal Gate Proposal",
            f"Propose the terminal gate decision for goal: {self.goal}. Respect lone-origin specialist findings and shared-origin echo folding (weight 1). Never accept when coverage_complete is false or audit_blocked_artifact_ids is non-empty.",
            inputs=[*r3_inputs, *[r["file_path"] for r in r3_records]],
            phase_name="gate",
            round_id="r4",
            schema=GATEKEEPER_SCHEMA,
            model=self.model("gatekeeper", "auditor"),
            extra_prompt=f"{origin_triage['markdown']}\n\n- r3_coverage_complete: {coverage_complete}\n- audit_blocked_artifact_ids: {json.dumps(audit_blocked_ids)}",
        )

        gk = r4_rec["result"]
        raw_decision = str(gk.get("decision") or "needs_more_evidence")
        if raw_decision not in _VALID_GATE_DECISIONS:
            raw_decision = "needs_more_evidence"
        effective_coverage = coverage_complete and (gk.get("coverage_complete") is True)
        rationale = str(gk.get("rationale") or gk.get("summary") or "Gatekeeper proposal").strip()

        decision, gate_downgraded = raw_decision, False
        guard_reasons = [*(["audit_blocked_artifact_ids=" + str(audit_blocked_ids)] if audit_blocked_ids else []), *(["coverage_complete=False"] if not effective_coverage else [])]
        rejection_audited = bool(audit_result and audit_result.get("route_rejection_upheld")) and not audit_blocked_ids
        if decision == "accepted" and guard_reasons:
            decision, gate_downgraded = "needs_more_evidence", True
            rationale = f"{rationale} [Hard-guard downgrade accepted -> needs_more_evidence: {', '.join(guard_reasons)}]"
        elif decision == "rejected" and not rejection_audited:
            reason = f"audit_blocked_artifact_ids={audit_blocked_ids}" if audit_blocked_ids else "route_rejection_upheld=False"
            decision, gate_downgraded = "needs_more_evidence", True
            rationale = f"{rationale} [Hard-guard downgrade rejected -> needs_more_evidence: {reason}]"

        finish_payload = {
            "gate_type": str(gk.get("gate_type") or "overall"),
            "decision": decision,
            "rationale": rationale,
            "input_artifact_ids": list(dict.fromkeys([*seed_artifact_ids, *[r["artifact_id"] for r in r1_records], r2_rec["artifact_id"], *[r["artifact_id"] for r in r3_records], r4_rec["artifact_id"]])),
            "created_by": "parent",
            "metadata": {"round_id": "r4", "raw_decision": raw_decision, "gate_downgraded": gate_downgraded, "coverage_complete": effective_coverage, "audit_blocked_artifact_ids": audit_blocked_ids},
        }
        await self.checkpoint(
            phase="gate",
            coverage_complete=effective_coverage,
            audit_blocked_artifact_ids=audit_blocked_ids,
            next_action="gate_close" if auto_close_gate else "parent_finish",
        )
        finish_res: dict[str, Any] | None = None
        if auto_close_gate:
            finish_res = await self.bridge.finish_room(finish_payload)
            self.log(f"open_discussion closed with decision={decision} (downgraded={gate_downgraded})")
        else:
            self.log(f"open_discussion paused before gate close (auto_close_gate=False, proposed={decision})")

        return {
            "ok": True,
            "mode": "open_discussion",
            "room_id": self.bridge.room_id,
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

    async def run_breadth_exploration(self, room_dir: Path) -> dict[str, Any]:
        raw_seeds = self.args.get("seeds")
        valid_seeds = [s for s in raw_seeds if isinstance(s, dict)] if isinstance(raw_seeds, list) else []
        if valid_seeds:
            seeds = enforce_planner_seeds(valid_seeds, len(valid_seeds))
            obvious_blacklist = _base.clean_str_list(self.args.get("obvious_blacklist"), unique=False)[:10]
        else:
            candidate_count = max(3, min(8, int(self.args.get("candidate_count", 6))))
            self.phase("step1-planner")
            planner_prompt = (
                f"Plan {candidate_count} orthogonal breadth_exploration ideation slots for goal:\n{self.goal}\n\nRequirements:\n"
                f"1. Emit `obvious_blacklist`: 10 obvious next-step extensions/tweaks to reject.\n"
                f"2. Emit {candidate_count} orthogonal `seeds` split across Track A (Subtractive Lineage) and Track B (Blind/Cross-Domain Leap).\n"
                "3. Cap `Bridge/Synthesis` slots at AT MOST 1; assign remaining slots to replace, decouple, subtractive_removal, diagnostic, or empirical_analysis.\n"
                "Return JSON matching the schema via `finish`."
            )
            planned = await self.invoke(planner_prompt, BREADTH_PLANNER_SCHEMA, "BreadthPlanner", self.model("planner", "reader"))
            seeds = enforce_planner_seeds([s for s in _as_list(planned.get("seeds")) if isinstance(s, dict)], candidate_count)
            obvious_blacklist = _base.clean_str_list(planned.get("obvious_blacklist"), unique=False)[:10]

        max_polish_cards = max(0, min(2, int(self.args.get("max_polish_cards", 1))))
        reviewer_count = max(2, int(self.args.get("reviewer_count", 2)))
        blacklist_block = "## 10 Obvious Follow-Ups Blacklist (Reject unless counter-intuitive minimalism)\n" + "\n".join(f"- {x}" for x in obvious_blacklist) if obvious_blacklist else ""

        self.phase("step2-ideate")
        ideated = await self.deliver_batch([
            self._spec(
                f"ideator-{idx}",
                "Ideator",
                "IdeaCard",
                f"Candidate Idea {idx}: {seed['direction'][:80]}",
                f"Develop ONE concise, math-free Stage-1 IdeaCard (<=500 words, 0 display equations, with Paired Hard-Case Challenge) for goal: {self.goal}. Assigned Track {seed['track']} | op_type={seed['op_type']} | direction: {seed['direction']}.",
                inputs=list(seed["input_paths"]),
                phase_name="ideate",
                round_id="r1",
                schema=DELIVERY_TEXT_SCHEMA,
                model=self.model(f"ideator_track_{seed['track'].lower()}", "ideator"),
                card_role=f"Ideator {idx} (Track {seed['track']})",
                extra_prompt="\n\n".join(p for p in ("## Already-Claimed Orthogonal Directions (Do NOT duplicate)\n" + "\n".join(f"- {o['direction']} ({o['op_type']})" for o in seeds if o["id"] != seed["id"]), blacklist_block) if p),
                seed=seed,
            )
            for idx, seed in enumerate(seeds, 1)
        ])

        candidates: list[dict[str, Any]] = []
        bloat_specs: list[dict[str, Any]] = []
        for idx, rec in enumerate(ideated):
            seed = rec["spec"]["seed"]
            candidates.append({"artifact_id": rec["artifact_id"], "file_path": rec["file_path"], "track": seed["track"], "op_type": seed["op_type"], "seed_id": seed["id"]})
            needs_trim, metrics = _needs_bloat_rewrite(rec["delivery"], Path(rec["file_path"]))
            if needs_trim:
                bloat_specs.append(
                    self._trim_spec(
                        rec,
                        metrics,
                        agent_id=f"ideator-{idx + 1}-trim",
                        role="Ideator",
                        title=f"Trimmed Stage-1 IdeaCard {idx + 1}",
                        phase_name="ideate_trim",
                        round_id="r1_trim",
                        model=self.model(f"ideator_track_{seed['track'].lower()}", "ideator"),
                        card_role=f"Ideator {idx + 1} Subtractive Trim",
                        cand_idx=idx,
                    )
                )

        bloat_rewrites_run = 0
        if bloat_specs:
            self.phase("step2-bloat-trim")
            trimmed = await self.deliver_batch(bloat_specs)
            await self.add_links([(r["artifact_id"], "evolves_from", r["spec"]["orig_artifact_id"]) for r in trimmed])
            for rec in trimmed:
                candidates[rec["spec"]["cand_idx"]]["artifact_id"], candidates[rec["spec"]["cand_idx"]]["file_path"] = rec["artifact_id"], rec["file_path"]
            bloat_rewrites_run = len(trimmed)

        await self.checkpoint(phase="ideate", round_index=1, next_action="blind_review")

        self.phase("step3-4-blind-review")
        anon_cards, map_path = anonymize_candidates(candidates, room_dir, str(self.bridge.room_id))
        order_x, by_anon = [c["anon_id"] for c in anon_cards], {c["anon_id"]: c for c in anon_cards}
        order_y = list(reversed(order_x))

        review_records = await self.deliver_batch([
            self._spec(
                f"breadth-reviewer-{r_idx + 1}",
                "Reviewer",
                "MetaReview",
                f"Blind Breadth Review ({(order_name := 'Order X' if r_idx % 2 == 0 else 'Order Y')})",
                f"Independently screen the anonymized IdeaCards in exact presentation order ({order_name}) for goal: {self.goal}. Apply Information Firewall, Layer-1 hard floor, and pairwise comparison across surviving pairs.",
                inputs=[by_anon[cid]["blind_file_path"] for cid in (order_x if r_idx % 2 == 0 else order_y)],
                phase_name="review",
                round_id="r1",
                schema=BREADTH_REVIEWER_SCHEMA,
                model=self.model("breadth_reviewer", "reviewer"),
                card_role=f"BreadthReviewer {r_idx + 1} ({order_name})",
                extra_prompt=(
                    f"## Presentation Order ({order_name})\n"
                    + "\n".join(f"{i}. {cid}: {by_anon[cid]['blind_file_path']}" for i, cid in enumerate(order_x if r_idx % 2 == 0 else order_y, 1))
                    + (f"\n\n{blacklist_block}" if blacklist_block else "")
                    + "\n\nCompare cards strictly by anonymized IDs (`Card-1`..`Card-N`) and emit every pairwise winner (`A`, `B`, or `tie`)."
                ),
                order_name=order_name,
            )
            for r_idx in range(reviewer_count)
        ])
        swap_summary = compute_swap_consistency(*(r["result"] for r in review_records), anon_cards=anon_cards)
        await self.checkpoint(phase="review", round_index=1, next_action="adjudicate")

        self.phase("step5-adjudicate-and-polish")
        adj_prompt = (
            f"Adjudicate the breadth_exploration pool for goal:\n{self.goal}\n\n{swap_summary['markdown']}\n\n## Anonymized Candidates\n"
            + "\n".join(f"- {c['anon_id']} -> artifact_id={c['artifact_id']} (file={c['file_path']})" for c in anon_cards)
            + "\n\n## Reviewer Summaries\n"
            + "\n".join(f"### {r['spec']['order_name']} ({r['file_path']})\n{json.dumps(r['result'], ensure_ascii=False)}" for r in review_records)
            + f"\n\nAssign every card into 3 strictly disjoint tiers (`tier1_card_ids`, `tier2_card_ids`, `tier3_card_ids`), "
            f"group all cards into mutually exclusive mechanism clusters, and list at most {max_polish_cards} Tier-1 `polish_targets` "
            "for ONE bounded subtractive PRUNE pass (zero net bloat). Return JSON via `finish`."
        )
        adjudication = await self.invoke(adj_prompt, ADJUDICATOR_SCHEMA, "BreadthAdjudicator", self.model("adjudicator", "reviewer"))
        tier1_ids, tier2_ids, tier3_ids = sanitize_disjoint_tiers(
            anon_cards, _as_list(adjudication.get("tier1_card_ids")), _as_list(adjudication.get("tier2_card_ids")), _as_list(adjudication.get("tier3_card_ids"))
        )

        lookup_id = _anon_id_lookup(anon_cards, target="artifact_id")
        path_by_aid = {c["artifact_id"]: c["file_path"] for c in anon_cards}
        polish_specs: list[dict[str, Any]] = []
        seen_polish: set[str] = set()
        for p_idx, item in enumerate(_as_list(adjudication.get("polish_targets")), 1):
            if len(polish_specs) >= max_polish_cards:
                break
            if not isinstance(item, dict):
                continue
            raw_cid = str(item.get("card_id") or "").strip()
            aid = lookup_id.get(raw_cid) or lookup_id.get(raw_cid.lower())
            if not aid or aid not in tier1_ids or aid in seen_polish:
                continue
            seen_polish.add(aid)
            polish_specs.append(
                self._spec(
                    f"polish-{p_idx}",
                    "Ideator",
                    "IdeaCard",
                    f"Polished Tier-1 IdeaCard ({aid})",
                    f"Perform ONE bounded subtractive PRUNE polish pass on {aid} for goal: {self.goal}. Target dimension: {item.get('target_dimension', 'clarity')}. Instruction: {item.get('prune_instruction', 'Apply Component Removal Test and PRUNE non-essential additions.')}. Zero net increase in modules, auxiliary losses, equations, or compute.",
                    inputs=[path_by_aid[aid], *[r["file_path"] for r in review_records]],
                    phase_name="polish",
                    round_id="r2",
                    schema=DELIVERY_TEXT_SCHEMA,
                    model=self.model("ideator_track_a", "ideator"),
                    card_role=f"Subtractive Polish {p_idx}",
                    auto_covered_sources=False,
                    orig_artifact_id=aid,
                )
            )

        polished_ids: list[str] = []
        if polish_specs:
            polished = await self.deliver_batch(polish_specs)
            await self.add_links([(r["artifact_id"], "evolves_from", r["spec"]["orig_artifact_id"]) for r in polished])
            for rec in polished:
                orig_id, new_id = rec["spec"]["orig_artifact_id"], rec["artifact_id"]
                tier1_ids = [new_id if x == orig_id else x for x in tier1_ids]
                path_by_aid[new_id] = rec["file_path"]
                polished_ids.append(new_id)

        await self.checkpoint(
            phase="adjudicated",
            round_index=2 if polished_ids else 1,
            selected_candidate_artifact_ids=tier1_ids,
            uncertain_candidate_artifact_ids=tier2_ids,
            eliminated_candidate_artifact_ids=tier3_ids,
            next_action="portfolio",
        )

        self.phase("step6-portfolio-and-finish")
        portfolio_rec = await self.deliver_one(
            "portfolio-writer",
            "PortfolioWriter",
            "IdeaPortfolio",
            "Final Breadth Exploration IdeaPortfolio",
            f"Assemble a slim, human-scannable IdeaPortfolio for goal: {self.goal}, linking every tiered IdeaCard by absolute file path.",
            inputs=[*[path_by_aid[a] for a in [*tier1_ids, *tier2_ids, *tier3_ids] if a in path_by_aid], *[r["file_path"] for r in review_records]],
            phase_name="portfolio",
            round_id="final",
            schema=DELIVERY_TEXT_SCHEMA,
            model=self.model("portfolio_writer", "reader"),
            extra_prompt=(
                f"## Final Disjoint Tiers\n"
                f"- Tier 1: {json.dumps([{'artifact_id': a, 'file_path': path_by_aid.get(a)} for a in tier1_ids])}\n"
                f"- Tier 2: {json.dumps([{'artifact_id': a, 'file_path': path_by_aid.get(a)} for a in tier2_ids])}\n"
                f"- Tier 3: {json.dumps([{'artifact_id': a, 'file_path': path_by_aid.get(a)} for a in tier3_ids])}\n\n"
                f"{swap_summary['markdown']}\n\n## Clusters\n{json.dumps(_as_list(adjudication.get('clusters')), ensure_ascii=False, indent=2)}"
            ),
        )

        common_finish = {"final_artifact_id": portfolio_rec["artifact_id"], "uncertain_candidate_artifact_ids": tier2_ids, "eliminated_candidate_artifact_ids": tier3_ids, "coverage_complete": True}
        finish_payload = (
            {**common_finish, "status": "completed", "selected_candidate_artifact_ids": tier1_ids, "termination_reason": "all_scopes_reviewed"}
            if tier1_ids
            else {**common_finish, "status": "stopped", "stop_reason": "no_tier1_candidates_survived_screening", "termination_reason": "audited_rejection"}
        )
        finish_res = await self.bridge.finish_room(finish_payload)
        self.log(f"breadth_exploration finished status={finish_payload['status']} tier1={len(tier1_ids)} tier2={len(tier2_ids)} tier3={len(tier3_ids)}")
        return {
            "ok": True,
            "mode": "breadth_exploration",
            "room_id": self.bridge.room_id,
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

    async def _deep_gap(self, artifacts: list[dict[str, Any]]) -> dict[str, Any]:
        self.phase("deep-gap")
        axis = str(self.args.get("challenge_axis") or "central methodological bottleneck").strip()
        gap_rec = await self.deliver_one(
            "gap-finder",
            "GapFinder",
            "GapAnalysis",
            f"GapAnalysis: {axis[:80]}",
            f"Produce an age-banded lineage tree and problem-level subtractive gaps (NO solutions yet) along axis '{axis}' for goal: {self.goal}.",
            inputs=_existing_paths(artifacts, types=_OPEN_SEED_TYPES | {"PriorArtEvidence"}),
            phase_name="gap",
            round_id="gap",
            schema=GAP_FINDER_SCHEMA,
            model=self.model("gap_finder", "reviewer"),
        )
        await self.checkpoint(phase="gap_ready", active_gap_artifact_id=gap_rec["artifact_id"], next_action="select_gap_and_run_stage1")
        return gap_rec

    async def _deep_stage1(
        self,
        *,
        stage: str,
        gap_artifact_id: str | None,
        gap_file_path: str | None,
        revision_count: int,
        audit_blocked_ids: list[str],
    ) -> dict[str, Any]:
        self.phase("deep-stage1-innovator")
        gap_inputs = [gap_file_path] if gap_file_path and Path(gap_file_path).is_file() else []
        card_rec = await self.deliver_one(
            "innovator-c1",
            "Innovator",
            "IdeaCard",
            "Stage-1 IdeaCard (C1)",
            f"Develop ONE concise, math-free Stage-1 IdeaCard (<=500 words, 0 display equations, single core mechanism, Naive-Baseline 3-Branch Audit) for selected gap `{gap_artifact_id or 'primary'}` and goal: {self.goal}.",
            inputs=gap_inputs,
            phase_name="stage1_ideate",
            round_id="C1",
            schema=DELIVERY_TEXT_SCHEMA,
            model=self.model("innovator", "ideator"),
        )
        active_card_id, active_card_path, active_label = card_rec["artifact_id"], card_rec["file_path"], "C1"

        needs_trim, metrics = _needs_bloat_rewrite(card_rec["delivery"], Path(active_card_path))
        if needs_trim:
            trim_rec = (
                await self.deliver_batch([
                    self._trim_spec(
                        card_rec,
                        metrics,
                        agent_id="innovator-c1-trim",
                        role="Innovator",
                        title="Stage-1 IdeaCard (C1 trimmed)",
                        phase_name="stage1_trim",
                        round_id="C1_trim",
                        model=self.model("innovator", "ideator"),
                        extra_inputs=gap_inputs,
                    )
                ])
            )[0]
            await self.add_links([(trim_rec["artifact_id"], "evolves_from", active_card_id)])
            active_card_id, active_card_path = trim_rec["artifact_id"], trim_rec["file_path"]

        self.phase("deep-stage1-review")
        rev_rec = await self.deliver_one(
            "reviewer-c1",
            "Reviewer",
            "MetaReview",
            "Stage-1 Independent Review (C1)",
            f"Review Stage-1 IdeaCard ({active_card_id}) against GapAnalysis for goal: {self.goal}. Check dual-channel single-primitive scoop, Parsimony (0-3), Naive-Baseline depth, and impossibility/regime/parameter triage.",
            inputs=[active_card_path, *gap_inputs],
            phase_name="stage1_review",
            round_id="C1",
            schema=DEEP_REVIEWER_SCHEMA,
            model=self.model("reviewer"),
        )
        review_files = [rev_rec["file_path"]]
        rev_res = rev_rec["result"]
        raw_c1 = str(rev_res.get("recommendation") or "revise")
        decision = raw_c1 if raw_c1 in {"survive", "revise", "reject"} else "revise"
        approved_feedback: list[str] = []
        audited = False
        structural_req = str(rev_res.get("structural_requirement") or "").strip()

        async def _audit_review(target_rev: dict[str, Any], round_id: str, phase_prefix: str, rec_label: str) -> dict[str, Any]:
            nonlocal audit_blocked_ids
            audit_out = await self.validation_audit_pair(
                target_artifact_ids=[target_rev["artifact_id"], active_card_id],
                input_paths=[active_card_path, *gap_inputs, *review_files],
                round_id=round_id,
                phase_prefix=phase_prefix,
                context_summary=f"{round_id} Reviewer recommendation={rec_label}; objection={target_rev['result'].get('strongest_objection', '')}",
            )
            review_files.extend([audit_out["validator"]["file_path"], audit_out["auditor"]["file_path"]])
            audit_blocked_ids = list(dict.fromkeys([*audit_blocked_ids, *audit_out["audit_blocked_ids"]]))
            if audit_out["unresolved_needs"]:
                await self.bridge.update({"needs": _need_items(audit_out["unresolved_needs"], f"Unresolved dependency routed from {round_id} stage1 audit")})
            return audit_out

        if decision == "reject" or bool(rev_res.get("has_blocking_objection")):
            self.phase("deep-stage1-audit")
            audited = True
            audit_out = await _audit_review(rev_rec, "C1", "stage1", decision)
            approved_feedback = list(audit_out["approved_feedback"])
            if audit_out["audit_blocked_ids"]:
                decision = "audit_blocked"
            elif audit_out["route_rejection_upheld"]:
                decision = "reject"
            elif decision == "reject":
                decision = "revise" if approved_feedback else "survive"
            elif decision == "survive" and approved_feedback:
                decision = "revise"

        if decision == "revise":
            self.phase("deep-stage1-polish")
            if approved_feedback:
                polish_guidance = "Approved verbatim feedback:\n" + "\n".join(f"- {x}" for x in approved_feedback)
            elif audited:
                polish_guidance = (
                    f"Weakest dimension: {rev_res.get('weakest_dimension') or 'clarity'}. "
                    "No blocking objections passed audit; confine polish strictly to non-blocking clarity/parsimony improvements without acting on withheld objections."
                )
            else:
                polish_guidance = f"Weakest dimension: {rev_res.get('weakest_dimension', 'clarity')}; objection: {rev_res.get('strongest_objection', '')}"
            c2_inputs = [active_card_path, *gap_inputs] if audited else [active_card_path, *gap_inputs, *review_files]
            c2_rec = await self.deliver_one(
                "innovator-c2",
                "Innovator",
                "IdeaCard",
                "Stage-1 IdeaCard (C2 polished)",
                f"Execute AT MOST 1 bounded subtractive / equivalent-swap polish pass on {active_card_id} preserving the core mechanism with zero net bloat (apply Component Removal Test and PRUNE).",
                inputs=c2_inputs,
                phase_name="stage1_polish",
                round_id="C2",
                schema=DELIVERY_TEXT_SCHEMA,
                model=self.model("innovator", "ideator"),
                extra_prompt=polish_guidance,
                auto_covered_sources=False,
            )
            await self.add_links([(c2_rec["artifact_id"], "evolves_from", active_card_id)])
            active_card_id, active_card_path, active_label = c2_rec["artifact_id"], c2_rec["file_path"], "C2"
            revision_count += 1

            c2_rev = await self.deliver_one(
                "reviewer-c2",
                "Reviewer",
                "MetaReview",
                "Stage-1 Re-review (C2)",
                f"Verify C2 ({active_card_id}) resolved the targeted diagnosis with zero net bloat.",
                inputs=[active_card_path, *gap_inputs, *review_files],
                phase_name="stage1_rereview",
                round_id="C2",
                schema=DEEP_REVIEWER_SCHEMA,
                model=self.model("reviewer"),
            )
            review_files.append(c2_rev["file_path"])
            c2_res = c2_rev["result"]
            c2_label = str(c2_res.get("recommendation") or "revise")
            c2_blocking = bool(c2_res.get("has_blocking_objection"))
            structural_req = str(c2_res.get("structural_requirement") or structural_req).strip()
            if c2_label == "reject" or c2_blocking:
                self.phase("deep-stage1-c2-audit")
                c2_audit = await _audit_review(c2_rev, "C2", "stage1_c2", c2_label)
                if c2_audit["audit_blocked_ids"]:
                    decision = "audit_blocked"
                elif c2_audit["route_rejection_upheld"]:
                    decision = "reject"
                elif c2_label == "survive" and not c2_audit["approved_feedback"]:
                    decision = "survive"
                else:
                    decision = "inconclusive"
            elif c2_label == "survive":
                decision = "survive"
            else:
                decision = "inconclusive"

        base_ckpt = {
            "active_gap_artifact_id": gap_artifact_id,
            "active_candidate_artifact_id": active_card_id,
            "candidate_label": active_label,
            "revision_count": revision_count,
            "audit_blocked_artifact_ids": audit_blocked_ids,
        }
        if decision != "survive":
            halt_spec = {
                "reject": ("stage1_rejected", "audited_rejection", True, f"stage1_audited_rejection: {structural_req or 'core mechanism rejected'}", "regenerate_or_stop"),
                "audit_blocked": ("stage1_halted", "execution_incomplete", False, f"stage1_audit_blocked: {structural_req or 'feedback audit blocked'}", "resolve_audit_or_stop"),
            }.get(
                decision,
                ("stage1_halted", "review_inconclusive", False, f"stage1_review_inconclusive: {structural_req or 'C2 did not pass Stage-1 review'}", "regenerate_or_stop"),
            )
            halt_phase, term_reason, cov_ok, stop_reason, next_act = halt_spec
            await self.checkpoint(phase=halt_phase, coverage_complete=cov_ok, termination_reason=term_reason, next_action=next_act, **base_ckpt)
            finish_ckpt = {k: v for k, v in base_ckpt.items() if v is not None}
            finish_res = (
                await self.bridge.finish_room({"status": "stopped", "stop_reason": stop_reason, "coverage_complete": cov_ok, "termination_reason": term_reason, **finish_ckpt})
                if stage == "full"
                else None
            )
            return {
                "halted": True,
                "response": {
                    "ok": True,
                    "mode": "deep_exploration",
                    "stage": stage,
                    "room_id": self.bridge.room_id,
                    "status": "stopped" if finish_res else "open",
                    "completed": False,
                    "stage1_decision": decision,
                    "termination_reason": term_reason,
                    "coverage_complete": cov_ok,
                    "audit_blocked_artifact_ids": audit_blocked_ids,
                    "structural_requirement": structural_req,
                    "candidate_artifact_id": active_card_id,
                    "handoff_path": finish_res.get("handoff_path") if finish_res else None,
                },
            }

        await self.checkpoint(phase="stage1_locked", next_action="confirm_and_run_stage2", **base_ckpt)
        return {"halted": False, "locked_card_id": active_card_id, "locked_card_path": active_card_path, "review_files": review_files, "revision_count": revision_count, "audit_blocked_ids": audit_blocked_ids}

    async def _deep_stage2(
        self,
        *,
        stage: str,
        gap_artifact_id: str | None,
        gap_file_path: str | None,
        locked_card_id: str,
        locked_card_path: str,
        review_files: list[str],
        audit_blocked_ids: list[str],
    ) -> dict[str, Any]:
        self.phase("deep-stage2-proposal")
        stage2_inputs = list(dict.fromkeys([p for p in [gap_file_path, locked_card_path, *review_files] if p and Path(p).is_file()]))
        prop_rec = await self.deliver_one(
            "proposal-writer-1",
            "ProposalWriter",
            "ResearchProposal",
            "Stage-2 Fixed-Mechanism ResearchProposal (P1)",
            f"Write a fixed-mechanism ResearchProposal from locked IdeaCard ({locked_card_id}) for goal: {self.goal}. Keep core mechanism and resource ceiling frozen; include explicit `Additions Relative to Original IdeaCard`.",
            inputs=stage2_inputs,
            phase_name="stage2_proposal",
            round_id="P1",
            schema=DELIVERY_TEXT_SCHEMA,
            model=self.model("proposal_writer", "auditor"),
        )
        active_prop_id, active_prop_path = prop_rec["artifact_id"], prop_rec["file_path"]

        self.phase("deep-stage2-audit")
        audit_rec = await self.deliver_one(
            "proposal-auditor-1",
            "ProposalAuditor",
            "ProposalAudit",
            "Stage-2 Proposal Audit (P1)",
            f"Audit complete ResearchProposal ({active_prop_id}) against locked IdeaCard ({locked_card_id}) and goal: {self.goal} across all 4 pillars (fixed-mechanism fidelity, PRUNE bloat check, assumptions, evaluation).",
            inputs=[active_prop_path, *stage2_inputs],
            phase_name="stage2_audit",
            round_id="P1",
            schema=PROPOSAL_AUDITOR_SCHEMA,
            model=self.model("proposal_auditor", "auditor"),
        )
        async def _record_proposal_audit(rec: dict[str, Any], round_label: str) -> bool:
            nonlocal audit_blocked_ids
            res = rec["result"]
            blocked = res.get("audit_blocked") is True
            if blocked:
                audit_blocked_ids = list(dict.fromkeys([*audit_blocked_ids, rec["artifact_id"]]))
            if unresolved := _base.clean_str_list(res.get("unresolved_needs")):
                await self.bridge.update({"needs": _need_items(unresolved, f"Unresolved dependency routed from {round_label} proposal audit")})
            return blocked

        await self.add_links([(audit_rec["artifact_id"], "audits", active_prop_id)])
        p1_blocked = await _record_proposal_audit(audit_rec, "P1")
        audit_res = audit_rec["result"]
        action = str(audit_res.get("recommended_action") or "incomplete")
        proposal_revisions = 0

        if action == "revise_proposal" and not p1_blocked and not audit_blocked_ids:
            self.phase("deep-stage2-revise")
            revise_guidance = "## Approved Diagnoses & PRUNE Removals (Bounded 1-Pass Revision)\n" + "\n".join([
                *(f"- Diagnosis: {d}" for d in _as_list(audit_res.get("approved_diagnoses"))),
                *(f"- PRUNE: {p}" for p in _as_list(audit_res.get("prune_items"))),
            ])
            p2_rec = await self.deliver_one(
                "proposal-writer-2",
                "ProposalWriter",
                "ResearchProposal",
                "Stage-2 Fixed-Mechanism ResearchProposal (P2 revised)",
                f"Revise ResearchProposal ({active_prop_id}) addressing ONLY approved diagnoses and PRUNE removals while keeping the locked core mechanism frozen.",
                inputs=[active_prop_path, audit_rec["file_path"], *stage2_inputs],
                phase_name="stage2_proposal_revise",
                round_id="P2",
                schema=DELIVERY_TEXT_SCHEMA,
                model=self.model("proposal_writer", "auditor"),
                extra_prompt=revise_guidance,
            )
            await self.add_links([(p2_rec["artifact_id"], "evolves_from", active_prop_id)])
            active_prop_id, active_prop_path, proposal_revisions = p2_rec["artifact_id"], p2_rec["file_path"], 1

            audit_rec = await self.deliver_one(
                "proposal-auditor-2",
                "ProposalAuditor",
                "ProposalAudit",
                "Stage-2 Proposal Audit (P2)",
                f"Re-audit revised ResearchProposal ({active_prop_id}) for fixed-mechanism fidelity and PRUNE completion.",
                inputs=[active_prop_path, *stage2_inputs],
                phase_name="stage2_audit_2",
                round_id="P2",
                schema=PROPOSAL_AUDITOR_SCHEMA,
                model=self.model("proposal_auditor", "auditor"),
            )
            await self.add_links([(audit_rec["artifact_id"], "audits", active_prop_id)])
            await _record_proposal_audit(audit_rec, "P2")
            audit_res = audit_rec["result"]
            action = str(audit_res.get("recommended_action") or "incomplete")

        cov_complete = audit_res.get("coverage_complete") is True

        base_finish = {
            "final_artifact_id": active_prop_id,
            "active_candidate_artifact_id": locked_card_id,
            "audit_blocked_artifact_ids": audit_blocked_ids,
            **({"active_gap_artifact_id": gap_artifact_id} if gap_artifact_id else {}),
        }
        if action in {"return_to_innovator", "return_to_gap_finder"} and not audit_blocked_ids:
            finish_payload = {**base_finish, "status": "stopped", "stop_reason": f"proposal_auditor_{action}", "coverage_complete": cov_complete, "termination_reason": "audited_rejection" if action == "return_to_innovator" else "review_inconclusive"}
        elif action == "ready_for_human" and cov_complete and not audit_blocked_ids:
            finish_payload = {**base_finish, "status": "completed", "coverage_complete": True, "termination_reason": "all_scopes_reviewed"}
        else:
            stop_reason = (
                "proposal_audit_blocked"
                if audit_blocked_ids
                else ("proposal_audit_coverage_incomplete" if action == "ready_for_human" and not cov_complete else f"proposal_audit_{action}")
            )
            finish_payload = {
                **base_finish,
                "status": "stopped",
                "stop_reason": stop_reason,
                "coverage_complete": False,
                "termination_reason": "execution_incomplete" if (audit_blocked_ids or not cov_complete or action == "incomplete") else "review_inconclusive",
            }

        finish_res = await self.bridge.finish_room(finish_payload)
        self.log(f"deep_exploration stage={stage} finished status={finish_payload['status']} action={action}")
        return {
            "ok": True,
            "mode": "deep_exploration",
            "stage": stage,
            "room_id": self.bridge.room_id,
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

    async def run_deep_exploration(self, init_status: dict[str, Any]) -> dict[str, Any]:
        stage = str(self.args.get("stage") or "gap").strip().lower()
        if stage not in {"gap", "stage1", "stage2", "full"}:
            raise ValueError(f"Unsupported deep_exploration stage={stage!r}; expected gap, stage1, stage2, or full")

        checkpoint = dict(init_status.get("checkpoint") or {})
        artifacts = list(init_status.get("artifacts") or [])
        explicit_gap_id = self.args.get("selected_gap_artifact_id")
        if explicit_gap_id is not None:
            gap_id_str = str(explicit_gap_id).strip()
            if not gap_id_str:
                raise ValueError("selected_gap_artifact_id must be nonempty")
            gap_row = _find_artifact(artifacts, artifact_id=gap_id_str, artifact_type="GapAnalysis", strict_id=True)
            gap_artifact_id: str | None = str(gap_row["artifact_id"]) if gap_row else None
        else:
            ckpt_gap_id = checkpoint.get("active_gap_artifact_id")
            gap_row = _find_artifact(artifacts, artifact_id=str(ckpt_gap_id) if ckpt_gap_id else None, artifact_type="GapAnalysis" if stage != "gap" else None)
            if gap_row is None and ckpt_gap_id and stage != "gap":
                gap_row = _find_artifact(artifacts, artifact_type="GapAnalysis")
            gap_artifact_id = str(gap_row["artifact_id"]) if gap_row else None
        gap_file_path = str(gap_row["file_path"]) if gap_row and gap_row.get("file_path") else None

        explicit_card_id = self.args.get("locked_ideacard_artifact_id")
        explicit_card_path = self.args.get("locked_ideacard_path")
        locked_card_id: str | None = None
        locked_card_path: str | None = None
        if explicit_card_id is not None:
            card_id_str = str(explicit_card_id).strip()
            if not card_id_str:
                raise ValueError("locked_ideacard_artifact_id must be nonempty")
            if stage == "stage2":
                card_row = _find_artifact(artifacts, artifact_id=card_id_str, artifact_type="IdeaCard", strict_id=True)
                locked_card_id = str(card_row["artifact_id"]) if card_row else None
                locked_card_path = str(card_row.get("file_path") or "") or None if card_row else None
                if not locked_card_path or not Path(locked_card_path).is_file():
                    raise RuntimeError(f"IdeaCard {locked_card_id} has no readable file_path")

        next_base = {"kvasir_root": str(self.bridge.kvasir_root), "project": str(self.bridge.project), "room_id": self.bridge.room_id, "mode": "deep_exploration"}
        if str(self.args.get("state_dir") or "").strip():
            next_base["state_dir"] = str(self.bridge.state_dir)

        if stage in {"gap", "full"}:
            gap_rec = await self._deep_gap(artifacts)
            gap_artifact_id, gap_file_path = gap_rec["artifact_id"], gap_rec["file_path"]
            if stage == "gap":
                self.log(f"deep_exploration stage=gap completed ({gap_artifact_id}); awaiting gap selection")
                return {
                    "ok": True,
                    "mode": "deep_exploration",
                    "stage": "gap",
                    "room_id": self.bridge.room_id,
                    "completed": False,
                    "gap_artifact_id": gap_artifact_id,
                    "gap_file_path": gap_file_path,
                    "gaps": list(_as_list(gap_rec["result"].get("gaps"))),
                    "recommended_gap_id": gap_rec["result"].get("recommended_gap_id"),
                    "next_stage_args": {**next_base, "stage": "stage1", "selected_gap_artifact_id": gap_artifact_id},
                }

        review_files: list[str] = []
        inherit_stage2_audit_block = stage == "stage2" and (
            (explicit_card_id is None and explicit_card_path is None)
            or (explicit_card_id is not None and str(explicit_card_id).strip() == checkpoint.get("active_candidate_artifact_id"))
        )
        audit_blocked_ids: list[str] = list(checkpoint.get("audit_blocked_artifact_ids") or []) if inherit_stage2_audit_block else []
        revision_count = int(checkpoint.get("revision_count") or 0)

        if stage in {"stage1", "full"}:
            s1 = await self._deep_stage1(stage=stage, gap_artifact_id=gap_artifact_id, gap_file_path=gap_file_path, revision_count=revision_count, audit_blocked_ids=audit_blocked_ids)
            if s1["halted"]:
                return s1["response"]
            locked_card_id, locked_card_path, review_files, revision_count, audit_blocked_ids = s1["locked_card_id"], s1["locked_card_path"], s1["review_files"], s1["revision_count"], s1["audit_blocked_ids"]
            if stage == "stage1":
                self.log(f"deep_exploration stage=stage1 locked IdeaCard {locked_card_id}; awaiting stage2 handoff")
                return {
                    "ok": True,
                    "mode": "deep_exploration",
                    "stage": "stage1",
                    "room_id": self.bridge.room_id,
                    "completed": False,
                    "gap_artifact_id": gap_artifact_id,
                    "locked_ideacard_artifact_id": locked_card_id,
                    "locked_ideacard_file_path": locked_card_path,
                    "revision_count": revision_count,
                    "audit_blocked_artifact_ids": audit_blocked_ids,
                    "next_stage_args": {**next_base, "stage": "stage2", "selected_gap_artifact_id": gap_artifact_id, "locked_ideacard_artifact_id": locked_card_id},
                }

        if not locked_card_path:
            if explicit_card_path is not None:
                if not isinstance(explicit_card_path, str) or not explicit_card_path.strip():
                    raise ValueError("locked_ideacard_path must be a nonempty path")
                ext_path = Path(explicit_card_path)
                locked_card_id, locked_card_path = await self.register_external_card(ext_path, title=f"Locked IdeaCard ({ext_path.name})", phase_name="stage1_locked", round_id="C_locked")
            else:
                ckpt_phase = str(checkpoint.get("phase") or "")
                if ckpt_phase in {"stage1_rejected", "stage1_halted"}:
                    raise RuntimeError(
                        f"Cannot resume stage2 from checkpoint phase {ckpt_phase!r}; supply explicit locked_ideacard_artifact_id or locked_ideacard_path"
                    )
                ckpt_card_id = checkpoint.get("active_candidate_artifact_id")
                card_row = _find_artifact(artifacts, artifact_id=str(ckpt_card_id) if ckpt_card_id else None, artifact_type="IdeaCard")
                if card_row is None and ckpt_card_id:
                    card_row = _find_artifact(artifacts, artifact_type="IdeaCard")
                if card_row:
                    locked_card_id, locked_card_path = str(card_row["artifact_id"]), str(card_row.get("file_path") or "") or None
        if not locked_card_id or not locked_card_path:
            raise RuntimeError("deep_exploration stage2 requires locked_ideacard_artifact_id (or locked_ideacard_path)")
        if not Path(locked_card_path).is_file():
            raise RuntimeError(f"IdeaCard {locked_card_id} has no readable file_path")

        return await self._deep_stage2(
            stage=stage,
            gap_artifact_id=gap_artifact_id,
            gap_file_path=gap_file_path,
            locked_card_id=locked_card_id,
            locked_card_path=locked_card_path,
            review_files=review_files or _existing_paths(artifacts, types={"MetaReview", "ObjectionValidation", "FeedbackAudit"}),
            audit_blocked_ids=audit_blocked_ids,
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
    kvasir_root = Path(args["kvasir_root"]).expanduser().resolve()
    project = Path(args["project"]).expanduser().resolve()
    room_id = _validate_room_id(str(args.get("room_id") or "").strip())
    raw_state_dir = str(args.get("state_dir") or "").strip() or os.environ.get("DELPHI_HOME", "").strip()
    state_dir = Path(raw_state_dir or (project / ".kvasir" / "delphi")).expanduser().resolve()
    python_bin = await _base.resolve_python_bin(args)

    with tempfile.TemporaryDirectory(prefix=f"ideaspark_wf_{room_id[:16]}_") as tmp_root:
        bridge = IdeaSparkBridge(kvasir_root=kvasir_root, project=project, state_dir=state_dir, tmp_dir=Path(tmp_root), python_bin=python_bin, room_id=room_id)
        init_status = bridge.require_ok(await bridge.status(limit=50), "status")
        if (index_path := init_status.get("artifact_index_path")) and Path(str(index_path)).is_file():
            try:
                if isinstance(all_arts := json.loads(Path(str(index_path)).read_text(encoding="utf-8")), list):
                    init_status = {**init_status, "artifacts": all_arts}
            except (OSError, ValueError):
                pass
        if init_status.get("is_terminal"):
            return {"ok": True, "room_id": room_id, "mode": init_status.get("mode"), "status": init_status.get("status"), "already_terminal": True, "conversation_id": conversation_id, "step_index": step_index}

        requested_mode = str(args.get("mode") or "").strip()
        room_mode = str(init_status.get("mode") or "").strip()
        if requested_mode and room_mode and requested_mode != room_mode:
            raise ValueError(f"Mode mismatch for room {room_id}: requested {requested_mode!r}, room has {room_mode!r}")
        mode = requested_mode or room_mode or "open_discussion"
        room_meta = _read_room_meta(init_status.get("database_path"), room_id)
        goal = str(args.get("goal") or room_meta.get("topic") or room_meta.get("title") or "(goal unavailable)")
        runner = _IdeaSparkRunner(
            bridge=bridge, args=args, goal=goal, agent_fn=agent, parallel_fn=parallel, phase_fn=phase or (lambda _n: None), log_fn=log or (lambda *_a: None)
        )
        if mode == "open_discussion":
            outcome = await runner.run_open_discussion(init_status)
        elif mode == "breadth_exploration":
            outcome = await runner.run_breadth_exploration(state_dir / "idea-spark" / "rooms" / room_id)
        elif mode == "deep_exploration":
            outcome = await runner.run_deep_exploration(init_status)
        else:
            raise ValueError(f"Unsupported Idea-Spark mode: {mode!r}")

        return {**outcome, "conversation_id": conversation_id, "step_index": step_index}
