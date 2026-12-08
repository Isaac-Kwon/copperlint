"""CON-SIDE: parts sit on a given board side.

An entry lists the parts (``components``, or ``["*"]`` for every part except mechanical and do-not-populate
parts) and the wanted side, either ``side: top | bottom`` or ``same_side_as`` (a part: the listed parts follow
it, wherever it is). A part on the other side is one finding with cost 1. Placement-stage and exact: a move
only changes the items of the moved parts (and of every part of the entry when the moved part is the
``same_side_as`` reference).

Use the named rule instead for ``side: top`` on a board that assembles on one side only (SIDE says that
already); the intent linter reports such an entry as redundant.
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
    choice,
    component_rows,
    part_row,
    skip,
    usable_entries,
)
from copperlint.rules.registry import REGISTRY

RULE_ID = "CON-SIDE"
SIDES = ("top", "bottom")


@dataclass(frozen=True, slots=True)
class SideItem(Item):
    part: int
    wanted: int | None
    """0 top, 1 bottom; ``None`` = follow ``follow``."""
    follow: int | None


class ConSide(ConRule):
    id = RULE_ID
    unit = "count"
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
                follow: int | None = None
                wanted: int | None = None
                if entry.data.get("same_side_as") is not None:
                    follow = part_row(static, intent, entry.data.get("same_side_as"), "same_side_as")
                else:
                    wanted = SIDES.index(choice(entry, "side", SIDES))
                rows = component_rows(
                    static,
                    intent,
                    ctx,
                    entry,
                    frozenset() if follow is None else frozenset((follow,)),
                    record=record,
                    rule_id=RULE_ID,
                )
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
                continue
            for row in rows:
                out.append(SideItem(entry, (row,) if follow is None else (row, follow), row, wanted, follow))
        return out, None

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        it: SideItem = item
        want = pose(it.follow)[3] if it.follow is not None else it.wanted
        return Val(1, 1.0) if pose(it.part)[3] != want else Val(0, 0.0)

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        it: SideItem = item
        fp = static.footprints[it.part]
        x, y, _, side = pose(it.part)
        want = pose(it.follow)[3] if it.follow is not None else it.wanted
        return Violation(
            RULE_ID,
            (fp.key,),
            (fp.ref,),
            f"{it.entry.id}/{fp.key}",
            1,
            0,
            "count",
            (x, y),
            cost=1.0,
            side="bottom" if side else "top",
            extra={
                "entry": it.entry.ref,
                "wanted": "bottom" if want else "top",
                "follows": static.footprints[it.follow].ref if it.follow is not None else "",
                "locked": bool(placement.locked[it.part]),
            },
            limit_ref=it.entry.limit(
                "same_side_as" if it.follow is not None else "side",
                str(
                    it.entry.data.get("same_side_as") if it.follow is not None else it.entry.data.get("side")
                ),
            ),
        )

    def hint(self, v: Violation) -> str:
        e = v.extra
        why = f"on the side of {e['follows']}" if e.get("follows") else f"on the {e.get('wanted')} side"
        return f"{v.refs[0]} should be {why} ({e.get('entry')}); flip it in KiCad."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra.get("locked"):
            return []
        return [FixAction("flip", {"ref": v.refs[0], "side": str(v.extra.get("wanted", "top"))})]


REGISTRY.register(ConSide())
