"""Placement terms of any shape: a term holds the footprint rows it reads and a function of their poses that
returns a measured value and a cost. A move changes only the terms that hold a moved row, so ``delta_cost``
recomputes those and nothing else (the same scheme as ``_mixed_pairs``, for measures that are not a smallest
pad distance). Pure. The module name starts with an underscore, so the rule loader does not import it."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.base import Delta, Move, RuleState
from copperlint.rules.builtin._soft_common import Pose, poses

Measure = Callable[["PoseOf"], tuple[int, float]]


class PoseOf:
    """Pose lookup of a base with a few rows replaced."""

    def __init__(self, base: tuple[Pose, ...], new: dict[int, Pose] | None = None) -> None:
        self.base, self.new = base, new or {}

    def __getitem__(self, row: int) -> Pose:
        got = self.new.get(row)
        return got if got is not None else self.base[row]


@dataclass(frozen=True, slots=True)
class GTerm:
    key: str
    rows: tuple[int, ...]
    measure: Measure
    """``pose -> (measured, cost)``; the measure is a pure function of the poses of ``rows``."""


@dataclass(frozen=True)
class GState(RuleState):
    terms: tuple[GTerm, ...]
    by_row: dict[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    vals: tuple[tuple[int, float], ...]
    weight: float


def make_state(static: BoardStatic, placement: Placement, terms: list[GTerm], weight: float) -> GState:
    del static
    pose = poses(placement)
    by_row: dict[int, set[int]] = {}
    for i, t in enumerate(terms):
        for r in t.rows:
            by_row.setdefault(r, set()).add(i)
    po = PoseOf(pose)
    vals = tuple(t.measure(po) for t in terms)
    return GState(tuple(terms), {r: tuple(sorted(v)) for r, v in by_row.items()}, pose, vals, weight)


def _after(state: GState, move: Move) -> dict[int, tuple[int, float]]:
    new: dict[int, Pose] = {
        r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)
    }
    po = PoseOf(state.pose, new)
    touched: set[int] = set()
    for r in move.rows:
        touched.update(state.by_row.get(r, ()))
    return {i: state.terms[i].measure(po) for i in sorted(touched)}


def delta(state: GState, move: Move) -> Delta:
    after = _after(state, move)
    old = math.fsum(state.vals[i][1] for i in after)
    new = math.fsum(v[1] for v in after.values())
    return Delta(0, 0, state.weight * (new - old))


def apply(state: GState, move: Move) -> GState:
    after = _after(state, move)
    pose = list(state.pose)
    for k, r in enumerate(move.rows):
        pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
    vals = tuple(after.get(i, v) for i, v in enumerate(state.vals))
    return GState(state.terms, state.by_row, tuple(pose), vals, state.weight)
