"""CON-ORIENT: parts keep an orientation a planner states.

An entry lists the parts (``components``, or ``["*"]`` for every part except ``relative_to``, mechanical and
do-not-populate parts) and what is allowed: absolute rotations (``allowed_rot_deg``) or rotations relative to
another part (``relative_to`` and ``delta_deg``: the part's rotation minus the reference's rotation is one of
the listed values). The measure is the smallest angle (millidegrees, modulo 360 degrees) between the part's
rotation and an allowed one. A part is one finding when that angle is more than ``tol_deg`` (default 0); the
cost is ``min(angle / 90 degrees, 2)``. Placement-stage and exact: a move only changes the items of the moved
parts (and of every part of the entry when the moved part is the reference).

Use the named rule instead for a part with an approved anchor rotation (HARD-ANCHOR), or for polarised parts
that should share an orientation (ORIENT); the intent linter reports the anchor case as a duplicate.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import deg_to_mdeg, mdeg_to_deg, normalize_mdeg
from copperlint.rules.base import FixAction, Param, RuleContext, Violation
from copperlint.rules.builtin._con import (
    ConRule,
    FieldError,
    Item,
    PoseOf,
    Val,
    component_rows,
    num,
    part_row,
    skip,
    usable_entries,
)
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.registry import REGISTRY

RULE_ID = "CON-ORIENT"
FULL = 360_000
QUARTER = 90_000

PARAMS: Mapping[str, Param] = {
    "tol_deg": Param(
        0.0,
        "deg",
        "provisional default: an exact orientation; an entry's own tol_deg wins",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class OrientItem(Item):
    part: int
    rel: int | None
    allowed: tuple[int, ...]
    """Absolute rotations (mdeg, normalised) or rotations relative to ``rel``."""
    tol: int


def diff_mdeg(a: int, b: int) -> int:
    """Smallest angle between two rotations, in [0, 180000]."""
    d = (a - b) % FULL
    return min(d, FULL - d)


def targets(it: OrientItem, pose: PoseOf) -> tuple[int, ...]:
    if it.rel is None:
        return it.allowed
    base = pose(it.rel)[2]
    return tuple(normalize_mdeg(base + d) for d in it.allowed)


def nearest(it: OrientItem, pose: PoseOf) -> tuple[int, int]:
    """``(angle to the nearest allowed rotation, that rotation)``; ties go to the smaller rotation."""
    rot = pose(it.part)[2]
    return min((diff_mdeg(rot, t), t) for t in targets(it, pose))


def _angles(entry: Any, name: str) -> tuple[int, ...]:
    raw = as_list(entry.data.get(name))
    if not raw:
        raise FieldError(f"{name} is empty")
    out: list[int] = []
    for v in raw:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise FieldError(f"{name} must be a list of numbers")
        out.append(normalize_mdeg(deg_to_mdeg(v)))
    return tuple(sorted(set(out)))


class ConOrient(ConRule):
    id = RULE_ID
    unit = "deg"
    params: Mapping[str, Param] = PARAMS

    def build(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> tuple[list[Any], Any]:
        default_tol = float(ctx.param("tol_deg", PARAMS))
        out: list[Any] = []
        for entry in usable_entries(RULE_ID, static, intent, ctx, record):
            try:
                rel: int | None = None
                if entry.data.get("relative_to") is not None or entry.data.get("delta_deg") is not None:
                    rel = part_row(static, intent, entry.data.get("relative_to"), "relative_to")
                    allowed = _angles(entry, "delta_deg")
                else:
                    allowed = _angles(entry, "allowed_rot_deg")
                tol_deg = num(entry, "tol_deg")
                tol = deg_to_mdeg(default_tol if tol_deg is None else tol_deg)
                rows = component_rows(
                    static,
                    intent,
                    ctx,
                    entry,
                    frozenset() if rel is None else frozenset((rel,)),
                    record=record,
                    rule_id=RULE_ID,
                )
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
                continue
            for row in rows:
                out.append(OrientItem(entry, (row,) if rel is None else (row, rel), row, rel, allowed, tol))
        return out, None

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        it: OrientItem = item
        angle, _ = nearest(it, pose)
        if angle > it.tol:
            return Val(angle, min(angle / QUARTER, 2.0))
        return Val(angle, 0.0)

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        it: OrientItem = item
        fp = static.footprints[it.part]
        x, y, rot, side = pose(it.part)
        _, to = nearest(it, pose)
        return Violation(
            RULE_ID,
            (fp.key,),
            (fp.ref,),
            f"{it.entry.id}/{fp.key}",
            val.measured,
            it.tol,
            "deg",
            (x, y),
            cost=val.cost,
            side="bottom" if side else "top",
            extra={
                "entry": it.entry.ref,
                "rot_mdeg": rot,
                "to_rot_mdeg": to,
                "relative_to": static.footprints[it.rel].ref if it.rel is not None else "",
                "locked": bool(placement.locked[it.part]),
            },
            limit_ref=it.entry.limit(
                "delta_deg" if it.rel is not None else "allowed_rot_deg",
                ",".join(f"{mdeg_to_deg(a):g}" for a in it.allowed),
            ),
        )

    def hint(self, v: Violation) -> str:
        e = v.extra
        rel = f" relative to {e['relative_to']}" if e.get("relative_to") else ""
        return (
            f"{v.refs[0]} is turned {mdeg_to_deg(v.measured):g} deg away from an allowed orientation{rel} "
            f"({e.get('entry')}); the nearest is {mdeg_to_deg(int(e.get('to_rot_mdeg', 0))):g} deg."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra.get("locked"):
            return []
        return [FixAction("rotate", {"ref": v.refs[0], "rot_deg": int(v.extra.get("to_rot_mdeg", 0)) / 1000})]


REGISTRY.register(ConOrient())
