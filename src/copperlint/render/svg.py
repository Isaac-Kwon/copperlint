# ruff: noqa: E501
"""Deterministic SVG of a board: outline, courtyards, pads, labels, copper and violation overlays.

Frames and units
----------------
The drawing lives in the board-local frame (KiCad board coordinates minus ``BoardStatic.origin``):
x right, y down, 1 SVG user unit = 1 mm. Integer nanometres are converted once, by ``_mm``, which rounds
half to even to 0.1 um and never goes through a float. Floats appear only for arc geometry and for
marker sizes that depend on the pixel scale. The same inputs give the same bytes.

Sides
-----
``side="top"`` draws top-side parts only, ``"bottom"`` draws bottom-side parts only and views the board
from below (x is mirrored). ``"both"`` draws everything in the top view; bottom parts are dimmed with
dashed courtyards. Footprints that are not on the viewed side are never dropped from the model, only
from the picture.

Violation frames
----------------
Every violation ``at_mm`` is in KiCad board coordinates (the report schema says so); the origin is
subtracted to get the board-local frame.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape, quoteattr

import numpy as np

from copperlint.core.geometry import (
    courtyards_on_board,
    pad_abs_angle,
    pad_box_on_board,
    pad_center_on_board,
)
from copperlint.core.model import (
    Arc,
    BoardStatic,
    Footprint,
    Pad,
    PadShape,
    Placement,
    Polygon,
    Routing,
    Side,
    Track,
    Via,
    Zone,
)
from copperlint.core.units import NM_PER_MM, div_round, mm_to_nm
from copperlint.render.report import Mark

BBox = tuple[int, int, int, int]
"""``(x0, y0, x1, y1)`` in board-local nm."""

TIER_COLOUR = {"HARD": "#d81b3c", "SOFT": "#f08c00", "MANUAL": "#7048e8"}
HIGHLIGHT_COLOUR = "#0aa5c0"
COPPER = {"top": "#c83434", "bottom": "#4d7fc4"}
COURTYARD = {"top": "#a020a0", "bottom": "#2060b0"}
OUTLINE_STROKE = "#b8a000"
DIM_OPACITY = "0.4"
LEGEND_ROW_PX = 18
LEGEND_PAD_PX = 10
MARKER_PX = 10
MAX_LEGEND_TEXT = 120

SIDES = ("top", "bottom", "both")


@dataclass(frozen=True, slots=True)
class RenderOptions:
    side: str = "both"
    """``top``, ``bottom`` or ``both``."""
    highlight: tuple[str, ...] = ()
    """Reference designators to ring."""
    crop: BBox | None = None
    """Board-local nm box to show instead of the whole board (margin is added)."""
    margin_nm: int = 2 * NM_PER_MM
    width_px: int = 1200
    tracks: bool = True
    zones: bool = True
    labels: bool = True
    focus: str | None = None
    """Violation id: crop to it and draw only that violation."""
    legend_max: int = 40
    omit: frozenset[str] = frozenset()
    """Component keys left out of the picture (footprint, label and highlight)."""

    def __post_init__(self) -> None:
        if self.side not in SIDES:
            raise ValueError(f"side must be one of {SIDES}, got {self.side!r}")
        if self.width_px < 100:
            raise ValueError("width_px must be at least 100")


# --------------------------------------------------------------------------- number formatting


def _mm(nm: int) -> str:
    """Nanometres as millimetres, at most 4 decimals, no trailing zeros, no ``-0``."""
    q = div_round(int(nm), 100)
    s = f"{abs(q) // 10_000}.{abs(q) % 10_000:04d}".rstrip("0").rstrip(".")
    return "-" + s if q < 0 and s != "0" else s


def _f(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


# --------------------------------------------------------------------------- geometry helpers


def _bbox_of(points: np.ndarray) -> BBox:
    return (
        int(points[:, 0].min()),
        int(points[:, 1].min()),
        int(points[:, 0].max()),
        int(points[:, 1].max()),
    )


def _union(a: BBox | None, b: BBox) -> BBox:
    if a is None:
        return b
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _intersects(a: BBox, b: BBox) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def footprint_bbox(static: BoardStatic, placement: Placement, i: int) -> BBox:
    """Board-local box of footprint row ``i``: its courtyards and pad boxes, else a 1 mm box at its origin."""
    top, bottom = courtyards_on_board(static, placement, i)
    chunks = [p.pts for p in (*top, *bottom)]
    x, y = int(placement.x[i]), int(placement.y[i])
    rot, side = int(placement.rot[i]), int(placement.side[i])
    for pad in static.footprints[i].pads:
        chunks.append(pad_box_on_board(pad, x, y, rot, side).pts)
    if not chunks:
        h = NM_PER_MM // 2
        return (x - h, y - h, x + h, y + h)
    return _bbox_of(np.concatenate(chunks, axis=0))


def _centre(b: BBox) -> tuple[int, int]:
    return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)


def _ref_rows(static: BoardStatic, mark: Mark) -> list[int]:
    """Footprint rows of a violation: by component id first, else by reference designator."""
    rows: list[int] = []
    for k, key in enumerate(mark.ids):
        i = static.index.get(key)
        if i is None and k < len(mark.refs):
            i = _row_of_ref(static, mark.refs[k])
        if i is not None and i not in rows:
            rows.append(i)
    if not rows:
        for ref in mark.refs:
            i = _row_of_ref(static, ref)
            if i is not None and i not in rows:
                rows.append(i)
    return rows


def _row_of_ref(static: BoardStatic, ref: str) -> int | None:
    for i, fp in enumerate(static.footprints):
        if fp.ref == ref:
            return i
    return None


def _mark_point(
    static: BoardStatic, mark: Mark, centres: dict[int, tuple[int, int]]
) -> tuple[int, int] | None:
    """Board-local nm position of a violation marker."""
    if mark.at_mm is not None:
        return (mm_to_nm(mark.at_mm[0]) - static.origin[0], mm_to_nm(mark.at_mm[1]) - static.origin[1])
    pts = [centres[i] for i in _ref_rows(static, mark) if i in centres]
    if not pts:
        return None
    return (sum(p[0] for p in pts) // len(pts), sum(p[1] for p in pts) // len(pts))


def focus_crop(
    static: BoardStatic,
    placement: Placement,
    mark: Mark,
    margin_nm: int = 3 * NM_PER_MM,
) -> BBox:
    """Box around a violation: its marker and the footprints it involves, grown by ``margin_nm``."""
    box: BBox | None = None
    centres: dict[int, tuple[int, int]] = {}
    for i in _ref_rows(static, mark):
        b = footprint_bbox(static, placement, i)
        centres[i] = _centre(b)
        box = _union(box, b)
    p = _mark_point(static, mark, centres)
    if p is not None:
        box = _union(box, (p[0], p[1], p[0], p[1]))
    if box is None:
        raise ValueError(f"violation {mark.id} has no location to crop to")
    return _grow(box, margin_nm)


def _grow(b: BBox, m: int) -> BBox:
    return (b[0] - m, b[1] - m, b[2] + m, b[3] + m)


# --------------------------------------------------------------------------- view


@dataclass(frozen=True, slots=True)
class _View:
    box: BBox
    mirror: bool

    def x(self, v: int) -> int:
        return self.box[0] + self.box[2] - v if self.mirror else v

    def pt(self, p: tuple[int, int]) -> str:
        return f"{_mm(self.x(p[0]))},{_mm(p[1])}"

    def poly(self, pts: np.ndarray) -> str:
        return " ".join(f"{_mm(self.x(int(a)))},{_mm(int(b))}" for a, b in pts)

    def sees(self, b: BBox) -> bool:
        return _intersects(b, self.box)


def _default_box(static: BoardStatic, placement: Placement, rows: Sequence[int]) -> BBox:
    box: BBox | None = _bbox_of(placement.outline.outer.pts)
    for i in rows:
        box = _union(box, footprint_bbox(static, placement, i))
    return box if box is not None else (0, 0, 10 * NM_PER_MM, 10 * NM_PER_MM)


def _fit(box: BBox) -> BBox:
    """Never return a degenerate box."""
    x0, y0, x1, y1 = box
    if x1 - x0 < NM_PER_MM:
        x1 = x0 + NM_PER_MM
    if y1 - y0 < NM_PER_MM:
        y1 = y0 + NM_PER_MM
    return (x0, y0, x1, y1)


# --------------------------------------------------------------------------- drawing pieces


def _ring_path(view: _View, poly: Polygon) -> str:
    pts = " L".join(f"{_mm(view.x(int(a)))} {_mm(int(b))}" for a, b in poly.pts)
    return f"M{pts} Z"


def _pad_svg(view: _View, pad: Pad, x: int, y: int, rot: int, side: int) -> str:
    cx, cy = pad_center_on_board(pad, x, y, rot, side)
    w, h = pad.size
    ang = pad_abs_angle(pad.angle, rot, side)
    out: list[str] = []
    if pad.shape == PadShape.CIRCLE:
        out.append(f'<circle cx="{_mm(view.x(cx))}" cy="{_mm(cy)}" r="{_mm(min(w, h) // 2)}"/>')
    elif pad.shape in (PadShape.OVAL, PadShape.ROUNDRECT) and ang % 90_000 == 0:
        if ang % 180_000 == 90_000:
            w, h = h, w
        if pad.shape == PadShape.OVAL:
            r = min(w, h) // 2
        else:
            r = div_round(min(w, h) * pad.roundrect_ratio_ppm, 1_000_000)
        mx = view.x(cx)
        out.append(
            f'<rect x="{_mm(mx - w // 2)}" y="{_mm(cy - h // 2)}" width="{_mm(w)}" height="{_mm(h)}"'
            f' rx="{_mm(r)}"/>'
        )
    else:
        out.append(f'<polygon points="{view.poly(pad_box_on_board(pad, x, y, rot, side).pts)}"/>')
    if pad.drill is not None:
        dx, dy = pad.drill
        if ang % 180_000 == 90_000:
            dx, dy = dy, dx
        out.append(
            f'<ellipse class="hole" cx="{_mm(view.x(cx))}" cy="{_mm(cy)}" rx="{_mm(dx // 2)}" ry="{_mm(dy // 2)}"/>'
        )
    return "".join(out)


def _footprint_svg(
    view: _View, static: BoardStatic, placement: Placement, i: int, primary: Side, highlighted: bool
) -> str:
    fp: Footprint = static.footprints[i]
    x, y = int(placement.x[i]), int(placement.y[i])
    rot, side = int(placement.rot[i]), int(placement.side[i])
    name = "bottom" if side == int(Side.BOTTOM) else "top"
    dim = side != int(primary)
    top_cy, bottom_cy = courtyards_on_board(static, placement, i)
    parts: list[str] = []
    for poly in top_cy if name == "top" else bottom_cy:
        parts.append(f'<polygon class="cy" points="{view.poly(poly.pts)}"/>')
    for poly in bottom_cy if name == "top" else top_cy:
        parts.append(f'<polygon class="cy-other" points="{view.poly(poly.pts)}"/>')
    pads = "".join(_pad_svg(view, pad, x, y, rot, side) for pad in fp.pads)
    parts.append(f'<g class="pads">{pads}</g>')
    attrs = f'id={quoteattr("fp-" + fp.ref)} class="fp {name}{" dim" if dim else ""}"'
    attrs += f" data-ref={quoteattr(fp.ref)} data-key={quoteattr(fp.key)}"
    if bool(placement.locked[i]):
        attrs += ' data-locked="1"'
    if highlighted:
        attrs += ' data-highlight="1"'
    return f"<g {attrs}>{''.join(parts)}</g>"


def _arc_path(view: _View, a: Arc) -> str:
    (x1, y1), (x2, y2), (x3, y3) = a.start, a.mid, a.end
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    start = f"M{_mm(view.x(x1))} {_mm(y1)}"
    if d == 0:
        return f"{start} L{_mm(view.x(x3))} {_mm(y3)}"
    s1, s2, s3 = x1 * x1 + y1 * y1, x2 * x2 + y2 * y2, x3 * x3 + y3 * y3
    ux = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    uy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    cross = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
    sweep = 1 if cross > 0 else 0
    if view.mirror:
        sweep = 1 - sweep
    a1, a3 = math.atan2(y1 - uy, x1 - ux), math.atan2(y3 - uy, x3 - ux)
    span = (a3 - a1) % (2 * math.pi) if cross > 0 else (a1 - a3) % (2 * math.pi)
    large = 1 if span > math.pi else 0
    return f"{start} A{_mm(round(r))} {_mm(round(r))} 0 {large} {sweep} {_mm(view.x(x3))} {_mm(y3)}"


def _copper_svg(view: _View, routing: Routing, primary: str, only: str | None, opts: RenderOptions) -> str:
    out: list[str] = []
    layers = {"F.Cu": "top", "B.Cu": "bottom"}
    order = [s for s in ("bottom", "top") if only in (None, s)]
    if primary in order:  # draw the viewed side last
        order.remove(primary)
        order.append(primary)
    for side_name in order:
        cls = f"{side_name}{' dim' if side_name != primary else ''}"
        if opts.zones:
            zs: list[str] = []
            zone: Zone
            for zone in routing.zones:
                for fill in zone.filled:
                    if layers.get(fill.layer) == side_name and view.sees(_bbox_of(fill.polygon.pts)):
                        zs.append(f'<path d="{_ring_path(view, fill.polygon)}"/>')
            if zs:
                out.append(f'<g class="zone {cls}">{"".join(zs)}</g>')
        if opts.tracks:
            ts: list[str] = []
            track: Track
            for track in routing.tracks:
                if layers.get(track.layer) != side_name:
                    continue
                (x1, y1), (x2, y2) = track.start, track.end
                ts.append(
                    f'<line x1="{_mm(view.x(x1))}" y1="{_mm(y1)}" x2="{_mm(view.x(x2))}" y2="{_mm(y2)}"'
                    f' stroke-width="{_mm(track.width)}"/>'
                )
            arc: Arc
            for arc in routing.arcs:
                if layers.get(arc.layer) == side_name:
                    ts.append(f'<path d="{_arc_path(view, arc)}" stroke-width="{_mm(arc.width)}"/>')
            if ts:
                out.append(f'<g class="trk {cls}">{"".join(ts)}</g>')
    if opts.tracks:
        vs: list[str] = []
        via: Via
        for via in routing.vias:
            vs.append(
                f'<circle cx="{_mm(view.x(via.at[0]))}" cy="{_mm(via.at[1])}" r="{_mm(via.size // 2)}"/>'
                f'<circle class="hole" cx="{_mm(view.x(via.at[0]))}" cy="{_mm(via.at[1])}" r="{_mm(via.drill // 2)}"/>'
            )
        if vs:
            out.append(f'<g class="via">{"".join(vs)}</g>')
    return "".join(out)


def _legend_text(m: Mark) -> str:
    refs = ",".join(m.refs)
    text = f"{m.tier} {m.id} {refs}"
    if m.hint:
        text += f" - {m.hint}"
    return text if len(text) <= MAX_LEGEND_TEXT else text[: MAX_LEGEND_TEXT - 3] + "..."


_STYLE = """
.bg{fill:#fbfbf8}
.outline{fill:#ecece4;stroke:@oc@;stroke-width:0.15;fill-rule:evenodd}
.cy{fill:none;stroke:#a020a0;stroke-width:0.08}
.fp.bottom .cy{stroke:#2060b0}
.cy-other{fill:none;stroke:#888;stroke-width:0.06;stroke-dasharray:0.3 0.2}
.fp.top .pads{fill:@top@}
.fp.bottom .pads{fill:@bot@}
.fp.dim{opacity:@dim@}
.fp.dim .cy{stroke-dasharray:0.3 0.2}
.hole{fill:#fbfbf8}
.zone{stroke:none;opacity:0.22}
.zone.top{fill:@top@}.zone.bottom{fill:@bot@}
.trk{fill:none;stroke-linecap:round}
.trk.top{stroke:@top@}.trk.bottom{stroke:@bot@}
.trk.dim,.zone.dim{opacity:0.15}
.via{fill:#777}
.lbl{font-family:sans-serif;fill:#222;text-anchor:middle;dominant-baseline:central}
.lbl.dim{opacity:@dim@}
.hl{fill:none;stroke:@hl@;stroke-width:0.25}
.lg{font-family:sans-serif;font-size:12px;fill:#222}
"""
_STYLE = (
    _STYLE.replace("@oc@", OUTLINE_STROKE)
    .replace("@top@", COPPER["top"])
    .replace("@bot@", COPPER["bottom"])
    .replace("@dim@", DIM_OPACITY)
    .replace("@hl@", HIGHLIGHT_COLOUR)
)


# --------------------------------------------------------------------------- entry point


def render_svg(
    static: BoardStatic,
    placement: Placement,
    routing: Routing | None = None,
    marks: Sequence[Mark] = (),
    options: RenderOptions | None = None,
    underlay: str | None = None,
) -> str:
    """The board as SVG text.

    ``marks`` are the violations of a report in report order (see ``render.report``). ``underlay`` is the
    prepared inner content of a kicad-cli SVG export (see ``render.underlay``), drawn behind everything.
    """
    opts = options or RenderOptions()
    primary = Side.BOTTOM if opts.side == "bottom" else Side.TOP
    only: str | None = None if opts.side == "both" else opts.side
    rows = [
        i
        for i in range(len(static.footprints))
        if only is None or (int(placement.side[i]) == int(Side.BOTTOM)) == (only == "bottom")
    ]
    boxes = {i: footprint_bbox(static, placement, i) for i in range(len(static.footprints))}
    centres = {i: _centre(b) for i, b in boxes.items()}

    shown = list(marks)
    crop = opts.crop
    if opts.focus is not None:
        hit = [m for m in marks if m.id == opts.focus]
        if not hit:
            raise ValueError(f"violation {opts.focus!r} is not in the report")
        shown = hit
        if crop is None:
            crop = focus_crop(static, placement, hit[0], opts.margin_nm)
    if crop is not None:
        box = _fit(_grow(crop, opts.margin_nm) if opts.focus is None else crop)
    else:
        box = _fit(_grow(_default_box(static, placement, rows), opts.margin_nm))
    view = _View(box, mirror=primary == Side.BOTTOM)

    w_mm = (box[2] - box[0]) / NM_PER_MM
    h_mm = (box[3] - box[1]) / NM_PER_MM
    scale = opts.width_px / w_mm  # px per mm
    board_h = max(1, round(opts.width_px * h_mm / w_mm))
    marker_r = MARKER_PX / scale
    label_mm = max(0.6, min(1.6, w_mm / 120))

    body: list[str] = [
        f'<rect class="bg" x="{_mm(box[0])}" y="{_mm(box[1])}" width="{_mm(box[2] - box[0])}" height="{_mm(box[3] - box[1])}"/>'
    ]
    if underlay:
        ox, oy = static.origin
        inner = f'<g transform="translate({_mm(-ox)} {_mm(-oy)})" opacity="0.55">{underlay}</g>'
        if view.mirror:
            inner = f'<g transform="translate({_mm(box[0] + box[2])} 0) scale(-1 1)">{inner}</g>'
        body.append(f'<g class="underlay">{inner}</g>')
    out = placement.outline
    paths = " ".join(_ring_path(view, p) for p in (out.outer, *out.holes))
    body.append(f'<path class="outline" d="{paths}"/>')
    if routing is not None:
        body.append(_copper_svg(view, routing, "bottom" if view.mirror else "top", only, opts))

    visible = [i for i in rows if view.sees(boxes[i]) and static.footprints[i].key not in opts.omit]
    hl_refs = set(opts.highlight)
    ordered = sorted(visible, key=lambda i: (int(placement.side[i]) == int(primary), i))
    for i in ordered:
        body.append(_footprint_svg(view, static, placement, i, primary, static.footprints[i].ref in hl_refs))
    if opts.labels:
        for i in ordered:
            fp = static.footprints[i]
            cx, cy = centres[i]
            dim = int(placement.side[i]) != int(primary)
            body.append(
                f'<text class="lbl{" dim" if dim else ""}" x="{_mm(view.x(cx))}" y="{_mm(cy)}"'
                f' font-size="{_f(label_mm)}">{escape(fp.ref)}</text>'
            )
    for i in ordered:
        if static.footprints[i].ref in hl_refs:
            b = _grow(boxes[i], NM_PER_MM // 4)
            x0, x1 = sorted((view.x(b[0]), view.x(b[2])))
            body.append(
                f'<rect class="hl" x="{_mm(x0)}" y="{_mm(b[1])}" width="{_mm(x1 - x0)}" height="{_mm(b[3] - b[1])}"/>'
            )

    # violation overlays (legend numbers are report positions)
    drawn: list[Mark] = []
    overlay: list[str] = []
    for m in shown:
        if only is not None and m.side not in (None, "both", only):
            continue
        p = _mark_point(static, m, centres)
        if p is None or not view.sees(_grow((p[0], p[1], p[0], p[1]), int(marker_r * NM_PER_MM))):
            continue
        drawn.append(m)
        colour = TIER_COLOUR.get(m.tier, "#444")
        rows_m = [i for i in _ref_rows(static, m) if i in centres]
        if len(rows_m) >= 2:
            c0 = centres[rows_m[0]]
            for j in rows_m[1:]:
                c1 = centres[j]
                overlay.append(
                    f'<line x1="{_mm(view.x(c0[0]))}" y1="{_mm(c0[1])}" x2="{_mm(view.x(c1[0]))}" y2="{_mm(c1[1])}"'
                    f' stroke="{colour}" stroke-width="{_f(1.5 / scale)}" stroke-dasharray="{_f(5 / scale)} {_f(3 / scale)}"/>'
                )
        overlay.append(
            f'<g id="v{m.number}" data-violation={quoteattr(m.id)} data-tier={quoteattr(m.tier)}>'
            f'<circle cx="{_mm(view.x(p[0]))}" cy="{_mm(p[1])}" r="{_f(marker_r)}" fill="#fff" fill-opacity="0.85"'
            f' stroke="{colour}" stroke-width="{_f(2 / scale)}"/>'
            f'<text x="{_mm(view.x(p[0]))}" y="{_mm(p[1])}" font-size="{_f(MARKER_PX * 1.1 / scale)}"'
            f' font-family="sans-serif" font-weight="bold" fill="{colour}" text-anchor="middle"'
            f' dominant-baseline="central">{m.number}</text></g>'
        )
    body.extend(overlay)

    # legend
    legend: list[str] = []
    listed = drawn[: opts.legend_max]
    for k, m in enumerate(listed):
        ty = LEGEND_PAD_PX + k * LEGEND_ROW_PX + LEGEND_ROW_PX // 2
        colour = TIER_COLOUR.get(m.tier, "#444")
        legend.append(
            f'<circle cx="{LEGEND_PAD_PX + 8}" cy="{ty}" r="7" fill="{colour}"/>'
            f'<text x="{LEGEND_PAD_PX + 8}" y="{ty}" font-family="sans-serif" font-size="9" fill="#fff"'
            f' text-anchor="middle" dominant-baseline="central">{m.number}</text>'
            f'<text class="lg" x="{LEGEND_PAD_PX + 22}" y="{ty}" dominant-baseline="central">{escape(_legend_text(m))}</text>'
        )
    extra = len(drawn) - len(listed)
    rows_total = len(listed) + (1 if extra > 0 else 0)
    if extra > 0:
        ty = LEGEND_PAD_PX + len(listed) * LEGEND_ROW_PX + LEGEND_ROW_PX // 2
        legend.append(
            f'<text class="lg" x="{LEGEND_PAD_PX}" y="{ty}" dominant-baseline="central">... and {extra} more</text>'
        )
    legend_h = rows_total * LEGEND_ROW_PX + 2 * LEGEND_PAD_PX if rows_total else 0
    total_h = board_h + legend_h

    head = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{opts.width_px}" height="{total_h}"'
        f' viewBox="0 0 {opts.width_px} {total_h}" data-view="{_mm(box[0])} {_mm(box[1])} {_mm(box[2])} {_mm(box[3])}"'
        f' data-side="{opts.side}">\n'
        f"<style>{_STYLE}</style>\n"
    )
    board = (
        f'<svg x="0" y="0" width="{opts.width_px}" height="{board_h}"'
        f' viewBox="{_mm(box[0])} {_mm(box[1])} {_mm(box[2] - box[0])} {_mm(box[3] - box[1])}">\n'
        + "\n".join(body)
        + "\n</svg>\n"
    )
    tail = ""
    if legend:
        tail = (
            f'<g class="legend" transform="translate(0 {board_h})"><rect width="{opts.width_px}" height="{legend_h}" fill="#fff"/>'
            + "".join(legend)
            + "</g>\n"
        )
    return head + board + tail + "</svg>\n"


__all__ = ["BBox", "RenderOptions", "focus_crop", "footprint_bbox", "render_svg"]
