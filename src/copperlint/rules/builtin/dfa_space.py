"""DFA-SPACE: assembly spacing between neighbouring parts on the same side.

The required courtyard gap of a pair is the largest of a base gap, a height shadow (off unless ``height_term``
is set: ``k`` times the height difference, when both heights are known and differ by at least ``min_dh``)
and the fab profile's component spacing. A pair with less gap than that is one violation; the cost is
the relative shortfall.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import gap, pad_box_on_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Polygon, Routing
from copperlint.core.units import div_round, mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._soft_common import (
    Pose,
    fact_components,
    mount_polygons,
    polygon_box,
    poses,
)
from copperlint.rules.params import pair_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "gap_mm": Param(
        0.0,
        "mm",
        "provisional default; courtyards already include an assembly margin",
        keys=frozenset({"pair", "part"}),
        stricter="higher",
    ),
    "height_term": Param(
        False,
        "none",
        "off by default: on 15 public boards the gap between neighbours is below 0.15 x the height "
        "difference for 15 % of pairs, so any useful k fires on ordinary human spacing; turn it on "
        "to ask for height shadows",
    ),
    "k": Param(
        0.03,
        "none",
        "5th percentile of gap / height difference over 535 neighbouring pairs on 13 public boards "
        "(0.025, rounded up); used only when height_term is on",
        minimum=0.0,
    ),
    "min_dh_mm": Param(
        2.0,
        "mm",
        "below this height difference no shadow term applies; raised from 1 mm after tall through-hole "
        "parts beside small chips produced most firings on 15 public boards (validity run)",
    ),
    "fab_spacing_basis": Param("courtyard", "none", "provisional default; 'pad' compares pad copper instead"),
    "shadow_reach_mm": Param(10.0, "mm", "provisional default; broad-phase limit for the height term"),
}
FAB_VALUE = "min_component_spacing"
FAR = 1 << 40


@dataclass(frozen=True, slots=True)
class Term:
    disc: str
    """``cy`` or ``pad``."""
    gap: int
    required: int
    reason: str
    ref: Limit | None
    """The limit behind ``required``: the gap, the height factor or the fab spacing."""
    box: tuple[int, int, int, int]
    """Boxes of the two parts' courtyards, to place the finding."""


@dataclass(frozen=True)
class DfaState(RuleState):
    pose: tuple[Pose, ...]
    polys: tuple[tuple[Polygon, ...], ...]
    pads: tuple[tuple[Polygon, ...], ...]
    boxes: NDArray[np.int64]
    """``(n, 4)`` courtyard boxes; rows without a courtyard sit far away."""
    height: tuple[int | None, ...]
    fps: tuple[Footprint, ...]
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    base: int
    """Board-wide base gap (nm)."""
    base_of: Callable[[int, int], tuple[int, Limit]]
    """Base gap (nm) and its source for the pair of rows; reads per-part and per-pair values."""
    k_ref: Limit
    fab_ref: Limit | None
    k_ppm: int
    min_dh: int
    fab: int
    pad_basis: bool
    reach: int
    margin: int
    """Largest gap any pair can require."""
    weight: float


def _row(
    state_fp: Footprint, pose: Pose, pad_basis: bool
) -> tuple[tuple[Polygon, ...], tuple[Polygon, ...], tuple[int, int, int, int]]:
    polys = mount_polygons(state_fp, pose)
    pads = (
        tuple(pad_box_on_board(p, pose[0], pose[1], pose[2], pose[3]) for p in state_fp.pads)
        if pad_basis
        else ()
    )
    box = polygon_box(polys) if polys else (FAR, FAR, FAR + 1, FAR + 1)
    return polys, pads, box


