"""THERM-SEP: a heat source is kept apart from a heat-sensitive part.

The design intent lists pairs (``thermal_pairs``: a source, a sensitive part, optionally the distance the
designer wants). The distance of a pair is the planar gap between the two courtyards (0 when they touch or
overlap; sides are ignored because the board conducts heat). A pair closer than its limit is one finding,
the cost is the shortfall relative to the limit. Nothing is guessed: with no approved pair the rule is not
applicable.

Placement-stage and exact: a move only changes the pairs that contain a moved part.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.geometry import gap
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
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
from copperlint.rules.builtin._extent import cover
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._soft_common import Pose, poses
from copperlint.rules.params import pair_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "THERM-SEP"
SECTION = "thermal_pairs"

PARAMS: Mapping[str, Param] = {
    "min_distance_mm": Param(
        8.0,
        "mm",
        "provisional default (heuristic): the corpus labels no heat sources, so no percentile exists; the "
        "intent pair's own min_distance_mm is the real limit",
        minimum=0.0,
        keys=frozenset({"pair", "part"}),
        stricter="higher",
    ),
}


@dataclass(frozen=True, slots=True)
class _Pair:
    id: str
    source: int
    sensitive: int
    limit: int
    limit_ref: Limit


@dataclass(frozen=True, slots=True)
class _Val:
    gap: int
    cost: float
    """Unweighted ``(limit - gap) / limit`` when the pair is closer than its limit, else 0."""


@dataclass(frozen=True)
class _State(RuleState):
    fps: tuple[Footprint, ...]
    pairs: tuple[_Pair, ...]
    by_row: Mapping[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    values: tuple[_Val, ...]
    weight: float


def _pairs(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, record: bool) -> list[_Pair]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Pair] = []
    for n, entry in enumerate(approved(intent, SECTION)):
        eid = str(entry.get("id", f"pair{n}"))
        rows: list[int] = []
        for key in ("source", "sensitive"):
            token = str(entry.get(key, ""))
            row = resolve_token(static, intent, token)
            if row is None:
                if record:
                    ctx.unknown(f"{RULE_ID}:token", f"pair {eid}: {key} {token!r} names no single part")
                break
            rows.append(row)
        if len(rows) != 2 or rows[0] == rows[1]:
            continue
        if any({"dnp", "board_only"} & set(static.footprints[r].attributes) for r in rows):
            continue
        a, b = static.footprints[rows[0]], static.footprints[rows[1]]
        ref = ctx.limit_for(
            "min_distance_mm", PARAMS, (pair_key(part_key(a), part_key(b)), part_key(b), part_key(a))
        )
        out.append(_Pair(eid, rows[0], rows[1], mm_to_nm(float(ref.value)), ref))
    return out


def _value(fps: Sequence[Footprint], pair: _Pair, pose: Callable[[int], Pose]) -> _Val:
    a, b = pair.source, pair.sensitive
    best: int | None = None
    for pa in cover(fps[a], pose(a)):
        for pb in cover(fps[b], pose(b)):
            d = gap(pa, pb)
            best = d if best is None else min(best, d)
            if best == 0:
                break
        if best == 0:
            break
    if best is None:
        return _Val(-1, 0.0)
    if best < pair.limit:
        return _Val(best, (pair.limit - best) / pair.limit if pair.limit > 0 else 0.0)
    return _Val(best, 0.0)


def _overlay(base: Sequence[Pose], move: Move) -> Callable[[int], Pose]:
    """Pose lookup of ``base`` with the rows of ``move`` replaced."""
    new = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}

    def get(row: int) -> Pose:
        return new.get(row) or base[row]

    return get


def _touched(state: _State, move: Move) -> list[int]:
    found: set[int] = set()
    for r in move.rows:
        found.update(state.by_row.get(r, ()))
    return sorted(found)


class ThermSep:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def _state(
        self, static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
    ) -> _State:
        pairs = _pairs(static, intent, ctx, record=True)
        pose = poses(placement)
        by_row: dict[int, list[int]] = {}
        for i, p in enumerate(pairs):
            for r in (p.source, p.sensitive):
                by_row.setdefault(r, []).append(i)
        values = tuple(_value(static.footprints, p, pose.__getitem__) for p in pairs)
        return _State(
            static.footprints,
            tuple(pairs),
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
        if not s.pairs:
            ctx.not_applicable("no thermal pairs in the intent")
            return []
        out: list[Violation] = []
        for p, v in zip(s.pairs, s.values, strict=True):
            if v.gap < 0:
                ctx.unknown(
                    "courtyard_missing",
                    f"pair {p.id}: a part has neither courtyard nor pads",
                    (static.footprints[p.source].ref, static.footprints[p.sensitive].ref),
                )
                continue
            if v.cost <= 0.0:
                continue
            a, b = static.footprints[p.source], static.footprints[p.sensitive]
            pa, pb = s.pose[p.source], s.pose[p.sensitive]
            sides = {pa[3], pb[3]}
            out.append(
                Violation(
                    RULE_ID,
                    (a.key, b.key),
                    (a.ref, b.ref),
                    f"pair:{p.id}",
                    v.gap,
                    p.limit,
                    "mm",
                    (pb[0], pb[1]),
                    cost=v.cost,
                    limit_ref=p.limit_ref,
                    side="both" if len(sides) == 2 else ("bottom" if pa[3] else "top"),
                    extra={
                        "source": a.ref,
                        "sensitive": b.ref,
                        "dx": pb[0] - pa[0],
                        "dy": pb[1] - pa[1],
                        "source_locked": bool(placement.locked[p.source]),
                        "sensitive_locked": bool(placement.locked[p.sensitive]),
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
        """Instances are the resolved thermal pairs."""
        return len(_pairs(static, intent, ctx, record=False)), len(violations)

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
        pose = _overlay(state.pose, move)
        return {i: _value(state.fps, state.pairs[i], pose) for i in _touched(state, move)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted cost: only the pairs that contain a moved part are recomputed."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        old = math.fsum(state.values[i].cost for i in after)
        new = math.fsum(v.cost for v in after.values())
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        values = tuple(after.get(i, v) for i, v in enumerate(state.values))
        return _State(state.fps, state.pairs, state.by_row, tuple(pose), values, state.weight)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('sensitive')} is {nm_to_mm(v.measured):.3f} mm from the heat source {e.get('source')}; "
            f"keep at least {nm_to_mm(v.limit or 0):.3f} mm between them."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        short = (v.limit or 0) - v.measured
        dx, dy = int(e.get("dx", 0)), int(e.get("dy", 0))
        norm = math.isqrt(dx * dx + dy * dy)
        ux, uy = (dx, dy) if norm else (1, 0)
        norm = norm or 1
        sx, sy = div_round(short * ux, norm), div_round(short * uy, norm)
        if not e.get("sensitive_locked"):
            return [
                FixAction("nudge", {"ref": str(e["sensitive"]), "dx_mm": nm_to_mm(sx), "dy_mm": nm_to_mm(sy)})
            ]
        if not e.get("source_locked"):
            return [
                FixAction("nudge", {"ref": str(e["source"]), "dx_mm": nm_to_mm(-sx), "dy_mm": nm_to_mm(-sy)})
            ]
        return []


REGISTRY.register(ThermSep())
