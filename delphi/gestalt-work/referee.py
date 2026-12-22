"""Two-Gate qualitative plateau referee and mechanical stall headroom for Gestalt-Work.

Modeled on nanoclimb's budget-redacted Two-Gate plateau referee (`referee.rs` & `cost.rs`):
- Redacts USD amounts and budget tokens from all activity/evaluation snippets.
- Scales referee wait headroom mechanically with consecutive stalls while keeping the
  qualitative `plateau_score` threshold fixed at `80`.
- Triggers `should_reset=True` strictly when `decision == "RESET"` AND
  `plateau_score >= threshold`, failing safely to `"CONTINUE"` on malformed outputs.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any


__all__ = [
    "DEFAULT_PLATEAU_THRESHOLD",
    "DEFAULT_REFEREE_INTERVAL_SECONDS",
    "STALL_HEADROOM_STEP_FRACTION",
    "MAX_STALL_HEADROOM_STEPS",
    "REFEREE_VERDICT_SCHEMA",
    "sanitize_snippet",
    "sanitize_diff_text",
    "min_headroom_fraction",
    "min_elapsed_before_referee",
    "extract_json_object",
    "parse_referee_verdict",
    "build_two_gate_referee_prompt",
]

DEFAULT_PLATEAU_THRESHOLD: int = 80
DEFAULT_REFEREE_INTERVAL_SECONDS: int = 720
STALL_HEADROOM_STEP_FRACTION: float = 0.10
MAX_STALL_HEADROOM_STEPS: int = 4

REFEREE_VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "plateau_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "decision": {"type": "string", "enum": ["CONTINUE", "RESET"]},
        "reason": {"type": "string"},
    },
    "required": ["plateau_score", "decision", "reason"],
}

_BUDGET_TOKEN_PREFIXES: tuple[str, ...] = (
    "cost_usd",
    "remaining_usd",
    "budget.reached",
)
_BUDGET_TOKEN_RE = re.compile(
    r"\b(?:"
    + "|".join(re.escape(prefix) for prefix in _BUDGET_TOKEN_PREFIXES)
    + r")\S*(?:[ \t]*[:=][ \t]*\$?[0-9][0-9,_]*(?:\.[0-9]+)?)?",
    re.IGNORECASE,
)
_USD_AMOUNT_RE = re.compile(r"\$[0-9][0-9,_]*(?:\.[0-9]+)?")
_LEADING_WRAPPER_CHARS = "([{\"'`"
_MAX_REASON_CHARS = 220


def sanitize_diff_text(raw: str, max_chars: int = 2000) -> str:
    """Redact USD amounts and budget tokens while preserving newlines and indentation."""
    text = str(raw) if raw is not None else ""
    out = _BUDGET_TOKEN_RE.sub("[REDACTED_BUDGET]", text)
    out = _USD_AMOUNT_RE.sub("[REDACTED_USD]", out)
    limit = int(max_chars)
    if limit <= 0:
        return ""
    if len(out) <= limit:
        return out
    suffix = "\n... (diff truncated)"
    if limit <= len(suffix):
        return out[:limit]
    return out[: limit - len(suffix)] + suffix


def sanitize_snippet(raw: str, max_chars: int = 280) -> str:
    """Collapse whitespace, redact USD/budget tokens, and truncate cleanly to `max_chars`."""
    text = str(raw) if raw is not None else ""
    tokens = text.split()
    cleaned_tokens: list[str] = []
    for token in tokens:
        stripped = token.lstrip(_LEADING_WRAPPER_CHARS)
        lower = stripped.lower()
        if len(stripped) >= 2 and stripped[0] == "$" and stripped[1].isascii() and stripped[1].isdigit():
            cleaned_tokens.append("[REDACTED_USD]")
        elif any(lower.startswith(prefix) for prefix in _BUDGET_TOKEN_PREFIXES):
            cleaned_tokens.append("[REDACTED_BUDGET]")
        else:
            cleaned_tokens.append(token)

    cleaned = " ".join(cleaned_tokens)
    limit = int(max_chars)
    if limit <= 0:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    return cleaned[: limit - 3].rstrip() + "..."


def min_headroom_fraction(consecutive_stalls: int) -> float:
    """Return mechanical stall headroom floor: 0.0 -> 0.1 -> 0.2 -> 0.3 -> 0.4 (capped at 4)."""
    steps = min(max(int(consecutive_stalls), 0), MAX_STALL_HEADROOM_STEPS)
    return round(steps * STALL_HEADROOM_STEP_FRACTION, 10)


def min_elapsed_before_referee(base_interval_seconds: float, consecutive_stalls: int) -> float:
    """Scale first referee wall-clock floor monotonically with consecutive stalls (1.0x..3.0x)."""
    base = max(0.0, float(base_interval_seconds))
    steps = min(max(int(consecutive_stalls), 0), MAX_STALL_HEADROOM_STEPS)
    return base * (1.0 + 0.5 * steps)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract the rightmost valid outer JSON object embedded in `text`, or None."""
    if not isinstance(text, str) or "{" not in text:
        return None

    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            direct = json.loads(stripped)
            if isinstance(direct, dict):
                return direct
        except ValueError:
            pass

    decoder = json.JSONDecoder()
    outer_objects: list[dict[str, Any]] = []
    covered_until = 0
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("{", idx)
        if start == -1:
            break
        if start < covered_until:
            idx = covered_until
            continue
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            idx = start + 1
            continue
        if isinstance(obj, dict):
            outer_objects.append(obj)
            covered_until = end
            idx = end
        else:
            idx = start + 1

    if outer_objects:
        return outer_objects[-1]

    # Fallback right-to-left brace pair scan matching nanoclimb's referee.rs.
    starts = [pos for pos, ch in enumerate(text) if ch == "{"]
    ends = [pos for pos, ch in enumerate(text) if ch == "}"]
    for start in reversed(starts):
        for end in reversed(ends):
            if end <= start:
                break
            try:
                parsed = json.loads(text[start : end + 1])
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def _default_verdict(threshold: int, reason: str) -> dict[str, Any]:
    return {
        "plateau_score": 50,
        "threshold": threshold,
        "decision": "CONTINUE",
        "should_reset": False,
        "reason": sanitize_snippet(reason, _MAX_REASON_CHARS),
    }


