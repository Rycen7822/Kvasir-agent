---
name: docling
description: >-
  Parse academic paper PDFs (local or arXiv URLs) and documents (DOCX, PPTX,
  XLSX, HTML, CSV, images, audio, XML) into structured Markdown, JSON, tables,
  LaTeX formulas, and figure images using an isolated Docling uv environment.
license: MIT
---

# Docling — Paper & Document Reader

Convert PDFs (born-digital or scanned) and office/web/audio documents into structured Markdown (`paper.md`), lossless JSON (`DoclingDocument`), parsed tables (`TableFormer`), LaTeX formulas, and figure crops.

## 1. Isolated `uv` Environment & Output
Keep `docling` out of the project's main Python env (no global `pip install docling`). Set `DOCLING_ENV`: `<project>/.agents/envs/docling` if present, else `${KVASIR_DOCLING_ENV:-$HOME/.cache/kvasir-agent/docling-env}`. Write outputs to `.work/docling/<Topic>/<stem>/` (never dump raw outputs into `references/` or project source).

```bash
bash <SKILL_DIR>/scripts/setup_env.sh "$DOCLING_ENV"                      # one-time uv sync + WSL2 CUDA shim
uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py <src> [flags]  # or fallback: uvx --from docling docling ...
```

## 2. Mode & Pipeline Routing
- **Entrypoint**: Academic PDFs → `read_paper.py` (`Fast Skim` for triage/slicing; `Deep Read` for exact equations/tables/figures). Non-PDFs (DOCX/PPTX/XLSX/HTML/CSV/audio/XML) or custom export flags → direct `docling` CLI (Sec 3).
- **`--pipeline`**: `standard` *(default)* born-digital PDFs; `vlm` scanned/broken-font/dense plots; `native` fast raw text only.

1. **Fast Skim** *(triage / Abstract+Method / long PDFs; skips OCR & formulas)*:
   ```bash
   uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py paper.pdf --out .work/docling/<name> --pages 1-4
   ```
   Writes `paper.md`, `tables/*.{md,csv}`, `figures/`, `metadata.json` (`toc`, counts, `device_used`, `elapsed_seconds`, `warnings`).
2. **Deep Read** *(exact equations, benchmark tables, figure crops)*:
   ```bash
   uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py paper.pdf --out .work/docling/<name> --formulas --images --device auto
   ```
   **Order**: `metadata.json` → `paper.md` → `tables/*.{md,csv}` → `figures/index.md` + visually inspect `figures/*.png` (never guess chart numbers) → dense plots/equations: `--pages 5-6 --page-images` (`pages/page_05.png`) or `--pipeline vlm`.

| `read_paper.py` Flag | Default | Purpose |
| --- | --- | --- |
| `--out DIR` / `--pages START-END` | `.work/docling/...` / all | Output dir / 1-indexed slice (`1-4` or `7`) |
| `--formulas` / `--images` / `--page-images` | off | LaTeX formulas / figure PNGs / full-page PNGs |
| `--tables` / `--table-mode accurate\|fast` | on / `accurate` | `TableFormer` + `tables/*.{md,csv}` |
| `--code` / `--headings` | off / on | Code enrichment / multi-level headings |
| `--ocr` / `--force-ocr` / `--replace-broken-text-layer` | off | OCR for scanned PDFs or broken font maps |
| `--pipeline standard\|vlm\|native` / `--vlm-model` | `standard` | VLM or raw Native pipeline |
| `--json` / `--device auto\|cpu\|cuda` | off / `auto` | Save `paper.json` / probe CUDA w/ CPU fallback |

## 3. Direct `docling` CLI (Non-PDF / Custom Export)

```bash
DOCLING="uv run --project $DOCLING_ENV docling"
$DOCLING paper.pdf --to md --no-ocr --image-export-mode placeholder --page-range 1-3 --output .work/docling/cli_out/
$DOCLING paper.pdf --to md --to json --no-ocr --image-export-mode referenced --table-mode accurate --enrich-formula --output .work/docling/cli_out/
$DOCLING https://arxiv.org/pdf/2408.09869 --to md --no-ocr --image-export-mode placeholder --output .work/docling/cli_out/
$DOCLING scanned.pdf --pipeline vlm --page-range 1-4 --output .work/docling/cli_out/
```

## 4. References & Troubleshooting

Load on demand: [read_paper.py](scripts/read_paper.py) · [setup_env.sh](scripts/setup_env.sh) · [cli.md](references/cli.md) · [python-sdk.md](references/python-sdk.md) · [extraction.md](references/extraction.md) · [rag.md](references/rag.md) · [service-client.md](references/service-client.md) · [slim-packaging.md](references/slim-packaging.md).

- **Report**: `status`, `device_used` (`cuda`/`cpu`), `page_count`. **Garbled/`U+FFFD`**: retry `--ocr`, `--replace-broken-text-layer`, or `--pipeline vlm`. **GPU**: `--device auto` probes CUDA first (`sitecustomize.py` preloads WSL2 NVIDIA libs); use `--device cpu` if VRAM is busy.
