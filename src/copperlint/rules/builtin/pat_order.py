"""PAT-ORDER: the channels of an array come in traversal order.

With a lattice: a channel whose lead's nearest site has another traversal rank than the channel
(measured: the rank difference). Without one, the order direction comes from ``order_from`` (the edge of a
rail, or the axis / lattice of a chain) and two adjacent channels inverted along it are a finding
(measured: the backwards distance). Arrays with neither are not judged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin.sym_channel import Entry, Found, TableRule, distinct, over_length
from copperlint.rules.registry import REGISTRY

_HEADING: Mapping[str, tuple[int, int]] = {"E": (0, 1), "W": (0, -1), "S": (1, 1), "N": (1, -1)}
"""Board axes, y down: ``(coordinate, sign)`` of a compass direction."""


def _order_axis(
    static: BoardStatic, intent: Mapping[str, Any], raw: Mapping[str, Any]
) -> tuple[int, int] | None:
    source = px.as_map(raw.get("order_from"))
    for key, kind in (("rail", "edge_rail"), ("chain", "chain")):
        for other in pat.pattern_entries(static, intent, (kind,)):
            if key not in source or other.get("id") != source[key]:
                continue
            if kind == "edge_rail":
                sign = 1 if other.get("ascending", True) else -1
                return (0 if other.get("edge") in ("N", "S") else 1), sign
            if "axis" in other:
                return _HEADING[str(other["axis"])]
            lattice = px.as_map(other.get("lattice"))
            if "pitch_mm" in lattice:
                x, y = lattice["pitch_mm"]
                along = 0 if abs(x) >= abs(y) else 1
                return along, -1 if (x, y)[along] < 0 else 1
    return None


class PatOrder(TableRule):
    id = "PAT-ORDER"
    invariants = frozenset({"translation", "rename", "local"})
    reason = "no approved layout_patterns array entry with a lattice or an order_from direction"

    def entry(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        raw: Mapping[str, Any],
        table: pat.ChannelTable,
        ctx: RuleContext,
    ) -> Entry | None:
        if table.kind != "array":
            return None
        if table.lattice is not None:
            return Entry(table, {})
        axis = _order_axis(static, intent, raw)
        return None if axis is None else Entry(table, {}, axis)

    def findings(self, entry: Entry, pose: px.PoseGetter, cache: ShapeCache) -> list[Found]:
        table = entry.table
        out: list[Found] = []
        if table.lattice is not None:
            ref_lead = table.lead_row(table.reference)
            if ref_lead is None:
                return []
            anchor = pose(ref_lead)[:2]
            for k in range(len(table.rows)):
                lead = table.lead_row(k)
                if k == table.reference or lead is None:
                    continue
                site = pat.nearest_site(table.lattice, anchor, table.reference, pose(lead)[:2])
                diff = abs(pat.rank_of(table.lattice, *site) - k)
                if diff:
                    rows = distinct(lead, ref_lead)
                    out.append(Found(rows, k, "order", diff, 0, "count", float(diff)))
            return out
        assert entry.axis is not None
        along, sign = entry.axis
        for k in range(1, len(table.rows)):
            before, lead = table.lead_row(k - 1), table.lead_row(k)
            if before is None or lead is None:
                continue
            back = sign * (pose(before)[along] - pose(lead)[along])
            if back > 0:
                out.append(over_length(distinct(lead, before), k, "order", back, 0, None))
        return out

    def checked(self, entry: Entry) -> int:
        return len(entry.table.rows) - 1

    def hint(self, v: Violation) -> str:
        ref, channel = v.refs[0], v.extra.get("channel")
        if v.unit == "count":
            return (
                f"{ref} leads channel {channel} but sits {v.measured} place(s) out of order; "
                "put the channels in order."
            )
        return (
            f"{ref} leads channel {channel} but is {px.fmt_mm(v.measured)} mm behind the channel before it."
        )


REGISTRY.register(PatOrder())
