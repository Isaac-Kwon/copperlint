"""ISLAND: pour copper that is dead or hangs on a single weak tie.

A filled zone piece (island) is judged on the copper connectivity of its own net.

``dead``: the island's connected component in the net graph holds no pad. Nothing drives it or loads it, it
is an antenna and a stray capacitor; one finding per island, measured is its area, the limit is zero.

``weak``: an island of at least ``weak_min_area_mm2`` that is tied to the rest of its net by fewer than
``min_links`` distinct attachments (pads, vias, tracks that end in it or cross it; thermal and solid pad
links are both attachments). An island that holds every pad of its net is never weak: there is no rest to
be tied to.

Zones without a net (thieving, logos) are skipped, and so are hatched pieces; a layer where a net zone is
hatched or has no fill gives an unknown (ask the user to refill), never a finding and never clean.

KiCad's own ``isolated_copper`` DRC check and the zone's "remove islands" setting overlap with ``dead``;
ISLAND still reports because the copy may carry stale fills. Zones are never refilled here. Placement moves
do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.copper import CopperModel, IslandRef, NetGraph, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import nm2_to_mm2
from copperlint.rules.base import FixAction, KeyKind, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _plane_common as pc
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "ISLAND"
_KEYS: frozenset[KeyKind] = frozenset({"net"})

PARAMS: Mapping[str, Param] = {
    "weak_min_area_mm2": Param(
        20.0,
        "mm2",
        "(heuristic) a pour piece smaller than this is a fragment, not a plane worth tying down twice; "
        "no standard gives a number",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_links": Param(
        2,
        "count",
        "(heuristic) a pour piece needs at least two distinct ties (pads, vias, tracks) to the rest of its "
        "net, so that one failed joint does not float it",
        minimum=1,
        keys=_KEYS,
        stricter="higher",
    ),
}


@dataclass(frozen=True, slots=True)
class _Finding:
    kind: str
    isl: IslandRef
    net: str
    links: int
    modes: tuple[tuple[str, int], ...]
    pads: tuple[PadRef, ...]
    limit: Limit | None
    min_links: int = 0


@dataclass(frozen=True, slots=True)
class _Analysis:
    found: tuple[_Finding, ...]
    judged: int


def _labels(g: NetGraph) -> list[int]:
    """Component label per node: edges and area members join nodes."""
    parent = list(range(len(g.nid)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for e in g.edges:
        union(e.a, e.b)
    for a in g.areas:
        for n in a.members[1:]:
            union(a.members[0], n)
    return [find(i) for i in range(len(parent))]


def _attachment(g: NetGraph, node: int) -> tuple[str, str]:
    """Which part of the net a member node belongs to: a pad, a via or a track piece."""
    ref = g.node_pad.get(node)
    if ref is not None:
        return "pad", f"{ref.fp}:{ref.pad}"
    nid = g.nid[node]
    if nid.startswith("V:"):
        return "via", nid[2:].rsplit("@", 1)[0]
    if nid.startswith("T:"):
        return "track", nid[2:].rsplit(":", 1)[0]
    return "node", nid


def _zone_layers_unknown(cm: CopperModel, nets: frozenset[str]) -> list[int]:
    return [layer for layer in range(len(cm.layers)) if cm.ref_unknown(layer, nets)]


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Analysis | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    cm = pc.model_of(ctx, static, placement, routing)
    zone_nets = frozenset(z.net for z in routing.zones if z.net is not None and not z.teardrop)
    if not zone_nets:
        outer.not_applicable("no copper zone with a net")
        return None
    for layer in _zone_layers_unknown(cm, zone_nets):
        outer.unknown(
            "ISLAND:ref_unknown",
            f"{cm.layers[layer]}: a zone is hatched or has no fill; ask the user to refill it in KiCad",
        )
    found: list[_Finding] = []
    judged = 0
    for net in sorted(zone_nets):
        islands = [i for i in cm.net_islands(net) if not i.hatched]
        if not islands:
            continue
        g = cm.net(net)
        labels = _labels(g)
        with_pad = {labels[n] for n in g.node_pad}
        area_of = {a.id: a for a in g.areas if a.kind == "island"}
        net_pads = set(g.pad_nodes)
        keys = [net_key(net)]
        lim_area = ctx.limit_for("weak_min_area_mm2", PARAMS, keys)
        lim_links = ctx.limit_for("min_links", PARAMS, keys)
        min_area = pc.mm2_to_nm2(float(lim_area.value))
        min_links = int(lim_links.value)
        for isl in islands:
            judged += 1
            area = area_of.get(isl.id)
            members = area.members if area is not None else ()
            if not members or labels[members[0]] not in with_pad:
                found.append(_Finding("dead", isl, net, len(members), (), (), None))
                continue
            items = {_attachment(g, n) for n in members}
            pads = tuple(sorted(g.node_pad[n] for n in members if n in g.node_pad))
            if net_pads <= set(pads) or pc.area_nm2(isl) < min_area or len(items) >= min_links:
                continue
            assert area is not None
            modes: dict[str, int] = defaultdict(int)
            for m in area.link_modes:
                modes[m] += 1
            found.append(
                _Finding(
                    "weak", isl, net, len(items), tuple(sorted(modes.items())), pads, lim_area, min_links
                )
            )
    return _Analysis(tuple(found), judged)


class Island(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"zones"})
    invariants = frozenset({"translation", "rename"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        res = _analyse(static, placement, routing, intent, ctx)
        if res is None:
            return []
        cm = pc.model_of(ctx, static, placement, routing)
        l0 = max(courtyard_l0(static, placement.outline), 1)
        out: list[Violation] = []
        for f in res.found:
            area = pc.area_nm2(f.isl)
            keys = sorted({static.footprints[p.fp].key: static.footprints[p.fp].ref for p in f.pads}.items())
            if f.kind == "dead":
                limit = 0
            else:
                assert f.limit is not None
                limit = pc.mm2_to_nm2(float(f.limit.value))
            out.append(
                Violation(
                    RULE_ID,
                    tuple(k for k, _ in keys),
                    tuple(r for _, r in keys),
                    f"{f.kind}|{f.net}|{cm.layers[f.isl.layer]}|{pc.island_key(cm, f.isl)}",
                    area,
                    limit,
                    "mm2",
                    pc.corner(f.isl),
                    cost=area / (l0 * l0),
                    side=pc.side_of(cm, f.isl.layer),  # type: ignore[arg-type]
                    nets=(f.net,),
                    pins=tuple(
                        sorted(
                            f"{static.footprints[p.fp].ref}.{static.footprints[p.fp].pads[p.pad].number}"
                            for p in f.pads
                        )
                    ),
                    limit_ref=f.limit,
                    extra={
                        "kind": f.kind,
                        "net": f.net,
                        "layer": cm.layers[f.isl.layer],
                        "links": f.links,
                        "min_links": f.min_links,
                        "modes": {k: v for k, v in f.modes},
                    },
                )
            )
        out.sort(key=lambda v: (v.discriminator, v.ids))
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
        """Instances: filled pour pieces with a net; fired: those reported."""
        res = _analyse(static, placement, routing, intent, ctx)
        if res is None:
            return 0, 0
        return res.judged, len(res.found)

    def hint(self, v: Violation) -> str:
        x = v.extra
        mm2 = nm2_to_mm2(v.measured)
        if x["kind"] == "dead":
            return (
                f"{x['net']} pour piece of {mm2:.1f} mm2 on {x['layer']} touches no pad of its net: connect "
                "it with a via or a track, or delete it (zone setting: remove islands)."
            )
        return (
            f"{x['net']} pour piece of {mm2:.1f} mm2 on {x['layer']} is tied to its net by "
            f"{x['links']} attachment(s), fewer than {x['min_links']} wanted: add a "
            "via or a track to the main copper."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(Island())
