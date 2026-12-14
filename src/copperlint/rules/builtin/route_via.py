"""ROUTE-VIA: a net that uses many vias for the connections it has routed.

For every net with at least one routed connection (pads on copper layers, minus one, minus the open ones)
the vias of the net, without stitching vias, are divided by the routed connections. The net is reported when
the ratio is more than ``max_vias_per_connection``; the cost is ``ratio / limit - 1``. Plane nets reach their
plane through a via at every pad, so they are left out unless ``count_plane_nets`` is set. A board without
tracks and vias has nothing to count and the rule is not applicable. CON-NET-VIAS is different: an intent cap
on the via count of one net. A net with a zone the file does not call filled is listed as unknown and skipped.

Routing-only rule: placement moves do not move copper, so ``delta_cost`` returns no change and the placer
holds this rule at its starting value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from copperlint.copper.ids import stitch_uuid
from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.core.units import div_round
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin._return_common import plane_nets
from copperlint.rules.builtin._routed import copper_of
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "ROUTE-VIA"
MAX_REFS = 10
PPM = 1_000_000

PARAMS: Mapping[str, Param] = {
    "max_vias_per_connection": Param(
        2.0,
        "ratio",
        "(heuristic) a connection on a 2-layer board seldom needs more than one down-and-up pair of vias",
        minimum=0.1,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "count_plane_nets": Param(False, "none", "(heuristic) a plane net drops a via at every pad by design"),
}


@dataclass(frozen=True, slots=True)
class _Net:
    name: str
    vias: tuple[Point, ...]
    routed: int


def _nets(
    static: BoardStatic, placement: Placement, routing: Routing, ctx: RuleContext, *, record: bool
) -> list[_Net]:
    """Nets with at least one routed connection that the rule judges, with their non-stitching vias.

    ``record``: list the nets skipped for an unfilled zone as unknowns."""
    model = copper_of(ctx, static, placement, routing)
    skip: frozenset[str] = frozenset()
    if not ctx.param("count_plane_nets", PARAMS):
        skip = plane_nets(ctx, static)
    unfilled = {routing.zones[i].net for i in model.unfilled_zones}
    ox, oy = static.origin
    out: list[_Net] = []
    for net in model.net_names:
        pads = model.net_pads(net)
        if net in skip or len(pads) < 2:
            continue
        if net in unfilled:
            if record:
                ctx.unknown(
                    "ROUTE-VIA:zone_unfilled",
                    f"a zone of net {net} has no fill; its routed connections cannot be counted",
                    tuple(sorted({static.footprints[r.fp].ref for r in pads})[:MAX_REFS]),
                )
            continue
        routed = len(pads) - len(model.net(net).pad_components())
        if routed < 1:
            continue
        vias = [routing.vias[i] for i in model.net_vias(net)]
        counted = sorted(v.at for v in vias if v.uuid != stitch_uuid(net, v.at[0] + ox, v.at[1] + oy))
        out.append(_Net(net, tuple(counted), routed))
    return out


class RouteVia(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    """Copper (tracks or vias) is checked in ``violations``."""

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        if not (routing.tracks or routing.arcs or routing.vias):
            ctx.not_applicable("unrouted board: no tracks and no vias")
            return []
        ctx = with_overrides(ctx, static, intent, PARAMS)
        out: list[Violation] = []
        for n in _nets(static, placement, routing, ctx, record=True):
            limit_ref = ctx.limit_for("max_vias_per_connection", PARAMS, (net_key(n.name),))
            limit = Fraction(str(limit_ref.value))
            ratio = Fraction(len(n.vias), n.routed)
            if ratio <= limit:
                continue
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    n.name,
                    div_round(ratio.numerator * PPM, ratio.denominator),
                    div_round(limit.numerator * PPM, limit.denominator),
                    "ratio",
                    n.vias[0],
                    cost=float(ratio / limit - 1),
                    nets=(n.name,),
                    extra={"vias": len(n.vias), "routed_connections": n.routed},
                    limit_ref=limit_ref,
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
        """Instances are the judged nets with at least one routed connection."""
        return len(_nets(static, placement, routing, ctx, record=False)), len(violations)

    def hint(self, v: Violation) -> str:
        return (
            f"net {v.nets[0]} has {v.extra['vias']} vias for {v.extra['routed_connections']} routed "
            f"connections ({v.measured / PPM:.1f} each, limit {(v.limit or 0) / PPM:g}); "
            "re-route it on fewer layers."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": v.nets[0]})]


REGISTRY.register(RouteVia())
