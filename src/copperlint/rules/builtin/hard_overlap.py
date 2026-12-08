"""HARD-OVERLAP: courtyards of two footprints intersect on the same board side.

Every footprint with a courtyard takes part, do-not-populate parts included, except markers (mechanical
parts, fiducials, unnamed ``REF**`` placeholders, parts with no pad on a net) unless ``exempt_markers`` is
off. A pair whose deepest penetration is below ``min_penetration_mm`` is courtyard-grid noise and is not
reported. A footprint without a courtyard is listed as unknown and never stands in with its pads.
``measured`` is the summed overlap area (nm2) on one side, ``magnitude`` the largest penetration depth (nm).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm2_to_mm2, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    KeyKind,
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
from copperlint.rules.builtin._courtyard import (
    Placed,
    ShapeCache,
    SideOverlap,
    courtyard_missing,
    empty_box_arrays,
    group_box,
    groups_overlap,
    overlapping_rows,
    set_row_boxes,
)
from copperlint.rules.builtin._parts import fact_roles, has_nets, is_marker
from copperlint.rules.params import pair_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

NUDGE_MARGIN_NM = 1_000
_SIDE_NAME: tuple[Side, Side] = ("top", "bottom")

Term = tuple[int, int]
Adjacency = Mapping[int, Mapping[int, Term]]
Pair = tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Pen:
    """The deepest penetration (nm) below which an overlap is noise: the board value, and the pairs an
    approved per-instance value changes."""

    default: int
    ref: Limit
    over: Mapping[Pair, int]
    refs: Mapping[Pair, Limit]

    def of(self, pair: Pair) -> int:
        return self.over.get(pair, self.default)

    def ref_of(self, pair: Pair) -> Limit:
        return self.refs.get(pair, self.ref)


@dataclass(frozen=True)
class _State(RuleState):
    cache: ShapeCache
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    locked: tuple[bool, ...]
    placed: tuple[Placed, ...]
    boxes: NDArray[np.int64]
    adj: Adjacency
    exempt: frozenset[tuple[int, int]]
    min_area: int
    min_pen: _Pen
    skip: tuple[bool, ...]
    """Rows that never take part (markers)."""


def _pair_term(min_area: int, min_pen: int, a: Placed, b: Placed) -> Term:
    count = 0
    mag = 0
    for s in (0, 1):
        ga, gb = a.side(s), b.side(s)
        if not ga or not gb:
            continue
        o = groups_overlap(ga, gb)
        if o.area > min_area and o.pen >= min_pen:
            count += 1
            mag += o.pen
    return count, mag


def _terms_for(
    boxes: NDArray[np.int64],
    moved: Mapping[int, Placed],
    lookup: tuple[Placed, ...],
    exempt: frozenset[tuple[int, int]],
    min_area: int,
    min_pen: _Pen,
    skip: tuple[bool, ...],
) -> dict[tuple[int, int], Term]:
    """Non-zero pair terms of the rows in ``moved`` against every other row (pairs between two moved rows
    once). ``boxes`` already holds the new boxes of the moved rows."""
    out: dict[tuple[int, int], Term] = {}
    for r, p in moved.items():
        if skip[r]:
            continue
        cand: set[int] = set()
        for s in (0, 1):
            gb = group_box(p.side(s))
            if gb is not None:
                cand.update(overlapping_rows(boxes, s, gb).tolist())
        cand.discard(r)
        for j in cand:
            if skip[j] or (j in moved and j < r):
                continue
            pair = (r, j) if r < j else (j, r)
            if pair in exempt:
                continue
            t = _pair_term(min_area, min_pen.of(pair), p, moved.get(j) or lookup[j])
            if t[0]:
                out[pair] = t
    return out


def _adjacency(terms: Mapping[tuple[int, int], Term]) -> dict[int, dict[int, Term]]:
    adj: dict[int, dict[int, Term]] = {}
    for (i, j), t in terms.items():
        adj.setdefault(i, {})[j] = t
        adj.setdefault(j, {})[i] = t
    return adj


_KEYS: frozenset[KeyKind] = frozenset({"pair", "part"})

PARAMS: Mapping[str, Param] = {
    "exempt": Param(
        False,
        "none",
        "instance only: the pair (or every pair of the part) is meant to overlap, e.g. a shield can or a "
        "socketed module; set by a limits entry or a KiCad DRC exclusion",
        keys=_KEYS,
        board=False,
    ),
    "min_area_nm2": Param(0, "nm2", "provisional default: any positive overlap counts", minimum=0),
    "min_penetration_mm": Param(
        0.05,
        "mm",
        "courtyards are drawn on a 0.01 mm grid; of 84 overlaps on 15 public boards 16 were 0.05 mm or "
        "less deep (largest 0.049 mm), all of them rounding and library noise",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "exempt_markers": Param(
        True,
        "none",
        "mechanical parts, fiducials, unnamed REF** placeholders and parts with no netted pad carry no "
        "electrical placement; about 14 of 84 overlaps on 15 public boards involved one",
    ),
}


class HardOverlap:
    id = "HARD-OVERLAP"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    # ------------------------------------------------------------------ state

    @staticmethod
    def _instance(static: BoardStatic, ctx: RuleContext) -> tuple[frozenset[tuple[int, int]], _Pen]:
        """Exempt pairs and per-pair penetration limits from the approved per-instance values.

        Only parts and pairs some override names are looked up (``limit_for`` with the pair, then each
        part), so the cost does not grow with the square of the board.
        """
        fps = static.footprints
        parts: set[int] = set()
        pairs: set[Pair] = set()
        index = ctx.overrides
        if index is not None:
            for rule, param, key in index.table:
                if rule != "HARD-OVERLAP" or param not in ("exempt", "min_penetration_mm"):
                    continue
                if key.kind == "part":
                    row = static.index.get(key.value)
                    if row is not None:
                        parts.add(row)
                elif key.kind == "pair":
                    ends = [static.index.get(v.partition("#")[0]) for v in key.value.split("|")]
                    if len(ends) == 2 and ends[0] is not None and ends[1] is not None and ends[0] != ends[1]:
                        pairs.add((min(ends[0], ends[1]), max(ends[0], ends[1])))
        for r in parts:
            pairs.update((min(r, j), max(r, j)) for j in range(len(fps)) if j != r)
        exempt: set[Pair] = set()
        over: dict[Pair, int] = {}
        refs: dict[Pair, Limit] = {}
        for i, j in sorted(pairs):
            keys = (pair_key(part_key(fps[i]), part_key(fps[j])), part_key(fps[i]), part_key(fps[j]))
            if ctx.limit_for("exempt", PARAMS, keys).value is True:
                exempt.add((i, j))
            lim = ctx.limit_for("min_penetration_mm", PARAMS, keys)
            if lim.layer == "instance":
                over[(i, j)] = mm_to_nm(float(lim.value))
                refs[(i, j)] = lim
        base = ctx.limit_for("min_penetration_mm", PARAMS)
        return frozenset(exempt), _Pen(mm_to_nm(float(base.value)), base, over, refs)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, PARAMS)
        n = len(static.footprints)
        cache = ShapeCache(static)
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        placed = tuple(cache.place(i, xs[i], ys[i], rots[i], sides[i]) for i in range(n))
        boxes = empty_box_arrays(n)
        for i, p in enumerate(placed):
            set_row_boxes(boxes, i, p)
        exempt, min_pen = self._instance(static, ctx)
        min_area = int(ctx.param("min_area_nm2", PARAMS))
        skip = self._markers(static, ctx)
        terms = _terms_for(boxes, dict(enumerate(placed)), placed, exempt, min_area, min_pen, skip)
        return _State(
            cache,
            tuple(fp.key for fp in static.footprints),
            tuple(fp.ref for fp in static.footprints),
            tuple(bool(v) for v in placement.locked.tolist()),
            placed,
            boxes,
            _adjacency(terms),
            exempt,
            min_area,
            min_pen,
            skip,
        )

    @staticmethod
    def _markers(static: BoardStatic, ctx: RuleContext) -> tuple[bool, ...]:
        if not ctx.param("exempt_markers", PARAMS):
            return (False,) * len(static.footprints)
        roles = fact_roles(ctx.facts)
        nets = has_nets(static)
        return tuple(is_marker(fp, roles.get(fp.key), nets) for fp in static.footprints)

    # ------------------------------------------------------------------ full evaluation

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        for fp in courtyard_missing(static):
            ctx.unknown(
                "courtyard_missing",
                f"{self.id}: no courtyard, footprint not checked",
                refs=(fp.ref,),
                ids=(fp.key,),
            )
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        out: list[Violation] = []
        for i in sorted(st.adj):
            for j in sorted(k for k in st.adj[i] if k > i):
                a, b = st.placed[i], st.placed[j]
                for s in (0, 1):
                    ga, gb = a.side(s), b.side(s)
                    if not ga or not gb:
                        continue
                    o = groups_overlap(ga, gb)
                    if o.area <= st.min_area or o.pen < st.min_pen.of((i, j)):
                        continue
                    ids = (st.keys[i], st.keys[j])
                    disc = _SIDE_NAME[s]
                    at = (div_round(o.box[0] + o.box[2], 2), div_round(o.box[1] + o.box[3], 2))
                    out.append(
                        Violation(
                            self.id,
                            ids,
                            (st.refs[i], st.refs[j]),
                            disc,
                            o.area,
                            0,
                            "mm2",
                            at,
                            magnitude=o.pen,
                            side=disc,
                            limit_ref=st.min_pen.ref_of((i, j)),
                            extra=self._fix_for(st, i, j, o, a_wins=st.locked[j] and not st.locked[i]),
                        )
                    )
        return out

    @staticmethod
    def _fix_for(st: _State, i: int, j: int, o: SideOverlap, a_wins: bool) -> dict[str, Any]:
        both = st.locked[i] and st.locked[j]
        step = o.pen + NUDGE_MARGIN_NM
        # Direction that moves part i out of part j along the shortest way; part j moves the other way.
        sign = o.sign if a_wins else -o.sign
        dx, dy = (sign * step, 0) if o.axis_x else (0, sign * step)
        return {"nudge_ref": st.refs[i] if a_wins else st.refs[j], "dx": dx, "dy": dy, "both_locked": both}

    # ------------------------------------------------------------------ search face

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        moved, boxes = self._moved(state, move)
        rows = set(move.rows)
        old_c = old_m = 0
        for r in move.rows:
            for j, (c, m) in state.adj.get(r, {}).items():
                if j in rows and j < r:
                    continue
                old_c += c
                old_m += m
        new = _terms_for(boxes, moved, state.placed, state.exempt, state.min_area, state.min_pen, state.skip)
        new_c = sum(t[0] for t in new.values())
        new_m = sum(t[1] for t in new.values())
        return Delta(new_c - old_c, new_m - old_m, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        moved, boxes = self._moved(state, move)
        new = _terms_for(boxes, moved, state.placed, state.exempt, state.min_area, state.min_pen, state.skip)
        adj: dict[int, Mapping[int, Term]] = dict(state.adj)
        for r in move.rows:
            for j in list(adj.get(r, {})):
                if j not in moved:
                    inner = dict(adj[j])
                    del inner[r]
                    if inner:
                        adj[j] = inner
                    else:
                        del adj[j]
            adj.pop(r, None)
        for (i, j), t in new.items():
            for a, b in ((i, j), (j, i)):
                inner = dict(adj.get(a, {}))
                inner[b] = t
                adj[a] = inner
        placed = list(state.placed)
        for r, p in moved.items():
            placed[r] = p
        return _State(
            state.cache,
            state.keys,
            state.refs,
            state.locked,
            tuple(placed),
            boxes if len(move.rows) > 1 else _with_boxes(state.boxes, moved),
            adj,
            state.exempt,
            state.min_area,
            state.min_pen,
            state.skip,
        )

    @staticmethod
    def _moved(state: _State, move: Move) -> tuple[dict[int, Placed], NDArray[np.int64]]:
        moved = {
            r: state.cache.place(r, x, y, rot, sd)
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        if len(moved) == 1:
            return moved, state.boxes  # the moved row's own old box is excluded by the query
        return moved, _with_boxes(state.boxes, moved)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the non-marker parts with a courtyard; one fires when in an overlapping pair."""
        skip = self._markers(static, ctx)
        missing = {fp.key for fp in courtyard_missing(static)}
        checked = sum(
            1 for fp, sk in zip(static.footprints, skip, strict=True) if not sk and fp.key not in missing
        )
        return checked, len({i for v in violations for i in v.ids})

    # ------------------------------------------------------------------ report text

    def hint(self, v: Violation) -> str:
        text = (
            f"{v.refs[0]} and {v.refs[1]} courtyards overlap on {v.side} by "
            f"{nm2_to_mm2(v.measured):g} mm² (needs {nm_to_mm(v.magnitude or 0):g} mm separation)."
        )
        if v.extra.get("both_locked"):
            text += " Both parts are locked."
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if not v.extra or v.extra["both_locked"]:
            return []
        ref, dx, dy = v.extra["nudge_ref"], v.extra["dx"], v.extra["dy"]
        return [
            FixAction("nudge", {"ref": ref, "dx_mm": nm_to_mm(dx), "dy_mm": nm_to_mm(dy)}),
            FixAction("legalise", {"ref": ref}),
        ]


def _with_boxes(boxes: NDArray[np.int64], moved: Mapping[int, Placed]) -> NDArray[np.int64]:
    out = boxes.copy()
    for r, p in moved.items():
        set_row_boxes(out, r, p)
    return out


REGISTRY.register(HardOverlap())