def parse_referee_verdict(
    raw: Any,
    *,
    threshold: int = DEFAULT_PLATEAU_THRESHOLD,
) -> dict[str, Any]:
    """Parse a referee dict or text payload into a normalized fail-closed verdict."""
    threshold_val = int(threshold)

    if isinstance(raw, dict):
        data: dict[str, Any] | None = raw
    elif isinstance(raw, str):
        data = extract_json_object(raw)
        if data is None:
            return _default_verdict(
                threshold_val,
                "referee response had no JSON payload; defaulting to CONTINUE",
            )
    else:
        return _default_verdict(
            threshold_val,
            "referee response had unsupported type; defaulting to CONTINUE",
        )

    raw_score = data.get("plateau_score", 50)
    if isinstance(raw_score, bool):
        return _default_verdict(
            threshold_val,
            "referee plateau_score had invalid boolean type; defaulting to CONTINUE",
        )
    try:
        numeric_score = float(raw_score)
    except (TypeError, ValueError):
        return _default_verdict(
            threshold_val,
            "referee plateau_score was non-numeric; defaulting to CONTINUE",
        )
    if not math.isfinite(numeric_score):
        return _default_verdict(
            threshold_val,
            "referee plateau_score was non-finite; defaulting to CONTINUE",
        )
    score = max(0, min(100, int(round(numeric_score))))

    raw_decision = data.get("decision", "CONTINUE")
    is_reset = isinstance(raw_decision, str) and raw_decision.strip().upper() == "RESET"
    decision = "RESET" if is_reset else "CONTINUE"
    should_reset = is_reset and score >= threshold_val

    raw_reason = data.get("reason", "")
    reason_text = raw_reason if isinstance(raw_reason, str) else ""
    reason = sanitize_snippet(reason_text, _MAX_REASON_CHARS) or (
        "both plateau gates satisfied" if should_reset else "continuing active work"
    )

    return {
        "plateau_score": score,
        "threshold": threshold_val,
        "decision": decision,
        "should_reset": should_reset,
        "reason": reason,
    }


def _sanitize_multiline(raw: str, *, max_line_chars: int = 280, max_lines: int = 60) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    lines = [
        sanitize_snippet(line, max_chars=max_line_chars)
        for line in raw.splitlines()
        if line.strip()
    ]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    if len(lines) > max_lines:
        return "\n".join(["... (earlier lines omitted)", *lines[-max_lines:]])
    return "\n".join(lines)


def _format_elapsed_minutes(seconds: float) -> str:
    return f"{max(0.0, float(seconds)) / 60.0:.1f}m"


