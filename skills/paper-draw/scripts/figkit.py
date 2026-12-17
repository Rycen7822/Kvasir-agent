r"""figkit: matplotlib plots at printed size, with bundled Lexend by default.

Use the slot width in TeX points. Positions run right and down from the top left.
Include the PDF at the slot width. See ../references/plots.md.
"""
import pathlib

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

FONTS = pathlib.Path(__file__).resolve().parents[1] / "assets" / "fonts"
FAMILY = "Lexend"
_profile_faces = []

TEXT_WIDTH = 468.0                 # pt; the slot, set by use(width=...); 468 is 6.5 inches

# Colour: black ink for text and axes; one hue per meaning, the same in every figure of a paper.
INK = "#000000"
GREY = "#5a5a5a"                   # intervals, secondary notes
LEADER = "#3c3c3c"                 # leaders: dark enough to survive print at 0.6 pt
RULE = "#9a9a9a"                   # reference lines
PALE = "#d9d9d9"                   # context marks and light guides
BLUE = "#2166ac"                   # a first kind
ORANGE = "#d97a1e"                 # a second kind, 26 apart from BLUE in L* once BLUE is darkened by a tenth
RANK_ANCHORS = ["#1f2c6e", "#6b74b4", "#c9b28c", "#efd07a"]   # best to worst

MIN_TYPE = 7.0
FS = {"head": 8.0, "title": 8.0, "label": 8.0, "tick": MIN_TYPE, "note": MIN_TYPE, "small": MIN_TYPE}
# Stroke widths in pt at print.
LW = {"spine": 0.8, "tick": 0.8, "line": 1.4, "thin": 0.7, "rule": 0.6, "leader": 0.6, "edge": 0.5, "ring": 0.8}
MARK = 4.5                         # diameter of a point mark; a square mark has the same area
NAMED = 5.4                        # diameter of a mark that is named in the figure
TINT = 0.55                        # a mark that is not named is filled with its colour mixed this far to white
SHADE = 0.35                       # a named mark is filled with its colour mixed this far to black
TICK = 3.0                         # tick length
OFFSET = 5.0                       # the axis lines stand this far off the plotting area, clear of a mark at a limit

# The kinds of point marks: key -> (marker, colour, name in the key). use(kinds=...) replaces them.
KINDS = {"a": ("o", BLUE, "First kind"), "b": ("s", ORANGE, "Second kind")}


def use(width=None, kinds=None, faces=None):
    """Set the slot, point marks and fonts. Custom faces include reg and bold."""
    global TEXT_WIDTH
    manager = font_manager.fontManager
    if faces is None:
        family = FAMILY
        files = [(FONTS / f"Lexend-{style}.ttf", weight) for style, weight in (("Regular", 400), ("SemiBold", 600), ("Bold", 700))]
    else:
        for p in faces.values():
            manager.addfont(str(pathlib.Path(p).resolve()))
        family = font_manager.FontProperties(fname=faces["reg"]).get_name()
        files = [(pathlib.Path(faces[role]).resolve(), weight) for role, weight in (("reg", 400), ("bold", 700))]
    entries = [font_manager.FontEntry(fname=str(p), name=family, weight=w, size="scalable") for p, w in files]
    for entry in _profile_faces:
        manager.ttflist.remove(entry)
    _profile_faces[:] = entries
    manager.ttflist[:0] = entries
    if width:
        TEXT_WIDTH = float(width)
    if kinds:
        KINDS.clear()
        KINDS.update(kinds)
    plt.rcParams.update({
        "font.family": family, "font.size": FS["tick"], "text.color": INK,
        "axes.edgecolor": INK, "axes.labelcolor": INK, "axes.linewidth": LW["spine"],
        "axes.spines.top": False, "axes.spines.right": False, "axes.labelsize": FS["label"],
        "axes.titlesize": FS["title"], "axes.unicode_minus": True,
        "xtick.color": INK, "ytick.color": INK, "xtick.direction": "out", "ytick.direction": "out",
        "xtick.major.size": TICK, "ytick.major.size": TICK,
        "xtick.major.width": LW["tick"], "ytick.major.width": LW["tick"],
        "xtick.major.pad": 2.0, "ytick.major.pad": 2.0,
        "xtick.labelsize": FS["tick"], "ytick.labelsize": FS["tick"],
        "lines.linewidth": LW["line"], "lines.solid_capstyle": "round", "lines.markersize": MARK,
        "legend.frameon": False, "legend.fontsize": FS["note"],
        "mathtext.default": "regular",
        "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none",   # real fonts in the file, never Type 3
        "figure.dpi": 72, "savefig.dpi": 300, "figure.facecolor": "white", "savefig.facecolor": "white",
    })


