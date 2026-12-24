#!/usr/bin/env python3
"""Sequential batch PDF parser wrapping sibling read_paper.py with default VRAM policy."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import uuid4


def _collect_sources(raw_sources: list[str]) -> list[str]:
    collected: list[str] = []
    seen: set[str] = set()
    for raw in raw_sources:
        if raw.startswith(("http://", "https://")):
            if raw not in seen:
                seen.add(raw)
                collected.append(raw)
            continue
        path = Path(raw).expanduser().resolve()
        if path.is_dir():
            pdfs = sorted(
                (p for p in path.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"),
                key=lambda p: str(p).lower(),
            )
            for pdf in pdfs:
                key = str(pdf)
                if key not in seen:
                    seen.add(key)
                    collected.append(key)
        else:
            key = str(path)
            if key not in seen:
                seen.add(key)
                collected.append(key)
    return collected


def _extract_json_object(text: str) -> dict[str, Any] | None:
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start = stripped.rfind("{")
    while start != -1:
        try:
            parsed = json.loads(stripped[start:])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        start = stripped.rfind("{", 0, start)
    return None


def _source_stem(source: str) -> str:
    if source.startswith(("http://", "https://")):
        tail = source.rstrip("/").split("?")[0].rsplit("/", 1)[-1]
        return tail[:-4] if tail.lower().endswith(".pdf") else (tail or "remote_paper")
    return Path(source).stem


def _resolve_out_dir(source: str, out_root: Path | None, used_dirs: set[Path]) -> Path | None:
    if out_root is None:
        return None
    base = out_root / _source_stem(source)
    candidate = base
    suffix = 2
    while candidate in used_dirs:
        candidate = out_root / f"{base.name}_{suffix}"
        suffix += 1
    used_dirs.add(candidate)
    return candidate


def _compact_entry(source: str, meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": str(meta.get("source") or source),
        "status": str(meta.get("status") or "UNKNOWN"),
        "paper_md": meta.get("markdown_path"),
        "device_used": meta.get("device_used"),
        "page_count": meta.get("page_count"),
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", help="One or more PDF files, directories containing PDFs, or http(s) URLs.")
    parser.add_argument("--out-root", type=Path, default=None, help="Optional root directory for per-paper output folders.")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto", help="Accelerator device passed to read_paper.py (default: auto).")
    parser.add_argument("--max-vram-ratio", type=float, default=None, help="Optional override forwarded to read_paper.py --max-vram-ratio.")
    parser.add_argument("--min-free-vram-gb", type=float, default=None, help="Optional override forwarded to read_paper.py --min-free-vram-gb.")
    parser.add_argument("--pages", type=str, default=None, help="Optional 1-indexed page range forwarded to read_paper.py.")
    parser.add_argument("--formulas", action="store_true", default=False, help="Enable LaTeX formula enrichment.")
    parser.add_argument("--images", action="store_true", default=False, help="Extract figure PNGs.")
    parser.add_argument("--page-images", action="store_true", default=False, help="Render page PNGs.")
    parser.add_argument("--table-mode", choices=["accurate", "fast"], default=None, help="Optional TableFormer mode.")
    parser.add_argument("--ocr", action="store_true", default=False, help="Enable OCR for scanned PDFs.")
    parser.add_argument("--pipeline", choices=["standard", "vlm", "native"], default=None, help="Optional Docling pipeline.")
    parser.add_argument("--threads", type=int, default=None, help="Optional CPU thread count.")
    parser.add_argument("--skip-existing", action="store_true", default=False, help="Reuse existing <out>/metadata.json + paper.md when present.")
    parser.add_argument("--index-out", type=Path, default=None, help="Optional path to write the JSON index file.")
    parser.add_argument("--python", dest="python_bin", default=sys.executable, help="Python interpreter used to run sibling read_paper.py.")
    parser.add_argument(
        "--read-paper-script",
        type=Path,
        default=Path(__file__).resolve().with_name("read_paper.py"),
        help="Path to read_paper.py (defaults to sibling read_paper.py).",
    )
    return parser.parse_args(argv)


def _build_read_cmd(args: argparse.Namespace, source: str, out_dir: Path | None) -> list[str]:
    cmd = [args.python_bin, str(args.read_paper_script), source, "--device", args.device]
    if out_dir is not None:
        cmd.extend(["--out", str(out_dir)])
    if args.max_vram_ratio is not None:
        cmd.extend(["--max-vram-ratio", str(args.max_vram_ratio)])
    if args.min_free_vram_gb is not None:
        cmd.extend(["--min-free-vram-gb", str(args.min_free_vram_gb)])
    if args.pages:
        cmd.extend(["--pages", args.pages])
    if args.formulas:
        cmd.append("--formulas")
    if args.images:
        cmd.append("--images")
    if args.page_images:
        cmd.append("--page-images")
    if args.table_mode:
        cmd.extend(["--table-mode", args.table_mode])
    if args.ocr:
        cmd.append("--ocr")
    if args.pipeline:
        cmd.extend(["--pipeline", args.pipeline])
    if args.threads is not None:
        cmd.extend(["--threads", str(args.threads)])
    return cmd


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    sources = _collect_sources(args.sources)
    if not sources:
        summary = {"ok": False, "error": "No PDF sources found.", "total": 0, "succeeded": 0, "failed": 0, "papers": []}
        print(json.dumps(summary, ensure_ascii=False))
        return 2

    out_root = args.out_root.expanduser().resolve() if args.out_root is not None else None
    used_dirs: set[Path] = set()
    papers: list[dict[str, Any]] = []
    succeeded = 0

    for source in sources:
        out_dir = _resolve_out_dir(source, out_root, used_dirs)
        if args.skip_existing and out_dir is not None:
            meta_file = out_dir / "metadata.json"
            md_file = out_dir / "paper.md"
            if meta_file.is_file() and md_file.is_file():
                try:
                    cached = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(cached, dict) and "FAILURE" not in str(cached.get("status", "")).upper():
                        papers.append(_compact_entry(source, cached))
                        succeeded += 1
                        continue
                except (OSError, ValueError):
                    pass

        cmd = _build_read_cmd(args, source, out_dir)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        meta = _extract_json_object(proc.stdout)
        if meta is None and out_dir is not None and (out_dir / "metadata.json").is_file():
            try:
                loaded = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except (OSError, ValueError):
                meta = None

        if meta is not None:
            entry = _compact_entry(source, meta)
            ok_item = proc.returncode == 0 and "FAILURE" not in entry["status"].upper()
            if ok_item:
                succeeded += 1
            else:
                detail = (proc.stderr or "").strip()
                if detail:
                    entry["error"] = detail[-300:]
            papers.append(entry)
        else:
            detail = (proc.stderr or proc.stdout or f"read_paper.py exited with code {proc.returncode}").strip()
            papers.append(
                {
                    "source": source,
                    "status": "FAILURE",
                    "paper_md": None,
                    "device_used": None,
                    "page_count": None,
                    "error": detail[-300:],
                }
            )

    failed = len(papers) - succeeded
    summary = {
        "ok": failed == 0,
        "total": len(papers),
        "succeeded": succeeded,
        "failed": failed,
        "papers": papers,
    }
    if args.index_out is not None:
        _atomic_write_json(args.index_out.expanduser().resolve(), summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
