"""PROX-GROUP: the parts of a group sit together.

For every approved ``groups`` entry the rule compares the area of the convex hull around the members'
courtyards with the area the members need (the sum of their courtyard areas, the packed baseline). A group
whose hull is more than ``max_spread_ratio`` times its baseline is one finding; the cost is the relative
excess. Sides are ignored. A part without a courtyard counts as the box around its pads.

Below the limit the solver still sees a gradient (``shaping``, never reported): ``epsilon * min(hull,
limit) / limit`` per group, so a smaller ``max_spread_ratio`` pulls a group tighter and a larger one lets it
spread. Without it the cost is 0 under the limit and the limit has no effect on the placer.

Placement-stage and exact: a move only changes the groups that contain a moved part.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Placement, Point, Routing
from copperlint.core.units import div_round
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
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._extent import cover, cover_area, hull_area, hull_points
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._soft_common import Pose, poses
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "PROX-GROUP"
SECTION = "groups"
PPM = 1_000_000
PLAN_SPREAD_RATIO = 2.5
"""Default for a group a planner (``provenance.by: ai``) proposed: IC + decaps p50 2.09. Groups from a
person, a skill, a policy or with no provenance keep the declared default (``PARAMS``, 8.0)."""

PARAMS: Mapping[str, Param] = {
    "max_spread_ratio": Param(
        8.0,
        "ratio",
        "corpus 85th percentile of hull area / sum of courtyard areas of the mined sheet groups: 10 groups "
        "on 5 public boards, p50 1.97, p85 8.06, max 13.1; an IC with its decoupling capacitors within "
        "10 mm (36 clusters) has p50 2.09, p85 2.92, p95 4.84, so tighter groups take a lower value",
        minimum=1.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Group:
    id: str
    rows: tuple[int, ...]
    baseline: int
    """Sum of the members' courtyard areas (nm2)."""
    limit: int
    """``max_spread_ratio * baseline`` rounded half to even (nm2)."""
    limit_ref: Limit
    """Where the ratio came from."""


@dataclass(frozen=True, slots=True)
class _Val:
    hull: int
    cost: float
    shaping: float = 0.0


@dataclass(frozen=True)
class _State(RuleState):
    fps: tuple[Footprint, ...]
    groups: tuple[_Group, ...]
    by_row: Mapping[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    values: tuple[_Val, ...]
    weight: float


def _from_planner(entry: Mapping[str, Any]) -> bool:
    """True only for a group the planner proposed (``provenance.by: ai``). Human, skill, policy, miner
    (``auto``) and missing provenance keep the declared default."""
    return as_map(entry.get("provenance")).get("by") == "ai"


def _groups(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, record: bool) -> list[_Group]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Group] = []
    for n, entry in enumerate(approved(intent, SECTION)):
        gid = str(entry.get("id", f"group{n}"))
        rows: set[int] = set()
        for raw in as_list(entry.get("components")):
            row = resolve_token(static, intent, str(raw))
            if row is None:
                if record:
                    ctx.unknown(f"{RULE_ID}:token", f"group {gid}: {raw!r} names no single part")
            else:
                rows.add(row)
        base = sum(cover_area(static.footprints[r]) for r in rows)
        if len(rows) < 2 or base <= 0:
            if record and len(rows) >= 2:
                ctx.unknown("courtyard_missing", f"group {gid}: no member has a courtyard or pads")
            continue
        fallback = (
            Limit(
                "max_spread_ratio", PLAN_SPREAD_RATIO, "default", entry="planner default (PLAN_SPREAD_RATIO)"
            )
            if _from_planner(entry)
            else None
        )
        ref = ctx.limit_for("max_spread_ratio", PARAMS, (group_key(f"{SECTION}/{gid}"),), fallback=fallback)
        ppm = round(float(ref.value) * PPM)
        out.append(_Group(gid, tuple(sorted(rows)), base, div_round(base * ppm, PPM), ref))
    return out


def _value(fps: Sequence[Footprint], g: _Group, pose: Callable[[int], Pose]) -> _Val:
    polys = [p for r in g.rows for p in cover(fps[r], pose(r))]
    hull = hull_area(polys)
    return _Val(
        hull,
        (hull - g.limit) / g.limit if hull > g.limit else 0.0,
        px.shaping_term(hull, g.limit, px.EPSILON),
    )


