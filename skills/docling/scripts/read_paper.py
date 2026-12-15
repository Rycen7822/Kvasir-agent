#!/usr/bin/env python3
"""Academic paper reader powered by an isolated Docling environment.

Converts a local PDF (e.g., under references/<Project>/<arxiv_id>.pdf) or URL into:
  - <out>/paper.md        Structured Markdown with reading order, tables, and formulas
  - <out>/tables/         Per-table Markdown (.md) and CSV (.csv) exports
  - <out>/figures/        Extracted figure PNGs (when --images is enabled)
  - <out>/pages/          Rendered page PNGs (when --page-images is enabled)
  - <out>/metadata.json   Compact metadata summary (TOC, counts, device, elapsed time)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_MAX_VRAM_RATIO = 0.70
DEFAULT_MIN_FREE_VRAM_GB = 10.0


def parse_page_range(spec: str | None) -> tuple[int, int] | None:
    """Parse a 1-indexed page range like '1-4' or '3' into (start, end)."""
    if not spec:
        return None
    cleaned = spec.strip()
    if "-" in cleaned:
        parts = cleaned.split("-", 1)
        if len(parts) != 2 or not parts[0].strip().isdigit() or not parts[1].strip().isdigit():
            raise ValueError(f"Invalid --pages value {spec!r}; expected 'START-END' or 'PAGE' (1-indexed).")
        start, end = int(parts[0].strip()), int(parts[1].strip())
        if start < 1 or end < start:
            raise ValueError(f"Invalid --pages range {spec!r}; start must be >= 1 and end >= start.")
        return (start, end)
    if cleaned.isdigit():
        page = int(cleaned)
        if page < 1:
            raise ValueError(f"Invalid --pages value {spec!r}; page numbers start at 1.")
        return (page, page)
    raise ValueError(f"Invalid --pages value {spec!r}; expected 'START-END' or 'PAGE' (1-indexed).")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _selected_gpu_selector() -> str | None:
    """Resolve the first visible GPU index/UUID from CUDA_VISIBLE_DEVICES, or '0' by default."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is None:
        return "0"
    tokens = [tok.strip() for tok in visible.split(",") if tok.strip()]
    if not tokens or tokens[0] in {"-1", "NoDevFiles"}:
        return None
    return tokens[0]


