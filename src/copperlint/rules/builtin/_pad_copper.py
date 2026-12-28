"""Pad copper as a convex core grown by a disc, for an exact and cheap overlap depth between two pads.

Rect, rounded rect, circle and oval pads are a rectangle, segment or point (the core) grown by the corner
radius: the shapes KiCad draws, without the arc tessellation a polygon needs. Chamfered rect and trapezoid
pads are their convex ring (``pad_polygon_on_board``) with radius 0. Custom pads have no core here (the caller
falls back to polygons). Coordinates are doubled nm (so a half-nm centre or radius stays exact), around the
footprint origin; rotation and rounding follow ``pad_polygon_on_board``.

The depth of two such shapes is ``r_a + r_b - d``, with ``d`` the signed distance of the cores: their
distance when apart, minus the shortest translation that separates them when they meet (separating axes:
the edge normals of both cores, and a segment's own direction). Every quantity is an integer or an exact
ratio; the one square root is rounded half to even.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from copperlint.copper.kernels import pt_seg_d2n
from copperlint.core.geometry import Q30, pad_abs_angle, pad_polygon_on_board, point_to_board, sincos_q30
from copperlint.core.model import Pad
from copperlint.core.units import div_round

Pt = tuple[int, int]


@dataclass(frozen=True, slots=True)
class Rounded:
    """A convex core (1 point, 2 points or a ring) grown by ``r2``; doubled nm."""

    core: tuple[Pt, ...]
    r2: int
    axes: tuple[Pt, ...]
    """Separating-axis candidates of the core (not normalised, none of length 0)."""


def _axes(core: Sequence[Pt]) -> tuple[Pt, ...]:
    n = len(core)
    if n == 1:
        return ()
    out: list[Pt] = []
    edges = [(core[0], core[1])] if n == 2 else [(core[k], core[(k + 1) % n]) for k in range(n)]
    for (ax, ay), (bx, by) in edges:
        ex, ey = bx - ax, by - ay
        if ex or ey:
            out.append((-ey, ex))
            if n == 2:
                out.append((ex, ey))
    return tuple(out)


def rounded_pad(pad: Pad, rot: int, side: int) -> Rounded | None:
    """The pad's copper as a grown core around the footprint origin, or None for a custom pad."""
    shape = pad.shape.value
    w, h = pad.size
    if shape == "circle":
        w = h = min(w, h)
        ratio = 500_000
    elif shape == "oval":
        ratio = 500_000
    elif shape == "roundrect":
        ratio = pad.roundrect_ratio_ppm
    elif shape == "rect":
        ratio = 0
    elif shape in ("chamfered_rect", "trapezoid"):
        ring = tuple(
            (2 * int(x), 2 * int(y)) for x, y in pad_polygon_on_board(pad, 0, 0, rot, side).pts.tolist()
        )
        return Rounded(ring, 0, _axes(ring))
    else:
        return None
    r2 = div_round(2 * ratio * min(w, h), 1_000_000)  # doubled radius, as pad_polygon_on_board
    hx, hy = w - r2, h - r2  # doubled half sizes of the core
    corners: list[Pt] = []
    for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        c = (su * hx, sv * hy)
        if c not in corners:
            corners.append(c)
    cx, cy = point_to_board(pad.at, 0, 0, rot, side)
    s, c = sincos_q30(pad_abs_angle(pad.angle, rot, side))
    core = tuple(
        (2 * cx + div_round(u * c + v * s, Q30), 2 * cy + div_round(-u * s + v * c, Q30)) for u, v in corners
    )
    return Rounded(core, r2, _axes(core))


def _dist2(a: Sequence[Pt], b: Sequence[Pt]) -> tuple[int, int]:
    """Squared distance ``(num, den)`` of two disjoint convex cores: the nearest vertex-edge pair."""
    best: tuple[int, int] | None = None
    for p_set, q_set in ((a, b), (b, a)):
        m = len(q_set)
        if m == 1:
            segs = [(q_set[0], q_set[0])]
        elif m == 2:
            segs = [(q_set[0], q_set[1])]
        else:
            segs = [(q_set[k], q_set[(k + 1) % m]) for k in range(m)]
        for p in p_set:
            for s, e in segs:
                n, d = pt_seg_d2n(p, s, e)
                if best is None or n * best[1] < best[0] * d:
                    best = (n, d)
    assert best is not None
    return best


def _round_sqrt(n: int, d: int) -> int:
    """``sqrt(n / d)`` rounded half to even (``n >= 0``, ``d > 0``)."""
    k = math.isqrt(n // d)
    lhs, rhs = 4 * n, (2 * k + 1) ** 2 * d
    if lhs > rhs or (lhs == rhs and k & 1):
        k += 1
    return k


def depth2(a: Rounded, b: Rounded, dx2: int, dy2: int) -> int:
    """Overlap depth of ``a`` and ``b`` shifted by ``(dx2, dy2)``, doubled nm: the shortest translation that
    separates them (positive), or minus their gap."""
    ca = a.core
    cb = [(x + dx2, y + dy2) for x, y in b.core]
    best: tuple[int, int] | None = None
    apart = False
    for nx, ny in (*a.axes, *b.axes):
        pa = [x * nx + y * ny for x, y in ca]
        pb = [x * nx + y * ny for x, y in cb]
        ov = min(max(pa) - min(pb), max(pb) - min(pa))  # the shorter push apart along n
        if ov < 0:
            apart = True
            break
        nn = nx * nx + ny * ny
        if best is None or ov * ov * best[1] < best[0] * nn:
            best = (ov * ov, nn)
    if best is None and not apart:
        apart = ca[0] != cb[0]  # two points
        best = (0, 1)
    if apart:
        n, d = _dist2(ca, cb)
        return a.r2 + b.r2 - _round_sqrt(n, d)
    assert best is not None
    return a.r2 + b.r2 + _round_sqrt(*best)


def segment_shape(a: Pt, b: Pt) -> Rounded:
    """The segment ``ab`` (doubled nm) as a shape without width, to measure a pad's gap to a line."""
    return Rounded((a, b), 0, _axes((a, b)))
