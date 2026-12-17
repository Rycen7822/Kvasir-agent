#!/usr/bin/env python3
r"""onpage: preview a picture or table on its compiled page without touching the manuscript.

    onpage.py STUDIO PICTURE.pdf OUT.png [--caption CAPTION.tex] [--end "last words of the body"]

Copies the manuscript to a temp folder, inserts/replaces the display and caption, compiles LaTeX,
checks undefined references, locates the rendered page, and saves a 2x PNG preview.
"""
import argparse
import pathlib
import re
import shutil
import sys
import tempfile
import unicodedata

import pymupdf

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import printpage  # noqa: E402
import studio  # noqa: E402


def letters(t):
    return re.sub(r"[\s-]", "", unicodedata.normalize("NFKC", t))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("studio")
    ap.add_argument("picture")
    ap.add_argument("out")
    ap.add_argument("--caption")
    ap.add_argument("--end")
    a = ap.parse_args(argv)

    _, conf = studio.settings(a.studio)
    main_tex = pathlib.Path(conf.get("main", "main.tex"))
    label = "\\label{" + conf["label"] + "}"

    with tempfile.TemporaryDirectory(prefix="onpage-", ignore_cleanup_errors=True) as hold:
        m = pathlib.Path(hold) / "paper"
        shutil.copytree(conf["manuscript"], m, ignore=shutil.ignore_patterns(".git", "*.aux", "*.log", "drafts", "review"))
        kind = "table" if conf["table"] else "figure"
        cap = studio.caption(pathlib.Path(a.picture).parent, a.caption)
        title = "\\caption{" + cap + "}\n" + label
        width = str(conf["width"]) + "pt"
        if conf["table"]:
            body_tex = pathlib.Path(a.picture).with_suffix(".tex").read_text()
            body_tex = rf"\begin{{minipage}}{{{width}}}\centering" + "\n" + body_tex + "\n" + r"\end{minipage}"
        else:
            slot = conf.get("slot", "picture.pdf")
            (m / slot).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(a.picture, m / slot)
            body_tex = rf"\includegraphics[width={width}]{{{slot}}}"

        if "before" in conf:
            parts = [title, body_tex] if conf["table"] else [body_tex, title]
            wide = conf["width"] > 300
            env = kind + "*" * wide
            block = "\n".join(["\\begin{" + env + "}" + ("[t]" if wide else "[htbp]"), r"\centering", *parts, "\\end{" + env + "}"])
            file_rel, anchor = conf["before"]
            p = m / file_rel
            t = p.read_text()
            i = t.index(anchor)
            p.write_text(t[:i] + block + "\n\n" + t[i:])
        else:
            columns = any(re.search(r"\\begin\{(?:figure|table)\*\}", p.read_text()) for p in m.rglob("*.tex"))
            for p in m.rglob("*.tex"):
                t = p.read_text()
                if label in t:
                    i = t.index(label)
                    start = t.rindex("\\caption{", 0, i)
                    tail = t[i + len(label):]
                    opened = re.search(r".*\\begin\{" + kind + r"\*?\}(?:\[[^]]*\])?", t[:i], re.S).end()
                    end_m = re.search(r"(?:\\vspace\*?\{[^}]*\}\s*)?\\end\{" + kind + r"\*?\}", tail)
                    at = t.rindex("\\begin{" + kind, 0, i)
                    starred = t.startswith("\\begin{" + kind + "*}", at)
                    if columns and starred != (conf["width"] > 300):
                        env = kind + "*" * (conf["width"] > 300)
                        parts = [title, body_tex] if conf["table"] else [body_tex, title]
                        stop = re.search(r"\\end\{" + kind + r"\*?\}", tail).end()
                        p.write_text(t[:at] + "\n".join(["\\begin{" + env + "}[t]", r"\centering", *parts, "\\end{" + env + "}"]) + tail[stop:])
                    elif conf["table"]:
                        p.write_text(t[:start] + title + "\n\\centering\n" + body_tex + "\n" + tail[end_m.start():])
                    elif pathlib.Path(slot).stem in t[opened:i]:
                        p.write_text(t[:start] + title + tail)
                    else:
                        p.write_text(t[:opened] + "\n\\centering\n" + body_tex + "\n" + title + "\n" + tail[end_m.start():])

        r = printpage.latex(str(main_tex), m)
        pdf, log, aux = (m / main_tex.with_suffix(s) for s in (".pdf", ".log", ".aux"))
        if not pdf.exists():
            sys.exit(f"no PDF (exit {r.returncode}) {(r.stderr or r.stdout)[-600:]}")
        d = pymupdf.open(pdf)
        undefined = len(re.findall(r"(?:Reference|Citation) `[^']*' .*undefined", log.read_text(errors="replace")))
        number, page_num = re.search(r"\\newlabel\{" + re.escape(conf["label"]) + r"\}\{\{([^}]*)\}\{(\d+)\}", aux.read_text(errors="replace")).groups()
        print(f"exit {r.returncode}, {len(d)} pages, {undefined} undefined, {kind} {number} on page {page_num}")
        end = a.end or conf.get("end")
        if end:
            print("the body ends on page", next((idx for idx, pg in enumerate(d, 1) if letters(end) in letters(pg.get_text())), "?"))
        out = pathlib.Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        d[int(page_num) - 1].get_pixmap(matrix=pymupdf.Matrix(2, 2)).save(out)
        print(out)


if __name__ == "__main__":
    main()
