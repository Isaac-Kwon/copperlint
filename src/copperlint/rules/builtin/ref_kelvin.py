"""REF-KELVIN: a reference's ground return is a Kelvin tree, not a branch of a ground that carries other
currents.

For each ``references`` entry with ``ground_pin`` (the reference IC) and ``return_pin`` (the converter
ground pin the reference is measured against) on one net, the rule finds the shortest copper path from the
reference ground pin to the return pin. Every other active pad on that net (parts with the facts role ``ic``
or ``connector``, except the reference part and the return pin's part) is a load. For each load part the
rule measures how much of the end of the reference's path the load's own path to the return pin shares (the
stretch from where the load's path first meets the reference path to the return pin). Load current flowing
in that stretch is a voltage error in the reference. A solid ground plane gives 0; a shared track gives its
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
from copperlint.rules.params import group_key, net_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "REF-KELVIN"
LOAD_ROLES = frozenset({"ic", "connector"})

PARAMS: Mapping[str, Param] = {
    "max_shared_mm": Param(
        0.2,
        "mm",
        "(heuristic) copper a load may share with the reference's ground path; TI e2e 'SAR ADC PCB "
        "layout: the "
        "reference path': each reference ground pin has its own via to ground, keep reference "
        "signals away from "
        "noise sources",
        minimum=0.0,
        keys=frozenset({"group", "net", "part"}),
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
    roles = mx.roles_of(ctx.facts)
    found: list[Violation] = []
    checked = 0
    for ref in mx.read_references(static, intent, ctx, RULE_ID):
        if ref.ground is None or ref.returns is None:
            continue
        net = mx.net_of(static, ref.ground)
        if net is None or mx.net_of(static, ref.returns) != net:
            ctx.unknown(f"{RULE_ID}:net", f"{ref.id}: ground_pin and return_pin are not on one net")
            continue
        worst: dict[int, tuple[int, tuple[int, int], int]] = {}
        failed = False
        for pad in model.net_pads(net):
            fp = static.footprints[pad.fp]
            if pad.fp in (ref.row, ref.returns.fp) or roles.get(fp.key) not in LOAD_ROLES:
                continue
            got = mx.common_return(model, ref.ground, pad, ref.returns)
            if isinstance(got, str):
                if not failed:
                    ctx.unknown(
                        f"{RULE_ID}:{got}", f"{ref.id}: net {net} is not routed from the reference ground"
                    )
                    failed = True
                continue
            if pad.fp not in worst or got[0] > worst[pad.fp][0]:
                worst[pad.fp] = (got[0], got[1], pad.pad)
        for row in sorted(worst):
            checked += 1
            shared, at, pad_i = worst[row]
            fp = static.footprints[row]
            keys = (group_key(f"references/{ref.id}"), part_key(fp), net_key(net))
            limit_ref = ctx.limit_for("max_shared_mm", PARAMS, keys)
            limit = mm_to_nm(float(limit_ref.value))
            if shared <= limit:
                continue
            rp = static.footprints[ref.row]
            found.append(
                Violation(
                    RULE_ID,
                    (rp.key, fp.key),
                    (rp.ref, fp.ref),
                    f"{ref.id}|{fp.ref}",
                    shared,
                    limit,
                    "mm",
                    at,
                    cost=_cost(shared, limit),
                    nets=(net,),
                    pins=(mx.pad_name(static, ref.ground), f"{fp.ref}.{fp.pads[pad_i].number}"),
                    extra={
                        "net": net,
                        "reference": rp.ref,
                        "load": fp.ref,
                        "return": mx.pad_name(static, ref.returns),
                        "ground": mx.pad_name(static, ref.ground),
                    },
                    limit_ref=limit_ref,
                )
            )
    return found, checked


class RefKelvin(RoutingOnly):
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
            ctx.not_applicable(
                "needs a references entry with ground_pin and return_pin on one net with other loads"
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
        """Instances are the (reference, load part) pairs that could be measured."""
        _, checked = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        limit = fmt_mm(v.limit or 0)
        return (
            f"{e.get('load')} returns through {fmt_mm(v.measured)} mm of the {e.get('net')} copper that "
            f"the reference {e.get('reference')} uses to reach {e.get('return')} (limit {limit} mm): "
            "run the reference ground to the converter pin by its own path."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [
            FixAction(
                "reroute_hint",
                {
                    "net": str(e.get("net", "")),
                    "pin": str(e.get("ground", "")),
                    "start": str(e.get("return", "")),
                },
            )
        ]


REGISTRY.register(RefKelvin())
