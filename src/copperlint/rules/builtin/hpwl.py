"""HPWL: weighted half-perimeter wirelength of the non-plane nets, normalised by board constants only.

Pins of a part that lies wholly outside the outline are left out (HARD-OUTLINE reports the part).

One aggregate violation carries the whole cost; there is no per-net limit. The below-limit shaping term
of distance rules does not apply here and the report never contains one.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.core.units import div_round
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
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.builtin._soft_common import (
    Pose,
    approved,
    courtyard_l0,
    off_board,
    outline_index,
    pad_centres,
    poses,
    routable_nets,
)
from copperlint.rules.registry import REGISTRY

TOP_NETS = 10

PARAMS: Mapping[str, Param] = {
    "critical_weight": Param(2, "none", "provisional default; an int keeps the numerator exact", minimum=1),
    "class_weight_clock": Param(1, "none", "provisional default (off)", minimum=1),
    "class_weight_high_speed": Param(1, "none", "provisional default (off)", minimum=1),
}


def _bbox_hpwl(points: list[Point]) -> int:
    if len(points) < 2:
        return 0
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (max(xs) - min(xs)) + (max(ys) - min(ys))


@dataclass(frozen=True)
class HpwlState(RuleState):
    pose: tuple[Pose, ...]
    centres: tuple[tuple[Point, ...], ...]
    net_names: tuple[str, ...]
    net_pads: tuple[tuple[tuple[int, int], ...], ...]
    net_weight: tuple[int, ...]
    row_nets: Mapping[int, tuple[int, ...]]
    hp: tuple[int, ...]
    numerator: int
    norm: float
    """``D``; 0 when the rule cannot be evaluated."""
    weight: float
    excluded: tuple[str, ...]
    fps: tuple[Any, ...]
    outline: OutlineIndex | None
    on: tuple[bool, ...]
    """Per row: the part is on the board (always True for a row without a counted pin)."""


def _net_weights(intent: Mapping[str, Any], ctx: RuleContext, names: list[str]) -> list[int]:
    critical: set[str] = set()
    by_kind: dict[str, set[str]] = {"clock": set(), "high_speed": set()}
    for entry in approved(intent.get("net_classes")):
        nets = [str(n) for n in entry.get("nets", ())]
        if entry.get("critical") is True:
            critical.update(nets)
        kind = entry.get("kind")
        if kind in by_kind:
            by_kind[str(kind)].update(nets)
    cw = int(ctx.param("critical_weight", PARAMS))
    kw = {
        "clock": int(ctx.param("class_weight_clock", PARAMS)),
        "high_speed": int(ctx.param("class_weight_high_speed", PARAMS)),
    }
    out: list[int] = []
    for name in names:
        if name in critical:
            out.append(cw)
        else:
            w = 1
            for kind in ("clock", "high_speed"):
                if name in by_kind[kind] and kw[kind] != 1:
                    w = kw[kind]
                    break
            out.append(w)
    return out


def build_state(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> HpwlState:
    nets, excluded = routable_nets(static, ctx)
    pose = poses(placement)
    centres = tuple(pad_centres(fp, pose[i]) for i, fp in enumerate(static.footprints))
    names = [n for n, _ in nets]
    weights = _net_weights(intent, ctx, names)
    net_pads = tuple(tuple(p) for _, p in nets)
    row_nets: dict[int, list[int]] = {}
    for ni, pads in enumerate(net_pads):
        for row in sorted({r for r, _ in pads}):
            row_nets.setdefault(row, []).append(ni)
    idx = outline_index(placement.outline)
    on = tuple(r not in row_nets or not off_board(fp, pose[r], idx) for r, fp in enumerate(static.footprints))
    hp = tuple(_bbox_hpwl([centres[r][p] for r, p in pads if on[r]]) for pads in net_pads)
    numerator = sum(w * h for w, h in zip(weights, hp, strict=True))
    l0 = courtyard_l0(static, placement.outline)
    norm = 0.0
    if l0 > 0:
        norm = math.fsum(math.sqrt(len(p)) for p in net_pads) * l0 / 2
    return HpwlState(
        pose,
        centres,
        tuple(names),
        net_pads,
        tuple(weights),
        {r: tuple(v) for r, v in row_nets.items()},
        hp,
        numerator,
        norm,
        ctx.weight,
        tuple(excluded),
        static.footprints,
        idx,
        on,
    )


def _moved(
    state: HpwlState, move: Move
) -> tuple[dict[int, tuple[Point, ...]], dict[int, bool], dict[int, int], int]:
    """New centres and on-board flags of the moved rows, new HPWL of the affected nets, change of the
    numerator."""
    new_centres: dict[int, tuple[Point, ...]] = {}
    new_on: dict[int, bool] = {}
    for k, row in enumerate(move.rows):
        new_pose: Pose = (move.x[k], move.y[k], move.rot[k], move.side[k])
        new_centres[row] = pad_centres(state.fps[row], new_pose)
        new_on[row] = row not in state.row_nets or not off_board(state.fps[row], new_pose, state.outline)
    affected = sorted({ni for row in move.rows for ni in state.row_nets.get(row, ())})
    new_hp: dict[int, int] = {}
    dnum = 0
    for ni in affected:
        pts = [
            new_centres[r][p] if r in new_centres else state.centres[r][p]
            for r, p in state.net_pads[ni]
            if new_on.get(r, state.on[r])
        ]
        h = _bbox_hpwl(pts)
        new_hp[ni] = h
        dnum += state.net_weight[ni] * (h - state.hp[ni])
    return new_centres, new_on, new_hp, dnum


class Hpwl:
    id = "HPWL"
    tier: Tier = "SOFT"
    version = 2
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
        if not s.net_names:
            return []
        if s.norm <= 0:
            ctx.unknown(
                "courtyard_missing", "no courtyard, pad or outline area on the board; HPWL is not normalised"
            )
            return []
        if s.numerator == 0:
            return []
        ranked = sorted(range(len(s.net_names)), key=lambda i: (-s.net_weight[i] * s.hp[i], s.net_names[i]))
        top = ranked[:TOP_NETS]
        pts = [s.centres[r][p] for r, p in s.net_pads[top[0]] if s.on[r]]
        off = s.on.count(False)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        at = (div_round(min(xs) + max(xs), 2), div_round(min(ys) + max(ys), 2))
        return [
            Violation(
                self.id,
                (),
                (),
                "total",
                s.numerator,
                None,
                "mm",
                at,
                cost=s.numerator / s.norm,
                nets=tuple(s.net_names[i] for i in top),
                extra={"off_board": off} if off else {},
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
        """Instances are the nets with a ratsnest; the rule reports one total, so at most one fires."""
        nets, _ = routable_nets(static, ctx)
        return len(nets), len(violations)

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
        assert isinstance(state, HpwlState)
        if state.norm <= 0:
            return Delta()
        *_, dnum = _moved(state, move)
        return Delta(0, 0, state.weight * dnum / state.norm)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, HpwlState)
        new_centres, new_on, new_hp, dnum = _moved(state, move)
        pose = list(state.pose)
        centres = list(state.centres)
        on = list(state.on)
        for k, row in enumerate(move.rows):
            pose[row] = (move.x[k], move.y[k], move.rot[k], move.side[k])
            centres[row] = new_centres[row]
            on[row] = new_on[row]
        hp = list(state.hp)
        for ni, h in new_hp.items():
            hp[ni] = h
        return HpwlState(
            tuple(pose),
            tuple(centres),
            state.net_names,
            state.net_pads,
            state.net_weight,
            state.row_nets,
            tuple(hp),
            state.numerator + dnum,
            state.norm,
            state.weight,
            state.excluded,
            state.fps,
            state.outline,
            tuple(on),
        )

    def hint(self, v: Violation) -> str:
        names = ", ".join(v.nets[:3])
        return (
            f"Total weighted HPWL {v.measured / 1_000_000:.3f} mm (cost {v.cost or 0.0:.4f}); "
            f"longest nets: {names}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        # A whole-board objective: the placer is the fix, individual moves come from the PROX rules.
        return [FixAction("run_placer", {"seed": 1})]


REGISTRY.register(Hpwl())
