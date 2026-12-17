#!/usr/bin/env python3
"""printpage: print an HTML page, Python plot, or LaTeX table to vector PDF + 3x PNG.

    printpage.py PAGE.html [OUT.pdf] [--fonts DIR] [--scale 3]
    printpage.py SCRIPT.py
    printpage.py picture.tex                     table body in a studio

Stands alone: an installation may copy this file beside a figure and pass --fonts.
Requires Chrome/Chromium (or CHROME=/path/to/chrome) for HTML, and tectonic or latexmk for tables.
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import pymupdf
from fontTools.ttLib import TTFont

BROWSERS = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]
CHROME = os.environ.get("CHROME") or next(filter(None, map(shutil.which, BROWSERS)), None)
FONTS = pathlib.Path(__file__).resolve().parents[1] / "assets" / "fonts"


def fonts_of(page):
    base = (FONTS,) if FONTS.is_dir() else ()
    for d in page.parents:
        if (d / "studio.json").exists():
            fonts = json.loads((d / "studio.json").read_text()).get("fonts")
            if fonts:
                return (*base, (d / fonts).resolve())
            break
    return base


def faces(*folders):
    """CSS @font-face rules and family names, with later folders taking precedence."""
    rules = {}
    for folder in folders:
        if not folder or not pathlib.Path(folder).is_dir():
            continue
        for f in sorted(pathlib.Path(folder).rglob("*")):
            if f.suffix.lower() not in (".ttf", ".otf"):
                continue
            with TTFont(f, lazy=True) as t:
                family = t["name"].getDebugName(16) or t["name"].getDebugName(1)
                weight = t["OS/2"].usWeightClass
                style = "italic" if t["OS/2"].fsSelection & 1 or t["post"].italicAngle else "normal"
            rules[family, weight, style] = (
                f'@font-face{{font-family:"{family}";font-weight:{weight};'
                f'font-style:{style};src:url("{f.resolve().as_uri()}")}}'
            )
    return "<style>" + "".join(rules.values()) + "</style>", sorted({family for family, _, _ in rules})


def chrome(page, pdf):
    """Print in a fresh Chrome profile, with up to three attempts."""
    if not CHROME:
        raise SystemExit("No Chrome or Chromium found. Install one, or set CHROME to its path.")
    root = ["--no-sandbox"] if getattr(os, "geteuid", lambda: 1)() == 0 else []
    for attempt in range(3):
        with tempfile.TemporaryDirectory(prefix="paper-draw-chrome-", ignore_cleanup_errors=True) as profile:
            start = time.time()
            try:
                subprocess.run(
                    [
                        CHROME, *root, "--headless", "--disable-gpu", "--allow-file-access-from-files",
                        "--hide-scrollbars", f"--user-data-dir={profile}", "--no-first-run",
                        "--no-default-browser-check", "--no-pdf-header-footer", "--virtual-time-budget=8000",
                        "--run-all-compositor-stages-before-draw", f"--print-to-pdf={pdf}", page.as_uri(),
                    ],
                    check=True, capture_output=True, timeout=90,
                )
                return
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
                if pdf.is_file() and pdf.stat().st_mtime >= start and pdf.stat().st_size:
                    return
                if attempt == 2:
                    raise
        time.sleep(1.5)


def latex(main, folder, engine="-pdf"):
    """Compile with tectonic, or with latexmk where there is none."""
    if shutil.which("tectonic"):
        cmd = ["tectonic", "-X", "compile", main, "--keep-logs", "--keep-intermediates"]
    elif shutil.which("latexmk"):
        cmd = ["latexmk", engine, "-interaction=nonstopmode", main]
    else:
        raise SystemExit("No LaTeX compiler found. Install tectonic or latexmk.")
    return subprocess.run(cmd, cwd=folder, capture_output=True, text=True)


def table(source, pdf):
    """Ship just the table box using the manuscript preamble."""
    studio = next(p for p in source.parents if (p / "studio.json").exists())
    conf = json.loads((studio / "studio.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        root = shutil.copytree(studio / conf["manuscript"], pathlib.Path(tmp) / "paper")
        preamble = (root / conf.get("main", "main.tex")).read_text().split(r"\begin{document}")[0]
        (root / "picture.tex").write_text(
            preamble
            + rf"""
\begin{{document}}
\hoffset=-1in \voffset=-1in
\setbox0=\vbox{{\hsize={conf['width']}pt \linewidth=\hsize \columnwidth=\hsize \centering
{source.read_text()}
\par}}
\shipout\vbox{{\special{{papersize=\the\wd0,\the\dimexpr\ht0+\dp0\relax}}\box0}}
\csname @@end\endcsname
"""
        )
        r = latex("picture.tex", root, "-xelatex")
        if not (root / "picture.pdf").exists():
            raise SystemExit(f"LaTeX: {(r.stderr or r.stdout)[-1500:]}")
        shutil.copyfile(root / "picture.pdf", pdf)


def print_page(source, pdf=None, fonts=None, scale=3):
    source = pathlib.Path(source).resolve()
    pdf = pathlib.Path(pdf).resolve() if pdf else source.with_suffix(".pdf")
    if source.suffix == ".tex":
        table(source, pdf)
    elif source.suffix == ".py":
        r = subprocess.run([sys.executable, str(source)], cwd=source.parent, capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(r.stderr[-1500:])
    else:
        t = source.read_text()
        folders = (*( (FONTS,) if FONTS.is_dir() else () ), pathlib.Path(fonts).resolve()) if fonts else fonts_of(source)
        css = faces(*folders)[0]
        t = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + css, t, count=1) if "<head" in t else css + t
        tmp = source.with_name("." + source.stem + ".print.html")
        tmp.write_text(t)
        try:
            chrome(tmp, pdf)
        finally:
            tmp.unlink(missing_ok=True)
    with pymupdf.open(pdf) as d:
        r, pages = d[0].rect, len(d)
        d[0].get_pixmap(matrix=pymupdf.Matrix(scale, scale)).save(pdf.with_suffix(".png"))
    print(f"{pdf.with_suffix('.png')}  {r.width:.0f} x {r.height:.0f} pt" + (f"  ({pages} pages: it runs over)" if pages > 1 else ""))
    return pdf


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source")
    ap.add_argument("pdf", nargs="?")
    ap.add_argument("--fonts")
    ap.add_argument("--scale", type=float, default=3)
    a = ap.parse_args()
    print_page(a.source, a.pdf, a.fonts, a.scale)
