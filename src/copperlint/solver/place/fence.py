"""Fences: a region a part's courtyard must stay in while a placer run moves it (pure).

A fence is a search restriction, like a tether or a hold: a candidate pose whose courtyard box leaves the
fence is not tried. There is no score term for it (I-9). The staged assembly fences the parts of a group
that names a region in its plan.

The test is on the courtyard's bounding box (both sides; the pad box when the part has no courtyard; the
origin when it has neither). An edge part (an edge tab, or a part an approved anchor puts on an edge) hangs
over the board edge on purpose: its box is cut to the outline's box first, so only what lies on the board
counts. The cut is to the outline's bounding box, not to the outline itself (a box cut to a polygon is no
longer a box): on a board with a notch or a cut corner, what an edge part has inside the notch still counts.
The HARD rules (HARD-OUTLINE, HARD-EDGE-TAB) judge the part against the real outline. Containment is
exact: a box in an axis-aligned rectangle by comparison, in any other polygon by ``outside_distance``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from copperlint.core.geometry import outside_distance, point_in
from copperlint.core.model import Outline, Polygon
from copperlint.solver.place.geom import Box, Shapes

__all__ = [
    "Fence",
    "FenceSpec",
    "box_in",
    "box_outside",
    "clip_box",
    "poly_box",
    "rect_of",
    "row_box",
]


@dataclass(frozen=True, slots=True)
class FenceSpec:
    """A fence for some parts: ``points`` a simple polygon in board-local nm, ``members`` footprint keys.
    Config, never intent."""

    id: str
    points: tuple[tuple[int, int], ...]
    members: tuple[str, ...]


def rect_of(pts: Sequence[tuple[int, int]]) -> Box | None:
    """The polygon as ``(x0, y0, x1, y1)`` when it is an axis-aligned rectangle, else ``None``."""
    ring = list(dict.fromkeys((int(x), int(y)) for x, y in pts))
    if len(ring) != 4:
        return None
    xs = sorted({p[0] for p in ring})
    ys = sorted({p[1] for p in ring})
    if len(xs) != 2 or len(ys) != 2:
        return None
    if set(ring) != {(xs[0], ys[0]), (xs[1], ys[0]), (xs[1], ys[1]), (xs[0], ys[1])}:
        return None
    # the four corners in ring order: no edge may be a diagonal
    n = len(ring)
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        if a[0] != b[0] and a[1] != b[1]:
            return None
    return (xs[0], ys[0], xs[1], ys[1])


def clip_box(b: Box, to: Box) -> Box | None:
    """``b`` cut to ``to``; ``None`` when nothing of it is left (``to`` is a box: for an edge part, the
    outline's bounding box, see the module docstring)."""
    out = (max(b[0], to[0]), max(b[1], to[1]), min(b[2], to[2]), min(b[3], to[3]))
    if out[0] > out[2] or out[1] > out[3]:
        return None
    return out


def _box_polygon(b: Box) -> Polygon:
    x0, y0, x1, y1 = b
    if x0 == x1 or y0 == y1:  # a degenerate box: a hair-thin ring still has three distinct points
        x1, y1 = max(x1, x0 + 1), max(y1, y0 + 1)
    return Polygon(np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.int64))


def poly_box(poly: Polygon) -> Box:
    """The polygon's bounding box."""
    pts = poly.pts
    return (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max()))


def box_in(
    b: Box, rect: Box | None, poly: Polygon, *, bound: Box | None = None, outline: Outline | None = None
) -> bool:
    """True when the box lies in the region (its boundary counts as inside). For a region that is no
    rectangle, ``bound`` (the polygon's box) turns a box that reaches out of it away without the exact test,
    and ``outline`` (``Outline(poly)``) saves building it per call: a fence passes both."""
    if rect is not None:
        return rect[0] <= b[0] and rect[1] <= b[1] and b[2] <= rect[2] and b[3] <= rect[3]
    if bound is not None and not (
        bound[0] <= b[0] and bound[1] <= b[1] and b[2] <= bound[2] and b[3] <= bound[3]
    ):
        return False
    if b[0] == b[2] and b[1] == b[3]:
        return point_in((b[0], b[1]), poly) >= 0
    return outside_distance(_box_polygon(b), outline if outline is not None else Outline(poly)) == 0


def box_outside(b: Box, rect: Box | None, poly: Polygon) -> int:
    """How far (nm) the box reaches out of the region; 0 when it lies inside."""
    if rect is not None:
        dx = max(0, rect[0] - b[0], b[2] - rect[2])
        dy = max(0, rect[1] - b[1], b[3] - rect[3])
        return max(dx, dy)
    return outside_distance(_box_polygon(b), Outline(poly))


def row_box(shapes: Shapes, row: int, x: int, y: int, rot: int, side: int) -> Box:
    """The box a fence tests: the courtyard on both sides, else the pads, else the origin."""
    b = shapes.both(row, x, y, rot, side)
    if b is None:
        b = shapes.pads_placed(row, x, y, rot, side)
    return (x, y, x, y) if b is None else b


class Fence:
    """The fence of one row: ``ok(x, y, rot)`` tells whether the row's box at that pose lies in it. ``clip``:
    the outline's box for an edge part (only what lies on the board counts), else ``None``."""

    __slots__ = ("bound", "clip", "id", "outline", "poly", "rect", "row", "shapes", "side")

    def __init__(
        self, id: str, poly: Polygon, rect: Box | None, clip: Box | None, shapes: Shapes, row: int, side: int
    ) -> None:
        self.id = id
        self.poly = poly
        self.rect = rect
        self.clip = clip
        self.shapes = shapes
        self.row = row
        self.side = side
        self.bound = poly_box(poly)
        self.outline = Outline(poly)

    def box(self, x: int, y: int, rot: int) -> Box | None:
        b = row_box(self.shapes, self.row, x, y, rot, self.side)
        return b if self.clip is None else clip_box(b, self.clip)

    def ok(self, x: int, y: int, rot: int | None = None) -> bool:
        if rot is None:  # no rotation known: the origin only
            return point_in((x, y), self.poly) >= 0
        b = self.box(x, y, rot)
        return b is not None and box_in(b, self.rect, self.poly, bound=self.bound, outline=self.outline)

    def centre(self) -> tuple[int, int]:
        b = self.bound
        return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
