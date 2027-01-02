"""Bounded research cycle state store compatible with Kvasir v1 cycle files."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Iterator
from uuid import uuid4

from jsonschema import Draft202012Validator

from kvasir_agent.services.apparatus import compute_apparatus_digest, summarize_apparatus_drift
from kvasir_agent.services.clean_overlay import (
    EXCLUDED_NAMES,
    overlay_keep_files,
    stage_base_snapshot,
    validate_relative_keep_path,
)
from kvasir_agent.services.evidence import TERMINAL as TERMINAL_RUN_STATUSES, EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError
from kvasir_agent.services.promotion import deduplicate_observations, evaluate_promotion, pooled_within_sd
from kvasir_agent.services.redaction import redact_text
from kvasir_agent.services.research_records import negative_result_summary

_BIN_DIR = Path(__file__).resolve().parent
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

from kvasir_hook import resolve_source_root  # noqa: E402

CYCLE_ID_RE = re.compile(r"^c_[a-f0-9]{16}$")
SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^-]{1,64}$")
CLEAN_RESET_EXTRA_EXCLUDES: set[str] = {"node_modules", ".venv", "__pycache__"}
VALID_STATUSES = {"active", "paused", "stopped", "completed", "limited", "interrupted"}
TERMINAL_CYCLE_STATUSES = {"stopped", "completed", "limited"}
VALID_PHASES = {"preparing", "deciding", "executing", "ready"}
VALID_INTENTS = [
    "explore_new", "refine_incumbent", "discriminate", "verify_robustness",
    "challenge_probe", "surgical_repair", "explain_fixed",
]
VALID_OUTCOMES = ["completed", "established", "exploratory", "inconclusive", "refuted", "stalled", "failed", "partial"]
VALID_DECISIONS = ["continue", "supplement", "pivot", "stop_inconclusive", "stop_refuted"]
VALID_SCOPE_STATUSES = ["original", "narrowed_diagnostic", "secondary_only"]
VALID_PIVOT_POLICIES = ["allow_alternatives", "fixed_method", "replication"]
DEFAULT_MAX_PIVOTS = 1
DEFAULT_MAX_SUPPLEMENTS_PER_DIRECTION = 1
MAX_RECALLED_NEGATIVE_RESULTS = 10
_CLEAN_RESET_HINT = (
    "with an optional pure-numeric stretch_target, zero algorithmic prose, so the next Executor runs "
    "in a clean incumbent workspace stripped of prior sweep scripts and narrative handovers"
)
_PATH_PROP = {"type": "string", "minLength": 1, "maxLength": 1024}
_RUN_ID_PROP = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,80}$"}
_RECORD_PROPS = {
    "summary": {"type": "string", "minLength": 1, "maxLength": 500},
    "metric": {"type": "string", "minLength": 1, "maxLength": 200},
    "run_id": _RUN_ID_PROP,
    "candidate_path": _PATH_PROP,
    "git_ref": {"type": "string", "minLength": 1, "maxLength": 64, "pattern": "^[A-Za-z0-9._/~^][A-Za-z0-9._/~^-]{0,63}$"},
}

CYCLE_TOOL_DEFINITION: dict[str, Any] = {
    "name": "ka_research_cycle",
    "description": (
        "Manage bounded Kvasir research cycle state under <project>/Kvasir-agent/research/cycles/c_ID/. "
        "Actions: start(goal), status, prepare_round, begin_execution, stage_clean_reset, record_round, "
        "set_workflow_managed, pause, resume, stop, finish(summary). Requires initialized research state."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "project": {**_PATH_PROP, "description": "Absolute research project directory."},
            "action": {
                "type": "string",
                "enum": [
                    "start",
                    "status",
                    "prepare_round",
                    "begin_execution",
                    "stage_clean_reset",
                    "record_round",
                    "set_workflow_managed",
                    "pause",
                    "resume",
                    "stop",
                    "finish",
                ],
            },
            "cycle_id": {"type": "string", "pattern": "^c_[a-f0-9]{16}$", "description": "Required except start/list status."},
            "goal": {"type": "string", "minLength": 1, "maxLength": 50000},
            "rounds": {"type": "integer", "minimum": 1, "maximum": 100, "default": 4},
            "minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "default": 60},
            "launches": {"type": "integer", "minimum": 1, "maximum": 200, "default": 8},
            "summary": {"type": "string", "minLength": 1, "maxLength": 100000},
            "reason": {"type": "string", "minLength": 1, "maxLength": 4000},
            "request_keys": {"type": "array", "maxItems": 100, "items": {"type": "string", "minLength": 1, "maxLength": 120}},
            "run_ids": {"type": "array", "maxItems": 100, "items": _RUN_ID_PROP},
            "artifact_path": _PATH_PROP,
            "assessment_path": _PATH_PROP,
            "work_order_path": _PATH_PROP,
            "direction": {"type": "string", "minLength": 1, "maxLength": 80},
            "intent": {"type": "string", "enum": VALID_INTENTS},
            "outcome": {"type": "string", "enum": VALID_OUTCOMES},
            "prev_outcome": {"type": "string", "enum": VALID_OUTCOMES},
            "decision": {"type": "string", "enum": VALID_DECISIONS},
            "scope_status": {"type": "string", "enum": VALID_SCOPE_STATUSES},
            "metric": {"type": "string", "minLength": 1, "maxLength": 200},
            "contract": {
                "type": "object",
                "properties": {
                    "primary_prediction": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "strongest_comparator": {"type": "string", "minLength": 1, "maxLength": 1000},
                    "success_criterion": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "falsification_criterion": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "pivot_policy": {"type": "string", "enum": VALID_PIVOT_POLICIES},
                    "max_pivots": {"type": "integer", "minimum": 0, "maximum": 20},
                    "max_supplements_per_direction": {"type": "integer", "minimum": 0, "maximum": 10},
                    "backup_directions": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1, "maxLength": 200}},
                },
                "additionalProperties": False,
                "description": "Opt-in frozen contract (start only; user-requested only).",
            },
            "incumbent": {
                "type": "object",
                "properties": {
                    **_RECORD_PROPS,
                    "confirmation_run_ids": {"type": "array", "maxItems": 20, "items": _RUN_ID_PROP, "uniqueItems": True},
                },
                "required": ["summary"],
                "additionalProperties": False,
            },
            "screening_lead": {
                "type": "object",
                "properties": _RECORD_PROPS,
                "required": ["summary"],
                "additionalProperties": False,
            },
            "diagnostic_lead": {
                "type": "object",
                "properties": {**_RECORD_PROPS, "scope": {"type": "string", "minLength": 1, "maxLength": 300}},
                "required": ["summary"],
                "additionalProperties": False,
            },
            "clean_reset": {"type": "boolean"},
            "stretch_target": {"type": "string", "minLength": 1, "maxLength": 160},
            "workflow_managed": {"type": "boolean"},
        },
        "required": ["project", "action"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
}
_VALIDATOR = Draft202012Validator(CYCLE_TOOL_DEFINITION["inputSchema"])


def _now_ms() -> int:
    return int(time.time() * 1000)


def _workflow_launch_fields(state: dict[str, Any]) -> dict[str, Any]:
    source_root = resolve_source_root(_BIN_DIR) or (_BIN_DIR.parents[2] if len(_BIN_DIR.parents) >= 3 else _BIN_DIR)
    return {
        "workflow_script_path": str(source_root / "antigravity" / "plugin" / "bin" / "cycle_workflow.wf"),
        "workflow_args": {
            "kvasir_root": str(source_root),
            "project": state["project"],
            "cycle_id": state["id"],
        },
    }


def _verify_claim_map(project: str, claim_map_path: Path) -> dict[str, Any]:
    try:
        service = EvidenceService(project)
        if not service.state.manifest.is_file():
            return {"checked": False, "ok": False, "issues": [], "reason": "kvasir_not_initialized"}
        rel_claim_map = claim_map_path.resolve().relative_to(service.state.project).as_posix()
        return service.verify_claim_map_file(rel_claim_map)
    except (EvidenceError, OSError, ValueError, RuntimeError) as exc:
        return {"checked": False, "ok": False, "issues": [redact_text(str(exc))[:200]]}


def _is_exhausted(state: dict[str, Any]) -> bool:
    return int(state["round"]) >= int(state["maxRounds"]) or _now_ms() >= int(state["deadline"])


def _safe_path(root: Path, relative: str) -> Path:
    try:
        root_resolved = root.resolve()
    except (OSError, RuntimeError) as exc:
        raise EvidenceError("invalid_path", "Invalid research cycle path.") from exc
    if not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative:
        raise EvidenceError("invalid_path", "Invalid research cycle path.")
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        raise EvidenceError("invalid_path", "Invalid research cycle path.")
    cursor = root_resolved / rel
    if cursor == root_resolved:
        raise EvidenceError("invalid_path", "Research cycle path escapes root.")
    while cursor != root_resolved:
        try:
            is_link = cursor.is_symlink()
        except OSError as exc:
            raise EvidenceError("invalid_path", "Invalid research cycle path.") from exc
        if is_link:
            raise EvidenceError("invalid_path", "Research cycle paths cannot be symlinks.")
        parent = cursor.parent
        if parent == cursor:
            raise EvidenceError("invalid_path", "Research cycle path escapes root.")
        cursor = parent
    try:
        target = (root_resolved / rel).resolve()
    except (OSError, RuntimeError) as exc:
        raise EvidenceError("invalid_path", "Invalid research cycle path.") from exc
    if target == root_resolved or not target.is_relative_to(root_resolved):
        raise EvidenceError("invalid_path", "Research cycle path escapes root.")
    return target


def _normalize_cycle_rel(directory: Path, value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise EvidenceError("invalid_path", "Invalid research cycle path.")
    try:
        root_resolved = directory.resolve()
    except (OSError, RuntimeError) as exc:
        raise EvidenceError("invalid_path", "Invalid research cycle path.") from exc
    raw = Path(value)
    if ".." in raw.parts:
        raise EvidenceError("invalid_path", "Invalid research cycle path.")
    if raw.is_absolute():
        rel: Path | None = None
        for base in (root_resolved, directory):
            try:
                rel = raw.relative_to(base)
                break
            except ValueError:
                continue
        if rel is None:
            for parent in raw.parents:
                try:
                    if parent.resolve() == root_resolved:
                        rel = raw.relative_to(parent)
                        break
                except (OSError, RuntimeError):
                    continue
        if rel is None:
            raise EvidenceError("invalid_path", "Research cycle path escapes root.")
        rel_str = rel.as_posix()
        if not rel_str or rel_str == ".":
            raise EvidenceError("invalid_path", "Research cycle path escapes root.")
        _safe_path(root_resolved, rel_str)
        return rel_str
    _safe_path(root_resolved, value)
    return raw.as_posix()


def _resolve_cycle_file(directory: Path, value: str) -> Path:
    return _safe_path(directory, _normalize_cycle_rel(directory, value))


def _maybe_cycle_rel(directory: Path, value: Any) -> Any:
    if not isinstance(value, str) or not value.strip():
        return value
    try:
        return _normalize_cycle_rel(directory, value.strip())
    except EvidenceError:
        return value


@contextmanager
def _cycle_lock(directory: Path) -> Iterator[None]:
    lock_path = _safe_path(directory, "state.lock")
    with lock_path.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _atomic_write(target: Path, content: str) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _git_run(project: str, *git_args: str) -> str | None:
    try:
        proc = subprocess.run(["git", *git_args], cwd=project, capture_output=True, text=True, timeout=3)
        return proc.stdout.strip() if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _git_head(project: str) -> str | None:
    return _git_run(project, "rev-parse", "--short", "HEAD")


def _git_summary(project: str) -> str:
    ref = _git_head(project)
    if not ref:
        return "Not a git repository (or no commits yet)."
    status, diff_stat = _git_run(project, "status", "--short"), _git_run(project, "diff", "--stat")
    parts = [f"HEAD: {ref}", f"Status:\n{status[:800]}" if status else "Working tree clean."]
    if diff_stat:
        parts.append(f"Diff stat:\n{diff_stat[:800]}")
    return "\n".join(parts)


def _ledger_entries(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in (state.get("ledger") or []) if isinstance(e, dict)]


def _normalize_contract(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    mapping = (
        ("primary_prediction", "primaryPrediction"),
        ("strongest_comparator", "strongestComparator"),
        ("success_criterion", "successCriterion"),
        ("falsification_criterion", "falsificationCriterion"),
        ("pivot_policy", "pivotPolicy"),
        ("max_pivots", "maxPivots"),
        ("max_supplements_per_direction", "maxSupplementsPerDirection"),
        ("backup_directions", "backupDirections"),
    )
    out: dict[str, Any] = {}
    for src, dst in mapping:
        val = raw.get(src)
        if val is None:
            continue
        if isinstance(val, str):
            val = val.strip()
            if not val:
                continue
        elif isinstance(val, list):
            val = [item.strip() for item in val if isinstance(item, str) and item.strip()]
            if not val:
                continue
        out[dst] = val
    return out or None


def _contract_limits(state: dict[str, Any]) -> tuple[str, int | None, int | None]:
    raw_contract = state.get("contract")
    contract = raw_contract if isinstance(raw_contract, dict) and raw_contract else None
    if contract is None:
        return "allow_alternatives", None, None
    policy = contract.get("pivotPolicy") if contract.get("pivotPolicy") in VALID_PIVOT_POLICIES else "allow_alternatives"
    max_pivots = contract["maxPivots"] if isinstance(contract.get("maxPivots"), int) and not isinstance(contract.get("maxPivots"), bool) else DEFAULT_MAX_PIVOTS
    max_sup = (
        contract["maxSupplementsPerDirection"]
        if isinstance(contract.get("maxSupplementsPerDirection"), int) and not isinstance(contract.get("maxSupplementsPerDirection"), bool)
        else DEFAULT_MAX_SUPPLEMENTS_PER_DIRECTION
    )
    return policy, max_pivots, max_sup


def _recompute_direction_counts(entries: list[dict[str, Any]]) -> tuple[int, dict[str, int]]:
    pivots = 0
    supplements: dict[str, int] = {}
    for entry in entries:
        dec = entry.get("decision")
        if dec == "pivot":
            pivots += 1
        elif dec == "supplement":
            key = (entry.get("direction") or "").strip() or "_default"
            supplements[key] = supplements.get(key, 0) + 1
    return pivots, supplements


def _validate_direction_gate(
    state: dict[str, Any],
    *,
    round_num: int,
    direction: str | None,
    decision: str | None,
    scope_status: str | None,
    incumbent: dict[str, Any] | None,
) -> None:
    if isinstance(incumbent, dict) and scope_status in {"narrowed_diagnostic", "secondary_only"}:
        raise EvidenceError(
            "scope_narrowed_incumbent",
            "Cannot promote incumbent under narrowed_diagnostic or secondary_only scope; record as diagnostic_lead instead.",
        )
    if decision not in {"pivot", "supplement"}:
        return
    policy, max_pivots, max_sup = _contract_limits(state)
    if max_pivots is None and max_sup is None:
        return
    prior_entries = [e for e in _ledger_entries(state) if e.get("round") != round_num]
    prior_pivots, prior_sup_map = _recompute_direction_counts(prior_entries)
    if decision == "pivot":
        if policy in {"fixed_method", "replication"}:
            raise EvidenceError("pivot_not_allowed", f"Automatic pivot is disabled under pivot_policy='{policy}'.")
        if max_pivots is not None and prior_pivots >= max_pivots:
            raise EvidenceError("pivot_limit_reached", f"Pivot budget exhausted ({prior_pivots}/{max_pivots}); stop and report to user.")
    elif decision == "supplement":
        dir_key = (direction or "").strip() or "_default"
        used = prior_sup_map.get(dir_key, 0)
        if max_sup is not None and used >= max_sup:
            raise EvidenceError(
                "supplement_limit_reached",
                f"Supplement budget exhausted for direction '{dir_key}' ({used}/{max_sup}); pivot or stop honestly.",
            )


def _stagnation_warning(ledger: list[dict[str, Any]]) -> str | None:
    if len(ledger) < 2:
        return None
    last_dir = (ledger[-1].get("direction") or "").strip()
    same_dir_streak, unimproved_streak, same_open = 0, 0, bool(last_dir)
    for entry in reversed(ledger):
        is_orig_inc = bool(entry.get("incumbent")) and (entry.get("scopeStatus") or "original") == "original"
        if is_orig_inc or entry.get("decision") == "pivot":
            break
        unimproved_streak += 1
        if same_open and (entry.get("direction") or "").strip() == last_dir:
            same_dir_streak += 1
        else:
            same_open = False
    if same_dir_streak >= 2:
        return (
            f"Stagnation notice: {same_dir_streak} consecutive rounds stayed in direction '{last_dir}' without updating the "
            f"incumbent; prefer a discriminating experiment, structural pivot, clean-artifact reset (clean_reset=true {_CLEAN_RESET_HINT}), "
            "or calibrated stopping."
        )
    if unimproved_streak >= 2:
        label = last_dir or "unspecified"
        return (
            f"Stagnation notice: {unimproved_streak} consecutive rounds made no original-target incumbent progress "
            f"(latest direction '{label}', without a counted pivot); avoid relabeling or scope narrowing — "
            f"run a decisive comparison, pivot within budget, trigger clean_reset=true ({_CLEAN_RESET_HINT}), or stop honestly."
        )
    return None


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _is_safe_git_ref(ref: str) -> bool:
    return bool(SAFE_GIT_REF_RE.fullmatch(ref)) and not ref.startswith("-")


def _normalize_stretch_target(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise EvidenceError("invalid_arguments", "stretch_target must be a string.")
    trimmed = raw.strip()
    if not trimmed or len(trimmed) > 160:
        raise EvidenceError("invalid_arguments", "stretch_target must be 1..160 non-whitespace characters.")
    return trimmed


def _validate_clean_reset_git_ref(project: str, incumbent: dict[str, Any] | None) -> str | None:
    if not isinstance(incumbent, dict) or incumbent.get("gitRef") is None:
        return None
    raw_ref = incumbent.get("gitRef")
    if not isinstance(raw_ref, str):
        raise EvidenceError("invalid_git_ref", "Invalid incumbent gitRef for clean reset.")
    trimmed = raw_ref.strip()
    if not trimmed:
        return None
    if not _is_safe_git_ref(trimmed):
        raise EvidenceError("invalid_git_ref", f"Invalid incumbent gitRef for clean reset: {trimmed}")
    if _git_run(project, "rev-parse", "--verify", "--quiet", f"{trimmed}^{{commit}}"):
        return trimmed
    return None


def _overlay_incumbent_candidate(project_path: Path, clean_work: Path, incumbent: dict[str, Any] | None) -> None:
    if not isinstance(incumbent, dict):
        return
    raw_candidate = incumbent.get("candidatePath")
    if not isinstance(raw_candidate, str) or not raw_candidate.strip():
        return
    candidate_str = raw_candidate.strip()
    try:
        cand = Path(candidate_str)
        if cand.is_absolute():
            if "\x00" in candidate_str or "\\" in candidate_str:
                return
            rel_str = cand.relative_to(project_path).as_posix()
        else:
            rel_str = candidate_str
        rel_path = validate_relative_keep_path(rel_str)
        all_excludes = EXCLUDED_NAMES | CLEAN_RESET_EXTRA_EXCLUDES
        if any(part in all_excludes for part in rel_path.parts):
            return
        overlay_keep_files(project_path, clean_work, [rel_path.as_posix()])
    except (OSError, ValueError):
        return


def _format_negative_results_section(heading: str, negatives: list[dict[str, Any]]) -> str:
    neg_lines = [
        f"- `{item['record_id']}` ({item['title']}; runs={item['run_ids']}): {item['summary']}"
        for item in negatives
    ]
    return f"## {heading}\n" + "\n".join(neg_lines)


def _render_clean_brief(
    *,
    state: dict[str, Any],
    round_num: int,
    round_dir: Path,
    clean_work: Path,
    request_key_prefix: str,
    negatives: list[dict[str, Any]],
    stretch_target: str | None,
) -> str:
    sections = [
        "\n".join([
            "# Clean-Artifact Structural Reset",
            f"Your clean workspace ({clean_work}) is a fresh incumbent copy stripped of .git, prior sweep scripts, ledgers, workspace memory files, and narrative handovers.",
            "Do NOT read prior round handovers, logs, or sessions, and do NOT rely on leftover tuning scripts from the main project directory.",
            "Keep code edits inside clean_work_dir (pass the main Project path to `ka_experiment` as `project` with `cwd` inside clean_work_dir) and clearly report winning changes/paths in `artifact.md` for adoption.",
        ]),
        "\n".join([
            "## Workspace & Identifiers",
            f"- Project (for `ka_experiment` `project` arg): {state['project']}",
            f"- Clean workspace (cwd): {clean_work}",
            f"- Cycle: {state['id']} | Round: {round_num}/{state['maxRounds']}",
            f"- Request key prefix: {request_key_prefix}",
        ]),
        f"## Goal and Hard Constraints\n{state['goal']}",
    ]
    contract_lines = _render_contract_lines(state.get("contract"))
    if contract_lines:
        sections.append("\n".join(contract_lines))
    if stretch_target:
        sections.append(f"Stretch target (pure quantitative target — zero prescribed method): {stretch_target}")
    if negatives:
        sections.append(_format_negative_results_section("Known Refuted Mechanisms (Negative Results — do not repeat)", negatives))
    sections.append(
        "\n".join([
            "## Outputs",
            f"- Output directory: {round_dir}",
            f"- Main artifact (`artifact_path`): {round_dir / 'artifact.md'}",
        ])
    )
    return "\n\n".join(sections) + "\n"


def _meta_review_notice(state: dict[str, Any]) -> str | None:
    entries = _ledger_entries(state)
    if not entries:
        return None
    refine_streak = 0
    for entry in reversed(entries):
        if entry.get("decision") == "pivot" or entry.get("intent") != "refine_incumbent":
            break
        refine_streak += 1
    reasons: list[str] = []
    if refine_streak >= 2:
        reasons.append(f"{refine_streak} consecutive refine_incumbent rounds (check for exploration collapse)")
    completed = len(entries)
    max_rounds = int(state.get("maxRounds") or 0)
    launches = int(state.get("launches") or 0)
    max_launches = int(state.get("maxLaunches") or 0)
    budget_hits: list[str] = []
    if max_rounds > 0 and completed * 2 >= max_rounds:
        budget_hits.append(f"rounds {completed}/{max_rounds}")
    if max_launches > 0 and launches * 2 >= max_launches:
        budget_hits.append(f"launches {launches}/{max_launches}")
    started_at, deadline = state.get("startedAt"), state.get("deadline")
    if (
        _is_finite_number(started_at)
        and _is_finite_number(deadline)
        and deadline > started_at
        and _now_ms() >= started_at + (deadline - started_at) / 2
    ):
        budget_hits.append("time >=50%")
    if budget_hits:
        reasons.append(f"budget >=50% used ({', '.join(budget_hits)})")
    inc = state.get("incumbent")
    untested_incumbent = (
        isinstance(inc, dict)
        and isinstance(inc.get("round"), int)
        and not any(
            isinstance(e.get("round"), int)
            and e["round"] >= inc["round"]
            and e.get("intent") in {"challenge_probe", "verify_robustness"}
            for e in entries
        )
    )
    if untested_incumbent and completed - inc["round"] >= 2:
        reasons.append(
            f"incumbent from round {inc['round']} unchallenged for {completed - inc['round']} rounds (consider challenge_probe)"
        )
    if not reasons:
        return None
    challenge_hint = (
        " running a challenge_probe hard-case stress test against the current incumbent,"
        if untested_incumbent
        else ""
    )
    return (
        f"Meta-review notice ({'; '.join(reasons)}): audit whether recent moves are Tier-2 tweaks masking "
        "exploration collapse, whether any failed run left an unacted-on insight or untested Tier-1 structural "
        f"hypothesis, and whether{challenge_hint} triggering clean_reset=true ({_CLEAN_RESET_HINT}), "
        "revisiting literature, or calibrated stopping beats another local iteration."
    )


def _recall_negative_results(project: str) -> list[dict[str, Any]]:
    index_path = Path(project).resolve() / "Kvasir-agent" / "research" / "index.json"
    if not index_path.is_file():
        return []
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        entries = index.get("entries") if isinstance(index, dict) else None
        if not isinstance(entries, list):
            return []
    except (OSError, ValueError):
        return []
    recalled: list[dict[str, Any]] = []
    for entry in reversed(entries):
        if not isinstance(entry, dict) or entry.get("kind") != "negative_result":
            continue
        summary = entry.get("summary")
        if not summary and isinstance(entry.get("record_path"), str):
            try:
                rec = json.loads(Path(entry["record_path"]).read_text(encoding="utf-8"))
                summary = negative_result_summary(rec.get("document", {}).get("metadata", {}))
            except (OSError, ValueError, AttributeError):
                summary = ""
        recalled.append({
            "record_id": entry.get("record_id"),
            "title": entry.get("title"),
            "revision": entry.get("revision"),
            "direction_id": entry.get("direction_id"),
            "run_ids": entry.get("run_ids") or [],
            "summary": summary or entry.get("title") or "",
        })
        if len(recalled) >= MAX_RECALLED_NEGATIVE_RESULTS:
            break
    return recalled


def _render_contract_lines(contract: dict[str, Any] | None) -> list[str]:
    if not isinstance(contract, dict) or not contract:
        return []
    lines = ["## Frozen Target Contract (Immutable)", ""]
    labels = (
        ("primaryPrediction", "Primary prediction"),
        ("strongestComparator", "Strongest comparator"),
        ("successCriterion", "Success criterion"),
        ("falsificationCriterion", "Falsification criterion"),
        ("pivotPolicy", "Pivot policy"),
        ("maxPivots", "Max pivots"),
        ("maxSupplementsPerDirection", "Max supplements per direction"),
    )
    for key, label in labels:
        if key in contract:
            lines.append(f"- **{label}**: {contract[key]}")
    if contract.get("backupDirections"):
        lines.append(f"- **Backup directions**: {', '.join(contract['backupDirections'])}")
    return lines


def _cell(value: Any, limit: int = 90) -> str:
    text = re.sub(r"[\r\n|]+", " ", str(value or "-")).strip()
    return text[:limit] or "-"


def _lead_details(entry: dict[str, Any], *, full: bool = False, include_round: bool = True) -> str:
    parts = [
        f"round {entry.get('round', 0)}" if include_round else "",
        f"scope={entry['scope']}" if entry.get("scope") else "",
        f"metric={entry['metric']}" if entry.get("metric") else "",
        f"run={entry['runId']}" if entry.get("runId") else "",
    ]
    if full:
        parts.extend([
            f"git={entry['gitRef']}" if entry.get("gitRef") else "",
            f"path={entry['candidatePath']}" if entry.get("candidatePath") else "",
        ])
    return ", ".join(part for part in parts if part)


def _render_ledger(state: dict[str, Any]) -> str:
    lines = ["# Research Cycle Ledger", ""]
    inc = state.get("incumbent")
    if isinstance(inc, dict) and inc.get("summary"):
        lines.append(f"- **Current incumbent**: {inc['summary']} ({_lead_details(inc, full=True)})")
    else:
        lines.append("- **Current incumbent**: none recorded")
    slead = state.get("screeningLead")
    if isinstance(slead, dict) and slead.get("summary"):
        lines.append(f"- **Screening lead (unconfirmed)**: {slead['summary']} ({_lead_details(slead)})")
    policy, max_pivots, max_sup = _contract_limits(state)
    pivots_used = int(state.get("pivotsUsed", 0))
    sup_map = state.get("supplementsByDirection") or {}
    if state.get("contract") or pivots_used or sup_map:
        piv_limit = str(max_pivots) if max_pivots is not None else "unlimited"
        sup_limit = str(max_sup) if max_sup is not None else "unlimited"
        sup_text = ", ".join(f"{k}={v}/{sup_limit}" for k, v in sorted(sup_map.items())) or "none"
        lines.append(f"- **Direction guardrails**: pivot_policy={policy}, pivots={pivots_used}/{piv_limit}, supplements=[{sup_text}]")
    leads = [item for item in (state.get("diagnosticLeads") or []) if isinstance(item, dict) and item.get("summary")]
    if leads:
        latest_lead = leads[-1]
        lead_detail = _lead_details(latest_lead, full=True, include_round=False)
        suffix = f"; {lead_detail}" if lead_detail else ""
        lines.append(f"- **Diagnostic leads (non-incumbent)**: {len(leads)} recorded (latest r{latest_lead.get('round', '-')}: {latest_lead['summary']}{suffix})")
    entries = _ledger_entries(state)
    prov_notes: list[str] = []
    drifted_rounds = [
        f"r{e.get('round')}"
        for e in entries
        if isinstance(ad := e.get("apparatusDiagnostics"), dict) and (ad.get("apparatus_drifted") or ad.get("mid_run_drifted_runs"))
    ]
    if drifted_rounds:
        prov_notes.append(f"apparatus_drift={','.join(drifted_rounds)}")
    promo_flags = [
        f"r{e.get('round')}:{pd.get('status')}"
        for e in entries
        if isinstance(pd := e.get("promotionDiagnostics"), dict) and pd.get("status") and pd.get("status") != "promote"
    ]
    if promo_flags:
        prov_notes.append(f"promotion={','.join(promo_flags)}")
    replay_rounds = [f"r{e.get('round')}({len(e['replayedRunIds'])})" for e in entries if e.get("replayedRunIds")]
    if replay_rounds:
        prov_notes.append(f"replayed_runs={','.join(replay_rounds)}")
    if prov_notes:
        lines.append(f"- **Provenance diagnostics**: {'; '.join(prov_notes)}")
    warning = _stagnation_warning(entries)
    if warning:
        lines.append(f"- **Warning**: {warning}")
    meta_notice = _meta_review_notice(state)
    if meta_notice:
        lines.append(f"- **Meta-review**: {meta_notice}")
    contract_lines = _render_contract_lines(state.get("contract"))
    if contract_lines:
        lines.extend(["", *contract_lines])
    if not entries:
        lines.extend(["", "No completed rounds yet."])
        return "\n".join(lines) + "\n"
    def _ledger_row(e: dict[str, Any]) -> str:
        raw_intent = e.get("intent")
        if e.get("cleanReset"):
            intent_val = f"{raw_intent} [clean_reset]" if raw_intent else "[clean_reset]"
        else:
            intent_val = raw_intent
        summary_cell = (
            f"target={_cell(e['stretchTarget'], 160)}; {_cell(e.get('summary'), 90)}"
            if e.get("stretchTarget")
            else _cell(e.get("summary"), 90)
        )
        return (
            f"| {e.get('round', '-')} | {_cell(e.get('direction'), 32)} | {_cell(intent_val, 36)} | "
            f"{_cell(e.get('decision'), 18)} | {_cell(e.get('scopeStatus'), 20)} | "
            f"{_cell(e.get('outcome'), 16)} | {_cell(e.get('metric'), 28)} | "
            f"{'yes' if e.get('incumbent') else '-'} | {_cell(e.get('gitRef'), 12)} | {summary_cell} |"
        )

    lines.extend([
        "",
        "| Round | Direction | Intent | Decision | Scope | Outcome | Metric | Incumbent | Git | Summary |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        *(_ledger_row(e) for e in entries),
    ])
    return "\n".join(lines) + "\n"


def _save_ledger(directory: Path, state: dict[str, Any]) -> Path:
    return _atomic_write(_safe_path(directory, "ledger.md"), _render_ledger(state))


def _build_record_entry(round_num: int, raw: dict[str, Any], git_ref: str | None, *, include_scope: bool = False) -> dict[str, Any]:
    entry: dict[str, Any] = {"round": round_num, "summary": raw["summary"].strip()}
    fields = (("metric", "metric"), ("run_id", "runId"), ("candidate_path", "candidatePath"), ("git_ref", "gitRef"))
    if include_scope:
        fields = (("scope", "scope"), *fields)
    for src_key, dst_key in fields:
        if raw.get(src_key):
            entry[dst_key] = raw[src_key]
    if "gitRef" in entry:
        raw_ref = entry["gitRef"]
        trimmed_ref = raw_ref.strip() if isinstance(raw_ref, str) else ""
        if not _is_safe_git_ref(trimmed_ref):
            raise EvidenceError("invalid_git_ref", f"Invalid git_ref: {raw_ref}")
        entry["gitRef"] = trimmed_ref
    elif git_ref and _is_safe_git_ref(git_ref):
        entry["gitRef"] = git_ref
    return entry


def _apply_incumbent(state: dict[str, Any], raw: dict[str, Any] | None, git_ref: str | None, *, round_num: int | None = None) -> None:
    if isinstance(raw, dict):
        entry = _build_record_entry(int(state["round"]) if round_num is None else round_num, raw, git_ref)
        primary_rid = entry.get("runId").strip() if isinstance(entry.get("runId"), str) else ""
        if raw.get("confirmation_run_ids"):
            confirm_ids = list(
                dict.fromkeys(
                    cid.strip()
                    for cid in raw["confirmation_run_ids"]
                    if isinstance(cid, str) and cid.strip() and cid.strip() != primary_rid
                )
            )
            if confirm_ids:
                entry["confirmationRunIds"] = confirm_ids
        state["incumbent"] = entry
        state["screeningLead"] = None


def _apply_screening_lead(state: dict[str, Any], raw: dict[str, Any] | None, git_ref: str | None, *, round_num: int | None = None) -> None:
    if isinstance(raw, dict):
        state["screeningLead"] = _build_record_entry(int(state["round"]) if round_num is None else round_num, raw, git_ref)


def _validate_incumbent_not_replayed(project: str, raw: dict[str, Any] | None) -> None:
    if not isinstance(raw, dict):
        return
    checks: list[tuple[str, str]] = []
    if isinstance(raw.get("run_id"), str) and raw["run_id"].strip():
        checks.append((
            raw["run_id"].strip(),
            "Replayed screening runs cannot promote incumbent directly; record as screening_lead and confirm on fresh runs.",
        ))
    for cid in raw.get("confirmation_run_ids") or []:
        if isinstance(cid, str) and cid.strip():
            checks.append((
                cid.strip(),
                f"Confirmation run {cid.strip()} has result_origin='replayed'; fresh managed runs are required.",
            ))
    if not checks:
        return
    service = EvidenceService(project)
    for rid, message in checks:
        try:
            rec = service.state.read_run(rid)
        except EvidenceError:
            continue
        if (rec.get("spec", {}).get("result_origin") or {}).get("kind") == "replayed":
            raise EvidenceError("replayed_incumbent_forbidden", message)


def _cycle_run_records(project: str, receipts: list[dict[str, Any]], extra_run_ids: list[str] | None = None) -> list[dict[str, Any]]:
    service = EvidenceService(project)
    ids = [r["run_id"] for r in receipts if isinstance(r.get("run_id"), str) and r["run_id"].strip()]
    for rid in extra_run_ids or []:
        if isinstance(rid, str) and rid.strip() and rid.strip() not in ids:
            ids.append(rid.strip())
    records: list[dict[str, Any]] = []
    for rid in ids:
        try:
            records.append(service.state.read_run(rid))
        except EvidenceError:
            continue
    return records


def _cycle_apparatus_diagnostics(project: str, records: list[dict[str, Any]], *, check_current: bool = False) -> dict[str, Any] | None:
    if not records:
        return None
    current_digest: str | None = None
    if check_current:
        for rec in reversed(records):
            env = rec.get("environment")
            if isinstance(env, dict):
                try:
                    current_digest = compute_apparatus_digest(project, env)["digest"]
                    break
                except (EvidenceError, OSError):
                    continue
    return summarize_apparatus_drift(records, current_digest=current_digest)


def _cycle_promotion_diagnostics(
    project: str,
    prev_inc: dict[str, Any] | None,
    new_inc: dict[str, Any] | None,
    records: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not isinstance(prev_inc, dict) or not isinstance(new_inc, dict):
        return None
    raw_prev_rid = prev_inc.get("runId")
    raw_new_rid = new_inc.get("runId")
    if not isinstance(raw_prev_rid, str) or not isinstance(raw_new_rid, str):
        return None
    prev_rid, new_rid = raw_prev_rid.strip(), raw_new_rid.strip()
    if not prev_rid or not new_rid:
        return None
    service = EvidenceService(project)
    by_id = {r.get("run_id"): r for r in records if isinstance(r, dict)}

    def _read(rid: str) -> dict[str, Any] | None:
        if rid in by_id:
            return by_id[rid]
        try:
            return service.state.read_run(rid)
        except EvidenceError:
            return None

    prev_rec, new_rec = _read(prev_rid), _read(new_rid)
    if not prev_rec or not new_rec or not _is_finite_number(prev_rec.get("metric")) or not _is_finite_number(new_rec.get("metric")):
        return None
    direction = (new_rec.get("environment") or {}).get("primary_metric", {}).get("direction", "maximize")

    def _obs(rec: dict[str, Any]) -> dict[str, Any]:
        ov = rec.get("clean_overlay_result") if isinstance(rec.get("clean_overlay_result"), dict) else {}
        return {"score": float(rec["metric"]), "code_digest": ov.get("keep_hash_exact") or ov.get("keep_hash")}

    def _confirm_obs(entry: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        primary = entry.get("runId").strip() if isinstance(entry.get("runId"), str) else ""
        seen: set[str] = {primary} if primary else set()
        for cid in entry.get("confirmationRunIds") or []:
            if not isinstance(cid, str) or not (clean_cid := cid.strip()) or clean_cid in seen:
                continue
            seen.add(clean_cid)
            crec = _read(clean_cid)
            if (
                crec
                and crec.get("status") == "completed"
                and (crec.get("spec", {}).get("result_origin") or {}).get("kind") != "replayed"
                and _is_finite_number(crec.get("metric"))
            ):
                out.append(_obs(crec))
        return out

    fresh_obs = _confirm_obs(new_inc)
    cand_obs = [_obs(new_rec), *fresh_obs]
    inc_obs = [_obs(prev_rec), *_confirm_obs(prev_inc)]

    grouped: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        if rec.get("status") in (None, "completed") and _is_finite_number(rec.get("metric")):
            ov = rec.get("clean_overlay_result") if isinstance(rec.get("clean_overlay_result"), dict) else {}
            key = str(ov.get("keep_hash_exact") or ov.get("keep_hash") or rec.get("spec", {}).get("method_id") or "")
            if key:
                grouped.setdefault(key, []).append(_obs(rec))
    sigma = pooled_within_sd([[o["score"] for o in deduplicate_observations(v)[0]] for v in grouped.values()])
    return evaluate_promotion(
        cand_obs,
        inc_obs,
        direction=direction,
        pooled_sd=sigma,
        require_confirmation=True,
        fresh_obs=fresh_obs if fresh_obs else None,
    )


def _compact_apparatus_diag(diag: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(diag, dict):
        return None
    return {
        "apparatus_drifted": bool(diag.get("apparatus_drifted")),
        "digests_observed": list(diag.get("digests_observed") or []),
        "drifted_pairs": list(diag.get("drifted_pairs") or []),
        "mid_run_drifted_runs": list(diag.get("mid_run_drifted_runs") or []),
        "amended": bool(diag.get("amended")),
        "amendment_reasons": list(diag.get("amendment_reasons") or []),
    }


def _compact_promotion_diag(diag: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(diag, dict):
        return None
    return {
        "status": diag.get("status"),
        "reasons": list(diag.get("reasons") or []),
        "gain": diag.get("gain"),
        "se": diag.get("se"),
        "clears_se": diag.get("clears_se"),
        "fresh_confirmation_runs": diag.get("fresh_confirmation_runs"),
        "deterministic_candidate": diag.get("deterministic_candidate"),
    }


def _round_provenance(run_records: list[dict[str, Any]], round_run_ids: list[str]) -> tuple[dict[str, str], list[str]]:
    target_ids = {rid.strip() for rid in round_run_ids if isinstance(rid, str) and rid.strip()}
    keep_hashes: dict[str, str] = {}
    replayed_run_ids: list[str] = []
    for rec in run_records:
        if not isinstance(rec, dict):
            continue
        rid = rec.get("run_id")
        if not isinstance(rid, str) or rid not in target_ids:
            continue
        ov = rec.get("clean_overlay_result")
        if isinstance(ov, dict):
            kh = ov.get("keep_hash_exact") or ov.get("keep_hash")
            if isinstance(kh, str) and kh.strip():
                keep_hashes[rid] = kh.strip()
        if (rec.get("spec", {}).get("result_origin") or {}).get("kind") == "replayed" and rid not in replayed_run_ids:
            replayed_run_ids.append(rid)
    return keep_hashes, replayed_run_ids


def _attach_round_promotion_diag(state: dict[str, Any], round_num: int, promo_diag: dict[str, Any] | None) -> bool:
    compact = _compact_promotion_diag(promo_diag)
    if compact is None:
        return False
    for entry in state.get("ledger") or []:
        if isinstance(entry, dict) and entry.get("round") == round_num:
            entry["promotionDiagnostics"] = compact
            return True
    return False


def _format_provenance_lines(
    keep_hashes: dict[str, str],
    replayed_run_ids: list[str],
    apparatus_diag: dict[str, Any] | None,
    promotion_diag: dict[str, Any] | None,
) -> list[str]:
    bullets: list[str] = []
    if keep_hashes:
        bullets.append("- Keep hashes: " + ", ".join(f"`{rid}={digest}`" for rid, digest in keep_hashes.items()))
    if replayed_run_ids:
        bullets.append("- Replayed runs: " + ", ".join(f"`{rid}`" for rid in replayed_run_ids))
    if isinstance(apparatus_diag, dict):
        drifted = bool(apparatus_diag.get("apparatus_drifted"))
        digests = list(apparatus_diag.get("digests_observed") or [])
        status_tag = "drifted" if drifted else "clean"
        details: list[str] = []
        if digests:
            details.append(f"digests={len(digests)}")
        if apparatus_diag.get("drifted_pairs"):
            details.append(f"drifted_pairs={apparatus_diag['drifted_pairs']}")
        if apparatus_diag.get("mid_run_drifted_runs"):
            details.append(f"mid_run={apparatus_diag['mid_run_drifted_runs']}")
        if apparatus_diag.get("amendment_reasons"):
            details.append(f"amendments={apparatus_diag['amendment_reasons']}")
        detail_suffix = f" ({', '.join(details)})" if details else ""
        bullets.append(f"- Apparatus diagnostics: `{status_tag}`{detail_suffix}")
    if isinstance(promotion_diag, dict):
        bullets.append(
            f"- Promotion diagnostics: status=`{promotion_diag.get('status')}`, "
            f"gain={promotion_diag.get('gain')}, se={promotion_diag.get('se')}, "
            f"fresh_confirmations={promotion_diag.get('fresh_confirmation_runs')}, "
            f"reasons={promotion_diag.get('reasons')}"
        )
    if not bullets:
        return []
    return ["", "## Provenance Diagnostics", "", *bullets]


def _apply_diagnostic_lead(state: dict[str, Any], raw: dict[str, Any] | None, git_ref: str | None, *, round_num: int | None = None) -> None:
    if not isinstance(raw, dict):
        return
    lead = _build_record_entry(int(state["round"]) if round_num is None else round_num, raw, git_ref, include_scope=True)
    leads = [item for item in (state.get("diagnosticLeads") or []) if isinstance(item, dict) and item.get("round") != lead["round"]]
    leads.append(lead)
    state["diagnosticLeads"] = leads


def _cycles_root(project: str) -> tuple[Path, Path]:
    EvidenceService(project).ready()
    canonical = Path(project).resolve()
    return canonical, _safe_path(canonical, "Kvasir-agent/research/cycles")


def _cycle_dir(project: str, cycle_id: str) -> tuple[Path, Path]:
    if not CYCLE_ID_RE.fullmatch(cycle_id):
        raise EvidenceError("invalid_arguments", "Invalid research cycle_id.")
    canonical, _ = _cycles_root(project)
    directory = _safe_path(canonical, f"Kvasir-agent/research/cycles/{cycle_id}")
    if not _safe_path(directory, "state.json").is_file():
        raise EvidenceError("not_found", f"Research cycle {cycle_id} does not exist.")
    return canonical, directory


def _normalize_state_paths(directory: Path, state: dict[str, Any]) -> None:
    for field in ("result", "observation"):
        val = state.get(field)
        if isinstance(val, str) and val.strip():
            state[field] = _normalize_cycle_rel(directory, val.strip())
    for entry in state.get("ledger") or []:
        if not isinstance(entry, dict):
            continue
        res = entry.get("result")
        if isinstance(res, str) and res.strip():
            entry["result"] = _normalize_cycle_rel(directory, res.strip())
        art = entry.get("artifact")
        if isinstance(art, str) and art.strip():
            entry["artifact"] = _maybe_cycle_rel(directory, art)


def _read_cycle_state(canonical: Path, directory: Path, cycle_id: str) -> dict[str, Any]:
    state_path = _safe_path(directory, "state.json")
    if not state_path.is_file():
        raise EvidenceError("not_found", f"Research cycle {cycle_id} does not exist.")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or state.get("version") != 1
        or state.get("id") != cycle_id
        or state.get("project") != str(canonical)
        or state.get("status") not in VALID_STATUSES
        or state.get("phase") not in VALID_PHASES
    ):
        raise EvidenceError("state_error", "Invalid research cycle state.json.")
    state.setdefault("ledger", [])
    state.setdefault("pivotsUsed", 0)
    state.setdefault("supplementsByDirection", {})
    state.setdefault("diagnosticLeads", [])
    state.setdefault("workflow_managed", False)
    _normalize_state_paths(directory, state)
    return state


def _load_cycle(project: str, cycle_id: str) -> tuple[Path, dict[str, Any]]:
    canonical, directory = _cycle_dir(project, cycle_id)
    return directory, _read_cycle_state(canonical, directory, cycle_id)


def _save_state(directory: Path, state: dict[str, Any]) -> None:
    _atomic_write(_safe_path(directory, "state.json"), json.dumps(state, indent=2, ensure_ascii=False) + "\n")


def _index_runs_by_key(service: EvidenceService) -> dict[str, str]:
    by_key: dict[str, str] = {}
    runs_dir = service.state.path("runs")
    if runs_dir.is_dir():
        for run_file in runs_dir.glob("*/run.json"):
            try:
                rec = service.state.read_run(run_file.parent.name)
            except Exception:
                continue
            key, rid = rec.get("idempotency_key"), rec.get("run_id")
            if isinstance(key, str) and isinstance(rid, str):
                by_key[key] = rid
    return by_key


def _lookup_requests(project: str, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    service = EvidenceService(project)
    by_key = _index_runs_by_key(service)
    receipts: list[dict[str, Any]] = []
    for item in requests:
        key = item.get("key")
        run_id = item.get("runId") or (by_key.get(key) if isinstance(key, str) else None)
        entry: dict[str, Any] = {"key": key, "run_id": run_id}
        if isinstance(run_id, str):
            try:
                st = service.status(run_id)
                if st.get("ok"):
                    run_info = st.get("run") if isinstance(st.get("run"), dict) else {}
                    entry["run_status"] = st.get("status") or run_info.get("status")
                    entry["evidence_status"] = st.get("evidence_status") or run_info.get("evidence_status")
            except Exception:
                pass
        receipts.append(entry)
    return receipts


def _register_real_runs(
    project: str,
    cycle_id: str,
    existing: dict[str, dict[str, Any]],
    candidate_ids: list[str],
    round_keys: list[str],
) -> list[str]:
    service = EvidenceService(project)
    by_key = _index_runs_by_key(service) if round_keys else {}
    round_run_ids: list[str] = []
    for key in round_keys:
        if not key.startswith(f"{cycle_id}-"):
            raise EvidenceError("invalid_arguments", f"request_key must start with '{cycle_id}-'.")
        entry = existing.setdefault(key, {"key": key})
        resolved_rid = by_key.get(key)
        if isinstance(resolved_rid, str) and resolved_rid:
            entry["runId"] = resolved_rid
            if resolved_rid not in round_run_ids:
                round_run_ids.append(resolved_rid)
    for rid in candidate_ids:
        if not isinstance(rid, str) or not (clean_rid := rid.strip()):
            continue
        try:
            rec = service.state.read_run(clean_rid)
        except EvidenceError:
            continue
        k = rec.get("idempotency_key")
        key = k if (isinstance(k, str) and k.startswith(f"{cycle_id}-")) else f"{cycle_id}-run-{clean_rid}"
        existing.setdefault(key, {"key": key})["runId"] = clean_rid
        if clean_rid not in round_run_ids:
            round_run_ids.append(clean_rid)
    return round_run_ids


def _format_receipt_lines(heading: str, receipts: list[dict[str, Any]]) -> list[str]:
    if not receipts:
        return []
    return [
        "",
        f"## {heading}",
        "",
        *(
            f"- key=`{r.get('key')}` run_id=`{r.get('run_id')}` "
            f"status=`{r.get('run_status')}` evidence=`{r.get('evidence_status')}`"
            for r in receipts
        ),
    ]


def _budget_view(state: dict[str, Any], directory: Path) -> dict[str, Any]:
    remaining_ms = max(0, int(state["deadline"]) - _now_ms())
    remaining_rounds = max(0, int(state["maxRounds"]) - int(state["round"]))
    entries = _ledger_entries(state)
    policy, max_pivots, max_sup = _contract_limits(state)
    pivots_used = int(state.get("pivotsUsed", 0))
    return {
        "cycle_id": state["id"],
        "status": state["status"],
        "phase": state["phase"],
        "round": state["round"],
        "max_rounds": state["maxRounds"],
        "remaining_rounds": remaining_rounds,
        "launches": state["launches"],
        "max_launches": state["maxLaunches"],
        "remaining_launches": max(0, int(state["maxLaunches"]) - int(state["launches"])),
        "remaining_ms": remaining_ms,
        "pause_requested": bool(state.get("pauseRequested", False)),
        "workflow_managed": bool(state.get("workflow_managed", False)),
        "exhausted": remaining_rounds <= 0 or remaining_ms <= 0,
        "directory": str(directory),
        "task_path": str(directory / "task.md"),
        "ledger_path": str(directory / "ledger.md"),
        "contract": state.get("contract"),
        "pivot_policy": policy,
        "pivots_used": pivots_used,
        "max_pivots": max_pivots,
        "remaining_pivots": None if max_pivots is None else max(0, max_pivots - pivots_used),
        "max_supplements_per_direction": max_sup,
        "supplements_by_direction": dict(state.get("supplementsByDirection") or {}),
        "incumbent": state.get("incumbent"),
        "screening_lead": state.get("screeningLead"),
        "diagnostic_leads": list(state.get("diagnosticLeads") or []),
        "stagnation_warning": _stagnation_warning(entries),
        "meta_review_notice": _meta_review_notice(state),
        "result": state.get("result"),
        "error": state.get("error"),
    }


def _ok_view(state: dict[str, Any], directory: Path, **extra: Any) -> dict[str, Any]:
    return {"ok": True, **_budget_view(state, directory), **extra}


def _action_start(project: str, args: dict[str, Any]) -> dict[str, Any]:
    goal = (args.get("goal") or "").strip()
    if not goal:
        raise EvidenceError("invalid_arguments", "action=start requires a non-empty goal.")
    canonical, cycles_dir = _cycles_root(project)
    cycles_dir.mkdir(parents=True, exist_ok=True)
    cycle_id = f"c_{uuid4().hex[:16]}"
    directory = _safe_path(canonical, f"Kvasir-agent/research/cycles/{cycle_id}")
    directory.mkdir(parents=True, exist_ok=False)
    contract = _normalize_contract(args.get("contract"))
    now_ms = _now_ms()
    state: dict[str, Any] = {
        "version": 1,
        "id": cycle_id,
        "project": str(canonical),
        "goal": goal,
        "status": "active",
        "phase": "ready",
        "round": 0,
        "maxRounds": int(args.get("rounds", 4)),
        "startedAt": now_ms,
        "deadline": now_ms + int(args.get("minutes", 60)) * 60_000,
        "maxLaunches": int(args.get("launches", 8)),
        "launches": 0,
        "requests": [],
        "previousTools": [],
        "pauseRequested": False,
        "workflow_managed": False,
        "pivotsUsed": 0,
        "supplementsByDirection": {},
        "diagnosticLeads": [],
        "ledger": [],
    }
    if contract:
        state["contract"] = contract
    task_lines = [goal]
    contract_lines = _render_contract_lines(contract)
    if contract_lines:
        task_lines.extend(["", *contract_lines])
    _atomic_write(_safe_path(directory, "task.md"), "\n".join(task_lines) + "\n")
    _save_ledger(directory, state)
    _save_state(directory, state)
    negatives = _recall_negative_results(str(canonical))
    extra = {"known_negative_results": negatives} if negatives else {}
    return _ok_view(state, directory, **_workflow_launch_fields(state), **extra)


def _action_status(project: str, args: dict[str, Any]) -> dict[str, Any]:
    cycle_id = args.get("cycle_id")
    if not cycle_id:
        _, cycles_dir = _cycles_root(project)
        items: list[dict[str, Any]] = []
        if cycles_dir.is_dir():
            children: list[tuple[Path, float]] = []
            try:
                raw_children = list(cycles_dir.iterdir())
            except OSError:
                raw_children = []
            for child in raw_children:
                try:
                    if child.is_symlink() or not child.is_dir() or not CYCLE_ID_RE.fullmatch(child.name):
                        continue
                    children.append((child, child.stat().st_mtime))
                except OSError:
                    continue
            for child, _ in sorted(children, key=lambda pair: pair[1], reverse=True):
                sp = child / "state.json"
                try:
                    if sp.is_symlink() or not sp.is_file():
                        continue
                    raw_state = json.loads(sp.read_text(encoding="utf-8"))
                    if isinstance(raw_state, dict):
                        _normalize_state_paths(child, raw_state)
                        items.append(_budget_view(raw_state, child))
                except Exception:
                    continue
                if len(items) >= 20:
                    break
        return {"ok": True, "cycles": items}
    directory, state = _load_cycle(project, cycle_id)
    return _ok_view(state, directory, goal=state["goal"], requests=_lookup_requests(project, state.get("requests", [])))


def _stage_clean_reset_for_round(
    project: str,
    directory: Path,
    state: dict[str, Any],
    *,
    round_num: int,
    base_ref: str | None,
    stretch_target: str | None,
    negatives: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    round_tag = f"{round_num:04d}"
    round_dir = _safe_path(directory, f"rounds/{round_tag}")
    round_dir.mkdir(parents=True, exist_ok=True)
    request_key_prefix = f"{state['id']}-r{round_tag}-"
    project_path = Path(project).resolve()
    clean_work = _safe_path(directory, f"rounds/{round_tag}/clean-work")
    try:
        snap = stage_base_snapshot(
            project_path,
            clean_work,
            base_ref=base_ref,
            extra_excludes=CLEAN_RESET_EXTRA_EXCLUDES,
        )
    except ValueError:
        if base_ref is None:
            raise
        snap = stage_base_snapshot(
            project_path,
            clean_work,
            base_ref=None,
            extra_excludes=CLEAN_RESET_EXTRA_EXCLUDES,
        )
    _overlay_incumbent_candidate(project_path, clean_work, state.get("incumbent"))
    recalled = negatives if negatives is not None else _recall_negative_results(project)
    clean_brief_content = _render_clean_brief(
        state=state,
        round_num=round_num,
        round_dir=round_dir,
        clean_work=clean_work,
        request_key_prefix=request_key_prefix,
        negatives=recalled,
        stretch_target=stretch_target,
    )
    clean_brief_path = _atomic_write(_safe_path(directory, f"rounds/{round_tag}/clean-brief.md"), clean_brief_content)
    staged: dict[str, Any] = {
        "clean_reset": True,
        "clean_work_dir": str(clean_work),
        "clean_brief_path": str(clean_brief_path),
        "clean_snapshot_method": snap["method"],
    }
    if stretch_target:
        staged["stretch_target"] = stretch_target
    return staged


def _action_stage_clean_reset(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    cycle_id = state["id"]
    if state["status"] != "active":
        raise EvidenceError("invalid_state", f"Cycle {cycle_id} is {state['status']}, not active.")
    if state["phase"] == "deciding":
        target_round = int(state["round"]) + 1
    elif state["phase"] == "executing" and int(state["round"]) > 0:
        target_round = int(state["round"])
    else:
        raise EvidenceError("invalid_state", "Call prepare_round before stage_clean_reset.")
    stretch_target = _normalize_stretch_target(args.get("stretch_target"))
    base_ref = _validate_clean_reset_git_ref(project, state.get("incumbent"))
    extra = _stage_clean_reset_for_round(
        project,
        directory,
        state,
        round_num=target_round,
        base_ref=base_ref,
        stretch_target=stretch_target,
    )
    return _ok_view(state, directory, **extra)


def _apply_prior_round_updates(
    project: str,
    directory: Path,
    state: dict[str, Any],
    args: dict[str, Any],
    *,
    target_round: int,
    scope_status: str | None = None,
    direction: str | None = None,
    save_ledger: bool = False,
    defer_ledger_save: bool = False,
) -> tuple[bool, dict[str, Any] | None]:
    prev_entry = next((e for e in _ledger_entries(state) if e.get("round") == target_round), None) if target_round > 0 else None
    prev_scope = prev_entry.get("scopeStatus") if prev_entry else None
    effective_scope = scope_status if scope_status in {"narrowed_diagnostic", "secondary_only"} else (prev_scope or scope_status)
    _validate_direction_gate(
        state,
        round_num=target_round,
        direction=direction,
        decision=None,
        scope_status=effective_scope,
        incumbent=args.get("incumbent"),
    )
    _validate_incumbent_not_replayed(project, args.get("incumbent"))
    prev_incumbent = state.get("incumbent") if isinstance(state.get("incumbent"), dict) else None
    need_git = any(
        isinstance(args.get(field), dict) and not args[field].get("git_ref")
        for field in ("incumbent", "screening_lead", "diagnostic_lead")
    )
    git_ref = _git_head(project) if need_git else None
    for field, include_scope in (("incumbent", False), ("screening_lead", False), ("diagnostic_lead", True)):
        if isinstance(args.get(field), dict):
            _build_record_entry(target_round, args[field], git_ref, include_scope=include_scope)
    cand_ids = _collect_record_run_ids(args)
    registered_ids: list[str] = []
    if cand_ids:
        existing = {item["key"]: dict(item) for item in state.get("requests", []) if isinstance(item, dict) and item.get("key")}
        registered_ids = _register_real_runs(project, state["id"], existing, cand_ids, [])
        state["requests"] = list(existing.values())
        state["launches"] = max(int(state.get("launches", 0) or 0), len(state["requests"]))
    ledger_changed = False
    if prev_entry is not None and args.get("prev_outcome"):
        prev_entry["outcome"] = args["prev_outcome"]
        ledger_changed = True
    if prev_entry is not None and registered_ids:
        prev_entry["runIds"] = list(dict.fromkeys([*(prev_entry.get("runIds") or []), *registered_ids]))
        ledger_changed = True
    promoted = isinstance(args.get("incumbent"), dict)
    if promoted:
        _apply_incumbent(state, args.get("incumbent"), git_ref, round_num=target_round)
        if prev_entry is not None:
            prev_entry["incumbent"] = True
            if args["incumbent"].get("metric"):
                prev_entry["metric"] = args["incumbent"]["metric"]
        ledger_changed = True
    elif isinstance(args.get("screening_lead"), dict):
        _apply_screening_lead(state, args.get("screening_lead"), git_ref, round_num=target_round)
        ledger_changed = True
    if isinstance(args.get("diagnostic_lead"), dict):
        _apply_diagnostic_lead(state, args.get("diagnostic_lead"), git_ref, round_num=target_round)
        ledger_changed = True
    if not defer_ledger_save and (save_ledger or ledger_changed):
        _save_ledger(directory, state)
    return ledger_changed, prev_incumbent if promoted else None


def _action_begin_execution(
    project: str,
    directory: Path,
    state: dict[str, Any],
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    req_args = args or {}
    cycle_id = state["id"]
    if state["status"] != "active":
        raise EvidenceError("invalid_state", f"Cycle {cycle_id} is {state['status']}, not active.")
    if state.get("pauseRequested"):
        state["status"], state["phase"] = "paused", "ready"
        _save_state(directory, state)
        return _ok_view(state, directory)
    if _is_exhausted(state):
        state["status"], state["phase"] = "limited", "ready"
        report = _safe_path(directory, "report.md")
        if not report.exists():
            _atomic_write(report, f"# Research Cycle {cycle_id}\n\nStopped: round or time budget exhausted.\n")
        state["result"] = "report.md"
        _save_state(directory, state)
        return _ok_view(state, directory, budget_exhausted=True)
    if state["phase"] == "executing":
        return _ok_view(state, directory)
    if state["phase"] != "deciding":
        raise EvidenceError("invalid_state", "Call prepare_round before begin_execution.")
    clean_reset = bool(req_args.get("clean_reset", False))
    stretch_target = _normalize_stretch_target(req_args.get("stretch_target"))
    prev_round = int(state["round"])
    target_round = prev_round + 1
    ledger_changed, prev_incumbent = _apply_prior_round_updates(
        project,
        directory,
        state,
        req_args,
        target_round=prev_round,
        scope_status=req_args.get("scope_status"),
        defer_ledger_save=True,
    )
    extra: dict[str, Any] = {}
    if clean_reset:
        base_ref = _validate_clean_reset_git_ref(project, state.get("incumbent"))
        extra.update(
            _stage_clean_reset_for_round(
                project,
                directory,
                state,
                round_num=target_round,
                base_ref=base_ref,
                stretch_target=stretch_target,
            )
        )
    elif stretch_target:
        extra["stretch_target"] = stretch_target
    if prev_incumbent is not None:
        receipts = _lookup_requests(project, state.get("requests", []))
        run_records = _cycle_run_records(project, receipts, _collect_record_run_ids(req_args))
        promotion_diag = _cycle_promotion_diagnostics(project, prev_incumbent, state.get("incumbent"), run_records)
        if promotion_diag is not None:
            extra["promotion_diagnostics"] = promotion_diag
            if _attach_round_promotion_diag(state, prev_round, promotion_diag):
                ledger_changed = True
    if ledger_changed:
        _save_ledger(directory, state)
    state["round"] = target_round
    state["phase"] = "executing"
    _save_state(directory, state)
    return _ok_view(state, directory, **extra)


def _action_set_workflow_managed(directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args.get("workflow_managed"), bool):
        raise EvidenceError("invalid_arguments", "action=set_workflow_managed requires boolean workflow_managed.")
    state["workflow_managed"] = args["workflow_managed"]
    if not args["workflow_managed"] and state["status"] == "active" and state["phase"] == "executing":
        state["status"], state["phase"] = "interrupted", "ready"
        if args.get("reason"):
            state["error"] = args["reason"]
        elif not state.get("error"):
            state["error"] = "Workflow exited while executing round."
    _save_state(directory, state)
    return _ok_view(state, directory)


def _action_prepare_round(
    project: str,
    directory: Path,
    state: dict[str, Any],
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    req_args = args or {}
    cycle_id = state["id"]
    if state["status"] != "active":
        raise EvidenceError("invalid_state", f"Cycle {cycle_id} is {state['status']}, not active.")
    if state["phase"] == "executing":
        raise EvidenceError("invalid_state", f"Cycle {cycle_id} is executing round {state['round']}; record_round before prepare_round.")
    clean_reset = bool(req_args.get("clean_reset", False))
    stretch_target = _normalize_stretch_target(req_args.get("stretch_target"))
    base_ref = _validate_clean_reset_git_ref(project, state.get("incumbent")) if clean_reset else None
    if _is_exhausted(state):
        state["status"], state["phase"] = "limited", "ready"
        report = _safe_path(directory, "report.md")
        if not report.exists():
            _atomic_write(report, f"# Research Cycle {cycle_id}\n\nStopped: round or time budget exhausted.\n")
        state["result"] = "report.md"
        _save_state(directory, state)
        return _ok_view(state, directory, budget_exhausted=True)
    target_round = int(state["round"]) + 1
    state["phase"] = "deciding"
    round_tag = f"{target_round:04d}"
    round_dir = _safe_path(directory, f"rounds/{round_tag}")
    round_dir.mkdir(parents=True, exist_ok=True)
    request_key_prefix = f"{cycle_id}-r{round_tag}-"

    receipts = _lookup_requests(project, state.get("requests", []))
    git_summary = _git_summary(project)
    prev_rel = state.get("result")
    prev_text = "No prior investigation."
    prev_path_str = "none"
    if isinstance(prev_rel, str):
        prev_file = _resolve_cycle_file(directory, prev_rel)
        if prev_file.is_file():
            prev_path_str = str(prev_file)
            prev_text = prev_file.read_text(encoding="utf-8")[:6000]
    ledger_md = _render_ledger(state).strip()
    _save_ledger(directory, state)
    negatives = _recall_negative_results(project)
    policy, max_pivots, max_sup = _contract_limits(state)

    extra: dict[str, Any] = {}
    if clean_reset:
        extra.update(
            _stage_clean_reset_for_round(
                project,
                directory,
                state,
                round_num=target_round,
                base_ref=base_ref,
                stretch_target=stretch_target,
                negatives=negatives,
            )
        )
    elif stretch_target:
        extra["stretch_target"] = stretch_target

    obs_sections = [
        f"# Round {round_tag} Reconstructed Observation",
        f"## Goal and Constraints\n{state['goal']}",
        (
            f"## Budget & Paths\n"
            f"- Project: `{state['project']}`\n"
            f"- Round: {target_round}/{state['maxRounds']} | Launches: {state['launches']}/{state['maxLaunches']} "
            f"| Remaining ms: {max(0, int(state['deadline']) - _now_ms())}\n"
            f"- Direction Guardrails: pivot_policy=`{policy}`, pivots={int(state.get('pivotsUsed', 0))}/"
            f"{max_pivots if max_pivots is not None else 'unlimited'}, "
            f"max_supplements_per_direction={max_sup if max_sup is not None else 'unlimited'}\n"
            f"- Ledger: `{directory / 'ledger.md'}` | Previous result: `{prev_path_str}`"
            + (f"\n- Clean reset workspace: `{extra['clean_work_dir']}` | Clean brief: `{extra['clean_brief_path']}`" if clean_reset else "")
        ),
        ledger_md,
    ]
    if negatives:
        obs_sections.append(_format_negative_results_section("Known Refuted / Negative Results (Project Memory)", negatives))
    obs_sections.extend([
        f"## Read-Only Git Workspace Summary\n{git_summary}",
        f"## Tracked Managed Runs\n{json.dumps(receipts, indent=2, ensure_ascii=False)}",
        f"## Preceding Handover Excerpt (read full file at path above if shortened)\n{prev_text}",
    ])
    observation = "\n\n".join(obs_sections) + "\n"
    obs_rel = f"rounds/{round_tag}/observation.md"
    obs_path = _atomic_write(_safe_path(directory, obs_rel), observation)
    state["observation"] = obs_rel
    _save_state(directory, state)
    return _ok_view(
        state,
        directory,
        round=target_round,
        round_dir=str(round_dir),
        observation_path=str(obs_path),
        assessment_path=str(round_dir / "assessment.md"),
        work_order_path=str(round_dir / "work-order.md"),
        artifact_path=str(round_dir / "artifact.md"),
        result_path=str(round_dir / "result.md"),
        request_key_prefix=request_key_prefix,
        **extra,
    )


def _collect_record_run_ids(args: dict[str, Any]) -> list[str]:
    ids: list[str] = list(args.get("run_ids") or [])
    for field in ("incumbent", "screening_lead", "diagnostic_lead"):
        rec = args.get(field)
        if not isinstance(rec, dict):
            continue
        for extra_id in [rec.get("run_id"), *(rec.get("confirmation_run_ids") or [])]:
            if isinstance(extra_id, str) and extra_id and extra_id not in ids:
                ids.append(extra_id)
    return ids


def _action_record_round(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    if state["status"] in TERMINAL_CYCLE_STATUSES:
        raise EvidenceError("invalid_state", f"Cannot record_round for cycle {state['id']} in terminal status {state['status']}.")
    if "contract" in args:
        raise EvidenceError("invalid_arguments", "contract is frozen at action=start and cannot be modified later.")
    clean_reset = bool(args.get("clean_reset", False))
    stretch_target = _normalize_stretch_target(args.get("stretch_target"))
    if state["phase"] == "deciding":
        round_num = int(state["round"]) + 1
    elif state["phase"] == "executing":
        round_num = int(state["round"])
    elif int(state["round"]) > 0:
        round_num = int(state["round"])
    else:
        raise EvidenceError("invalid_state", "Call prepare_round before record_round.")
    if round_num <= 0:
        raise EvidenceError("invalid_state", "Call prepare_round before record_round.")
    decision = args.get("decision")
    scope_status = args.get("scope_status")
    _validate_direction_gate(
        state,
        round_num=round_num,
        direction=args.get("direction"),
        decision=decision,
        scope_status=scope_status,
        incumbent=args.get("incumbent"),
    )
    _validate_incumbent_not_replayed(project, args.get("incumbent"))
    cycle_id = state["id"]
    existing = {item["key"]: dict(item) for item in state.get("requests", []) if isinstance(item, dict) and item.get("key")}
    round_run_ids = _register_real_runs(
        project,
        cycle_id,
        existing,
        _collect_record_run_ids(args),
        list(args.get("request_keys") or []),
    )
    state["requests"] = list(existing.values())
    state["launches"] = len(state["requests"])
    state["round"] = round_num
    round_tag = f"{round_num:04d}"
    receipts = _lookup_requests(project, state["requests"])
    git_ref = _git_head(project)
    prev_incumbent = state.get("incumbent") if isinstance(state.get("incumbent"), dict) else None
    promoted = isinstance(args.get("incumbent"), dict)
    _apply_incumbent(state, args.get("incumbent"), git_ref, round_num=round_num)
    if not promoted:
        _apply_screening_lead(state, args.get("screening_lead"), git_ref, round_num=round_num)
    _apply_diagnostic_lead(state, args.get("diagnostic_lead"), git_ref, round_num=round_num)
    run_records = _cycle_run_records(project, receipts, round_run_ids)
    apparatus_diag = _cycle_apparatus_diagnostics(project, run_records)
    promotion_diag = _cycle_promotion_diagnostics(project, prev_incumbent, state.get("incumbent"), run_records) if promoted else None
    keep_hashes, replayed_run_ids = _round_provenance(run_records, round_run_ids)

    lines = [f"# Round {round_tag} Result", ""]
    if args.get("summary"):
        lines.extend([args["summary"].strip(), ""])
    for label, field in (
        ("Direction", "direction"),
        ("Intent", "intent"),
        ("Decision", "decision"),
        ("Scope Status", "scope_status"),
        ("Outcome", "outcome"),
        ("Metric", "metric"),
        ("Assessment", "assessment_path"),
        ("Work Order", "work_order_path"),
        ("Artifact", "artifact_path"),
    ):
        if args.get(field):
            lines.append(f"- {label}: `{args[field]}`")
    if clean_reset:
        lines.append("- Clean Reset: `true`")
        clean_work = _safe_path(directory, f"rounds/{round_tag}/clean-work")
        if clean_work.is_dir():
            lines.append(f"- Clean-reset workspace: `{clean_work}`")
    if stretch_target:
        lines.append(f"- Stretch Target: `{stretch_target}`")
    lines.extend(_format_provenance_lines(keep_hashes, replayed_run_ids, apparatus_diag, promotion_diag))
    lines.extend(_format_receipt_lines("Tracked Managed Runs", receipts))
    result_rel = f"rounds/{round_tag}/result.md"
    result_path = _atomic_write(_safe_path(directory, result_rel), "\n".join(lines).rstrip() + "\n")

    ledger: list[dict[str, Any]] = [e for e in (state.get("ledger") or []) if isinstance(e, dict) and e.get("round") != round_num]
    entry: dict[str, Any] = {
        "round": round_num,
        "direction": args.get("direction"),
        "intent": args.get("intent"),
        "outcome": args.get("outcome") or "completed",
        "summary": (args.get("summary") or "Completed round").strip().splitlines()[0][:140],
        "metric": args.get("metric") or (args.get("incumbent") or {}).get("metric"),
        "incumbent": True if promoted else None,
        "gitRef": git_ref,
        "artifact": _maybe_cycle_rel(directory, args.get("artifact_path")),
        "result": result_rel,
    }
    if round_run_ids:
        entry["runIds"] = round_run_ids
    if keep_hashes:
        entry["keepHashes"] = keep_hashes
    if replayed_run_ids:
        entry["replayedRunIds"] = replayed_run_ids
    compact_apparatus = _compact_apparatus_diag(apparatus_diag)
    if compact_apparatus is not None:
        entry["apparatusDiagnostics"] = compact_apparatus
    compact_promo = _compact_promotion_diag(promotion_diag)
    if compact_promo is not None:
        entry["promotionDiagnostics"] = compact_promo
    if decision:
        entry["decision"] = decision
    if scope_status:
        entry["scopeStatus"] = scope_status
    if clean_reset:
        entry["cleanReset"] = True
    if stretch_target:
        entry["stretchTarget"] = stretch_target
    ledger.append(entry)
    state["ledger"] = ledger
    state["pivotsUsed"], state["supplementsByDirection"] = _recompute_direction_counts(ledger)
    _save_ledger(directory, state)

    state["result"], state["phase"] = result_rel, "ready"
    if state.get("pauseRequested"):
        state["status"] = "paused"
    elif _is_exhausted(state):
        state["status"] = "limited"
    _save_state(directory, state)
    extra_out: dict[str, Any] = {"result_path": str(result_path), "requests": receipts}
    if apparatus_diag is not None:
        extra_out["apparatus_diagnostics"] = apparatus_diag
    if promotion_diag is not None:
        extra_out["promotion_diagnostics"] = promotion_diag
    return _ok_view(state, directory, **extra_out)


def _action_pause(directory: Path, state: dict[str, Any], args: dict[str, Any] | None = None) -> dict[str, Any]:
    req_args = args or {}
    if state["status"] not in {"active", "paused"}:
        raise EvidenceError("invalid_state", f"Cannot pause cycle in status {state['status']}.")
    state["pauseRequested"] = True
    if req_args.get("reason"):
        state["error"] = req_args["reason"]
    if state["phase"] != "executing":
        state["status"] = "paused"
    _save_state(directory, state)
    return _ok_view(state, directory)


def _action_resume(project: str, directory: Path, state: dict[str, Any]) -> dict[str, Any]:
    if state["status"] not in {"paused", "interrupted"}:
        raise EvidenceError("invalid_state", f"Cannot resume cycle in status {state['status']}.")
    if _is_exhausted(state):
        state["status"] = "limited"
        _save_state(directory, state)
        return _ok_view(state, directory, budget_exhausted=True)
    state["status"], state["pauseRequested"], state["phase"] = "active", False, "ready"
    state.pop("error", None)
    _save_state(directory, state)
    receipts = _lookup_requests(project, state.get("requests", []))
    run_records = _cycle_run_records(project, receipts)
    apparatus_diag = _cycle_apparatus_diagnostics(project, run_records, check_current=True)
    extra_resume: dict[str, Any] = {"requests": receipts, **_workflow_launch_fields(state)}
    if apparatus_diag is not None:
        extra_resume["apparatus_diagnostics"] = apparatus_diag
    return _ok_view(state, directory, **extra_resume)


def _sync_cycle_requests(service: EvidenceService, state: dict[str, Any]) -> list[str]:
    by_key = _index_runs_by_key(service)
    prefix = f"{state['id']}-"
    existing = {
        item["key"]: dict(item)
        for item in state.get("requests", [])
        if isinstance(item, dict) and isinstance(item.get("key"), str) and item["key"]
    }
    for key, entry in existing.items():
        if not entry.get("runId") and isinstance(by_key.get(key), str):
            entry["runId"] = by_key[key]
    for key, rid in by_key.items():
        if key.startswith(prefix):
            existing.setdefault(key, {"key": key})["runId"] = rid
    tracked_rids = {
        entry["runId"].strip()
        for entry in existing.values()
        if isinstance(entry.get("runId"), str) and entry["runId"].strip()
    }
    extra_rids: list[str] = []
    for entry in _ledger_entries(state):
        for rid in entry.get("runIds") or []:
            if isinstance(rid, str) and rid.strip():
                extra_rids.append(rid.strip())
    inc = state.get("incumbent")
    if isinstance(inc, dict):
        for rid in [inc.get("runId"), *(inc.get("confirmationRunIds") or [])]:
            if isinstance(rid, str) and rid.strip():
                extra_rids.append(rid.strip())
    slead = state.get("screeningLead")
    if isinstance(slead, dict) and isinstance(slead.get("runId"), str) and slead["runId"].strip():
        extra_rids.append(slead["runId"].strip())
    for lead in state.get("diagnosticLeads") or []:
        if isinstance(lead, dict) and isinstance(lead.get("runId"), str) and lead["runId"].strip():
            extra_rids.append(lead["runId"].strip())
    for clean_rid in dict.fromkeys(extra_rids):
        if clean_rid in tracked_rids:
            continue
        try:
            rec = service.state.read_run(clean_rid)
        except EvidenceError:
            continue
        k = rec.get("idempotency_key")
        key = k if (isinstance(k, str) and k.startswith(prefix)) else f"{prefix}run-{clean_rid}"
        existing.setdefault(key, {"key": key})["runId"] = clean_rid
        tracked_rids.add(clean_rid)
    state["requests"] = list(existing.values())
    state["launches"] = max(int(state.get("launches", 0) or 0), len(state["requests"]))
    return list(
        dict.fromkeys(
            item["runId"].strip()
            for item in state["requests"]
            if isinstance(item.get("runId"), str) and item["runId"].strip()
        )
    )


def _action_stop(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    was_terminal = state["status"] in TERMINAL_CYCLE_STATUSES
    service = EvidenceService(project)
    run_ids = _sync_cycle_requests(service, state)
    stop_results: list[dict[str, Any]] = []
    for rid in run_ids:
        try:
            stop_results.append({"run_id": rid, "result": service.stop(rid)})
        except Exception as exc:
            stop_results.append({"run_id": rid, "error": redact_text(str(exc))[:200]})
    if was_terminal:
        state["phase"], state["workflow_managed"] = "ready", False
    else:
        state["status"], state["phase"], state["workflow_managed"] = "stopped", "ready", False
        if args.get("reason"):
            state["error"] = args["reason"]
        report = _safe_path(directory, "report.md")
        if not report.exists():
            reason = args.get("reason") or "Stopped by user request."
            _atomic_write(report, f"# Research Cycle {state['id']}\n\nStatus: stopped\n\n{reason}\n")
            state["result"] = "report.md"
    _save_state(directory, state)
    return _ok_view(state, directory, stop_receipts=stop_results)


def _action_finish(project: str, directory: Path, state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    if state["status"] in TERMINAL_CYCLE_STATUSES:
        raise EvidenceError("invalid_state", f"Cannot finish cycle {state['id']} in terminal status {state['status']}.")
    if "contract" in args:
        raise EvidenceError("invalid_arguments", "contract is frozen at action=start and cannot be modified later.")
    summary = (args.get("summary") or "").strip()
    if not summary:
        raise EvidenceError("invalid_arguments", "action=finish requires a non-empty summary.")
    finish_round = int(state["round"])
    _, prev_incumbent = _apply_prior_round_updates(
        project,
        directory,
        state,
        args,
        target_round=finish_round,
        scope_status=args.get("scope_status"),
        direction=args.get("direction"),
        save_ledger=True,
    )
    service = EvidenceService(project)
    _sync_cycle_requests(service, state)
    receipts = _lookup_requests(project, state.get("requests", []))
    active_rids = list(
        dict.fromkeys(
            r["run_id"].strip()
            for r in receipts
            if isinstance(r.get("run_id"), str)
            and r["run_id"].strip()
            and r.get("run_status") not in TERMINAL_RUN_STATUSES
        )
    )
    stop_results: list[dict[str, Any]] = []
    if active_rids:
        for rid in active_rids:
            try:
                stop_results.append({"run_id": rid, "result": service.stop(rid)})
            except Exception as exc:
                stop_results.append({"run_id": rid, "error": redact_text(str(exc))[:200]})
        receipts = _lookup_requests(project, state.get("requests", []))
    promotion_diag: dict[str, Any] | None = None
    if prev_incumbent is not None:
        run_records = _cycle_run_records(project, receipts, _collect_record_run_ids(args))
        promotion_diag = _cycle_promotion_diagnostics(project, prev_incumbent, state.get("incumbent"), run_records)
        if _attach_round_promotion_diag(state, finish_round, promotion_diag):
            _save_ledger(directory, state)
    state["status"], state["phase"], state["workflow_managed"] = "completed", "ready", False
    lines = [f"# Research Cycle {state['id']} Report", "", summary]
    contract_lines = _render_contract_lines(state.get("contract"))
    if contract_lines:
        lines.extend(["", *contract_lines])
    if state.get("incumbent"):
        lines.extend(["", "## Final Incumbent", "", f"```json\n{json.dumps(state['incumbent'], indent=2, ensure_ascii=False)}\n```"])
    if state.get("diagnosticLeads"):
        lines.extend(["", "## Diagnostic Leads (Non-Incumbent)", "", f"```json\n{json.dumps(state['diagnosticLeads'], indent=2, ensure_ascii=False)}\n```"])
    lines.extend(_format_receipt_lines("Managed Runs", receipts))
    report_text = "\n".join(lines).rstrip() + "\n"
    report_path = _atomic_write(_safe_path(directory, "report.md"), report_text)
    report_sha = hashlib.sha256(report_text.encode("utf-8")).hexdigest()
    rel_cycle_dir = directory.resolve().relative_to(Path(project).resolve()).as_posix()
    rel_report = report_path.resolve().relative_to(Path(project).resolve()).as_posix()
    supporting_receipts: list[dict[str, Any]] = []
    attempt_receipts: list[dict[str, Any]] = []
    unmatched_keys: list[str] = []
    supporting_run_ids: set[str] = set()
    attempt_run_ids: set[str] = set()
    for r in receipts:
        rid = r.get("run_id")
        if not isinstance(rid, str) or not rid.strip():
            key_label = r.get("key")
            unmatched_keys.append(str(key_label) if key_label else "unknown")
            continue
        clean_rid = rid.strip()
        if r.get("run_status") == "completed" and r.get("evidence_status") in {"recorded", "verified"}:
            supporting_receipts.append(r)
            supporting_run_ids.add(clean_rid)
        else:
            attempt_receipts.append(r)
            attempt_run_ids.add(clean_rid)
    valid_run_ids = [r["run_id"].strip() for r in supporting_receipts]
    inc = state.get("incumbent") if isinstance(state.get("incumbent"), dict) else None
    inc_explicit_runs: set[str] = set()
    if inc:
        for cid_run in [inc.get("runId"), *(inc.get("confirmationRunIds") or [])]:
            if isinstance(cid_run, str) and cid_run.strip():
                inc_explicit_runs.add(cid_run.strip())
    entries = _ledger_entries(state)
    claim_entries: list[dict[str, Any]] = []
    all_claim_runs: list[str] = list(valid_run_ids)
    for entry in entries:
        rnum = entry.get("round")
        matched_runs = [
            r.strip()
            for r in (entry.get("runIds") or [])
            if isinstance(r, str) and r.strip() and (r.strip() not in attempt_run_ids or r.strip() in inc_explicit_runs)
        ]
        if inc and inc.get("round") == rnum:
            for cid_run in [inc.get("runId"), *(inc.get("confirmationRunIds") or [])]:
                if isinstance(cid_run, str) and cid_run.strip():
                    matched_runs.append(cid_run.strip())
        if not matched_runs and isinstance(rnum, int):
            r_prefixes = (f"{state['id']}-r{rnum:04d}-", f"{state['id']}-r{rnum}-")
            for rec_item in supporting_receipts:
                k, rid = rec_item.get("key"), rec_item.get("run_id")
                if isinstance(k, str) and k.startswith(r_prefixes) and isinstance(rid, str) and rid.strip():
                    matched_runs.append(rid.strip())
        matched_runs = list(dict.fromkeys(matched_runs))
        all_claim_runs.extend(matched_runs)
        round_result = entry.get("result")
        round_location = (
            f"{rel_cycle_dir}/{round_result.strip()}"
            if isinstance(round_result, str) and round_result.strip()
            else f"{rel_cycle_dir}/ledger.md"
        )
        claim_item: dict[str, Any] = {
            "claim_id": f"R{rnum}",
            "location": round_location,
            "statement": entry.get("summary") or "",
            "direction": entry.get("direction"),
            "intent": entry.get("intent"),
            "scope_status": entry.get("scopeStatus") or "original",
            "outcome": entry.get("outcome") or "completed",
            "metric": entry.get("metric"),
            "run_ids": matched_runs,
            "artifact": entry.get("artifact"),
            "result": entry.get("result"),
        }
        if entry.get("keepHashes"):
            claim_item["keep_hashes"] = entry["keepHashes"]
        if entry.get("replayedRunIds"):
            claim_item["replayed_run_ids"] = entry["replayedRunIds"]
        claim_entries.append(claim_item)
    if inc:
        for cid_run in [inc.get("runId"), *(inc.get("confirmationRunIds") or [])]:
            if isinstance(cid_run, str) and cid_run.strip():
                all_claim_runs.append(cid_run.strip())
    final_run_ids = list(dict.fromkeys(all_claim_runs))
    last_entry = entries[-1] if entries else {}
    claim_entries.append({
        "claim_id": "FINAL",
        "location": rel_report,
        "statement": summary.splitlines()[0][:140],
        "direction": last_entry.get("direction"),
        "intent": last_entry.get("intent"),
        "scope_status": last_entry.get("scopeStatus") or "original",
        "outcome": last_entry.get("outcome") or "completed",
        "metric": inc.get("metric") if inc else None,
        "run_ids": final_run_ids,
        "artifact": None,
        "result": rel_report,
    })
    editorial_gaps: list[str] = []
    inc_rid = inc.get("runId").strip() if isinstance(inc, dict) and isinstance(inc.get("runId"), str) else ""
    if inc and not inc_rid:
        editorial_gaps.append("incumbent_missing_managed_run_id")
    elif inc and inc_rid not in supporting_run_ids:
        editorial_gaps.append(f"incumbent_run_not_completed:{inc_rid}")
    if not final_run_ids:
        editorial_gaps.append("no_managed_run_receipts_attached")
    for key_label in dict.fromkeys(unmatched_keys):
        editorial_gaps.append(f"unmatched_request_key:{key_label}")
    claim_map_doc = {
        "schema_version": 1,
        "cycle_id": state["id"],
        "goal": state["goal"],
        "report_path": rel_report,
        "report_sha256": report_sha,
        "incumbent": inc,
        "diagnostic_leads": list(state.get("diagnosticLeads") or []),
        "claims": claim_entries,
        "embedded_run_receipts": supporting_receipts,
        "attempt_receipts": attempt_receipts,
        "editorial_gaps": editorial_gaps,
    }
    claim_map_path = _atomic_write(
        _safe_path(directory, "claim-map.json"),
        json.dumps(claim_map_doc, indent=2, ensure_ascii=False) + "\n",
    )
    claim_map_verification = _verify_claim_map(project, claim_map_path)
    state["result"] = "report.md"
    _save_state(directory, state)
    extra_finish: dict[str, Any] = {
        "report_path": str(report_path),
        "claim_map_path": str(claim_map_path),
        "claim_map_verification": claim_map_verification,
        "requests": receipts,
    }
    if promotion_diag is not None:
        extra_finish["promotion_diagnostics"] = promotion_diag
    if stop_results:
        extra_finish["stop_receipts"] = stop_results
    return _ok_view(state, directory, **extra_finish)


def call_research_cycle(args: dict[str, Any]) -> dict[str, Any]:
    error = next(_VALIDATOR.iter_errors(args), None)
    if error:
        return {"ok": False, "error_type": "invalid_arguments", "error": f"Invalid tool arguments ({error.validator})."}

    project, action = args["project"], args["action"]
    try:
        if action not in {"prepare_round", "begin_execution", "record_round", "stage_clean_reset"} and ("clean_reset" in args or "stretch_target" in args):
            raise EvidenceError(
                "invalid_arguments",
                "clean_reset and stretch_target are only supported for prepare_round, begin_execution, stage_clean_reset, and record_round.",
            )
        if action != "set_workflow_managed" and "workflow_managed" in args:
            raise EvidenceError(
                "invalid_arguments",
                "workflow_managed is only supported for set_workflow_managed.",
            )
        if action not in {"begin_execution", "finish"} and "prev_outcome" in args:
            raise EvidenceError(
                "invalid_arguments",
                "prev_outcome is only supported for begin_execution and finish.",
            )
        if action == "start":
            return _action_start(project, args)
        if action == "status":
            return _action_status(project, args)
        cycle_id = args.get("cycle_id")
        if not cycle_id:
            raise EvidenceError("invalid_arguments", f"action={action} requires cycle_id.")
        canonical, directory = _cycle_dir(project, cycle_id)
        with _cycle_lock(directory):
            state = _read_cycle_state(canonical, directory, cycle_id)
            handlers = {
                "prepare_round": lambda: _action_prepare_round(project, directory, state, args),
                "begin_execution": lambda: _action_begin_execution(project, directory, state, args),
                "stage_clean_reset": lambda: _action_stage_clean_reset(project, directory, state, args),
                "set_workflow_managed": lambda: _action_set_workflow_managed(directory, state, args),
                "record_round": lambda: _action_record_round(project, directory, state, args),
                "pause": lambda: _action_pause(directory, state, args),
                "resume": lambda: _action_resume(project, directory, state),
                "stop": lambda: _action_stop(project, directory, state, args),
                "finish": lambda: _action_finish(project, directory, state, args),
            }
            handler = handlers.get(action)
            if handler is None:
                raise EvidenceError("invalid_arguments", f"Unsupported action: {action}")
            return handler()
    except EvidenceError as exc:
        return {"ok": False, "error_type": exc.kind, "error": redact_text(str(exc))[:240]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"ok": False, "error_type": "state_error", "error": redact_text(str(exc))[:240]}
