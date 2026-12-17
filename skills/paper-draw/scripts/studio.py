#!/usr/bin/env python3
"""studio: deterministic workspace plumbing for paper-draw (zero LLM calls).

    studio.py init-artist STUDIO NUMBER [--refresh] [--source NUMBER|FOLDER] [--keep TEXT]
                                        [--reference FILE] [--form first|second]
                                        [--emphasis TEXT] [--scheme TEXT] [--colours]
    studio.py snapshot    STUDIO NUMBER [--mark-before]
    studio.py restore     STUDIO NUMBER STATE
    studio.py publish     STUDIO NUMBER [NUMBER ...] [--round LABEL]
    studio.py paper-text  STUDIO OUT.md
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import sys

HERE = pathlib.Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
FONTS_DIR = SKILL_ROOT / "assets" / "fonts"
POOL_DIR = SKILL_ROOT / "assets" / "pool"

MARK = "\n[The figure to be designed stands here. Where the text describes it, it describes an earlier version.]\n"
EMPHASES = [
    "colour: depth, contrast and harmony of the whole range",
    "structure and visual layers: what stands out, what recedes, how the parts are grouped",
    "density and fine detail: further levels of the same data, no empty areas, every mark finished",
]
SCHEMES = [
    "warm earth tones with a deep red or wine accent",
    "cool greens and blues with one warm accent",
    "plum, violet and rose with a light neutral ground",
    "near-black ink and warm grey with one strong accent",
]
INTERNAL_NAMES = {
    "session", "family", "reference", "print.log", "look.png", "display-plan.md",
    "given", "paper", "records", "pool", "states", "scratch", "__pycache__", "before.png",
}


def drop_design(text: str, label: str | None) -> str:
    """Strip the float holding \\label{label} and parenthetical \\ref pointers to it."""
    if not label or label not in text:
        return text
    text = re.sub(
        r"\\begin\{(figure\*?|table\*?)\}.*?\\end\{\1\}",
        lambda m: MARK if "\\label{" + label + "}" in m.group(0) else m.group(0),
        text,
        flags=re.S,
    )
    return re.sub(r"\s*\([^()]*\\[cC]?ref\{" + re.escape(label) + r"\}[^()]*\)", "", text)


def body(manuscript: str | pathlib.Path, main: str = "main.tex", whole: bool = False) -> tuple[dict[pathlib.Path, str], str]:
    """Read LaTeX files in reading order up to bibliography/appendix (or whole text if whole=True)."""
    root = pathlib.Path(manuscript)
    files: dict[pathlib.Path, str] = {}
    parts: list[str] = []
    commands = re.compile(
        r"\\(?:input|include)\s*\{([^}]+)\}|\\input\s+([^\s{}]+)|\\(?:bibliography\b|begin\s*\{thebibliography\}|appendix\b)"
    )

    def _read(name: str) -> bool:
        path = pathlib.Path(name if name.endswith(".tex") else name + ".tex")
        text = re.sub(r"(\\.)|%.*", r"\1", (root / path).read_text(encoding="utf-8", errors="replace"))
        files[path] = text
        start = 0
        for m in commands.finditer(text):
            parts.append(text[start:m.start()])
            child = m[1] or m[2]
            if not child and whole:
                start = m.end()
                continue
            if not child or _read(child):
                files[path] = text[: m.end() if child else m.start()]
                return True
            start = m.end()
        parts.append(text[start:])
        return False

    _read(main)
    return files, "".join(parts)


def paper(manuscript: str | pathlib.Path, design: str | None = None, main: str = "main.tex", whole: bool = False) -> str:
    """Extract clean readable paper text with captions, omitting the display under design."""
    _, t = body(manuscript, main, whole)
    title = re.search(r"\\(?:icml|acl)?title\{(.*?)\}", t, re.S)
    if r"\begin{document}" in t:
        t = t.split(r"\begin{document}", 1)[1]
    t = drop_design(t, design)

    def _floats(m: re.Match[str]) -> str:
        lbl = re.search(r"\\label\{([^}]+)\}", m.group(0))
        cap = re.search(r"\\caption\{(.*?)\}\s*(?:\\label|\\vspace|\\end)", m.group(0), re.S)
        return f"\n[{m.group(1).strip('*').capitalize()} {lbl.group(1) if lbl else ''}: {cap.group(1).strip()}]\n" if cap else ""

    t = re.sub(r"\\begin\{(figure\*?|table\*?)\}.*?\\end\{\1\}", _floats, t, flags=re.S)
    t = re.sub(r"~?\\cite[a-z]*\*?(?:\[[^]]*\])*\{[^}]*\}", "", t)
    t = re.sub(r"\\(?:label|vspace|vskip|printAffiliationsAndNotice)\*?\{[^}]*\}", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t[t.index("\\begin{abstract}"):] if "\\begin{abstract}" in t else t).strip()
    return f"# {title.group(1).strip() if title else 'The paper'}\n\n{t}\n"


def settings(studio: str | pathlib.Path) -> tuple[pathlib.Path, dict]:
    """Load and resolve studio.json paths relative to the studio directory."""
    studio_path = pathlib.Path(studio).resolve()
    conf = json.loads((studio_path / "studio.json").read_text(encoding="utf-8"))
    conf["table"] = conf["kind"] == "table"
    conf["whole"] = conf["kind"] != "first-figure"
    kind = "appendix" if conf.get("appendix") else conf["kind"]
    conf["guide"] = SKILL_ROOT / "references" / "kinds" / kind / "guide.md"
    conf["pool"] = POOL_DIR if kind == "first-figure" else None
    for k in ("manuscript", "fonts", "look"):
        if conf.get(k):
            conf[k] = (studio_path / conf[k]).resolve()
    records = conf.get("records", [])
    conf["notes"] = (
        {pathlib.Path("records") / pathlib.Path(p).name: note for p, note in records.items()}
        if isinstance(records, dict)
        else {}
    )
    conf["records"] = [(studio_path / p).resolve() for p in records]
    conf["size"] = f"{conf['width']} pt ({conf['width'] / 28.35:.0f} cm) wide"
    home = next((p for p in studio_path.parents if p.name == "figures"), studio_path.parent)
    plan = home / "display-plan.md"
    conf["plan"] = plan if conf["whole"] and not conf.get("appendix") and plan.exists() else None
    return studio_path, conf


def caption(folder: str | pathlib.Path, override: str | pathlib.Path | None = None) -> str:
    """Read caption.tex without an outer \\caption{...}\\label{...} wrapper."""
    text = pathlib.Path(override or pathlib.Path(folder) / "caption.tex").read_text(encoding="utf-8").strip()
    return re.sub(r"^\\caption\{(.*?)\}(?:\s*\\label\{[^}]*\})?$", r"\1", text, flags=re.S)


def picture_files(folder: pathlib.Path):
    for p in folder.iterdir():
        if p.name in INTERNAL_NAMES:
            continue
        if not re.fullmatch(r"(?:letter|note)-\d+\.md|run-\d+\.log", p.name):
            yield p


def copy_picture(source: str | pathlib.Path, to: str | pathlib.Path, replace: bool = False) -> None:
    src, dst = pathlib.Path(source), pathlib.Path(to)
    files = list(picture_files(src))
    dst.mkdir(parents=True, exist_ok=True)
    if replace:
        for p in list(picture_files(dst)):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    for p in files:
        if p.is_dir():
            shutil.copytree(p, dst / p.name, dirs_exist_ok=True)
        else:
            shutil.copy2(p, dst / p.name)


def available_typefaces(conf: dict) -> list[str]:
    if conf["table"]:
        return []
    if conf.get("typefaces"):
        return list(conf["typefaces"])
    try:
        sys.path.insert(0, str(HERE))
        import printpage  # noqa: E402
        names = printpage.faces(FONTS_DIR)[1]
    except Exception:
        names = sorted({p.stem.split("-")[0] for p in FONTS_DIR.glob("*.ttf")})
    if sys.platform == "darwin":
        names = [*names, "Avenir (CSS family Avenir-Heavy for headings)", "Optima", "Times New Roman"]
    return names


def main_references(studio_path: pathlib.Path, conf: dict, count: int) -> list[str]:
    """Select least-used Figure 1 reference PNGs in guide table order."""
    pool_dir = conf.get("pool")
    if not pool_dir or not pool_dir.is_dir():
        return []
    guide = conf["guide"].read_text(encoding="utf-8") if conf["guide"].is_file() else ""
    pool = sorted(
        (p.name for p in pool_dir.glob("*.png")),
        key=lambda n: (guide.find(n) if n in guide else len(guide), n),
    )
    if not pool:
        raise SystemExit(f"Put at least one reference PNG into {pool_dir}.")
    used = [p.read_text(encoding="utf-8").strip() for p in studio_path.glob("*/reference")]
    chosen: list[str] = []
    for _ in range(count):
        pick = min(pool, key=used.count)
        used.append(pick)
        chosen.append(pick)
    return chosen


def supply(studio_path: pathlib.Path, conf: dict, artist_dir: pathlib.Path, first: bool) -> None:
    """Populate/refresh isolated paper/, display-plan.md, given/, look.png, records/, and pool/."""
    files, _ = body(conf["manuscript"], conf.get("main", "main.tex"), conf["whole"])
    shutil.rmtree(artist_dir / "paper", ignore_errors=True)
    for rel, text in files.items():
        p = artist_dir / "paper" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(drop_design(text, conf.get("label")), encoding="utf-8")
    if conf["plan"]:
        shutil.copy2(conf["plan"], artist_dir / "display-plan.md")
    if (studio_path / "given").is_dir():
        shutil.copytree(studio_path / "given", artist_dir / "given", dirs_exist_ok=True)
    if conf.get("look"):
        shutil.copy2(conf["look"], artist_dir / "look.png")
    if first:
        if conf["records"]:
            (artist_dir / "records").mkdir(exist_ok=True)
            for p in conf["records"]:
                if p.is_dir():
                    shutil.copytree(p, artist_dir / "records" / p.name, dirs_exist_ok=True)
                else:
                    shutil.copy2(p, artist_dir / "records" / p.name)
        pool_dir = conf.get("pool")
        if pool_dir and pool_dir.is_dir():
            pool_pngs = sorted(pool_dir.glob("*.png"))
            if pool_pngs:
                (artist_dir / "pool").mkdir(exist_ok=True)
                for p in pool_pngs:
                    shutil.copy2(p, artist_dir / "pool" / p.name)


def init_artist(
    studio: str | pathlib.Path,
    name: str,
    *,
    refresh: bool = False,
    source: str | None = None,
    keep: str | None = None,
    reference: str | None = None,
    form: str | None = None,
    emphasis: str | None = None,
    scheme: str | None = None,
    colours: bool = False,
) -> dict:
    studio_path, conf = settings(studio)
    artist_dir = studio_path / str(name)
    first = not refresh and not artist_dir.exists()
    artist_dir.mkdir(parents=True, exist_ok=True)
    supply(studio_path, conf, artist_dir, first=first)

    src_resolved = None
    if source:
        cand = studio_path / source
        src_path = cand if cand.is_dir() else pathlib.Path(source).resolve()
        src_resolved = str(src_path)
        copy_picture(src_path, artist_dir, replace=True)
        if not src_path.resolve().is_relative_to(studio_path):
            (artist_dir / "plan.md").unlink(missing_ok=True)

    main_ref = reference
    if conf["kind"] == "first-figure" and not source and not refresh:
        main_ref = main_ref or (main_references(studio_path, conf, 1)[0] if conf.get("pool") else None)
        if main_ref:
            (artist_dir / "reference").write_text(main_ref + "\n", encoding="utf-8")
    elif (artist_dir / "reference").is_file():
        main_ref = (artist_dir / "reference").read_text(encoding="utf-8").strip()

    inv = [
        str(p.relative_to(artist_dir))
        for sub in ("display-plan.md", "given", "pool", "records", "paper")
        for p in ([artist_dir / sub] if (artist_dir / sub).is_file() else sorted((artist_dir / sub).rglob("*")))
        if p.is_file()
    ]
    return {
        "artist_dir": str(artist_dir),
        "kind": "appendix" if conf.get("appendix") else conf["kind"],
        "what": conf["what"],
        "width": conf["width"],
        "height": conf.get("height", round(conf["width"] * 0.65)),
        "size": conf["size"],
        "guide": str(conf["guide"]),
        "typefaces": available_typefaces(conf),
        "main_reference": main_ref,
        "form": form,
        "source": src_resolved,
        "keep": keep,
        "emphasis": emphasis,
        "colours": colours,
        "scheme": scheme,
        "has_plan": bool(conf["plan"]),
        "has_look": bool(conf.get("look")),
        "has_author_words": (studio_path / "author.md").is_file(),
        "inventory": inv,
    }


def snapshot(studio: str | pathlib.Path, name: str, *, mark_before: bool = False) -> dict:
    artist_dir = pathlib.Path(studio).resolve() / str(name)
    states_dir = artist_dir / "states"
    existing = [int(p.name) for p in states_dir.iterdir() if p.is_dir() and p.name.isdigit()] if states_dir.is_dir() else []
    next_state = (max(existing) + 1) if existing else 1
    target = states_dir / str(next_state)
    copy_picture(artist_dir, target)
    if mark_before and (artist_dir / "picture.png").is_file():
        shutil.copy2(artist_dir / "picture.png", artist_dir / "before.png")
    return {"state": next_state, "state_dir": str(target), "marked_before": bool(mark_before)}


def restore(studio: str | pathlib.Path, name: str, state: int) -> dict:
    artist_dir = pathlib.Path(studio).resolve() / str(name)
    state_dir = artist_dir / "states" / str(state)
    if not state_dir.is_dir():
        raise SystemExit(f"State {state} not found under {artist_dir / 'states'}")
    copy_picture(state_dir, artist_dir, replace=True)
    return {"restored_state": state, "artist_dir": str(artist_dir)}


def publish(studio: str | pathlib.Path, names: list[str], *, round_label: str | None = None) -> dict:
    studio_path = pathlib.Path(studio).resolve()
    label = round_label or (f"{names[0]}-{names[-1]}" if len(names) > 1 else names[0])
    out = studio_path / "shown" / label
    out.mkdir(parents=True, exist_ok=True)
    items: list[tuple[str, pathlib.Path]] = []
    for name in names:
        src = studio_path / str(name)
        if not (src / "picture.png").is_file():
            continue
        copy_picture(src, out / str(name), replace=True)
        items.append((str(name), out / str(name) / "picture.png"))
    sheet_path = None
    if items:
        sys.path.insert(0, str(HERE))
        import sheet  # noqa: E402
        sheet_path = out / "sheet.png"
        sheet.grid(items, sheet_path)
    return {"shown_dir": str(out), "published": [n for n, _ in items], "sheet": str(sheet_path) if sheet_path else None}


def export_paper_text(studio: str | pathlib.Path, out_path: str | pathlib.Path) -> dict:
    _, conf = settings(studio)
    text = paper(conf["manuscript"], conf.get("label"), conf.get("main", "main.tex"), conf["whole"])
    out = pathlib.Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return {"out": str(out), "chars": len(text)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    ia = sub.add_parser("init-artist")
    ia.add_argument("studio")
    ia.add_argument("number")
    ia.add_argument("--refresh", action="store_true")
    ia.add_argument("--source")
    ia.add_argument("--keep")
    ia.add_argument("--reference")
    ia.add_argument("--form", choices=["first", "second"])
    ia.add_argument("--emphasis")
    ia.add_argument("--scheme")
    ia.add_argument("--colours", "--colors", action="store_true")

    sn = sub.add_parser("snapshot")
    sn.add_argument("studio")
    sn.add_argument("number")
    sn.add_argument("--mark-before", action="store_true")

    rs = sub.add_parser("restore")
    rs.add_argument("studio")
    rs.add_argument("number")
    rs.add_argument("state", type=int)

    pb = sub.add_parser("publish")
    pb.add_argument("studio")
    pb.add_argument("numbers", nargs="+")
    pb.add_argument("--round", dest="round_label")

    pt = sub.add_parser("paper-text")
    pt.add_argument("studio")
    pt.add_argument("out")

    a = ap.parse_args(argv)
    if a.cmd == "init-artist":
        res = init_artist(
            a.studio, a.number, refresh=a.refresh, source=a.source, keep=a.keep,
            reference=a.reference, form=a.form, emphasis=a.emphasis, scheme=a.scheme, colours=a.colours,
        )
    elif a.cmd == "snapshot":
        res = snapshot(a.studio, a.number, mark_before=a.mark_before)
    elif a.cmd == "restore":
        res = restore(a.studio, a.number, a.state)
    elif a.cmd == "publish":
        res = publish(a.studio, a.numbers, round_label=a.round_label)
    else:
        res = export_paper_text(a.studio, a.out)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
