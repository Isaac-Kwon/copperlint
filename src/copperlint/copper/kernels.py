"""Exact geometry kernels for the copper model: integer / Fraction arithmetic, no libm.

Everything here works on int nm points. Rational intermediates use ``Fraction`` or scaled integers and are
rounded once, half to even, at the end. Roots go through ``math.isqrt`` or 50-digit ``Decimal``.

Rings are simple closed rings in either winding; fractured zone fills (one ring with zero-width bridges to
its holes) are valid input: inside tests use even-odd parity, so holes work, and boundary points count as
inside.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from typing import Any, TypeAlias

import numpy as np
from numpy.typing import NDArray

from copperlint import _native as native
from copperlint.core.model import Polygon
from copperlint.core.units import Nm, Nm2, div_round

Pt: TypeAlias = tuple[int, int]

GRID_CELL_NM: int = 2_000_000
"""Cell edge of ``GridIndex`` (2 mm)."""

_PREC = 50
_SMALL_RING = 48


# --------------------------------------------------------------------------- scalars


def isqrt_round(n: int) -> int:
    """``sqrt(n)`` rounded to the nearest integer (no ties exist for integer ``n``)."""
    if n < 0:
        raise ValueError("negative radicand")
    k = math.isqrt(n)
    return k + 1 if n > k * k + k else k


def idist(p: Pt, q: Pt) -> Nm:
    """Euclidean distance rounded to the nearest nm, exact."""
    dx, dy = p[0] - q[0], p[1] - q[1]
    return isqrt_round(dx * dx + dy * dy)


def _cross(ox: int, oy: int, ax: int, ay: int, bx: int, by: int) -> int:
    return (ax - ox) * (by - oy) - (ay - oy) * (bx - ox)


# --------------------------------------------------------------------------- point / segment distances


def pt_seg_d2n(p: Pt, a: Pt, b: Pt) -> tuple[int, int]:
    """Squared distance point -> segment as ``(num, den)``, ``den > 0``."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    wx, wy = p[0] - a[0], p[1] - a[1]
    dd = dx * dx + dy * dy
    t = wx * dx + wy * dy
    if dd == 0 or t <= 0:
        return wx * wx + wy * wy, 1
    if t >= dd:
        ex, ey = p[0] - b[0], p[1] - b[1]
        return ex * ex + ey * ey, 1
    c = wx * dy - wy * dx
    return c * c, dd


def point_segment_dist2(p: Pt, a: Pt, b: Pt) -> Fraction:
    """Exact squared distance from ``p`` to segment ``ab`` in nm2."""
    n, d = pt_seg_d2n(p, a, b)
    return Fraction(n, d)


def _seg_intersect(a1: Pt, b1: Pt, a2: Pt, b2: Pt) -> bool:
    """Closed segments share a point (touching and collinear overlap count)."""
    if (
        max(a1[0], b1[0]) < min(a2[0], b2[0])
        or max(a2[0], b2[0]) < min(a1[0], b1[0])
        or max(a1[1], b1[1]) < min(a2[1], b2[1])
        or max(a2[1], b2[1]) < min(a1[1], b1[1])
    ):
        return False
    o1 = _cross(*a1, *b1, *a2)
    o2 = _cross(*a1, *b1, *b2)
    o3 = _cross(*a2, *b2, *a1)
    o4 = _cross(*a2, *b2, *b1)
    if ((o1 > 0 and o2 < 0) or (o1 < 0 and o2 > 0)) and ((o3 > 0 and o4 < 0) or (o3 < 0 and o4 > 0)):
        return True
    # touching / collinear: bounding boxes overlap, so a zero orientation means on the other segment
    # only when the point lies inside the other box, which the box test above does not prove: check it.
    for o, p, s0, s1 in ((o1, a2, a1, b1), (o2, b2, a1, b1), (o3, a1, a2, b2), (o4, b1, a2, b2)):
        if (
            o == 0
            and min(s0[0], s1[0]) <= p[0] <= max(s0[0], s1[0])
            and min(s0[1], s1[1]) <= p[1] <= max(s0[1], s1[1])
        ):
            return True
    return False


