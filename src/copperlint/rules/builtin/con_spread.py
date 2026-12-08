"""CON-SPREAD: a set of parts fits in a box of a given size.

An entry lists at least two parts (``components``) and ``max_extent_mm``. The measure is the larger of the
width and the height of the box around the union of the members' courtyards (the box around the pads for a
member without a courtyard); sides are ignored. The entry is one finding when the measure is more than
``max_extent_mm``; the cost is the relative excess. Placement-stage and exact: a move only changes the entries
that contain a moved part.

This is an absolute size. PROX-GROUP judges the spread of an approved group against the room its parts need;
an entry that names the same parts as a group is reported by the intent linter as redundant (information).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Param, RuleContext, Violation
from copperlint.rules.builtin._con import (
    ConRule,
    FieldError,
    Item,
    PoseOf,
    Val,
    component_rows,
    mm,
    mm_field,
    over_cost,
    sides_of,
    skip,
    usable_entries,
)
from copperlint.rules.builtin._extent import cover
from copperlint.rules.builtin._soft_common import polygon_box
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "CON-SPREAD"


@dataclass(frozen=True, slots=True)
class SpreadItem(Item):
    max_nm: int
    order: tuple[int, ...]
    """The members in the order the entry lists them (the first is the one the others gather around)."""


def extent(static: BoardStatic, rows: tuple[int, ...], pose: PoseOf) -> int:
    polys = [p for r in rows for p in cover(static.footprints[r], pose(r))]
    if not polys:
        return -1
    x0, y0, x1, y1 = polygon_box(polys)
    return max(x1 - x0, y1 - y0)


class ConSpread(ConRule):
    id = RULE_ID
    unit = "mm"
    params: Mapping[str, Param] = {}

    def build(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> tuple[list[Any], Any]:
        out: list[Any] = []
        for entry in usable_entries(RULE_ID, static, intent, ctx, record):
            try:
                limit = mm_field(entry, "max_extent_mm", required=True)
                assert limit is not None
                if "*" in entry.data.get("components", ()):
                    raise FieldError("components must name the parts; * is not allowed here")
                rows = component_rows(static, intent, ctx, entry, record=record, rule_id=RULE_ID)
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
                continue
            if len(rows) < 2:
                skip(RULE_ID, entry, ctx, record, "fewer than two parts resolve")
                continue
            listed: list[int] = []
            for tok in entry.data.get("components", ()):
                r = resolve_token(static, intent, str(tok))
                if r is not None and r not in listed:
                    listed.append(r)
            out.append(SpreadItem(entry, tuple(rows), limit, tuple(listed)))
        return out, None

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        it: SpreadItem = item
        m = extent(static, it.rows, pose)
        if m < 0:
            return Val(0, 0.0)
        return Val(m, over_cost(m, it.max_nm) if m > it.max_nm else 0.0)

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        it: SpreadItem = item
        first = it.order[0]
        fx, fy = pose(first)[0], pose(first)[1]
        movable = [r for r in it.order[1:] if not placement.locked[r]]
        far = max(
            movable or it.order[1:],
            key=lambda r: ((pose(r)[0] - fx) ** 2 + (pose(r)[1] - fy) ** 2, static.footprints[r].key),
        )
        ordered = sorted(it.rows, key=lambda r: static.footprints[r].key)
        polys = [p for r in it.rows for p in cover(static.footprints[r], pose(r))]
        x0, y0, x1, y1 = polygon_box(polys)
        return Violation(
            RULE_ID,
            tuple(static.footprints[r].key for r in ordered),
            tuple(static.footprints[r].ref for r in ordered),
            it.entry.id,
            val.measured,
            it.max_nm,
            "mm",
            ((x0 + x1) // 2, (y0 + y1) // 2),
            cost=val.cost,
            side=sides_of(it.rows, pose),
            extra={
                "entry": it.entry.ref,
                "farthest": static.footprints[far].ref,
                "first": static.footprints[first].ref,
                "locked": bool(placement.locked[far]),
                "members": len(it.rows),
            },
            limit_ref=it.entry.limit("max_extent_mm", mm(it.max_nm)),
        )

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"The {e.get('members')} parts of {e.get('entry')} span {mm(v.measured):.3f} mm, more than "
            f"{mm(v.limit or 0):.3f} mm; {e.get('farthest')} is the farthest from {e.get('first')}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if e.get("locked") or e.get("farthest") == e.get("first"):
            return []
        return [FixAction("place_adjacent", {"ref": str(e["farthest"]), "target_ref": str(e["first"])})]


REGISTRY.register(ConSpread())