class Canvas:
    """A figure of width x height points; x runs right and y runs down from the top-left corner."""

    def __init__(self, height, width=None):
        self.W, self.H = float(width or TEXT_WIDTH), float(height)
        self.fig = plt.figure(figsize=(self.W / 72, self.H / 72))

    def axes(self, x, y, w, h, offset=OFFSET):
        """Axes whose plotting area is the box (x, y, w, h); the spines stand `offset` points off it."""
        ax = self.fig.add_axes([x / self.W, 1 - (y + h) / self.H, w / self.W, h / self.H])
        for side in ("left", "bottom"):
            ax.spines[side].set_position(("outward", offset))
        return ax

    def text(self, x, y, s, size=FS["note"], weight="normal", ha="left", va="baseline", color=INK, **kw):
        return self.fig.text(x / self.W, 1 - y / self.H, s, fontsize=size, fontweight=weight, ha=ha, va=va,
                             color=color, **kw)

    def rule(self, x0, x1, y, lw=LW["rule"], color=RULE):
        self.fig.add_artist(Line2D([x0 / self.W, x1 / self.W], [1 - y / self.H] * 2, lw=lw, color=color,
                                   solid_capstyle="butt"))

    def header(self, x, y, s):
        """A bold group header with its baseline at y."""
        self.text(x, y, s, FS["head"], "bold")

    def panel_title(self, x, y, letter, title):
        """'(a)' in bold, then the title at regular weight, with the baseline at y."""
        self.text(x, y, f"({letter})", FS["title"], "bold")
        self.text(x + 14.5, y, title, FS["title"])

    def key(self, x, y, kinds=None, align="right", gap=14.0):
        """The key of the point marks on one line with its baseline at y, ending (align='right') or starting at x."""
        items = []
        for k in kinds or list(KINDS):
            t = self.text(0, y, KINDS[k][2], FS["note"])
            items.append((k, t, text_width(KINDS[k][2], FS["note"])))
        lead = MARK + 3.0                                    # mark, then the space before its name
        total = sum(lead + w for _, _, w in items) + gap * (len(items) - 1)
        cx = x - total if align == "right" else x
        for k, t, w in items:
            marker, color, _ = KINDS[k]
            self.fig.add_artist(Line2D([(cx + MARK / 2) / self.W], [1 - (y - 2.5) / self.H], marker=marker, ls="",
                                       ms=MARK if marker == "o" else MARK * 0.886, mfc=tint(color), mec=color,
                                       mew=LW["edge"], transform=self.fig.transFigure))
            t.set_x((cx + lead) / self.W)
            cx += lead + w + gap

    def save(self, path):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fig.savefig(path)
        plt.close(self.fig)
        print(f"{self.W:g} x {self.H:g} pt -> {path}")
        return path


def text_width(s, size, weight="normal"):
    """Width of a line of text in points, from the glyph outlines (what the PDF prints)."""
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextPath
    family = _profile_faces[0].name if _profile_faces else FAMILY
    box = TextPath((0, 0), s, size=size, prop=FontProperties(family=family, weight=weight)).get_extents()
    return box.x1


def axis_label(name, better=None, sub=None):
    """An axis label with an optional direction of improvement and second line."""
    arrow = {"low": " \u2190", "high": " \u2192", None: ""}[better]
    return name + arrow + (f"\n{sub}" if sub else "")


def frame(ax, xticks, yticks, xfmt="%g", yfmt="%g"):
    """Set the ticks and end each axis line at its first and last tick."""
    ax.set_xticks(xticks)
    ax.set_yticks(yticks)
    ax.set_xticklabels([(xfmt % v).replace("-", "\u2212") for v in xticks])
    ax.set_yticklabels([(yfmt % v).replace("-", "\u2212") for v in yticks])
    ax.spines["bottom"].set_bounds(min(xticks), max(xticks))
    ax.spines["left"].set_bounds(min(yticks), max(yticks))


def tint(color, t=TINT):
    """The colour mixed the fraction t toward white."""
    from matplotlib.colors import to_hex, to_rgb
    r, g, b = to_rgb(color)
    return to_hex((r + (1 - r) * t, g + (1 - g) * t, b + (1 - b) * t))