def build_two_gate_referee_prompt(
    *,
    mode: str,
    goal: str,
    elapsed_seconds: float,
    activity_digest: str,
    eval_summary: str = "",
    consecutive_stalls: int = 0,
    code_diff: str = "",
) -> str:
    """Build a budget-redacted Two-Gate qualitative plateau referee prompt."""
    normalized_mode = (mode or "hard").strip().lower()
    is_relay = normalized_mode == "relay_climb"

    clean_goal = sanitize_snippet(goal, max_chars=400) or "(unspecified goal)"
    elapsed_str = _format_elapsed_minutes(elapsed_seconds)
    clean_eval = _sanitize_multiline(eval_summary, max_line_chars=280, max_lines=32)
    clean_activity = _sanitize_multiline(activity_digest, max_line_chars=280, max_lines=60) or "(no activity recorded yet)"

    if is_relay:
        session_noun = "autonomous optimization session"
        reset_desc = "restart with a clean context from its best verified solution"
        gate_1 = (
            "1. Beyond initial exploration: The worker has already completed full "
            "build-and-test work beyond an initial probe or its very first prototype, "
            "so it has had a fair chance to explore and pivot."
        )
        gate_2 = (
            "2. Locked into local tuning: The worker is no longer writing or debugging "
            "new core structural/algorithmic mechanisms, and is instead repeating parameter "
            "or seed sweeps, background hill-climbing polls, tiny constant tweaks, or "
            "failed minor variants around a frozen approach."
        )
        continue_bias = (
            "Active new structural or feature code in the latest steps, an initial parameter "
            "fit for a newly added feature, or steady incremental `[NEW BEST]` gains from new "
            "mechanisms all count as genuine progress (`\"CONTINUE\"`) — evaluation speed and "
            "step sizes vary widely across tasks, so do not reset merely because elapsed "
            "wall-clock time is long or recent numeric gains are small. Because premature "
            "resets are much more damaging than continuing a bit longer, choose `\"CONTINUE\"` "
            "whenever there is reasonable doubt."
        )
    else:
        session_noun = "autonomous collaborative worker generation"
        reset_desc = "rotate to a fresh worker generation from the latest verified integration state"
        gate_1 = (
            "1. Beyond initial exploration: The worker has already completed initial codebase "
            "inspection, setup, and build-and-test calibration beyond an initial probe or its "
            "very first prototype, so it has had a fair chance to make progress and pivot."
        )
        gate_2 = (
            "2. Locked into local tuning or spinning: The worker is no longer writing or "
            "debugging new structural code or advancing claimed board tasks, and is instead "
            "repeating failed verify/test retries, tiny speculative edits on a frozen broken "
            "approach, repetitive minor variants, or idle polling without merged commits or "
            "completed tasks."
        )
        continue_bias = (
            "Active new structural work, debugging a newly implemented mechanism, initial "
            "build-and-test calibration, or steady merged-commit and task-completion progress "
            "all count as genuine progress (`\"CONTINUE\"`) — build and test speeds vary widely "
            "across repositories, so do not reset merely because elapsed wall-clock time is "
            "long or a complex slice is still in progress. Because premature resets are much "
            "more damaging than continuing a bit longer, choose `\"CONTINUE\"` whenever there "
            "is reasonable doubt."
        )

    stall_note = ""
    if int(consecutive_stalls) > 0:
        stall_note = (
            "\n\nNote: Recent fresh restarts have not yet produced a verified breakthrough, "
            "so be especially conservative and choose `\"CONTINUE\"` if genuine structural "
            "exploration or debugging is underway."
        )

    sections = [
        (
            f"Decide whether this {session_noun} should CONTINUE or RESET ({reset_desc}).\n\n"
            'Recommend `"decision": "RESET"` ONLY when BOTH gates are clearly true from the '
            "session history:\n"
            f"{gate_1}\n"
            f"{gate_2}\n\n"
            f"{continue_bias}{stall_note}\n\n"
            "Respond with ONLY valid JSON matching this schema (no markdown fences, no extra text):\n"
            '{"plateau_score": <int 0..100, certainty that both gates hold>, '
            '"decision": "CONTINUE" | "RESET", "reason": "<one concise sentence>"}'
        ),
        (
            "=== TASK SUMMARY ===\n"
            f"Mode: {normalized_mode}\n"
            f"Goal: {clean_goal}\n"
            f"Elapsed wall-clock: {elapsed_str}"
        ),
    ]
    if clean_eval:
        sections.append(f"=== EVALUATION / PROGRESS SUMMARY ===\n{clean_eval}")
    sections.append(f"=== RECENT ACTIVITY DIGEST ===\n{clean_activity}")
    if isinstance(code_diff, str) and code_diff.strip():
        clean_diff = sanitize_diff_text(code_diff, max_chars=2000)
        if clean_diff.strip():
            sections.append(f"=== CODE DIFF SUMMARY ===\n{clean_diff}")
    return "\n\n".join(sections)
