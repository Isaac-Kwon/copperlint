"""Copper of one net on one layer and the clearance between shapes, for the guard and high-impedance rules.

Pure integer geometry on the shapes of ``CopperModel.copper_shapes`` plus pad rings. Clearances are edge to
edge in nm, rounded once; touching or overlapping shapes are 0. The module name starts with an underscore,
so the rule loader does not import it.
"""

from __future__ import annotations

from fractions import Fraction

from copperlint.copper import Capsule, CopperModel, PadRef, Ring, segment_segment_dist2
from copperlint.copper.kernels import capsule_polygon_overlap, isqrt_round, point_segment_dist2, rings_touch

Shape = Capsule | Ring
Pt = tuple[int, int]


def net_shapes(
    model: CopperModel, net: str, layer: int, bbox: tuple[int, int, int, int] | None = None
) -> list[Shape]:
    """Tracks, arcs, vias, zone islands and pads of ``net`` on ``layer`` (pads with copper there)."""
    out: list[Shape] = list(model.copper_shapes(net, layer, bbox))
    for ref in model.net_pads(net):
        pc = model.pad(ref)
        if layer in pc.layers and (bbox is None or pc.ring.box_hits(*bbox)):
            out.append(pc.ring)
    return out


def has_track_copper(model: CopperModel, net: str, layer: int) -> bool:
    return any(model.layer_of(model.routing.tracks[i].layer) == layer for i in model.net_tracks(net)) or any(
        model.layer_of(model.routing.arcs[i].layer) == layer for i in model.net_arcs(net)
    )


def bbox_of(shapes: list[Shape]) -> tuple[int, int, int, int] | None:
    if not shapes:
        return None
    xs0: list[int] = []
    ys0: list[int] = []
    xs1: list[int] = []
    ys1: list[int] = []
    for s in shapes:
        if isinstance(s, Ring):
            x0, y0, x1, y1 = s.bbox
        else:
            r = s.width // 2
            x0, y0 = min(s.a[0], s.b[0]) - r, min(s.a[1], s.b[1]) - r
            x1, y1 = max(s.a[0], s.b[0]) + r, max(s.a[1], s.b[1]) + r
        xs0.append(x0)
        ys0.append(y0)
        xs1.append(x1)
        ys1.append(y1)
    return min(xs0), min(ys0), max(xs1), max(ys1)


def inflated(shapes: list[Shape], d: int, near: tuple[int, int, int, int] | None = None) -> list[Shape]:
    """``shapes`` grown by ``d`` on every side: a track or via gets ``2 d`` wider; a pour piece stays as it
    is and gains its edges (only those meeting ``near``) as tracks ``2 d`` wide, so the strip ``d`` outside
    it counts too."""
    out: list[Shape] = []
    for s in shapes:
        if isinstance(s, Capsule):
            out.append(Capsule(s.a, s.b, s.width + 2 * d))
            continue
        out.append(s)
        if d <= 0:
            continue
        for x0, y0, x1, y1 in s.edge_list():
            if near is not None and (
                max(x0, x1) < near[0]
                or min(x0, x1) > near[2]
                or max(y0, y1) < near[1]
                or min(y0, y1) > near[3]
            ):
                continue
            out.append(Capsule((x0, y0), (x1, y1), 2 * d))
    return out


def grow(box: tuple[int, int, int, int], d: int) -> tuple[int, int, int, int]:
    return box[0] - d, box[1] - d, box[2] + d, box[3] + d


def _root(d2: Fraction) -> int:
    return isqrt_round(round(d2))


def _ring_to_point(ring: Ring, p: Pt) -> Fraction | None:
    if ring.contains(p) >= 0:
        return Fraction(0)
    best: Fraction | None = None
    for x0, y0, x1, y1 in ring.edge_list():
        d = point_segment_dist2(p, (x0, y0), (x1, y1))
        if best is None or d < best:
            best = d
    return best


