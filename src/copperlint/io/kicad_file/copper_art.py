"""Copper that is neither a pad outline, a track, a via nor a zone, and local pad clearances.

Graphics and text on copper layers (of the board and of footprints), the primitives of custom pads, lines on
``Margin`` and ``(clearance ...)`` overrides of pads and footprints. New copper must keep clear of all of
it. Shapes are taken generously: a text is a box around its characters, a curve its control points' hull.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal

from copperlint.core.geometry import rotate
from copperlint.core.model import CopperArt, LocalClearance, Point
from copperlint.core.units import mm_to_nm
from copperlint.io.kicad_file.sexpr import Node, arg, find, head, lists

_SHAPES = ("line", "arc", "rect", "circle", "poly", "curve", "text", "text_box")
Frame = Callable[[Point], Point]


def layers_of(node: list[Node]) -> list[str]:
    """Copper, solder mask and ``Margin`` layers of a graphic."""
    one, many = find(node, "layer"), find(node, "layers")
    names = [str(x) for n in (one, many) if n is not None for x in n[1:] if isinstance(x, str)]
    return sorted({n for n in names if n.endswith((".Cu", ".Mask")) or n == "Margin"})


def _mm(value: object) -> int:
    return mm_to_nm(Decimal(value)) if isinstance(value, str) else 0


def _pt(node: list[Node], name: str) -> Point | None:
    found = find(node, name)
    if found is None or len(found) < 3:
        return None
    return (_mm(found[1]), _mm(found[2]))


def _pts(node: list[Node]) -> list[Point]:
    """``(pts ...)``: points, and the start, middle and end of arcs inside it."""
    found = find(node, "pts")
    out: list[Point] = []
    for item in lists(found) if found is not None else []:
        if head(item) == "xy" and len(item) >= 3:
            out.append((_mm(item[1]), _mm(item[2])))
        else:
            out += [p for p in (_pt(item, n) for n in ("start", "mid", "end")) if p is not None]
    return out


def _width(node: list[Node]) -> int:
    stroke = find(node, "stroke")
    return max(_mm(arg(find(stroke if stroke is not None else node, "width"))), 0)


def _filled(node: list[Node]) -> bool:
    return arg(find(node, "fill")) in ("yes", "solid")


def _text_box(node: list[Node], rot: int) -> list[Point]:
    at = find(node, "at")
    if at is None or len(at) < 3 or str(arg(find(node, "hide"))) == "yes":
        return []
    texts = [x for x in node[1:] if isinstance(x, str)]
    text = texts[-1] if texts else ""
    if not text:
        return []
    effects = find(node, "effects")
    font = find(effects, "font") if effects is not None else None
    size = find(font, "size") if font is not None else None
    height, width = (_mm(size[1]), _mm(size[2])) if size is not None and len(size) > 2 else (0, 0)
    height, width = height or 1_000_000, width or 1_000_000
    lines = text.split("\\n")
    # the anchor may be at either end of the text, so the box reaches a full length both ways
    half_w = max(len(line) for line in lines) * width
    half_h = len(lines) * height * 2
    angle = (mm_to_nm(Decimal(at[3])) // 1000 if len(at) > 3 and isinstance(at[3], str) else 0) - rot
    ax, ay = _mm(at[1]), _mm(at[2])
    out: list[Point] = []
    for u, v in ((-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)):
        dx, dy = rotate((u, v), angle % 360_000)
        out.append((ax + dx, ay + dy))
    return out


def shape(
    node: list[Node],
    kind: str,
    rot: int,
    arc_points: Callable[[Point, Point, Point], Sequence[Point]],
    circle_points: Callable[[Point, Point], Sequence[Point]],
    hull: Callable[[list[Point]], Sequence[Point]],
) -> tuple[list[Point], int, bool]:
    """``(points, stroke width, filled)`` of one graphic in its own frame; no points when there are none.
    A closed outline that is not filled repeats its first point."""
    width, filled = _width(node), _filled(node)
    start, end = _pt(node, "start"), _pt(node, "end")
    pts: list[Point] = []
    closed = False
    if kind == "line" and start and end:
        pts, filled = [start, end], False
    elif kind == "arc" and start and end and (mid := _pt(node, "mid")):
        pts, filled = list(arc_points(start, mid, end)), False
    elif kind == "rect" and start and end:
        pts, closed = [start, (end[0], start[1]), end, (start[0], end[1])], True
    elif kind == "circle" and end and (centre := _pt(node, "center")):
        pts, closed = list(circle_points(centre, end)), True
    elif kind == "poly":
        pts, closed = _pts(node), True
    elif kind == "curve":
        control = _pts(node)
        pts, closed, filled = list(hull(control)) if len(control) > 2 else control, True, True
    elif kind == "text":
        pts, closed, filled, width = _text_box(node, rot), True, True, 0
    elif kind == "text_box" and str(arg(find(node, "hide"))) != "yes":
        pts = _pts(node) or ([start, (end[0], start[1]), end, (start[0], end[1])] if start and end else [])
        closed, filled = True, True
    if closed and not filled and pts:
        pts = [*pts, pts[0]]
    return pts, width, filled


def board_art(
    items: Sequence[list[Node]],
    origin: Point,
    net_name: Callable[[list[Node]], str | None],
    **helpers: Callable[..., Sequence[Point]],
) -> list[CopperArt]:
    """``gr_*`` items of the board, board-local."""
    out: list[CopperArt] = []
    ox, oy = origin
    for node in items:
        kind, layers = head(node)[3:], layers_of(node)
        if kind not in _SHAPES or not layers:
            continue
        pts, width, filled = shape(node, kind, 0, **helpers)  # type: ignore[arg-type]
        if pts:
            local = tuple((x - ox, y - oy) for x, y in pts)
            out.append(CopperArt(None, None, tuple(layers), local, width, filled, net_name(node)))
    return out


def footprint_art(
    node: list[Node],
    key: str,
    rot: int,
    bottom: bool,
    pad_nodes: Sequence[tuple[list[Node], Point, int, tuple[str, ...], str | None]],
    swap: Callable[[str], str],
    net_name: Callable[[list[Node]], str | None],
    mask_margin: int = 0,
    **helpers: Callable[..., Sequence[Point]],
) -> tuple[list[CopperArt], list[LocalClearance]]:
    """Art and local clearances of one footprint, in the footprint frame (a bottom part is un-flipped, as
    its pads are). ``pad_nodes``: ``(node, position, angle, layers, net)`` of the pads that were read, in
    order."""

    def unflip(p: Point) -> Point:
        return (p[0], -p[1]) if bottom else p

    art: list[CopperArt] = []
    for child in lists(node):
        name = head(child)
        if not (name.startswith("fp_") or name == "property"):
            continue
        kind = "text" if name == "property" else name[3:]
        layers = layers_of(child)
        if kind not in _SHAPES or not layers:
            continue
        pts, width, filled = shape(child, kind, rot, **helpers)  # type: ignore[arg-type]
        if pts:
            sides = tuple(sorted(swap(n) if bottom else n for n in layers))
            points = tuple(unflip(p) for p in pts)
            art.append(CopperArt(key, None, sides, points, width, filled, net_name(child)))

    clearances: list[LocalClearance] = []
    whole = _mm(arg(find(node, "clearance")))
    # other copper under a pad's mask opening is a mask bridge: the opening's margin is a clearance too
    given = find(node, "solder_mask_margin")
    if given is not None:
        mask_margin = _mm(arg(given))
    for index, (pad, at, angle, layers, net) in enumerate(pad_nodes):
        own = _mm(arg(find(pad, "clearance"))) or whole
        if any(n.endswith(".Mask") for n in layers):
            mine = find(pad, "solder_mask_margin")
            own = max(own, mask_margin if mine is None else _mm(arg(mine)))
        if own > 0:
            clearances.append(LocalClearance(key, index, own))
        primitives = find(pad, "primitives")
        for g in lists(primitives) if primitives is not None else []:
            kind = head(g)[3:]
            if kind not in _SHAPES:
                continue
            pts, width, filled = shape(g, kind, 0, **helpers)  # type: ignore[arg-type]
            if not pts:
                continue
            placed: list[Point] = []
            for p in pts:
                dx, dy = rotate(unflip(p), angle)
                placed.append((at[0] + dx, at[1] + dy))
            art.append(CopperArt(key, index, layers, tuple(placed), width, filled, net))
    return art, clearances