def _query_gpu_vram_nvidia_smi() -> tuple[str, float, float, float] | None:
    """Query GPU (name, used_gib, total_gib, free_gib) via nvidia-smi without creating a CUDA context."""
    selector = _selected_gpu_selector()
    if selector is None:
        return None
    cmd = [
        "nvidia-smi",
        "-i",
        selector,
        "--query-gpu=name,memory.used,memory.total,memory.free",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 4:
        return None
    try:
        name = parts[0]
        used_gib = float(parts[1]) / 1024.0
        total_gib = float(parts[2]) / 1024.0
        free_gib = float(parts[3]) / 1024.0
    except ValueError:
        return None
    if total_gib <= 0:
        return None
    return name, used_gib, total_gib, free_gib


def _apply_vram_guard(
    req: str,
    used_gib: float,
    total_gib: float,
    free_gib: float,
    max_vram_ratio: float,
    min_free_vram_gb: float,
    warnings: list[str],
    *,
    before_cuda_init: bool,
) -> bool:
    """Return True if --device auto should fall back to CPU; always record a warning when VRAM is busy."""
    used_ratio = (used_gib / total_gib) if total_gib > 0 else 1.0
    if used_ratio < max_vram_ratio and free_gib >= min_free_vram_gb:
        return False
    busy = (
        f"GPU VRAM busy ({used_gib:.1f}/{total_gib:.1f} GiB used, {used_ratio * 100:.0f}%, "
        f"{free_gib:.1f} GiB free; limit <{max_vram_ratio * 100:.0f}% used and >={min_free_vram_gb:.1f} GiB free)"
    )
    if req == "auto":
        suffix = " without initializing CUDA" if before_cuda_init else ""
        warnings.append(f"{busy}; falling back to CPU{suffix}.")
        return True
    warnings.append(f"{busy}; proceeding on CUDA because --device cuda was explicitly requested.")
    return False


def resolve_device(
    requested: str,
    *,
    max_vram_ratio: float = DEFAULT_MAX_VRAM_RATIO,
    min_free_vram_gb: float = DEFAULT_MIN_FREE_VRAM_GB,
) -> tuple[str, str | None, list[str]]:
    """Verify GPU VRAM headroom and CUDA kernel compatibility before selecting GPU."""
    warnings: list[str] = []
    req = requested.lower().strip()
    if req == "cpu":
        return "cpu", None, warnings

    # Check VRAM out-of-process via nvidia-smi first so a busy GPU never gets hit by a CUDA context allocation.
    vram_info = _query_gpu_vram_nvidia_smi()
    if vram_info is not None:
        gpu_name, used_gib, total_gib, free_gib = vram_info
        if _apply_vram_guard(
            req, used_gib, total_gib, free_gib, max_vram_ratio, min_free_vram_gb, warnings, before_cuda_init=True
        ):
            return "cpu", gpu_name, warnings

    try:
        import torch

        if not torch.cuda.is_available():
            if req == "cuda":
                raise RuntimeError("CUDA requested (--device cuda) but torch.cuda.is_available() is False.")
            warnings.append("CUDA unavailable; using CPU.")
            return "cpu", None, warnings

        gpu_name = torch.cuda.get_device_name(0)
        if vram_info is None and hasattr(torch.cuda, "mem_get_info"):
            free_b, total_b = torch.cuda.mem_get_info(0)
            total_gib = total_b / (1024.0**3)
            free_gib = free_b / (1024.0**3)
            if _apply_vram_guard(
                req, max(0.0, total_gib - free_gib), total_gib, free_gib,
                max_vram_ratio, min_free_vram_gb, warnings, before_cuda_init=False,
            ):
                return "cpu", gpu_name, warnings

        x = torch.ones((4, 4), dtype=torch.float32, device="cuda")
        y = (x @ x).sum().item()
        if abs(y - 64.0) > 1e-3:
            raise RuntimeError(f"Unexpected CUDA smoke-op result: {y}")
        return "cuda", gpu_name, warnings
    except Exception as exc:
        if req == "cuda":
            raise RuntimeError(f"CUDA verification failed on this host: {exc}") from exc
        warnings.append(f"CUDA probe failed ({exc}); safely fell back to CPU.")
        return "cpu", None, warnings


def derive_default_out_dir(source: str, cwd: Path | None = None) -> Path:
    """Derive a default output path under .work/docling/ without touching references/."""
    base_root = (cwd if cwd is not None else Path.cwd()).resolve()
    if source.startswith(("http://", "https://")):
        last = source.rstrip("/").split("?")[0].rsplit("/", 1)[-1]
        stem = last[:-4] if last.lower().endswith(".pdf") else (last or "remote_paper")
        return base_root / ".work" / "docling" / stem

    src_path = Path(source).resolve()
    parts = src_path.parts
    if "references" in parts:
        idx = parts.index("references")
        project_root = Path(*parts[:idx]) if idx > 0 else base_root
        work_base = project_root / ".work" / "docling"
        if idx + 1 < len(parts) - 1:
            return work_base / parts[idx + 1] / src_path.stem
        return work_base / src_path.stem
    return base_root / ".work" / "docling" / src_path.stem


def get_item_page(item: Any) -> int | None:
    """Return the first 1-indexed page number from a Docling item's provenance."""
    prov = getattr(item, "prov", None)
    return getattr(prov[0], "page_no", None) if prov and len(prov) > 0 else None


def safe_caption(item: Any, doc: Any) -> str:
    """Extract caption text from a table or picture item if available."""
    caption_fn = getattr(item, "caption_text", None)
    if callable(caption_fn):
        try:
            text = caption_fn(doc)
            if text:
                return " ".join(str(text).split())
        except Exception:
            pass
    return ""


def build_converter(args: argparse.Namespace, device_str: str) -> Any:
    """Construct a configured Docling DocumentConverter."""
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        HeadingHierarchyOptions,
        PdfPipelineOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.document_converter import DocumentConverter, PdfFormatOption

    accel_device = AcceleratorDevice.CUDA if device_str == "cuda" else AcceleratorDevice.CPU
    accel_opts = AcceleratorOptions(device=accel_device, num_threads=args.threads)

    if args.pipeline == "native":
        from docling.datamodel.pipeline_options import NativePdfPipelineOptions
        from docling.document_converter import NativePdfFormatOption

        native_opts = NativePdfPipelineOptions(
            generate_page_images=args.page_images,
            generate_picture_images=args.images,
            images_scale=args.images_scale,
        )
        return DocumentConverter(format_options={InputFormat.PDF: NativePdfFormatOption(pipeline_options=native_opts)})

    if args.pipeline == "vlm":
        from docling.datamodel.pipeline_options import VlmConvertOptions, VlmPipelineOptions
        from docling.pipeline.vlm_pipeline import VlmPipeline

        vlm_kwargs: dict[str, Any] = {
            "accelerator_options": accel_opts,
            "generate_page_images": True,
            "generate_picture_images": args.images,
            "images_scale": args.images_scale,
        }
        if args.vlm_model:
            vlm_kwargs["vlm_options"] = VlmConvertOptions.from_preset(args.vlm_model)
        return DocumentConverter(
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_cls=VlmPipeline, pipeline_options=VlmPipelineOptions(**vlm_kwargs))
            }
        )

    table_mode = TableFormerMode.FAST if args.table_mode == "fast" else TableFormerMode.ACCURATE
    do_ocr = args.ocr or args.force_ocr or args.replace_broken_text_layer
    pdf_kwargs: dict[str, Any] = {
        "do_ocr": do_ocr,
        "do_table_structure": args.tables,
        "table_structure_options": TableStructureOptions(mode=table_mode),
        "do_formula_enrichment": args.formulas,
        "do_code_enrichment": args.code,
        "generate_picture_images": args.images,
        "generate_page_images": args.page_images,
        "images_scale": args.images_scale,
        "accelerator_options": accel_opts,
    }
    if args.headings:
        pdf_kwargs["heading_hierarchy_options"] = HeadingHierarchyOptions(enabled=True)
    if do_ocr:
        from docling.datamodel.pipeline_options import OcrMode, RapidOcrOptions

        ocr_kwargs: dict[str, Any] = {"backend": "torch"}
        if args.force_ocr:
            ocr_kwargs["mode"] = OcrMode.FULL_PAGE
        if args.replace_broken_text_layer:
            ocr_kwargs["replace_broken_text_layer"] = True
        pdf_kwargs["ocr_options"] = RapidOcrOptions(**ocr_kwargs)

    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=PdfPipelineOptions(**pdf_kwargs))})


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert an academic paper PDF/URL with Docling into structured Markdown, tables, figures, and metadata."
    )
    parser.add_argument("source", help="Local PDF path (e.g., references/<Project>/<arxiv_id>.pdf) or http(s) URL.")
    parser.add_argument("--out", "-o", type=Path, default=None, help="Output directory (default: .work/docling/<Project>/<stem>/).")
    parser.add_argument("--pages", type=str, default=None, help="1-indexed page range, e.g. '1-4' or '3'.")
    parser.add_argument("--formulas", action=argparse.BooleanOptionalAction, default=False, help="Enable LaTeX formula enrichment.")
    parser.add_argument("--images", action=argparse.BooleanOptionalAction, default=False, help="Extract figure PNGs into <out>/figures/.")
    parser.add_argument("--page-images", action=argparse.BooleanOptionalAction, default=False, help="Render full page PNGs into <out>/pages/.")
    parser.add_argument("--images-scale", type=float, default=2.0, help="Rasterization scale (2.0 = 144 DPI). Default: 2.0.")
    parser.add_argument("--tables", action=argparse.BooleanOptionalAction, default=True, help="Enable TableFormer extraction and tables/ export.")
    parser.add_argument("--table-mode", choices=["accurate", "fast"], default="accurate", help="TableFormer mode. Default: accurate.")
    parser.add_argument("--code", action=argparse.BooleanOptionalAction, default=False, help="Enable code-block enrichment.")
    parser.add_argument("--headings", action=argparse.BooleanOptionalAction, default=True, help="Recover multi-level heading hierarchy.")
    parser.add_argument("--ocr", action=argparse.BooleanOptionalAction, default=False, help="Enable OCR for scanned PDFs.")
    parser.add_argument("--force-ocr", action="store_true", default=False, help="Force full-page OCR even with an embedded text layer.")
    parser.add_argument("--replace-broken-text-layer", action="store_true", default=False, help="OCR only pages with broken text layers.")
    parser.add_argument("--pipeline", choices=["standard", "vlm", "native"], default="standard", help="Docling PDF pipeline. Default: standard.")
    parser.add_argument("--vlm-model", type=str, default=None, help="Optional VLM preset name when --pipeline vlm.")
    parser.add_argument("--json", dest="save_json", action="store_true", default=False, help="Also save lossless DoclingDocument JSON.")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto", help="Accelerator device. Default: auto.")
    parser.add_argument(
        "--max-vram-ratio",
        type=float,
        default=_env_float("DOCLING_MAX_VRAM_RATIO", DEFAULT_MAX_VRAM_RATIO),
        help="Max GPU VRAM usage ratio [0-1] under --device auto before falling back to CPU. Default: 0.70.",
    )
    parser.add_argument(
        "--min-free-vram-gb",
        type=float,
        default=_env_float("DOCLING_MIN_FREE_VRAM_GB", DEFAULT_MIN_FREE_VRAM_GB),
        help="Minimum free GPU VRAM (GiB) under --device auto before falling back to CPU. Default: 10.0.",
    )
    parser.add_argument("--threads", type=int, default=8, help="CPU thread count. Default: 8.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if not (0.0 < args.max_vram_ratio <= 1.0):
        print(f"Error: --max-vram-ratio must be in (0, 1], got {args.max_vram_ratio}", file=sys.stderr)
        return 2
    if args.min_free_vram_gb < 0.0:
        print(f"Error: --min-free-vram-gb must be >= 0, got {args.min_free_vram_gb}", file=sys.stderr)
        return 2
    page_range = parse_page_range(args.pages)
    if not args.source.startswith(("http://", "https://")) and not Path(args.source).exists():
        print(f"Error: source file does not exist: {args.source}", file=sys.stderr)
        return 2

    out_dir = (args.out if args.out is not None else derive_default_out_dir(args.source)).resolve()
    tables_dir, figures_dir = out_dir / "tables", out_dir / "figures"
    for directory in (out_dir, tables_dir, figures_dir):
        directory.mkdir(parents=True, exist_ok=True)
    if args.page_images:
        (out_dir / "pages").mkdir(parents=True, exist_ok=True)

    device_str, gpu_name, warnings = resolve_device(
        args.device,
        max_vram_ratio=args.max_vram_ratio,
        min_free_vram_gb=args.min_free_vram_gb,
    )
    t0 = time.perf_counter()
    converter = build_converter(args, device_str)

    convert_kwargs: dict[str, Any] = {"raises_on_error": False}
    if page_range is not None:
        convert_kwargs["page_range"] = page_range
    result = converter.convert(args.source, **convert_kwargs)
    doc = result.document
    elapsed = round(time.perf_counter() - t0, 2)

    from docling_core.types.doc import ImageRefMode

    md_path = out_dir / "paper.md"
    doc.save_as_markdown(md_path, image_mode=ImageRefMode.PLACEHOLDER)
    if args.save_json:
        doc.save_as_json(out_dir / "paper.json", image_mode=ImageRefMode.PLACEHOLDER)

    toc: list[dict[str, Any]] = []
    formula_count = 0
    formula_samples: list[str] = []
    for item, level in doc.iterate_items():
        label_obj = getattr(item, "label", None)
        label_name = getattr(label_obj, "name", str(label_obj)) if label_obj is not None else ""
        text = " ".join(str(getattr(item, "text", "")).split())
        if label_name in ("TITLE", "SECTION_HEADER") and text:
            toc.append({"label": label_name, "level": getattr(item, "level", level), "page": get_item_page(item), "text": text})
        elif label_name == "FORMULA":
            formula_count += 1
            if text and len(formula_samples) < 5:
                formula_samples.append(text[:160])

    tables_meta: list[dict[str, Any]] = []
    for idx, table in enumerate(doc.tables, start=1):
        page_no = get_item_page(table)
        page_tag = f"p{page_no:02d}" if isinstance(page_no, int) else "pXX"
        t_md_path, t_csv_path = tables_dir / f"table_{idx:02d}_{page_tag}.md", tables_dir / f"table_{idx:02d}_{page_tag}.csv"
        caption = safe_caption(table, doc)
        prefix = f"<!-- Caption: {caption} -->\n" if caption else ""
        t_md_path.write_text(prefix + table.export_to_markdown(doc=doc) + "\n", encoding="utf-8")

        rows = cols = None
        csv_saved: str | None = None
        try:
            df = table.export_to_dataframe(doc=doc)
            rows, cols = int(df.shape[0]), int(df.shape[1])
            df.to_csv(t_csv_path, index=False)
            csv_saved = str(t_csv_path)
        except Exception as exc:
            warnings.append(f"Table {idx} CSV export skipped: {exc}")
        tables_meta.append(
            {"index": idx, "page": page_no, "caption": caption, "rows": rows, "cols": cols, "md_path": str(t_md_path), "csv_path": csv_saved}
        )

    figures_meta: list[dict[str, Any]] = []
    figure_index_lines = ["# Extracted Figures\n"]
    for idx, pic in enumerate(doc.pictures, start=1):
        page_no = get_item_page(pic)
        page_tag = f"p{page_no:02d}" if isinstance(page_no, int) else "pXX"
        caption = safe_caption(pic, doc)
        img_saved: str | None = None
        if args.images:
            img = pic.get_image(doc)
            if img is not None:
                fig_path = figures_dir / f"fig_{idx:02d}_{page_tag}.png"
                img.save(fig_path)
                img_saved = str(fig_path)
        figures_meta.append({"index": idx, "page": page_no, "caption": caption, "image_path": img_saved})
        if img_saved:
            figure_index_lines.append(
                f"- **Figure {idx}** (page {page_no}): `{Path(img_saved).name}`" + (f" — {caption}" if caption else "")
            )
    if args.images and len(figure_index_lines) > 1:
        (figures_dir / "index.md").write_text("\n".join(figure_index_lines) + "\n", encoding="utf-8")

    md_text = md_path.read_text(encoding="utf-8")
    if args.images and figures_meta:
        for fig in figures_meta:
            if fig["image_path"] and "<!-- image -->" in md_text:
                rel_fig = Path("figures") / Path(fig["image_path"]).name
                alt = f"Figure {fig['index']} (page {fig['page']})" if fig["page"] is not None else f"Figure {fig['index']}"
                md_text = md_text.replace("<!-- image -->", f"![{alt}]({rel_fig.as_posix()})", 1)
        md_path.write_text(md_text, encoding="utf-8")

    pages_exported: list[str] = []
    if args.page_images:
        pages_dir = out_dir / "pages"
        for page_no, page in sorted(doc.pages.items()):
            page_img = getattr(page, "image", None)
            pil_img = getattr(page_img, "pil_image", None) if page_img is not None else None
            if pil_img is not None:
                p_path = pages_dir / f"page_{int(page_no):02d}.png"
                pil_img.save(p_path)
                pages_exported.append(str(p_path))

    if len(md_text.strip()) < 100:
        warnings.append("Extracted Markdown is near-empty (<100 chars); retry with --ocr or --pipeline vlm for scanned PDFs.")
    for err in getattr(result, "errors", None) or []:
        warnings.append(f"Docling error: {err}")

    page_numbers = sorted(int(p) for p in doc.pages.keys())
    metadata: dict[str, Any] = {
        "source": str(args.source),
        "output_dir": str(out_dir),
        "status": str(getattr(result.status, "value", result.status)),
        "pipeline": args.pipeline,
        "options": {
            "pages": args.pages,
            "formulas": args.formulas,
            "images": args.images,
            "page_images": args.page_images,
            "tables": args.tables,
            "table_mode": args.table_mode,
            "code": args.code,
            "headings": args.headings,
            "ocr": args.ocr or args.force_ocr or args.replace_broken_text_layer,
        },
        "device_requested": args.device,
        "device_used": device_str,
        "gpu_name": gpu_name,
        "elapsed_seconds": elapsed,
        "page_count": len(page_numbers),
        "page_numbers": page_numbers,
        "markdown_path": str(md_path),
        "markdown_chars": len(md_text),
        "toc": toc,
        "table_count": len(tables_meta),
        "tables": tables_meta,
        "figure_count": len(figures_meta),
        "figures": figures_meta,
        "formula_count": formula_count,
        "formula_samples": formula_samples,
        "pages_exported": pages_exported,
        "warnings": warnings,
    }

    (out_dir / "metadata.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(metadata, indent=2, ensure_ascii=False))
    return 1 if "FAILURE" in metadata["status"].upper() else 0


if __name__ == "__main__":
    raise SystemExit(main())
