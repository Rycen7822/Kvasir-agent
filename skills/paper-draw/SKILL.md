---
name: paper-draw
description: >-
  Manual-only multi-artist workflow for designing, drawing, refining,
  proofreading, and installing LaTeX paper figures and tables via native
  subagents and skill-local vector PDF/LaTeX scripts.
disable-model-invocation: true
license: Apache-2.0
---

# Paper-Draw — LaTeX Paper Figures & Tables *(Manual-Only)*

Multi-artist workflow for Figure 1, experiment figures/tables, and appendix displays. **Invoke only via explicit command** (`/paper-draw` in AGY, `/skill:paper-draw` in Pi). Not for writing paper body text.

## 1. Skill-Local Scripts & Env *(Never Global)*

All scripts and assets (`scripts/`, `assets/fonts/`, `assets/pool/`) stay strictly under `<SKILL_DIR>`. Never install scripts or Python deps globally. Requires host **Chrome/Chromium** (`CHROME=...` if off PATH) and **`tectonic` or `latexmk`**.

```bash
bash <SKILL_DIR>/scripts/setup_env.sh                            # isolated <SKILL_DIR>/.venv
PY="<SKILL_DIR>/.venv/bin/python"
$PY <SKILL_DIR>/scripts/studio.py init-artist "$S" 1             # isolated artist dir
$PY <SKILL_DIR>/scripts/printpage.py "$S/1/picture.html"         # .html/.py/.tex -> PDF + 3x PNG
$PY <SKILL_DIR>/scripts/figcheck.py --artist-dir "$S/1"          # print + stray-number gate
$PY <SKILL_DIR>/scripts/studio.py publish "$S" 1 2 3 4           # shown/ + sheet.png
$PY <SKILL_DIR>/scripts/onpage.py "$S" "$S/shown/1-4/3/picture.pdf" out.png
```

## 2. Roles & Native Subagents

- **Organizer (main conversation)**: Commissions subagents, shows PNGs (`picture.png`, `sheet.png`, `before-after.png`, `layout.png`), records verbatim author words in `author.md` (no rigid numeric rules), triggers install. **Never** draw/edit displays, read full manuscripts/raw data, or recommend a favorite (**author alone judges**).
- **Subagents** *(no external `claude`/`codex` CLIs)*:
  - **AGY**: `invoke_subagent` (`self` for Helpers/Planners/Artists; `research`/read-only for Proofreaders), `send_message` (`Say`/`Correct`/`Propose`), reactive wakeup, `read_file` for 3x PNGs, `image-generator` for small white-bg illustrations (fallback: SVG). Compensate single-family diversity via distinct `assets/pool/` refs + visual-direction seeds.
  - **Pi**: `subagent-pi` (`pi_spawn_agent`, `pi_followup_task`/`pi_send_message`, `pi_wait_agent`); spread parallel Artists across distinct configured models when available.
- **Context guard**: Cap each Artist turn at **≤4 print-inspect passes**; snapshot via `studio.py snapshot`; spawn fresh `Take over` Artist for major redesigns.

## 3. 8-Step Flow

Read first: [organizer.md](references/organizer.md) → `<paper>/figures/README.md` (if present) → [standards.md](references/standards.md).

1. **Prepare**: Helper measures `\the\textwidth`/`\the\columnwidth`, writes `figures/fig1/studio.json` & `figures/README.md`.
2. **Draw Figure 1**: `studio.py init-artist` ×4 → 4 parallel Artists (`artist.md` + `first-figure/guide.md`, no appendix) → `figcheck.py` → `snapshot` → `publish`.
3. **Show & Pick**: Show candidates + `sheet.png`; author picks one.
4. **Plan & Draw Main**: Planner (`planner.md`) writes `figures/display-plan.md` (1 conclusion/display, detailed data, non-repeating forms, unified palette) + studios → draw main displays in parallel (2 Artists each: `first`/`second` form).
5. **Refine**: Append author words to `author.md` → `Say`, owner + 3 parallel `Emphasis` (`colour`/`layers`/`density`), 4 parallel `Colours`, `Propose` (≤6), or `studio.py restore`.
6. **Proofread** *(once per pick)*: `figcheck.py --artist-dir` + 2 read-only Proofreaders (`proofreader.md`) → owner `Correct` → show `before-after.png` if changed.
7. **Install & Layout**: Helper copies reproducible source + `printpage.py` to `figures/tools/`, installs float/caption, compiles page PNG, then renders `layout.png`.
8. **Appendix Batch**: After main text is accepted, draw simple appendix displays (1 Artist + proofread) and install together.

## 4. References

[organizer.md](references/organizer.md) · [standards.md](references/standards.md) · [artist.md](references/roles/artist.md) · [planner.md](references/roles/planner.md) · [proofreader.md](references/roles/proofreader.md) · [first-figure](references/kinds/first-figure/guide.md) · [experiment](references/kinds/experiment/guide.md) · [table](references/kinds/table/guide.md) · [appendix](references/kinds/appendix/guide.md) · [plots.md](references/plots.md) · [tables.md](references/tables.md) · [NOTICE](NOTICE).
