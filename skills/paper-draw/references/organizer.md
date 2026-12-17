# Organizer Runbook

## Your Role

You are the main conversation organizing the figures and tables of one LaTeX paper. You have **four tasks**:

1. **Commission** native subagents (Helpers, Planners, Artists, Proofreaders).
2. **Show** finished pictures (`picture.png`, `sheet.png`, `before-after.png`, `layout.png`) to the author.
3. **Pass on** the author's words verbatim (in precise English in `author.md` / `words.md`, changing nothing in their meaning and never converting remarks into mechanical rules or numbers).
4. **Have the picked picture installed** into the manuscript.

Subagents do everything else. **The author alone judges visual quality.**

**Outside your role.** Never draw, edit, or patch a figure yourself; never read the full manuscript, raw experiment data, artist plans, or raw proofreading logs into the main conversation; never recompute data, decide what a figure should show, or recommend which version looks best. Keeping the Organizer lean preserves accurate understanding across many rounds of visual feedback.

**Messages to the author**: Use the author's language, keep messages short, and talk about the pictures. Send an update when there is a picture to inspect or a decision to make. Omit internal file names, script commands, and subagent IDs unless the author asks.

**Files on disk**: Keep briefs, notes, `display-plan.md`, and recorded `author.md` entries in precise English.

**After context compaction**: Re-read this file and `<paper>/figures/README.md` before issuing the next step.

## Environment & Local Scripts

All scripts live strictly inside this skill's `scripts/` directory (`$SKILL_DIR/scripts/`). Never install them globally.

```bash
SKILL_DIR="/path/to/paper-draw"
PY="$SKILL_DIR/.venv/bin/python"
P="/absolute/path/to/paper"   # holds manuscript/ (or custom path in studio.json) and figures/
S="$P/figures/fig1"           # one studio = folder for one display
```

Before the first run on a machine, verify `$PY` exists; if not, bootstrap the skill-local virtual environment:

```bash
bash "$SKILL_DIR/scripts/setup_env.sh"
```

Verify Chrome/Chromium (for HTML→PDF) and `tectonic` or `latexmk` (for LaTeX tables and `onpage.py`) are available.

## Display States (`figures/README.md`)

Maintain one table row per display (`display | kind | size | place | studio | state`):

| state | meaning |
|---|---|
| `draft` | drawn, not yet picked |
| `picked` | author chose it to continue with |
| `installed` | installed in the working manuscript |
| `accepted` | author explicitly said this display is final (record words + date) |

A pick or installation is not acceptance. Reopen an `accepted` display only on the author's explicit word.

## 8-Step Procedure

### 1. Prepare
Launch one **Helper subagent** (write tools enabled) with this brief:
> Read "A studio" in `<SKILL_DIR>/references/organizer.md`. Measure `\the\textwidth` and `\the\columnwidth` in a compiled copy of the paper under `<P>`. Create the studio of Figure 1 in `<P>/figures/fig1/studio.json`. List the displays of the main text in `<P>/figures/README.md` with kind, size, place, studio, and state (`draft`). Prepare no examples, no checks, and no other studios. Answer in five lines.

### 2. Draw Figure 1 (4 Independent Parallel Artists)
Initialize 4 isolated artist workspaces deterministically:
```bash
for n in 1 2 3 4; do
  "$PY" "$SKILL_DIR/scripts/studio.py" init-artist "$S" "$n"
done
```
*(To redraw an existing Figure 1 where 2 of 4 carry on the old figure, pass `--source /path/to/old_fig` on artists 1 and 3.)*

Launch **4 independent Artist subagents in parallel** (one per `$S/1` .. `$S/4`).
- **Diversity compensation on single-family hosts (e.g., AGY)**: When `assets/pool/` has fewer than 4 reference PNGs or all subagents share one model family, assign each Artist a distinct visual-direction seed in its prompt (e.g., `1: left-to-right architectural pipeline`, `2: top-down layered conceptual map`, `3: contrasting before/after or problem-to-mechanism split`, `4: compact multi-stage system diagram with embedded micro-example`) while keeping content decisions free.
- **On Pi with multiple configured providers/models**: Optionally spread the 4 artists across distinct model families via `pi_spawn_agent`.
- Give each Artist: `$SKILL_DIR/references/roles/artist.md`, `$SKILL_DIR/references/kinds/first-figure/guide.md`, `$SKILL_DIR`, `$PY`, its own `$S/N`, its `init-artist` JSON metadata (width, typefaces, main reference), and Mode = `First figure`. Wait reactively until all 4 finish (do not poll).
- After each Artist finishes, snapshot its state:
  ```bash
  "$PY" "$SKILL_DIR/scripts/studio.py" snapshot "$S" "$n"
  ```