def seg_seg_d2n(a1: Pt, b1: Pt, a2: Pt, b2: Pt) -> tuple[int, int]:
    if _seg_intersect(a1, b1, a2, b2):
        return 0, 1
    best = pt_seg_d2n(a1, a2, b2)
    for cand in (pt_seg_d2n(b1, a2, b2), pt_seg_d2n(a2, a1, b1), pt_seg_d2n(b2, a1, b1)):
        if cand[0] * best[1] < best[0] * cand[1]:
            best = cand
    return best


def segment_segment_dist2(a1: Pt, b1: Pt, a2: Pt, b2: Pt) -> Fraction:
    """Exact squared distance between two closed segments in nm2 (0 when they touch)."""
    n, d = seg_seg_d2n(a1, b1, a2, b2)
    return Fraction(n, d)


def capsules_overlap(a1: Pt, b1: Pt, w1: int, a2: Pt, b2: Pt, w2: int) -> bool:
    """Round-ended tracks of widths ``w1`` and ``w2`` share copper (touching counts)."""
    r = (w1 + w2) // 2 + 1
    if (
        max(a1[0], b1[0]) + r < min(a2[0], b2[0])
        or max(a2[0], b2[0]) + r < min(a1[0], b1[0])
        or max(a1[1], b1[1]) + r < min(a2[1], b2[1])
        or max(a2[1], b2[1]) + r < min(a1[1], b1[1])
    ):
        return False
    n, d = seg_seg_d2n(a1, b1, a2, b2)
    s = w1 + w2
    return 4 * n <= s * s * d


