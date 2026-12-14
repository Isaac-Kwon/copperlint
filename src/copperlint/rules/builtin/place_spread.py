"""PLACE-SPREAD: the placed parts stay compact, whatever the size of the outline.

The area of the convex hull around the courtyards of all free parts is compared with the area those parts
need (the sum of their courtyard areas, the box around the pads for a part without one). A hull more than
``max_spread_ratio`` times that is one finding for the board; the cost is the relative excess. Locked parts,
mechanical parts and parts with an approved anchor are left out: their positions are given. Sides are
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
from copperlint.rules.builtin._soft_common import Pose, convex_hull, poses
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


@dataclass(frozen=True)
class _State(RuleState):
    fps: tuple[Footprint, ...]
    limit: int
    corners: Mapping[int, tuple[Point, ...]]
    hull: tuple[Point, ...]
    vertices: frozenset[Point]
    area: int
    weight: float


def _members(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> _Set | None:
    roles = mx.roles_of(ctx.facts)
    anchored = {
        resolve_token(static, intent, str(e.get("component", ""))) for e in approved(intent, "anchors")
    }
    locked = placement.locked.tolist()
    rows = tuple(
        r
        for r, fp in enumerate(static.footprints)
        if not locked[r] and r not in anchored and (roles.get(fp.key) or classify_role(fp)) != "mechanical"
    )
    base = sum(cover_area(static.footprints[r]) for r in rows)
    if len(rows) < 3 or base <= 0:
        return None
    ref = ctx.limit_for("max_spread_ratio", PARAMS)
    return _Set(rows, base, div_round(base * round(float(ref.value) * PPM), PPM), ref)


def _cost(area: int, limit: int) -> float:
    return (area - limit) / limit if area > limit else 0.0


def _after(state: _State, move: Move) -> tuple[dict[int, tuple[Point, ...]], tuple[Point, ...], int]:
    """New corners of the moved members, and the hull and area after the move."""
    moved = {
        r: _corners(state.fps[r], (move.x[k], move.y[k], move.rot[k], move.side[k]))
        for k, r in enumerate(move.rows)
        if r in state.corners
    }
    # parts that were not on the hull and land strictly inside it leave the hull as it is
    if not moved or (
        len(state.hull) >= 3
        and all(p not in state.vertices for r in moved for p in state.corners[r])
        and all(_inside(state.hull, p) for pts in moved.values() for p in pts)
    ):
        return moved, state.hull, state.area
    hull, area = _hull({**state.corners, **moved})
    return moved, hull, area


class PlaceSpread:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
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
            ctx.not_applicable("fewer than three free parts with an area")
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
                extra={"baseline": s.baseline, "parts": len(s.rows), "farthest": static.footprints[far].ref},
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
        s = _members(static, placement, intent, ctx)
        pose = poses(placement)
        corners = {} if s is None else {r: _corners(static.footprints[r], pose[r]) for r in s.rows}
        hull, area = _hull(corners)
        limit = 0 if s is None else s.limit
        return _State(static.footprints, limit, corners, hull, frozenset(hull), area, ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        if not state.corners:
            return Delta()
        _, _, area = _after(state, move)
        return Delta(0, 0, state.weight * (_cost(area, state.limit) - _cost(state.area, state.limit)))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        moved, hull, area = _after(state, move)
        if not moved:
            return state
        corners = {**state.corners, **moved}
        return _State(state.fps, state.limit, corners, hull, frozenset(hull), area, state.weight)

    def shaping(self, state: RuleState, move: Move) -> float:
        assert isinstance(state, _State)
        if not state.corners:
            return 0.0
        _, _, area = _after(state, move)
        return state.weight * (
            px.shaping_term(area, state.limit, px.EPSILON)
            - px.shaping_term(state.area, state.limit, px.EPSILON)
        )

    def shaping_total(self, state: RuleState) -> float:
        assert isinstance(state, _State)
        if not state.corners:
            return 0.0
        return state.weight * px.shaping_term(state.area, state.limit, px.EPSILON)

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
