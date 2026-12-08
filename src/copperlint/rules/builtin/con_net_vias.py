"""CON-NET-VIAS: a net has no more vias than a given number.

An entry names a ``net`` and ``max_vias``. The measure is the number of vias whose net is that net; the entry
is one finding when it is more than ``max_vias`` and the cost is ``(n - max) / max(1, max)``. Routing-stage:
vias do not move with a part, so ``delta_cost`` is zero and the placer holds the rule at its start value
(``holds_routing``). A board without tracks has nothing to count and the rule is not applicable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin._con import (
    Entry,
    FieldError,
    approved_entries,
    skip,
    usable_entries,
)
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.registry import REGISTRY

RULE_ID = "CON-NET-VIAS"


def _read(static: BoardStatic, entry: Entry) -> tuple[str, int]:
    net = entry.data.get("net")
    if not isinstance(net, str) or not net:
        raise FieldError("net is missing")
    if net not in static.net_index:
        raise FieldError(f"no net named {net!r} on the board")
    raw = entry.data.get("max_vias")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise FieldError("max_vias must be an integer of at least 0")
    return net, raw


class ConNetVias(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Any] = {}
    needs: frozenset[str] = frozenset({"tracks"})

    def _items(
        self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, record: bool
    ) -> list[tuple[Entry, str, int]]:
        out: list[tuple[Entry, str, int]] = []
        for entry in usable_entries(RULE_ID, static, intent, ctx, record):
            try:
                out.append((entry, *_read(static, entry)))
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
        return out

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        if not approved_entries(RULE_ID, intent):
            ctx.not_applicable(f"the intent has no {RULE_ID} constraints")
            return []
        out: list[Violation] = []
        for entry, net, limit in self._items(static, intent, ctx, True):
            vias = sorted(v.at for v in routing.vias if v.net == net)
            n = len(vias)
            if n <= limit:
                continue
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    entry.id,
                    n,
                    limit,
                    "count",
                    vias[limit],
                    cost=(n - limit) / max(1, limit),
                    nets=(net,),
                    extra={"entry": entry.ref},
                    limit_ref=entry.limit("max_vias", limit),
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
        return len(self._items(static, intent, ctx, False)), len(violations)

    def hint(self, v: Violation) -> str:
        return (
            f"{v.nets[0]} has {v.measured} vias, more than the {v.limit} of {v.extra.get('entry')}; "
            "re-route it on fewer layers."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(ConNetVias())
