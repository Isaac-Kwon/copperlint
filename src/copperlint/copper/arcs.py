"""Arc flattening for copper: circumcentre in ``Fraction``, radius by ``isqrt``, midpoint bisection.

The polyline stays within ``max_sagitta`` (default 1 um) of the arc. Start and end are exact; interior
points are ``centre + R * unit(bisector)`` rounded half to even. The arc length is the sum of the chord
lengths of the polyline.
"""

from __future__ import annotations

import math
from fractions import Fraction

from copperlint.copper.kernels import Pt, idist

ARC_SAGITTA_NM: int = 1_000
_MAX_DEPTH = 24


def _rsqrt(x: Fraction) -> int:
    """sqrt of a non-negative Fraction rounded to the nearest int (half to even)."""
    n, d = x.numerator, x.denominator
    k = math.isqrt(n // d)
    lhs, rhs = 4 * n, (2 * k + 1) ** 2 * d
    if lhs > rhs or (lhs == rhs and k & 1):
        k += 1
    return k


def flatten_arc(start: Pt, mid: Pt, end: Pt, max_sagitta: int = ARC_SAGITTA_NM) -> list[Pt]:
    """Polyline ``start .. end`` approximating the arc through ``mid``; collinear input gives a chord."""
    ax, ay = start
    mx, my = mid
    bx, by = end
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if d == 0 or start == end:
        return [start, end]
    sa, sm, sb = ax * ax + ay * ay, mx * mx + my * my, bx * bx + by * by
    cx = Fraction(sa * (my - by) + sm * (by - ay) + sb * (ay - my), d)
    cy = Fraction(sa * (bx - mx) + sm * (ax - bx) + sb * (mx - ax), d)
    r2 = (ax - cx) ** 2 + (ay - cy) ** 2
    radius = _rsqrt(r2)
    # direction of travel: +1 when the turn start -> mid -> end is counter-clockwise (positive cross)
    sigma = 1 if (mx - ax) * (by - my) - (my - ay) * (bx - mx) > 0 else -1

    def half(p: Pt, q: Pt) -> Pt:
        """Midpoint of the arc from p to q travelling in direction sigma."""
        vpx, vpy = p[0] - cx, p[1] - cy
        vqx, vqy = q[0] - cx, q[1] - cy
        cross = vpx * vqy - vpy * vqx
        dot = vpx * vqx + vpy * vqy
        sx, sy = vpx + vqx, vpy + vqy
        if cross == 0 and dot < 0:  # half turn: perpendicular to p, on the travel side
            sx, sy = -sigma * vpy, sigma * vpx
        elif sigma * cross < 0:  # more than half a turn: the far side
            sx, sy = -sx, -sy
        norm = _rsqrt(sx * sx + sy * sy)
        if norm == 0:
            return p
        return (round(cx + sx * Fraction(radius, norm)), round(cy + sy * Fraction(radius, norm)))

    def sweeps_more_than_half(p: Pt, q: Pt) -> bool:
        cross = (p[0] - cx) * (q[1] - cy) - (p[1] - cy) * (q[0] - cx)
        return sigma * cross < 0

    out: list[Pt] = [start]

    def rec(p: Pt, q: Pt, depth: int) -> None:
        chord2 = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
        # sagitta <= e  <=>  chord^2 <= 4 (2 R e - e^2), valid for arcs of at most half a turn
        small = (
            not sweeps_more_than_half(p, q)
            and chord2 <= 4 * (2 * radius * max_sagitta - max_sagitta * max_sagitta)
            and p != q
        )
        if small or depth >= _MAX_DEPTH:
            out.append(q)
            return
        m = half(p, q)
        if m == p or m == q:
            out.append(q)
            return
        rec(p, m, depth + 1)
        rec(m, q, depth + 1)

    rec(start, mid, 0)
    rec(mid, end, 0)
    # drop consecutive duplicates
    clean = [out[0]]
    for p in out[1:]:
        if p != clean[-1]:
            clean.append(p)
    return clean


def polyline_length(pts: list[Pt]) -> int:
    """Sum of rounded chord lengths in nm."""
    return sum(idist(p, q) for p, q in zip(pts, pts[1:], strict=False))
