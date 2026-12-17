# Plots with the kit

`scripts/figkit.py` (inside this skill's `scripts/` directory) draws a plot in matplotlib at its printed size, laid out in points. It handles the mechanics and prescribes no appearance. Any other method is equally acceptable.

```python
import sys; sys.path.insert(0, "/path/to/paper-draw/scripts")
import figkit as K
K.use(width=487.82, kinds={"a": ("o", K.BLUE, "Decision models"), "b": ("s", K.ORANGE, "Backbones")},   # marks and their names in the key
      faces={"reg": "fonts/X-Regular.ttf", "bold": "fonts/X-Bold.ttf"})                                 # default: Lexend
c = K.Canvas(height=200)                    # the width is the slot's; x runs right and y down from the top left, in points
ax = c.axes(44, 30, 180, 112)               # x, y, width, height of the plotting area
K.points(ax, xs, ys, "a"); K.beside(ax, (84.7, 0.23), "Model A")
K.frame(ax, [40, 60, 80], [0, 0.4, 0.8], yfmt="%.1f"); ax.set_ylabel(K.axis_label("Brier score", better="low"))
c.save("picture.pdf")
```

| call | what it does |
|---|---|
| `Canvas.text`, `.rule`, `.header`, `.panel_title`, `.key` | words, lines and the key of the marks, placed in points |
| `K.points(..., named=True)` | marks of one kind; a named mark larger, with a white edge, on top |
| `K.beside`, `K.callout` | a name next to its mark; a name on a straight leader |
| `K.frame`, `K.xlabel`, `K.stat`, `K.reference` | ticks with the axis line ending at them, a label centred on that line, a number for the panel, a dashed line |
| `K.axis_label(name, "low" or "high", second_line)` | an arrow toward better along the axis |
| `K.ramp(n, anchors)`, `K.tint`, `K.shade` | colours in even steps of lightness between given ends; a colour toward white or black |
| `K.text_width(s, size, weight)` | the width of a text as it prints |

## Known problems

- The slot: the width is `\the\textwidth` or the column width, measured in the compiled paper; the figure is included with `width=\linewidth`.
- A text measured with the screen renderer comes out too narrow and runs off the page: `K.text_width` measures the outlines.
- `K.shade` turns orange into brown and blue into navy: a mark that must read as its kind takes the full colour.
- An x label is centred on the plotting area, not on the axis line, unless `K.xlabel` sets it.
- `tight_layout` moves what was placed; leave it off.
- A hatch fill is read by `figcheck.py` as lines through text.
- matplotlib prints CFF (`.otf`) outlines of CJK faces blank with `pdf.fonttype: 42`: convert the face to TrueType first.
- Vertical names under many columns are uncomfortable to read. Transpose the chart so that names run horizontally.
