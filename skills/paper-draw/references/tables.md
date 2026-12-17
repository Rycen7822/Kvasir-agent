# Tables in LaTeX

Write the table body in `picture.tex` from the data, in the typeface of the paper's body text. The instructions for the table decide how much colour it may carry.

## Two established styles

The banded style is the basis for tables of the main text, the open style for tables of the appendix.

- **Open**: booktabs rules only, `@{}` at the flush edges. A group heading is `\addlinespace[3pt]`, a row `\multicolumn{n}{@{}l@{}}{\textbf{Name}}`, then `\cmidrule(l{0pt}r{0pt}){1-n}`.
- **Banded**: a tinted header and pale alternating bands that meet the rules. `\setlength{\aboverulesep}{0pt}\setlength{\belowrulesep}{0pt}` inside the table and no `@{}` edges, else the bands overhang or leave white gaps. Header rows get `\rowcolor`, a top strut `\rule{0pt}{1.12em}` and a bottom strut `\rule[-0.42em]{0pt}{0pt}` in plain cells (a strut inside `\multicolumn` is skipped). The alternation starts anew under each group heading; rows that form one result share one band.

Bars in cells are adjacent segments `\textcolor{name}{\rule{W}{H}}` in an `l` column, with widths proportional to the values, a common full length and a pale segment for the remainder. Their scale stands in the header.

Headers are stacked, never hyphenated; a word repeated down a column gives way to what differs; a label that wraps gets a wider column.

## Known problems

- A `\multicolumn{1}{c}{...}` wider than its `p` column silently widens the table, and `tabularx` then shrinks the X column: measure stacked headers in the PDF.
- A negative `\multirow[t]{-n}` centres a name over its rows; a three-line cell in two rows raises a harmless overfull vbox.
- A strut in an `m` column moves the baseline of its row: give the struts to the first value cell.
- TikZ's bounding box leaves out the line width: marks in a cell are filled shapes without strokes.
- Short coloured rules before row names read as list dashes; a chip of 0.55 em by 3 pt does not.
- A float placed with `[p]` can cost a page. When a float is moved out of the running text, the blank line between the paragraphs stays.
- The closing `\vspace` of a generated table stands in its generator, or a rebuild loses it.

## At the installation

A generated table is regenerated, never edited by hand, and a restyle changes no number: compare old and new cell by cell by script, look at overfull boxes, and look at the pages before and after.
