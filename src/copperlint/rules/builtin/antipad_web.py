"""ANTIPAD-WEB: the copper web between two neighbouring antipads in a reference plane is thin or gone.

Vias and plated through-hole pins that cross a plane layer without connecting to it leave a hole (antipad) in
the fill. Where two such holes are close, the plane copper between them is a web; when the web is thin or
the holes have merged, the plane turns into a sieve or a slot and the return current of the fast nets above
and below it detours. RET-PATH judges the void under a track; this rule judges the web between holes before
they cut the path.

Holes are read from the filled plane polygons as they are stored (never refilled). Two holes are neighbours
when no third hole is closer to both (relative neighbourhood) and their centres are at most ``pair_max_mm``
apart. The web is the length of the plane copper on the straight line between the centres, in the stretch
that holds the midpoint; zero when the midpoint is not copper. A pair is judged when one hole belongs to a
scope net, or the midpoint lies within ``reach_mm`` of a scope net track on an adjacent layer. Scope is the
classified fast nets of RET-VIA; unlike RET-PATH, an approved ``net_signals`` edge record does not add nets
here. Holes of one net at the same centre (two stacked drills, a via in a through-hole pin) are one hole
since version 2: one antipad, so a web next to it is judged once and a merged row counts it once. The kept
hole is a pin before a via, then the lowest id; its size is the largest of the stack. Holes of different nets
at the same centre stay two (a short, which other checks report): there the line between them is taken along
+x and the web is read through the shared centre, so it comes out as 0 (judged as a merged pair) or the pair
is not cleared or is a plane gap and is not reported. Placement moves do not move copper: ``delta_cost`` is
zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Final

from copperlint.copper import CopperModel, GridIndex
from copperlint.copper.kernels import Pt, idist, segment_polygon_intervals, segment_segment_dist2
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "ANTIPAD-WEB"
HALF_MAX: Final = mm_to_nm(1.0)
"""Upper bound of a track half width when looking for tracks near a line."""
CONNECT_NM: Final = mm_to_nm(1.0)
"""A hole whose own net has plane copper this close to its edge is connected, not an antipad."""

PARAMS: Mapping[str, Param] = {
    "min_web_mm": Param(
        0.15,
        "mm",
        "(heuristic) no authoritative number found; 0.10 to 0.15 mm is the width a fab can still bridge, the "
        "owner or the fab sets the real value per net",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="higher",
    ),
    "reach_mm": Param(
        0.5,
        "mm",
        "(heuristic) a web counts for the return path of a scope net when a track of it on an adjacent layer "
        "passes within this distance of the middle of the line between the two holes (a track that only ends "
        "at a hole does not)",
        minimum=0.0,
    ),
    "pair_max_mm": Param(
        4.0,
        "mm",
        "(heuristic) holes further apart than this centre to centre are not neighbours",
        minimum=0.1,
    ),
    "max_merged_holes": Param(
        3,
        "count",
        "(heuristic) candidate note: no void line longer than 3 vias in a row; holes whose webs are below "
        "the minimum form a slot, reported once when it joins more holes than this (a single merged pair is "
        "not reported, a thin but open web always is)",
        minimum=1,
    ),
    "min_ref_coverage": Param(
        0.5,
        "ratio",
        "provisional default, as RET-PATH: a layer is a plane only if its plane pours cover at least this "
        "share of the board outline area",
        minimum=0.0,
    ),
    "scope": Param(
        "classified",
        "text",
        "provisional default: classified = nets of an approved class of kind high_speed or clock, nets with "
        "a fast-signal name (clock, SPI, converter, USB, Ethernet, MIPI, SD/QSPI, LVDS, HDMI, PCIe, SATA), "
        "and differential pair candidates where one net has a fast name or class "
        "(the same scope as RET-VIA); "
        "nets the intent marks as slow analog are skipped unless a class opts them in; "
        "all_signals adds every signal net",
        choices=("classified", "all_signals"),
    ),
}


@dataclass(frozen=True, slots=True)
class _Hole:
    id: str
    at: Pt
    net: str | None
    kind: str
    """``via`` or ``pad``."""
    r: int = 0
    """Half the size of the copper that crosses the plane (via diameter, pad extent)."""
    fp: int | None = None


@dataclass(frozen=True, slots=True)
class _Pair:
    layer: str
    a: _Hole
    b: _Hole
    dist: int
    web: int
    mid: Pt
    nets: tuple[str, ...]
    limit: Limit


@dataclass(frozen=True, slots=True)
class _Cluster:
    layer: str
    holes: tuple[_Hole, ...]
    web: int
    """The thinnest web between two of its holes."""
    mid: Pt
    nets: tuple[str, ...]
    limit: Limit


@dataclass(frozen=True, slots=True)
class _Analysis:
    pairs: tuple[_Pair, ...]
    clusters: tuple[_Cluster, ...]
    judged: int


def _clusters(linked: Sequence[_Pair], most: int) -> tuple[list[_Pair], list[_Cluster]]:
    """Split the pairs whose web is below the limit into standalone thin pairs and clusters of more than
    ``most`` holes that all touch through such pairs on one layer."""
    parent: dict[tuple[str, str], tuple[str, str]] = {}

    def find(x: tuple[str, str]) -> tuple[str, str]:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for p in linked:
        ra, rb = find((p.layer, p.a.id)), find((p.layer, p.b.id))
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[tuple[str, str], list[_Pair]] = defaultdict(list)
    for p in linked:
        groups[find((p.layer, p.a.id))].append(p)
    thin: list[_Pair] = []
    clusters: list[_Cluster] = []
    for key in sorted(groups):
        ps = groups[key]
        holes = {h.id: h for p in ps for h in (p.a, p.b)}
        if len(holes) <= most:
            thin.extend(p for p in ps if p.web > 0)
            continue
        ordered = tuple(holes[i] for i in sorted(holes))
        nets = tuple(sorted({n for p in ps for n in p.nets}))
        strictest = max(ps, key=lambda p: (float(p.limit.value), p.a.id, p.b.id))
        cx = sum(h.at[0] for h in ordered) // len(ordered)
        cy = sum(h.at[1] for h in ordered) // len(ordered)
        clusters.append(
            _Cluster(ps[0].layer, ordered, min(p.web for p in ps), (cx, cy), nets, strictest.limit)
        )
    return thin, clusters


def _holes(cm: CopperModel, layer: int, plane: frozenset[str]) -> list[_Hole]:
    """Vias and through-hole pins that cross ``layer`` without connecting to its plane copper."""
    out: list[_Hole] = []
    islands = cm.plane_islands(layer, plane)

    def connected(at: Pt, net: str | None, radius: int) -> bool:
        if net is None:
            return False
        box = (at[0] - radius, at[1] - radius, at[0] + radius, at[1] + radius)
        return any(
            isl.net == net and (isl.ring.contains(at) >= 0 or bool(isl.ring.edges_in_box(*box)))
            for isl in islands
        )

    for vi, via in enumerate(cm.routing.vias):
        if layer in cm.via_span(via) and not connected(via.at, via.net, via.size // 2 + CONNECT_NM):
            out.append(_Hole(cm.via_id(vi), via.at, via.net, "via", via.size // 2))
    for net in cm.net_names:
        for ref in cm.net_pads(net):
            pc = cm.pad(ref)
            if pc.kind is not PadKind.THT or layer not in pc.layers:
                continue
            x0, y0, x1, y1 = pc.ring.bbox
            if not connected(pc.center, pc.net, max(x1 - x0, y1 - y0) // 2 + CONNECT_NM):
                out.append(_Hole(pc.id, pc.center, pc.net, "pad", max(x1 - x0, y1 - y0) // 2, ref.fp))
    return _one_per_spot(out)


def _one_per_spot(holes: Sequence[_Hole]) -> list[_Hole]:
    """One hole per net and centre: a stack of drills at one spot leaves one antipad. The kept hole is a pin
    before a via, then the lowest id; its size is the largest of the stack. Sorted by id."""
    stacks: dict[tuple[Pt, str | None], list[_Hole]] = defaultdict(list)
    for h in holes:
        stacks[(h.at, h.net)].append(h)
    out: list[_Hole] = []
    for stack in stacks.values():
        keep = min(stack, key=lambda h: (h.kind != "pad", h.id))
        out.append(replace(keep, r=max(h.r for h in stack)))
    return sorted(out, key=lambda h: (h.id, h.at))


def _neighbours(holes: Sequence[_Hole], reach: int) -> list[tuple[_Hole, _Hole, int]]:
    """Pairs within ``reach`` with no third hole closer to both (relative neighbourhood graph)."""
    cell = max(reach, 1)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, h in enumerate(holes):
        grid[(h.at[0] // cell, h.at[1] // cell)].append(i)

    def near(i: int) -> list[int]:
        cx, cy = holes[i].at[0] // cell, holes[i].at[1] // cell
        return [j for dx in (-1, 0, 1) for dy in (-1, 0, 1) for j in grid.get((cx + dx, cy + dy), ())]

    out: list[tuple[_Hole, _Hole, int]] = []
    for i, a in enumerate(holes):
        cand = near(i)
        for j in cand:
            if j <= i:
                continue
            b = holes[j]
            d2 = (a.at[0] - b.at[0]) ** 2 + (a.at[1] - b.at[1]) ** 2
            if d2 > reach * reach:
                continue
            blocked = False
            for k in cand:
                if k in (i, j):
                    continue
                c = holes[k].at
                if (c[0] - a.at[0]) ** 2 + (c[1] - a.at[1]) ** 2 < d2 and (c[0] - b.at[0]) ** 2 + (
                    c[1] - b.at[1]
                ) ** 2 < d2:
                    blocked = True
                    break
            if not blocked:
                out.append((a, b, idist(a.at, b.at)))
    return out


def _web(
    cm: CopperModel, layer: int, plane: frozenset[str], a: _Hole, b: _Hole, *, check_open: bool = True
) -> tuple[int, str]:
    """``(web in nm, state)``: plane copper on the line ``ab`` around the midpoint. The line is looked at a
    little beyond both centres: ``open_a`` / ``open_b`` when the holes have merged and no plane copper is near
    the hole on that outer side (a gap in the plane, RET-PATH's business, not an antipad; skipped with
    ``check_open=False``), ``uncleared`` when copper reaches a centre (not cleared), else ``ok``."""
    d = idist(a.at, b.at)
    # holes on one spot have no direction between them; the line is then taken along +x, so the web is read
    # through the shared centre and comes out as zero (or the pair is not cleared / not an antipad)
    ux, uy = ((b.at[0] - a.at[0]) / d, (b.at[1] - a.at[1]) / d) if d > 0 else (1.0, 0.0)
    ea, eb = a.r + CONNECT_NM, b.r + CONNECT_NM
    p0 = (round(a.at[0] - ux * ea), round(a.at[1] - uy * ea))
    p1 = (round(b.at[0] + ux * eb), round(b.at[1] + uy * eb))
    total = ea + d + eb
    spans: list[tuple[Fraction, Fraction]] = []
    for isl in cm.plane_islands(layer, plane):
        spans.extend(segment_polygon_intervals(p0, p1, isl.ring))
    spans.sort()
    merged: list[tuple[Fraction, Fraction]] = []
    for s0, s1 in spans:
        if merged and s0 <= merged[-1][1]:
            if s1 > merged[-1][1]:
                merged[-1] = (merged[-1][0], s1)
        else:
            merged.append((s0, s1))
    ta, tb = Fraction(ea, total), Fraction(ea + d, total)
    mid = (ta + tb) / 2
    for s0, s1 in merged:
        if s0 <= mid <= s1:
            if s0 <= ta or s1 >= tb:
                return 0, "uncleared"
            return round((s1 - s0) * total), "ok"
    # no copper between the holes: merged antipads, or a gap in the plane that has nothing to do with them
    if check_open and not any(s0 < ta for s0, _ in merged):
        return 0, "open_a"
    if check_open and not any(s1 > tb for _, s1 in merged):
        return 0, "open_b"
    return 0, "ok"


def _scope_segments(cm: CopperModel, scope: Sequence[str]) -> dict[int, list[tuple[Pt, Pt, int, str]]]:
    """Straight pieces of the scope nets' copper by layer: ``(a, b, half width, net)``."""
    out: dict[int, list[tuple[Pt, Pt, int, str]]] = defaultdict(list)
    for net in scope:
        for ti in cm.net_tracks(net):
            t = cm.routing.tracks[ti]
            layer = cm.layer_of(t.layer)
            if layer is not None:
                out[layer].append((t.start, t.end, t.width // 2, net))
        for ai in cm.net_arcs(net):
            arc = cm.routing.arcs[ai]
            layer = cm.layer_of(arc.layer)
            if layer is None:
                continue
            pts = cm.arc_points(ai)
            for k in range(len(pts) - 1):
                out[layer].append((pts[k], pts[k + 1], arc.width // 2, net))
    return out


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Analysis | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    plane = rc.plane_nets(ctx, static)
    scope = rc.scope_nets(static, intent, ctx, plane, str(ctx.param("scope", PARAMS)))
    if not scope:
        outer.not_applicable("no high-speed, clock or converter signal nets to judge")
        return None
    cm: CopperModel = (
        ctx.copper
        if isinstance(ctx.copper, CopperModel)
        else CopperModel(static, placement, routing, plane_nets=plane)
    )
    min_cov = Fraction(str(float(ctx.param("min_ref_coverage", PARAMS))))
    reach = mm_to_nm(float(ctx.param("reach_mm", PARAMS)))
    pair_max = mm_to_nm(float(ctx.param("pair_max_mm", PARAMS)))
    segs = _scope_segments(cm, scope)
    index: dict[int, GridIndex] = {}
    pairs: list[_Pair] = []
    judged = 0
    cleared: set[str] = set()
    unfilled: set[int] = set()
    for layer in range(len(cm.layers)):
        if cm.ref_unknown(layer, plane):
            unfilled.add(layer)
            continue
        if cm.plane_coverage(layer, plane) < min_cov:
            continue
        adjacent_scope = [s for c in cm.adjacent_layers(layer) for s in segs.get(c, ())]
        if not adjacent_scope:
            continue
        grid = GridIndex()
        for k, (s0, s1, _hw, _net) in enumerate(adjacent_scope):
            grid.insert(k, min(s0[0], s1[0]), min(s0[1], s1[1]), max(s0[0], s1[0]), max(s0[1], s1[1]))
        index[layer] = grid
        holes = _holes(cm, layer, plane)
        for a, b, dist in _neighbours(holes, pair_max):
            mid = ((a.at[0] + b.at[0]) // 2, (a.at[1] + b.at[1]) // 2)
            # the middle of the line between the holes: a track that only ends at a hole does not cross it
            m0 = (a.at[0] + (b.at[0] - a.at[0]) * 15 // 100, a.at[1] + (b.at[1] - a.at[1]) * 15 // 100)
            m1 = (a.at[0] + (b.at[0] - a.at[0]) * 85 // 100, a.at[1] + (b.at[1] - a.at[1]) * 85 // 100)
            lo = (min(m0[0], m1[0]) - reach - HALF_MAX, min(m0[1], m1[1]) - reach - HALF_MAX)
            hi = (max(m0[0], m1[0]) + reach + HALF_MAX, max(m0[1], m1[1]) + reach + HALF_MAX)
            involved: set[str] = set()
            for k in index.get(layer, GridIndex()).query(lo[0], lo[1], hi[0], hi[1]):
                s0, s1, hw, net = adjacent_scope[k]
                if net not in involved and segment_segment_dist2(m0, m1, s0, s1) <= (reach + hw) ** 2:
                    involved.add(net)
            names = tuple(sorted(involved))
            if not names:
                continue
            web, state = _web(cm, layer, plane, a, b)
            if state == "uncleared":
                cleared.add(cm.layers[layer])
                continue
            if state in ("open_a", "open_b"):
                end = a if state == "open_a" else b
                reach_end = end.r + CONNECT_NM
                if not any(h.id not in (a.id, b.id) and idist(h.at, end.at) < reach_end + h.r for h in holes):
                    continue
                web, state = _web(cm, layer, plane, a, b, check_open=False)
                if state == "uncleared":
                    continue
            judged += 1
            lim = ctx.limit_for("min_web_mm", PARAMS, tuple(net_key(n) for n in names))
            if web < mm_to_nm(float(lim.value)):
                pairs.append(_Pair(cm.layers[layer], a, b, dist, web, mid, names, lim))
    for name in sorted(cleared):
        outer.unknown(
            "ANTIPAD-WEB:not_cleared",
            f"{name}: plane copper reaches a via or pin centre (fill not cleared around it); ask to refill",
        )
    for layer in sorted(unfilled):
        outer.unknown(
            "ANTIPAD-WEB:ref_unknown",
            f"{cm.layers[layer]}: plane zone is hatched or has no fill; ask the user to refill it in KiCad",
        )
    thin, clusters = _clusters(pairs, int(ctx.param("max_merged_holes", PARAMS)))
    return _Analysis(tuple(thin), tuple(clusters), judged)


class AntipadWeb(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 2
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"vias", "zones"})
    invariants = frozenset({"translation", "rename", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found = _analyse(static, placement, routing, intent, ctx)
        if found is None:
            return []
        out: list[Violation] = []
        for p in found.pairs:
            limit = mm_to_nm(float(p.limit.value))
            fps = sorted({h.fp for h in (p.a, p.b) if h.fp is not None})
            keys = tuple(static.footprints[i].key for i in fps)
            refs = tuple(static.footprints[i].ref for i in fps)
            out.append(
                Violation(
                    RULE_ID,
                    keys,
                    refs,
                    f"{p.layer}|{p.a.id}|{p.b.id}",
                    p.web,
                    limit,
                    "mm",
                    p.mid,
                    cost=(limit - p.web) / limit if limit > 0 else 1.0,
                    nets=p.nets,
                    limit_ref=p.limit,
                    extra={
                        "kind": "thin",
                        "layer": p.layer,
                        "a": p.a.id,
                        "b": p.b.id,
                        "pitch": p.dist,
                    },
                )
            )
        most = int(ctx.param("max_merged_holes", PARAMS))
        for c in found.clusters:
            limit = mm_to_nm(float(c.limit.value))
            fps = sorted({h.fp for h in c.holes if h.fp is not None})
            out.append(
                Violation(
                    RULE_ID,
                    tuple(static.footprints[i].key for i in fps),
                    tuple(static.footprints[i].ref for i in fps),
                    f"{c.layer}|cluster|{c.holes[0].id}",
                    c.web,
                    limit,
                    "mm",
                    c.mid,
                    cost=1.0 + (len(c.holes) - most) / most,
                    nets=c.nets,
                    limit_ref=c.limit,
                    extra={
                        "kind": "cluster",
                        "layer": c.layer,
                        "a": c.holes[0].id,
                        "b": "",
                        "holes": len(c.holes),
                        "pitch": 0,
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
        """Instances: neighbouring hole pairs near a scope net; fired: those with a thin web."""
        found = _analyse(static, placement, routing, intent, ctx)
        if found is None:
            return 0, 0
        return found.judged, len(found.pairs) + len(found.clusters)

    def hint(self, v: Violation) -> str:
        x = v.extra
        pitch = nm_to_mm(int(x["pitch"]))
        if x["kind"] == "cluster":
            return (
                f"{x['holes']} vias on {x['layer']} sit so close that their antipads leave under "
                f"{nm_to_mm(v.limit or 0):.2f} mm of plane copper between them, a slot or sieve under the "
                "fast nets: spread the vias or shrink the antipad clearance."
            )
        return (
            f"only {nm_to_mm(v.measured):.2f} mm of plane copper is left between two vias "
            f"{pitch:.2f} mm apart "
            f"on {x['layer']} (limit {nm_to_mm(v.limit or 0):.2f} mm): spread the vias or shrink antipads."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("move_via", {"uuid": str(v.extra["a"])})]


REGISTRY.register(AntipadWeb())
