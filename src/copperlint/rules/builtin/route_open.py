"""ROUTE-OPEN: a net with pads that no copper joins yet.

For every net with two or more pads on copper layers, the pads are grouped by the copper that joins them
(tracks, arcs, vias, filled zones). ``C = pads - 1`` connections are needed and ``O = groups - 1`` are open;
the net is reported when ``O`` is more than ``max_open`` and each open connection costs 1.0. A board without
tracks, vias or filled zones is unrouted and the rule is not applicable. A net with a zone the file does not
call filled is listed as unknown and skipped: its fill decides.

Routing-only rule: placement moves do not move copper, so ``delta_cost`` returns no change and the placer
holds this rule at its starting value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import nm_to_mm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin._routed import copper_of
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "ROUTE-OPEN"
MAX_REFS = 10

PARAMS: Mapping[str, Param] = {
    "max_open": Param(
        0.0,
        "count",
        "a finished board has no open connection",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "ignore_nets": Param("", "none", "comma-separated net names that are not judged; none by default"),
}


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> tuple[list[Violation], int]:
    """Findings and the number of nets judged."""
    ctx = with_overrides(ctx, static, intent, PARAMS)
    model = copper_of(ctx, static, placement, routing)
    ignored = {s.strip() for s in str(ctx.param("ignore_nets", PARAMS)).split(",") if s.strip()}
    unfilled = {routing.zones[i].net for i in model.unfilled_zones}
    out: list[Violation] = []
    judged = 0

    def pin(ref: PadRef) -> str:
        fp = static.footprints[ref.fp]
        return f"{fp.ref}.{fp.pads[ref.pad].number}"

    for net in model.net_names:
        pads = model.net_pads(net)
        if len(pads) < 2 or net in ignored:
            continue
        if net in unfilled:
            ctx.unknown(
                "ROUTE-OPEN:zone_unfilled",
                f"a zone of net {net} has no fill; its open connections cannot be counted",
                tuple(sorted({static.footprints[r.fp].ref for r in pads})[:MAX_REFS]),
            )
            continue
        judged += 1
        graph = model.net(net)
        groups = graph.pad_components()
        opened = len(groups) - 1
        limit_ref = ctx.limit_for("max_open", PARAMS, (net_key(net),))
        limit = int(float(limit_ref.value))
        if opened <= limit:
            continue
        # the largest group is the net's main body; of equally large ones the first
        main = max(range(len(groups)), key=lambda i: (len(groups[i]), -i))
        rows = {r.fp for i, g in enumerate(groups) if i != main for r in g}
        parts = sorted((static.footprints[i].ref, static.footprints[i].key) for i in rows)[:MAX_REFS]
        link = min(graph.missing_links(), key=lambda m: (m.distance, m.a, m.b))
        a, b = model.pad(link.a).center, model.pad(link.b).center
        out.append(
            Violation(
                RULE_ID,
                tuple(key for _, key in parts),
                tuple(ref for ref, _ in parts),
                net,
                opened,
                limit,
                "count",
                ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2),
                cost=float(opened - limit),
                nets=(net,),
                pins=(pin(link.a), pin(link.b)),
                extra={
                    "connections": len(pads) - 1,
                    "open": opened,
                    "component_sizes": sorted((len(g) for g in groups), reverse=True),
                    "example": f"{pin(link.a)} – {pin(link.b)}",
                    "gap_mm": nm_to_mm(link.distance),
                    "routed_length_mm": nm_to_mm(graph.total_length()),
                },
                limit_ref=limit_ref,
            )
        )
    return out, judged


class RouteOpen(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    """Copper (tracks, vias or a filled zone) is checked in ``violations``."""

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        if not (routing.tracks or routing.arcs or routing.vias or any(z.filled for z in routing.zones)):
            ctx.not_applicable("unrouted board: no tracks, vias or filled zones")
            return []
        return _evaluate(static, placement, routing, intent, ctx)[0]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the nets with two or more pads that are judged."""
        ignored = {s.strip() for s in str(ctx.param("ignore_nets", PARAMS)).split(",") if s.strip()}
        model = copper_of(ctx, static, placement, routing)
        skip = ignored | {routing.zones[i].net for i in model.unfilled_zones}
        nets = [n for n in model.net_names if n not in skip and len(model.net_pads(n)) >= 2]
        return len(nets), len(violations)

    def hint(self, v: Violation) -> str:
        return (
            f"net {v.nets[0]}: {v.measured} of {v.extra['connections']} connections open; "
            f"nearest pair {v.extra['example']} ({float(v.extra['gap_mm']):.2f} mm)."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("route_net", {"net": v.nets[0]})]


REGISTRY.register(RouteOpen())
