"""Integer geometry kernel: transforms, polygon overlap / penetration / gap, outline distance, pad shapes.

Everything reported is an exact integer in nm / nm2 / mdeg. Rational intermediates are integer numerator /
denominator pairs compared by cross-multiplication (distance, penetration, outline) or ``Fraction`` (the
overlap area clipping), and are rounded once, half to even, at the end. No ``sin`` / ``cos`` / ``atan2`` /
``hypot`` from libm is used: rotations go through ``sincos_q30`` (Decimal series, 30 fractional bits) and
roots through ``math.isqrt``.

Polygons are simple rings in either winding. Non-convex rings are split into triangles by ear clipping;
self-intersecting rings are not supported (``ValueError`` when no ear can be found).
Fractured zone fills (bridged rings) are not handled by the overlap / penetration functions.

Rotation round trip. ``rotate`` rounds half to even to whole nm after a Q30 fixed-point product, so
``rotate(rotate(p, a), -a)`` is not always ``p``. Every coordinate returns within 1 nm only while
``|u|, |v| <= 2**28`` nm (about 268 mm): the two roundings, the rotated first error and the Q30 table error
(about ``|p| * 2**-30`` per pass) then stay below 1.5 nm. Beyond that the drift can reach 2 nm and more
(``ROUND_TRIP_LIMIT_NM``, shown by the tests). Board-local coordinates of real boards are far inside it;
code that rotates there and back at larger extents must not rely on the round trip.

Penetration. ``penetration(a, b)`` is the length of the shortest translation of ``a`` that makes the two
interiors disjoint. For a convex pair it is exact: the minimum over the edge normals of both polygons of
``min(b1 - a0, a1 - b0)`` (projection intervals ``[a0, a1]`` and ``[b0, b1]``), so a polygon inside another
reports the way out, not its own width. For non-convex polygons the value is the maximum of that depth over
pairs of convex pieces (a lower bound of the true translation distance). The pieces come from a canonical
decomposition (see ``_canonical_pieces``) that does not depend on the start vertex, the winding, a rotation
by a multiple of 90 degrees, a mirror or a translation, so the value is invariant under those moves.

Pad shapes. ``pad_polygon_on_board`` turns circle, oval, roundrect and chamfered pads into rings with
``arc_segments`` (maximum chord error 1 um by default, the same rule the file reader uses for arcs).
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from decimal import Decimal, localcontext
from fractions import Fraction
from functools import cmp_to_key, lru_cache
from typing import TypeAlias

import numpy as np
from numpy.typing import NDArray

from copperlint import _native
from copperlint.core.model import BoardStatic, Outline, Pad, Placement, Point, Polygon, Side
from copperlint.core.units import (
    FULL_TURN_MDEG,
    QUARTER_TURN_MDEG,
    MilliDeg,
    Nm,
    Nm2,
    check_coords,
    check_kernel_extent,
    div_round,
)

Q30: int = 1 << 30
"""Fixed-point scale of ``sincos_q30``."""

ROUND_TRIP_LIMIT_NM: int = 1 << 28
"""``rotate(rotate(p, a), -a)`` is within 1 nm of ``p`` per coordinate while ``|u|, |v|`` stay within this."""

ARC_MAX_CHORD_ERROR_NM: int = 1_000
"""Default maximum distance between an arc and its polyline (1 um)."""

ARC_MAX_SEGMENTS: int = 1_024
"""Default cap on the segments of one full turn."""

_Num: TypeAlias = int | Fraction
_Pt: TypeAlias = tuple[int, int]
_FPt: TypeAlias = tuple[_Num, _Num]

# --------------------------------------------------------------------------- angles

_PI = Decimal(
    "3.14159265358979323846264338327950288419716939937510582097494459230781640628620899862803482534211706"
)
_PREC = 50


def _series(t_mdeg: int) -> tuple[Decimal, Decimal]:
    """(sin, cos) of ``t_mdeg`` millidegrees, 0 <= t <= 45000, by Taylor series at 50 digits."""
    with localcontext() as ctx:
        ctx.prec = _PREC
        x = _PI * t_mdeg / Decimal(180_000)
        x2 = x * x
        eps = Decimal(10) ** -(_PREC - 2)
        s = term = x
        n = 1
        while abs(term) > eps:
            term = -term * x2 / ((n + 1) * (n + 2))
            s += term
            n += 2
        c = term = Decimal(1)
        n = 0
        while abs(term) > eps:
            term = -term * x2 / ((n + 1) * (n + 2))
            c += term
            n += 2
        return s, c


def _round_q30(d: Decimal) -> int:
    with localcontext() as ctx:
        ctx.prec = _PREC
        return int((d * Q30).to_integral_value(rounding="ROUND_HALF_EVEN"))


@lru_cache(maxsize=8192)
def _sincos_q30(a: int) -> tuple[int, int]:
    a %= FULL_TURN_MDEG
    quadrant, r = divmod(a, QUARTER_TURN_MDEG)
    if r == 0:
        s, c = 0, Q30
    elif r <= 45_000:
        ds, dc = _series(r)
        s, c = _round_q30(ds), _round_q30(dc)
    else:
        ds, dc = _series(QUARTER_TURN_MDEG - r)
        s, c = _round_q30(dc), _round_q30(ds)
    for _ in range(quadrant):  # rotate by 90 degrees exactly: (s, c) -> (c, -s)
        s, c = c, -s
    return s, c


def sincos_q30(a: MilliDeg) -> tuple[int, int]:
    """``(round_half_even(sin a * 2**30), round_half_even(cos a * 2**30))`` for ``a`` in millidegrees.

    Exact at multiples of 90 000. Symmetric by construction: the series is evaluated on [0, 45 deg] only.
    """
    if isinstance(a, bool) or not isinstance(a, (int, np.integer)):
        raise TypeError("angle must be an int")
    return _sincos_q30(int(a))


def rotate(p: Point, a: MilliDeg) -> Point:
    """``R(a) . p`` with ``R(a)(u, v) = (u cos a + v sin a, -u sin a + v cos a)``, rounded half to even.

    Exact at multiples of 90 degrees. The round trip ``rotate(rotate(p, a), -a)`` is within 1 nm of ``p``
    per coordinate only for ``|u|, |v| <= ROUND_TRIP_LIMIT_NM`` (see the module docstring)."""
    s, c = sincos_q30(a)
    u, v = p
    mod = _native.NATIVE
    if mod is not None and type(u) is int and type(v) is int:
        try:
            got = mod.rotate(u, v, s, c)
        except _native.BAD_ARGUMENT:
            got = None
        if got is not None:
            return got
    return (div_round(u * c + v * s, Q30), div_round(-u * s + v * c, Q30))


# --------------------------------------------------------------------------- arc tessellation

DEC_PI = Decimal("3.14159265358979323846264338327950288419716939937510")
"""pi to 50 digits (the constant the file reader's arc points are defined with)."""
DEC_TWO_PI = 2 * DEC_PI
"""``2 * DEC_PI`` rounded to the default 28-digit context, exactly as the reader has always had it; kept so
that arc points stay byte-identical (the error, about 1e-28 rad, is far below one nm of arc)."""


def dec_sincos(a: Decimal) -> tuple[Decimal, Decimal]:
    """``(sin a, cos a)`` for ``a`` in radians, series at 50 digits (Taylor series after range reduction to
    ``[-pi, pi]`` by ``DEC_TWO_PI``, so absolute accuracy is about 1e-27 for arguments of a few turns). For
    arc tessellation, where the result is rounded to nm by the caller; use
    ``sincos_q30`` for rotations."""
    with localcontext() as ctx:
        ctx.prec = _PREC
        x = a % DEC_TWO_PI
        if x > DEC_PI:
            x -= DEC_TWO_PI
        eps = Decimal(10) ** -(_PREC - 2)
        term = x
        s = x
        k = 1
        x2 = x * x
        while abs(term) > eps:
            term = -term * x2 / ((2 * k) * (2 * k + 1))
            s += term
            k += 1
        term = Decimal(1)
        c = Decimal(1)
        k = 1
        while abs(term) > eps:
            term = -term * x2 / ((2 * k - 1) * (2 * k))
            c += term
            k += 1
        return s, c


def arc_segments(
    radius: Nm,
    max_err: Nm = ARC_MAX_CHORD_ERROR_NM,
    *,
    min_segments: int = 8,
    multiple: int = 1,
    cap: int | None = ARC_MAX_SEGMENTS,
) -> int:
    """Segments of one full turn so that the chord error ``r (1 - cos(pi / n))`` stays near ``max_err``.

    ``n = ceil(pi * sqrt(r / (2 * max_err)))`` evaluated in integers (``isqrt`` and 355 / 113), at least
    ``min_segments``, rounded up to a multiple of ``multiple`` (4 keeps quarter turns on vertices), at most
    ``cap`` (``None`` = no cap; the cap wins over ``multiple``). The file reader uses ``max_err = 5000``
    and ``cap = None`` for courtyard arcs; pad shapes use the defaults.
    """
    if radius < 0 or max_err <= 0 or multiple < 1:
        raise ValueError("radius >= 0, max_err > 0 and multiple >= 1 required")
    q = math.isqrt(radius * 1_000_000 // (2 * max_err))
    n = max(min_segments, -(-(355 * q) // 113_000))
    n = -(-n // multiple) * multiple
    if cap is not None:
        n = min(n, cap)
    return n


def _div_round_q30(num: NDArray[np.int64]) -> NDArray[np.int64]:
    q = num >> 30
    r = num & (Q30 - 1)
    up = (r > (Q30 >> 1)) | ((r == (Q30 >> 1)) & ((q & 1) == 1))
    return q + up.astype(np.int64)


def to_board(pts: NDArray[np.int64], x: Nm, y: Nm, rot: MilliDeg, side: int) -> NDArray[np.int64]:
    """Footprint frame to board-local frame: mirror (bottom), rotate, translate. Returns ``(n, 2)`` int64.

    Inputs obey the coordinate bound (|v| < 2**31), so every int64 intermediate stays below 2**62.
    """
    mod = _native.NATIVE
    if mod is not None and isinstance(pts, np.ndarray) and pts.dtype == np.int64 and pts.ndim == 2:
        if pts.shape[1] == 2 and pts.flags.c_contiguous:
            s, c = sincos_q30(rot)
            try:
                raw = mod.to_board(pts, int(x), int(y), s, c, int(side) == int(Side.BOTTOM))
            except _native.BAD_ARGUMENT:
                raw = None
            if raw is not None:
                return np.frombuffer(raw, dtype=np.int64).reshape(-1, 2)  # pyright: ignore[reportUnknownMemberType]
    p = check_coords(pts)
    if p.ndim != 2 or p.shape[1] != 2:
        raise ValueError("pts must have shape (n, 2)")
    s, c = sincos_q30(rot)
    u = p[:, 0]
    v = -p[:, 1] if int(side) == int(Side.BOTTOM) else p[:, 1]
    nu = _div_round_q30(u * c + v * s)
    nv = _div_round_q30(-u * s + v * c)
    return np.stack([nu + int(x), nv + int(y)], axis=1)


def pad_abs_angle(pad_angle: MilliDeg, rot: MilliDeg, side: int) -> MilliDeg:
    """Absolute pad angle: ``rot + a`` on top, ``rot - a`` on the bottom, normalised."""
    if int(side) == int(Side.BOTTOM):
        return (rot - pad_angle) % FULL_TURN_MDEG
    return (rot + pad_angle) % FULL_TURN_MDEG


def point_to_board(p: Point, x: Nm, y: Nm, rot: MilliDeg, side: int) -> Point:
    """Scalar form of ``to_board`` (identical rounding)."""
    u, v = p
    if int(side) == int(Side.BOTTOM):
        v = -v
    ru, rv = rotate((u, v), rot)
    return (ru + int(x), rv + int(y))


def pad_center_on_board(pad: Pad, x: Nm, y: Nm, rot: MilliDeg, side: int) -> Point:
    return point_to_board(pad.at, x, y, rot, side)


def pad_box_on_board(pad: Pad, x: Nm, y: Nm, rot: MilliDeg, side: int) -> Polygon:
    """Bounding rectangle of a pad (its ``size`` rotated by the absolute pad angle) on the board.

    This is the rectangle for every shape; for circles, ovals and rounded pads it is conservative
    (it overstates the copper). Corner offsets are rounded half to even once.
    """
    cx, cy = point_to_board(pad.at, x, y, rot, side)
    s, c = sincos_q30(pad_abs_angle(pad.angle, rot, side))
    w, h = pad.size
    mod = _native.NATIVE
    if mod is not None and type(w) is int and type(h) is int and type(cx) is int and type(cy) is int:
        try:
            corners = mod.pad_box(w, h, cx, cy, s, c)
        except _native.BAD_ARGUMENT:
            corners = None
        if corners is not None:
            return Polygon(np.array(corners, dtype=np.int64).reshape(4, 2))
    out: list[tuple[int, int]] = []
    for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        u, v = su * w, sv * h  # doubled half-sizes
        out.append(
            (cx + div_round(u * c + v * s, 2 * Q30), cy + div_round(-u * s + v * c, 2 * Q30)),
        )
    return Polygon(np.array(out, dtype=np.int64))


def _rounded_ring2(hw: int, hh: int, r2: int, quarter: int) -> list[_Pt]:
    """Doubled-unit CCW ring of a ``hw`` x ``hh`` rectangle (``hw``, ``hh`` are the full sizes, i.e. the
    doubled half sizes) with each corner replaced by a quarter circle of radius ``r2`` split into
    ``quarter`` segments (``quarter = 1`` is a chamfer). Consecutive duplicates (a radius equal to a half
    side) are dropped. Axes: x right, y up, angles counter-clockwise."""
    out: list[_Pt] = []
    for sx, sy, a0 in ((1, 1, 0), (-1, 1, 90_000), (-1, -1, 180_000), (1, -1, 270_000)):
        cx, cy = sx * (hw - r2), sy * (hh - r2)
        for j in range(quarter + 1):
            sn, cs = sincos_q30(a0 + div_round(90_000 * j, quarter))
            out.append((cx + div_round(r2 * cs, Q30), cy + div_round(r2 * sn, Q30)))
    ring: list[_Pt] = []
    for p in out:
        if not ring or ring[-1] != p:
            ring.append(p)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    return ring


def pad_polygon_on_board(pad: Pad, x: Nm, y: Nm, rot: MilliDeg, side: int) -> Polygon:
    """The pad's copper outline on the board as a polygon (CCW).

    Circle, oval, roundrect and chamfered_rect pads get their true outline (all four corners rounded /
    chamfered; the model keeps one ratio), arcs with ``arc_segments`` for a chord error of at most about
    1 um, vertices on the ideal outline. Rect pads give the exact rectangle. Trapezoid and custom pads fall
    back to ``pad_box_on_board``. Vertices are computed in doubled units, rotated by the absolute pad angle
    with ``sincos_q30`` and rounded half to even once, like ``pad_box_on_board`` (identical for rects).
    """
    w, h = pad.size
    shape = pad.shape.value
    if shape == "circle":
        w = h = min(w, h)
        ratio = 500_000
    elif shape == "oval":
        ratio = 500_000
    elif shape in ("roundrect", "chamfered_rect"):
        ratio = pad.roundrect_ratio_ppm
    elif shape == "rect":
        ratio = 0
    else:
        return pad_box_on_board(pad, x, y, rot, side)
    r2 = div_round(2 * ratio * min(w, h), 1_000_000)  # radius / chamfer in doubled units
    if r2 == 0:
        return pad_box_on_board(pad, x, y, rot, side)
    quarter = 1 if shape == "chamfered_rect" else arc_segments((r2 + 1) // 2, multiple=4) // 4
    ring2 = _rounded_ring2(w, h, r2, quarter)
    cx, cy = point_to_board(pad.at, x, y, rot, side)
    s, c = sincos_q30(pad_abs_angle(pad.angle, rot, side))
    pts = [
        (cx + div_round(u * c + v * s, 2 * Q30), cy + div_round(-u * s + v * c, 2 * Q30)) for u, v in ring2
    ]
    return Polygon(np.array(pts, dtype=np.int64))


def pad_copper_on_board(pad: Pad, x: Nm, y: Nm, rot: MilliDeg, side: int) -> tuple[Polygon, ...]:
    """The pad's copper on the board as polygons whose union is the copper.

    A custom pad is its anchor (the ``size`` rectangle, ``pad_box_on_board``) plus each polygon primitive,
    which lies in the pad frame and turns with the pad; primitives of other kinds are not read, so such a pad
    is its anchor only. Every other shape is the single ring of ``pad_polygon_on_board``.
    """
    if pad.shape.value != "custom" or not pad.primitives:
        return (pad_polygon_on_board(pad, x, y, rot, side),)
    out = [pad_box_on_board(pad, x, y, rot, side)]
    for prim in pad.primitives:
        in_fp = to_board(np.asarray(prim.pts, dtype=np.int64), pad.at[0], pad.at[1], pad.angle, 0)
        out.append(Polygon(to_board(np.ascontiguousarray(in_fp), x, y, rot, side)))
    return tuple(out)


def courtyards_on_board(
    static: BoardStatic, placement: Placement, i: int
) -> tuple[tuple[Polygon, ...], tuple[Polygon, ...]]:
    """``(top, bottom)`` courtyards of footprint row ``i`` on the board. The mount-side courtyard lies on
    the part's own side, the opposite one on the other side."""
    fp = static.footprints[i]
    x, y = int(placement.x[i]), int(placement.y[i])
    rot, side = int(placement.rot[i]), int(placement.side[i])

    def conv(polys: tuple[Polygon, ...]) -> tuple[Polygon, ...]:
        return tuple(Polygon(to_board(p.pts, x, y, rot, side)) for p in polys)

    mount, opposite = conv(fp.courtyard_mount), conv(fp.courtyard_opposite)
    return (opposite, mount) if side == int(Side.BOTTOM) else (mount, opposite)


# --------------------------------------------------------------------------- primitives


def _ring(poly: Polygon) -> list[_Pt]:
    return [(int(a), int(b)) for a, b in poly.pts.tolist()]


def point_locator(poly: Polygon) -> Callable[[Point], int]:
    """``point_in`` for many points against one polygon: the ring is converted once. Same results."""
    ring = _ring(poly)
    return lambda p: _point_in_ring(p, ring)


def _orient(a: _FPt, b: _FPt, c: _FPt) -> _Num:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _area2_ring(r: Sequence[_Pt]) -> int:
    t = 0
    px, py = r[-1]
    for x, y in r:
        t += px * y - x * py
        px, py = x, y
    return t


def area2(poly: Polygon) -> int:
    """Doubled signed area in nm2, exact. Sign follows the winding (positive when ``orient`` > 0)."""
    return _area2_ring(_ring(poly))


def segments_cross(a0: Point, a1: Point, b0: Point, b1: Point) -> bool:
    """Proper crossing: the segments meet in one point interior to both. Touching and overlap are False."""
    o1, o2 = _orient(a0, a1, b0), _orient(a0, a1, b1)
    o3, o4 = _orient(b0, b1, a0), _orient(b0, b1, a1)
    return ((o1 > 0 and o2 < 0) or (o1 < 0 and o2 > 0)) and ((o3 > 0 and o4 < 0) or (o3 < 0 and o4 > 0))


def _point_in_ring(p: _Pt, r: Sequence[_Pt]) -> int:
    inside = False
    ax, ay = r[-1]
    for bx, by in r:
        o = _orient((ax, ay), (bx, by), p)
        if o == 0 and min(ax, bx) <= p[0] <= max(ax, bx) and min(ay, by) <= p[1] <= max(ay, by):
            return 0
        if (ay > p[1]) != (by > p[1]) and (o > 0) == (by > ay):
            inside = not inside
        ax, ay = bx, by
    return 1 if inside else -1


def _point_in_ring_h(px: int, py: int, pw: int, r: Sequence[_Pt]) -> int:
    """``_point_in_ring`` for the rational point ``(px / pw, py / pw)`` (``pw > 0``), in integers only."""
    inside = False
    ax, ay = r[-1]
    for bx, by in r:
        o = (bx - ax) * (py - ay * pw) - (by - ay) * (px - ax * pw)  # sign of the orientation (pw > 0)
        if (
            o == 0
            and min(ax, bx) * pw <= px <= max(ax, bx) * pw
            and min(ay, by) * pw <= py <= max(ay, by) * pw
        ):
            return 0
        if (ay * pw > py) != (by * pw > py) and (o > 0) == (by > ay):
            inside = not inside
        ax, ay = bx, by
    return 1 if inside else -1


def point_in(p: Point, poly: Polygon) -> int:
    """-1 outside, 0 on the boundary, 1 inside (exact)."""
    return _point_in_ring(p, _ring(poly))


def _round_sqrt(x: Fraction) -> int:
    """``sqrt(x)`` rounded half to even, exact (x >= 0)."""
    return _round_sqrt_nd(x.numerator, x.denominator)


def _round_sqrt_nd(n: int, d: int) -> int:
    """``sqrt(n / d)`` rounded half to even, exact (``n >= 0``, ``d > 0``; the pair need not be reduced)."""
    if n < 0:
        raise ValueError("negative radicand")
    k = math.isqrt(n // d)
    lhs, rhs = 4 * n, (2 * k + 1) ** 2 * d
    if lhs > rhs or (lhs == rhs and k & 1):
        k += 1
    return k


def dist(p: Point, q: Point) -> Nm:
    """Euclidean distance rounded half to even, exact."""
    dx, dy = p[0] - q[0], p[1] - q[1]
    return _round_sqrt_nd(dx * dx + dy * dy, 1)


def through_board(p: Point, side_p: int, q: Point, side_q: int, thickness: Nm) -> Nm:
    """Planar distance on the same side, else ``sqrt(d2 + t2)`` (path through the board)."""
    dx, dy = p[0] - q[0], p[1] - q[1]
    d2 = dx * dx + dy * dy
    if int(side_p) != int(side_q):
        d2 += thickness * thickness
    return _round_sqrt_nd(d2, 1)


def _pt_seg_d2(p: _FPt, a: _FPt, b: _FPt) -> tuple[_Num, _Num]:
    """Squared distance point to segment as an exact ``(num, den)`` with den > 0."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    dd = dx * dx + dy * dy
    wx, wy = p[0] - a[0], p[1] - a[1]
    t = wx * dx + wy * dy
    if dd == 0 or t <= 0:
        return wx * wx + wy * wy, 1
    if t >= dd:
        ex, ey = p[0] - b[0], p[1] - b[1]
        return ex * ex + ey * ey, 1
    cr = wx * dy - wy * dx
    return cr * cr, dd


def _pt_seg_d2_h(px: int, py: int, pw: int, a: _Pt, b: _Pt) -> tuple[int, int]:
    """``_pt_seg_d2`` for the point ``(px / pw, py / pw)``: an exact ``(num, den)`` pair, ``den > 0``."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    dd = dx * dx + dy * dy
    wx, wy = px - a[0] * pw, py - a[1] * pw  # the offsets to ``a``, times pw
    t = wx * dx + wy * dy
    if dd == 0 or t <= 0:
        return wx * wx + wy * wy, pw * pw
    if t >= dd * pw:
        ex, ey = px - b[0] * pw, py - b[1] * pw
        return ex * ex + ey * ey, pw * pw
    cr = wx * dy - wy * dx
    return cr * cr, dd * pw * pw


def _min_d2_to_ring_h(px: int, py: int, pw: int, r: Sequence[_Pt]) -> tuple[int, int]:
    best: tuple[int, int] | None = None
    ax, ay = r[-1]
    for bx, by in r:
        cand = _pt_seg_d2_h(px, py, pw, (ax, ay), (bx, by))
        if best is None or cand[0] * best[1] < best[0] * cand[1]:
            best = cand
        ax, ay = bx, by
    assert best is not None
    return best


def _less(a: tuple[_Num, _Num], b: tuple[_Num, _Num]) -> bool:
    return a[0] * b[1] < b[0] * a[1]


def _min_d2_to_ring(p: _FPt, r: Sequence[_Pt]) -> tuple[_Num, _Num]:
    best: tuple[_Num, _Num] | None = None
    ax, ay = r[-1]
    for bx, by in r:
        cand = _pt_seg_d2(p, (ax, ay), (bx, by))
        if best is None or _less(cand, best):
            best = cand
        ax, ay = bx, by
    assert best is not None
    return best


def _frac(t: tuple[_Num, _Num]) -> Fraction:
    return Fraction(t[0]) / Fraction(t[1])


def _bbox(r: Sequence[_Pt]) -> tuple[int, int, int, int]:
    xs = [p[0] for p in r]
    ys = [p[1] for p in r]
    return min(xs), min(ys), max(xs), max(ys)


# --------------------------------------------------------------------------- convex pieces


def _ccw(r: list[_Pt]) -> list[_Pt]:
    return r[::-1] if _area2_ring(r) < 0 else r


def _strip_collinear(r: list[_Pt]) -> list[_Pt]:
    """Drop duplicate and collinear vertices (CCW ring in, CCW ring out)."""
    out = list(r)
    changed = True
    while changed and len(out) >= 3:
        changed = False
        for i in range(len(out)):
            a, b, c = out[i - 1], out[i], out[(i + 1) % len(out)]
            if b == a or _orient(a, b, c) == 0:
                del out[i]
                changed = True
                break
    return out


def _is_convex(r: Sequence[_Pt]) -> bool:
    n = len(r)
    for i in range(n):
        if _orient(r[i], r[(i + 1) % n], r[(i + 2) % n]) < 0:
            return False
    return True


def _triangulate(r: list[_Pt]) -> list[list[_Pt]]:
    """Ear clipping of a simple CCW ring without collinear vertices; returns CCW triangles."""
    idx = list(range(len(r)))
    tris: list[list[_Pt]] = []
    guard = 0
    while len(idx) > 3:
        n = len(idx)
        best: tuple[_Num, int] | None = None  # (twice the area, position): smallest ear first
        for k in range(n):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % n]
            a, b, c = r[i0], r[i1], r[i2]
            o = _orient(a, b, c)
            if o <= 0 or (best is not None and (o, k) >= best):
                continue
            ear = True
            for j in idx:
                if j in (i0, i1, i2):
                    continue
                q = r[j]
                if q in (a, b, c):
                    continue
                if _orient(a, b, q) >= 0 and _orient(b, c, q) >= 0 and _orient(c, a, q) >= 0:
                    ear = False
                    break
            if ear:
                best = (o, k)
        if best is not None:
            k = best[1]
            tris.append([r[idx[k - 1]], r[idx[k]], r[idx[(k + 1) % n]]])
            del idx[k]
        else:
            # no ear: drop a degenerate (collinear) vertex if any, else the ring is not simple
            for k in range(n):
                if _orient(r[idx[k - 1]], r[idx[k]], r[idx[(k + 1) % n]]) == 0:
                    del idx[k]
                    break
            else:
                raise ValueError("polygon is not simple; cannot triangulate")
        guard += 1
        if guard > 4 * len(r) + 8:
            raise ValueError("polygon is not simple; cannot triangulate")
    if len(idx) == 3 and _orient(r[idx[0]], r[idx[1]], r[idx[2]]) > 0:
        tris.append([r[idx[0]], r[idx[1]], r[idx[2]]])
    return tris


def _pieces(poly: Polygon) -> list[list[_Pt]]:
    """Convex CCW pieces covering the polygon (empty when its area is 0)."""
    return _pieces_of(tuple(_ring(poly)))


@lru_cache(maxsize=1 << 15)
def _pieces_of(ring: tuple[_Pt, ...]) -> list[list[_Pt]]:
    """``_pieces`` for a ring, cached on its points (a search asks again and again for the unmoved
    neighbours). The result is shared: callers must not change it."""
    r = list(ring)
    if _area2_ring(r) == 0:
        return []
    r = _strip_collinear(_ccw(r))
    if len(r) < 3:
        return []
    if _is_convex(r):
        return [r]
    return _triangulate(r)


def _rect_bounds(r: Sequence[_Pt]) -> tuple[int, int, int, int] | None:
    if len(r) != 4:
        return None
    x0, y0, x1, y1 = _bbox(r)
    if x0 == x1 or y0 == y1:
        return None
    corners = {(x0, y0), (x1, y0), (x1, y1), (x0, y1)}
    return (x0, y0, x1, y1) if set(r) == corners else None


# --------------------------------------------------------------------------- overlap area


_HPt: TypeAlias = tuple[int, int, int]
"""Projective point ``(x, y, d)`` with ``d > 0``: the rational point ``(x / d, y / d)``, all integers."""


def _cut(p: _HPt, q: _HPt, lp: int, lq: int) -> _HPt:
    """Where segment ``p q`` meets the clip line, given the signed line values ``lp``, ``lq`` (integers,
    already scaled by the point denominators; they have opposite signs or one is zero)."""
    x = lp * q[0] - lq * p[0]
    y = lp * q[1] - lq * p[1]
    d = lp * q[2] - lq * p[2]
    if d < 0:
        x, y, d = -x, -y, -d
    g = math.gcd(math.gcd(x, y), d)
    return (x // g, y // g, d // g) if g > 1 else (x, y, d)


def _clip(subject: list[_HPt], clip: Sequence[_Pt]) -> list[_HPt]:
    """Sutherland-Hodgman of ``subject`` against the convex CCW ring ``clip``, exact, integers only."""
    out = subject
    n = len(clip)
    for i in range(n):
        c0x, c0y = clip[i]
        c1x, c1y = clip[(i + 1) % n]
        ex, ey = c1x - c0x, c1y - c0y
        if not out:
            break
        inp, out = out, []
        px, py, pd = inp[-1]
        prev = inp[-1]
        prev_o = ex * (py - c0y * pd) - ey * (px - c0x * pd)  # sign of the orientation (pd > 0)
        for cur in inp:
            cx, cy, cd = cur
            cur_o = ex * (cy - c0y * cd) - ey * (cx - c0x * cd)
            if cur_o >= 0:
                if prev_o < 0:
                    out.append(_cut(prev, cur, prev_o, cur_o))
                out.append(cur)
            elif prev_o > 0:
                out.append(_cut(prev, cur, prev_o, cur_o))
            prev, prev_o = cur, cur_o
    return out


def _area2_h(r: Sequence[_HPt]) -> Fraction:
    """Doubled signed area of a projective ring."""
    num, den = 0, 1
    px, py, pd = r[-1]
    for x, y, d in r:
        t, td = px * y - x * py, pd * d
        num, den = num * td + t * den, den * td
        px, py, pd = x, y, d
    return Fraction(num, den)


def _convex_overlap2(a: list[_Pt], b: list[_Pt]) -> Fraction:
    ba, bb = _bbox(a), _bbox(b)
    if ba[0] >= bb[2] or bb[0] >= ba[2] or ba[1] >= bb[3] or bb[1] >= ba[3]:
        return Fraction(0)
    res = _clip([(x, y, 1) for x, y in a], b)
    if len(res) < 3:
        return Fraction(0)
    return abs(_area2_h(res))


def overlap_area_py(a: Polygon, b: Polygon) -> Nm2:
    """Exact intersection area in nm2 (one final rounding, half to even). Contact gives 0.

    A positive area below half a square nanometre reports 1, so the result is positive exactly when the
    interiors meet, like ``penetration``."""
    ra, rb = _ring(a), _ring(b)
    ba, bb = _bbox(ra), _bbox(rb)
    if ba[0] >= bb[2] or bb[0] >= ba[2] or ba[1] >= bb[3] or bb[1] >= ba[3]:
        return 0
    qa, qb = _rect_bounds(ra), _rect_bounds(rb)
    if qa is not None and qb is not None:
        w = min(qa[2], qb[2]) - max(qa[0], qb[0])
        h = min(qa[3], qb[3]) - max(qa[1], qb[1])
        return w * h if w > 0 and h > 0 else 0
    total = Fraction(0)
    pb = _pieces(b)
    for pa in _pieces(a):
        for q in pb:
            total += _convex_overlap2(pa, q)
    if total == 0:
        return 0
    half = total / 2
    return max(1, div_round(half.numerator, half.denominator))


# --------------------------------------------------------------------------- penetration


def _pen2_pair(a: list[_Pt], b: list[_Pt]) -> tuple[int, int] | None:
    """Squared translation depth of two convex CCW pieces, or None when their interiors do not meet.

    Along an edge normal ``n`` the projections are ``[a0, a1]`` and ``[b0, b1]``; clearing ``b`` takes a
    shift of ``min(b1 - a0, a1 - b0)`` (along ``n``, in units of ``|n|``), which is the whole way out also
    when one piece contains the other.
    """
    best: tuple[int, int] | None = None
    for ring in (a, b):
        n = len(ring)
        for i in range(n):
            p, q = ring[i], ring[(i + 1) % n]
            nx, ny = q[1] - p[1], p[0] - q[0]
            n2 = nx * nx + ny * ny
            if n2 == 0:
                continue
            da = [nx * x + ny * y for x, y in a]
            db = [nx * x + ny * y for x, y in b]
            o = min(max(db) - min(da), max(da) - min(db))
            if o <= 0:
                return None
            if best is None or o * o * best[1] < best[0] * n2:
                best = (o * o, n2)
    return best


def _signature(t: Sequence[_Pt], s: int) -> list[tuple[int, int, int]]:
    """Per-vertex invariants of a traversal: squared length of the outgoing edge, dot and signed cross of
    the incoming and outgoing edges (``s`` = +1 / -1 is the traversal's winding, so convex corners have a
    positive cross in both directions). All three survive rotations, mirrors and translations."""
    n = len(t)
    out: list[tuple[int, int, int]] = []
    for i in range(n):
        px, py = t[i - 1]
        x, y = t[i]
        nx, ny = t[(i + 1) % n]
        ix, iy, ox, oy = x - px, y - py, nx - x, ny - y
        out.append((ox * ox + oy * oy, ix * ox + iy * oy, s * (ix * oy - iy * ox)))
    return out


def _canonical_traversals(r: list[_Pt]) -> list[tuple[list[_Pt], int]]:
    """Orderings ``(ring, winding)`` of a CCW ring with no collinear vertices that minimise the invariant
    signature sequence over both directions and all start vertices. Normally one; a ring with a symmetry
    has several (all equivalent up to that symmetry)."""
    n = len(r)
    cands: list[tuple[list[_Pt], int, list[tuple[int, int, int]]]] = []
    for t, s in ((r, 1), (r[::-1], -1)):
        sig = _signature(t, s)
        first = min(sig)
        for i in range(n):
            if sig[i] == first:
                cands.append((t[i:] + t[:i], s, sig[i:] + sig[:i]))
    best = min(c[2] for c in cands)
    return [(c[0], c[1]) for c in cands if c[2] == best]


def _ear_clip_ordered(r: list[_Pt], s: int) -> list[list[_Pt]]:
    """Ear clipping of a simple ring ``r`` of winding ``s`` without collinear vertices, smallest ear first,
    ties by position in ``r``. Returns CCW triangles. Depends only on the order of ``r``."""
    idx = list(range(len(r)))
    tris: list[list[_Pt]] = []
    guard = 0
    while len(idx) > 3:
        n = len(idx)
        best: tuple[_Num, int] | None = None
        for k in range(n):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % n]
            a, b, c = r[i0], r[i1], r[i2]
            o = s * _orient(a, b, c)
            if o <= 0 or (best is not None and (o, k) >= best):
                continue
            ear = True
            for j in idx:
                if j in (i0, i1, i2):
                    continue
                q = r[j]
                if q in (a, b, c):
                    continue
                if s * _orient(a, b, q) >= 0 and s * _orient(b, c, q) >= 0 and s * _orient(c, a, q) >= 0:
                    ear = False
                    break
            if ear:
                best = (o, k)
        if best is not None:
            k = best[1]
            tris.append([r[idx[k - 1]], r[idx[k]], r[idx[(k + 1) % n]]])
            del idx[k]
        else:
            for k in range(n):
                if _orient(r[idx[k - 1]], r[idx[k]], r[idx[(k + 1) % n]]) == 0:
                    del idx[k]
                    break
            else:
                raise ValueError("polygon is not simple; cannot triangulate")
        guard += 1
        if guard > 4 * len(r) + 8:
            raise ValueError("polygon is not simple; cannot triangulate")
    if len(idx) == 3 and s * _orient(r[idx[0]], r[idx[1]], r[idx[2]]) > 0:
        tris.append([r[idx[0]], r[idx[1]], r[idx[2]]])
    return [t if _orient(*t) > 0 else t[::-1] for t in tris]


def _canonical_pieces(poly: Polygon) -> list[list[_Pt]]:
    return _canonical_pieces_of(tuple(_ring(poly)))


@lru_cache(maxsize=1 << 15)
def _canonical_pieces_of(ring: tuple[_Pt, ...]) -> list[list[_Pt]]:
    """Convex CCW pieces covering the polygon, the same set under any start vertex, winding, mirror,
    rotation by a multiple of 90 degrees and translation (empty when the area is 0).

    Convex rings are their own single piece. A non-convex ring is put into the order that minimises its
    congruence-invariant signature (edge length, turn dot / cross per vertex, over both directions and
    every start) and ear clipped there, smallest ear first. If the ring has a symmetry several orders tie;
    the pieces of all of them are united (each piece lies inside the polygon, so the depth stays a lower
    bound and the set stays invariant).
    """
    r = list(ring)
    if _area2_ring(r) == 0:
        return []
    r = _strip_collinear(_ccw(r))
    if len(r) < 3:
        return []
    if _is_convex(r):
        return [r]
    seen: set[frozenset[_Pt]] = set()
    out: list[list[_Pt]] = []
    for t, s in _canonical_traversals(r):
        for tri in _ear_clip_ordered(t, s):
            key = frozenset(tri)
            if key not in seen:
                seen.add(key)
                out.append(tri)
    return out


def penetration_py(a: Polygon, b: Polygon) -> Nm:
    """Minimum translation distance that separates the overlapping polygons, 0 when ``overlap_area`` is 0.

    A positive depth below half a nanometre reports 1, so the result is positive exactly when
    ``overlap_area`` is.

    Convex pairs use the separating-axis test over edge normals and are exact (a polygon wholly inside the
    other reports the way out, not its own width). For non-convex polygons the depth is the maximum, over
    overlapping convex pieces of the canonical decomposition, of the pair depth. Rigid-motion invariant for
    translations, mirrors and rotations by multiples of 90 degrees.
    """
    ra, rb = _ring(a), _ring(b)
    ba, bb = _bbox(ra), _bbox(rb)
    if ba[0] >= bb[2] or bb[0] >= ba[2] or ba[1] >= bb[3] or bb[1] >= ba[3]:
        return 0
    qa, qb = _rect_bounds(ra), _rect_bounds(rb)
    if qa is not None and qb is not None:
        px = min(qb[2] - qa[0], qa[2] - qb[0])
        py = min(qb[3] - qa[1], qa[3] - qb[1])
        return min(px, py)
    worst: tuple[int, int] | None = None
    pb = _canonical_pieces(b)
    for pa in _canonical_pieces(a):
        for q in pb:
            d = _pen2_pair(pa, q)
            if d is not None and (worst is None or d[0] * worst[1] > worst[0] * d[1]):
                worst = d
    return 0 if worst is None else max(1, _round_sqrt_nd(*worst))


# --------------------------------------------------------------------------- gap


def _rings_cross(ra: Sequence[_Pt], rb: Sequence[_Pt]) -> bool:
    ax, ay = ra[-1]
    for cx, cy in ra:
        xlo, xhi = (ax, cx) if ax < cx else (cx, ax)
        ylo, yhi = (ay, cy) if ay < cy else (cy, ay)
        bx, by = rb[-1]
        for dx, dy in rb:
            # edges whose boxes are apart cannot cross; most pairs end here without the orientations
            if not (
                (bx < xlo and dx < xlo)
                or (bx > xhi and dx > xhi)
                or (by < ylo and dy < ylo)
                or (by > yhi and dy > yhi)
            ) and segments_cross((ax, ay), (cx, cy), (bx, by), (dx, dy)):
                return True
            bx, by = dx, dy
        ax, ay = cx, cy
    return False


def _ring_gap2(ra: Sequence[_Pt], rb: Sequence[_Pt]) -> tuple[_Num, _Num]:
    """Smallest squared distance from a vertex of one ring to an edge of the other, as ``(num, den)``."""
    bn: _Num | None = None
    bd: _Num = 1
    for src, dst in ((ra, rb), (rb, ra)):
        edges: list[tuple[int, int, int, int, _Pt, _Pt]] = []
        u = dst[-1]
        for v in dst:
            xlo, xhi = (u[0], v[0]) if u[0] < v[0] else (v[0], u[0])
            ylo, yhi = (u[1], v[1]) if u[1] < v[1] else (v[1], u[1])
            edges.append((xlo, xhi, ylo, yhi, u, v))
            u = v
        for p in src:
            px, py = p
            for xlo, xhi, ylo, yhi, a, b in edges:
                if bn is not None:
                    # the edge's box is a lower bound: skip an edge that cannot be nearer than the best
                    ex = xlo - px if px < xlo else px - xhi if px > xhi else 0
                    ey = ylo - py if py < ylo else py - yhi if py > yhi else 0
                    if (ex * ex + ey * ey) * bd >= bn:
                        continue
                n, d = _pt_seg_d2(p, a, b)
                if bn is None or n * bd < bn * d:
                    bn, bd = n, d
            if bn == 0:
                return bn, bd
    assert bn is not None
    return bn, bd


def gap_py(a: Polygon, b: Polygon) -> Nm:
    """Minimum distance between the two regions, 0 when they touch, overlap or one contains the other."""
    ra, rb = _ring(a), _ring(b)
    best = _ring_gap2(ra, rb)
    if best[0] == 0:
        return 0
    ba, bb = _bbox(ra), _bbox(rb)
    if not (ba[0] > bb[2] or bb[0] > ba[2] or ba[1] > bb[3] or bb[1] > ba[3]):
        if _rings_cross(ra, rb) or _point_in_ring(ra[0], rb) > 0 or _point_in_ring(rb[0], ra) > 0:
            return 0
    return _round_sqrt(_frac(best))


def boundary_distance(a: Polygon, b: Polygon) -> Nm:
    """Distance between the outlines (boundary rings) of two polygons, 0 when the outlines cross or touch.

    Unlike ``gap`` a polygon wholly inside the other is not at distance 0: the result is how far its
    outline is from the other's, so it measures how deep a part lies inside a region.
    """
    ra, rb = _ring(a), _ring(b)
    best = _ring_gap2(ra, rb)
    if best[0] == 0 or _rings_cross(ra, rb):
        return 0
    return _round_sqrt(_frac(best))


# --------------------------------------------------------------------------- outline


def _boundary_d2(px: int, py: int, pw: int, rings: Sequence[Sequence[_Pt]]) -> tuple[int, int]:
    """Squared distance of the rational point ``(px / pw, py / pw)`` to the rings, as ``(num, den)``."""
    best: tuple[int, int] | None = None
    for r in rings:
        cand = _min_d2_to_ring_h(px, py, pw, r)
        if best is None or cand[0] * best[1] < best[0] * cand[1]:
            best = cand
    assert best is not None
    return best


def _in_region(px: int, py: int, pw: int, outer: Sequence[_Pt], holes: Sequence[Sequence[_Pt]]) -> bool:
    """Inside the outline region: in (or on) the outer ring and not in the interior of a hole."""
    if _point_in_ring_h(px, py, pw, outer) < 0:
        return False
    return all(_point_in_ring_h(px, py, pw, h) <= 0 for h in holes)


def _cmp_t(a: tuple[int, int], b: tuple[int, int]) -> int:
    return a[0] * b[1] - b[0] * a[1]


class _PreparedOutline:
    """An outline's rings, bounding boxes and edge-box arrays, built once for ``outside_distance``."""

    __slots__ = (
        "outline",
        "outer",
        "holes",
        "rings",
        "boxes",
        "segs",
        "sxlo",
        "sxhi",
        "sylo",
        "syhi",
        "ebox",
        "use_np",
    )

    def __init__(self, outline: Outline) -> None:
        self.outline = outline  # keeps the object alive, so its id() stays unique while cached
        self.outer = _ring(outline.outer)
        self.holes = [_ring(h) for h in outline.holes]
        self.rings = [self.outer, *self.holes]
        self.boxes = [_bbox(r) for r in self.rings]
        # per ring, edges as (xlo, xhi, ylo, yhi, a, b), the box first for cheap lower bounds
        self.ebox: list[list[tuple[int, int, int, int, _Pt, _Pt]]] = []
        segs: list[tuple[_Pt, _Pt]] = []
        for r in self.rings:
            es: list[tuple[int, int, int, int, _Pt, _Pt]] = []
            u = r[-1]
            for v in r:
                es.append((min(u[0], v[0]), max(u[0], v[0]), min(u[1], v[1]), max(u[1], v[1]), u, v))
                segs.append((u, v))
                u = v
            self.ebox.append(es)
        self.segs = segs
        # numpy only pays for long outlines and is exact only inside the I-8 coordinate bound
        self.use_np = len(segs) >= _NP_MIN_EDGES and all(
            abs(c) < _NP_COORD for r in self.rings for pt in r for c in pt
        )
        self.sxlo = np.array([min(a[0], b[0]) for a, b in segs], dtype=np.int64)
        self.sxhi = np.array([max(a[0], b[0]) for a, b in segs], dtype=np.int64)
        self.sylo = np.array([min(a[1], b[1]) for a, b in segs], dtype=np.int64)
        self.syhi = np.array([max(a[1], b[1]) for a, b in segs], dtype=np.int64)

    def touching(self, x0: int, y0: int, x1: int, y1: int) -> list[tuple[_Pt, _Pt]]:
        """Outline edges whose box meets the box ``[x0, x1] x [y0, y1]`` (closed), in ring order."""
        if not self.use_np or max(abs(x0), abs(y0), abs(x1), abs(y1)) >= _NP_COORD:
            return [
                (a, b)
                for a, b in self.segs
                if min(a[0], b[0]) <= x1
                and max(a[0], b[0]) >= x0
                and min(a[1], b[1]) <= y1
                and max(a[1], b[1]) >= y0
            ]
        m = (self.sxlo <= x1) & (self.sxhi >= x0) & (self.sylo <= y1) & (self.syhi >= y0)
        segs = self.segs
        return [segs[i] for i in np.flatnonzero(m).tolist()]

    def in_region(self, px: int, py: int, pw: int) -> bool:
        """``_in_region`` with a box test per ring first: outside a ring's box means outside it."""
        b = self.boxes[0]
        if px < b[0] * pw or px > b[2] * pw or py < b[1] * pw or py > b[3] * pw:
            return False
        if _point_in_ring_h(px, py, pw, self.outer) < 0:
            return False
        for h, hb in zip(self.holes, self.boxes[1:], strict=True):
            if (
                hb[0] * pw <= px <= hb[2] * pw
                and hb[1] * pw <= py <= hb[3] * pw
                and _point_in_ring_h(px, py, pw, h) > 0
            ):
                return False
        return True

    def boundary_d2(self, px: int, py: int, pw: int) -> tuple[int, int]:
        """Squared distance of ``(px / pw, py / pw)`` to the rings as ``(num, den)``; edges whose box is
        already no nearer than the best so far are skipped (the box is a lower bound)."""
        bn = -1
        bd = 1
        if pw == 1 and self.use_np and abs(px) < _NP_COORD and abs(py) < _NP_COORD:
            # nearest-box-first over all edges: stop once the box bound (float, with margin) exceeds the best
            ex = np.maximum(np.maximum(self.sxlo - px, px - self.sxhi), 0).astype(np.float64)
            ey = np.maximum(np.maximum(self.sylo - py, py - self.syhi), 0).astype(np.float64)
            lb = ex * ex + ey * ey
            segs = self.segs
            for i in np.argsort(lb, kind="stable").tolist():
                if bn >= 0 and lb[i] * (1 - 1e-9) > bn / bd:
                    break
                a, b = segs[i]
                n, d = _pt_seg_d2_h(px, py, 1, a, b)
                if bn < 0 or n * bd < bn * d:
                    bn, bd = n, d
            return bn, bd
        p2 = pw * pw
        for es in self.ebox:
            for xlo, xhi, ylo, yhi, a, b in es:
                if bn >= 0:
                    ex = xlo * pw - px if px < xlo * pw else px - xhi * pw if px > xhi * pw else 0
                    ey = ylo * pw - py if py < ylo * pw else py - yhi * pw if py > yhi * pw else 0
                    if (ex * ex + ey * ey) * bd >= bn * p2:
                        continue
                n, d = _pt_seg_d2_h(px, py, pw, a, b)
                if bn < 0 or n * bd < bn * d:
                    bn, bd = n, d
        return bn, bd


_NP_MIN_EDGES = 32
_NP_COORD = 1 << 40
_PREPARED: dict[int, _PreparedOutline] = {}
_PREPARED_MAX = 64
_PREPARED_LOCK = threading.Lock()
_REGION_OUTLINES: dict[int, tuple[Polygon, Outline]] = {}


def outline_of(poly: Polygon) -> Outline:
    """The ``Outline(poly)`` of a region, one object per polygon object, so its prepared index is reused."""
    with _PREPARED_LOCK:
        hit = _REGION_OUTLINES.pop(id(poly), None)
        if hit is None or hit[0] is not poly:
            hit = (poly, Outline(poly))
            while len(_REGION_OUTLINES) >= _PREPARED_MAX:
                _REGION_OUTLINES.pop(next(iter(_REGION_OUTLINES)))
        _REGION_OUTLINES[id(poly)] = hit
        return hit[1]


def _prepared(outline: Outline) -> _PreparedOutline:
    key = id(outline)
    with _PREPARED_LOCK:
        prep = _PREPARED.pop(key, None)
        if prep is None or prep.outline is not outline:
            prep = _PreparedOutline(outline)
            while len(_PREPARED) >= _PREPARED_MAX:
                _PREPARED.pop(next(iter(_PREPARED)))
        _PREPARED[key] = prep  # a hit moves to the end: least recently used goes first
        return prep


def outside_distance(poly: Polygon, outline: Outline) -> Nm:
    """Largest distance by which the polygon lies outside the outline region (0 when inside).

    The region is the outer ring minus the interiors of the holes; boundaries count as inside. The value is
    the maximum, over polygon vertices outside the region, of the distance to the outline rings. When no
    vertex is outside but an edge leaves the region (or a hole lies wholly inside the polygon), a
    witness point (edge sub-interval midpoint / hole vertex mean) is measured instead, so the result is
    positive exactly when part of the polygon is outside, and a lower bound of the true maximum there.

    Rational witness points are kept as ``(x, y, w)`` integer triples (the point is ``(x / w, y / w)``) and
    distances as ``(num, den)`` pairs compared by cross-multiplication: no ``Fraction`` on this path.
    """
    pre = _prepared(outline)
    r = _ring(poly)
    holes = pre.holes
    worst = (0, 1)
    flagged = False
    first_in = pre.in_region(r[0][0], r[0][1], 1)
    if first_in:
        # no outline edge near the polygon's box: the box lies in one face, so the polygon is inside
        xs = [v[0] for v in r]
        ys = [v[1] for v in r]
        if not pre.touching(min(xs), min(ys), max(xs), max(ys)):
            return 0
    for k, (vx, vy) in enumerate(r):
        if not (first_in if k == 0 else pre.in_region(vx, vy, 1)):
            cand = pre.boundary_d2(vx, vy, 1)
            if cand[0] * worst[1] > worst[0] * cand[1]:
                worst = cand
            flagged = True
    if flagged:
        return _round_sqrt_nd(*worst)
    n = len(r)
    for i in range(n):
        p, q = r[i], r[(i + 1) % n]
        ts = {(0, 1), (1, 1)}
        for (bx, by), (cx, cy) in pre.touching(
            min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1])
        ):
            ts.update(_edge_hits(p, q, (bx, by), (cx, cy)))
        order = sorted(ts, key=cmp_to_key(_cmp_t))
        for (n0, d0), (n1, d1) in zip(order, order[1:], strict=False):
            w = 2 * d0 * d1  # the midpoint parameter is (n0 d1 + n1 d0) / w
            tn = n0 * d1 + n1 * d0
            mx, my = p[0] * w + tn * (q[0] - p[0]), p[1] * w + tn * (q[1] - p[1])
            if not pre.in_region(mx, my, w):
                cand = pre.boundary_d2(mx, my, w)
                if cand[0] * worst[1] > worst[0] * cand[1]:
                    worst = cand
                flagged = True
    if flagged:
        return max(1, _round_sqrt_nd(*worst))
    for h in holes:  # a hole wholly inside the polygon
        if _point_in_ring(h[0], r) >= 0 and all(_point_in_ring(v, r) >= 0 for v in h):
            cw = len(h)
            cx, cy = sum(v[0] for v in h), sum(v[1] for v in h)
            if _point_in_ring_h(cx, cy, cw, h) > 0:
                cand = _boundary_d2(cx, cy, cw, [h])
                if cand[0] * worst[1] > worst[0] * cand[1]:
                    worst = cand
                flagged = True
    return max(1, _round_sqrt_nd(*worst)) if flagged else 0


def _edge_hits(p: _Pt, q: _Pt, b0: _Pt, b1: _Pt) -> list[tuple[int, int]]:
    """Parameters t in (0, 1) where segment p->q meets segment b0-b1 (proper crossing only), as reduced
    ``(num, den)`` pairs with ``den > 0``."""
    if (  # a proper crossing needs overlapping boxes: skip the four orientation tests otherwise
        max(p[0], q[0]) < min(b0[0], b1[0])
        or min(p[0], q[0]) > max(b0[0], b1[0])
        or max(p[1], q[1]) < min(b0[1], b1[1])
        or min(p[1], q[1]) > max(b0[1], b1[1])
        or not segments_cross(p, q, b0, b1)
    ):
        return []
    dx, dy = q[0] - p[0], q[1] - p[1]
    ex, ey = b1[0] - b0[0], b1[1] - b0[1]
    den = dx * ey - dy * ex
    num = (b0[0] - p[0]) * ey - (b0[1] - p[1]) * ex
    if den < 0:
        num, den = -num, -den
    g = math.gcd(num, den)
    return [(num // g, den // g)]


# --------------------------------------------------------------------------- broad phase and batches


def polygon_boxes(polys: Sequence[Polygon]) -> NDArray[np.int64]:
    """``(n, 4)`` int64 boxes ``(xmin, ymin, xmax, ymax)``."""
    if not polys:
        return np.empty((0, 4), dtype=np.int64)
    # one reduction over all points: a min and max call per polygon costs more than the work
    pts = np.concatenate([p.pts for p in polys])
    starts = np.cumsum([0, *(len(p) for p in polys[:-1])])
    lo = np.minimum.reduceat(pts, starts, axis=0)
    hi = np.maximum.reduceat(pts, starts, axis=0)
    return np.concatenate((lo, hi), axis=1).astype(np.int64, copy=False)


def aabb_pairs_py(boxes: NDArray[np.int64], margin: Nm = 0) -> NDArray[np.int64]:
    """Index pairs ``(i, j)``, ``i < j``, whose boxes lie within ``margin`` of each other (touching counts),
    sorted lexicographically. ``boxes`` is ``(n, 4)`` ``(xmin, ymin, xmax, ymax)``."""
    b = check_coords(boxes)
    if b.ndim != 2 or b.shape[1] != 4:
        raise ValueError("boxes must have shape (n, 4)")
    if margin < 0:
        raise ValueError("margin must be >= 0")
    n = b.shape[0]
    if n < 2:
        return np.empty((0, 2), dtype=np.int64)
    x0, y0, x1, y1 = b[:, 0], b[:, 1], b[:, 2] + margin, b[:, 3] + margin
    ov = (x0[:, None] <= x1[None, :]) & (x0[None, :] <= x1[:, None])
    ov &= (y0[:, None] <= y1[None, :]) & (y0[None, :] <= y1[:, None])
    ov = np.triu(ov, 1)
    return np.argwhere(ov).astype(np.int64, copy=False)


def _flat(poly: Polygon) -> NDArray[np.int64]:
    pts = poly.pts
    return (
        pts if pts.dtype == np.int64 and pts.flags.c_contiguous else np.ascontiguousarray(pts, dtype=np.int64)
    )


def overlap_area(a: Polygon, b: Polygon) -> Nm2:
    """Exact intersection area in nm2 (one final rounding, half to even). Contact gives 0.

    Runs in the optional native module when it is built and the rings are in its range (convex pieces,
    coordinates below 2**30); otherwise in ``overlap_area_py``. Both give the same integer."""
    mod = _native.NATIVE
    if mod is not None:
        try:
            r = mod.overlap_area(_flat(a), _flat(b))
        except _native.BAD_ARGUMENT:
            r = None
        if r is not None:
            return r
    return overlap_area_py(a, b)


def penetration(a: Polygon, b: Polygon) -> Nm:
    """Minimum translation distance that separates the overlapping polygons (see ``penetration_py``)."""
    mod = _native.NATIVE
    if mod is not None:
        try:
            r = mod.penetration(_flat(a), _flat(b))
        except _native.BAD_ARGUMENT:
            r = None
        if r is not None:
            return r
    return penetration_py(a, b)


def gap(a: Polygon, b: Polygon) -> Nm:
    """Minimum distance between the two regions (see ``gap_py``)."""
    mod = _native.NATIVE
    if mod is not None:
        try:
            r = mod.gap(_flat(a), _flat(b))
        except _native.BAD_ARGUMENT:
            r = None
        if r is not None:
            return r
    return gap_py(a, b)


def aabb_pairs(boxes: NDArray[np.int64], margin: Nm = 0) -> NDArray[np.int64]:
    """Index pairs ``(i, j)``, ``i < j``, whose boxes lie within ``margin`` of each other (touching counts),
    sorted lexicographically (see ``aabb_pairs_py``)."""
    mod = _native.NATIVE
    if mod is not None:
        b = check_coords(boxes)
        if b.ndim != 2 or b.shape[1] != 4:
            raise ValueError("boxes must have shape (n, 4)")
        if margin < 0:
            raise ValueError("margin must be >= 0")
        if b.shape[0] < 2:
            return np.empty((0, 2), dtype=np.int64)
        try:
            raw = mod.aabb_pairs(np.ascontiguousarray(b), margin, False)
        except _native.BAD_ARGUMENT:
            return aabb_pairs_py(boxes, margin)
        return np.frombuffer(raw, dtype=np.int64).reshape(-1, 2)
    return aabb_pairs_py(boxes, margin)


def box_gap_sq(boxes: NDArray[np.int64], pairs: NDArray[np.int64]) -> NDArray[np.int64]:
    """Squared distance between the boxes of each pair (a lower bound of the polygon gap squared), int64.

    Needs coordinates inside the kernel extent (checked) so the squares and their sum cannot overflow.
    """
    b = check_kernel_extent(boxes)
    if pairs.size == 0:
        return np.empty(0, dtype=np.int64)
    p, q = b[pairs[:, 0]], b[pairs[:, 1]]
    dx = np.maximum(0, np.maximum(p[:, 0] - q[:, 2], q[:, 0] - p[:, 2]))
    dy = np.maximum(0, np.maximum(p[:, 1] - q[:, 3], q[:, 1] - p[:, 3]))
    return dx * dx + dy * dy


def gap_pairs(polys: Sequence[Polygon], limit: Nm) -> list[tuple[int, int, Nm]]:
    """Exact ``gap`` for every pair of polygons that may be closer than or equal to ``limit``.

    Broad phase by boxes, then box distance, then the exact gap. Returns ``(i, j, gap)`` for the pairs with
    ``gap <= limit``, sorted by ``(i, j)``.
    """
    boxes = polygon_boxes(polys)
    pairs = aabb_pairs(boxes, limit)
    if pairs.shape[0] == 0:
        return []
    keep = box_gap_sq(boxes, pairs) <= limit * limit
    out: list[tuple[int, int, Nm]] = []
    for i, j in pairs[keep].tolist():
        g = gap(polys[i], polys[j])
        if g <= limit:
            out.append((i, j, g))
    return out


__all__ = [
    "point_locator",
    "ARC_MAX_CHORD_ERROR_NM",
    "ARC_MAX_SEGMENTS",
    "DEC_PI",
    "DEC_TWO_PI",
    "Q30",
    "ROUND_TRIP_LIMIT_NM",
    "aabb_pairs",
    "aabb_pairs_py",
    "arc_segments",
    "area2",
    "boundary_distance",
    "box_gap_sq",
    "courtyards_on_board",
    "dec_sincos",
    "dist",
    "gap",
    "gap_py",
    "gap_pairs",
    "outline_of",
    "outside_distance",
    "overlap_area",
    "overlap_area_py",
    "pad_abs_angle",
    "pad_box_on_board",
    "pad_center_on_board",
    "pad_polygon_on_board",
    "penetration",
    "penetration_py",
    "point_in",
    "point_to_board",
    "polygon_boxes",
    "rotate",
    "segments_cross",
    "sincos_q30",
    "through_board",
    "to_board",
]
