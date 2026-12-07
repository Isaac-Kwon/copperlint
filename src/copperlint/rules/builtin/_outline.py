"""Outline queries for the HARD rules: fast "nothing near here" test, region test and exact boundary distance.

The outline is a set of rings (outer ring plus cut-outs). The region is the outer ring minus the interiors of
the cut-outs; boundaries belong to it. Nearly every part sits far from every edge, so ``clear_of_edges``
answers with a few vectorised box tests and the exact kernel runs only for parts at or near an edge.
"""

from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
from numpy.typing import NDArray

from copperlint.core.model import Outline, Polygon
from copperlint.core.units import KERNEL_LIMIT_NM

Pt = tuple[int, int]
Box = tuple[int, int, int, int]


class OutlineIndex:
    def __init__(self, outline: Outline) -> None:
        self.outline = outline
        self.rings: list[list[Pt]] = [_ring(outline.outer), *(_ring(h) for h in outline.holes)]
        a: list[Pt] = []
        b: list[Pt] = []
        for r in self.rings:
            prev = r[-1]
            for p in r:
                a.append(prev)
                b.append(p)
                prev = p
        self.ax: NDArray[np.int64] = np.array([p[0] for p in a], dtype=np.int64)
        self.ay: NDArray[np.int64] = np.array([p[1] for p in a], dtype=np.int64)
        self.bx: NDArray[np.int64] = np.array([p[0] for p in b], dtype=np.int64)
        self.by: NDArray[np.int64] = np.array([p[1] for p in b], dtype=np.int64)
        self.sx0: NDArray[np.int64] = np.minimum(self.ax, self.bx)
        self.sx1: NDArray[np.int64] = np.maximum(self.ax, self.bx)
        self.sy0: NDArray[np.int64] = np.minimum(self.ay, self.by)
        self.sy1: NDArray[np.int64] = np.maximum(self.ay, self.by)
        extent = int(max(np.abs(self.ax).max(), np.abs(self.ay).max())) if len(a) else 0
        self.fast = extent < KERNEL_LIMIT_NM // 2
        o = outline.outer.pts
        self.bbox: Box = (int(o[:, 0].min()), int(o[:, 1].min()), int(o[:, 0].max()), int(o[:, 1].max()))

    def near_edges(self, box: Box, margin: int) -> bool:
        """True when some outline segment's box meets ``box`` grown by ``margin`` (conservative)."""
        x0, y0, x1, y1 = box
        m = (
            (self.sx1 >= x0 - margin)
            & (self.sx0 <= x1 + margin)
            & (self.sy1 >= y0 - margin)
            & (self.sy0 <= y1 + margin)
        )
        return bool(m.any())

    def inside_region(self, p: Pt) -> bool:
        """Even-odd test over all rings; only valid for a point that is on no segment."""
        px, py = p
        ay, by = self.ay, self.by
        straddle = (ay > py) != (by > py)
        lhs = (self.bx - self.ax) * (py - ay)
        rhs = (px - self.ax) * (by - ay)
        up = by > ay
        right = (up & (rhs < lhs)) | (~up & (rhs > lhs))
        return bool(int((straddle & right).sum()) & 1)

    def clear_of_edges(self, box: Box, p: Pt, margin: int) -> bool:
        """True when ``box`` (all of it) lies in the region at least ``margin`` from every edge.

        ``p`` is any point of the box. Needs ``fast`` (coordinates small enough for int64 products).
        """
        if not self.fast or abs(p[0]) >= KERNEL_LIMIT_NM // 2 or abs(p[1]) >= KERNEL_LIMIT_NM // 2:
            return False
        if self.near_edges(box, max(margin, 1)):
            return False
        return self.inside_region(p)


def _ring(poly: Polygon) -> list[Pt]:
    return [(int(a), int(b)) for a, b in poly.pts.tolist()]


# --------------------------------------------------------------------------- exact distances


def seg_d2(p: Pt, a: Pt, b: Pt) -> tuple[Fraction, tuple[Fraction, Fraction]]:
    """Squared distance from ``p`` to segment ``ab`` (exact) and the nearest point on the segment."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    dd = dx * dx + dy * dy
    wx, wy = p[0] - a[0], p[1] - a[1]
    if dd == 0:
        return Fraction(wx * wx + wy * wy), (Fraction(a[0]), Fraction(a[1]))
    t = wx * dx + wy * dy
    if t <= 0:
        return Fraction(wx * wx + wy * wy), (Fraction(a[0]), Fraction(a[1]))
    if t >= dd:
        ex, ey = p[0] - b[0], p[1] - b[1]
        return Fraction(ex * ex + ey * ey), (Fraction(b[0]), Fraction(b[1]))
    cr = wx * dy - wy * dx
    q = (a[0] + Fraction(t * dx, dd), a[1] + Fraction(t * dy, dd))
    return Fraction(cr * cr, dd), (Fraction(q[0]), Fraction(q[1]))


def round_sqrt(x: Fraction) -> int:
    """``sqrt(x)`` rounded half to even, exact."""
    n, d = x.numerator, x.denominator
    k = math.isqrt(n // d)
    lhs, rhs = 4 * n, (2 * k + 1) ** 2 * d
    if lhs > rhs or (lhs == rhs and k & 1):
        k += 1
    return k


def nearest_on_rings(p: Pt, rings: list[list[Pt]]) -> tuple[Fraction, tuple[Fraction, Fraction]] | None:
    best: tuple[Fraction, tuple[Fraction, Fraction]] | None = None
    for r in rings:
        prev = r[-1]
        for v in r:
            cand = seg_d2(p, prev, v)
            if best is None or cand[0] < best[0]:
                best = cand
            prev = v
    return best


def ring_boundary_gap(idx: OutlineIndex, ring: list[Pt], cap: int) -> int | None:
    """Smallest distance between ``ring`` and the outline boundary, if it is below ``cap``; else ``None``.

    Both directions are measured (ring vertices to outline segments, outline vertices to ring segments),
    which is exact for non-crossing rings. Only segments that can be closer than ``cap`` are examined.
    """
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    box = (min(xs), min(ys), max(xs), max(ys))
    x0, y0, x1, y1 = box
    sel = np.flatnonzero(  # pyright: ignore[reportUnknownMemberType]
        (idx.sx1 >= x0 - cap) & (idx.sx0 <= x1 + cap) & (idx.sy1 >= y0 - cap) & (idx.sy0 <= y1 + cap)
    ).tolist()
    best: Fraction | None = None
    for k in sel:
        a = (int(idx.ax[k]), int(idx.ay[k]))
        b = (int(idx.bx[k]), int(idx.by[k]))
        for v in ring:
            d, _ = seg_d2(v, a, b)
            if best is None or d < best:
                best = d
        prev = ring[-1]
        for v in ring:
            for o in (a, b):
                d, _ = seg_d2(o, prev, v)
                if best is None or d < best:
                    best = d
            prev = v
    if best is None:
        return None
    r = round_sqrt(best)
    return r if r < cap else None
