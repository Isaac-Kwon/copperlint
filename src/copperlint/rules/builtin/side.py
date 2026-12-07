"""SIDE: parts on the bottom side, for single-sided assembly.

Counts every bottom-side footprint unless it is exempt: not assembled (DNP, board-only, mechanical or test
point role), anchored on the bottom by an approved anchor, or (when allowed) a decoupling capacitor whose
courtyard lies under the courtyard of a top-side IC it serves.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.core.geometry import overlap_area, pad_box_on_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Polygon, Routing
from copperlint.rules.base import (
    Delta,
    FixAction,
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
    approved,
    convex_hull,
    fact_components,
    mount_polygons,
    poses,
)
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

TOP, BOTTOM = 0, 1

PARAMS: Mapping[str, Param] = {
    "allow_bottom_decaps_under_ic": Param(
        False, "none", "provisional default; set by the intent when it allows bottom decoupling capacitors"
    ),
    "exempt_roles": Param("mechanical,test_point", "none", "provisional default"),
}


@dataclass(frozen=True)
class SideState(RuleState):
    pose: tuple[Pose, ...]
    exempt: tuple[bool, ...]
    """Rows exempt whatever their position (not assembled, or anchored on the bottom)."""
    allow: bool
    active: bool
    cap_ics: Mapping[int, tuple[int, ...]]
    ic_caps: Mapping[int, tuple[int, ...]]
    fps: tuple[Footprint, ...]
    weight: float


def _cover(fp: Footprint, pose: Pose) -> tuple[Polygon, ...]:
    """Courtyard of a part, or the convex hull of its pad boxes when it has none."""
    polys = mount_polygons(fp, pose)
    if polys:
        return polys
    pts = [
        (int(a), int(b))
        for pad in fp.pads
        for a, b in pad_box_on_board(pad, pose[0], pose[1], pose[2], pose[3]).pts.tolist()
    ]
    hull = convex_hull(pts)
    if len(hull) < 3:
        return ()
    return (Polygon(np.array(hull, dtype=np.int64)),)


def _under_ic(state: SideState, cap: int, pose_of: Mapping[int, Pose]) -> bool:
    cap_pose = pose_of.get(cap, state.pose[cap])
    mine = mount_polygons(state.fps[cap], cap_pose)
    if not mine:
        return False
    for u in state.cap_ics.get(cap, ()):
        u_pose = pose_of.get(u, state.pose[u])
        if u_pose[3] != TOP:
            continue
        for a in mine:
            for b in _cover(state.fps[u], u_pose):
                if overlap_area(a, b) > 0:
                    return True
    return False


def _counts(state: SideState, row: int, pose_of: Mapping[int, Pose]) -> int:
    pose = pose_of.get(row, state.pose[row])
    if pose[3] != BOTTOM or state.exempt[row]:
        return 0
    if state.allow and _under_ic(state, row, pose_of):
        return 0
    return 1


def build_state(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> SideState:
    board = intent.get("board")
    single = board.get("single_sided_assembly", True) if isinstance(board, Mapping) else True  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    decap = intent.get("decap")
    allow_i: object = decap.get("allow_bottom_under_ic") if isinstance(decap, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    allow = allow_i if isinstance(allow_i, bool) else bool(ctx.param("allow_bottom_decaps_under_ic", PARAMS))
    comps = fact_components(ctx.facts)
    roles = set(str(ctx.param("exempt_roles", PARAMS)).split(","))
    exempt = [
        bool({"dnp", "board_only"} & set(fp.attributes)) or str(comps.get(fp.key, {}).get("role")) in roles
        for fp in static.footprints
    ]
    for entry in approved(intent.get("anchors")):
        if entry.get("side") != "bottom":
            continue
        row = resolve_token(static, intent, str(entry.get("component")))
        if row is None:
            ctx.unknown("other", f"anchor component {entry.get('component')!r} does not resolve")
        else:
            exempt[row] = True
    cap_ics: dict[int, tuple[int, ...]] = {}
    ic_caps: dict[int, list[int]] = {}
    if allow:
        index = static.index
        for cand in ctx.facts.get("decap_candidates", ()):
            if cand.get("class") != "decap":
                continue
            cap = index.get(str(cand["component"]["id"]))
            if cap is None:
                continue
            ics = sorted({index[p["id"]] for p in cand.get("pins", ()) if p["id"] in index})
            if ics:
                cap_ics[cap] = tuple(ics)
                for u in ics:
                    ic_caps.setdefault(u, []).append(cap)
    return SideState(
        poses(placement),
        tuple(exempt),
        allow,
        bool(single),  # pyright: ignore[reportUnknownArgumentType]
        cap_ics,
        {u: tuple(sorted(c)) for u, c in ic_caps.items()},
        static.footprints,
        ctx.weight,
    )


class Side:
    id = "SIDE"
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
        s = build_state(static, placement, intent, ctx)
        if not s.active:
            return []
        out: list[Violation] = []
        for row, fp in enumerate(static.footprints):
            if s.pose[row][3] != BOTTOM:
                continue
            if _counts(s, row, {}) == 1:
                for u in s.cap_ics.get(row, ()):
                    if s.pose[u][3] == TOP and not _cover(static.footprints[u], s.pose[u]):
                        ctx.unknown(
                            "courtyard_missing",
                            "IC has no courtyard or pads; cannot test for a decoupling capacitor under it",
                            (static.footprints[u].ref,),
                            (static.footprints[u].key,),
                        )
                out.append(
                    Violation(
                        self.id,
                        (fp.key,),
                        (fp.ref,),
                        "bottom",
                        1,
                        0,
                        "count",
                        (s.pose[row][0], s.pose[row][1]),
                        cost=1.0,
                        side="bottom",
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
        """Instances are the parts the rule looks at: every non-exempt part (none when assembly is not
        single-sided)."""
        s = build_state(static, placement, intent, ctx)
        if not s.active:
            return 0, 0
        return sum(1 for e in s.exempt if not e), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return build_state(static, placement, intent, ctx)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, SideState)
        if not state.active:
            return Delta()
        new_pose = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}
        rows = set(move.rows)
        if state.allow:
            for r in move.rows:
                rows.update(state.ic_caps.get(r, ()))
        d = sum(_counts(state, r, new_pose) - _counts(state, r, {}) for r in sorted(rows))
        return Delta(0, 0, state.weight * d)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, SideState)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        return SideState(
            tuple(pose),
            state.exempt,
            state.allow,
            state.active,
            state.cap_ics,
            state.ic_caps,
            state.fps,
            state.weight,
        )

    def hint(self, v: Violation) -> str:
        return f"{v.refs[0]} is on the bottom side; single-sided assembly prefers top."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction("flip", {"ref": v.refs[0], "side": "top"}),
            FixAction("legalise", {"ref": v.refs[0]}),
        ]


REGISTRY.register(Side())