def shade(color, t=SHADE):
    """The colour mixed the fraction t toward black."""
    from matplotlib.colors import to_hex, to_rgb
    return to_hex(tuple(v * (1 - t) for v in to_rgb(color)))


def points(ax, x, y, kind, named=False):
    """Tint ordinary marks and draw larger, darker named marks on top."""
    marker, color, _ = KINDS[kind]
    d = NAMED if named else MARK
    side = d if marker == "o" else d * 0.886                # equal area for the square
    return ax.scatter(x, y, s=side ** 2, marker=marker, facecolors=shade(color) if named else tint(color),
                      edgecolors="white" if named else color, linewidths=LW["ring"] if named else LW["edge"],
                      zorder=5 if named else 4 - list(KINDS).index(kind) * 0.1, clip_on=False)


def beside(ax, xy, s, side="right", dy=0.0):
    """The name of a mark set next to it, with no leader: the first choice wherever the space is free."""
    gap = NAMED / 2 + 2.8
    dx, ha = (gap, "left") if side == "right" else (-gap, "right")
    return ax.annotate(s, xy, xytext=(dx, dy), textcoords="offset points", ha=ha, va="center",
                       fontsize=FS["note"], linespacing=1.12, zorder=6)


def callout(ax, xy, s, to="up", length=12.0, ha=None, shift=0.0):
    """Label a mark with a straight leader and an optional sideways shift."""
    ux, uy = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0)}[to]
    ax.annotate("", xy, xytext=(ux * length, uy * length), textcoords="offset points", zorder=6,
                arrowprops=dict(arrowstyle="-", lw=LW["leader"], color=LEADER, shrinkA=0.0,
                                shrinkB=NAMED / 2 + 1.4))
    far = length + 1.6
    if uy:
        return ax.annotate(s, xy, xytext=(shift, uy * far), textcoords="offset points", ha=ha or "center",
                           va="bottom" if uy > 0 else "top", fontsize=FS["note"], linespacing=1.12, zorder=6)
    return ax.annotate(s, xy, xytext=(ux * far, shift), textcoords="offset points",
                       ha="left" if ux > 0 else "right", va="center", fontsize=FS["note"], linespacing=1.12,
                       zorder=6)


def stat(ax, s, x=1.0):
    """A statistic about the whole panel, at the top of the plotting area, ending at the axes fraction x."""
    return ax.text(x, 1.0, s, transform=ax.transAxes, ha="right", va="top", fontsize=FS["note"])


def xlabel(ax, s, xticks):
    """The x label, centred on the axis line (which ends at its first and last tick), not on the plotting area."""
    lo, hi = ax.get_xlim()
    return ax.set_xlabel(s, labelpad=3.0, x=((min(xticks) + max(xticks)) / 2 - lo) / (hi - lo))


def reference(ax, y, x0, x1):
    """A horizontal reference line (zero, chance, a baseline) from x0 to x1, in data units."""
    return ax.plot([x0, x1], [y, y], color=RULE, lw=LW["thin"], dashes=(3, 2), zorder=1, solid_capstyle="butt")


# ---------------------------------------------------------------- a ramp in OKLab
_M1 = ((0.4122214708, 0.5363325363, 0.0514459929), (0.2119034982, 0.6806995451, 0.1073969566),
       (0.0883024619, 0.2817188376, 0.6299787005))                  # linear sRGB to LMS
_M2 = ((0.2104542553, 0.7936177850, -0.0040720468), (1.9779984951, -2.4285922050, 0.4505937099),
       (0.0259040371, 0.7827717662, -0.8086757660))                 # cube-rooted LMS to Lab


def to_oklab(h):
    import numpy as np
    from matplotlib.colors import to_rgb
    c = np.array(to_rgb(h))
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.array(_M2) @ np.cbrt(np.array(_M1) @ c)


def from_oklab(o):
    import numpy as np
    from matplotlib.colors import to_hex
    lin = np.clip(np.linalg.inv(np.array(_M1)) @ ((np.linalg.inv(np.array(_M2)) @ o) ** 3), 0, 1)
    return to_hex(np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * lin ** (1 / 2.4) - 0.055))


def ramp(n, anchors=RANK_ANCHORS):
    """Interpolate n colours in OKLab, from best rank to worst by default."""
    import numpy as np
    oks = [to_oklab(a) for a in anchors]
    segs = len(oks) - 1
    out = []
    for u in np.linspace(0, 1, n):
        k = min(int(u * segs), segs - 1)
        t = u * segs - k
        out.append(from_oklab(oks[k] * (1 - t) + oks[k + 1] * t))
    return out
