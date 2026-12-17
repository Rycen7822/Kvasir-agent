#!/usr/bin/env python3
r"""figcheck: deterministic PDF print & stray-number audit for paper-draw.

    figcheck.py FIGURE.pdf [--width W] [--floor 7.0]
    figcheck.py --artist-dir STUDIO/N [--floor 7.0] [--out FAULTS.md]

Checks:
  page        exact slot width (within 0.75 pt) and single-page fit
  fonts       every face embedded; warns on Type 3 glyph programs
  type        all printed spans >= --floor pt (default 7.0 pt)
  collisions  text on text, text cut by page edge; warns on text-on-mark and line-through-text
  strokes     warns on strokes thinner than 0.4 pt
  numbers     (--artist-dir) flags printed numbers absent from paper/ and records/
"""
from __future__ import annotations

import argparse
import collections
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

MIN_TYPE = 7.0
NUMBER = r"(?<![\w.])\d[\d,]*(?:\.\d+)?|(?<![\w\d])\.\d+"


def ink_box(span):
    """A span's box without the ascender and descender slack of its line box, by reading direction."""
    import pymupdf
    x0, y0, x1, y1 = span["bbox"]
    dx, dy = span["dir"]
    if abs(dx) >= abs(dy):
        h = y1 - y0
        return pymupdf.Rect(x0 + 0.3, y0 + 0.22 * h, x1 - 0.3, y1 - 0.20 * h)
    w = x1 - x0
    return pymupdf.Rect(x0 + 0.21 * w, y0 + 0.3, x1 - 0.21 * w, y1 - 0.3)


def seg_hits(p, q, r):
    """Does the segment p-q pass through rectangle r? (Liang-Barsky)"""
    t0, t1 = 0.0, 1.0
    for d, lo, hi, s in ((q.x - p.x, r.x0, r.x1, p.x), (q.y - p.y, r.y0, r.y1, p.y)):
        if abs(d) < 1e-9:
            if s < lo or s > hi:
                return False
            continue
        a, b = sorted(((lo - s) / d, (hi - s) / d))
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return False
    return True


def strays_from_text(printed_text: str, sources: list[str]) -> list[str]:
    """Printed numbers absent from sources, allowing for rounding and x100 percentages."""
    held = {
        float(n.replace(",", ""))
        for t in sources
        for n in re.findall(NUMBER + r"|\d+\.\d+(?:[eE]-?\d+)?", t)
        if n.strip(",.")
    }
    odd = []
    for n in sorted(set(re.findall(NUMBER, " ".join(printed_text.split())))):
        v, d = float(n.replace(",", "")), len(n.partition(".")[2])
        if (d or v >= 20) and not any(
            abs(x - v) <= 0.5001 * 10 ** -d or abs(100 * x - v) <= 0.5001 * 10 ** -d for x in held
        ):
            odd.append(n)
    return odd


def strays(page, sources: list[str]) -> list[str]:
    return strays_from_text(page.get_text(), sources)


