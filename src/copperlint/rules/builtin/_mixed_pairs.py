"""Distance terms of the mixed-signal rules that depend on placement (STAR-TIE, REF-TOPO).

A term is the smallest pad-centre distance over a set of pad pairs (through the board when the parts are on
opposite sides), compared with a limit; its cost is the excess over the limit relative to the limit. A move
changes only the terms that hold a moved part, so ``delta_cost`` recomputes those and nothing else.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import Nm
from copperlint.rules.base import Delta, Limit, Move, RuleState
from copperlint.rules.builtin._prox import excess_cost, pad_centre, pad_distance
from copperlint.rules.builtin._soft_common import Pose, poses

Option = tuple[int, int, int, int]
"""``(row_a, pad_a, row_b, pad_b)``."""


class _Poses(Protocol):
    def __getitem__(self, row: int, /) -> Pose: ...


@dataclass(frozen=True, slots=True)
class Term:
    key: str
    options: tuple[Option, ...]
    limit: Nm
    limit_ref: Limit
    kind: str
    """What the term measures (reported in ``extra``)."""


@dataclass(frozen=True)
class PairState(RuleState):
    static: BoardStatic
    terms: tuple[Term, ...]
    by_row: dict[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    dist: tuple[int, ...]
    weight: float


def distance(static: BoardStatic, term: Term, pose: _Poses) -> tuple[int, Option]:
    """Smallest distance of the term and the option that gives it (ties: the first option)."""
    best = -1
    pick = term.options[0]
    t = static.stackup.board_thickness
    for opt in term.options:
        ra, pa, rb, pb = opt
        qa, qb = pose[ra], pose[rb]
        d = pad_distance(
            pad_centre(static.footprints[ra], pa, qa),
            qa[3],
            pad_centre(static.footprints[rb], pb, qb),
            qb[3],
            t,
        )
        if best < 0 or d < best:
            best, pick = d, opt
    return best, pick


def make_state(static: BoardStatic, placement: Placement, terms: list[Term], weight: float) -> PairState:
    pose = poses(placement)
    by_row: dict[int, set[int]] = {}
    for i, term in enumerate(terms):
        for ra, _, rb, _ in term.options:
            by_row.setdefault(ra, set()).add(i)
            by_row.setdefault(rb, set()).add(i)
    dist = tuple(distance(static, t, pose)[0] for t in terms)
    return PairState(
        static, tuple(terms), {r: tuple(sorted(v)) for r, v in by_row.items()}, pose, dist, weight
    )


def cost_of(term: Term, d: int) -> float:
    return excess_cost(d, term.limit) if term.limit > 0 else 0.0


def _after(state: PairState, move: Move) -> dict[int, int]:
    new = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}
    pose = _Overlay(state.pose, new)
    touched: set[int] = set()
    for r in move.rows:
        touched.update(state.by_row.get(r, ()))
    return {i: distance(state.static, state.terms[i], pose)[0] for i in sorted(touched)}


class _Overlay:
    """Pose lookup of a base with a few rows replaced."""

    def __init__(self, base: tuple[Pose, ...], new: dict[int, Pose]) -> None:
        self.base, self.new = base, new

    def __getitem__(self, row: int) -> Pose:
        return self.new.get(row) or self.base[row]


def delta(state: PairState, move: Move) -> Delta:
    after = _after(state, move)
    old = math.fsum(cost_of(state.terms[i], state.dist[i]) for i in after)
    new = math.fsum(cost_of(state.terms[i], d) for i, d in after.items())
    return Delta(0, 0, state.weight * (new - old))


def apply(state: PairState, move: Move) -> PairState:
    after = _after(state, move)
    pose = list(state.pose)
    for k, r in enumerate(move.rows):
        pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
    dist = tuple(after.get(i, d) for i, d in enumerate(state.dist))
    return PairState(state.static, state.terms, state.by_row, tuple(pose), dist, state.weight)