def foot_on_segment(p: Pt, a: Pt, b: Pt) -> Pt:
    """Point of segment ``ab`` closest to ``p``, rounded half to even to whole nm."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    dd = dx * dx + dy * dy
    if dd == 0:
        return a
    t = (p[0] - a[0]) * dx + (p[1] - a[1]) * dy
    if t <= 0:
        return a
    if t >= dd:
        return b
    return (a[0] + div_round(dx * t, dd), a[1] + div_round(dy * t, dd))


def closest_points(a1: Pt, b1: Pt, a2: Pt, b2: Pt) -> tuple[Pt, Pt]:
    """Closest pair ``(point on 1, point on 2)`` of two closed segments, rounded to whole nm.

    A proper crossing returns its (rounded) intersection twice. Otherwise the pair is the best of the four
    endpoint-to-segment feet; ties go to the pair that sorts first, so the answer for ``(1, 2)`` and
    ``(2, 1)`` is the same pair.
    """
    d1x, d1y = b1[0] - a1[0], b1[1] - a1[1]
    d2x, d2y = b2[0] - a2[0], b2[1] - a2[1]
    den = d1x * d2y - d1y * d2x
    if den != 0:
        qx, qy = a2[0] - a1[0], a2[1] - a1[1]
        tn = qx * d2y - qy * d2x
        un = qx * d1y - qy * d1x
        if den < 0:
            den, tn, un = -den, -tn, -un
        if 0 < tn < den and 0 < un < den:
            p = (a1[0] + div_round(d1x * tn, den), a1[1] + div_round(d1y * tn, den))
            return p, p
    cands: list[tuple[Pt, Pt]] = []
    for e in (a1, b1):
        cands.append((e, foot_on_segment(e, a2, b2)))
    for e in (a2, b2):
        cands.append((foot_on_segment(e, a1, b1), e))
    # nearest pair; ties by the sorted pair of points so that swapping the segments gives the same pair
    return min(cands, key=lambda c: (_pt_d2(c), tuple(sorted(c))))


def _pt_d2(pq: tuple[Pt, Pt]) -> int:
    dx, dy = pq[0][0] - pq[1][0], pq[0][1] - pq[1][1]
    return dx * dx + dy * dy


# --------------------------------------------------------------------------- rings


_MAX_INT64_DEN = 1 << 32
"""Largest denominator for which ``coordinate * den`` stays inside int64 (coordinates are below 2^30)."""


class Ring:
    """A polygon ring with cached integer arrays for exact inside and distance tests."""

    __slots__ = ("_handle", "bbox", "edges", "n", "pts", "x0", "x1", "y0", "y1")

    def __init__(self, poly: Polygon) -> None:
        arr = np.asarray(poly.pts, dtype=np.int64)
        self.n = int(arr.shape[0])
        self.pts: list[Pt] = [(int(x), int(y)) for x, y in arr.tolist()]
        nxt = np.roll(arr, -1, axis=0)
        self.x0: NDArray[np.int64] = arr[:, 0].copy()
        self.y0: NDArray[np.int64] = arr[:, 1].copy()
        self.x1: NDArray[np.int64] = nxt[:, 0].copy()
        self.y1: NDArray[np.int64] = nxt[:, 1].copy()
        self.bbox: tuple[int, int, int, int] = (
            int(arr[:, 0].min()),
            int(arr[:, 1].min()),
            int(arr[:, 0].max()),
            int(arr[:, 1].max()),
        )
        self.edges: list[tuple[int, int, int, int]] | None = None
        self._handle: Any = None

    def native_ring(self, mod: Any) -> Any:
        """This ring's edges held by the native module (built once; ``mod`` is the module in use)."""
        if self._handle is None:
            self._handle = mod.Ring(np.ascontiguousarray(np.stack((self.x0, self.y0, self.x1, self.y1))))
        return self._handle

    def edge_list(self) -> list[tuple[int, int, int, int]]:
        if self.edges is None:
            self.edges = list(
                zip(self.x0.tolist(), self.y0.tolist(), self.x1.tolist(), self.y1.tolist(), strict=True)
            )
        return self.edges

    def area2(self) -> int:
        """Doubled signed area (exact), positive for counter-clockwise rings in a y-up frame."""
        x0 = self.x0.astype(object)
        y0 = self.y0.astype(object)
        x1 = self.x1.astype(object)
        y1 = self.y1.astype(object)
        return int(sum(x0 * y1 - x1 * y0))

    def edges_in_box(self, xlo: int, ylo: int, xhi: int, yhi: int) -> list[tuple[int, int, int, int]]:
        """Edges whose bounding box meets the closed box."""
        mod = native.NATIVE
        if mod is not None:
            try:
                found = self.native_ring(mod).edges_in_box(xlo, ylo, xhi, yhi)
            except native.BAD_ARGUMENT:
                found = None
            if found is not None:
                return found
        if self.n <= _SMALL_RING:
            return [
                e
                for e in self.edge_list()
                if min(e[0], e[2]) <= xhi
                and max(e[0], e[2]) >= xlo
                and min(e[1], e[3]) <= yhi
                and max(e[1], e[3]) >= ylo
            ]
        m = (
            (np.minimum(self.x0, self.x1) <= xhi)
            & (np.maximum(self.x0, self.x1) >= xlo)
            & (np.minimum(self.y0, self.y1) <= yhi)
            & (np.maximum(self.y0, self.y1) >= ylo)
        )
        idx = np.nonzero(m)[0]
        return list(
            zip(
                self.x0[idx].tolist(),
                self.y0[idx].tolist(),
                self.x1[idx].tolist(),
                self.y1[idx].tolist(),
                strict=True,
            )
        )

    def box_hits(self, xlo: int, ylo: int, xhi: int, yhi: int) -> bool:
        b = self.bbox
        return not (b[2] < xlo or b[0] > xhi or b[3] < ylo or b[1] > yhi)

    def contains(self, p: Pt) -> int:
        """-1 outside, 0 on the boundary, 1 inside (even-odd, exact)."""
        px, py = p
        bx0, by0, bx1, by1 = self.bbox
        if px < bx0 or px > bx1 or py < by0 or py > by1:
            return -1
        mod = native.NATIVE
        if mod is not None:
            try:
                got = self.native_ring(mod).contains(px, py, 1)
            except native.BAD_ARGUMENT:
                got = None
            if got is not None:
                return got
        if self.n <= _SMALL_RING:
            return _contains_edges(self.edge_list(), px, py, 1)
        m = (np.minimum(self.y0, self.y1) <= py) & (np.maximum(self.y0, self.y1) >= py)
        m &= np.maximum(self.x0, self.x1) >= px
        idx = np.nonzero(m)[0]
        edges = list(
            zip(
                self.x0[idx].tolist(),
                self.y0[idx].tolist(),
                self.x1[idx].tolist(),
                self.y1[idx].tolist(),
                strict=True,
            )
        )
        return _contains_edges(edges, px, py, 1)

    def contains_scaled(self, px: int, py: int, den: int) -> int:
        """Like ``contains`` for the rational point ``(px / den, py / den)``, ``den > 0``."""
        bx0, by0, bx1, by1 = self.bbox
        if px < bx0 * den or px > bx1 * den or py < by0 * den or py > by1 * den:
            return -1
        mod = native.NATIVE
        if mod is not None:
            try:
                got = self.native_ring(mod).contains(px, py, den)
            except native.BAD_ARGUMENT:
                got = None
            if got is not None:
                return got
        ylo, yhi = py // den, -((-py) // den)
        reach = max(abs(bx0), abs(bx1), abs(by0), abs(by1))
        if den >= _MAX_INT64_DEN or den.bit_length() + reach.bit_length() >= 62:
            # coordinate * den would overflow int64: float prefilter, then the exact integer test
            xf, yf = px / den, py / den  # correctly rounded; the 1 nm margin dwarfs the error
            keep = (np.minimum(self.y0, self.y1) <= yf + 1) & (np.maximum(self.y0, self.y1) >= yf - 1)
            keep &= np.maximum(self.x0, self.x1) >= xf - 1
            sel = np.nonzero(keep)[0].tolist()
            edges = self.edge_list()
            return _contains_edges([edges[i] for i in sel], px, py, den)
        m = (np.minimum(self.y0, self.y1) <= yhi) & (np.maximum(self.y0, self.y1) >= ylo)
        m &= np.maximum(self.x0, self.x1) * den >= px
        idx = np.nonzero(m)[0]
        edges = list(
            zip(
                self.x0[idx].tolist(),
                self.y0[idx].tolist(),
                self.x1[idx].tolist(),
                self.y1[idx].tolist(),
                strict=True,
            )
        )
        return _contains_edges(edges, px, py, den)


