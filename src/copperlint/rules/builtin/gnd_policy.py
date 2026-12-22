"""GND-POLICY: the ground plane follows the ground policy declared for a partition.

Input: the approved ``partitions`` entries (any kind). Each declares ``ground_policy`` and has a region: its
``region_mm`` polygon or, when that is absent, the convex hull of the courtyards of its ``components`` (the
``boundary_components`` are not part of the hull). Without such an entry the rule is not applicable.

Ground nets are the nets of the approved ``ground_domains`` when there are any, else the nets the facts call
ground. A plane layer is a copper layer on which the ground fill covers at least ``min_plane_share`` of the
board outline. A layer whose ground zone is hatched or has no fill is unknown ("ask the user to refill"),
never clean and never a finding; zones are never refilled here.

The rule walks the region boundary (only where it lies inside the board outline) at ``sample_mm`` and takes an
inner and an outer probe point ``probe_mm`` either side of it along the edge normal. The boundary inside a
``boundary_components`` courtyard grown by ``bridge_margin_mm`` is a bridge window. The ends of every run of
samples are refined to 1 nm, so a run length is exact; a feature shorter than ``sample_mm`` that falls between
two samples can be missed.

* ``split_at_boundary``, check ``bridged``: per plane layer, the length of boundary outside the bridge windows
  where ground copper crosses it (both probes in the same ground island and the straight line between them
  inside that island). One finding per layer when the summed length exceeds ``max_bridge_mm``. Different
  ground nets are different islands, so they are never bridged.
* ``solid_partitioned``, check ``split``: per plane layer, the ground islands that hold at least
  ``min_cover_share`` of the inner probes and the ones that hold at least that share of the outer probes. When
  both sets are filled and share no island, the plane under the region is a separate piece.
* ``solid_partitioned``, check ``gap``: runs of boundary, outside the bridge windows, where neither probe is
  in ground fill (a slot along the boundary), longer than ``max_gap_mm``; one finding per run.

Cost is the length over the board's size constant. Routed-only: placement moves do not move copper.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final, cast

import numpy as np

from copperlint.copper import CopperModel
from copperlint.copper.kernels import Pt, Ring, isqrt_round, point_segment_dist2, segment_polygon_intervals
from copperlint.core.model import BoardStatic, Footprint, Placement, Polygon, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    FixAction,
    Limit,
    Param,
    Priority,
    RuleContext,
    Tier,
    Violation,
)
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._mixed import GroundDomain, read_ground_domains
from copperlint.rules.builtin._prox import facts_nets, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import Pose, convex_hull, courtyard_l0, poses
from copperlint.rules.builtin.part_ad import Region, cy_polys, make_region, partition_entries
from copperlint.rules.params import with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID: Final = "GND-POLICY"
POLICIES: Final = ("split_at_boundary", "solid_partitioned")

PARAMS: Mapping[str, Param] = {
    "sample_mm": Param(
        0.25,
        "mm",
        "(heuristic) spacing of the boundary samples; run ends are refined to 1 nm, a feature shorter than "
        "this that falls between two samples can be missed",
        minimum=0.01,
    ),
    "probe_mm": Param(
        0.5,
        "mm",
        "(heuristic) distance of the inner and outer probe from the region boundary, beyond a typical "
        "clearance gap so that a slot on the boundary is seen",
        minimum=0.01,
    ),
    "bridge_margin_mm": Param(
        1.0,
        "mm",
        "(heuristic) a boundary component's courtyard grown by this is where the planes may meet",
        minimum=0.0,
    ),
    "max_bridge_mm": Param(
        0.5,
        "mm",
        "(heuristic) ground copper may cross the boundary of a split_at_boundary partition over at most this "
        "length outside the bridge windows per layer",
        minimum=0.0,
        stricter="lower",
    ),
    "min_cover_share": Param(
        0.25,
        "ratio",
        "(heuristic) an island counts as covering the region (or the outside next to it) when it holds this "
        "share of the probes",
        minimum=0.0,
    ),
    "max_gap_mm": Param(
        5.0,
        "mm",
        "(heuristic) longest slot along the boundary of a solid_partitioned partition outside the bridge "
        "windows",
        minimum=0.0,
        stricter="lower",
    ),
    "min_plane_share": Param(
        0.5,
        "ratio",
        "(heuristic) a layer is a ground plane when its ground fill covers this share of the board outline "
        "(same default as RET-PATH min_ref_coverage)",
        minimum=0.0,
        stricter="higher",
    ),
}


# --------------------------------------------------------------------------- partitions


@dataclass(frozen=True, slots=True)
class _Part:
    pid: str
    policy: str
    region: Region
    windows: tuple[Polygon, ...]
    boundary_rows: tuple[int, ...]
    comp_rows: tuple[int, ...]


def _strings(e: Mapping[str, Any], key: str) -> list[str]:
    raw: Any = e.get(key)
    return [str(t) for t in cast("list[object]", raw)] if isinstance(raw, list) else []


def _rows(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    e: Mapping[str, Any],
    key: str,
    pid: str,
) -> tuple[int, ...]:
    found: list[int] = []
    for tok in _strings(e, key):
        row = resolve_token(static, intent, tok)
        if row is None:
            ctx.unknown("GND-POLICY:token", f"partition {pid}: {key} entry {tok!r} names no single part")
        elif row not in found:
            found.append(row)
    return tuple(sorted(found))


def _read_parts(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> list[_Part]:
    pose = poses(placement)
    fps = static.footprints
    ox, oy = static.origin
    out: list[_Part] = []
    seen_missing: set[int] = set()
    for e in sorted(approved(intent, "partitions"), key=lambda x: str(x.get("id"))):
        policy = e.get("ground_policy")
        if policy not in POLICIES:
            continue
        pid = str(e.get("id"))
        bound_rows = _rows(static, intent, ctx, e, "boundary_components", pid)
        comp_rows = tuple(r for r in _rows(static, intent, ctx, e, "components", pid) if r not in bound_rows)
        for r in bound_rows:
            if not (fps[r].courtyard_mount or fps[r].courtyard_opposite) and r not in seen_missing:
                seen_missing.add(r)
                ctx.unknown(
                    "GND-POLICY:courtyard_missing",
                    f"{fps[r].ref} has no courtyard; the box around its pads stands in for its bridge window",
                    (fps[r].ref,),
                    (fps[r].key,),
                )
        windows = courtyard_windows(fps, pose, bound_rows)
        raw: Any = e.get("region_mm")
        region: Region | None = None
        if isinstance(raw, list) and len(cast("list[object]", raw)) >= 3:
            pairs = cast("list[tuple[Any, Any]]", raw)
            pts = [(mm_to_nm(float(x)) - ox, mm_to_nm(float(y)) - oy) for x, y in pairs]
            region = make_region([Polygon(np.array(pts, dtype=np.int64))])
        else:
            cloud = [
                (int(a), int(b))
                for r in comp_rows
                for p in cy_polys(fps[r], pose[r])
                for a, b in p.pts.tolist()
            ]
            hull = convex_hull(cloud)
            if len(hull) >= 3:
                region = make_region([Polygon(np.array(hull, dtype=np.int64))])
        if region is None:
            ctx.unknown(
                "GND-POLICY:no_region",
                f"partition {pid}: no region_mm and no courtyard among its components; skipped",
            )
            continue
        out.append(_Part(pid, str(policy), region, windows, bound_rows, comp_rows))
    return out


# --------------------------------------------------------------------------- bridge windows (exports)

Window = tuple[tuple[int, int, int, int], Ring]
"""A bridge window: its courtyard polygon's box grown by the margin, and the polygon."""


