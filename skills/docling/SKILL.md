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

## 1. Isolated `uv` Environment

Keep `docling` out of the project's main Python env (never run global `pip install docling`). Set `DOCLING_ENV`: use `<project>/.agents/envs/docling` if present, else `${KVASIR_DOCLING_ENV:-$HOME/.cache/kvasir-agent/docling-env}`.

```bash
# One-time setup (copies env_template/pyproject.toml + WSL2 GPU sitecustomize.py & uv sync)
bash <SKILL_DIR>/scripts/setup_env.sh "$DOCLING_ENV"

# Paper helper or direct CLI (fallback if uv env absent: uvx --from docling docling ...)
uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py <source> [flags]
uv run --project "$DOCLING_ENV" docling <args>
```

## 2. Output Discipline

Write Docling outputs to `.work/docling/<Topic>/<stem>/` (default for `read_paper.py`). Never dump raw output dirs into `references/` or project source; keep synthesized notes separate.

## 3. Paper Reading Workflows

1. **Fast Skim** *(triage / Abstract+Method / long PDFs; skips OCR & formulas)*:
   ```bash
   uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py paper.pdf --out .work/docling/<name> --pages 1-4
   ```
   Writes `paper.md`, `tables/table_XX_pYY.{md,csv}`, `figures/`, and `metadata.json` (`toc`, counts, `device_used`, `elapsed_seconds`, `warnings`).
2. **Deep Read** *(exact equations, benchmark tables, figure crops)*:
   ```bash
   uv run --project "$DOCLING_ENV" python <SKILL_DIR>/scripts/read_paper.py paper.pdf --out .work/docling/<name> --formulas --images --device auto
   ```
   **Order**: (1) `metadata.json` (`toc`, counts, `warnings`) → (2) `paper.md` → (3) `tables/table_XX_pYY.{md,csv}` → (4) `figures/index.md` & inspect `figures/fig_XX_pYY.png` visually (never guess chart numbers) → (5) dense plots/equations: `--pages 5-6 --page-images` (`pages/page_05.png`) or `--pipeline vlm`.

| `read_paper.py` Flag | Default | Purpose |
| --- | --- | --- |
| `--out DIR` / `--pages START-END` | `.work/docling/...` / all | Output dir / 1-indexed slice (`1-4` or `7`) |
| `--formulas` / `--images` / `--page-images` | off | LaTeX formulas / figure PNGs / full-page PNGs |
| `--tables` / `--table-mode accurate\|fast` | on / `accurate` | `TableFormer` + `tables/*.{md,csv}` |
| `--code` / `--headings` | off / on | Code enrichment / multi-level headings |
| `--ocr` / `--force-ocr` / `--replace-broken-text-layer` | off | OCR for scanned PDFs or broken font maps |
| `--pipeline standard\|vlm\|native` / `--vlm-model` | `standard` | VLM or raw Native pipeline |
| `--json` / `--device auto\|cpu\|cuda` | off / `auto` | Save `paper.json` / probe CUDA w/ CPU fallback |

## 4. Direct `docling` CLI (One-Off / Non-PDF)

```bash
DOCLING="uv run --project $DOCLING_ENV docling"
$DOCLING paper.pdf --to md --no-ocr --image-export-mode placeholder --page-range 1-3 --output .work/docling/cli_out/
$DOCLING paper.pdf --to md --to json --no-ocr --image-export-mode referenced --table-mode accurate --enrich-formula --output .work/docling/cli_out/
$DOCLING https://arxiv.org/pdf/2408.09869 --to md --no-ocr --image-export-mode placeholder --output .work/docling/cli_out/
$DOCLING scanned.pdf --pipeline vlm --page-range 1-4 --output .work/docling/cli_out/
```

## 5. References & Troubleshooting

Load on demand: [read_paper.py](scripts/read_paper.py) · [setup_env.sh](scripts/setup_env.sh) · [cli.md](references/cli.md) · [python-sdk.md](references/python-sdk.md) · [extraction.md](references/extraction.md) · [rag.md](references/rag.md) · [service-client.md](references/service-client.md) · [slim-packaging.md](references/slim-packaging.md).

- **Report**: `status`, `device_used` (`cuda`/`cpu`), `page_count`.
- **Near-empty / garbled / `U+FFFD`**: retry `--ocr`, `--replace-broken-text-layer`, or `--pipeline vlm`.
- **GPU safety**: `--device auto` probes a real CUDA op first; `env_template/sitecustomize.py` preloads WSL2 NVIDIA libs. Use `--device cpu` if VRAM is busy.
