"""Deterministic evidence verification for Gestalt-Work publications.

Rejects empty or placeholder evidence phrases without executing user commands.
Modeled on Agensh board-service/verifier.py.
"""
from __future__ import annotations

import re

INVALID_EVIDENCE_PHRASES: tuple[str, ...] = (
    "tbd",
    "pending",
    "not verified",
    "unverified",
    "should work",
    "should pass",
    "looks right",
    "looks correct",
    "seems to work",
    "to be verified",
    "will verify",
    "n/a",
)

_NONE_TOKENS = frozenset({"", "none", "(none)", "-", "—"})

_EVIDENCE_FIELD_RE = re.compile(
    r"(?:^|[\s|;,])evidence\s*[:=]\s*([^|\n]*)",
    re.IGNORECASE,
)

_PHRASE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        phrase,
        re.compile(
            (
                rf"(?<![a-z0-9_/]){re.escape(phrase)}(?![a-z0-9_/])"
                if "/" in phrase
                else rf"(?<![a-z0-9_]){re.escape(phrase)}(?![a-z0-9_])"
            ),
            re.IGNORECASE,
        ),
    )
    for phrase in INVALID_EVIDENCE_PHRASES
)


def extract_evidence_field(text: str) -> str | None:
    """Return the trimmed value of an inline `evidence=` or `evidence:` clause, if present."""
    if not isinstance(text, str):
        return None
    match = _EVIDENCE_FIELD_RE.search(text)
    if not match:
        return None
    return match.group(1).strip()


def find_placeholder_evidence(text: str | None) -> str | None:
    """Return the matched placeholder reason/phrase if text lacks real evidence, else None."""
    if text is None or not isinstance(text, str):
        return "missing"
    norm = " ".join(text.strip().lower().split())
    if norm in _NONE_TOKENS:
        return "empty"
    for phrase in INVALID_EVIDENCE_PHRASES:
        if norm == phrase:
            return phrase
        if norm.startswith(phrase):
            tail = norm[len(phrase):]
            if not tail or not tail[0].isalpha():
                return phrase
    for phrase, pattern in _PHRASE_PATTERNS:
        if pattern.search(norm):
            return phrase
    return None


def is_invalid_evidence(text: str | None) -> bool:
    """Return True when text is missing, empty, or contains a placeholder evidence phrase."""
    return find_placeholder_evidence(text) is not None


def check_publication(
    kind: str,
    summary: str,
    *,
    evidence: str | None = None,
    mode: str = "hard",
    op: str | None = None,
) -> tuple[bool, str]:
    """Deterministically validate publication evidence.

    - SUGGESTION always requires non-empty, non-placeholder evidence in `evidence`
      or an inline `evidence=` / `evidence:` clause in `summary`, plus a non-placeholder summary.
    - In mode='hard', DONE (`op='done'` or `kind='DONE'`) rejects placeholder phrases
      in `summary` (and in any explicit/inline evidence).
    """
    norm_kind = str(kind or "").strip().upper()
    norm_op = str(op or "").strip().lower()
    summary_text = summary if isinstance(summary, str) else ""

    if norm_kind == "SUGGESTION":
        if evidence is not None:
            bad = find_placeholder_evidence(evidence)
            if bad:
                return (
                    False,
                    f"SUGGESTION evidence rejected ({bad}); provide concrete observed evidence",
                )
        else:
            embedded = extract_evidence_field(summary_text)
            if embedded is None:
                return (
                    False,
                    "SUGGESTION requires concrete evidence (pass non-empty 'evidence' "
                    "or include 'evidence=' / 'evidence:' in summary)",
                )
            bad = find_placeholder_evidence(embedded)
            if bad:
                return (
                    False,
                    f"SUGGESTION evidence rejected ({bad}); provide concrete observed evidence",
                )
        bad_summary = find_placeholder_evidence(summary_text)
        if bad_summary:
            return (
                False,
                f"SUGGESTION summary rejected ({bad_summary}); remove placeholder claims",
            )
        return True, "ok"

    if mode == "hard" and (norm_op == "done" or norm_kind == "DONE"):
        bad_summary = find_placeholder_evidence(summary_text)
        if bad_summary:
            return (
                False,
                f"DONE summary rejected ({bad_summary}); include concrete observed verification evidence",
            )
        embedded = extract_evidence_field(summary_text)
        if embedded is not None:
            bad_embedded = find_placeholder_evidence(embedded)
            if bad_embedded:
                return (
                    False,
                    f"DONE evidence rejected ({bad_embedded}); include concrete observed verification evidence",
                )
        if evidence is not None:
            bad_evidence = find_placeholder_evidence(evidence)
            if bad_evidence:
                return (
                    False,
                    f"DONE evidence rejected ({bad_evidence}); include concrete observed verification evidence",
                )
        return True, "ok"

    return True, "ok"


def verify_publication(
    kind: str,
    summary: str,
    *,
    evidence: str | None = None,
    mode: str = "hard",
    op: str | None = None,
) -> None:
    """Validate publication evidence, raising ValueError on rejection."""
    ok, reason = check_publication(kind, summary, evidence=evidence, mode=mode, op=op)
    if not ok:
        raise ValueError(reason)
