"""CON-DIST: a distance between two parts or pins that a planner states.

An entry names two ends (``a``, ``b``: a part, or a pin of a part) and an upper and / or lower bound
(``max_mm``, ``min_mm``). What is measured is the entry's ``measure``:

* ``pad_centre`` (default): the smallest distance between pad centres of the two ends, through the board
  when the parts are on different sides (as the proximity rules measure);
* ``pad_gap``: the smallest planar gap between the pad boxes;
* ``courtyard_gap``: the planar gap between the courtyards (0 when they touch or overlap; a part without a
  courtyard counts as the box around its pads);
* ``origin``: the planar distance between the footprint origins.

A pin end with several pads (a pin function shared by pads) uses all of them; a part end uses all its pads.
The cost is the relative excess over ``max_mm`` or the relative shortfall under ``min_mm``. Placement-stage
and exact: a move only changes the entries that name a moved part.

Use the named rule instead for a decoupling capacitor of a supply pin, a crystal or its load capacitors, a
protection part at a connector, or a pair an approved ``proximity_rules`` entry already covers; the intent
linter reports those entries as duplicates.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.geometry import dist, gap, pad_box_on_board, through_board
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Param, RuleContext, Violation
from copperlint.rules.builtin._con import (
    ConRule,
    Entry,
    FieldError,
    Item,
    PoseOf,
    Val,
    choice,
    endpoint,
    mm,
    mm_field,
    over_cost,
    pin_text,
    skip,
    unit_step,
    usable_entries,
)
from copperlint.rules.builtin._extent import cover
from copperlint.rules.builtin._prox import pad_centre
from copperlint.rules.registry import REGISTRY

RULE_ID = "CON-DIST"
MEASURES = ("pad_centre", "pad_gap", "courtyard_gap", "origin")

PARAMS: Mapping[str, Param] = {
    "measure_default": Param(
        "pad_centre",
        "none",
        "provisional default: the pad-centre distance the proximity rules use; an entry's own measure wins",
        choices=MEASURES,
    ),
}


@dataclass(frozen=True, slots=True)
class DistItem(Item):
    a: int
    b: int
    pads_a: tuple[int, ...] | None
    pads_b: tuple[int, ...] | None
    pin_a: str | None
    pin_b: str | None
    max_nm: int | None
    min_nm: int | None
    measure: str


@dataclass(frozen=True, slots=True)
class _Aux:
    thickness: int


def _box_gap2(p: Any, q: Any) -> int:
    lo_p, hi_p = p.pts.min(axis=0), p.pts.max(axis=0)
    lo_q, hi_q = q.pts.min(axis=0), q.pts.max(axis=0)
    dx = max(0, int(lo_q[0]) - int(hi_p[0]), int(lo_p[0]) - int(hi_q[0]))
    dy = max(0, int(lo_q[1]) - int(hi_p[1]), int(lo_p[1]) - int(hi_q[1]))
    return dx * dx + dy * dy


def distance(static: BoardStatic, aux: _Aux, it: DistItem, pose: PoseOf) -> tuple[int, tuple[int, int]]:
    """``(distance, (pad a, pad b))`` of the two ends at ``pose`` (pad indices are -1 for a measure that
    does not pick pads); -1 when there is nothing to measure."""
    fa, fb = static.footprints[it.a], static.footprints[it.b]
    pa, pb = pose(it.a), pose(it.b)
    if it.measure == "origin":
        return dist((pa[0], pa[1]), (pb[0], pb[1])), (-1, -1)
    if it.measure == "courtyard_gap":
        best: int | None = None
        for x in cover(fa, pa):
            for y in cover(fb, pb):
                d = gap(x, y)
                best = d if best is None else min(best, d)
        return (-1 if best is None else best), (-1, -1)
    ia = it.pads_a if it.pads_a is not None else tuple(range(len(fa.pads)))
    ib = it.pads_b if it.pads_b is not None else tuple(range(len(fb.pads)))
    if not ia or not ib:
        return -1, (-1, -1)
    if it.measure == "pad_centre":
        ca = [(i, pad_centre(fa, i, pa)) for i in ia]
        cb = [(j, pad_centre(fb, j, pb)) for j in ib]
        t2 = aux.thickness * aux.thickness if pa[3] != pb[3] else 0
        best2: tuple[int, int, int] | None = None
        for i, p in ca:
            for j, q in cb:
                d2 = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + t2
                if best2 is None or d2 < best2[0]:
                    best2 = (d2, i, j)
        assert best2 is not None
        i, j = best2[1], best2[2]
        return through_board(pad_centre(fa, i, pa), pa[3], pad_centre(fb, j, pb), pb[3], aux.thickness), (
            i,
            j,
        )
    # pad_gap: planar gap of the pad boxes; exact gap only for pairs the box gap cannot rule out
    boxes_a = [(i, pad_box_on_board(fa.pads[i], pa[0], pa[1], pa[2], pa[3])) for i in ia]
    boxes_b = [(j, pad_box_on_board(fb.pads[j], pb[0], pb[1], pb[2], pb[3])) for j in ib]
    cand = sorted((_box_gap2(p, q), i, j, p, q) for i, p in boxes_a for j, q in boxes_b)
    best_d: int | None = None
    pair = (-1, -1)
    for lb2, i, j, p, q in cand:
        if best_d is not None and lb2 >= best_d * best_d:
            break
        d = gap(p, q)
        if best_d is None or d < best_d:
            best_d, pair = d, (i, j)
    return (-1 if best_d is None else best_d), pair


def _adjacent(ref: str, target: str, pad: str) -> FixAction:
    args: dict[str, str] = {"ref": ref, "target_ref": target}
    if pad:
        args["target_pin"] = pad
    return FixAction("place_adjacent", args)


class ConDist(ConRule):
    id = RULE_ID
    unit = "mm"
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
        default = str(ctx.param("measure_default", PARAMS))
        out: list[Any] = []
        for entry in usable_entries(RULE_ID, static, intent, ctx, record):
            try:
                out.append(self._item(static, intent, entry, default))
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
        return out, _Aux(static.stackup.board_thickness)

    @staticmethod
    def _item(static: BoardStatic, intent: Mapping[str, Any], entry: Entry, default: str) -> DistItem:
        a, pads_a, pin_a = endpoint(static, intent, entry.data.get("a"), "a")
        b, pads_b, pin_b = endpoint(static, intent, entry.data.get("b"), "b")
        if a == b:
            raise FieldError("a and b are the same part")
        hi, lo = mm_field(entry, "max_mm"), mm_field(entry, "min_mm")
        if hi is None and lo is None:
            raise FieldError("needs max_mm or min_mm")
        if hi is not None and lo is not None and lo > hi:
            raise FieldError("min_mm is larger than max_mm")
        measure = choice(entry, "measure", MEASURES, default)
        if measure in ("pad_centre", "pad_gap"):
            for row, pads in ((a, pads_a), (b, pads_b)):
                if pads is None and not static.footprints[row].pads:
                    raise FieldError(f"{static.footprints[row].ref} has no pads to measure from")
        return DistItem(entry, (a, b), a, b, pads_a, pads_b, pin_a, pin_b, hi, lo, measure)

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        it: DistItem = item
        d, pair = distance(static, aux, it, pose)
        if d < 0:
            return Val(0, 0.0, pair)
        if it.max_nm is not None and d > it.max_nm:
            return Val(d, over_cost(d, it.max_nm), pair)
        if it.min_nm is not None and d < it.min_nm:
            return Val(d, (it.min_nm - d) / it.min_nm, pair)
        return Val(d, 0.0, pair)

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        it: DistItem = item
        fa, fb = static.footprints[it.a], static.footprints[it.b]
        pa, pb = pose(it.a), pose(it.b)
        too_far = it.max_nm is not None and val.measured > it.max_nm
        field = "max_mm" if too_far else "min_mm"
        bound = it.max_nm if too_far else it.min_nm
        assert bound is not None
        pins: list[str] = []
        ia, ib = val.info
        if it.pin_a is not None and ia >= 0:
            pins.append(pin_text(fa, ia))
        if it.pin_b is not None and ib >= 0:
            pins.append(pin_text(fb, ib))
        dx, dy = (0, 0) if too_far else unit_step(pa[0] - pb[0], pa[1] - pb[1], bound - val.measured)
        sides = {pa[3], pb[3]}
        return Violation(
            RULE_ID,
            (fa.key, fb.key),
            (fa.ref, fb.ref),
            it.entry.id,
            val.measured,
            bound,
            "mm",
            ((pa[0] + pb[0]) // 2, (pa[1] + pb[1]) // 2),
            cost=val.cost,
            side="both" if len(sides) == 2 else ("bottom" if sides == {1} else "top"),
            pins=tuple(pins),
            extra={
                "entry": it.entry.ref,
                "bound": "max" if too_far else "min",
                "measure": it.measure,
                "pin_a": it.pin_a or "",
                "pin_b": it.pin_b or "",
                "dx": dx,
                "dy": dy,
                "locked_a": bool(placement.locked[it.a]),
                "locked_b": bool(placement.locked[it.b]),
                "pad_b": fb.pads[ib].number if ib >= 0 else "",
                "pad_a": fa.pads[ia].number if ia >= 0 else "",
            },
            limit_ref=it.entry.limit(field, mm(bound)),
        )

    def hint(self, v: Violation) -> str:
        e = v.extra
        a = f"{v.refs[0]}.{e['pin_a']}" if e.get("pin_a") else v.refs[0]
        b = f"{v.refs[1]}.{e['pin_b']}" if e.get("pin_b") else v.refs[1]
        word = "farther apart than" if e.get("bound") == "max" else "closer together than"
        return (
            f"{a} and {b} are {mm(v.measured):.3f} mm apart ({e.get('measure')}), {word} the "
            f"{mm(v.limit or 0):.3f} mm of {e.get('entry')}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if e.get("bound") == "max":
            if not e.get("locked_a"):
                return [_adjacent(v.refs[0], v.refs[1], str(e.get("pad_b", "")) if e.get("pin_b") else "")]
            if not e.get("locked_b"):
                return [_adjacent(v.refs[1], v.refs[0], str(e.get("pad_a", "")) if e.get("pin_a") else "")]
            return []
        if e.get("locked_a"):
            return []
        return [
            FixAction(
                "nudge",
                {"ref": v.refs[0], "dx_mm": int(e.get("dx", 0)) / 1e6, "dy_mm": int(e.get("dy", 0)) / 1e6},
            )
        ]


REGISTRY.register(ConDist())
