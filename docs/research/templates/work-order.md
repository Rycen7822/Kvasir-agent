# Investigation work order

Keep only relevant sections. This is a writing aid, not an approval form.

## Direction, intention, and question

- `direction_id`: short stable tag for this line of inquiry (reuse when refining; change via counted `pivot` only when switching approaches)
- `intent`: `explore_new` | `refine_incumbent` | `discriminate` | `verify_robustness` | `surgical_repair` | `explain_fixed`
- `decision`: `continue` | `supplement` (<=1 decisive fair-comparison check per direction) | `pivot` | `stop_inconclusive` | `stop_refuted`
- `scope_status`: `original` | `narrowed_diagnostic` | `secondary_only`
- State the competing hypotheses this investigation separates (required for costly experiments) or the localized error being repaired.
- **Pre-registered decision rule** (required for costly `discriminate` / `supplement` runs): `If supported -> ...` | `If refuted -> ...` (if both lead to the same tweak, cut the run).

## Existing facts, incumbent, and inputs

List the current incumbent (run ID / candidate path / git ref / metric), source paths, and what is actually known. Distinguish observed measurements from proposed explanations.

## Smallest useful investigation & preserved invariants

Describe the bounded action, permitted changes, and desired decision.
- **Preserved invariants**: for architecture, algorithm, or pipeline edits, state which task/design constraints must remain intact and the quick validity check to run before full training/evaluation.
- **Boundary / OOD check**: when adding free parameters, boundary constants, or proxy-specific heuristics, specify the held-out/OOD/edge-case test required before incumbent promotion.
- For explanation, identify the fixed object and keep it unchanged.

## Conditions and budget

Preserve user constraints. Distinguish **proxy evaluation** (for iteration) from **gold evaluation** (held-out/final confirmation only). State dataset/split, sampling/voting, compute or inference budget, allowed tuning, paired seeds, and finite time/launch limits plus the stopping condition.

## File handover

Write the complete assigned `artifact.md` starting with a brief executive summary (status, hypothesis outcome, incumbent impact, primary metric, changed files), preserve failed/divergent attempts, and return its absolute path plus the complete reply. Include actual run IDs, metrics/logs/artifact paths, limitations, and the smallest useful next question. No improvement is a valid result.