def build_state(
    static: BoardStatic, placement: Placement, ctx: RuleContext, intent: Mapping[str, Any] | None = None
) -> DfaState:
    ctx = with_overrides(ctx, static, intent or {}, PARAMS)
    comps = fact_components(ctx.facts)
    heights: list[int | None] = []
    for fp in static.footprints:
        row = comps.get(fp.key)
        if row is None:
            heights.append(fp.height)
        elif row.get("height_nm") is not None:
            heights.append(int(row["height_nm"]))
        elif row.get("height_mm") is not None:
            heights.append(mm_to_nm(float(row["height_mm"])))
        else:
            heights.append(None)
    base_ref = ctx.limit_for("gap_mm", PARAMS)
    base = mm_to_nm(float(base_ref.value))
    fps = static.footprints
    memo: dict[tuple[int, int], tuple[int, Limit]] = {}

    def base_of(i: int, j: int) -> tuple[int, Limit]:
        slot = (i, j) if i < j else (j, i)
        got = memo.get(slot)
        if got is None:
            a, b = fps[slot[0]], fps[slot[1]]
            keys: tuple[InstanceKey, ...] = (
                pair_key(part_key(a), part_key(b)),
                part_key(a),
                part_key(b),
            )
            ref = ctx.limit_for("gap_mm", PARAMS, keys)
            got = memo[slot] = (mm_to_nm(float(ref.value)), ref)
        return got

    # the widest gap any instance value asks for bounds the neighbour search
    widest = max(
        (
            mm_to_nm(float(o.value))
            for (rule, name, _), group in (ctx.overrides.table.items() if ctx.overrides else ())
            if rule == ctx.rule_id and name == "gap_mm"
            for o in group
            if not o.stale
        ),
        default=0,
    )
    k_ref = ctx.limit_for("k", PARAMS)
    k_ppm = round(float(k_ref.value) * 1_000_000) if ctx.param("height_term", PARAMS) else 0
    min_dh = mm_to_nm(float(ctx.param("min_dh_mm", PARAMS)))
    reach = mm_to_nm(float(ctx.param("shadow_reach_mm", PARAMS)))
    values = ctx.fab.get("values", {})
    fab = 0
    fab_ref: Limit | None = None
    if isinstance(values, Mapping) and FAB_VALUE in values:
        fab_mm = ctx.fab_value(
            FAB_VALUE, unit="mm", default=0.0, default_source="no fab spacing; rule default"
        )
        fab = mm_to_nm(fab_mm)
        fab_ref = Limit(FAB_VALUE, fab_mm, "fab")
    pad_basis = str(ctx.param("fab_spacing_basis", PARAMS)) == "pad"
    known = [h for h in heights if h is not None]
    max_dh = max(known) - min(known) if known else 0
    shadow_max = div_round(max_dh * k_ppm, 1_000_000) if max_dh >= min_dh else 0
    pose = poses(placement)
    rows = [_row(fp, pose[i], pad_basis and fab > 0) for i, fp in enumerate(static.footprints)]
    boxes = np.array([r[2] for r in rows], dtype=np.int64).reshape(-1, 4)
    return DfaState(
        pose,
        tuple(r[0] for r in rows),
        tuple(r[1] for r in rows),
        boxes,
        tuple(heights),
        static.footprints,
        tuple(fp.key for fp in static.footprints),
        tuple(fp.ref for fp in static.footprints),
        base,
        base_of,
        k_ref,
        fab_ref,
        k_ppm,
        min_dh,
        fab,
        pad_basis,
        reach,
        max(base, widest, shadow_max, fab),
        ctx.weight,
    )


def _required(
    s: DfaState, hi: int | None, hj: int | None, rows: tuple[int, int]
) -> tuple[int, str, Limit | None]:
    base, base_ref = s.base_of(*rows)
    shadow = 0
    if hi is not None and hj is not None:
        dh = abs(hi - hj)
        if dh >= s.min_dh:
            shadow = div_round(dh * s.k_ppm, 1_000_000)
    fab = 0 if s.pad_basis else s.fab
    best = max(base, shadow, fab)
    if best == 0:
        return 0, "base gap", base_ref
    if shadow == best:
        return best, "height difference", s.k_ref
    if fab == best:
        return best, "fab spacing", s.fab_ref
    return best, "base gap", base_ref


def _box_d2(a: NDArray[np.int64], b: NDArray[np.int64]) -> int:
    dx = max(0, int(a[0]) - int(b[2]), int(b[0]) - int(a[2]))
    dy = max(0, int(a[1]) - int(b[3]), int(b[1]) - int(a[3]))
    return dx * dx + dy * dy


def _min_gap(pa: tuple[Polygon, ...], pb: tuple[Polygon, ...]) -> int:
    return min(gap(a, b) for a in pa for b in pb)


