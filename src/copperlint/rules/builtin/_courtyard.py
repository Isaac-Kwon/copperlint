"""Shared placement geometry for the HARD rules: courtyard and pad pieces with cheap translation.

A footprint's outlines depend on its pose in two ways: rotation / side (expensive: fixed-point trig on every
vertex) and translation (an exact integer shift, since ``to_board`` rounds before it adds the origin).
``ShapeCache`` therefore builds each ``(row, rot, side)`` shape once, around the origin, and ``Piece`` is
that shape plus an offset. Moving a part without turning it never touches trig or numpy.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from copperlint import _native
from copperlint.core.geometry import (
    area2,
    overlap_area,
    pad_box_on_board,
    pad_polygon_on_board,
    penetration,
    to_board,
)
from copperlint.core.model import BoardStatic, Footprint, Pad, PadKind, Polygon, Side

EMPTY_BIG = 1 << 40
"""Box coordinate of an absent shape: never overlaps anything."""


class Rel:
    """A ring around the footprint origin for one rotation and side, with its box and rectangle flag."""

    __slots__ = ("memo", "pts", "rect", "x0", "x1", "y0", "y1")

    def __init__(self, pts: NDArray[np.int64]) -> None:
        self.pts = pts
        self.memo = True
        """Long-lived shape (cached per footprint): pair results may be memoised on its identity."""
        xs = pts[:, 0]
        ys = pts[:, 1]
        self.x0 = int(xs.min())
        self.x1 = int(xs.max())
        self.y0 = int(ys.min())
        self.y1 = int(ys.max())
        self.rect = _is_rect(pts.tolist(), self.x0, self.y0, self.x1, self.y1)


def _is_rect(ring: list[list[int]], x0: int, y0: int, x1: int, y1: int) -> bool:
    if len(ring) != 4 or x0 == x1 or y0 == y1:
        return False
    corners = {(x0, y0), (x1, y0), (x1, y1), (x0, y1)}
    return {(p[0], p[1]) for p in ring} == corners


class Piece:
    """A ring on the board: a ``Rel`` shifted by ``(ox, oy)``; the box is exact."""

    __slots__ = ("_poly", "ox", "oy", "rel", "x0", "x1", "y0", "y1")

    def __init__(self, rel: Rel, ox: int, oy: int) -> None:
        self.rel = rel
        self.ox = ox
        self.oy = oy
        self.x0 = rel.x0 + ox
        self.x1 = rel.x1 + ox
        self.y0 = rel.y0 + oy
        self.y1 = rel.y1 + oy
        self._poly: Polygon | None = None

    @property
    def rect(self) -> bool:
        return self.rel.rect

    def poly(self) -> Polygon:
        if self._poly is None:
            self._poly = Polygon(self.rel.pts + np.array([self.ox, self.oy], dtype=np.int64))
        return self._poly


def piece_of(poly: Polygon) -> Piece:
    """A piece for a polygon that is already in board coordinates."""
    rel = Rel(np.asarray(poly.pts, dtype=np.int64))
    rel.memo = False
    return Piece(rel, 0, 0)


_MEMO: dict[tuple[int, int, int, int], tuple[Rel, Rel, int, int]] = {}
_MEMO_LIMIT = 400_000


def _area_pen(a: Piece, b: Piece) -> tuple[int, int]:
    """Exact ``(area, penetration)`` of two pieces. Both are invariant under moving the pair together, so
    they are memoised on the two shapes and the offset between them (the search asks the same relative
    poses again and again). The entry keeps the shapes alive, so their ids cannot be reused."""
    memo = a.rel.memo and b.rel.memo
    key = (id(a.rel), id(b.rel), b.ox - a.ox, b.oy - a.oy)
    if memo:
        hit = _MEMO.get(key)
        if hit is not None:
            return hit[2], hit[3]
    mod = _native.NATIVE
    both: tuple[int, int] | None = None
    if mod is not None:  # area and penetration in one call, reading the rings and offsets in place
        try:
            both = mod.overlap_pen(a.rel.pts, b.rel.pts, a.ox, a.oy, b.ox, b.oy)
        except _native.BAD_ARGUMENT:
            both = None
    if both is not None:
        area, pen = both
    else:
        pa, pb = a.poly(), b.poly()
        area = overlap_area(pa, pb)
        pen = penetration(pa, pb) if area > 0 else 0
    if not memo:
        return area, pen
    if len(_MEMO) >= _MEMO_LIMIT:
        _MEMO.clear()
    _MEMO[key] = (a.rel, b.rel, area, pen)
    return area, pen


def pair_overlap(a: Piece, b: Piece) -> tuple[int, int, bool, int]:
    """``(area nm2, penetration nm, axis_x, sign)`` of two pieces; zeros when the interiors do not meet.

    Area and penetration come from the geometry kernel (penetration is the shortest translation of ``a``
    that clears ``b``, also when one contains the other). ``axis_x`` tells whether the shortest way out is
    along x, and ``sign`` (+1 / -1) in which direction ``a`` has to move: exact for two axis-aligned
    rectangles, a box-based hint otherwise.
    """
    w = min(a.x1, b.x1) - max(a.x0, b.x0)
    h = min(a.y1, b.y1) - max(a.y0, b.y0)
    if w <= 0 or h <= 0:
        return 0, 0, True, 1
    if a.rel.rect and b.rel.rect:
        # Two axis-aligned rectangles: the kernel's own closed form, without building polygons.
        area = w * h
        pen = min(b.x1 - a.x0, a.x1 - b.x0, b.y1 - a.y0, a.y1 - b.y0)
    else:
        area, pen = _area_pen(a, b)
        if area <= 0:
            return 0, 0, True, 1
    if a.rel.rect and b.rel.rect:
        right, left = b.x1 - a.x0, a.x1 - b.x0
        up, down = b.y1 - a.y0, a.y1 - b.y0
        if min(right, left) <= min(up, down):
            return area, pen, True, 1 if right <= left else -1
        return area, pen, False, 1 if up <= down else -1
    axis_x = w <= h
    if axis_x:
        sign = 1 if a.x0 + a.x1 >= b.x0 + b.x1 else -1
    else:
        sign = 1 if a.y0 + a.y1 >= b.y0 + b.y1 else -1
    return area, pen, axis_x, sign


@dataclass(frozen=True, slots=True)
class SideOverlap:
    """Overlap of two piece groups: total area, largest penetration, union of the intersection boxes and the
    way out of the worst pair (for a fix hint)."""

    area: int
    pen: int
    box: tuple[int, int, int, int]
    axis_x: bool
    sign: int


NO_OVERLAP = SideOverlap(0, 0, (0, 0, 0, 0), True, 1)


def groups_overlap(ga: Sequence[Piece], gb: Sequence[Piece]) -> SideOverlap:
    area = 0
    pen = 0
    box: list[int] | None = None
    axis_x, sign = True, 1
    for a in ga:
        for b in gb:
            if a.x0 >= b.x1 or b.x0 >= a.x1 or a.y0 >= b.y1 or b.y0 >= a.y1:
                continue
            ar, pe, ax, sg = pair_overlap(a, b)
            if ar <= 0:
                continue
            area += ar
            ib = (max(a.x0, b.x0), max(a.y0, b.y0), min(a.x1, b.x1), min(a.y1, b.y1))
            if box is None:
                box = list(ib)
            else:
                box = [min(box[0], ib[0]), min(box[1], ib[1]), max(box[2], ib[2]), max(box[3], ib[3])]
            if pe > pen:
                pen, axis_x, sign = pe, ax, sg
    if box is None:
        return NO_OVERLAP
    return SideOverlap(area, pen, (box[0], box[1], box[2], box[3]), axis_x, sign)


def group_box(pieces: Sequence[Piece]) -> tuple[int, int, int, int] | None:
    if not pieces:
        return None
    return (
        min(p.x0 for p in pieces),
        min(p.y0 for p in pieces),
        max(p.x1 for p in pieces),
        max(p.y1 for p in pieces),
    )


@dataclass(frozen=True, slots=True)
class RelShape:
    top: tuple[Rel, ...]
    bottom: tuple[Rel, ...]


@dataclass(frozen=True, slots=True)
class Placed:
    """Courtyard pieces of one footprint on the board, per board side."""

    top: tuple[Piece, ...]
    bottom: tuple[Piece, ...]
    pose: tuple[int, int, int, int] = (0, 0, 0, 0)
    """``(x, y, rot, side)`` the pieces were placed at."""

    def side(self, s: int) -> tuple[Piece, ...]:
        return self.bottom if s else self.top

    @property
    def both(self) -> tuple[Piece, ...]:
        return self.top + self.bottom


def has_courtyard(fp: Footprint) -> bool:
    return bool(fp.courtyard_mount or fp.courtyard_opposite)


def is_stand_in(fp: Footprint) -> bool:
    """True when ``fp`` has pads but no courtyard on either side, so its pads stand in for the body."""
    return bool(fp.pads) and not has_courtyard(fp)


def stand_in_courtyard(fp: Footprint) -> tuple[Polygon, ...]:
    """Stand-in courtyard of a part with pads and no courtyard: one pad bounding rectangle per pad (non-plated
    holes included), around the footprint origin on the mount side, sorted by their points. ``()`` for a
    part that has a courtyard or no pads.

    Heuristic, not a standard: the pads stand in for the body, so a part can sit under a body that lies
    between its pins. Pure and deterministic; int nm.
    """
    if not is_stand_in(fp):
        return ()
    polys = [pad_box_on_board(p, 0, 0, 0, 0) for p in fp.pads]
    polys.sort(key=lambda q: tuple(int(v) for v in q.pts.ravel()))
    return tuple(polys)


def courtyard_area(fp: Footprint) -> int:
    """Summed courtyard area (nm2, both sides) of ``fp``, its stand-in counted when it has no courtyard."""
    polys = (*fp.courtyard_mount, *fp.courtyard_opposite, *stand_in_courtyard(fp))
    return sum(abs(area2(c)) for c in polys) // 2


def pad_copper_sides(pad: Pad, side: int) -> tuple[int, ...]:
    """Board sides (0 top, 1 bottom) whose outer copper layer the pad occupies.

    Through-hole and non-plated pads span the board. Surface pads follow their layer list, which is in the
    footprint frame: ``F.Cu`` is the mount side.
    """
    if pad.kind in (PadKind.THT, PadKind.NPTH):
        return (0, 1)
    out: set[int] = set()
    for layer in pad.layers:
        if layer in ("*.Cu", "F&B.Cu"):
            out.update((0, 1))
        elif layer == "F.Cu":
            out.add(side)
        elif layer == "B.Cu":
            out.add(1 - side)
    return tuple(sorted(out))


class ShapeCache:
    """Shapes of every footprint row per ``(rot, side)``, built on first use. Memoisation only."""

    def __init__(self, static: BoardStatic, stand_in: bool = False) -> None:
        self.static = static
        self.stand_in = stand_in
        """Give a part with pads and no courtyard its stand-in courtyard (mount side)."""
        self._rel: dict[tuple[int, int, int], RelShape] = {}
        self._pads: dict[tuple[int, int, int], tuple[tuple[tuple[int, ...], Rel], ...]] = {}
        self._outlines: dict[tuple[int, int, int], tuple[tuple[tuple[int, ...], Rel], ...]] = {}
        self._reach: dict[int, int] = {}

    def rel(self, i: int, rot: int, side: int) -> RelShape:
        key = (i, rot, side)
        hit = self._rel.get(key)
        if hit is None:
            fp = self.static.footprints[i]

            def conv(polys: tuple[Polygon, ...]) -> tuple[Rel, ...]:
                return tuple(Rel(to_board(p.pts, 0, 0, rot, side)) for p in polys)

            mount_polys = fp.courtyard_mount
            if self.stand_in and not has_courtyard(fp):
                mount_polys = stand_in_courtyard(fp)
            mount, opposite = conv(mount_polys), conv(fp.courtyard_opposite)
            hit = RelShape(opposite, mount) if side == int(Side.BOTTOM) else RelShape(mount, opposite)
            self._rel[key] = hit
        return hit

    def place(self, i: int, x: int, y: int, rot: int, side: int) -> Placed:
        r = self.rel(i, rot, side)
        return Placed(
            tuple(Piece(p, x, y) for p in r.top),
            tuple(Piece(p, x, y) for p in r.bottom),
            (x, y, rot, side),
        )

    def pads(self, i: int, x: int, y: int, rot: int, side: int) -> list[tuple[tuple[int, ...], Piece]]:
        """Pad bounding boxes on the board with the board sides of their copper."""
        key = (i, rot, side)
        hit = self._pads.get(key)
        if hit is None:
            fp = self.static.footprints[i]
            hit = tuple(
                (pad_copper_sides(p, side), Rel(np.asarray(pad_box_on_board(p, 0, 0, rot, side).pts)))
                for p in fp.pads
            )
            self._pads[key] = hit
        return [(sides, Piece(rel, x, y)) for sides, rel in hit]

    def pad_outlines(
        self, i: int, x: int, y: int, rot: int, side: int
    ) -> list[tuple[tuple[int, ...], Piece]]:
        """``pads`` with the true outline of round, oval, rounded and chamfered pads instead of the box
        (custom and trapezoid pads stay boxes)."""
        key = (i, rot, side)
        hit = self._outlines.get(key)
        if hit is None:
            fp = self.static.footprints[i]
            hit = tuple(
                (pad_copper_sides(p, side), Rel(np.asarray(pad_polygon_on_board(p, 0, 0, rot, side).pts)))
                for p in fp.pads
            )
            self._outlines[key] = hit
        return [(sides, Piece(rel, x, y)) for sides, rel in hit]

    def reach(self, i: int) -> int:
        """Radius around the footprint origin that contains every courtyard and pad box, whatever the pose."""
        r = self._reach.get(i)
        if r is None:
            fp = self.static.footprints[i]
            best = 0
            for poly in (*fp.courtyard_mount, *fp.courtyard_opposite):
                for px, py in poly.pts.tolist():
                    best = max(best, math.isqrt(px * px + py * py) + 1)
            for pad in fp.pads:
                cx, cy = pad.at
                w, h = pad.size
                best = max(best, math.isqrt(cx * cx + cy * cy) + math.isqrt(w * w + h * h) // 2 + 4)
            r = best
            self._reach[i] = r
        return r


def empty_box_arrays(n: int) -> NDArray[np.int64]:
    """``(2, 4, n)`` box store (side, x0/y0/x1/y1, row) with every row empty."""
    arr = np.empty((2, 4, n), dtype=np.int64)
    arr[:, 0:2, :] = EMPTY_BIG
    arr[:, 2:4, :] = -EMPTY_BIG
    return arr


def set_row_boxes(boxes: NDArray[np.int64], row: int, placed: Placed) -> None:
    for s in (0, 1):
        gb = group_box(placed.side(s))
        if gb is None:
            boxes[s, 0, row] = EMPTY_BIG
            boxes[s, 1, row] = EMPTY_BIG
            boxes[s, 2, row] = -EMPTY_BIG
            boxes[s, 3, row] = -EMPTY_BIG
        else:
            boxes[s, 0, row], boxes[s, 1, row], boxes[s, 2, row], boxes[s, 3, row] = gb


def overlapping_rows(boxes: NDArray[np.int64], side: int, box: tuple[int, int, int, int]) -> NDArray[np.intp]:
    """Rows whose box on ``side`` has positive-area overlap with ``box``."""
    b = boxes[side]
    x0, y0, x1, y1 = box
    mod = _native.NATIVE
    if mod is not None:
        try:
            raw = mod.rows_overlapping(b, b.shape[1], x0, y0, x1, y1)
        except _native.BAD_ARGUMENT:
            raw = None
        if raw is not None:
            return np.frombuffer(raw, dtype=np.intp)  # pyright: ignore[reportUnknownMemberType]
    mask = (b[0] < x1) & (b[2] > x0) & (b[1] < y1) & (b[3] > y0)
    return np.flatnonzero(mask)  # pyright: ignore[reportUnknownMemberType]


def courtyard_missing(static: BoardStatic) -> list[Footprint]:
    """Footprints with no courtyard on either side, in key order."""
    return [fp for fp in static.footprints if not has_courtyard(fp)]