def courtyard_windows(
    fps: Sequence[Footprint], pose: Sequence[Pose], rows: Sequence[int]
) -> tuple[Polygon, ...]:
    """The courtyards (both sides, projected) of the parts ``rows``: grown by ``bridge_margin`` they are the
    windows where the planes may meet."""
    return tuple(p for r in rows for p in cy_polys(fps[r], pose[r]))


@dataclass(frozen=True, slots=True)
class Windows:
    """The bridge windows of one partition with the margin they were grown by, so the box prefilter and the
    distance test cannot be given two different margins."""

    margin: int
    rings: tuple[Window, ...]

    def contains(self, p: Pt) -> bool:
        """Whether ``p`` is inside a boundary courtyard or within ``margin`` nm of its outline."""
        m2 = self.margin * self.margin
        for (x0, y0, x1, y1), ring in self.rings:
            if not (x0 <= p[0] <= x1 and y0 <= p[1] <= y1):
                continue
            if ring.contains(p) >= 0:
                return True
            for cx, cy, dx, dy in ring.edge_list():
                if point_segment_dist2(p, (cx, cy), (dx, dy)) <= m2:
                    return True
        return False

    def grown(self, by: int) -> Windows:
        """The same courtyards with a margin ``by`` nm larger: the margin and every box grow together."""
        return Windows(
            self.margin + by,
            tuple(((x0 - by, y0 - by, x1 + by, y1 + by), ring) for (x0, y0, x1, y1), ring in self.rings),
        )

    def box(self) -> tuple[int, int, int, int] | None:
        """The box around every window (margin included), ``None`` when there is none."""
        if not self.rings:
            return None
        return (
            min(w[0][0] for w in self.rings),
            min(w[0][1] for w in self.rings),
            max(w[0][2] for w in self.rings),
            max(w[0][3] for w in self.rings),
        )


