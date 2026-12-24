"""Track, arc and via copper of one net as plain segments, for the mixed-signal rules that measure how much
copper of one net runs near, under or over another's."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from math import isqrt

from copperlint.copper import Capsule, CopperModel, Ring, polyline_covered_length, segment_polygon_intervals
from copperlint.copper.kernels import Pt, isqrt_round, seg_seg_d2n, segment_covered_intervals
from copperlint.core.model import Polygon


@dataclass(frozen=True, slots=True)
class Seg:
    net: str
    layer: int
    a: Pt
    b: Pt
    width: int
    """Track width, or the via diameter for a via (``a == b``)."""
    via: bool = False

    def box(self) -> tuple[int, int, int, int]:
        r = self.width // 2 + 1
        return (
            min(self.a[0], self.b[0]) - r,
            min(self.a[1], self.b[1]) - r,
            max(self.a[0], self.b[0]) + r,
            max(self.a[1], self.b[1]) + r,
        )


def net_segments(model: CopperModel, net: str) -> list[Seg]:
    """Chords of the net's tracks and arcs (one segment per chord) and its vias once per spanned layer."""
    out: list[Seg] = []
    for ti in model.net_tracks(net):
        t = model.routing.tracks[ti]
        layer = model.layer_of(t.layer)
        if layer is not None:
            out.append(Seg(net, layer, t.start, t.end, t.width))
    for ai in model.net_arcs(net):
        a = model.routing.arcs[ai]
        layer = model.layer_of(a.layer)
        if layer is None:
            continue
        pts = model.arc_points(ai)
        for p, q in zip(pts, pts[1:], strict=False):
            out.append(Seg(net, layer, p, q, a.width))
    for vi in model.net_vias(net):
        v = model.routing.vias[vi]
        for layer in model.via_span(v):
            out.append(Seg(net, layer, v.at, v.at, v.size, True))
    return out


