"""HARD-EDGE-TAB: an edge connector's tab is not on the board edge.

A footprint that carries its own open Edge.Cuts chain (``Footprint.edge_tab``: a card-edge connector's finger
tab) only works on the board edge: both ends of the chain on the outline boundary, the tab bulging out of the
board. The magnitude is how far that is from true: the distance of each chain end from the edge beyond the
tolerance, plus how far the tab tip lies inside the board (a tab turned the wrong way). A chain with no
copper pad inside it is a notch (a jack or RJ45 part the board edge wraps around): its tip belongs inside the
board, and the same measure applies the other way round. The magnitude is 0 for a tab
whose ends sit on the edge, whether the outline already runs around the tab or still passes straight across
its opening; the second case needs the board edge split at the tab ends before KiCad sees a closed outline
(``copperlint place --split-edge-tabs`` does it in the output copy).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RowFinding,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._edge_tab import TabMeasure, bulges_out, measure, tab_points, tip_index
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "tolerance_mm": Param(
        0.05,
        "mm",
        "(heuristic) same as the HARD-ANCHOR edge tolerance; KiCad joins Edge.Cuts ends within 0.01 mm, and "
        "--split-edge-tabs draws the edge to the tab ends exactly, so a small offset only leaves a short jog",
        minimum=0.0,
        keys=frozenset({"part"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True)
class _State(RuleState):
    idx: OutlineIndex
    fps: tuple[Footprint, ...]
    rows: tuple[int, ...]
    """Footprint rows that carry a tab."""
    tips: Mapping[int, int]
    out: Mapping[int, bool]
    """Per tab row: a tab (True) or a notch."""
    tol: tuple[int, ...]
    refs: tuple[Limit, ...]
    terms: tuple[int, ...]


class HardEdgeTab:
    id = "HARD-EDGE-TAB"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def _measure(self, st: _State, row: int, x: int, y: int, rot: int, side: int) -> TabMeasure:
        return measure(st.idx, tab_points(st.fps[row], x, y, rot, side), st.tips[row], st.out[row])

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, self.params)
        refs = tuple(ctx.limit_for("tolerance_mm", self.params, (part_key(fp),)) for fp in static.footprints)
        tol = tuple(mm_to_nm(float(r.value)) for r in refs)
        rows = tuple(i for i, fp in enumerate(static.footprints) if fp.edge_tab is not None)
        tips = {i: tip_index(static.footprints[i].edge_tab or ()) for i in rows}
        out = {i: bulges_out(static.footprints[i]) for i in rows}
        idx = OutlineIndex(placement.outline)
        terms = [0] * len(static.footprints)
        st = _State(idx, static.footprints, rows, tips, out, tol, refs, ())
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        for i in rows:
            terms[i] = self._measure(st, i, xs[i], ys[i], rots[i], sides[i]).shortfall(tol[i])
        return _State(idx, static.footprints, rows, tips, out, tol, refs, tuple(terms))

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
        for i in st.rows:
            m = st.terms[i]
            if m <= 0:
                continue
            fp = static.footprints[i]
            x, y = int(placement.x[i]), int(placement.y[i])
            rot, side = int(placement.rot[i]), int(placement.side[i])
            tm = self._measure(st, i, x, y, rot, side)
            pts = tab_points(fp, x, y, rot, side)
            a, b = pts[0], pts[-1]
            out.append(
                Violation(
                    self.id,
                    (fp.key,),
                    (fp.ref,),
                    "tab",
                    m,
                    st.tol[i],
                    "mm",
                    ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2),
                    magnitude=m,
                    side="bottom" if side == 1 else "top",
                    extra={
                        "ref": fp.ref,
                        "start": tm.start,
                        "end": tm.end,
                        "inward": tm.inward,
                        "notch": not st.out[i],
                        "dx": tm.target[0],
                        "dy": tm.target[1],
                        "locked": bool(placement.locked[i]),
                    },
                    limit_ref=st.refs[i],
                )
            )
        return out

    def row_findings(self, state: RuleState, placement: Placement, rows: Collection[int]) -> list[RowFinding]:
        """``LocalRule``: one finding per tab row, decided by its own pose."""
        assert isinstance(state, _State)
        return [
            RowFinding((i,), (state.fps[i].key,), state.terms[i])
            for i in sorted(set(rows))
            if i in state.tips and state.terms[i] > 0
        ]

    # ------------------------------------------------------------------ search face

    def _new_terms(self, st: _State, move: Move) -> list[int]:
        out: list[int] = []
        for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
            if r not in st.tips:
                out.append(0)
                continue
            out.append(self._measure(st, r, x, y, rot, sd).shortfall(st.tol[r]))
        return out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        if not state.rows or not any(r in state.tips for r in move.rows):
            return Delta(0, 0, 0.0)
        count = mag = 0
        for r, new in zip(move.rows, self._new_terms(state, move), strict=True):
            old = state.terms[r]
            count += (new > 0) - (old > 0)
            mag += new - old
        return Delta(count, mag, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        if not any(r in state.tips for r in move.rows):
            return state
        terms = list(state.terms)
        for r, new in zip(move.rows, self._new_terms(state, move), strict=True):
            terms[r] = new
        return _State(
            state.idx, state.fps, state.rows, state.tips, state.out, state.tol, state.refs, tuple(terms)
        )

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the parts with an edge tab."""
        return sum(1 for fp in static.footprints if fp.edge_tab is not None), len(violations)

    # ------------------------------------------------------------------ report text

    def hint(self, v: Violation) -> str:
        fix = v.extra
        ref = v.refs[0]
        if not fix:
            return f"{ref} edge tab is off the board edge."
        parts: list[str] = []
        if fix["start"] or fix["end"]:
            a, b = nm_to_mm(fix["start"]), nm_to_mm(fix["end"])
            parts.append(f"its ends are {a:g} mm and {b:g} mm from the board edge")
        if fix["inward"]:
            way = ("out of", "inward") if fix.get("notch") else ("into", "outward")
            parts.append(
                f"its tip points {nm_to_mm(fix['inward']):g} mm {way[0]} the board (turn it {way[1]})"
            )
        kind = "edge notch" if fix.get("notch") else "edge tab"
        text = f"{ref} {kind} is not on the board edge: " + "; ".join(parts) + "."
        if fix["locked"]:
            text += " (locked)"
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        fix = v.extra
        if not fix or fix["locked"] or (fix["dx"] == 0 and fix["dy"] == 0):
            return []
        args = {"ref": fix["ref"], "dx_mm": nm_to_mm(fix["dx"]), "dy_mm": nm_to_mm(fix["dy"])}
        return [FixAction("nudge", args)]


REGISTRY.register(HardEdgeTab())