def gap(a: Shape, b: Shape) -> int:
    """Edge to edge distance between two copper shapes, nm (0 when they touch or overlap)."""
    if isinstance(a, Capsule) and isinstance(b, Capsule):
        d = _root(segment_segment_dist2(a.a, a.b, b.a, b.b))
        return max(0, d - (a.width + b.width) // 2)
    if isinstance(a, Ring) and isinstance(b, Ring):
        if rings_touch(a, b) or rings_touch(b, a):
            return 0
        best: Fraction | None = None
        for p in a.pts:
            d = _ring_to_point(b, p)
            if d is not None and (best is None or d < best):
                best = d
        for p in b.pts:
            d = _ring_to_point(a, p)
            if d is not None and (best is None or d < best):
                best = d
        return 0 if best is None else _root(best)
    cap, ring = (a, b) if isinstance(a, Capsule) else (b, a)
    assert isinstance(cap, Capsule) and isinstance(ring, Ring)
    if capsule_polygon_overlap(cap.a, cap.b, cap.width, ring):
        return 0
    best = None
    for x0, y0, x1, y1 in ring.edge_list():
        d = segment_segment_dist2(cap.a, cap.b, (x0, y0), (x1, y1))
        if best is None or d < best:
            best = d
    return 0 if best is None else max(0, _root(best) - cap.width // 2)


def _min_d2(best: Fraction | None, d: Fraction) -> Fraction:
    return d if best is None or d < best else best


def gap_below(a: Shape, b: Shape, reach: int) -> int | None:
    """``gap(a, b)`` when it is below ``reach``, else ``None``.

    The same value as ``gap``, but each ring is asked only for the edges near the other shape, so a large
    pour next to a pad or a track costs a few edges, not all of them."""
    if isinstance(a, Capsule) and isinstance(b, Capsule):
        g = gap(a, b)
        return g if g < reach else None
    if isinstance(a, Ring) and isinstance(b, Ring):
        small, big = (a, b) if a.n <= b.n else (b, a)
        if rings_touch(
            small, big
        ):  # complete: a shared point is a vertex of one inside the other or a crossing
            return 0 if reach > 0 else None
        r = reach + 1  # the rounded root of a distance at least this far is not below reach
        best: Fraction | None = None
        for p in small.pts:
            for x0, y0, x1, y1 in big.edges_in_box(p[0] - r, p[1] - r, p[0] + r, p[1] + r):
                best = _min_d2(best, point_segment_dist2(p, (x0, y0), (x1, y1)))
        sb = small.bbox
        for qx, qy, _x1, _y1 in big.edges_in_box(sb[0] - r, sb[1] - r, sb[2] + r, sb[3] + r):
            for x0, y0, x1, y1 in small.edge_list():
                best = _min_d2(best, point_segment_dist2((qx, qy), (x0, y0), (x1, y1)))
        if best is None:
            return None
        g = _root(best)
        return g if g < reach else None
    cap, ring = (a, b) if isinstance(a, Capsule) else (b, a)
    assert isinstance(cap, Capsule) and isinstance(ring, Ring)
    if capsule_polygon_overlap(cap.a, cap.b, cap.width, ring):
        return 0 if reach > 0 else None
    r = reach + cap.width // 2 + 1
    best = None
    for x0, y0, x1, y1 in ring.edges_in_box(
        min(cap.a[0], cap.b[0]) - r,
        min(cap.a[1], cap.b[1]) - r,
        max(cap.a[0], cap.b[0]) + r,
        max(cap.a[1], cap.b[1]) + r,
    ):
        best = _min_d2(best, segment_segment_dist2(cap.a, cap.b, (x0, y0), (x1, y1)))
    if best is None:
        return None
    g = max(0, _root(best) - cap.width // 2)
    return g if g < reach else None


def min_gap(mine: list[Shape], other: list[Shape], reach: int) -> tuple[int, Pt] | None:
    """Smallest gap between any shape of ``mine`` and any of ``other`` that is below ``reach``, with a
    point on the first shape; ``None`` when none is."""
    best: tuple[int, Pt] | None = None
    for s in mine:
        sb = bbox_of([s])
        assert sb is not None
        for t in other:
            tb = bbox_of([t])
            assert tb is not None
            if (
                tb[0] > sb[2] + reach
                or tb[2] < sb[0] - reach
                or tb[1] > sb[3] + reach
                or tb[3] < sb[1] - reach
            ):
                continue
            g = gap_below(s, t, reach)
            if g is not None and (best is None or g < best[0]):
                at = s.a if isinstance(s, Capsule) else s.pts[0]
                best = (g, at)
    return best


def pad_refs(model: CopperModel, net: str) -> list[PadRef]:
    return model.net_pads(net)
