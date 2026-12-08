# ruff: noqa: E501
"""PWR-LOOP-IMAGE: a hot loop runs over a solid ground plane on the next layer.

The return current of a fast loop spreads in the nearest plane under it and cancels the loop's field, so
the loop inductance falls with the plane's closeness and continuity. For every approved ``hot_loops``
entry the rule follows the shortest copper path of each hop between two parts and, for every straight
piece of it on a copper layer, measures the part not covered by ground plane copper on an adjacent layer
(a layer qualifies when its ground plane covers at least half of the outline, the same gate as the
return-path rules). A loop is reported when the uncovered share of its copper length exceeds
``max_uncovered_ratio``. A hatched or unfilled plane makes the piece unknown, not uncovered.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _hotloop as hl
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._return_common import net_kinds, plane_nets
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-LOOP-IMAGE"
_KEYS: frozenset[KeyKind] = frozenset({"group"})

PARAMS: Mapping[str, Param] = {
    "max_uncovered_ratio": Param(
        0.1,
        "ratio",
        "(heuristic) share of the loop's copper length that may lack a ground plane on an adjacent layer; "
        "vendor notes ask for a solid ground plane on the layer directly under the loop without a share "
        "(TI LM70840-Q1 data sheet, section 8.4.1: use a solid ground plane on the layer beneath the top "
        "layer, which 'minimizes the magnetic field associated with the currents in the switching loops')",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


class PwrLoopImage(sw.RoutedRule):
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
        kinds = net_kinds(ctx)
        planes = plane_nets(ctx, static)
        ground = frozenset(n for n in planes if kinds.get(n) == "ground") or planes
        found: list[Violation] = []
        checked = 0
        for lp in loops:
            total = 0
            bare = Fraction(0)
            unknown = False
            for path in lp.paths:
                pts = path.points
                for a, b in zip(pts, pts[1:], strict=False):
                    if a.layer != b.layer or (a.x, a.y) == (b.x, b.y):
                        continue
                    length = math.hypot(b.x - a.x, b.y - a.y)
                    prof = model.reference_profile((a.x, a.y), (b.x, b.y), a.layer, nets=ground)
                    if prof.unknown and not prof.qualifying:
                        unknown = True
                        continue
                    total += round(length)
                    if not prof.qualifying:
                        bare += Fraction(round(length))
                    else:
                        bare += Fraction(round(length)) * sum(
                            (g1 - g0 for g0, g1 in prof.uncovered), Fraction(0)
                        )
            if unknown:
                ctx.unknown(
                    f"{RULE_ID}:plane_unknown",
                    f"hot loop {lp.id}: a plane on an adjacent layer is hatched or unfilled",
                )
            if total == 0:
                continue
            checked += 1
            lim = ctx.limit_for("max_uncovered_ratio", PARAMS, [group_key(f"hot_loops/{lp.id}")])
            ratio = float(lim.value)
            limit = round(ratio * total)
            measured = round(bare)
            if measured <= limit:
                continue
            fp = static.footprints[lp.row]
            found.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    lp.id,
                    measured,
                    limit,
                    "mm",
                    lp.at,
                    cost=(measured - limit) / total,
                    extra={"loop": lp.id, "kind": lp.kind, "loop_length_nm": total},
                    limit_ref=lim,
                )
            )
        return found, checked, entries

    def hint(self, v: Violation) -> str:
        return (
            f"hot loop {v.extra.get('loop')} has {v.measured / 1e6:.1f} mm of its copper over no ground plane "
            f"(allowed {(v.limit or 0) / 1e6:.1f} mm); fill a ground plane on the adjacent layer under the loop."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"loop": str(v.extra.get("loop", "")), "change": "image_plane"})]


REGISTRY.register(PwrLoopImage())
