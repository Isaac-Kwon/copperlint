"""PLACE-SPREAD: the placed parts stay compact, whatever the size of the outline.

The area of the convex hull around the courtyards of all free parts is compared with the area those parts
need (the sum of their courtyard areas, the box around the pads for a part without one). A hull more than
``max_spread_ratio`` times that is one finding for the board; the cost is the relative excess. Locked parts,
mechanical parts and parts with an approved anchor are left out: their positions are given. So are parts
that lie wholly outside the outline (HARD-OUTLINE reports them), from the hull and from the sum. Sides are
ignored.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Placement, Point, Routing
from copperlint.core.units import div_round
from copperlint.intent.facts import classify_role
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._extent import cover, cover_area
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.builtin._soft_common import Pose, convex_hull, off_board, outline_index, poses
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "PLACE-SPREAD"
PPM = 1_000_000

PARAMS: Mapping[str, Param] = {
    "max_spread_ratio": Param(
        2.0,
        "ratio",
        "(heuristic) just above the corpus 85th percentile 1.86 of outline area / sum of courtyard areas "
        "used by AREA, so a board that fits an outline of that size passes",
        minimum=1.0,
        stricter="lower",
    ),
}


def _corners(fp: Footprint, pose: Pose) -> tuple[Point, ...]:
    return tuple((int(a), int(b)) for p in cover(fp, pose) for a, b in p.pts.tolist())


def _hull(corners: Mapping[int, tuple[Point, ...]]) -> tuple[tuple[Point, ...], int]:
    """Hull of all corners (counter-clockwise) and its area (nm2)."""
    h = convex_hull([p for pts in corners.values() for p in pts])
    if len(h) < 3:
        return tuple(h), 0
    twice = sum(h[i - 1][0] * h[i][1] - h[i][0] * h[i - 1][1] for i in range(len(h)))
    return tuple(h), abs(twice) // 2


def _inside(hull: Sequence[Point], p: Point) -> bool:
    """Strictly inside a counter-clockwise hull of at least three points."""
    for i in range(len(hull)):
        (ax, ay), (bx, by) = hull[i - 1], hull[i]
        if (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax) <= 0:
            return False
    return True


@dataclass(frozen=True, slots=True)
class _Set:
    rows: tuple[int, ...]
    baseline: int
    limit: int
    limit_ref: Limit
    off_board: int


@dataclass(frozen=True)
class _State(RuleState):
    fps: tuple[Footprint, ...]
    free: frozenset[int]
    """Rows that are members while they are on the board."""
    outline: OutlineIndex | None
    ratio_ppm: int
    corners: Mapping[int, tuple[Point, ...]]
    """Corners of the members (the free rows now on the board)."""
    baseline: int
    hull: tuple[Point, ...]
    vertices: frozenset[Point]
    area: int
    weight: float


def _free_rows(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[int, ...]:
    roles = mx.roles_of(ctx.facts)
    anchored = {
        resolve_token(static, intent, str(e.get("component", ""))) for e in approved(intent, "anchors")
    }
    locked = placement.locked.tolist()
    return tuple(
        r
        for r, fp in enumerate(static.footprints)
        if not locked[r] and r not in anchored and (roles.get(fp.key) or classify_role(fp)) != "mechanical"
    )


def _ratio_ppm(ref: Limit) -> int:
    return round(float(ref.value) * PPM)


def _limit(baseline: int, ratio_ppm: int) -> int:
    return div_round(baseline * ratio_ppm, PPM)


def _members(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> _Set | None:
    free = _free_rows(static, placement, intent, ctx)
    idx = outline_index(placement.outline)
    pose = poses(placement)
    rows = tuple(r for r in free if not off_board(static.footprints[r], pose[r], idx))
    base = sum(cover_area(static.footprints[r]) for r in rows)
    if len(rows) < 3 or base <= 0:
        return None
    ref = ctx.limit_for("max_spread_ratio", PARAMS)
    return _Set(rows, base, _limit(base, _ratio_ppm(ref)), ref, len(free) - len(rows))


def _cost(area: int, limit: int) -> float:
    return (area - limit) / limit if area > limit else 0.0


def _applies(count: int, baseline: int) -> bool:
    return count >= 3 and baseline > 0


@dataclass(frozen=True, slots=True)
class _After:
    moved: Mapping[int, tuple[Point, ...] | None]
    """New corners of the moved free rows; ``None`` for one that is now off the board."""
    count: int
    baseline: int
    hull: tuple[Point, ...]
    area: int


def _after(state: _State, move: Move) -> _After:
    """Members, hull and area after the move."""
    moved: dict[int, tuple[Point, ...] | None] = {}
    count, base = len(state.corners), state.baseline
    for k, r in enumerate(move.rows):
        if r not in state.free:
            continue
        fp = state.fps[r]
        pose: Pose = (move.x[k], move.y[k], move.rot[k], move.side[k])
        now = None if off_board(fp, pose, state.outline) else _corners(fp, pose)
        moved[r] = now
        if (now is None) != (r not in state.corners):
            sign = -1 if now is None else 1
            count += sign
            base += sign * cover_area(fp)
    # parts that were not on the hull and land strictly inside it leave the hull as it is
    if not moved or (
        len(state.hull) >= 3
        and all(p not in state.vertices for r in moved for p in state.corners.get(r, ()))
        and all(_inside(state.hull, p) for pts in moved.values() for p in pts or ())
    ):
        return _After(moved, count, base, state.hull, state.area)
    hull, area = _hull(_merged(state.corners, moved))
    return _After(moved, count, base, hull, area)


def _merged(
    corners: Mapping[int, tuple[Point, ...]], moved: Mapping[int, tuple[Point, ...] | None]
) -> dict[int, tuple[Point, ...]]:
    out = dict(corners)
    for r, pts in moved.items():
        if pts is None:
            out.pop(r, None)
        else:
            out[r] = pts
    return out


def _state_cost(state: _State, count: int, baseline: int, area: int) -> float:
    return _cost(area, _limit(baseline, state.ratio_ppm)) if _applies(count, baseline) else 0.0


def _state_shaping(state: _State, count: int, baseline: int, area: int) -> float:
    if not _applies(count, baseline):
        return 0.0
    return px.shaping_term(area, _limit(baseline, state.ratio_ppm), px.EPSILON)


class PlaceSpread:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 2
    default_priority: Priority | None = Priority.P3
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
        s = _members(static, placement, intent, ctx)
        if s is None:
            ctx.not_applicable("fewer than three free parts on the board")
            return []
        pose = poses(placement)
        hull, area = _hull({r: _corners(static.footprints[r], pose[r]) for r in s.rows})
        if area <= s.limit:
            return []
        cx = sum(p[0] for p in hull) // len(hull)
        cy = sum(p[1] for p in hull) // len(hull)
        far = max(
            s.rows,
            key=lambda r: ((pose[r][0] - cx) ** 2 + (pose[r][1] - cy) ** 2, static.footprints[r].key),
        )
        return [
            Violation(
                RULE_ID,
                (),
                (),
                "total",
                area,
                s.limit,
                "mm2",
                (cx, cy),
                cost=_cost(area, s.limit),
                limit_ref=s.limit_ref,
                side="both",
                extra={
                    "baseline": s.baseline,
                    "parts": len(s.rows),
                    "farthest": static.footprints[far].ref,
                    **({"off_board": s.off_board} if s.off_board else {}),
                },
            )
        ]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """The board is the one instance."""
        return int(_members(static, placement, intent, ctx) is not None), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        free = _free_rows(static, placement, intent, ctx)
        idx = outline_index(placement.outline)
        pose = poses(placement)
        corners = {
            r: _corners(static.footprints[r], pose[r])
            for r in free
            if not off_board(static.footprints[r], pose[r], idx)
        }
        hull, area = _hull(corners)
        return _State(
            static.footprints,
            frozenset(free),
            idx,
            _ratio_ppm(ctx.limit_for("max_spread_ratio", PARAMS)),
            corners,
            sum(cover_area(static.footprints[r]) for r in corners),
            hull,
            frozenset(hull),
            area,
            ctx.weight,
        )

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        a = _after(state, move)
        if not a.moved:
            return Delta()
        new = _state_cost(state, a.count, a.baseline, a.area)
        old = _state_cost(state, len(state.corners), state.baseline, state.area)
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        a = _after(state, move)
        if not a.moved:
            return state
        return _State(
            state.fps,
            state.free,
            state.outline,
            state.ratio_ppm,
            _merged(state.corners, a.moved),
            a.baseline,
            a.hull,
            frozenset(a.hull),
            a.area,
            state.weight,
        )

    def shaping(self, state: RuleState, move: Move) -> float:
        assert isinstance(state, _State)
        a = _after(state, move)
        if not a.moved:
            return 0.0
        new = _state_shaping(state, a.count, a.baseline, a.area)
        old = _state_shaping(state, len(state.corners), state.baseline, state.area)
        return state.weight * (new - old)

    def shaping_total(self, state: RuleState) -> float:
        assert isinstance(state, _State)
        return state.weight * _state_shaping(state, len(state.corners), state.baseline, state.area)

    def hint(self, v: Violation) -> str:
        e = px.as_map(v.extra)
        return (
            f"Placed parts cover {v.measured / 1e12:.0f} mm2 of hull for "
            f"{int(e.get('baseline', 0)) / 1e12:.0f} mm2 of courtyard "
            f"(limit {(v.limit or 0) / 1e12:.0f} mm2); "
            f"{e.get('farthest')} is the farthest out."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("run_placer", {"seed": 1})]


REGISTRY.register(PlaceSpread())
