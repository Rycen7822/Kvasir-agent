"""Prepare worker output paths and register files after native worker completion."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

try:
    from .schemas import ARTIFACT_TYPES
    from .store import IdeaSparkStore, canonical_json, delivery_file_path, validate_room_id
    from .tools import idea_spark_artifact_create
    from .workflow import TERMINAL_STATUSES
except ImportError:
    from schemas import ARTIFACT_TYPES
    from store import IdeaSparkStore, canonical_json, delivery_file_path, validate_room_id
    from tools import idea_spark_artifact_create
    from workflow import TERMINAL_STATUSES


def prepare_file(args, *, artifact_id: str | None = None) -> dict:
    for field in ("room_id", "agent_id", "title"):
        if not getattr(args, field).strip():
            raise ValueError(f"{field} must be nonempty")
    validate_room_id(args.room_id)
    store = IdeaSparkStore()
    store.initialize()
    if args.artifact_type not in ARTIFACT_TYPES:
        raise ValueError("invalid artifact type")
    with store.connect() as conn:
        room = conn.execute("select status from rooms where room_id = ?", (args.room_id,)).fetchone()
        if not room:
            raise ValueError("unknown room_id")
        if room["status"] in TERMINAL_STATUSES:
            raise ValueError("room is already closed; create a new room")
    artifact_id = artifact_id or "artifact_" + uuid.uuid4().hex
    try:
        validate_room_id(artifact_id)
    except ValueError as exc:
        raise ValueError("invalid delivery identity") from exc
    directory = store.db_path.resolve().parent / "deliveries" / artifact_id
    directory.mkdir(parents=True, exist_ok=True)
    metadata = {key: getattr(args, key) for key in ("role", "phase", "round_id") if getattr(args, key)}
    receipt = {
        "version": 1,
        "db_path": str(store.db_path.resolve()),
        "artifact_id": artifact_id,
        "room_id": args.room_id,
        "artifact_type": args.artifact_type,
        "producer_agent": args.agent_id,
        "title": args.title,
        "file_path": str(directory / "result.md"),
        "content": {"summary": args.summary} if args.summary else {},
        "metadata": metadata,
    }
    receipt_path = directory / "receipt.json"
    if receipt_path.exists():
        if json.loads(receipt_path.read_text(encoding="utf-8")) != receipt:
            raise ValueError("delivery identity already has a different receipt")
    else:
        receipt_path.write_text(canonical_json(receipt) + "\n", encoding="utf-8")
    return {"success": True, "receipt_path": str(receipt_path), **receipt}


_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_DISPLAY_MATH_RE = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]", re.DOTALL)
_INLINE_MATH_RE = re.compile(r"(?<!\$)\$(?!\$|\s)[^$\n]+?(?<!\s)\$(?!\$)|\\\(.+?\\\)")
_HARD_CASE_SIGNAL_RE = re.compile(
    r"\b(?:hard[\s-]?case|failure[\s-]?case|failure\s+mode|counterexample|adversarial|stress[\s-]?test|diagnostic\s+challenge|breaks?\s+(?:the\s+)?baseline|fails?\s+when)\b"
    r"|反例|困难样本|边界失效|失败情形|对抗",
    re.IGNORECASE,
)
_ARXIV_ID_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", re.I)
_DOI_RE = re.compile(r"(?:(?:dx\.)?doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s<>\"'`)\]]+)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"'`)\]]+", re.I)
_HF_URI_RE = re.compile(r"hf://[^\s<>\"'`)\]]+", re.I)
_TRAILING_PUNCT = ".,;:)]}>\"'"


def canonicalize_source(raw: str) -> str:
    cleaned = raw.strip().rstrip(_TRAILING_PUNCT)
    if not cleaned:
        return ""
    m = _ARXIV_ID_RE.search(cleaned)
    if m:
        return f"arxiv:{m.group(1)}"
    m = _DOI_RE.search(cleaned)
    if m:
        return f"doi:{m.group(1).rstrip(_TRAILING_PUNCT).lower()}"
    if cleaned.lower().startswith(("http://", "https://")):
        parts = urlsplit(cleaned)
        return urlunsplit(("https", parts.netloc.lower(), parts.path.rstrip("/") or "", parts.query, ""))
    if cleaned.lower().startswith("hf://"):
        return cleaned.rstrip("/")
    return re.sub(r"\s+", " ", cleaned)


def source_fingerprint(source: str) -> str:
    return hashlib.sha256(canonicalize_source(source).encode("utf-8")).hexdigest()[:16]


def extract_sources_from_text(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for pattern in (_URL_RE, _ARXIV_ID_RE, _DOI_RE, _HF_URI_RE):
        for match in pattern.finditer(text):
            canon = canonicalize_source(match.group(0))
            if canon and canon not in seen:
                seen.add(canon)
                found.append(canon)
    return found


def room_covered_sources(artifacts: list[dict], *, limit: int = 30) -> dict:
    """Scan collected room artifact files for canonical primary sources (bounded negative-manifest index)."""
    by_source: dict[str, dict] = {}
    for row in artifacts:
        if row.get("artifact_type") not in {"PriorArtEvidence", "IdeaCard", "MetaReview", "GapAnalysis"}:
            continue
        fp = row.get("file_path")
        if not fp:
            continue
        path = Path(fp)
        if not path.is_file() or path.stat().st_size > 1_000_000:
            continue
        try:
            body = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for src in extract_sources_from_text(body):
            entry = by_source.setdefault(src, {
                "source": src,
                "fingerprint": source_fingerprint(src),
                "artifact_ids": [],
            })
            if row["artifact_id"] not in entry["artifact_ids"]:
                entry["artifact_ids"].append(row["artifact_id"])
    ordered = sorted(by_source.values(), key=lambda x: (-len(x["artifact_ids"]), x["source"]))
    items = [
        {"source": x["source"], "fingerprint": x["fingerprint"], "artifact_count": len(x["artifact_ids"])}
        for x in ordered[:limit]
    ]
    return {"total": len(ordered), "items": items}


def _ideacard_bloat_metrics(text: str) -> dict:
    """Advisory Stage-1 IdeaCard size/equation/hard-case telemetry (never rejects receipts)."""
    stripped = _FENCED_CODE_RE.sub("", text)
    display_eqs = len(_DISPLAY_MATH_RE.findall(stripped))
    no_display = _DISPLAY_MATH_RE.sub("", stripped)
    inline_math = len(_INLINE_MATH_RE.findall(no_display))
    words = len(re.findall(r"\S+", text))
    has_hard_case = bool(_HARD_CASE_SIGNAL_RE.search(text))
    warnings = []
    if display_eqs > 0:
        warnings.append("stage1_display_equations_detected")
    if words > 750:
        warnings.append("stage1_ideacard_word_count_high")
    diagnostic_notes = [] if has_hard_case else ["stage1_missing_hard_case_challenge"]
    return {
        "word_count": words,
        "char_count": len(text),
        "display_equation_count": display_eqs,
        "inline_math_count": inline_math,
        "has_hard_case_signal": has_hard_case,
        "diagnostic_notes": diagnostic_notes,
        "warnings": warnings,
    }


def collect_files(paths: list[str]) -> dict:
    """Each receipt is independent so one missing worker cannot lose other results."""
    results = []
    store_db = IdeaSparkStore().db_path.resolve()
    db_path = str(store_db)
    for name in paths:
        result = {"receipt_path": str(name)}
        try:
            receipt_path = Path(name).resolve()
            result["receipt_path"] = str(receipt_path)
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            if not isinstance(receipt, dict) or receipt.get("version") != 1:
                raise ValueError("unsupported delivery receipt")
            if receipt.get("db_path") != db_path:
                raise ValueError("receipt belongs to a different Delphi project")
            for field in ("artifact_id", "room_id", "artifact_type", "producer_agent", "file_path"):
                if not isinstance(receipt.get(field), str) or not receipt[field].strip():
                    raise ValueError(f"receipt missing {field}")
            validate_room_id(receipt["room_id"])
            resolved_path = delivery_file_path(store_db, receipt["artifact_id"], receipt["file_path"])
            payload = dict(receipt)
            payload["file_path"] = str(resolved_path)
            bloat_metrics = None
            if receipt.get("artifact_type") == "IdeaCard":
                bloat_metrics = _ideacard_bloat_metrics(resolved_path.read_text(encoding="utf-8", errors="replace"))
                content = dict(receipt.get("content") or {}) if isinstance(receipt.get("content"), dict) else {}
                content["bloat_metrics"] = bloat_metrics
                payload["content"] = content
            result.update(json.loads(idea_spark_artifact_create(payload)))
            if bloat_metrics is not None:
                result["bloat_metrics"] = bloat_metrics
        except Exception as exc:
            result.update(success=False, error=str(exc))
        results.append(result)
    return {"success": all(item["success"] for item in results), "deliveries": results}