def check(pdf: str | pathlib.Path, width: float, floor: float = MIN_TYPE):
    """Return (page, facts, findings) where findings are (level, group, message)."""
    import pymupdf

    doc = pymupdf.open(pdf)
    page = doc[0]
    W, H = page.rect.width, page.rect.height
    facts = [f"page       {W:.1f} x {H:.1f} pt, {len(doc)} page(s)"]
    found = set()
    if abs(W - width) > 0.75:
        found.add(("ERROR", "page", f"width {W:.1f} pt, the slot is {width:g} pt"))
    if len(doc) > 1:
        found.add(("ERROR", "page", "the content runs over onto a second page"))
    type3 = 0
    for _, ext, kind, base, *_ in page.get_fonts(full=True):
        if kind == "Type3":
            type3 += 1
            continue
        facts.append(f"font       {base}  {kind}  {'embedded ' + ext if ext != 'n/a' else 'NOT EMBEDDED'}")
        if ext == "n/a":
            found.add(("ERROR", "fonts", f"{base} is not embedded"))
    if type3:
        found.add(("WARN", "fonts", f"{type3} Type 3 glyph program(s)"))

    spans = [
        dict(sp, dir=line.get("dir", (1.0, 0.0)), line=(block["number"], i))
        for block in page.get_text("dict")["blocks"]
        for i, line in enumerate(block.get("lines", []))
        for sp in line["spans"]
        if sp["text"].strip()
    ]
    sizes = collections.Counter(round(sp["size"] * 2) / 2 for sp in spans)
    facts.append(
        "type       "
        + ", ".join(f"{s:g} pt x{n}" for s, n in sorted(sizes.items()))
        + f"  ({sum(len(sp['text'].split()) for sp in spans)} words)"
    )
    for sp in spans:
        if sp["size"] < floor - 0.05:
            found.add(("ERROR", "type", f"{sp['size']:.1f} pt, under {floor:g}: '{sp['text'].strip()[:40]}'"))

    boxes = [(ink_box(sp), sp) for sp in spans]
    for i, (a, sa) in enumerate(boxes):
        if a.x0 < -0.2 or a.y0 < -0.2 or a.x1 > W + 0.2 or a.y1 > H + 0.2:
            found.add(("ERROR", "collisions", f"text cut by the page edge: '{sa['text'].strip()[:40]}'"))
        for b, sb in boxes[i + 1:]:
            over = a & b
            s, r = sa["text"].strip(), sb["text"].strip()
            if sa["line"] != sb["line"] and s not in r and r not in s and not over.is_empty and over.get_area() > 0.5:
                found.add(("ERROR", "collisions", f"text on text: '{s[:28]}' / '{r[:28]}'"))

    widths = collections.Counter()
    marks, segs = [], []
    for d in page.get_drawings():
        r = d["rect"]
        if d.get("fill") is not None and 1.5 <= r.width <= 12 and 1.5 <= r.height <= 12:
            marks.append(r)
        if d.get("color") is not None and d.get("width"):
            widths[round(d["width"], 2)] += 1
            segs += [(it[1], it[2]) for it in d["items"] if it[0] == "l"]
    for a, sa in boxes:
        t = sa["text"].strip()[:32]
        if any(not (a & m).is_empty and (a & m).get_area() > 0.3 for m in marks):
            found.add(("WARN", "collisions", f"text on a mark: '{t}' at ({a.x0:.0f}, {a.y0:.0f}) pt"))
        core = pymupdf.Rect(a.x0 + 0.6, a.y0 + 0.6, a.x1 - 0.6, a.y1 - 0.6)
        if not core.is_empty and any(seg_hits(p, q, core) for p, q in segs):
            found.add(("WARN", "collisions", f"a line passes through text: '{t}'"))
    if widths:
        facts.append("strokes    " + ", ".join(f"{w:g} pt x{n}" for w, n in sorted(widths.items())))
        if min(widths) < 0.4:
            found.add(("WARN", "strokes", f"thinnest stroke {min(widths):g} pt; under 0.4 pt fades in print"))
    return page, facts, sorted(found)


def check_artist_dir(artist_dir: str | pathlib.Path, floor: float = MIN_TYPE):
    """Full completion + print + stray-number audit for one artist folder."""
    import studio as studio_mod

    folder = pathlib.Path(artist_dir).resolve()
    _, conf = studio_mod.settings(folder.parent)
    missing = [n for n in ("picture.pdf", "picture.png", "caption.tex") if not (folder / n).is_file()]
    if missing:
        return [], [("ERROR", "files", "missing required deliverables: " + ", ".join(missing))]

    width = conf["width"] * 72 / 72.27 if conf["table"] else conf["width"]
    page, facts, found = check(folder / "picture.pdf", width, floor)
    _, raw_body = studio_mod.body(conf["manuscript"], conf.get("main", "main.tex"), conf["whole"])
    sources = [studio_mod.drop_design(raw_body, conf.get("label"))]
    records_dir = folder / "records"
    if records_dir.is_dir():
        sources.extend(
            p.read_text(encoding="utf-8", errors="replace")
            for p in records_dir.rglob("*")
            if p.is_file() and p.suffix in (".tex", ".json", ".jsonl", ".csv", ".md", ".txt")
        )
    odd = strays(page, sources)
    if odd:
        found.append(("ERROR", "numbers", "numbers found in neither the paper nor the records: " + ", ".join(odd)))
    return facts, sorted(found)


def format_faults_md(found) -> str:
    errors = sorted({f"{g}: {m}" for level, g, m in found if level == "ERROR"})
    return "".join(f"- {e}\n" for e in errors) or "None.\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf", nargs="?", type=pathlib.Path)
    ap.add_argument("--artist-dir", type=pathlib.Path)
    ap.add_argument("--width", type=float, default=468.0)
    ap.add_argument("--floor", type=float, default=MIN_TYPE)
    ap.add_argument("--out", type=pathlib.Path, help="Write ERROR summary in Markdown for proofreading.")
    a = ap.parse_args(argv)

    if bool(a.pdf) == bool(a.artist_dir):
        ap.error("Specify exactly one of FIGURE.pdf or --artist-dir STUDIO/N.")
    if a.artist_dir:
        facts, found = check_artist_dir(a.artist_dir, a.floor)
        label = a.artist_dir
    else:
        _, facts, found = check(a.pdf, a.width, a.floor)
        label = a.pdf

    print(
        f"figcheck {label}",
        *("  " + f for f in facts),
        *(f"  {level:5s} {group}: {msg}" for level, group, msg in found),
        sep="\n",
    )
    errors = sum(level == "ERROR" for level, *_ in found)
    print(f"  {errors} error(s), {len(found) - errors} warning(s)")
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(format_faults_md(found), encoding="utf-8")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