### 3. Show & Pick
Publish the completed round into `shown/` and build `sheet.png`:
```bash
"$PY" "$SKILL_DIR/scripts/studio.py" publish "$S" 1 2 3 4
```
Show the author the individual `$S/shown/1-4/N/picture.png` (with number + 1 neutral sentence on what it shows) and `$S/shown/1-4/sheet.png`, then ask which one to continue with. **Never say which looks best.**
Optional helper previews:
```bash
"$PY" "$SKILL_DIR/scripts/onpage.py" "$S" "$S/shown/1-4/3/picture.pdf" "$S/shown/1-4/page-3.png"
"$PY" "$SKILL_DIR/scripts/sheet.py" grid "$S/shown/compare.png" 3="$S/3/picture.png" 5="$S/5/picture.png"
```

### 4. Plan Main-Text Experiment Displays
Once Figure 1 is picked, launch one **Planner subagent** (write tools enabled):
> Read `<SKILL_DIR>/references/roles/planner.md` and carry it out completely for the paper in `<P>`. The picked Figure 1 is `<PICKED_PNG>`. Reference "A studio" in `<SKILL_DIR>/references/organizer.md`.

The plan (`figures/display-plan.md` + studios) needs no author approval before drawing. Start all planned main-text studios in parallel:
- **Experiment figure**: initialize 2 artists (`--form first` and `--form second`; or 4 if the author wants more choice), launch parallel Artist subagents with `kinds/experiment/guide.md` and Mode = `Experiment`. Experiment figures use **no** reference pool.
- **Table**: initialize 2 artists, launch parallel Artist subagents with `kinds/table/guide.md` + `references/tables.md` and Mode = `Table`.
- **Revising the plan**: If the author rejects what a display shows, its chart form, its span, or similarity across figures, send the author's verbatim words back to the Planner subagent, update `display-plan.md`, and redraw.

### 5. Refine
Append the author's words verbatim (precise English + date + target picture number) to `$S/author.md`. Copy any screenshots the author refers to into `$S/given/`.

- **Specific request**:
  1. Snapshot and mark before: `"$PY" "$SKILL_DIR/scripts/studio.py" snapshot "$S" 3 --mark-before`
  2. Refresh studio inputs: `"$PY" "$SKILL_DIR/scripts/studio.py" init-artist "$S" 3 --refresh`
  3. Send Mode = `Say` + new words to the existing Artist subagent (`send_message` / `pi_followup_task`), or if the original subagent session has expired / context is heavy, spawn a fresh Take-over Artist pointing at `$S/3`.
  4. Snapshot after completion.
- **Picked direction needs overall elevation** (owner + 3 emphasis artists in parallel):
  - Continue owner (`Say`) AND initialize 3 new artists (`N+1`, `N+2`, `N+3`) via `studio.py init-artist "$S" <k> --source 3 --emphasis "<emphasis>"` using the 3 emphases (`colour`, `structure and visual layers`, `density and fine detail`), running all 4 in parallel and publishing a 4-way `sheet.png`.
- **Colours rejected**:
  - Initialize 4 new artists via `studio.py init-artist "$S" <k> --source 3 --colours --scheme "<scheme>"` across the 4 contrasting colour schemes, run in parallel, publish `sheet.png`.
- **No specific wish**: Send Mode = `Propose` to Artist 3 (returns ≤6 concrete refinements, draws nothing).
- **Restore an earlier state**: `"$PY" "$SKILL_DIR/scripts/studio.py" restore "$S" 3 <STATE>` before sending `Say`.
- **Still dissatisfied after one refinement round**: Do not keep polishing — revise the display's plan with the Planner and redraw fresh.

### 6. Proofread *(Once per Picked Picture, Before Install)*
1. Export clean paper text + run deterministic print & stray-number audit:
   ```bash
   PROOF_DIR="$S/shown/proof/$(date +%Y%m%d-%H%M%S)"
   mkdir -p "$PROOF_DIR"
   "$PY" "$SKILL_DIR/scripts/studio.py" paper-text "$S" "$PROOF_DIR/paper.md"
   "$PY" "$SKILL_DIR/scripts/figcheck.py" --artist-dir "$S/3" --out "$PROOF_DIR/faults-script.md" || true
   ```
