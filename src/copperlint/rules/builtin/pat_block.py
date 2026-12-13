"""PAT-BLOCK: the channel blocks of an array or mirror do not interleave.

A channel's box is the union of its members' courtyard boxes. A member of one channel whose box overlaps
the interior of another channel's box is one finding per other channel, measured as the penetration depth
``min(overlap width, overlap height)``.
"""

from __future__ import annotations

from collections.abc import Mapping

from copperlint.rules.base import Param, Violation
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin.sym_channel import Entry, Found, TableRule, distinct, over_length
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "overlap_tol_mm": Param(
        0.0,
        "mm",
        "(heuristic) depth a part may reach into the box of another channel",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


class PatBlock(TableRule):
    id = "PAT-BLOCK"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"translation", "rotation90", "rename", "local"})

    def findings(self, entry: Entry, pose: px.PoseGetter, cache: ShapeCache) -> list[Found]:
        table = entry.table
        limit = entry.nm("overlap_tol_mm")
        boxes = [pat.channel_box(cache, table, pose, k) for k in range(len(table.rows))]
        out: list[Found] = []
        for k in range(len(table.rows)):
            for _, row in table.members(k):
                box = pat.part_box(cache, row, *pose(row))
                if box is None:
                    continue
                for other, block in enumerate(boxes):
                    if other == k or block is None:
                        continue
                    depth = min(
                        min(box[2], block[2]) - max(box[0], block[0]),
                        min(box[3], block[3]) - max(box[1], block[1]),
                    )
                    if depth > limit:
                        rows = distinct(row, *(r for _, r in table.members(other)))
                        check = f"overlap:{table.channel_ids[other]}"
                        out.append(over_length(rows, k, check, depth, limit, "overlap_tol_mm"))
        return out

    def checked(self, entry: Entry) -> int:
        table = entry.table
        return sum(len(table.members(k)) for k in range(len(table.rows))) * (len(table.rows) - 1)

    def hint(self, v: Violation) -> str:
        other = str(v.extra.get("check")).partition(":")[2]
        return (
            f"{v.refs[0]} (channel {v.extra.get('channel')}) reaches {px.fmt_mm(v.measured)} mm into the "
            f"block of channel {other}; keep each channel's parts together."
        )


REGISTRY.register(PatBlock())
