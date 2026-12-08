"""MS-STACK-OVERLAP: digital copper does not lie over analog copper on the next copper layer.

Two tracks on neighbouring copper layers couple through the dielectric between them (broadside coupling),
and nothing screens them from each other: a plane between them would make the layers non-adjacent. For each
analog net (the approved intent's analog nets, see ``_mixed.net_domains``) and each digital net the rule
adds up the length of analog track centreline whose copper overlaps the digital copper one layer above or
below. A pair is one finding when that length is more than ``max_overlap_mm``; a right-angle crossing is one
track width long and stays below the limit.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._mixed_copper import Seg, coupled_length, net_segments
from copperlint.rules.builtin._prox import as_map, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "MS-STACK-OVERLAP"

PARAMS: Mapping[str, Param] = {
    "max_overlap_mm": Param(
        2.0,
        "mm",
        "(heuristic) overlap length allowed between analog and digital tracks on neighbouring layers; "
        "secondary sources: Cadence ('routing ... perpendicular in adjacent layers') and the Analog Dialogue "
        "article on mixed-signal layout (adjacent layers 'form a capacitor in some sense')",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
}


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 1_000_000 else 1_000_000)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    domains = mx.net_domains(static, intent, ctx)
    found: list[Violation] = []
    if len(model.layers) < 2 or not domains.analog or not domains.digital:
        return found, 0, 0
    analog = sorted(domains.analog)
    digital = sorted(domains.digital - domains.analog)
    asegs = {n: net_segments(model, n) for n in analog}
    dsegs = {n: net_segments(model, n) for n in digital}
    for an in analog:
        if not any(not s.via for s in asegs[an]):
            continue
        for dn in digital:
            if not dsegs[dn]:
                continue

            def diameter(v: Seg, g: Seg) -> int:
                return v.width + g.width

            total, first = coupled_length(asegs[an], dsegs[dn], (-1, 1), diameter)
            lim_ref = ctx.limit_for("max_overlap_mm", PARAMS, (net_key(an), net_key(dn)))
            limit = mm_to_nm(float(lim_ref.value))
            if total <= limit or first is None:
                continue
            found.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{an}|{dn}",
                    total,
                    limit,
                    "mm",
                    first,
                    cost=_cost(total, limit),
                    nets=(an, dn),
                    extra={"analog": an, "digital": dn},
                    limit_ref=lim_ref,
                )
            )
    return found, len(analog) * len(digital), len(digital)


class MsStackOverlap(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, pairs, _ = _evaluate(static, placement, routing, intent, ctx)
        if pairs == 0:
            ctx.not_applicable(
                "needs analog and digital nets in the approved intent and at least two copper layers"
            )
        return found

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (analog, digital) net pairs."""
        _, pairs, _ = _evaluate(static, placement, routing, intent, ctx)
        return pairs, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        return (
            f"{e.get('digital')} lies over {e.get('analog')} for {fmt_mm(v.measured)} mm on the next layer "
            f"(limit {fmt_mm(v.limit or 0)} mm): move one of them to a layer with a plane between, or "
            f"cross at a right angle."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [
            FixAction("reroute_hint", {"net": str(e.get("digital", "")), "avoid": str(e.get("analog", ""))})
        ]


REGISTRY.register(MsStackOverlap())