def _terms(s: DfaState, view: _View, i: int, j: int) -> list[Term]:
    """Spacing findings of one pair (same side, both with courtyards)."""
    out: list[Term] = []
    g_req, reason, ref = _required(s, s.height[i], s.height[j], (i, j))
    bi, bj = view.boxes[i], view.boxes[j]
    box = (
        int(min(bi[0], bj[0])),
        int(min(bi[1], bj[1])),
        int(max(bi[2], bj[2])),
        int(max(bi[3], bj[3])),
    )
    if g_req > 0 and _box_d2(bi, bj) < g_req * g_req and view.polys[i] and view.polys[j]:
        g = _min_gap(view.polys[i], view.polys[j])
        if g < g_req:
            out.append(Term("cy", g, g_req, reason, ref, box))
    if (
        s.pad_basis
        and s.fab > 0
        and view.pads[i]
        and view.pads[j]
        and _box_d2(bi, bj) < (s.fab + s.margin) ** 2
    ):
        g = _min_gap(view.pads[i], view.pads[j])
        if g < s.fab:
            out.append(Term("pad", g, s.fab, "fab spacing", s.fab_ref, box))
    return out


@dataclass(frozen=True, slots=True)
class _View:
    side: NDArray[np.int64]
    boxes: NDArray[np.int64]
    polys: tuple[tuple[Polygon, ...], ...]
    pads: tuple[tuple[Polygon, ...], ...]


def _view_of(s: DfaState) -> _View:
    side = np.array([p[3] for p in s.pose], dtype=np.int64)
    return _View(side, s.boxes, s.polys, s.pads)


def _view_after(s: DfaState, move: Move) -> _View:
    side = np.array([p[3] for p in s.pose], dtype=np.int64)
    boxes = s.boxes.copy()
    polys = list(s.polys)
    pads = list(s.pads)
    for k, r in enumerate(move.rows):
        p, q, b = _row(s.fps[r], (move.x[k], move.y[k], move.rot[k], move.side[k]), s.pad_basis and s.fab > 0)
        polys[r], pads[r], boxes[r] = p, q, b
        side[r] = move.side[k]
    return _View(side, boxes, tuple(polys), tuple(pads))


def _neighbours(s: DfaState, view: _View, r: int) -> list[int]:
    """Rows on the same side whose box lies within the margin of row ``r``'s box."""
    b = view.boxes
    m = s.margin + (s.fab if s.pad_basis else 0)
    hit = (
        (b[:, 0] <= b[r, 2] + m)
        & (b[:, 2] >= b[r, 0] - m)
        & (b[:, 1] <= b[r, 3] + m)
        & (b[:, 3] >= b[r, 1] - m)
        & (view.side == view.side[r])
    )
    hit[r] = False
    return np.nonzero(hit)[0].tolist()


def _cost_of(s: DfaState, view: _View, rows: set[int]) -> float:
    seen: set[tuple[int, int]] = set()
    costs: list[float] = []
    for r in sorted(rows):
        if not view.polys[r]:
            continue
        for j in _neighbours(s, view, r):
            pair = (min(r, j), max(r, j))
            if pair in seen:
                continue
            seen.add(pair)
            for t in _terms(s, view, *pair):
                costs.append((t.required - t.gap) / t.required)
    return math.fsum(costs)


def _closest_mid(bi: NDArray[np.int64], bj: NDArray[np.int64]) -> tuple[int, int]:
    """Midpoint of the closest points of two boxes (the middle of the overlap or of the gap, per axis)."""

    def mid(lo_a: int, hi_a: int, lo_b: int, hi_b: int) -> int:
        return div_round(max(lo_a, lo_b) + min(hi_a, hi_b), 2)

    return (
        mid(int(bi[0]), int(bi[2]), int(bj[0]), int(bj[2])),
        mid(int(bi[1]), int(bi[3]), int(bj[1]), int(bj[3])),
    )


