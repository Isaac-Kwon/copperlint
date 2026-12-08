"""ORIENT: polarised parts of one kind share an orientation.

Parts that are polarised (diodes and LEDs, polarised capacitors, optionally ICs) are grouped by footprint
and by board side. When at least ``min_share`` of a group (and more than half) sit in one orientation,
every part in another orientation is one finding, unless it is further than ``max_peer_mm`` from every part
of the dominant orientation (a different circuit, not a row). Groups that are mixed on purpose (no
dominant orientation) are not judged. The orientation of a part is its rotation rounded to ``step_deg``.
Parts whose footprint name or value marks them as bidirectional (a bidirectional TVS has no polarity) are
left out.

The group of a part depends on its side, so a move recomputes the groups of every moved part before and
after the move; the result stays exact.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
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
from copperlint.rules.builtin._soft_common import Pose, fact_components, poses
from copperlint.rules.registry import REGISTRY

RULE_ID = "ORIENT"
FULL_TURN = 360_000
POLARISED_CAP = re.compile(r"CP_|Tantalum|Elec|Polymer", re.IGNORECASE)

PARAMS: Mapping[str, Param] = {
    "roles": Param(
        "diode,polarised_cap",
        "none",
        "provisional default: ICs of one package are different functions and their pin 1 follows the "
        "routing, so they are off; add ic to judge them",
    ),
    "step_deg": Param(
        90.0,
        "deg",
        "provisional default: parts sit on a quarter-turn grid; other angles compare as the nearest step",
        minimum=1.0,
    ),
    "max_peer_mm": Param(
        10.0,
        "mm",
        "provisional default: a row or array spans a few centimetres at most; a part further than this from "
        "every part of the dominant orientation belongs to another circuit (corpus: the 3 groups that "
        "fired had their reversed part 14 to 30 mm from the nearest aligned one)",
        minimum=0.0,
    ),
    "skip_pattern": Param(
        r"BIDIR|[-_ ]BI(?![A-Za-z])",
        "none",
        "provisional default: footprint names and values that mark a part without polarity (a bidirectional "
        "TVS); on the corpus 3 of 3 TVS diodes of one footprint were reported at first",
    ),
    "min_share": Param(
        0.66,
        "ratio",
        "corpus: 39 groups of 2 or more polarised parts on 15 public boards, 22 mixed; with diodes and "
        "polarised capacitors 24 groups, 14 mixed; at two thirds 3 groups fire (a row of 3 with one part "
        "reversed), on 3 boards",
        minimum=0.5,
    ),
}


@dataclass(frozen=True, slots=True)
class _Cfg:
    step: int
    keys: int
    min_ppm: int
    peer2: int
    """Squared ``max_peer_mm`` in nm2."""
    share_ref: Limit | None = None
    """Where ``min_share`` came from; the report names it for every finding."""


@dataclass(frozen=True, slots=True)
class _Group:
    """A set of rows of one kind and footprint (the side splits it at evaluation time)."""

    rows: tuple[int, ...]


@dataclass(frozen=True)
class _State(RuleState):
    groups: tuple[_Group, ...]
    group_of: Mapping[int, int]
    pose: tuple[Pose, ...]
    cfg: _Cfg
    values: tuple[int, ...]
    weight: float


def _kind(role: str, name: str, roles: frozenset[str]) -> str | None:
    if role == "diode" and "diode" in roles:
        return "diode"
    if role == "ic" and "ic" in roles:
        return "ic"
    if role == "passive" and "polarised_cap" in roles and POLARISED_CAP.search(name):
        return "polarised_cap"
    return None


def _groups(static: BoardStatic, ctx: RuleContext) -> list[_Group]:
    roles = frozenset(s.strip() for s in str(ctx.param("roles", PARAMS)).split(",") if s.strip())
    comps = fact_components(ctx.facts)
    skip = re.compile(str(ctx.param("skip_pattern", PARAMS)), re.IGNORECASE)
    by: dict[tuple[str, str], list[int]] = {}
    for row, fp in enumerate(static.footprints):
        if {"dnp", "board_only"} & set(fp.attributes):
            continue
        if skip.search(fp.lib_id.rpartition(":")[2]) or skip.search(fp.field("Value") or ""):
            continue
        kind = _kind(str(comps.get(fp.key, {}).get("role", "")), fp.lib_id.rpartition(":")[2], roles)
        if kind is not None:
            by.setdefault((kind, fp.lib_id), []).append(row)
    return [_Group(tuple(rows)) for _, rows in sorted(by.items()) if len(rows) >= 2]


def _cfg(ctx: RuleContext) -> _Cfg:
    step = max(1, round(float(ctx.param("step_deg", PARAMS)) * 1000))
    peer = mm_to_nm(float(ctx.param("max_peer_mm", PARAMS)))
    share = ctx.limit_for("min_share", PARAMS)
    return _Cfg(step, max(1, FULL_TURN // step), round(float(share.value) * 1_000_000), peer * peer, share)


def _key(rot: int, cfg: _Cfg) -> int:
    return ((rot + cfg.step // 2) // cfg.step) % cfg.keys


def _minority(g: _Group, pose: Callable[[int], Pose], cfg: _Cfg) -> list[tuple[int, int, int]]:
    """``(row, key, dominant key)`` of every part outside the dominant orientation of its side's class."""
    by_side: dict[int, list[int]] = {}
    for r in g.rows:
        by_side.setdefault(pose(r)[3], []).append(r)
    out: list[tuple[int, int, int]] = []
    for side in sorted(by_side):
        rows = by_side[side]
        if len(rows) < 2:
            continue
        keys = {r: _key(pose(r)[2], cfg) for r in rows}
        count: dict[int, int] = {}
        for k in keys.values():
            count[k] = count.get(k, 0) + 1
        top_key = min(count, key=lambda k: (-count[k], k))
        top = count[top_key]
        if 2 * top <= len(rows) or top * 1_000_000 < cfg.min_ppm * len(rows):
            continue
        peers = [pose(r) for r in rows if keys[r] == top_key]
        for r in rows:
            if keys[r] == top_key:
                continue
            x, y = pose(r)[0], pose(r)[1]
            if min((x - p[0]) ** 2 + (y - p[1]) ** 2 for p in peers) <= cfg.peer2:
                out.append((r, keys[r], top_key))
    return out


