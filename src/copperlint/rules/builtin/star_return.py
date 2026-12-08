"""STAR-RETURN: the return current of a digital or high-current load stays out of the copper an analog
ground sense point depends on.

The intent's ``ground_domains`` entry names the ``star_point`` pin (where the grounds meet), ``sense_pins``
(analog ground points that must stay quiet) and ``return_pins`` (ground pins of the loads that must not
disturb them); all of them are on the one net of the star pin. For each (sense pin, load pin) pair the rule
takes the shortest copper path of each to the star pin and measures how much of the end of those paths they
share: the stretch from where the load's path first meets the sense path to the star pin. Current of the
load flowing in that stretch is a voltage the sense point sees (common impedance). A solid ground plane
gives 0, because both paths leave the plane through their own attachment nodes; a shared track gives its
length.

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
from copperlint.rules.builtin._prox import as_map, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "STAR-RETURN"

PARAMS: Mapping[str, Param] = {
    "max_shared_mm": Param(
        0.2,
        "mm",
        "(heuristic) copper the load return may share with the analog sense point's path to the star point; "
        "ADI AD7170 data sheet: 'Avoid forcing digital currents to flow through the AGND sections of "
        "the layout'",
        minimum=0.0,
        keys=frozenset({"group", "net"}),
        stricter="lower",
    ),
}


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 1_000_000 else 1_000_000)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    found: list[Violation] = []
    checked = 0
    for gd in mx.read_ground_domains(static, intent, ctx, RULE_ID):
        if gd.star_pad is None or not gd.sense or not gd.returns:
            continue
        net = mx.net_of(static, gd.star_pad)
        if net is None:
            continue
        for s in gd.sense:
            for load in gd.returns:
                if s == load or mx.net_of(static, s) != net or mx.net_of(static, load) != net:
                    if mx.net_of(static, load) != net:
                        ctx.unknown(
                            f"{RULE_ID}:net",
                            f"{gd.id}: {mx.pad_name(static, load)} is not on the star point's net {net}",
                        )
                    continue
                got = mx.common_return(model, s, load, gd.star_pad)
                if isinstance(got, str):
                    ctx.unknown(
                        f"{RULE_ID}:{got}",
                        f"{gd.id}: net {net} is not routed from {mx.pad_name(static, s)} "
                        f"or {mx.pad_name(static, load)} to the star point",
                    )
                    continue
                checked += 1
                shared, at = got
                keys = (group_key(f"ground_domains/{gd.id}"), net_key(net))
                limit_ref = ctx.limit_for("max_shared_mm", PARAMS, keys)
                limit = mm_to_nm(float(limit_ref.value))
                if shared <= limit:
                    continue
                lf, sf = static.footprints[load.fp], static.footprints[s.fp]
                found.append(
                    Violation(
                        RULE_ID,
                        (lf.key, sf.key),
                        (lf.ref, sf.ref),
                        f"{gd.id}|{mx.pad_name(static, s)}|{mx.pad_name(static, load)}",
                        shared,
                        limit,
                        "mm",
                        at,
                        cost=_cost(shared, limit),
                        nets=(net,),
                        pins=(mx.pad_name(static, load), mx.pad_name(static, s)),
                        extra={
                            "net": net,
                            "load": mx.pad_name(static, load),
                            "sense": mx.pad_name(static, s),
                            "star": mx.pad_name(static, gd.star_pad),
                        },
                        limit_ref=limit_ref,
                    )
                )
    return found, checked


class StarReturn(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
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
        found, checked = _evaluate(static, placement, routing, intent, ctx)
        if checked == 0 and not ctx.unknowns:
            ctx.not_applicable("needs a ground_domains entry with star_point, sense_pins and return_pins")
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
        """Instances are the (sense pin, load pin) pairs that could be measured."""
        _, checked = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        limit = fmt_mm(v.limit or 0)
        return (
            f"{e.get('load')} returns through {fmt_mm(v.measured)} mm of {e.get('net')} copper that "
            f"{e.get('sense')} also uses to reach {e.get('star')} (limit {limit} mm): "
            "give the load its own path to the star point."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [
            FixAction(
                "reroute_hint",
                {
                    "net": str(e.get("net", "")),
                    "pin": str(e.get("load", "")),
                    "start": str(e.get("star", "")),
                },
            )
        ]


REGISTRY.register(StarReturn())
