---
name: docling
description: >-
  Parse academic PDFs (local/arXiv) and docs (DOCX, PPTX, XLSX, HTML, CSV,
  images, audio, XML) into Markdown, JSON, tables, LaTeX formulas, and figures
  in an isolated Docling uv env.
license: MIT
---

# Docling — Paper & Document Reader

Convert PDFs & office/web/audio docs into Markdown (`paper.md`), JSON (`DoclingDocument`), `TableFormer` tables, LaTeX formulas, and figure crops.

## 1. Isolated `uv` Environment & Output
Keep `docling` out of main Python env (no global `pip install`). `DOCLING_ENV`: `<project>/.agents/envs/docling` if present, else `${KVASIR_DOCLING_ENV:-$HOME/.cache/kvasir-agent/docling-env}`. Output to `.work/docling/<Topic>/<stem>/` (never `references/` or source). **NEVER call `read_file` directly on raw `.pdf` files** (`StartLine`/`EndLine` do not slice PDFs; large PDFs break context compaction) — parse via Docling first, then inspect `paper.md`/`tables/*.md` & `figures/*.png`/`pages/*.png`.

```bash
bash <SKILL_DIR>/scripts/setup_env.sh "$DOCLING_ENV"                      # uv sync + WSL2 CUDA shim
uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py <src> [flags]  # or: uvx --from docling docling ...
```

## 2. Mode & Pipeline Routing
- **Entrypoint**: Academic PDFs → `read_paper.py` (`Fast Skim` for triage; `Deep Read` for equations/tables/figures). Non-PDFs (DOCX/PPTX/XLSX/HTML/CSV/audio/XML) or custom export → direct `docling` CLI (Sec 3).
- **`--pipeline`**: `standard` *(default)* born-digital PDFs; `vlm` scanned/broken-font/dense plots; `native` fast raw text only.

1. **Fast Skim** *(triage / Abstract+Method / long PDFs; skips OCR & formulas)*:
   ```bash
   uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py paper.pdf --out .work/docling/<name> --pages 1-4
   ```
   Writes `paper.md`, `tables/*.{md,csv}`, `figures/`, `metadata.json` (`toc`, counts, `device_used`, `elapsed_seconds`, `warnings`).
2. **Deep Read** *(equations, tables, figure crops)*:
   ```bash
   uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py paper.pdf --out .work/docling/<name> --formulas --images --device auto
   ```
   **Order**: `metadata.json` → `paper.md` → `tables/*.{md,csv}` → `figures/index.md` + `figures/*.png` (never guess plots) → dense plots/math: `--pages 5-6 --page-images` (`pages/page_05.png`) or `--pipeline vlm`.

| `read_paper.py` Flag | Default | Purpose |
| --- | --- | --- |
| `--out DIR` / `--pages START-END` | `.work/docling/...` / all | Output dir / 1-indexed slice (`1-4` or `7`) |
| `--formulas` / `--images` / `--page-images` | off | LaTeX formulas / figure PNGs / full-page PNGs |
| `--tables` / `--table-mode accurate\|fast` | on / `accurate` | `TableFormer` + `tables/*.{md,csv}` |
| `--code` / `--headings` | off / on | Code enrichment / multi-level headings |
| `--ocr` / `--force-ocr` / `--replace-broken-text-layer` | off | OCR for scanned PDFs or broken font maps |
| `--pipeline standard\|vlm\|native` / `--vlm-model` | `standard` | VLM or raw Native pipeline |
| `--json` / `--device auto\|cpu\|cuda` | off / `auto` | Save `paper.json` / VRAM-aware GPU w/ CPU fallback |

## 3. Direct `docling` CLI (Non-PDF / Custom Export)

```bash
DOCLING="uv run --project $DOCLING_ENV docling"
$DOCLING paper.pdf --to md --no-ocr --image-export-mode placeholder --page-range 1-3 --output .work/docling/out/
$DOCLING paper.pdf --to md --to json --no-ocr --image-export-mode referenced --table-mode accurate --enrich-formula --output .work/docling/out/
$DOCLING https://arxiv.org/pdf/2408.09869 --to md --no-ocr --image-export-mode placeholder --output .work/docling/out/
$DOCLING scanned.pdf --pipeline vlm --page-range 1-4 --output .work/docling/out/
```

## 4. References & Troubleshooting

Load on demand: [read_paper.py](scripts/read_paper.py) · [setup_env.sh](scripts/setup_env.sh) · [cli.md](references/cli.md) · [python-sdk.md](references/python-sdk.md) · [extraction.md](references/extraction.md) · [rag.md](references/rag.md) · [service-client.md](references/service-client.md) · [slim-packaging.md](references/slim-packaging.md).

- **Report**: `status`, `device_used`, `page_count`. **Garbled/`U+FFFD`**: retry `--ocr`, `--replace-broken-text-layer`, or `--pipeline vlm`. **GPU**: `--device auto` checks `nvidia-smi` first (switches to CPU if free VRAM <10 GiB or ≥70% used, skipping CUDA init; `--min-free-vram-gb`/`--max-vram-ratio` override); direct `docling` CLI: pass `--device cpu` when VRAM busy.