def _contains_edges(edges: Iterable[tuple[int, int, int, int]], px: int, py: int, den: int) -> int:
    inside = False
    for ax, ay, bx, by in edges:
        o = (bx - ax) * (py - ay * den) - (by - ay) * (px - ax * den)
        if (
            o == 0
            and min(ax, bx) * den <= px <= max(ax, bx) * den
            and min(ay, by) * den <= py <= max(ay, by) * den
        ):
            return 0
        if (ay * den > py) != (by * den > py) and (o > 0) == (by > ay):
            inside = not inside
    return 1 if inside else -1


def ring_contains(ring: Ring, p: Pt) -> int:
    return ring.contains(p)


def capsule_polygon_overlap(a: Pt, b: Pt, width: Nm, ring: Ring) -> bool:
    """A round-ended track (segment ``ab``, ``width``) shares copper with the ring's region.

    Touching counts. A zero-length segment is a disc of diameter ``width``.
    """
    r = width // 2 + 1
    if not ring.box_hits(min(a[0], b[0]) - r, min(a[1], b[1]) - r, max(a[0], b[0]) + r, max(a[1], b[1]) + r):
        return False
    if ring.contains(a) >= 0 or ring.contains(b) >= 0:
        return True
    for ex0, ey0, ex1, ey1 in ring.edges_in_box(
        min(a[0], b[0]) - r, min(a[1], b[1]) - r, max(a[0], b[0]) + r, max(a[1], b[1]) + r
    ):
        n, d = seg_seg_d2n(a, b, (ex0, ey0), (ex1, ey1))
        if 4 * n <= width * width * d:
            return True
    return False