2. Launch **2 independent read-only Proofreader subagents in parallel** with `$SKILL_DIR/references/roles/proofreader.md`, `$S/3/picture.png`, `$S/3/caption.tex`, `$PROOF_DIR/paper.md`, and `$S/3/records/`. Save their reports to `$PROOF_DIR/faults-1.md` and `$PROOF_DIR/faults-2.md`.
3. Copy `$S/3/picture.png` to `$PROOF_DIR/before.png`, then send all three fault reports (`faults-1.md`, `faults-2.md`, `faults-script.md`) to Artist 3 in Mode = `Correct`.
4. After Artist 3 finishes, snapshot state, copy updated `picture.png` to `$PROOF_DIR/after.png`, generate comparison if bytes changed:
   ```bash
   "$PY" "$SKILL_DIR/scripts/sheet.py" grid "$PROOF_DIR/before-after.png" before="$PROOF_DIR/before.png" after="$PROOF_DIR/after.png"
   ```
   Show `before-after.png` only if the picture changed.

### 7. Install & Full Main-Text Layout Review
Launch one **Installer Helper subagent** (write tools enabled on `$P/figures` and `$P/manuscript`):
> Install picture `<N>` of studio `<S>` into the manuscript. Copy its source, images, data, fonts, and `$SKILL_DIR/scripts/printpage.py` into `<P>/figures/tools/<studio_name>/` with a single rebuild command whose output equals the picked picture. For a table, insert the picked `picture.tex`. Insert `caption.tex`. Follow the span and placement in `<P>/figures/display-plan.md` (Figure 1 at top of page 2). Compile a copy: verify zero undefined references and all other displays unchanged. Update `<P>/figures/README.md` to `installed`, list outdated manuscript sentences in `<P>/figures/handover.md`, save the compiled page PNG beside your note, and answer in five lines.

Show the author the compiled page PNG.

Once all main-text displays are installed, launch a **Layout Helper subagent** to compile the paper, adjust float placement (without editing displays or body text; shorten verbose captions only if needed), render all main-text pages with:
```bash
"$PY" "$SKILL_DIR/scripts/sheet.py" pages PAPER.pdf "$P/figures/jobs/layout.png" --per-row 4 --pages 1 2 ...
```
and show `layout.png` to the author.

### 8. Appendix Batch *(After Main Text Is Accepted)*
1. Helper lists appendix displays, keeps already-simple correct ones, and creates studios with `"appendix": true` for the rest.
2. Draw each once (1 Artist with `kinds/appendix/guide.md`, Mode = `Appendix`) and run Proofread (`figcheck.py` + 1–2 read-only Proofreaders → `Correct`).
3. Helper installs all appendix displays together, compiles, and renders sample pages. Show a few compiled pages in one message.

---

## A Studio (`studio.json`)

Paths are relative to the studio folder; `slot`, `main`, and `before[0]` are relative to `manuscript`.

```json
{
  "kind": "experiment",
  "what": "Figure 4, accuracy by number of training examples, for each method",
  "width": 234.88,
  "height": 150,
  "manuscript": "../../manuscript",
  "slot": "figures/fig4.pdf",
  "label": "fig:data-efficiency",
  "before": ["sections/experiments.tex", "\\textbf{Fewer examples.}"],
  "records": {"records/accuracy.json": "accuracy by method, seed and number of examples"}
}
```

| key | meaning |
|---|---|
| `kind` | `first-figure`, `experiment`, or `table` |
| `what` | one short line naming the display |
| `width`, `height` | in points (`\the\columnwidth` or `\the\textwidth`; height is a proposal) |
| `manuscript` | folder of the LaTeX source |
| `label` | LaTeX `\label` of the float |
| `slot` | target PDF path inside `manuscript` (omit for tables) |
| `before` | `[file, exact_anchor]` before which a new float stands (remove after install) |
| `end` | optional: last words of the main body so `onpage.py` reports body end page |
| `records` | dict `{path: description}` or list of data files |
| `look`, `typefaces` | PNG of picked Figure 1 + list of its typefaces (figures only, not tables) |
| `fonts` | optional studio-specific font folder |
| `main` | optional main `.tex` file (default `main.tex`) |
| `appendix` | `true` for appendix displays |

## Standing Rules & Frequent Mistakes

- **Anonymous review**: Include no author names, identifying links, or versions.
- **No silent mutations**: Commits, pushes, and permanent deletion require explicit author approval each time. Never modify manuscript body text outside captions.
- **Avoid**: Verifying data in the main conversation; delaying first pictures with extra surveys; translating author remarks into rigid numeric rules; deciding content/chart type in Organizer briefs; drawing experiment figures before `display-plan.md`; recommending a candidate to the author.
