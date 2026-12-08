"""Track, arc and via copper of one net as plain segments, for the mixed-signal rules that measure how much
copper of one net runs near, under or over another's."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction

from copperlint.copper import Capsule, CopperModel, Ring, polyline_covered_length, segment_polygon_intervals
from copperlint.copper.kernels import Pt, isqrt_round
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
