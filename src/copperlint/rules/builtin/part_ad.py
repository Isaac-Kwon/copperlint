"""PART-AD: analog and digital parts kept apart (placement; routed nets are measured as they are).

Input: the intent's approved ``partitions`` of kind ``analog`` or ``digital``. The rule applies only when at
least one analog partition is approved; with digital partitions alone it is not applicable. A partition's
*region* is its
``region_mm`` polygon (KiCad board coordinates, converted with the board origin) or, when that is absent,
the convex hulls of the clusters of its members' courtyards (courtyards of both sides projected onto the
board; clusters by single linkage with courtyard gap <= ``link_gap_mm``). Boundary parts are members of no
hull. A partition whose ``ground_policy`` is ``split_at_boundary`` and that has no ``region_mm`` is measured
by the outline its ground pour splits along instead (since version 3): one convex hull around the courtyards
of all its ``components`` except its own boundary parts, the region GND-POLICY and PART-CROSS walk
(``outline_region``, shared with GND-POLICY). Copper between two clusters of such a partition lies over the
split ground, so it is inside the region; a part placed there is an intruder.

Three kinds of finding, each with its own cost term:

* intruder: a part that is not a member and not a boundary part, and whose courtyard penetrates the region,
  when it is a member of a partition of the other kind or (complement mode: an analog partition and no
  digital partition at all) when it shares no non-plane net with any member and belongs to no analog
  partition. A part whose courtyard shapes the region (a component of a split partition) never intrudes
  into it. Depth = penetration depth, the maximum over the region's hulls. Cost ``1 + depth / L0``.
* net: a non-plane net with no pin on a member or a boundary part of the partition and, when a partition of
  the other kind exists, at least one pin on that kind's members and none on this kind's (every other pin on
  unassigned parts or on boundary parts of other partitions), whose connection runs inside the region for
  more than ``min_net_inside_mm``. Only the partition's own boundary parts make a net local to it: a digital
  net that ends at an isolator listed as a boundary part of the digital partition alone is still foreign to
  the analog partition (since version 2). The connection is the net's tracks and arcs when the net is fully
  routed (frozen: placement moves do not move copper) and else the MST of its pads, the same tree as CROSS.
  Cost ``1 + length / L0``. A connection that passes between two clusters of a region derived from
  clusters (no ``region_mm``, no split ground) is outside every hull and is not measured. When the net has
  a pad strictly inside the region, the finding names that pad's part (``inside``, or ``shapes`` for a part
  that shapes the outline): no route avoids the region then, so the fix moves the part out (unless it is
  locked, shapes the outline, or is moved by its own intruder finding) instead of rerouting.
* boundary: for a boundary part, ``d = max(distance from its courtyard to the region outline, gap to the
  regions of the other kind)``; ``d`` is 0 for a part that straddles the outline and touches the other
  side. Fires when ``d > boundary_tol_mm``; cost ``(d - tol) / tol``. The below-tolerance gradient is
  solver shaping only (``shaping``), never reported.

This rule owns every finding about a net foreign to a partition and about a part of the other kind in its
region, on every kind of outline. PART-CROSS judges the crossings of nets that must cross the outline, of a
partition's own nets and of nets from parts outside every partition, and leaves the foreign nets here, so no
defect is reported by both. The ``move_out`` fix of an intruder (and of a part named in ``inside``) carries a
displacement that takes the part's courtyard hull out of every hull of the region (see ``escape``), plus
``ESCAPE_MARGIN``, with the target rounded away from the region onto the placement grid
(``board.placement_grid_mm``, default 0.1 mm, from the board's grid origin) so that a placer snapping the
move to that grid keeps it clear. It does not look at other parts or at other regions. A part with a pad of
the net inside the region that is itself a component of a split partition shapes the outline, so no move
clears it: it is named under ``shapes`` and gets only ``adjust_region``. A part that is also an intruder of
the same region gets its ``move_out`` from the intruder finding only.

``L0`` is the size constant of the board's parts (``isqrt`` of the sum of mount courtyard areas).
``delta_cost`` is exact: a move recomputes the hulls only of the partitions whose region the moved part
shapes (a member, or a component of a split partition), and for every other partition only the moved parts
and the nets that touch them. The sum of deltas equals the full evaluation. A part without a courtyard is
represented by the convex hull of its pad boxes (listed as an unknown). Not implemented: same-side-only
regions (everything is projected), which the specification lists as optional.

Intent entries with ``status: proposed`` are ignored unless the parameter ``validity_include_proposed`` is
set; that switch exists for validity runs on drafts mined from a corpus and is off by default.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
from typing import Any, Literal, cast

import numpy as np
from numpy.typing import NDArray

from copperlint.copper.arcs import flatten_arc
from copperlint.copper.kernels import Ring, isqrt_round, polyline_covered_length
from copperlint.core.geometry import (
    boundary_distance,
    gap,
    gap_pairs,
    pad_box_on_board,
    penetration,
    to_board,
)
from copperlint.core.model import BoardStatic, Footprint, Placement, Point, Polygon, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._soft_common import (
    Pose,
    approved,
    convex_hull,
    courtyard_l0,
    fact_components,
    pad_centres,
    poses,
    routable_nets,
)
from copperlint.rules.builtin.cross import mst_pairs
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

KINDS = ("analog", "digital")
_OTHER = {"analog": "digital", "digital": "analog"}
EPSILON = 0.05
"""Weight of the below-tolerance boundary gradient used by the solver only."""
ESCAPE_MARGIN = 10_000
"""(heuristic) nm a ``move_out`` displacement adds beyond the region's outline (0.01 mm), before the target is
rounded away from the region onto the placement grid."""
DEFAULT_GRID_MM = 0.1
"""The default of ``board.placement_grid_mm`` (the placer's and GRID-SNAP's default)."""

PARAMS: Mapping[str, Param] = {
    "link_gap_mm": Param(
        3.0, "mm", "provisional default; courtyards closer than this form one cluster", minimum=0.0
    ),
    "boundary_tol_mm": Param(
        1.0,
        "mm",
        "provisional default; distance a boundary part may sit off the boundary",
        minimum=0.001,
        keys=frozenset({"part"}),
        stricter="lower",
    ),
    "min_net_inside_mm": Param(
        0.5, "mm", "provisional default; shorter stretches of a net inside a region are ignored", minimum=0.0
    ),
    "exempt_roles": Param(
        "mechanical,test_point",
        "none",
        "provisional default; parts of these roles (and DNP parts) never intrude",
    ),
    "exempt": Param(
        False,
        "none",
        "off by default; set per part for a part that may sit in a region of the other kind",
        keys=frozenset({"part"}),
        board=False,
    ),
    "validity_include_proposed": Param(
        False,
        "none",
        "validity runs only: treat proposed partitions as approved so mined drafts can be measured; "
        "never enable for a real lint",
    ),
}

Seg = tuple[int, int, int, int, int, int]
"""``(x0, y0, x1, y1, row_a, row_b)``; the rows are -1 for copper."""


@dataclass(frozen=True, slots=True)
class Region:
    hulls: tuple[Polygon, ...]
    boxes: tuple[tuple[int, int, int, int], ...]
    rings: tuple[Ring, ...]
    lengths: dict[tuple[int, int, int, int], int] = field(default_factory=lambda: {}, compare=False)
    """Length of a segment inside this region, filled as asked (the region does not change)."""


CACHE_SIZE = 1 << 16
REGION_CACHE_SIZE = 1 << 10
"""A search asks for the same hulls and distances over and over; these pure results are kept by value."""


def _unpack(data: bytes) -> NDArray[np.int64]:
    """The ``(x, y)`` points packed in ``data``."""
    return np.frombuffer(data, dtype=np.int64).reshape(-1, 2)  # pyright: ignore[reportUnknownMemberType]


@lru_cache(maxsize=CACHE_SIZE)
def _hull_of(points: bytes) -> Polygon | None:
    """Convex hull of the packed int64 ``(x, y)`` points, None when it has no area."""
    pts = {(int(a), int(b)) for a, b in _unpack(points).tolist()}
    hull = convex_hull(sorted(pts))
    return Polygon(np.array(hull, dtype=np.int64)) if len(hull) >= 3 else None


@lru_cache(maxsize=CACHE_SIZE)
def _outline_distance(a: bytes, b: bytes) -> int:
    """``boundary_distance`` of two rings given as packed int64 points."""
    return boundary_distance(
        Polygon(_unpack(a)),
        Polygon(_unpack(b)),
    )


def make_region(hulls: Sequence[Polygon]) -> Region | None:
    """The region of ``hulls``; equal hulls give the same object, so its ``lengths`` are reused."""
    if not hulls:
        return None
    return _region_of(tuple(h.pts.astype(np.int64, copy=False).tobytes() for h in hulls))


@lru_cache(maxsize=REGION_CACHE_SIZE)
def _region_of(rings: tuple[bytes, ...]) -> Region:
    hulls = tuple(Polygon(_unpack(r)) for r in rings)
    return Region(hulls, tuple(_box(h) for h in hulls), tuple(Ring(h) for h in hulls))


def _box(p: Polygon) -> tuple[int, int, int, int]:
    xs, ys = zip(*p.pts.tolist(), strict=True)  # quicker than two array reductions on a few points
    return (min(xs), min(ys), max(xs), max(ys))


def _hit(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def cy_polys(fp: Footprint, pose: Pose) -> tuple[Polygon, ...]:
    """Courtyards of both sides of ``fp``, projected onto the board.

    A footprint without any courtyard stands for the convex hull of its pad boxes (many hand-drawn
    libraries have no courtyard layer); no pads either gives nothing.
    """
    x, y, rot, side = pose
    found = tuple(
        Polygon(to_board(p.pts, x, y, rot, side)) for p in (*fp.courtyard_mount, *fp.courtyard_opposite)
    )
    if found or not fp.pads:
        return found
    pts = {
        (int(a), int(b)) for pad in fp.pads for a, b in pad_box_on_board(pad, x, y, rot, side).pts.tolist()
    }
    hull = convex_hull(sorted(pts))
    return (Polygon(np.array(hull, dtype=np.int64)),) if len(hull) >= 3 else ()


def derive_region(members: Sequence[int], polys: Sequence[Sequence[Polygon]], link_gap: int) -> Region | None:
    """Convex hulls of the clusters (single linkage, gap <= ``link_gap``) of the members' courtyards."""
    flat: list[Polygon] = []
    owner: list[int] = []
    for r in members:
        for p in polys[r]:
            flat.append(p)
            owner.append(r)
    if not flat:
        return None
    parent = list(range(len(flat)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    first: dict[int, int] = {}
    for i, r in enumerate(owner):
        if r in first:
            parent[find(i)] = find(first[r])
        else:
            first[r] = i
    for i, j, _ in gap_pairs(flat, link_gap):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)
    groups: dict[int, list[int]] = {}
    for i in range(len(flat)):
        groups.setdefault(find(i), []).append(i)
    hulls: list[Polygon] = []
    for root in sorted(groups):
        hull = _hull_of(b"".join(flat[i].pts.astype(np.int64, copy=False).tobytes() for i in groups[root]))
        if hull is not None:
            hulls.append(hull)
    return make_region(hulls)


def outline_region(polys: Sequence[Sequence[Polygon]]) -> Region | None:
    """One convex hull around every polygon of ``polys`` (the outline a split ground pour follows), None when
    it has no area. GND-POLICY builds its split outline with this function, so both rules walk the same
    hull."""
    data = b"".join(p.pts.astype(np.int64, copy=False).tobytes() for ps in polys for p in ps)
    if not data:
        return None
    hull = _hull_of(data)
    return None if hull is None else make_region([hull])


def _ccw_edges(pts: Sequence[Point]) -> list[tuple[Point, Point]]:
    return [(pts[k], pts[(k + 1) % len(pts)]) for k in range(len(pts))]


def _ray_interval(hull: Sequence[Point], n: Point) -> tuple[Fraction, Fraction] | None:
    """The open interval of ``s`` for which ``s * n`` lies strictly inside the counter-clockwise convex
    ``hull``; None when the ray misses its interior."""
    lo: Fraction | None = None
    hi: Fraction | None = None
    for a, b in _ccw_edges(hull):
        ex, ey = b[0] - a[0], b[1] - a[1]
        k = ex * n[1] - ey * n[0]
        c = ex * a[1] - ey * a[0]
        if k == 0:
            if c >= 0:
                return None
            continue
        bound = Fraction(c, k)
        if k > 0:
            lo = bound if lo is None or bound > lo else lo
        else:
            hi = bound if hi is None or bound < hi else hi
    if lo is None or hi is None or lo >= hi:
        return None
    return lo, hi


def escape(
    polys: Sequence[Polygon],
    region: Region,
    at: Point | None = None,
    grid: int = 1,
    grid_origin: Point = (0, 0),
) -> tuple[int, int]:
    """A translation (nm) that takes the convex hull of ``polys`` out of every hull of ``region``, lengthened
    by ``ESCAPE_MARGIN``; ``(0, 0)`` when it is outside already or ``polys`` is empty. With the part's
    position ``at`` and a ``grid`` above 1 nm, each coordinate of the target that the move changes is
    rounded away from the region onto the grid (from ``grid_origin``), so that snapping it to the grid
    keeps it clear; a coordinate the move does not change is left as it is.

    Per hull the positions where the two overlap are the interior of the Minkowski difference; the
    candidate directions are the outward normals of its edges and the four axes, and the travel along each
    is the end of the overlap intervals the ray from the origin passes, in exact fractions. The shortest of
    these wins; ties go to the first candidate in sorted order. For a region of one convex hull (a split
    outline, a convex drawn region) that is the shortest move. With several hulls the best direction can be
    none of the candidates, so the move can be longer than the shortest; it still clears every hull. A drawn
    region that is not convex is taken by its convex hull, so the move can be longer than needed there too.
    """
    part = convex_hull(sorted({(int(a), int(b)) for p in polys for a, b in p.pts.tolist()}))
    if not part:
        return (0, 0)
    diffs: list[list[Point]] = []
    for h in region.hulls:
        pts = {(int(a), int(b)) for a, b in h.pts.tolist()}
        m = convex_hull(sorted({(hx - px, hy - py) for hx, hy in pts for px, py in part}))
        if len(m) >= 3:
            diffs.append(m)
    dirs: set[Point] = {(1, 0), (-1, 0), (0, 1), (0, -1)}
    for m in diffs:
        for a, b in _ccw_edges(m):
            nx, ny = b[1] - a[1], a[0] - b[0]
            g = math.gcd(nx, ny)
            if g:
                dirs.add((nx // g, ny // g))
    intervals = {n: [iv for m in diffs if (iv := _ray_interval(m, n)) is not None] for n in dirs}
    if not any(lo < 0 < hi for ivs in intervals.values() for lo, hi in ivs):
        return (0, 0)
    best: tuple[Fraction, Point, Fraction] | None = None
    for n in sorted(dirs):
        t = Fraction(0)
        moved = True
        while moved:
            moved = False
            for lo, hi in intervals[n]:
                if lo < t < hi:
                    t, moved = hi, True
        cost = t * t * (n[0] * n[0] + n[1] * n[1])
        if best is None or cost < best[0]:
            best = (cost, n, t)
    assert best is not None
    _, (nx, ny), t = best
    length = isqrt_round(nx * nx + ny * ny)

    def away(f: Fraction) -> int:
        return -math.ceil(-f) if f < 0 else math.ceil(f)

    dx = away(t * nx) + div_round(ESCAPE_MARGIN * nx, length)
    dy = away(t * ny) + div_round(ESCAPE_MARGIN * ny, length)
    if at is None or grid <= 1:
        return dx, dy

    def onto(v: int, d: int, o: int) -> int:
        """``v`` rounded onto the grid in the direction ``d`` points (unchanged when ``d`` is 0)."""
        if d == 0:
            return v
        k = (v - o) // grid if d < 0 else -((o - v) // grid)
        return o + k * grid

    return onto(at[0] + dx, dx, grid_origin[0]) - at[0], onto(at[1] + dy, dy, grid_origin[1]) - at[1]


def placement_grid(static: BoardStatic, intent: Mapping[str, Any]) -> tuple[int, Point]:
    """Pitch (nm) and board-local origin of the placement grid, read as the placer reads them:
    ``board.placement_grid_mm`` (default ``DEFAULT_GRID_MM``) and ``board.grid_origin_mm``, else the board's
    own grid origin."""
    raw_board: Any = intent.get("board")
    board: Mapping[str, Any] = cast("Mapping[str, Any]", raw_board) if isinstance(raw_board, Mapping) else {}
    pitch = board.get("placement_grid_mm", DEFAULT_GRID_MM)
    g = mm_to_nm(pitch if isinstance(pitch, (int, float)) and pitch > 0 else DEFAULT_GRID_MM)
    raw: Any = board.get("grid_origin_mm")
    ox, oy = static.origin
    if isinstance(raw, (list, tuple)) and len(cast("Sequence[Any]", raw)) == 2:
        pair = cast("Sequence[Any]", raw)
        gx, gy = mm_to_nm(float(pair[0])), mm_to_nm(float(pair[1]))
    elif static.grid_origin is not None:
        gx, gy = static.grid_origin
    else:
        gx, gy = 0, 0
    return max(1, g), (gx - ox, gy - oy)


def _boxes(polys: Sequence[Polygon]) -> tuple[tuple[int, int, int, int], ...]:
    return tuple(_box(p) for p in polys)


def depth_in(
    polys: Sequence[Polygon], region: Region, boxes: Sequence[tuple[int, int, int, int]] | None = None
) -> int:
    """Largest penetration of any courtyard polygon into any hull of the region (nm)."""
    best = 0
    for poly, pb in zip(polys, _boxes(polys) if boxes is None else boxes, strict=True):
        for hull, hb in zip(region.hulls, region.boxes, strict=True):
            if _hit(pb, hb):
                d = penetration(poly, hull)
                if d > best:
                    best = d
    return best


def _inside_exact(px: Fraction, py: Fraction, pts: Sequence[tuple[int, int]]) -> bool:
    """Point inside or on the boundary of the ring (exact, even-odd)."""
    inside = False
    n = len(pts)
    for k in range(n):
        ax, ay = pts[k]
        bx, by = pts[(k + 1) % n]
        cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
        if cross == 0 and min(ax, bx) <= px <= max(ax, bx) and min(ay, by) <= py <= max(ay, by):
            return True
        if (ay > py) != (by > py) and px < ax + (py - ay) * Fraction(bx - ax, by - ay):
            inside = not inside
    return inside


def _covered_exact(a: Point, b: Point, rings: Sequence[Ring]) -> int:
    """Length of segment ``ab`` inside the union of the rings, with Python integers only.

    The copper kernel multiplies int64 arrays by the denominators of the crossing parameters, which can
    overflow for very long segments; this slower exact version takes over then.
    """
    rx, ry = b[0] - a[0], b[1] - a[1]
    dd = rx * rx + ry * ry
    spans: list[tuple[Fraction, Fraction]] = []
    for ring in rings:
        pts = ring.pts
        ts = {Fraction(0), Fraction(1)}
        for k, (cx, cy) in enumerate(pts):
            dx, dy = pts[(k + 1) % len(pts)]
            sx, sy = dx - cx, dy - cy
            den = rx * sy - ry * sx
            qx, qy = cx - a[0], cy - a[1]
            if den != 0:
                t = Fraction(qx * sy - qy * sx, den)
                u = Fraction(qx * ry - qy * rx, den)
                if 0 < t < 1 and 0 <= u <= 1:
                    ts.add(t)
            elif qx * ry - qy * rx == 0:
                for ex, ey in ((cx, cy), (dx, dy)):
                    t = Fraction((ex - a[0]) * rx + (ey - a[1]) * ry, dd)
                    if 0 < t < 1:
                        ts.add(t)
        order = sorted(ts)
        for t0, t1 in zip(order, order[1:], strict=False):
            mid = (t0 + t1) / 2
            if _inside_exact(a[0] + mid * rx, a[1] + mid * ry, pts):
                spans.append((t0, t1))
    spans.sort()
    total = Fraction(0)
    end = Fraction(-1)
    for t0, t1 in spans:
        lo = max(t0, end)
        if t1 > lo:
            total += t1 - lo
        end = max(end, t1)
    scaled = int(total * total * dd * 1_000_000)
    return div_round(math.isqrt(scaled), 1000)


def _seg_inside(s: Seg, region: Region) -> int:
    ends = s[:4]
    found = region.lengths.get(ends)
    if found is None:
        found = region.lengths[ends] = _seg_length(s, region)
    return found


def _seg_length(s: Seg, region: Region) -> int:
    sb = (min(s[0], s[2]), min(s[1], s[3]), max(s[0], s[2]), max(s[1], s[3]))
    if not any(
        sb[0] <= hb[2] and hb[0] <= sb[2] and sb[1] <= hb[3] and hb[1] <= sb[3] for hb in region.boxes
    ):
        return 0
    try:
        return polyline_covered_length([(s[0], s[1]), (s[2], s[3])], region.rings)
    except OverflowError:
        return _covered_exact((s[0], s[1]), (s[2], s[3]), region.rings)


def length_in(segs: Sequence[Seg], region: Region) -> int:
    return sum(_seg_inside(s, region) for s in segs)


def boundary_gap(polys: Sequence[Polygon], own: Region, others: Sequence[Region]) -> int:
    """``max(distance to own outline, gap to the other regions)`` of a boundary part (nm)."""
    d_own = min(
        _outline_distance(
            p.pts.astype(np.int64, copy=False).tobytes(), h.pts.astype(np.int64, copy=False).tobytes()
        )
        for p in polys
        for h in own.hulls
    )
    d_other = 0
    if others:
        d_other = min(gap(p, h) for p in polys for o in others for h in o.hulls)
    return max(d_own, d_other)


def nearest_on_outline(p: Point, region: Region) -> Point:
    """Point of the region's hull outlines nearest to ``p``, rounded half to even."""
    best: tuple[Fraction, Point] | None = None
    for hull in region.hulls:
        pts = [(int(a), int(b)) for a, b in hull.pts.tolist()]
        for k, a in enumerate(pts):
            b = pts[(k + 1) % len(pts)]
            dx, dy = b[0] - a[0], b[1] - a[1]
            dd = dx * dx + dy * dy
            if dd == 0:
                continue
            t = max(Fraction(0), min(Fraction(1), Fraction((p[0] - a[0]) * dx + (p[1] - a[1]) * dy, dd)))
            fx, fy = a[0] + t * dx, a[1] + t * dy
            d2 = (p[0] - fx) ** 2 + (p[1] - fy) ** 2
            q = (div_round(fx.numerator, fx.denominator), div_round(fy.numerator, fy.denominator))
            if best is None or d2 < best[0]:
                best = (d2, q)
    return best[1] if best else p


# --------------------------------------------------------------------------- state


@dataclass(frozen=True, slots=True)
class Spec:
    """One partition as the rule sees it (static for the run)."""

    pid: str
    kind: str
    members: tuple[int, ...]
    boundary: tuple[int, ...]
    fixed: Region | None
    eligible: tuple[int, ...]
    foreign: tuple[str, ...]
    opposite: tuple[int, ...]
    """Indices (into the spec tuple) of the partitions of the other kind."""
    complement: bool
    member_set: frozenset[int]
    eligible_set: frozenset[int]
    foreign_set: frozenset[str]
    split: bool = False
    """``split_at_boundary`` without ``region_mm``: the region is ``outline_region`` of ``outline``."""
    outline: tuple[int, ...] = ()
    """Rows whose courtyards shape a region derived from the parts: the members, or on a split partition
    its components except its own boundary parts (as GND-POLICY reads them). Empty with ``region_mm``."""
    outline_set: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class _Sums:
    """Per-state sums for the bound: per partition the term count, the depth sum and the boundary excess
    sum (integers), and the board's normalised excess when rows have their own tolerance."""

    count: tuple[int, ...]
    depth: tuple[int, ...]
    excess: tuple[int, ...]
    norm: float


@dataclass(frozen=True)
class PartState(RuleState):
    active: bool
    specs: tuple[Spec, ...]
    pose: tuple[Pose, ...]
    polys: tuple[tuple[Polygon, ...], ...]
    boxes: tuple[tuple[tuple[int, int, int, int], ...], ...]
    """Bounding box of each polygon of ``polys``."""
    regions: tuple[Region | None, ...]
    segs: Mapping[str, tuple[Seg, ...]]
    dynamic: frozenset[str]
    """Foreign nets whose connection is an MST of the pads (the others are frozen copper)."""
    net_pads: Mapping[str, tuple[tuple[int, int], ...]]
    row_nets: Mapping[int, tuple[str, ...]]
    intr: tuple[Mapping[int, int], ...]
    netin: tuple[Mapping[str, int], ...]
    bdist: Mapping[tuple[int, int], int]
    fps: tuple[Footprint, ...]
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    locked: tuple[bool, ...]
    origin: Point
    weight: float
    l0: int
    tol: int
    """Board-wide boundary tolerance (nm)."""
    min_net: int
    link_gap: int
    tol_row: Mapping[int, int] = field(default_factory=lambda: {})
    """Rows whose own tolerance (nm) differs from ``tol``."""
    tol_refs: Mapping[int, Limit] = field(default_factory=lambda: {})
    """Where each boundary row's tolerance came from."""
    tol_ref: Limit | None = None
    last: list[tuple[Move, PartState]] = field(default_factory=lambda: [], compare=False)
    """One-slot cache: the last move evaluated on this state and the state it gives."""
    sums: list[_Sums] = field(default_factory=lambda: [], compare=False)
    """One-slot cache of the per-partition sums ``soft_lower_bound`` reads."""

    def tol_of(self, row: int) -> int:
        return self.tol_row.get(row, self.tol)

    @property
    def totals(self) -> tuple[int, int, int, int]:
        """``(count, depth sum, excess sum, shaping sum)`` of the terms, all integers."""
        count = sum(len(d) for d in self.intr) + sum(len(d) for d in self.netin)
        depth = sum(sum(d.values()) for d in self.intr) + sum(sum(d.values()) for d in self.netin)
        excess = sum(max(0, d - self.tol_of(r)) for (_, r), d in self.bdist.items())
        shape = sum(min(d, self.tol_of(r)) for (_, r), d in self.bdist.items())
        return count, depth, excess, shape

    @property
    def normalised(self) -> tuple[float, float]:
        """Excess and shaping sums, each term relative to its own tolerance (used when tolerances differ)."""
        ex = math.fsum(max(0, d - self.tol_of(r)) / self.tol_of(r) for (_, r), d in self.bdist.items())
        sh = math.fsum(min(d, self.tol_of(r)) / self.tol_of(r) for (_, r), d in self.bdist.items())
        return ex, sh


def _entries(intent: Mapping[str, Any], include_proposed: bool) -> list[Mapping[str, Any]]:
    raw: Any = intent.get("partitions") or []
    out: list[Mapping[str, Any]] = approved(raw)
    if include_proposed and isinstance(raw, list):
        out = [
            cast("Mapping[str, Any]", e)
            for e in cast("list[object]", raw)
            if isinstance(e, Mapping) and e.get("status") in ("approved", "proposed")  # pyright: ignore[reportUnknownMemberType]
        ]
    return sorted((e for e in out if e.get("kind") in KINDS), key=lambda e: str(e.get("id")))


partition_entries = _entries
"""The partitions PART-AD judges (analog / digital, approved, and proposed ones when asked), by id."""


def _strings(e: Mapping[str, Any], key: str) -> list[str]:
    raw: Any = e.get(key)
    return [str(t) for t in cast("list[object]", raw)] if isinstance(raw, list) else []


def _region_points(e: Mapping[str, Any]) -> list[tuple[float, float]]:
    raw: Any = e.get("region_mm")
    if not isinstance(raw, list) or len(cast("list[object]", raw)) < 3:
        return []
    return [(float(x), float(y)) for x, y in cast("list[tuple[Any, Any]]", raw)]


def _seg_list(a: Sequence[Point], rows: Sequence[int]) -> tuple[Seg, ...]:
    out: list[Seg] = []
    for i, j in mst_pairs(a):
        p, q = a[i], a[j]
        if p != q:
            out.append((p[0], p[1], q[0], q[1], rows[i], rows[j]))
    return tuple(out)


def _net_segs(
    name: str,
    pads: Sequence[tuple[int, int]],
    fps: Sequence[Footprint],
    pose: Sequence[Pose],
    cache: Mapping[int, tuple[Point, ...]],
) -> tuple[Seg, ...]:
    pts: list[Point] = []
    rows: list[int] = []
    for r, pi in pads:
        c = cache[r] if r in cache else pad_centres(fps[r], pose[r])
        pts.append(c[pi])
        rows.append(r)
    return _seg_list(pts, rows)


def _frozen_copper(routing: Routing) -> dict[str, list[Seg]]:
    out: dict[str, list[Seg]] = {}
    for t in routing.tracks:
        if t.net is not None and t.start != t.end:
            out.setdefault(t.net, []).append((t.start[0], t.start[1], t.end[0], t.end[1], -1, -1))
    for a in routing.arcs:
        if a.net is None:
            continue
        line = flatten_arc(a.start, a.mid, a.end)
        for p, q in zip(line, line[1:], strict=False):
            if p != q:
                out.setdefault(a.net, []).append((p[0], p[1], q[0], q[1], -1, -1))
    return out


@dataclass(frozen=True, slots=True)
class ZoneLayout:
    """What the partitions of an intent look like on one placement: the part of ``build_state`` that does
    not read copper, shared by the rule and the exports below."""

    ctx: RuleContext
    pose: tuple[Pose, ...]
    polys: tuple[tuple[Polygon, ...], ...]
    boxes: tuple[tuple[tuple[int, int, int, int], ...], ...]
    link_gap: int
    tol_ref: Limit
    tol: int
    min_net: int
    active: bool
    specs: tuple[Spec, ...]
    regions: tuple[Region | None, ...]
    net_pads: Mapping[str, tuple[tuple[int, int], ...]]
    net_rows: Mapping[str, tuple[int, ...]]
    row_nets: Mapping[int, tuple[str, ...]]


def is_foreign(
    rows: Sequence[int],
    members: frozenset[int] | set[int],
    boundary: frozenset[int] | set[int],
    members_of_kind: Mapping[str, set[int]],
    kind: str,
    complement: bool,
) -> bool:
    """Whether a net whose pins sit on ``rows`` is foreign to a partition of ``kind`` with ``members`` and
    its own boundary parts ``boundary``.

    No pin on a member or a boundary part of this partition, and either (complement mode) no pin on a member
    of the kind, or at least one pin on the other kind's members and none on this kind's. A pin on a boundary
    part of another partition does not make the net local here.
    """
    if any(r in members or r in boundary for r in rows):
        return False
    if any(r in members_of_kind[kind] for r in rows):
        return False
    return complement or any(r in members_of_kind[_OTHER[kind]] for r in rows)


def _layout(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> ZoneLayout:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    pose = poses(placement)
    fps = static.footprints
    polys = tuple(cy_polys(fp, pose[i]) for i, fp in enumerate(fps))
    boxes = tuple(_boxes(p) for p in polys)
    entries = _entries(intent, bool(ctx.param("validity_include_proposed", PARAMS)))
    link_gap = mm_to_nm(float(ctx.param("link_gap_mm", PARAMS)))
    tol_ref = ctx.limit_for("boundary_tol_mm", PARAMS)
    tol = mm_to_nm(float(tol_ref.value))
    min_net = mm_to_nm(float(ctx.param("min_net_inside_mm", PARAMS)))
    exempt_roles = set(str(ctx.param("exempt_roles", PARAMS)).split(","))
    comps = fact_components(ctx.facts)
    ox, oy = static.origin

    raw: list[tuple[str, str, list[int], list[int], Region | None, bool, list[int]]] = []
    claimed: dict[int, str] = {}
    boundary_of: dict[str, list[int]] = {}
    boundary_all: set[int] = set()
    for e in entries:
        pid = str(e.get("id"))
        bound: list[int] = []
        for tok in _strings(e, "boundary_components"):
            row = resolve_token(static, intent, tok)
            if row is None:
                ctx.unknown("other", f"partition {pid}: boundary component {tok!r} does not resolve")
            elif row not in bound:
                bound.append(row)
        boundary_of[pid] = bound
        boundary_all.update(bound)
    for e in entries:
        pid = str(e.get("id"))
        mem: list[int] = []
        comp: set[int] = set()
        for tok in _strings(e, "components"):
            row = resolve_token(static, intent, tok)
            if row is None:
                ctx.unknown("other", f"partition {pid}: component {tok!r} does not resolve")
                continue
            comp.add(row)
            if row in boundary_all or row in mem:
                continue
            if row in claimed:
                ctx.unknown(
                    "PART-AD:overlapping_partitions",
                    f"{fps[row].ref} is in partitions {claimed[row]} and {pid}; kept in the first",
                    (fps[row].ref,),
                    (fps[row].key,),
                )
            else:
                mem.append(row)
                claimed[row] = pid
        fixed: Region | None = None
        region_pts = _region_points(e)
        if region_pts:
            pts = [(mm_to_nm(x) - ox, mm_to_nm(y) - oy) for x, y in region_pts]
            fixed = make_region([Polygon(np.array(pts, dtype=np.int64))])
        # a split ground follows one hull around the components but its own boundary parts (GND-POLICY's)
        split = fixed is None and e.get("ground_policy") == "split_at_boundary"
        outline = sorted(comp - set(boundary_of[pid])) if split else sorted(mem) if fixed is None else []
        raw.append((pid, str(e["kind"]), sorted(mem), sorted(boundary_of[pid]), fixed, split, outline))

    kinds_present = {rec[1] for rec in raw}
    active = "analog" in kinds_present
    nets, _ = routable_nets(static, ctx)
    net_pads: dict[str, tuple[tuple[int, int], ...]] = {n: tuple(p) for n, p in nets}
    net_rows = {n: sorted({r for r, _ in p}) for n, p in net_pads.items()}
    row_nets_l: dict[int, list[str]] = {}
    for n in sorted(net_rows):
        for r in net_rows[n]:
            row_nets_l.setdefault(r, []).append(n)
    members_of_kind: dict[str, set[int]] = {k: set() for k in KINDS}
    for _, k, mem, *_ in raw:
        members_of_kind[k].update(mem)
    assigned: set[int] = set(boundary_all)
    for rows_k in members_of_kind.values():
        assigned |= rows_k
    exempt_row = [
        bool({"board_only", "dnp"} & set(fp.attributes))
        or str(comps.get(fp.key, {}).get("role")) in exempt_roles
        or ctx.limit_for("exempt", PARAMS, (part_key(fp),)).value is True
        for fp in fps
    ]
    for r in sorted(assigned):
        if not (fps[r].courtyard_mount or fps[r].courtyard_opposite) and polys[r]:
            ctx.unknown(
                "courtyard_missing",
                f"{fps[r].ref} has no courtyard; the hull of its pad boxes stands in for it",
                (fps[r].ref,),
                (fps[r].key,),
            )
        elif not polys[r]:
            ctx.unknown(
                "courtyard_missing",
                f"{fps[r].ref} has no courtyard and no pads; it is skipped by PART-AD",
                (fps[r].ref,),
                (fps[r].key,),
            )

    specs: list[Spec] = []
    complement_mode = "digital" not in kinds_present
    for pid, kind, mem, bound, fixed, split, outline in raw:
        opposite = tuple(j for j, rec in enumerate(raw) if rec[1] != kind)
        complement = complement_mode and kind == "analog"
        other_kind = _OTHER[kind]
        mem_set = set(mem)
        bound_set = set(bound)
        if complement:
            mem_nets = {n for r in mem for n in row_nets_l.get(r, ())}
            eligible = [
                r
                for r in range(len(fps))
                if r not in assigned and not exempt_row[r] and not (set(row_nets_l.get(r, ())) & mem_nets)
            ]
        else:
            eligible = sorted(r for r in members_of_kind[other_kind] if not exempt_row[r])
        # a part whose courtyard shapes the region is always inside it
        eligible = [r for r in eligible if polys[r] and r not in outline]
        foreign: list[str] = []
        for n in sorted(net_rows):
            rows = net_rows[n]
            if is_foreign(rows, mem_set, bound_set, members_of_kind, kind, complement):
                foreign.append(n)
        specs.append(
            Spec(
                pid,
                kind,
                tuple(mem),
                tuple(bound),
                fixed,
                tuple(eligible),
                tuple(foreign),
                opposite,
                complement,
                frozenset(mem),
                frozenset(eligible),
                frozenset(foreign),
                split,
                tuple(outline),
                frozenset(outline),
            )
        )

    regions: list[Region | None] = []
    for sp in specs:
        if sp.fixed is not None:
            regions.append(sp.fixed)
            continue
        reg = _derived(sp, polys, link_gap)
        if reg is None:
            placed = [r for r in sp.outline if polys[r]]
            what = "placed component(s)" if sp.split else "placed member(s)"
            ctx.unknown(
                "PART-AD:tiny_partition", f"partition {sp.pid} has {len(placed)} {what}; no region derived"
            )
        regions.append(reg)

    return ZoneLayout(
        ctx,
        pose,
        polys,
        boxes,
        link_gap,
        tol_ref,
        tol,
        min_net,
        active,
        tuple(specs),
        tuple(regions),
        net_pads,
        {n: tuple(v) for n, v in net_rows.items()},
        {r: tuple(v) for r, v in row_nets_l.items()},
    )


def _derived(sp: Spec, polys: Sequence[Sequence[Polygon]], link_gap: int) -> Region | None:
    """The region of a partition without ``region_mm``: the split outline, or the clusters' hulls of at
    least two placed members."""
    if sp.split:
        return outline_region([polys[r] for r in sp.outline])
    placed = [r for r in sp.members if polys[r]]
    return derive_region(placed, polys, link_gap) if len(placed) >= 2 else None


def build_state(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> PartState:
    lay = _layout(static, placement, intent, ctx)
    ctx, pose, polys, boxes, link_gap = lay.ctx, lay.pose, lay.polys, lay.boxes, lay.link_gap
    tol_ref, tol, min_net, active = lay.tol_ref, lay.tol, lay.min_net, lay.active
    specs, regions, net_pads = lay.specs, lay.regions, lay.net_pads
    fps = static.footprints
    frozen = _frozen_copper(routing)
    used_nets = sorted({n for sp in specs for n in sp.foreign})
    dynamic: set[str] = set(used_nets)
    segs: dict[str, tuple[Seg, ...]] = {}
    for n in used_nets:
        if ctx.copper is not None and n in frozen and ctx.copper.net(n).routing_state() == "fully_connected":
            segs[n] = tuple(frozen[n])
            dynamic.discard(n)
        else:
            segs[n] = _net_segs(n, net_pads[n], fps, pose, {})

    intr: list[dict[int, int]] = []
    netin: list[dict[str, int]] = []
    for sp, reg in zip(specs, regions, strict=True):
        di: dict[int, int] = {}
        dn: dict[str, int] = {}
        if reg is not None:
            for r in sp.eligible:
                d = depth_in(polys[r], reg, boxes[r])
                if d > 0:
                    di[r] = d
            for n in sp.foreign:
                ln = length_in(segs[n], reg)
                if ln > min_net:
                    dn[n] = ln
        intr.append(di)
        netin.append(dn)
    tol_refs: dict[int, Limit] = {}
    tol_row: dict[int, int] = {}
    for sp in specs:
        for r in sp.boundary:
            if r in tol_refs:
                continue
            ref = ctx.limit_for("boundary_tol_mm", PARAMS, (part_key(fps[r]),))
            tol_refs[r] = ref
            if mm_to_nm(float(ref.value)) != tol:
                tol_row[r] = mm_to_nm(float(ref.value))
    state = PartState(
        active,
        tuple(specs),
        pose,
        polys,
        boxes,
        tuple(regions),
        segs,
        frozenset(dynamic),
        net_pads,
        lay.row_nets,
        tuple(intr),
        tuple(netin),
        {},
        fps,
        tuple(fp.key for fp in fps),
        tuple(fp.ref for fp in fps),
        tuple(bool(v) for v in placement.locked.tolist()),
        static.origin,
        ctx.weight,
        courtyard_l0(static),
        tol,
        min_net,
        link_gap,
        tol_row,
        tol_refs,
        tol_ref,
    )
    bd = _boundary(state, state.regions, state.polys, None, set(), {})
    return _replace(state, bdist=bd)


# --------------------------------------------------------------------------- exports for the router


Relation = Literal["own", "crossing", "foreign", "none"]
"""How a net stands to a partition: every pin on a member or boundary part (own), some pins there and some
elsewhere (crossing), PART-AD's foreign nets (foreign), or none of these (no zone)."""


@dataclass(frozen=True, slots=True)
class ZoneCost:
    """The numbers of the ``net:`` finding's cost: stretches of at most ``min_net_nm`` are ignored and the
    cost of a longer one is ``net_cost(length, l0)``."""

    min_net_nm: int
    l0: int


def length_cost(length: int, l0: int) -> float:
    """The length part of every PART-AD cost: ``length / L0`` (0 when the board has no size constant)."""
    return length / l0 if l0 > 0 else 0.0


def net_cost(length: int, l0: int) -> float:
    """Cost of a foreign net whose connection runs ``length`` nm inside a region (``1 + length / L0``); an
    intruder's depth costs the same. The placer's ``delta_cost`` adds the same two parts, ``1`` per item in
    ``count`` and ``length_cost`` in ``depth``, so it cannot drift from this one."""
    return 1.0 + length_cost(length, l0)


def zone_regions(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[tuple[Spec, Region | None], ...]:
    """Each approved analog / digital partition (ordered by id) with the region PART-AD judges it by
    (``None`` when it has none), as the rule itself builds them."""
    lay = _layout(static, placement, intent, ctx)
    return tuple(zip(lay.specs, lay.regions, strict=True))


def foreign_nets(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> dict[str, tuple[str, ...]]:
    """Per partition id, the nets foreign to it (sorted), PART-AD's own list."""
    lay = _layout(static, placement, intent, ctx)
    return {sp.pid: sp.foreign for sp in lay.specs}


def zone_layout(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> ZoneLayout:
    """The partitions, regions and routable nets as the rule reads them (``ctx`` should be PART-AD's: its
    parameters and per-instance values are read from it, and its unknowns are the rule's)."""
    return _layout(static, placement, intent, ctx)


def copper_segments(routing: Routing) -> dict[str, list[Seg]]:
    """Per net, the centreline segments of its tracks and arcs (arcs flattened) the ``net:`` finding reads."""
    return _frozen_copper(routing)


def net_relations(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> dict[str, dict[str, Relation]]:
    """Per partition id, the relation of every routable net to it (nets in sorted order)."""
    return relations_of(_layout(static, placement, intent, ctx))


def relations_of(lay: ZoneLayout) -> dict[str, dict[str, Relation]]:
    """``net_relations`` of a layout already built."""
    out: dict[str, dict[str, Relation]] = {}
    for sp in lay.specs:
        rel: dict[str, Relation] = {}
        own_rows = sp.member_set | frozenset(sp.boundary)
        for n in sorted(lay.net_rows):
            rows = lay.net_rows[n]
            if n in sp.foreign_set:
                rel[n] = "foreign"
            elif not any(r in own_rows for r in rows):
                rel[n] = "none"
            elif all(r in own_rows for r in rows):
                rel[n] = "own"
            else:
                rel[n] = "crossing"
        out[sp.pid] = rel
    return out


def mst_inside(static: BoardStatic, lay: ZoneLayout) -> dict[str, dict[str, int]]:
    """Per partition id (those with a region), the length in nm of the pad MST of each foreign net inside the
    region where it is longer than ``min_net_inside_mm``: what the ``net:`` finding costs while the net has
    no copper (constant while routing)."""
    fps = static.footprints
    out: dict[str, dict[str, int]] = {}
    for sp, reg in zip(lay.specs, lay.regions, strict=True):
        found: dict[str, int] = {}
        if reg is not None:
            for n in sp.foreign:
                ln = length_in(_net_segs(n, lay.net_pads[n], fps, lay.pose, {}), reg)
                if ln > lay.min_net:
                    found[n] = ln
        out[sp.pid] = found
    return out


def zone_cost(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> ZoneCost:
    """The ``min_net_inside_mm`` threshold (nm) and the board's size constant of the ``net:`` cost."""
    ctx = with_overrides(ctx, static, intent, PARAMS)
    return ZoneCost(mm_to_nm(float(ctx.param("min_net_inside_mm", PARAMS))), courtyard_l0(static))


def _replace(s: PartState, **kw: Any) -> PartState:
    vals = {f: getattr(s, f) for f in s.__dataclass_fields__}
    vals.update(kw)
    vals["last"] = []
    vals["sums"] = []
    return PartState(**vals)


def _boundary(
    s: PartState,
    regions: Sequence[Region | None],
    polys: Sequence[Sequence[Polygon]],
    moved: set[int] | None,
    changed: set[int],
    old: Mapping[tuple[int, int], int],
) -> dict[tuple[int, int], int]:
    """Boundary distances of every boundary part (``moved`` None), or ``old`` with those recomputed that
    the move can change: the part moved, or its own or an opposite region is in ``changed``."""
    out: dict[tuple[int, int], int] = dict(old)
    for i, sp in enumerate(s.specs):
        own = regions[i]
        others = [regions[j] for j in sp.opposite if regions[j] is not None]
        all_rows = moved is None or i in changed or any(j in changed for j in sp.opposite)
        for r in sp.boundary:
            if not all_rows and moved is not None and r not in moved:
                continue
            out.pop((i, r), None)
            if own is None or not polys[r]:
                continue
            out[(i, r)] = boundary_gap(polys[r], own, [o for o in others if o is not None])
    return out


def _evaluate(s: PartState, move: Move) -> PartState:
    """The state after ``move``. A search asks for one move several times (cost, shaping, apply), so the
    last answer is kept."""
    if s.last and s.last[0][0] == move:
        return s.last[0][1]
    nxt = _moved(s, move)
    s.last[:] = [(move, nxt)]
    return nxt


def _moved(s: PartState, move: Move) -> PartState:
    """``_evaluate`` without the cache: hulls only of the partitions whose region the moved parts shape,
    and a partition whose hulls come out as before is updated like one the move does not touch."""
    pose = list(s.pose)
    polys = list(s.polys)
    boxes = list(s.boxes)
    centres: dict[int, tuple[Point, ...]] = {}
    for k, r in enumerate(move.rows):
        pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        polys[r] = cy_polys(s.fps[r], pose[r])
        boxes[r] = _boxes(polys[r])
        centres[r] = pad_centres(s.fps[r], pose[r])
    moved = set(move.rows)
    regions = list(s.regions)
    changed: set[int] = set()
    for i, sp in enumerate(s.specs):
        if sp.fixed is None and moved & sp.outline_set:
            new = _derived(sp, polys, s.link_gap)
            if new is not regions[i]:  # equal hulls give the same object
                regions[i] = new
                changed.add(i)
    moved_nets = {n for r in moved for n in s.row_nets.get(r, ()) if n in s.dynamic}
    segs = dict(s.segs)
    for n in moved_nets:
        segs[n] = _net_segs(n, s.net_pads[n], s.fps, pose, centres)
    intr = list(s.intr)
    netin = list(s.netin)
    for i, sp in enumerate(s.specs):
        reg = regions[i]
        if i in changed:
            rows: Sequence[int] = sp.eligible
            nets: Sequence[str] = sp.foreign
            di: dict[int, int] = {}
            dn: dict[str, int] = {}
        else:
            rows = [r for r in move.rows if r in sp.eligible_set]
            nets = sorted(n for n in moved_nets if n in sp.foreign_set)
            if not rows and not nets:
                continue
            di, dn = dict(s.intr[i]), dict(s.netin[i])
            for r in rows:
                di.pop(r, None)
            for n in nets:
                dn.pop(n, None)
        if reg is not None:
            for r in rows:
                d = depth_in(polys[r], reg, boxes[r])
                if d > 0:
                    di[r] = d
            for n in nets:
                ln = length_in(segs[n], reg)
                if ln > s.min_net:
                    dn[n] = ln
        intr[i], netin[i] = di, dn
    bd = _boundary(s, regions, polys, moved, changed, s.bdist)
    return _replace(
        s,
        pose=tuple(pose),
        polys=tuple(polys),
        boxes=tuple(boxes),
        regions=tuple(regions),
        segs=segs,
        intr=tuple(intr),
        netin=tuple(netin),
        bdist=bd,
    )


def _soft(s: PartState, t: tuple[int, int, int, int]) -> float:
    count, depth, excess, _ = t
    return count + length_cost(depth, s.l0) + (excess / s.tol if not s.tol_row else 0.0)


def _sums(s: PartState) -> _Sums:
    if s.sums:
        return s.sums[0]
    count = tuple(len(a) + len(b) for a, b in zip(s.intr, s.netin, strict=True))
    depth = tuple(sum(a.values()) + sum(b.values()) for a, b in zip(s.intr, s.netin, strict=True))
    ex = [0] * len(s.specs)
    for (i, r), d in s.bdist.items():
        ex[i] += max(0, d - s.tol_of(r))
    out = _Sums(count, depth, tuple(ex), s.normalised[0] if s.tol_row else 0.0)
    s.sums[:] = [out]
    return out


def _bound(s: PartState, move: Move) -> float:
    """Lower bound of ``delta_cost`` (weighted). A move changes only these terms, each >= 0, and new terms
    only add: for a partition whose hull may change (no fixed region, a moved row among ``outline``) all of
    its intrusion, net and boundary terms and the boundary terms of the partitions it is opposite to; for
    every other partition the terms of the moved rows and of their dynamic nets. The integer deltas are
    then at least minus those sums, and the float operations of ``delta_cost`` are monotone, so the result
    is not above the exact value, bit for bit."""
    sm = _sums(s)
    moved = set(move.rows)
    specs = s.specs
    hull = [i for i, sp in enumerate(specs) if sp.fixed is None and not moved.isdisjoint(sp.outline_set)]
    hull_set = set(hull)
    wide = set(hull)
    for j, sp in enumerate(specs):
        if hull_set and not hull_set.isdisjoint(sp.opposite):
            wide.add(j)
    nets = {n for r in moved for n in s.row_nets.get(r, ()) if n in s.dynamic}
    count = depth = excess = 0
    for i in range(len(specs)):
        if i in hull_set:
            count += sm.count[i]
            depth += sm.depth[i]
        else:
            intr, netin = s.intr[i], s.netin[i]
            for r in moved:
                d = intr.get(r)
                if d is not None:
                    count += 1
                    depth += d
            for n in nets:
                d = netin.get(n)
                if d is not None:
                    count += 1
                    depth += d
        if i in wide:
            excess += sm.excess[i]
        else:
            for r in moved:
                d = s.bdist.get((i, r))
                if d is not None:
                    excess += max(0, d - s.tol_of(r))
    lb = _soft(s, (-count, -depth, -excess, 0))
    if s.tol_row:
        keep = [
            max(0, d - s.tol_of(r)) / s.tol_of(r)
            for (i, r), d in s.bdist.items()
            if i not in wide and r not in moved
        ]
        lb += math.fsum(keep) - sm.norm
    return s.weight * lb


class PartAd:
    id = "PART-AD"
    tier: Tier = "SOFT"
    version = 3
    default_priority: Priority | None = Priority.P1
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = build_state(static, placement, routing, intent, ctx)
        if not s.active:
            ctx.not_applicable("no analog partition in the approved intent")
            return []
        ox, oy = s.origin
        grid, grid_at = placement_grid(static, intent)

        def way_out(r: int, reg: Region) -> tuple[int, int]:
            return escape(s.polys[r], reg, (s.pose[r][0], s.pose[r][1]), grid, grid_at)

        out: list[Violation] = []
        for i, sp in enumerate(s.specs):
            reg = s.regions[i]
            if reg is None:
                continue
            for r in sorted(s.intr[i], key=lambda q: s.keys[q]):
                d = s.intr[i][r]
                part_kind = next((o.kind for o in s.specs if r in o.member_set), "unassigned")
                dx, dy = way_out(r, reg)
                out.append(
                    Violation(
                        self.id,
                        (s.keys[r],),
                        (s.refs[r],),
                        f"intruder:{sp.pid}",
                        d,
                        0,
                        "mm",
                        (s.pose[r][0], s.pose[r][1]),
                        cost=net_cost(d, s.l0),
                        side="bottom" if s.pose[r][3] else "top",
                        extra={
                            "kind": "intruder",
                            "partition": sp.pid,
                            "region_kind": sp.kind,
                            "part_kind": part_kind,
                            "locked": s.locked[r],
                            "dx": dx,
                            "dy": dy,
                        },
                    )
                )
            for n in sorted(s.netin[i]):
                length = s.netin[i][n]
                inside = [(sg, _seg_inside(sg, reg)) for sg in s.segs[n]]
                inside = [(sg, v) for sg, v in inside if v > 0]
                rows = sorted(
                    {r for sg, _ in inside for r in sg[4:6] if r >= 0} or set(_pin_rows(s, n)),
                    key=lambda q: s.keys[q],
                )
                first = max(inside, key=lambda it: it[1])[0] if inside else s.segs[n][0]
                held: list[dict[str, Any]] = []
                shapes: list[str] = []
                for r in _rows_inside(s, n, reg):
                    if r in sp.outline_set:  # it shapes the outline: moving it moves the outline too
                        shapes.append(s.refs[r])
                        continue
                    hx, hy = way_out(r, reg)
                    entry = {"ref": s.refs[r], "locked": s.locked[r], "dx": hx, "dy": hy}
                    held.append({**entry, "intruder": r in s.intr[i]})
                out.append(
                    Violation(
                        self.id,
                        tuple(s.keys[r] for r in rows),
                        tuple(s.refs[r] for r in rows),
                        f"net:{n}:{sp.pid}",
                        length,
                        0,
                        "mm",
                        ((first[0] + first[2]) // 2, (first[1] + first[3]) // 2),
                        cost=net_cost(length, s.l0),
                        nets=(n,),
                        extra={
                            "kind": "net",
                            "partition": sp.pid,
                            "region_kind": sp.kind,
                            "routed": n not in s.dynamic,
                            "inside": held,
                            "shapes": shapes,
                        },
                    )
                )
            for r in sp.boundary:
                d = s.bdist.get((i, r))
                tol = s.tol_of(r)
                if d is None or d <= tol:
                    continue
                tx, ty = nearest_on_outline((s.pose[r][0], s.pose[r][1]), reg)
                out.append(
                    Violation(
                        self.id,
                        (s.keys[r],),
                        (s.refs[r],),
                        f"boundary:{sp.pid}",
                        d,
                        tol,
                        "mm",
                        (s.pose[r][0], s.pose[r][1]),
                        cost=(d - tol) / tol,
                        side="bottom" if s.pose[r][3] else "top",
                        limit_ref=s.tol_refs.get(r, s.tol_ref),
                        extra={
                            "kind": "boundary",
                            "partition": sp.pid,
                            "region_kind": sp.kind,
                            "target": [tx + ox, ty + oy],
                            "locked": s.locked[r],
                        },
                    )
                )
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the parts that could intrude, the nets that could cross and the boundary parts."""
        s = build_state(static, placement, routing, intent, ctx)
        if not s.active:
            return 0, 0
        checked = sum(
            len(sp.eligible) + len(sp.foreign) + len(sp.boundary)
            for sp, reg in zip(s.specs, s.regions, strict=True)
            if reg is not None
        )
        return checked, len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return build_state(static, placement, routing, intent, ctx)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, PartState)
        if not state.active:
            return Delta()
        nxt = _evaluate(state, move)
        before, after = state.totals, nxt.totals
        delta = _soft(state, (after[0] - before[0], after[1] - before[1], after[2] - before[2], 0))
        if state.tol_row:
            delta += nxt.normalised[0] - state.normalised[0]
        return Delta(0, 0, state.weight * delta)

    def soft_lower_bound(self, state: RuleState, move: Move) -> float | None:
        """A float not above ``delta_cost(state, move).soft``, without evaluating the move (see
        ``_bound``); None when the rule has no bound (a negative weight)."""
        assert isinstance(state, PartState)
        if not state.active:
            return 0.0
        if state.weight < 0:
            return None
        return _bound(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, PartState)
        return _evaluate(state, move) if state.active else state

    def shaping(self, state: RuleState, move: Move) -> float:
        """Change of the weighted below-tolerance gradient of the boundary parts (solver only)."""
        assert isinstance(state, PartState)
        if not state.active:
            return 0.0
        nxt = _evaluate(state, move)
        if state.tol_row:
            return state.weight * EPSILON * (nxt.normalised[1] - state.normalised[1])
        return state.weight * EPSILON * (nxt.totals[3] - state.totals[3]) / state.tol

    def shaping_total(self, state: RuleState) -> float:
        assert isinstance(state, PartState)
        if not state.active:
            return 0.0
        if state.tol_row:
            return state.weight * EPSILON * state.normalised[1]
        return state.weight * EPSILON * state.totals[3] / state.tol

    def hint(self, v: Violation) -> str:
        x = v.extra
        region = str(x.get("region_kind", "")).upper()
        ref = v.refs[0] if v.refs else ""
        mm = nm_to_mm(v.measured)
        if x.get("kind") == "intruder":
            return (
                f"{ref} ({x.get('part_kind')}) sits {mm:.1f} mm inside the {region} region "
                f"{x.get('partition')}; move it out or add it to {region}."
            )
        if x.get("kind") == "net":
            how = "its copper runs" if x.get("routed") else "its ratsnest runs"
            pid = x.get("partition")
            head = f"Net {v.nets[0]} crosses the {region} region {pid} for {mm:.1f} mm ({how} there)"
            held = list(x.get("inside") or ())
            shapes = [str(r) for r in x.get("shapes") or ()]
            if not held and not shapes:
                return f"{head}."
            parts = [head + "."]
            if held:
                refs = [str(h["ref"]) for h in held]
                locked = [str(h["ref"]) for h in held if h.get("locked")]
                names = ", ".join(refs)
                sits = "is" if len(refs) == 1 else "are"
                note = f" ({', '.join(locked)} locked: only a person moves a locked part)" if locked else ""
                what = "it a part" if len(refs) == 1 else "them parts"
                parts.append(
                    f"{names} {sits} placed inside the region and the net ends there, so no route avoids it: "
                    f"move {names} out of the region{note}, or make {what} of {pid}."
                )
            if shapes:
                names = ", ".join(shapes)
                one = len(shapes) == 1
                it = "it" if one else "them"
                parts.append(
                    f"{names} {'is' if one else 'are'} listed among the components of {pid} and "
                    f"{'shapes' if one else 'shape'} its outline, so no move clears it: list {it} as a "
                    f"boundary part of {pid}, or take {it} out of {pid}'s components or out of the other "
                    "partition."
                )
            return " ".join(parts)
        return (
            f"{ref} is {mm:.1f} mm from the {region} boundary of {x.get('partition')}; "
            f"it belongs on the boundary."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        x = v.extra
        pid = str(x.get("partition", ""))
        if x.get("kind") == "intruder":
            if x.get("locked"):
                return [FixAction("adjust_region", {"region": pid, "ref": v.refs[0]})]
            return _move_out(v.refs[0], int(x.get("dx", 0)), int(x.get("dy", 0)), pid)
        if x.get("kind") == "net":
            held = list(x.get("inside") or ())
            shapes = [str(r) for r in x.get("shapes") or ()]
            if held or shapes:
                # no route avoids a pad inside the region: the part moves (as an intruder would), unless its
                # own intruder finding already moves it or it shapes the outline (only the intent can change)
                out: list[FixAction] = []
                for h in held:
                    if h.get("intruder"):
                        continue
                    if h.get("locked"):
                        out.append(FixAction("adjust_region", {"region": pid, "ref": str(h["ref"])}))
                    else:
                        out += _move_out(str(h["ref"]), int(h["dx"]), int(h["dy"]), pid)
                out += [FixAction("adjust_region", {"region": pid, "ref": r}) for r in shapes]
                return out
            if x.get("routed"):
                return [FixAction("reroute_hint", {"net": v.nets[0]})]
            return [FixAction("run_placer", {"seed": 1})]
        if x.get("locked") or not x.get("target"):
            return []
        tx, ty = x["target"]
        return [FixAction("move_to", {"ref": v.refs[0], "x_mm": nm_to_mm(tx), "y_mm": nm_to_mm(ty)})]


def _pin_rows(s: PartState, net: str) -> tuple[int, ...]:
    return tuple(sorted({r for r, _ in s.net_pads[net]}))


def _rows_inside(s: PartState, net: str, region: Region) -> list[int]:
    """Rows with a pad of ``net`` strictly inside a hull of ``region``, in key order: the net has to enter
    the region to reach them, however it is routed."""
    found: set[int] = set()
    for r, pi in s.net_pads[net]:
        c = pad_centres(s.fps[r], s.pose[r])[pi]
        if any(ring.contains((int(c[0]), int(c[1]))) > 0 for ring in region.rings):
            found.add(r)
    return sorted(found, key=lambda q: s.keys[q])


def _move_out(ref: str, dx: int, dy: int, pid: str) -> list[FixAction]:
    """``move_out`` by the displacement found (when there is one), then ``adjust_region``."""
    out = (
        [FixAction("move_out", {"ref": ref, "dx_mm": nm_to_mm(dx), "dy_mm": nm_to_mm(dy)})]
        if dx or dy
        else []
    )
    return [*out, FixAction("adjust_region", {"region": pid, "ref": ref})]


REGISTRY.register(PartAd())
