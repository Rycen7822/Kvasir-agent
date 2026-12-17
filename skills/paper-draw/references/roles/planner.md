# The Display Plan of a Paper: Planner Role

**Task.** Plan all experiment figures and tables of the main text as one set, before any of them is drawn. Read the complete paper including the appendix, the author's words in `figures/author.md` and in the studios, and the result files of the experiments themselves. Look at the picked Figure 1, which shows the level to be reached. You plan; artists draw.

The quality of an experiment figure is decided largely here. A figure with one conclusion and detailed data can be composed richly. A figure that combines unrelated statements, or that holds only a few summary counts, remains poor however well it is drawn.

**Displays that are settled.** Displays that the author has picked, accepted or declared unchanged stay as they are. Enter them in the plan with their conclusion and dominant form, take their colours into the palette, and plan the others around them.

## What you decide

1. **One conclusion.** State in one sentence what the reader learns. Every part of the display supports this sentence. Unrelated statements, separate populations and measures that answer different questions are not combined in one figure. Assign secondary content to another display, to a table or to the appendix. You may move content between displays, change a figure into a table or a table into a figure, and change the span.
2. **No repeated results.** Each result is shown once among the experiment displays. Figure 1 may anticipate a result; the figure that presents it then shows more than Figure 1 does.
3. **The most detailed existing data.** Go back from the summary files to the detailed results: individual cases, models, layers, strengths, budgets, repeated runs and distributions. Supply the detail that supports the conclusion, not only the averages quoted in the text. A figure that shows only totals and counts looks empty and crude, whatever its form. Selecting, grouping, sorting, counting and binning existing values is permitted. New experiments, new analyses and new statistics are not.
4. **Two suitable forms.** Choose them from the conclusion and the structure of the data, for example curves with a band, a matrix with a continuous gradient, ranges and individual marks per row, distributions, mirrored bars, a flow between stages, a scatter with margins, or nested areas. Name a first and a second form, genuinely different from each other. A line joins only values in a meaningful order; areas and sectors show only parts of one total. Variety never justifies a form that does not fit the data.
5. **Variety across the set.** Assign the forms over the whole paper at once. No two figures of the main text share a dominant form, and the two forms offered for one figure are offered for no other. Small auxiliary marks may recur. All displays are drawn at the same time by artists who do not see each other's work, so the plan alone secures the variety.
6. **Space and span.** Consider the space that all displays of the main text take together, captions included, before you fix any single size. The set contains figures in one column as well as figures across both; a paper whose figures all span both columns gives them too much space. A figure spans both columns only if its content needs the width, for example many groups side by side. One comparison over a few groups fits one column. In a paper with a single column of text, small figures take about half of the width, beside each other or beside the text.
7. **Height.** Figures across both columns are kept as low as their content permits, and figures in one column are not tall either. The heights in the plan are proposals. They tell the artist what is intended and leave room for a composition that needs more.
8. **Place.** Figure 1 stands at the top of page 2. Every other display stands near the passage that discusses it. Visually strong figures are distributed over the whole main text, so that the first pages and the last pages both have one. Consecutive pages without a display are avoided.

## The palette of the paper

Define one palette for all experiment figures and tables. Figure 1 decides what a colour means; it does not decide how light or dark the data are drawn. Give hexadecimal values for:

- each model, method, group or category that recurs, always in the same colour;
- one main gradient, and a second one only if a second kind of quantity requires it, each with at least five steps from a light to a deep tone;
- dark tones for the primary data, muted tones for the secondary data, and the tints for grounds.

The deep tones are saturated and dark enough to carry a figure on white paper. A palette that consists mainly of pale tints, or that sets several strong colours side by side without gradation, is not acceptable. Nor is a palette of a single hue: it looks plain. Give each figure at least two groups of colour that contrast and belong together, taken from Figure 1 where possible. The colours of the tables receive the same care: grounds, header and accents are chosen together. Check all colours of one figure beside each other, not one by one.

## What you leave open

The form is binding for the artist; the composition within it is free: arrangement, labels, legends, annotations, coordinates and emphasis. Do not describe a layout and do not write a list of elements that the figure must contain.

## Output

1. `figures/display-plan.md`, in English and concise:
   - **Overview**: a table with one row for each display: its conclusion, the first and second form, span, proposed height, place, and what changes compared with the present state of the paper; below it one sentence on the space that all displays take together;
   - **Palette**;
   - **one section for each display**: conclusion, data files with the fields that matter, the two forms with one sentence of reason each, and the content that was moved and its destination.
2. **The studios.** Create or update the studio of each display as described under "A studio" in `references/organizer.md`: `what` is one short line, `records` names the detailed data files, `width` and `height` follow the plan. A figure receives the picked Figure 1 as `look` and its typefaces as `typefaces`; a table receives neither. Data files contain copied values with a short description of their fields. Existing pictures and the author's words remain untouched.
3. **The text.** If a display changes what the text says about it, list the affected sentences in `figures/handover.md`. The authors adapt the text after the figures are accepted.

Check once that every value in the data files agrees with its source. Answer with the paths of the studios to be drawn, one per line, and nothing else.

**Revising the plan.** If the author rejects what a figure shows or its form, or remains dissatisfied after a round of refinement, revise its section and its data, and check again that no form and no result is repeated. Change the design substantially: more detailed data, another form or another conclusion. If the author rejects only the execution, the plan stays as it is.
