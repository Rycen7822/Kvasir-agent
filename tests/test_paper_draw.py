"""Behavioral tests for paper-draw's skill-local deterministic scripts."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "paper-draw" / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"kvasir_paper_draw_{name}", SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_manuscript(root: Path) -> Path:
    ms = root / "manuscript"
    (ms / "sections").mkdir(parents=True)
    (ms / "main.tex").write_text(
        r"""\documentclass{article}
\title{Demo Paper}
\begin{document}
\begin{abstract}We achieve 91.4\% accuracy on 1200 cases.\end{abstract}
See overview (Figure~\ref{fig:overview}) and details in Table~\ref{tab:main}.
\begin{figure*}[t]
\includegraphics{old.pdf}
\caption{Old overview figure.}
\label{fig:overview}
\end{figure*}
\input{sections/method}
\appendix
\section{Extra Proofs}
Appendix secret value 9999.
\end{document}
""",
        encoding="utf-8",
    )
    (ms / "sections" / "method.tex").write_text(
        "Method achieves 0.842 F1 across 4 benchmarks.\n",
        encoding="utf-8",
    )
    return ms


def test_studio_init_strips_appendix_and_target_float_for_figure1_and_supports_snapshot_restore(tmp_path):
    studio_mod = _load("studio")
    _make_manuscript(tmp_path)

    records_file = tmp_path / "figures" / "fig1" / "records" / "summary.json"
    records_file.parent.mkdir(parents=True)
    records_file.write_text(json.dumps({"acc": 91.4}), encoding="utf-8")

    studio_dir = tmp_path / "figures" / "fig1"
    (studio_dir / "studio.json").write_text(
        json.dumps(
            {
                "kind": "first-figure",
                "what": "Figure 1 overview",
                "width": 468.0,
                "height": 220.0,
                "manuscript": "../../manuscript",
                "slot": "figures/fig1.pdf",
                "label": "fig:overview",
                "records": {"records/summary.json": "main accuracy"},
            }
        ),
        encoding="utf-8",
    )

    info = studio_mod.init_artist(studio_dir, "1")
    artist_dir = Path(info["artist_dir"])
    assert info["main_reference"] == "trustgen-f1.png"
    assert (artist_dir / "pool" / "trustgen-f1.png").is_file()
    assert (artist_dir / "records" / "summary.json").is_file()

    copied_main = (artist_dir / "paper" / "main.tex").read_text(encoding="utf-8")
    assert "Old overview figure." not in copied_main
    assert "(Figure~\\ref{fig:overview})" not in copied_main
    assert "Table~\\ref{tab:main}" in copied_main
    assert "Appendix secret value 9999" not in copied_main
    assert (artist_dir / "paper" / "sections" / "method.tex").is_file()

    # Snapshot + mutate + restore cycle
    (artist_dir / "picture.html").write_text("<h1>v1</h1>", encoding="utf-8")
    (artist_dir / "caption.tex").write_text("Version one.", encoding="utf-8")
    snap1 = studio_mod.snapshot(studio_dir, "1")
    assert snap1["state"] == 1
    (artist_dir / "picture.html").write_text("<h1>v2</h1>", encoding="utf-8")
    studio_mod.snapshot(studio_dir, "1")
    studio_mod.restore(studio_dir, "1", 1)
    assert (artist_dir / "picture.html").read_text(encoding="utf-8") == "<h1>v1</h1>"

    # Experiment studio keeps appendix and omits reference pool
    exp_dir = tmp_path / "figures" / "fig2"
    exp_dir.mkdir(parents=True)
    (exp_dir / "studio.json").write_text(
        json.dumps(
            {
                "kind": "experiment",
                "what": "Figure 2 ablations",
                "width": 234.88,
                "manuscript": "../../manuscript",
                "slot": "figures/fig2.pdf",
                "label": "fig:ablation",
            }
        ),
        encoding="utf-8",
    )
    exp_info = studio_mod.init_artist(exp_dir, "1", form="first")
    assert exp_info["main_reference"] is None
    assert not (Path(exp_info["artist_dir"]) / "pool").exists()
    assert "Appendix secret value 9999" in (Path(exp_info["artist_dir"]) / "paper" / "main.tex").read_text(encoding="utf-8")


def test_figcheck_strays_and_missing_deliverables(tmp_path):
    figcheck_mod = _load("figcheck")
    sources = ["Method achieves 0.842 F1 and 91.4% accuracy on 1,200 cases."]
    # 84.2 matches 0.842*100, 91 matches rounded 91.4, 1200 matches 1,200; 73.5 and 2048 are stray.
    odd = figcheck_mod.strays_from_text("F1 84.2 Acc 91.4 N=1200 Hallucinated 73.5 and 2048", sources)
    assert odd == ["2048", "73.5"]

    # Missing deliverables fail closed with an explicit ERROR.
    _make_manuscript(tmp_path)
    studio_dir = tmp_path / "figures" / "fig1"
    artist_dir = studio_dir / "1"
    artist_dir.mkdir(parents=True)
    (studio_dir / "studio.json").write_text(
        json.dumps({"kind": "first-figure", "what": "Fig 1", "width": 468.0, "manuscript": "../../manuscript", "label": "fig:overview"}),
        encoding="utf-8",
    )
    _, found = figcheck_mod.check_artist_dir(artist_dir)
    assert any(lvl == "ERROR" and grp == "files" and "picture.pdf" in msg for lvl, grp, msg in found)
