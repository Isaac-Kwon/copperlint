# ruff: noqa: E501
"""PWR-LOOP-VIA: few layer changes inside a hot loop.

A via adds inductance to the loop that carries the fast current edges, and the loop's area grows with the
layer gap it climbs. For every approved ``hot_loops`` entry (any kind) the rule follows the shortest copper
path of each hop between two parts and counts the vias on it: a layer change is one via however many
parallel vias make it. A loop is reported when the count exceeds ``max_vias``. Hops without copper are not
counted (the loop is listed in the unknowns).

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _hotloop as hl
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-LOOP-VIA"
_KEYS: frozenset[KeyKind] = frozenset({"group"})

PARAMS: Mapping[str, Param] = {
    "max_vias": Param(
        0,
        "count",
        "(heuristic) layer changes allowed on the copper path of a hot loop; vendor notes ask for as few as "
        "possible and for several vias in parallel where the loop must change layers (Analog Devices AN-136: "
        "'multiple vias' where a high-current loop changes layers, secondary, no count given), so the "
        "default is none; set it per loop",
        minimum=0,
        keys=_KEYS,
        stricter="lower",
    ),
}


class PwrLoopVia(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = "no approved hot_loops entry"

    def evaluate(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> tuple[list[Violation], int, int]:
        model = pp.copper_of(ctx, static, placement, routing)
        ctx = with_overrides(ctx, static, intent, PARAMS)
        if not (routing.tracks or routing.arcs or routing.zones):
            return [], 0, 0
        loops, entries = hl.read_loop_copper(model, static, intent, ctx, RULE_ID)
        found: list[Violation] = []
        checked = 0
        for lp in loops:
            if not lp.paths:
                continue
            checked += 1
            lim = ctx.limit_for("max_vias", PARAMS, [group_key(f"hot_loops/{lp.id}")])
            limit = int(lim.value)
            count = sum(p.via_count for p in lp.paths)
            if count <= limit:
                continue
            fp = static.footprints[lp.row]
            found.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    lp.id,
                    count,
                    limit,
                    "count",
                    lp.at,
                    cost=(count - limit) / (limit + 1),
                    extra={"loop": lp.id, "kind": lp.kind, "complete": lp.complete},
                    limit_ref=lim,
                )
            )
        return found, checked, entries

    def hint(self, v: Violation) -> str:
        return (
            f"hot loop {v.extra.get('loop')} changes layer {v.measured} times (limit {v.limit}); "
            "keep the loop on one layer or use several vias in parallel."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"loop": str(v.extra.get("loop", "")), "change": "vias"})]


REGISTRY.register(PwrLoopVia())
