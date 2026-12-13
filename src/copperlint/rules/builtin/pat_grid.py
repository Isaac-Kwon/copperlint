"""PAT-GRID: the channels sit on the lattice of an array, or across the axis of a mirror.

Per channel other than the reference: ``site`` (the lead's distance to its nearest lattice site; for a
mirror, to the reflection of the reference lead) and ``rotation`` (the lead against the reference lead,
reflected for a mirror). Arrays without a lattice and mirrors with a free axis are not judged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.rules.base import Param, RuleContext, Violation
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin.sym_channel import (
    Entry,
    Found,
    TableRule,
    distinct,
    over_length,
    rot_error,
)
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "pitch_tol_mm": Param(
        0.05,
        "mm",
        "(heuristic) largest distance of a channel lead from its lattice site or mirrored position",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "rot_tol_deg": Param(
        0.0,
        "deg",
        "(heuristic) channel leads keep the reference rotation exactly",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


class PatGrid(TableRule):
    id = "PAT-GRID"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"rename", "local"})
    reason = "no approved layout_patterns entry of kind array with a lattice or mirror with axis_mm"

    def entry(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        raw: Mapping[str, Any],
        table: pat.ChannelTable,
        ctx: RuleContext,
    ) -> Entry | None:
        if table.lattice is None and table.axis_nm is None:
            return None
        return super().entry(static, intent, raw, table, ctx)

    def findings(self, entry: Entry, pose: px.PoseGetter, cache: ShapeCache) -> list[Found]:
        table = entry.table
        limit, tol = entry.nm("pitch_tol_mm"), entry.mdeg("rot_tol_deg")
        ref_lead = table.lead_row(table.reference)
        if ref_lead is None:
            return []
        ref = pat.frame_of(pose, ref_lead)
        out: list[Found] = []
        for k in range(len(table.rows)):
            lead = table.lead_row(k)
            if k == table.reference or lead is None:
                continue
            x, y, rot = pat.frame_of(pose, lead)
            if table.lattice is not None:
                anchor = (ref[0], ref[1])
                col, row = pat.nearest_site(table.lattice, anchor, table.reference, (x, y))
                wx, wy = pat.site_point(table.lattice, anchor, table.reference, col, row)
                wrot = ref[2]
            else:
                assert table.relation is not None and table.axis_nm is not None
                wx, wy, wrot = pat.mirror_about(table.relation, table.axis_nm, ref)
            rows = distinct(lead, ref_lead)
            off = px.hypot_round(x - wx, y - wy)
            if off > limit:
                out.append(over_length(rows, k, "site", off, limit, "pitch_tol_mm"))
            err = rot_error(wrot, rot)
            if err > tol:
                out.append(Found(rows, k, "rotation", err, tol, "deg", err / 90_000, "rot_tol_deg"))
        return out

    def checked(self, entry: Entry) -> int:
        table = entry.table
        return 2 * sum(
            1 for k in range(len(table.rows)) if k != table.reference and table.lead_row(k) is not None
        )

    def hint(self, v: Violation) -> str:
        ref, channel = v.refs[0], v.extra.get("channel")
        if v.extra.get("check") == "rotation":
            return f"{ref} leads channel {channel} with another rotation than the reference channel."
        return (
            f"{ref} leads channel {channel} but is {px.fmt_mm(v.measured)} mm off its site "
            f"(limit {px.fmt_mm(v.limit or 0)} mm); move the whole channel."
        )


REGISTRY.register(PatGrid())