def window_rings(polys: Sequence[Polygon], margin: int) -> Windows:
    """The bridge windows of the boundary courtyards ``polys`` for a window margin of ``margin`` nm."""
    out: list[Window] = []
    for poly in polys:
        lo, hi = poly.pts.min(axis=0), poly.pts.max(axis=0)
        box = (int(lo[0]) - margin, int(lo[1]) - margin, int(hi[0]) + margin, int(hi[1]) + margin)
        out.append((box, Ring(poly)))
    return Windows(margin, tuple(out))


def in_windows(windows: Windows, p: Pt) -> bool:
    """Whether ``p`` is inside a boundary courtyard or within the windows' margin of its outline."""
    return windows.contains(p)


def approved_policies(intent: Mapping[str, Any]) -> dict[str, str]:
    """The ``ground_policy`` of each approved partition, by id (the first approved entry of an id)."""
    out: dict[str, str] = {}
    for e in approved(intent, "partitions"):
        out.setdefault(str(e.get("id")), str(e.get("ground_policy")))
    return out


def window_rows(
    boundary: Sequence[int], kind: str, policy: str | None, domains: Sequence[GroundDomain]
) -> tuple[int, ...]:
    """The parts whose courtyards open a partition's crossing windows, sorted: its own boundary parts and, on
    a ``solid_partitioned`` partition only, the bridge parts of every ground-domain entry with a domain of
    the partition's kind (a split pour opens only at the boundary parts; without a policy no pour opens)."""
    rows = set(boundary)
    if policy == "solid_partitioned":
        for gd in domains:
            if any(role == kind for _, role in gd.roles):
                rows.update(gd.bridge_rows)
    return tuple(sorted(rows))


