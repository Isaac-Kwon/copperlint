"""Path helpers of the routing rules: copper paths as straight pieces, coupled length between two parallel
routes, and the length two paths share. Pure: no input or output, no KiCad.

Every test is exact integer or ``Fraction`` arithmetic. Parameters of a piece along its axis are
``Fraction`` values in ``[0, 1]``; a length is rounded half to even once, when it leaves this module. The one
irrational quantity, the length of a direction vector, enters through ``isqrt`` at 2**-40 nm scale, far
below one nm.

The module name starts with an underscore, so the rule loader does not import it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from copperlint.copper import CopperModel, CopperPath, NetGraph, PadRef, Ring, segment_polygon_intervals
from copperlint.core.geometry import sincos_q30
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import RuleContext

Pt = tuple[int, int]

_SCALE = 1 << 40


@dataclass(frozen=True, slots=True)
class Piece:
    """One straight piece of copper on a path (a track, or one chord of a flattened arc)."""

    a: Pt
    b: Pt
    layer: int
    width: int
    length: int
    """Weight of the step in nm (rounded chord length)."""
    start: int
    """Distance along the route from its first pad to ``a``, in nm."""
    item: str


@dataclass(frozen=True, slots=True)
class Route:
    """A routed connection between two pads (possibly through a series part) as a list of pieces."""

    pieces: tuple[Piece, ...]
    length: int
    """Copper path length including via and barrel heights and traversals."""
    vias: int
    via_points: tuple[Pt, ...]


def route_of(path: CopperPath, base: int = 0) -> Route:
    """The pieces of ``path``; ``base`` is added to every offset (a chain continues after its first part)."""
    pieces: list[Piece] = []
    off = 0
    vias: list[Pt] = []
    last_via = ""
    for k, s in enumerate(path.steps):
        a, b = path.points[k], path.points[k + 1]
        if s.kind in ("track", "arc"):
            pieces.append(Piece((a.x, a.y), (b.x, b.y), a.layer, s.width, s.length, base + off, s.item))
        if s.kind == "via":
            if s.item != last_via:
                vias.append((a.x, a.y))
            last_via = s.item
        else:
            last_via = ""
        off += s.length
    return Route(tuple(pieces), path.length, path.via_count, tuple(vias))


def chain(first: Route, second: Route) -> Route:
    """``second`` continues where ``first`` ends (a series part between them adds no length)."""
    shifted = tuple(
        Piece(p.a, p.b, p.layer, p.width, p.length, p.start + first.length, p.item) for p in second.pieces
    )
    return Route(
        first.pieces + shifted,
        first.length + second.length,
        first.vias + second.vias,
        first.via_points + second.via_points,
    )


# --------------------------------------------------------------------------- parallel pieces


def sin_q30(angle_mdeg: int) -> int:
    """``sin`` of the angle times 2**30, rounded half to even."""
    return sincos_q30(angle_mdeg)[0]


def _reach(p: Piece, q: Piece, margin: int) -> bool:
    """False when the bounding boxes of the two pieces are further apart than ``margin`` plus half widths."""
    m = margin + (p.width + q.width) // 2 + 1
    return not (
        max(p.a[0], p.b[0]) + m < min(q.a[0], q.b[0])
        or max(q.a[0], q.b[0]) + m < min(p.a[0], p.b[0])
        or max(p.a[1], p.b[1]) + m < min(q.a[1], q.b[1])
        or max(q.a[1], q.b[1]) + m < min(p.a[1], p.b[1])
    )


@dataclass(frozen=True, slots=True)
class _Pair:
    lo: Fraction
    hi: Fraction
    c0: int
    c1: int
    dq2: int


def _parallel_overlap(p: Piece, q: Piece, sin: int, margin: int) -> _Pair | None:
    """If ``q`` is parallel to ``p`` within the angle (``sin`` = sin(tol) * 2**30), on the same layer, close
    enough and overlaps it along the axis of ``p``: the overlap interval of ``p`` and the offset terms.

    The signed offset of ``p(t)`` from the line of ``q`` is ``(c0 + t * c1) / |dq|``.
    """
    if p.layer != q.layer or not _reach(p, q, margin):
        return None
    dpx, dpy = p.b[0] - p.a[0], p.b[1] - p.a[1]
    dqx, dqy = q.b[0] - q.a[0], q.b[1] - q.a[1]
    dp2, dq2 = dpx * dpx + dpy * dpy, dqx * dqx + dqy * dqy
    if dp2 == 0 or dq2 == 0:
        return None
    c1 = dqx * dpy - dqy * dpx
    if (c1 * c1) << 60 > sin * sin * dp2 * dq2:
        return None
    wx, wy = q.a[0] - p.a[0], q.a[1] - p.a[1]
    zx, zy = q.b[0] - p.a[0], q.b[1] - p.a[1]
    ta = Fraction(wx * dpx + wy * dpy, dp2)
    tb = Fraction(zx * dpx + zy * dpy, dp2)
    lo = max(Fraction(0), min(ta, tb))
    hi = min(Fraction(1), max(ta, tb))
    if lo >= hi:
        return None
    c0 = dqx * (p.a[1] - q.a[1]) - dqy * (p.a[0] - q.a[0])
    return _Pair(lo, hi, c0, c1, dq2)


def _norm(d2: int) -> Fraction:
    """``sqrt(d2)`` to 2**-40 (rounded down)."""
    return Fraction(math.isqrt(d2 * _SCALE * _SCALE), _SCALE)


def coupled_interval(p: Piece, q: Piece, gap_max: int, sin: int) -> tuple[Fraction, Fraction] | None:
    """Sub-interval of ``p`` (parameters in ``[0, 1]``) that runs alongside ``q``: ``q`` is parallel within
    the angle, on the same layer, overlaps ``p`` along its axis, and the edge-to-edge gap is at most
    ``gap_max`` nm. ``None`` when there is no such stretch."""
    ov = _parallel_overlap(p, q, sin, gap_max)
    if ov is None:
        return None
    reach = (Fraction(2 * gap_max + p.width + q.width, 2)) * _norm(ov.dq2)
    lo, hi = ov.lo, ov.hi
    if ov.c1 == 0:
        return (lo, hi) if abs(ov.c0) <= reach else None
    t1, t2 = Fraction(-reach - ov.c0) / ov.c1, Fraction(reach - ov.c0) / ov.c1
    if t1 > t2:
        t1, t2 = t2, t1
    lo, hi = max(lo, t1), min(hi, t2)
    return (lo, hi) if lo < hi else None


def parallel_gaps(a: Route, b: Route, sin: int, search: int) -> list[tuple[int, int]]:
    """``(edge gap, overlap length)`` in nm for every pair of parallel same-layer pieces of the two routes
    whose gap at the middle of the overlap is at most ``search``. The gap is clamped at 0."""
    out: list[tuple[int, int]] = []
    for p in a.pieces:
        for q in b.pieces:
            ov = _parallel_overlap(p, q, sin, search)
            if ov is None:
                continue
            mid = (ov.lo + ov.hi) / 2
            offset = abs(ov.c0 + mid * ov.c1) / _norm(ov.dq2)
            gap = offset - Fraction(p.width + q.width, 2)
            if gap <= search:
                out.append((max(0, round(gap)), round((ov.hi - ov.lo) * p.length)))
    return out


def weighted_median(items: Sequence[tuple[int, int]]) -> int | None:
    """Smallest value whose cumulative weight reaches half the total; ties broken by the sort order."""
    live = sorted((v, w) for v, w in items if w > 0)
    if not live:
        return None
    total = sum(w for _, w in live)
    run = 0
    for v, w in live:
        run += w
        if 2 * run >= total:
            return v
    return live[-1][0]


@dataclass(frozen=True, slots=True)
class Uncoupled:
    length: int
    """Uncoupled copper of the route outside the escape zones, nm."""
    at: Pt | None
    """Where the longest single uncoupled stretch starts."""
    longest: int


def uncoupled(
    a: Route,
    b: Route,
    gap_max: int,
    escape: int,
    sin: int,
    escape_start: int | None = None,
    escape_end: int | None = None,
) -> Uncoupled:
    """Length of ``a`` that does not run alongside ``b`` (see ``coupled_interval``), leaving out the parts
    within ``escape`` nm (along the route) of either end; ``escape_start`` / ``escape_end`` replace it at
    one end."""
    e0 = escape if escape_start is None else escape_start
    e1 = escape if escape_end is None else escape_end
    total = Fraction(0)
    best = Fraction(0)
    at: Pt | None = None
    for p in a.pieces:
        if p.length <= 0:
            continue
        lo = max(Fraction(0), Fraction(e0 - p.start, p.length))
        hi = min(Fraction(1), Fraction(a.length - e1 - p.start, p.length))
        if lo >= hi:
            continue
        cover: list[tuple[Fraction, Fraction]] = []
        for q in b.pieces:
            iv = coupled_interval(p, q, gap_max, sin)
            if iv is not None and iv[1] > lo and iv[0] < hi:
                cover.append((max(iv[0], lo), min(iv[1], hi)))
        cover.sort()
        cursor = lo
        gaps: list[tuple[Fraction, Fraction]] = []
        for c0, c1 in cover:
            if c0 > cursor:
                gaps.append((cursor, c0))
            cursor = max(cursor, c1)
        if cursor < hi:
            gaps.append((cursor, hi))
        for g0, g1 in gaps:
            ln = (g1 - g0) * p.length
            total += ln
            if ln > best:
                best = ln
                at = (
                    p.a[0] + round(g0 * (p.b[0] - p.a[0])),
                    p.a[1] + round(g0 * (p.b[1] - p.a[1])),
                )
    return Uncoupled(round(total), at, round(best))


# --------------------------------------------------------------------------- shared length


def shared_length(
    sense: CopperPath, power: CopperPath, alias: Mapping[int, int] | None = None
) -> tuple[int, int] | None:
    """Where ``sense`` joins ``power``: walking ``sense`` from its start, the first node that lies on
    ``power``. Returns ``(distance along power from its start to that node, index of the node in power)``,
    or ``None`` when they share no node. ``alias`` maps graph nodes that count as one (the nodes of one
    through-hole pad)."""
    alias = alias or {}
    offset: dict[int, tuple[int, int]] = {}
    run = 0
    for i, n in enumerate(power.nodes):
        offset.setdefault(alias.get(n, n), (run, i))
        if i < len(power.steps):
            run += power.steps[i].length
    for n in sense.nodes:
        hit = offset.get(alias.get(n, n))
        if hit is not None:
            return hit
    return None


def inside_length(path: CopperPath, ring: Ring) -> int:
    """Length of the start of ``path`` that stays inside ``ring`` (the pad it leaves), nm."""
    total = 0
    for k, s in enumerate(path.steps):
        a, b = path.points[k], path.points[k + 1]
        ivs = segment_polygon_intervals((a.x, a.y), (b.x, b.y), ring)
        if not ivs or ivs[0][0] != 0:
            break
        if ivs[0][1] >= 1:
            total += s.length
            continue
        total += round(ivs[0][1] * s.length)
        break
    return total


# --------------------------------------------------------------------------- shared set-up


def copper_of(ctx: RuleContext, static: BoardStatic, placement: Placement, routing: Routing) -> CopperModel:
    """The run's shared copper model, or a fresh one when the caller gave none (tests, tools)."""
    model = ctx.copper
    if isinstance(model, CopperModel):
        return model
    return CopperModel(static, placement, routing)


def frac(value: float) -> Fraction:
    """A parameter as an exact fraction of its decimal text (0.5 is one half, 0.1 is one tenth)."""
    return Fraction(repr(float(value)))


def diameter(
    graph: NetGraph, pads: Sequence[PadRef], between: tuple[int, int] | None = None
) -> CopperPath | None:
    """The copper path between the two parts of a net that are furthest apart.

    The distance between two parts is the shortest copper path between any pad of one and any pad of the
    other, so a part that has several pads on the net (a connector that repeats a pin on both sides) counts
    once and the path ends on its nearest pad. Ties go to the lowest pair of footprint rows. ``between``
    limits the choice to two given footprint rows. ``None`` when no two parts share copper."""
    by_fp: dict[int, list[PadRef]] = {}
    for r in sorted(pads):
        by_fp.setdefault(r.fp, []).append(r)
    rows = sorted(by_fp)
    best: CopperPath | None = None
    for i, a in enumerate(rows):
        for b in rows[i + 1 :]:
            if between is not None and {a, b} != set(between):
                continue
            path = graph.shortest_path(by_fp[a], by_fp[b])
            if path is not None and (best is None or path.length > best.length):
                best = path
    return best