class ProxGroup:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def _state(
        self, static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
    ) -> _State:
        groups = _groups(static, intent, ctx, record=True)
        pose = poses(placement)
        by_row: dict[int, list[int]] = {}
        for i, g in enumerate(groups):
            for r in g.rows:
                by_row.setdefault(r, []).append(i)
        values = tuple(_value(static.footprints, g, pose.__getitem__) for g in groups)
        return _State(
            static.footprints,
            tuple(groups),
            {r: tuple(v) for r, v in by_row.items()},
            pose,
            values,
            ctx.weight,
        )

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = self._state(static, placement, intent, ctx)
        if not s.groups:
            ctx.not_applicable("no group of two or more parts in the intent")
            return []
        out: list[Violation] = []
        for g, v in zip(s.groups, s.values, strict=True):
            if v.cost <= 0.0:
                continue
            fps = [static.footprints[r] for r in g.rows]
            polys = [p for r in g.rows for p in cover(static.footprints[r], s.pose[r])]
            hull = hull_points(polys)
            cx = sum(p[0] for p in hull) // len(hull)
            cy = sum(p[1] for p in hull) // len(hull)
            centre: Point = (cx, cy)
            far = max(
                g.rows,
                key=lambda r: (
                    (s.pose[r][0] - cx) ** 2 + (s.pose[r][1] - cy) ** 2,
                    static.footprints[r].key,
                ),
            )
            ordered = sorted(fps, key=lambda f: f.key)
            sides = {s.pose[r][3] for r in g.rows}
            out.append(
                Violation(
                    RULE_ID,
                    tuple(f.key for f in ordered),
                    tuple(f.ref for f in ordered),
                    f"group:{g.id}",
                    v.hull,
                    g.limit,
                    "mm2",
                    centre,
                    cost=v.cost,
                    limit_ref=g.limit_ref,
                    side="both" if len(sides) == 2 else ("bottom" if sides == {1} else "top"),
                    extra={
                        "group": g.id,
                        "baseline": g.baseline,
                        "farthest": static.footprints[far].ref,
                        "members": len(g.rows),
                    },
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
        """Instances are the groups with at least two resolved parts."""
        return len(_groups(static, intent, ctx, record=False)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return self._state(static, placement, intent, ctx)

    def _after(self, state: _State, move: Move) -> dict[int, _Val]:
        new = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}

        def pose(row: int) -> Pose:
            return new.get(row) or state.pose[row]

        touched = sorted({i for r in move.rows for i in state.by_row.get(r, ())})
        return {i: _value(state.fps, state.groups[i], pose) for i in touched}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted cost: only the groups that contain a moved part are recomputed."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        old = math.fsum(state.values[i].cost for i in after)
        new = math.fsum(v.cost for v in after.values())
        return Delta(0, 0, state.weight * (new - old))

    def shaping(self, state: RuleState, move: Move) -> float:
        """Change of the weighted below-limit gradient (solver only, never reported)."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        return state.weight * math.fsum(v.shaping - state.values[i].shaping for i, v in after.items())

    def shaping_total(self, state: RuleState) -> float:
        assert isinstance(state, _State)
        return state.weight * math.fsum(v.shaping for v in state.values)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        values = tuple(after.get(i, v) for i, v in enumerate(state.values))
        return _State(state.fps, state.groups, state.by_row, tuple(pose), values, state.weight)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"Group {e.get('group')} spreads over {v.measured / 1e12:.1f} mm2 for parts that need "
            f"{int(e.get('baseline', 0)) / 1e12:.1f} mm2 (limit {(v.limit or 0) / 1e12:.1f} mm2); "
            f"{e.get('farthest')} is the farthest from the middle. Pack the group."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        far = str(v.extra.get("farthest", ""))
        rest = [r for r in v.refs if r != far]
        lead = rest[0] if rest else far  # the part the others are packed beside; the farthest moves in
        members = [r for r in v.refs if r != lead][:40]
        args: dict[str, Any] = {"who": lead, "members": members}
        return [FixAction("pack_and_lock_group", args)]


REGISTRY.register(ProxGroup())