class DfaSpace:
    id = "DFA-SPACE"
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = build_state(static, placement, ctx, intent)
        view = _view_of(s)
        out: list[Violation] = []
        n = len(s.keys)
        unknown_rows: set[int] = set()
        have_courtyard = [bool(p) for p in s.polys]
        known_h = [h is not None for h in s.height]
        for i in range(n):
            if not have_courtyard[i]:
                continue
            reach_m = max(s.margin + (s.fab if s.pad_basis else 0), s.reach if not all(known_h) else 0)
            b = view.boxes
            hit = (
                (b[:, 0] <= b[i, 2] + reach_m)
                & (b[:, 2] >= b[i, 0] - reach_m)
                & (b[:, 1] <= b[i, 3] + reach_m)
                & (b[:, 3] >= b[i, 1] - reach_m)
                & (view.side == view.side[i])
            )
            for j in np.nonzero(hit)[0].tolist():
                if j <= i or not have_courtyard[j]:
                    continue
                if not (known_h[i] and known_h[j]) and _box_d2(b[i], b[j]) <= s.reach * s.reach:
                    unknown_rows.update(r for r in (i, j) if not known_h[r])
                for t in _terms(s, view, i, j):
                    out.append(self._violation(s, view, i, j, t))
        for r in sorted(unknown_rows):
            ctx.unknown("height", "part height unknown; no height spacing term", (s.refs[r],), (s.keys[r],))
        return out

    def _violation(self, s: DfaState, view: _View, i: int, j: int, t: Term) -> Violation:
        side = "bottom" if int(view.side[i]) else "top"
        v = Violation(
            self.id,
            (s.keys[i], s.keys[j]),
            (s.refs[i], s.refs[j]),
            f"{t.disc}/{side}",
            t.gap,
            t.required,
            "mm",
            _closest_mid(view.boxes[i], view.boxes[j]),
            cost=(t.required - t.gap) / t.required,
            side="bottom" if side == "bottom" else "top",
            extra=self._nudge_of(s, view, i, j, t),
            limit_ref=t.ref,
        )
        return v

    @staticmethod
    def _nudge_of(s: DfaState, view: _View, i: int, j: int, t: Term) -> dict[str, Any]:
        hi, hj = s.height[i], s.height[j]
        mover, other = (i, j) if (hi is not None and hj is not None and hi < hj) else (j, i)
        if hi is not None and hj is not None and hi == hj:
            mover, other = j, i
        ci = (
            (view.boxes[mover][0] + view.boxes[mover][2]) // 2,
            (view.boxes[mover][1] + view.boxes[mover][3]) // 2,
        )
        co = (
            (view.boxes[other][0] + view.boxes[other][2]) // 2,
            (view.boxes[other][1] + view.boxes[other][3]) // 2,
        )
        vx, vy = int(ci[0] - co[0]), int(ci[1] - co[1])
        length = t.required - t.gap + 1000
        norm = math.isqrt(vx * vx + vy * vy)
        dx, dy = (0, -length) if norm == 0 else (div_round(vx * length, norm), div_round(vy * length, norm))
        return {"nudge_ref": s.refs[mover], "dx": dx, "dy": dy}

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return build_state(static, placement, ctx, intent)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, DfaState)
        if state.margin == 0 and not (state.pad_basis and state.fab > 0):
            return Delta()
        rows = set(move.rows)
        old = _cost_of(state, _view_of(state), rows)
        new = _cost_of(state, _view_after(state, move), rows)
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, DfaState)
        view = _view_after(state, move)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        return DfaState(
            tuple(pose),
            view.polys,
            view.pads,
            view.boxes,
            state.height,
            state.fps,
            state.keys,
            state.refs,
            state.base,
            state.base_of,
            state.k_ref,
            state.fab_ref,
            state.k_ppm,
            state.min_dh,
            state.fab,
            state.pad_basis,
            state.reach,
            state.margin,
            state.weight,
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
        """Instances are the parts with a courtyard; one fires when it is in any too-close pair."""
        checked = sum(1 for fp in static.footprints if fp.courtyard_mount)
        return checked, len({i for v in violations for i in v.ids})

    def hint(self, v: Violation) -> str:
        return (
            f"{v.refs[0]} and {v.refs[1]} are {v.measured / 1_000_000:.3f} mm apart; "
            f"{(v.limit or 0) / 1_000_000:.3f} mm needed."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if not v.extra:
            return []
        ref, dx, dy = v.extra["nudge_ref"], v.extra["dx"], v.extra["dy"]
        return [FixAction("nudge", {"ref": ref, "dx_mm": dx / 1_000_000, "dy_mm": dy / 1_000_000})]


REGISTRY.register(DfaSpace())
