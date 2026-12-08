"""EDGE-COURTYARD: a courtyard overhangs the board edge while all pad copper stays inside.

The hard rule HARD-OUTLINE reports copper outside the outline. What is left is a courtyard that hangs over
the edge on its own: legal for a plug, switch, module or mounting hole (only the roles in ``check_roles`` are
looked at, and parts with an approved anchor or an edge tab are not reported), a warning for a small
discrete part. A courtyard that covers a cut-out is not an overhang. The finding is ``measured`` = deepest
overhang (nm); the cost is that overhang in millimetres. Overhangs below ``min_overhang_mm`` are library
rounding and are not reported.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Side,
    Tier,
    Violation,
)
from copperlint.rules.builtin._courtyard import ShapeCache, group_box
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.builtin._parts import copper_pieces, fact_roles
from copperlint.rules.builtin.hard_outline import anchor_overhangs, outside_extent
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

NM_PER_MM = 1_000_000

PARAMS: Mapping[str, Param] = {
    "min_overhang_mm": Param(
        0.15,
        "mm",
        "courtyard overhangs of 0.003 to 0.105 mm on 15 public boards were library rounding with every pad "
        "inside (41 parts, none a defect); 0.15 mm is just above the largest",
        minimum=0.0,
        keys=frozenset({"part"}),
        stricter="lower",
    ),
    "exempt": Param(
        False,
        "none",
        "off by default; set per part for a courtyard that is meant to hang over the edge",
        keys=frozenset({"part"}),
        board=False,
    ),
    "check_roles": Param(
        "passive,inductor,diode,transistor,crystal",
        "none",
        "part roles the rule looks at (a part the facts do not list is looked at too); every one of the 41 "
        "courtyard-only overhangs on 15 public boards was deliberate: plugs, switches, antenna modules, "
        "buzzers and mounting holes, so only small discrete parts are checked",
    ),
}


@dataclass(frozen=True)
class _State(RuleState):
    cache: ShapeCache
    idx: OutlineIndex
    min_o: tuple[int, ...]
    """Smallest reported overhang (nm) per row."""
    refs: tuple[Limit, ...]
    exempt: tuple[bool, ...]
    terms: tuple[int, ...]
    """Overhang (nm) per row; 0 when the row is not reported."""
    weight: float


def _term(
    cache: ShapeCache, idx: OutlineIndex, min_o: int, row: int, x: int, y: int, rot: int, sd: int
) -> int:
    placed = cache.place(row, x, y, rot, sd)
    pieces = placed.both
    box = group_box(pieces)
    if box is None or idx.clear_of_edges(box, (pieces[0].x0, pieces[0].y0), 0):
        return 0
    over = outside_extent(idx, pieces, enclosed_holes=False)
    if over <= 0 or over < min_o:
        return 0
    if outside_extent(idx, copper_pieces(cache, row, x, y, rot, sd)) > 0:
        return 0  # copper is out too: HARD-OUTLINE reports it
    return over


def _side(cache: ShapeCache, row: int, sd: int) -> Side:
    placed = cache.place(row, 0, 0, 0, sd)
    if placed.top and placed.bottom:
        return "both"
    return "top" if placed.top else "bottom"


class EdgeCourtyard:
    id = "EDGE-COURTYARD"
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        cache = ShapeCache(static)
        idx = OutlineIndex(placement.outline)
        ctx = with_overrides(ctx, static, intent, PARAMS)
        refs = tuple(ctx.limit_for("min_overhang_mm", PARAMS, (part_key(fp),)) for fp in static.footprints)
        min_o = tuple(mm_to_nm(float(r.value)) for r in refs)
        roles = {r.strip() for r in str(ctx.param("check_roles", PARAMS)).split(",") if r.strip()}
        by_key = fact_roles(ctx.facts)
        anchored = anchor_overhangs(static, intent)
        exempt = tuple(
            (by_key.get(fp.key, "") not in roles and fp.key in by_key)
            or i in anchored
            or fp.edge_tab is not None
            or ctx.limit_for("exempt", PARAMS, (part_key(fp),)).value is True
            for i, fp in enumerate(static.footprints)
        )
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        terms = tuple(
            0 if exempt[i] else _term(cache, idx, min_o[i], i, xs[i], ys[i], rots[i], sides[i])
            for i in range(len(static.footprints))
        )
        return _State(cache, idx, min_o, refs, exempt, terms, ctx.weight)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        out: list[Violation] = []
        for i, fp in enumerate(static.footprints):
            over = st.terms[i]
            if over <= 0:
                continue
            out.append(
                Violation(
                    self.id,
                    (fp.key,),
                    (fp.ref,),
                    "cy",
                    over,
                    st.min_o[i],
                    "mm",
                    (int(placement.x[i]), int(placement.y[i])),
                    cost=over / NM_PER_MM,
                    side=_side(st.cache, i, int(placement.side[i])),
                    extra={"ref": fp.ref, "locked": bool(placement.locked[i])},
                    limit_ref=st.refs[i],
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
        """Instances are the non-exempt parts with a courtyard."""
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        checked = sum(
            1
            for fp, ex in zip(static.footprints, st.exempt, strict=True)
            if not ex and (fp.courtyard_mount or fp.courtyard_opposite)
        )
        return checked, len(violations)

    def _new(self, st: _State, move: Move) -> list[int]:
        return [
            0 if st.exempt[r] else _term(st.cache, st.idx, st.min_o[r], r, x, y, rot, sd)
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        ]

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        d = sum(new - state.terms[r] for r, new in zip(move.rows, self._new(state, move), strict=True))
        return Delta(0, 0, state.weight * d / NM_PER_MM)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        terms = list(state.terms)
        for r, new in zip(move.rows, self._new(state, move), strict=True):
            terms[r] = new
        return _State(
            state.cache, state.idx, state.min_o, state.refs, state.exempt, tuple(terms), state.weight
        )

    def hint(self, v: Violation) -> str:
        text = (
            f"{v.refs[0]} courtyard hangs {nm_to_mm(v.measured):g} mm over the board edge "
            f"(pads are inside; reported from {nm_to_mm(v.limit or 0):g} mm)."
        )
        return text + (" (locked)" if v.extra.get("locked") else "")

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra.get("locked"):
            return []
        return [FixAction("legalise", {"ref": v.refs[0]})]


REGISTRY.register(EdgeCourtyard())