def _angle(key: int, other: int, cfg: _Cfg) -> int:
    d = (key - other) % cfg.keys
    return min(d, cfg.keys - d) * cfg.step


class Orient:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def _state(self, static: BoardStatic, placement: Placement, ctx: RuleContext) -> _State:
        groups = _groups(static, ctx)
        cfg = _cfg(ctx)
        pose = poses(placement)
        group_of = {r: i for i, g in enumerate(groups) for r in g.rows}
        values = tuple(len(_minority(g, pose.__getitem__, cfg)) for g in groups)
        return _State(tuple(groups), group_of, pose, cfg, values, ctx.weight)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = self._state(static, placement, ctx)
        if not s.groups:
            ctx.not_applicable("no two polarised parts share a footprint")
            return []
        out: list[Violation] = []
        for g in s.groups:
            for row, key, dom in _minority(g, s.pose.__getitem__, s.cfg):
                fp = static.footprints[row]
                x, y, rot, side = s.pose[row]
                same = [r for r in g.rows if s.pose[r][3] == side and _key(s.pose[r][2], s.cfg) == dom]
                out.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        "orient",
                        _angle(key, dom, s.cfg),
                        0,
                        "deg",
                        (x, y),
                        cost=1.0,
                        limit_ref=s.cfg.share_ref,
                        side="bottom" if side else "top",
                        extra={
                            "rot_mdeg": rot,
                            "to_rot_mdeg": s.pose[same[0]][2],
                            "like": static.footprints[same[0]].ref,
                            "locked": bool(placement.locked[row]),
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
        """Instances are the polarised parts that have a peer of the same footprint."""
        return sum(len(g.rows) for g in _groups(static, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return self._state(static, placement, ctx)

    def _after(self, state: _State, move: Move) -> dict[int, int]:
        new = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}

        def pose(row: int) -> Pose:
            return new.get(row) or state.pose[row]

        touched = sorted({state.group_of[r] for r in move.rows if r in state.group_of})
        return {i: len(_minority(state.groups[i], pose, state.cfg)) for i in touched}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted count: only the groups that contain a moved part are recomputed."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(after[i] - state.values[i] for i in after))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        values = tuple(after.get(i, v) for i, v in enumerate(state.values))
        return _State(state.groups, state.group_of, tuple(pose), state.cfg, values, state.weight)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{v.refs[0]} faces a different way than the other parts of its kind (like {e.get('like')}); "
            f"rotate it to {int(e.get('to_rot_mdeg', 0)) / 1000:g} degrees so polarity reads alike."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if e.get("locked"):
            return []
        return [FixAction("rotate", {"ref": v.refs[0], "rot_deg": int(e.get("to_rot_mdeg", 0)) / 1000})]


REGISTRY.register(Orient())
