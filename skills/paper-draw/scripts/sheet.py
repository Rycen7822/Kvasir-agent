#!/usr/bin/env python3
"""sheet: compose comparison grids and compiled manuscript page overviews.

    sheet.py grid OUT.png LABEL=PRINT.png ... [--per-row 2] [--width 1500]
    sheet.py pages DOC.pdf OUT.png [--pages 3 5] [--find "Figure 7:" ...] [--per-row 2] [--dpi 110]
"""
import argparse
import io
import pathlib

import pymupdf
from PIL import Image, ImageDraw, ImageFont

FACE = pathlib.Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Lexend-Bold.ttf"


def _load_font(size=34):
    if FACE.is_file():
        return ImageFont.truetype(str(FACE), size)
    return ImageFont.load_default()


def grid(items, out, width=1500, per_row=2, gap=40, head=60):
    """items: sequence of (label, PNG path or PIL.Image)."""
    font = _load_font(34)
    cells = []
    for label, im in items:
        im = im if isinstance(im, Image.Image) else Image.open(im).convert("RGB")
        cells.append((label, im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)))
    rows = [cells[i:i + per_row] for i in range(0, len(cells), per_row)]
    tall = [max(im.height for _, im in row) + head + gap for row in rows]
    canvas = Image.new("RGB", (min(per_row, len(cells)) * (width + gap) + gap, sum(tall) + gap), "white")
    pen = ImageDraw.Draw(canvas)
    y = gap
    for row, h in zip(rows, tall):
        for k, (label, im) in enumerate(row):
            x = gap + k * (width + gap)
            pen.text((x, y), label, fill=(20, 24, 30), font=font)
            canvas.paste(im, (x, y + head))
        y += h
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    print(f"{len(cells)} on {out} {canvas.size}")


def pages(doc, out, numbers=(), finds=(), per_row=2, dpi=110):
    d = pymupdf.open(doc)
    chosen = [n - 1 for n in numbers]
    for f in finds:
        chosen.append(next(i for i in range(len(d)) if d[i].search_for(f)))
    ims = [Image.open(io.BytesIO(d[i].get_pixmap(dpi=dpi).tobytes("png"))).convert("RGB") for i in chosen]
    grid([(f"page {i + 1}", im) for i, im in zip(chosen, ims)], out, width=ims[0].width, per_row=per_row)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    g = sub.add_parser("grid")
    g.add_argument("out")
    g.add_argument("items", nargs="+")
    g.add_argument("--width", type=int, default=1500)
    g.add_argument("--per-row", type=int, default=2)
    p = sub.add_parser("pages")
    p.add_argument("doc")
    p.add_argument("out")
    p.add_argument("--pages", nargs="*", type=int, default=[])
    p.add_argument("--find", nargs="*", default=[])
    p.add_argument("--per-row", type=int, default=2)
    p.add_argument("--dpi", type=int, default=110)
    a = ap.parse_args()
    if a.mode == "grid":
        grid([i.split("=", 1) for i in a.items], a.out, a.width, a.per_row)
    else:
        pages(a.doc, a.out, a.pages, a.find, a.per_row, a.dpi)