def rings_touch(small: Ring, big: Ring) -> bool:
    """The two regions share a point (touching counts)."""
    sb = small.bbox
    if not big.box_hits(*sb):
        return False
    for p in small.pts:
        if big.contains(p) >= 0:
            return True
    edges_big = big.edges_in_box(*sb)
    for ex0, ey0, _ex1, _ey1 in edges_big:
        if small.contains((ex0, ey0)) >= 0:
            return True
    for ax, ay, bx, by in small.edge_list():
        for ex0, ey0, ex1, ey1 in edges_big:
            if _seg_intersect((ax, ay), (bx, by), (ex0, ey0), (ex1, ey1)):
                return True
    return False


def segment_polygon_intervals(a: Pt, b: Pt, ring: Ring) -> list[tuple[Fraction, Fraction]]:
    """Parameter intervals ``[t0, t1]`` (``t`` in ``[0, 1]``, ``P = a + t (b - a)``) of the segment inside
    the ring; the boundary counts as inside. Touching points (zero length) are dropped, adjacent intervals
    are merged. A zero-length segment gives ``[(0, 1)]`` when inside, else ``[]``."""
    if a == b:
        return [(Fraction(0), Fraction(1))] if ring.contains(a) >= 0 else []
    xlo, xhi = min(a[0], b[0]), max(a[0], b[0])
    ylo, yhi = min(a[1], b[1]), max(a[1], b[1])
    if not ring.box_hits(xlo, ylo, xhi, yhi):
        return []
    rx, ry = b[0] - a[0], b[1] - a[1]
    rr = rx * rx + ry * ry
    params: set[Fraction] = {Fraction(0), Fraction(1)}
    for cx, cy, dx, dy in ring.edges_in_box(xlo, ylo, xhi, yhi):
        sx, sy = dx - cx, dy - cy
        den = rx * sy - ry * sx
        qx, qy = cx - a[0], cy - a[1]
        if den != 0:
            tn = qx * sy - qy * sx
            un = qx * ry - qy * rx
            t = Fraction(tn, den)
            u = Fraction(un, den)
            if 0 <= t <= 1 and 0 <= u <= 1:
                params.add(t)
        elif qx * ry - qy * rx == 0:
            for ex, ey in ((cx, cy), (dx, dy)):
                t = Fraction((ex - a[0]) * rx + (ey - a[1]) * ry, rr)
                if 0 <= t <= 1:
                    params.add(t)
    ts = sorted(params)
    out: list[tuple[Fraction, Fraction]] = []
    for t0, t1 in zip(ts, ts[1:], strict=False):
        mid = (t0 + t1) / 2
        den = mid.denominator
        px = a[0] * den + rx * mid.numerator
        py = a[1] * den + ry * mid.numerator
        if ring.contains_scaled(px, py, den) >= 0:
            if out and out[-1][1] == t0:
                out[-1] = (out[-1][0], t1)
            else:
                out.append((t0, t1))
    return out


# --------------------------------------------------------------------------- covered length


@dataclass(frozen=True, slots=True)
class Capsule:
    """A round-ended track (``a == b`` is a disc of diameter ``width``)."""

    a: Pt
    b: Pt
    width: Nm


Shape: TypeAlias = Capsule | Ring


def _clip(lo: Decimal, hi: Decimal) -> tuple[Decimal, Decimal] | None:
    lo, hi = max(lo, Decimal(0)), min(hi, Decimal(1))
    return (lo, hi) if lo < hi else None