def seg_length(a: Pt, b: Pt) -> int:
    return isqrt_round((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2)


def length_inside(a: Pt, b: Pt, ring: Ring) -> tuple[int, Pt | None]:
    """Length of the segment inside the ring (nm, rounded once) and the midpoint of the first inside piece."""
    total = Fraction(0)
    first: Pt | None = None
    n = seg_length(a, b)
    for lo, hi in segment_polygon_intervals(a, b, ring):
        total += (hi - lo) * n
        if first is None:
            mid = (lo + hi) / 2
            first = (a[0] + round(mid * (b[0] - a[0])), a[1] + round(mid * (b[1] - a[1])))
    return round(total), first


def ring_of(poly: Polygon) -> Ring:
    return Ring(poly)


def coupled_length(
    victim: Sequence[Seg],
    aggressor: Sequence[Seg],
    offsets: tuple[int, ...],
    diameter: Callable[[Seg, Seg], int],
) -> tuple[int, Pt | None]:
    """Length of the victim's track centrelines that lie within the aggressor copper grown to ``diameter``
    (the diameter of a round-ended capsule around the aggressor centreline), on the victim's layer plus each
    of ``offsets`` (layer index differences; ``(0,)`` is the same layer). Returns the total (nm) and the start
    of the first victim segment that couples."""
    total = 0
    first: Pt | None = None
    for v in victim:
        if v.via:
            continue
        vb = v.box()
        shapes: list[Capsule] = []
        for g in aggressor:
            if g.layer - v.layer not in offsets:
                continue
            d = diameter(v, g)
            gb = g.box()
            r = d // 2
            if gb[2] + r < vb[0] or gb[0] - r > vb[2] or gb[3] + r < vb[1] or gb[1] - r > vb[3]:
                continue
            shapes.append(Capsule(g.a, g.b, d))
        if not shapes:
            continue
        n = polyline_covered_length([v.a, v.b], shapes)
        if n > 0:
            total += n
            first = first or v.a
    return total, first


@dataclass(frozen=True, slots=True)
class Coupling:
    """What :func:`coupled_length` measured, with where and how closely: the layers with coupled length (stack
    index order), the smallest edge-to-edge gap (floor 0) and the track widths of the closest pair, and the
    start of the longest coupled stretch: the point where the longest run of victim centreline inside the
    aggressor band begins, nm rounded half to even. The band has round ends, so the point sits up to one band
    radius before the aggressor's end projected onto the victim. Pieces on victim segments of one layer that
    meet at a shared end, both covered there, are one run."""

    total: int
    layers: tuple[int, ...]
    gap: int
    widths: tuple[int, int]
    at: Pt | None


def _round_pt(x: Decimal, y: Decimal) -> Pt:
    return (
        int(x.to_integral_value(rounding=ROUND_HALF_EVEN)),
        int(y.to_integral_value(rounding=ROUND_HALF_EVEN)),
    )


def _longest_run(pieces: Sequence[tuple[Seg, Decimal, Decimal, Decimal]]) -> Pt | None:
    """Start of the longest run of ``pieces`` (segment, interval ends ``lo`` / ``hi``, length), in victim
    order. Pieces of one layer that cover a shared segment end (``t = 1`` of one meeting ``t = 0`` or ``1`` of
    another at the same point) join one run; the longest run wins, the first one on a tie. A run starts at its
    first free piece end that is a ``lo`` (coupling begins along the segment's own direction), else at its
    first free end, else (a closed loop) at its first piece's ``lo``."""
    if not pieces:
        return None
    parent = list(range(len(pieces)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    ends: dict[tuple[int, Pt], list[tuple[int, bool]]] = {}
    for i, (v, lo, hi, _) in enumerate(pieces):
        if lo == 0:
            ends.setdefault((v.layer, v.a), []).append((i, True))
        if hi == 1:
            ends.setdefault((v.layer, v.b), []).append((i, False))
    joined: set[tuple[int, bool]] = set()
    for at in ends.values():
        if len(at) < 2:
            continue
        joined.update(at)
        for i, _ in at[1:]:
            parent[find(i)] = find(at[0][0])
    runs: dict[int, list[int]] = {}
    for i in range(len(pieces)):
        runs.setdefault(find(i), []).append(i)
    best: list[int] | None = None
    best_len = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 50
        for members in runs.values():  # in order of each run's first piece
            ln = sum((pieces[i][3] for i in members), Decimal(0))
            if best is None or ln > best_len:
                best, best_len = members, ln
        assert best is not None
        free_lo = [i for i in best if (i, True) not in joined]
        free_hi = [i for i in best if (i, False) not in joined]
        if free_lo:
            i, use_lo = free_lo[0], True
        elif free_hi:
            i, use_lo = free_hi[0], False
        else:
            i, use_lo = best[0], True
        v, lo, hi, _ = pieces[i]
        t = lo if use_lo else hi
        return _round_pt(Decimal(v.a[0]) + t * (v.b[0] - v.a[0]), Decimal(v.a[1]) + t * (v.b[1] - v.a[1]))


def coupled_detail(
    victim: Sequence[Seg],
    aggressor: Sequence[Seg],
    offsets: tuple[int, ...],
    diameter: Callable[[Seg, Seg], int],
) -> Coupling:
    """:func:`coupled_length` with the layers, the closest gap and the widths of the coupled pieces."""
    total = 0
    layers: set[int] = set()
    best: tuple[int, int, int, int] | None = None  # (gap, centre distance, victim width, aggressor width)
    pieces: list[tuple[Seg, Decimal, Decimal, Decimal]] = []
    for v in victim:
        if v.via:
            continue
        vb = v.box()
        shapes: list[Capsule] = []
        near: list[tuple[Seg, int]] = []
        for g in aggressor:
            if g.layer - v.layer not in offsets:
                continue
            d = diameter(v, g)
            gb = g.box()
            r = d // 2
            if gb[2] + r < vb[0] or gb[0] - r > vb[2] or gb[3] + r < vb[1] or gb[1] - r > vb[3]:
                continue
            shapes.append(Capsule(g.a, g.b, d))
            near.append((g, d))
        if not shapes:
            continue
        ivs = segment_covered_intervals(v.a, v.b, shapes)
        if not ivs:
            continue
        with localcontext() as ctx:  # the rounding of polyline_covered_length over [v.a, v.b]
            ctx.prec = 50
            seg_len = Decimal((v.b[0] - v.a[0]) ** 2 + (v.b[1] - v.a[1]) ** 2).sqrt()
            covered = Decimal(0)
            for lo, hi in ivs:
                covered += hi - lo
            n = int((covered * seg_len).to_integral_value(rounding=ROUND_HALF_EVEN))
            if n <= 0:
                continue
            pieces.extend((v, lo, hi, (hi - lo) * seg_len) for lo, hi in ivs)
        total += n
        layers.add(v.layer)
        within: list[tuple[int, int, int, int]] = []
        every: list[tuple[int, int, int, int]] = []
        for g, d in near:
            num, den = seg_seg_d2n(v.a, v.b, g.a, g.b)
            centre = isqrt(num // den)
            row = (max(0, centre - (v.width + g.width) // 2), centre, v.width, g.width)
            every.append(row)
            if 2 * centre <= d:
                within.append(row)
        pick = min(within or every)
        if best is None or pick < best:
            best = pick
    at = _longest_run(pieces)
    if best is None:
        return Coupling(total, tuple(sorted(layers)), 0, (0, 0), at)
    return Coupling(total, tuple(sorted(layers)), best[0], (best[2], best[3]), at)