def bridge_margin(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> int:
    """The window margin ``bridge_margin_mm`` in nm, with the intent's overrides."""
    ctx = with_overrides(ctx, static, intent, PARAMS)
    return mm_to_nm(float(ctx.param("bridge_margin_mm", PARAMS)))


def bridge_windows(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    *,
    include_proposed: bool = False,
) -> dict[str, tuple[Polygon, ...]]:
    """Per partition id, the courtyards of the parts where a signal may cross its boundary; grown by
    ``bridge_margin`` they are the windows.

    Every partition PART-AD judges (analog / digital, approved, proposed ones too when asked) has an entry,
    whether or not it has a ground policy or a region: the parts :func:`window_rows` gives (its
    ``boundary_components``, and on a ``solid_partitioned`` partition the ``bridge.parts`` of every approved
    ``ground_domains`` entry that has a domain whose role is the partition's kind), the same windows
    PART-CROSS judges by. A partition with no such part has an empty tuple. Unknowns (a name that resolves to
    nothing, a part without courtyard) go to ``ctx``.
    """
    ctx = with_overrides(ctx, static, intent, PARAMS)
    pose = poses(placement)
    fps = static.footprints
    domains = read_ground_domains(static, intent, ctx, RULE_ID)
    out: dict[str, tuple[Polygon, ...]] = {}
    missing: set[int] = set()

    def courtyards(rows: Sequence[int]) -> tuple[Polygon, ...]:
        for r in rows:
            if not (fps[r].courtyard_mount or fps[r].courtyard_opposite) and r not in missing:
                missing.add(r)
                ctx.unknown(
                    "GND-POLICY:courtyard_missing",
                    f"{fps[r].ref} has no courtyard; the box around its pads stands in for its bridge window",
                    (fps[r].ref,),
                    (fps[r].key,),
                )
        return courtyard_windows(fps, pose, rows)

    policies = approved_policies(intent)
    for e in partition_entries(intent, include_proposed):
        pid = str(e.get("id"))
        bound = _rows(static, intent, ctx, e, "boundary_components", pid)
        out[pid] = courtyards(window_rows(bound, str(e.get("kind")), policies.get(pid), domains))
    return out


def policy_regions(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> dict[str, tuple[str, Region]]:
    """Per partition id (those with a ground policy and a region), its policy and the region this rule walks:
    ``region_mm``, else the convex hull of its components' courtyards (the outline the pour splits along)."""
    return {p.pid: (p.policy, p.region) for p in _read_parts(static, placement, intent, ctx)}


# --------------------------------------------------------------------------- boundary walk


class _Walk:
    """The region boundary as one closed path, counter-clockwise, starting at its smallest vertex.

    ``at(s)`` gives the point at arc length ``s`` (nm) and the probe offset along the outward normal.
    """

    def __init__(self, poly: Polygon, probe: int) -> None:
        pts: list[Pt] = [(int(x), int(y)) for x, y in poly.pts.tolist()]
        if pts[0] == pts[-1]:
            pts.pop()
        if (
            sum(
                pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
                for i in range(len(pts))
            )
            < 0
        ):
            pts.reverse()
        k = pts.index(min(pts))
        self.pts: list[Pt] = pts[k:] + pts[:k]
        self.ring = Ring(Polygon(np.array(self.pts, dtype=np.int64)))
        n = len(self.pts)
        self.cum: list[int] = [0]
        self.edges: list[tuple[Pt, Pt, int, tuple[int, int]]] = []
        for i in range(n):
            a, b = self.pts[i], self.pts[(i + 1) % n]
            dx, dy = b[0] - a[0], b[1] - a[1]
            ln = isqrt_round(dx * dx + dy * dy)
            off = (div_round(dy * probe, ln), div_round(-dx * probe, ln)) if ln else (0, 0)
            self.edges.append((a, b, ln, off))
            self.cum.append(self.cum[-1] + ln)
        self.length = self.cum[-1]

    def at(self, s: int) -> tuple[Pt, tuple[int, int]]:
        i = min(max(bisect_right(self.cum, s) - 1, 0), len(self.edges) - 1)
        a, b, ln, off = self.edges[i]
        if ln == 0:
            return a, off
        t = min(max(s - self.cum[i], 0), ln)
        return (a[0] + div_round((b[0] - a[0]) * t, ln), a[1] + div_round((b[1] - a[1]) * t, ln)), off


@dataclass(frozen=True, slots=True)
class _Sample:
    p: Pt
    inner: Pt
    outer: Pt
    valid: bool
    """On the board outline and with the probes on the right sides of the region."""
    window: bool


class _Boundary:
    def __init__(self, part: _Part, placement: Placement, step: int, probe: int, margin: int) -> None:
        self.walk = _Walk(part.region.hulls[0], probe)
        ol = placement.outline
        self.outer_ring = Ring(ol.outer)
        self.holes = [Ring(h) for h in ol.holes]
        self.margin = margin
        self.win = window_rings(part.windows, margin)
        n = max(1, -(-self.walk.length // step)) if self.walk.length else 1
        self.pos: list[int] = [min(k * step, self.walk.length) for k in range(n + 1)]
        self._cache: dict[int, _Sample] = {}

    def _in_window(self, p: Pt) -> bool:
        return in_windows(self.win, p)

    def sample(self, s: int) -> _Sample:
        hit = self._cache.get(s)
        if hit is not None:
            return hit
        p, (ox, oy) = self.walk.at(s)
        inner, outer = (p[0] - ox, p[1] - oy), (p[0] + ox, p[1] + oy)
        valid = self.outer_ring.contains(p) >= 0 and all(h.contains(p) <= 0 for h in self.holes)
        valid = valid and self.walk.ring.contains(inner) > 0 and self.walk.ring.contains(outer) < 0
        out = _Sample(p, inner, outer, valid, valid and self._in_window(p))
        self._cache[s] = out
        return out


# --------------------------------------------------------------------------- ground islands


@dataclass(frozen=True, slots=True)
class _Island:
    id: str
    net: str | None
    box: tuple[int, int, int, int]
    ring: Ring


def _islands(cm: CopperModel, layer: int, nets: frozenset[str]) -> list[_Island]:
    out: list[_Island] = []
    for i in cm.plane_islands(layer, nets):
        out.append(_Island(i.id, i.net, i.ring.bbox, i.ring))
    return out


def _island_at(islands: Sequence[_Island], p: Pt) -> _Island | None:
    for isl in islands:
        x0, y0, x1, y1 = isl.box
        if x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and isl.ring.contains(p) >= 0:
            return isl
    return None


def _crosses(isl: _Island, a: Pt, b: Pt) -> bool:
    """The whole segment ``a b`` lies inside the island."""
    return any(t0 == 0 and t1 == 1 for t0, t1 in segment_polygon_intervals(a, b, isl.ring))


@dataclass(frozen=True, slots=True)
class _Run:
    s0: int
    s1: int
    p0: Pt

    @property
    def length(self) -> int:
        return self.s1 - self.s0


def _runs(bd: _Boundary, pred: Callable[[int], bool]) -> list[_Run]:
    """Runs of the boundary where ``pred(s)`` holds; sample flags, then both ends refined to 1 nm."""
    pos = bd.pos
    flags = [pred(s) for s in pos]
    raw: list[tuple[int, int]] = []
    k = 0
    while k < len(pos):
        if not flags[k]:
            k += 1
            continue
        j = k
        while j + 1 < len(pos) and flags[j + 1]:
            j += 1
        s0, s1 = pos[k], pos[j]
        if k > 0:
            lo, hi = pos[k - 1], pos[k]  # pred(lo) False, pred(hi) True
            while hi - lo > 1:
                mid = (lo + hi) // 2
                lo, hi = (lo, mid) if pred(mid) else (mid, hi)
            s0 = hi
        if j + 1 < len(pos):
            lo, hi = pos[j], pos[j + 1]  # pred(lo) True, pred(hi) False
            while hi - lo > 1:
                mid = (lo + hi) // 2
                lo, hi = (mid, hi) if pred(mid) else (lo, mid)
            s1 = lo
        raw.append((s0, s1))
        k = j + 1
    total = bd.walk.length
    if len(raw) >= 2 and raw[0][0] == 0 and raw[-1][1] == total:
        first, last = raw[0], raw[-1]
        raw = [(last[0], total + first[1]), *raw[1:-1]]
    return [_Run(a, b, bd.walk.at(a % total if total else 0)[0]) for a, b in raw]


# --------------------------------------------------------------------------- rule


def _ground_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> frozenset[str]:
    domains = read_ground_domains(static, intent, ctx, RULE_ID)
    if domains:
        return frozenset(n for d in domains for n in d.nets())
    kinds = facts_nets(ctx.facts)
    return frozenset(n for n, k in kinds.items() if k == "ground" and n in static.net_index)


class GndPolicy(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"zones"})
    invariants = frozenset({"translation", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        return self._analyse(static, placement, routing, intent, ctx)[0]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances: partitions times plane layers judged; fired: those with a finding."""
        _, judged = self._analyse(static, placement, routing, intent, ctx)
        fired = {(str(v.extra["partition"]), str(v.extra["layer"])) for v in violations}
        return judged, len(fired)

    def _analyse(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> tuple[list[Violation], int]:
        outer = ctx
        ctx = with_overrides(ctx, static, intent, PARAMS)
        parts = _read_parts(static, placement, intent, ctx)
        has_entry = any(e.get("ground_policy") in POLICIES for e in approved(intent, "partitions"))
        if not has_entry:
            outer.not_applicable("no approved partition declares a ground policy")
            return [], 0
        if not parts:
            return [], 0
        ground = _ground_nets(static, intent, ctx)
        if not ground:
            ctx.unknown("GND-POLICY:no_ground_net", "no ground net is known from the facts or ground_domains")
            return [], 0
        cm: CopperModel = (
            ctx.copper
            if isinstance(ctx.copper, CopperModel)
            else CopperModel(static, placement, routing, plane_nets=ground)
        )
        min_share = Fraction(str(float(ctx.param("min_plane_share", PARAMS))))
        layers: list[int] = []
        unknown_layers: list[int] = []
        for layer in range(len(cm.layers)):
            if cm.ref_unknown(layer, ground):
                unknown_layers.append(layer)
            elif cm.plane_coverage(layer, ground) >= min_share:
                layers.append(layer)
        for layer in unknown_layers:
            ctx.unknown(
                "GND-POLICY:ref_unknown",
                f"{cm.layers[layer]}: plane zone is hatched or has no fill; "
                "ask the user to refill it in KiCad",
            )
        if not layers:
            if not unknown_layers:
                ctx.unknown(
                    "GND-POLICY:no_plane_layer",
                    f"no copper layer holds ground fill over {float(min_share):.0%} of the board; not judged",
                )
            return [], 0
        step = mm_to_nm(float(ctx.param("sample_mm", PARAMS)))
        probe = mm_to_nm(float(ctx.param("probe_mm", PARAMS)))
        margin = mm_to_nm(float(ctx.param("bridge_margin_mm", PARAMS)))
        cover = float(ctx.param("min_cover_share", PARAMS))
        bridge_ref = ctx.limit_for("max_bridge_mm", PARAMS)
        gap_ref = ctx.limit_for("max_gap_mm", PARAMS)
        l0 = max(courtyard_l0(static, placement.outline), 1)
        islands = {layer: _islands(cm, layer, ground) for layer in layers}
        found: list[Violation] = []
        fps = static.footprints
        for part in parts:
            bd = _Boundary(part, placement, step, probe, margin)
            ids = tuple(fps[r].key for r in part.boundary_rows)
            refs = tuple(fps[r].ref for r in part.boundary_rows)
            order = sorted(range(len(ids)), key=lambda i: ids[i])
            ids, refs = tuple(ids[i] for i in order), tuple(refs[i] for i in order)
            for layer in layers:
                isl = islands[layer]
                if part.policy == "split_at_boundary":
                    found.extend(self._bridged(cm, part, bd, layer, isl, ids, refs, bridge_ref, l0))
                else:
                    found.extend(self._split(cm, part, bd, layer, isl, ids, refs, cover, l0))
                    found.extend(self._gap(cm, part, bd, layer, isl, ids, refs, gap_ref, l0))
        found.sort(key=lambda v: (v.discriminator, v.ids))
        return found, len(parts) * len(layers)

    # -- checks -------------------------------------------------------------------------------

    def _bridged(
        self,
        cm: CopperModel,
        part: _Part,
        bd: _Boundary,
        layer: int,
        isl: Sequence[_Island],
        ids: tuple[str, ...],
        refs: tuple[str, ...],
        ref: Limit,
        l0: int,
    ) -> list[Violation]:
        def pred(s: int) -> bool:
            sm = bd.sample(s)
            if not sm.valid or sm.window:
                return False
            a = _island_at(isl, sm.inner)
            return a is not None and a is _island_at(isl, sm.outer) and _crosses(a, sm.inner, sm.outer)

        runs = _runs(bd, pred)
        total = sum(r.length for r in runs)
        limit = mm_to_nm(float(ref.value))
        if total <= limit:
            return []
        return [
            self._violation(
                cm, part, layer, "bridged", "0", ids, refs, total, limit, runs[0].p0, total, l0, ref,
                {"runs": len(runs), "length": total},
            )
        ]  # fmt: skip

    def _split(
        self,
        cm: CopperModel,
        part: _Part,
        bd: _Boundary,
        layer: int,
        isl: Sequence[_Island],
        ids: tuple[str, ...],
        refs: tuple[str, ...],
        share: float,
        l0: int,
    ) -> list[Violation]:
        inner: Counter[str] = Counter()
        outer: Counter[str] = Counter()
        first: Pt | None = None
        n = 0
        for s in bd.pos:
            sm = bd.sample(s)
            if not sm.valid:
                continue
            n += 1
            first = first or sm.p
            a, b = _island_at(isl, sm.inner), _island_at(isl, sm.outer)
            if a is not None:
                inner[a.id] += 1
            if b is not None:
                outer[b.id] += 1
        if n == 0 or first is None:
            return []
        ins = {k for k, c in inner.items() if c >= share * n}
        outs = {k for k, c in outer.items() if c >= share * n}
        if not ins or not outs or ins & outs:
            return []
        length = n * (bd.pos[1] - bd.pos[0] if len(bd.pos) > 1 else 0)
        return [
            self._violation(
                cm, part, layer, "split", "0", ids, refs, length, None, first, length, l0, None,
                {"inner": sorted(ins), "outer": sorted(outs)},
            )
        ]  # fmt: skip

    def _gap(
        self,
        cm: CopperModel,
        part: _Part,
        bd: _Boundary,
        layer: int,
        isl: Sequence[_Island],
        ids: tuple[str, ...],
        refs: tuple[str, ...],
        ref: Limit,
        l0: int,
    ) -> list[Violation]:
        def pred(s: int) -> bool:
            sm = bd.sample(s)
            if not sm.valid or sm.window:
                return False
            return _island_at(isl, sm.inner) is None and _island_at(isl, sm.outer) is None

        limit = mm_to_nm(float(ref.value))
        out: list[Violation] = []
        for k, run in enumerate(r for r in _runs(bd, pred) if r.length > limit):
            out.append(
                self._violation(
                    cm, part, layer, "gap", str(k), ids, refs, run.length, limit, run.p0, run.length, l0, ref,
                    {"length": run.length},
                )
            )  # fmt: skip
        return out

    def _violation(
        self,
        cm: CopperModel,
        part: _Part,
        layer: int,
        check: str,
        ordinal: str,
        ids: tuple[str, ...],
        refs: tuple[str, ...],
        measured: int,
        limit: int | None,
        at: Pt,
        length: int,
        l0: int,
        limit_ref: Limit | None,
        extra: Mapping[str, Any],
    ) -> Violation:
        name = cm.layers[layer]
        return Violation(
            RULE_ID,
            ids,
            refs,
            f"{part.pid}|{name}|{check}|{ordinal}",
            measured,
            limit,
            "mm",
            at,
            cost=float(Fraction(length, l0)),
            side="top" if name == "F.Cu" else "bottom" if name == "B.Cu" else None,
            limit_ref=limit_ref,
            extra={"partition": part.pid, "policy": part.policy, "layer": name, "check": check, **extra},
        )

    # -- text ---------------------------------------------------------------------------------

    def hint(self, v: Violation) -> str:
        x, y = v.at
        e = v.extra
        where = f"{e['layer']} near ({nm_to_mm(x):.2f}, {nm_to_mm(y):.2f})"
        part = e["partition"]
        if e["check"] == "bridged":
            return (
                f"Ground copper on {e['layer']} crosses the boundary of partition {part} over "
                f"{fmt_mm(v.measured)} mm in {e['runs']} place(s), first near ({nm_to_mm(x):.2f}, "
                f"{nm_to_mm(y):.2f}); the policy is split at the boundary: cut the plane with a slot or "
                "keepout along the boundary, leaving it only under the boundary parts."
            )
        if e["check"] == "split":
            return (
                f"The ground plane under {part} on {e['layer']} is a separate piece from the plane "
                "around it; "
                "the policy is a solid plane: join the pieces or refill the zone."
            )
        return (
            f"The ground plane has a slot of {fmt_mm(v.measured)} mm along the boundary of {part} "
            f"at {where}; "
            "the policy is a solid plane: close the slot or move the tracks that cut it."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(GndPolicy())