def _disc_interval(p: Pt, q: Pt, c: Pt, r2: Fraction) -> tuple[Decimal, Decimal] | None:
    """Parameters ``t`` with ``|p + t (q - p) - c|^2 <= r2``, clipped to ``[0, 1]``."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    wx, wy = p[0] - c[0], p[1] - c[1]
    aa = dx * dx + dy * dy
    bb = dx * wx + dy * wy
    cc = Fraction(wx * wx + wy * wy) - r2
    if aa == 0:
        return (Decimal(0), Decimal(1)) if cc <= 0 else None
    disc = Fraction(bb * bb) - aa * cc
    if disc < 0:
        return None
    with localcontext() as ctx:
        ctx.prec = _PREC
        dd = Decimal(disc.numerator) / Decimal(disc.denominator)
        sq = dd.sqrt()
        return _clip((-Decimal(bb) - sq) / Decimal(aa), (-Decimal(bb) + sq) / Decimal(aa))


def _capsule_intervals(p: Pt, q: Pt, cap: Capsule) -> list[tuple[Decimal, Decimal]]:
    r2 = Fraction(cap.width * cap.width, 4)
    out: list[tuple[Decimal, Decimal]] = []
    for c in (cap.a, cap.b):
        iv = _disc_interval(p, q, c, r2)
        if iv:
            out.append(iv)
        if cap.a == cap.b:
            return out
    ux, uy = cap.b[0] - cap.a[0], cap.b[1] - cap.a[1]
    l2 = ux * ux + uy * uy
    dx, dy = q[0] - p[0], q[1] - p[1]
    with localcontext() as ctx:
        ctx.prec = _PREC
        lo, hi = Decimal(0), Decimal(1)
        c0 = (p[0] - cap.a[0]) * uy - (p[1] - cap.a[1]) * ux
        c1 = dx * uy - dy * ux
        rl = Decimal(cap.width) / 2 * Decimal(l2).sqrt()
        if c1 == 0:
            if abs(Decimal(c0)) > rl:
                return out
        else:
            t0, t1 = (-rl - c0) / Decimal(c1), (rl - c0) / Decimal(c1)
            lo, hi = max(lo, min(t0, t1)), min(hi, max(t0, t1))
        s0 = (p[0] - cap.a[0]) * ux + (p[1] - cap.a[1]) * uy
        s1 = dx * ux + dy * uy
        if s1 == 0:
            if not 0 <= s0 <= l2:
                return out
        else:
            t0, t1 = Decimal(-s0) / Decimal(s1), Decimal(l2 - s0) / Decimal(s1)
            lo, hi = max(lo, min(t0, t1)), min(hi, max(t0, t1))
        iv2 = _clip(lo, hi)
        if iv2:
            out.append(iv2)
    return out


def segment_covered_intervals(p: Pt, q: Pt, shapes: Sequence[Shape]) -> list[tuple[Decimal, Decimal]]:
    """Parameters ``t`` in ``[0, 1]`` along ``p -> q`` that lie inside the union of ``shapes``: disjoint
    intervals in increasing order, ends as 50-digit ``Decimal`` (roots) or exact fractions (rings). Empty for
    a zero-length segment."""
    if p == q:
        return []
    with localcontext() as ctx:
        ctx.prec = _PREC
        ivs: list[tuple[Decimal, Decimal]] = []
        sx0, sx1 = min(p[0], q[0]), max(p[0], q[0])
        sy0, sy1 = min(p[1], q[1]), max(p[1], q[1])
        for sh in shapes:
            if isinstance(sh, Ring):
                for f0, f1 in segment_polygon_intervals(p, q, sh):
                    ivs.append(
                        (
                            Decimal(f0.numerator) / Decimal(f0.denominator),
                            Decimal(f1.numerator) / Decimal(f1.denominator),
                        )
                    )
            else:
                r = sh.width // 2 + 1
                if (
                    max(sh.a[0], sh.b[0]) + r < sx0
                    or min(sh.a[0], sh.b[0]) - r > sx1
                    or max(sh.a[1], sh.b[1]) + r < sy0
                    or min(sh.a[1], sh.b[1]) - r > sy1
                ):
                    continue
                ivs.extend(_capsule_intervals(p, q, sh))
        if not ivs:
            return []
        ivs.sort()
        cur_lo, cur_hi = ivs[0]
        merged: list[tuple[Decimal, Decimal]] = []
        for lo, hi in ivs[1:]:
            if lo <= cur_hi:
                cur_hi = max(cur_hi, hi)
            else:
                merged.append((cur_lo, cur_hi))
                cur_lo, cur_hi = lo, hi
        merged.append((cur_lo, cur_hi))
        return merged


def polyline_covered_length(polyline: Sequence[Pt], shapes: Sequence[Shape], *, closed: bool = False) -> Nm:
    """Length of the polyline that lies inside the union of ``shapes`` (capsules and rings), in nm.

    Interval ends are computed with 50-digit ``Decimal`` (roots) or exactly (rings); the total is rounded
    half to even once. ``closed`` adds the segment from the last point back to the first.
    """
    pts = list(polyline)
    segs = list(zip(pts, pts[1:], strict=False))
    if closed and len(pts) > 2:
        segs.append((pts[-1], pts[0]))
    total = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = _PREC
        for p, q in segs:
            merged = segment_covered_intervals(p, q, shapes)
            if not merged:
                continue
            covered = Decimal(0)
            for lo, hi in merged:
                covered += hi - lo
            seg_len = Decimal((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2).sqrt()
            total += covered * seg_len
        return int(total.to_integral_value(rounding=ROUND_HALF_EVEN))


# --------------------------------------------------------------------------- 3-D loop area


def area_vector_3d(points: Sequence[tuple[int, int, int]]) -> tuple[int, int, int]:
    """Doubled vector area ``(Ax2, Ay2, Az2)`` of the closed polygon through ``points``: the doubled
    shoelace sums on the yz, zx and xy projections (exact integers). The polygon closes back to the first
    point. Translation invariant for a closed polygon."""
    ax = ay = az = 0
    n = len(points)
    for i in range(n):
        x0, y0, z0 = points[i]
        x1, y1, z1 = points[(i + 1) % n]
        ax += y0 * z1 - y1 * z0
        ay += z0 * x1 - z1 * x0
        az += x0 * y1 - x1 * y0
    return ax, ay, az


def vector_area_magnitude(points: Sequence[tuple[int, int, int]]) -> Nm2:
    """``|A|`` in nm2 where ``A`` is the vector area, rounded half to even once."""
    ax, ay, az = area_vector_3d(points)
    q = Fraction(ax * ax + ay * ay + az * az, 4)
    n, d = q.numerator, q.denominator
    k = math.isqrt(n // d)
    lhs, rhs = 4 * n, (2 * k + 1) ** 2 * d
    if lhs > rhs or (lhs == rhs and k & 1):
        k += 1
    return k


def polygon_area2(poly: Polygon) -> int:
    """Doubled absolute area of a (possibly fractured) ring, exact."""
    return abs(Ring(poly).area2())


# --------------------------------------------------------------------------- spatial index


class GridIndex:
    """Uniform grid of item ids by bounding box (cell ``GRID_CELL_NM``). Queries return sorted ids, so the
    result does not depend on where the board sits."""

    __slots__ = ("cell", "cells")

    def __init__(self, cell: int = GRID_CELL_NM) -> None:
        self.cell = cell
        self.cells: dict[tuple[int, int], list[int]] = {}

    def insert(self, item: int, xlo: int, ylo: int, xhi: int, yhi: int) -> None:
        c = self.cell
        for cx in range(xlo // c, xhi // c + 1):
            for cy in range(ylo // c, yhi // c + 1):
                self.cells.setdefault((cx, cy), []).append(item)

    def query(self, xlo: int, ylo: int, xhi: int, yhi: int) -> list[int]:
        c = self.cell
        found: set[int] = set()
        for cx in range(xlo // c, xhi // c + 1):
            for cy in range(ylo // c, yhi // c + 1):
                lst = self.cells.get((cx, cy))
                if lst:
                    found.update(lst)
        return sorted(found)
