"""Rank of a variants set from row quantities only (I-9). Pure.

Key ``(hard, hard_mag, coarse_open, soft, strategy_index, seed, id)``: the first four are
``route_score.rank_key`` on the same numbers. The top K that have a full route are then re-sorted among
themselves, in the slots they hold, by ``(hard, hard_mag, route_open, soft, strategy_index, seed, id)`` from
the routed copy's lint. Failed and capped runs come last. Spread, HPWL, RUDY and order are columns, never in
the key.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from copperlint.solver.variants.plan import strategy_index


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    strategy: str
    seed: int
    status: str  # ready | failed | capped
    hard: int
    hard_mag: float
    soft: float
    coarse_open: int
    route_open: int | None = None  # ROUTE-OPEN count of the full route's lint; None: no full route
    # hard / hard_mag / soft of the routed copy's lint; the coarse numbers stand in when absent
    routed_hard: int | None = None
    routed_hard_mag: float | None = None
    routed_soft: float | None = None


@dataclass(frozen=True, slots=True)
class Ranked:
    candidate: Candidate
    rank: int
    basis: str  # coarse | routed


def coarse_key(c: Candidate) -> tuple[int, float, int, float, int, int, str]:
    return (c.hard, c.hard_mag, c.coarse_open, c.soft, strategy_index(c.strategy), c.seed, c.id)


def routed_key(c: Candidate) -> tuple[int, float, int, float, int, int, str]:
    hard = c.hard if c.routed_hard is None else c.routed_hard
    mag = c.hard_mag if c.routed_hard_mag is None else c.routed_hard_mag
    soft = c.soft if c.routed_soft is None else c.routed_soft
    return (hard, mag, c.route_open or 0, soft, strategy_index(c.strategy), c.seed, c.id)


def _failed_key(c: Candidate) -> tuple[int, int, str]:
    return (strategy_index(c.strategy), c.seed, c.id)


def rank(candidates: Sequence[Candidate], route_top_k: int) -> list[Ranked]:
    ok = sorted((c for c in candidates if c.status == "ready"), key=coarse_key)
    bad = sorted((c for c in candidates if c.status != "ready"), key=_failed_key)
    top = [i for i, c in enumerate(ok[:route_top_k]) if c.route_open is not None]
    basis = ["coarse"] * len(ok)
    if len(top) > 1:
        picked = sorted((ok[i] for i in top), key=routed_key)
        for slot, c in zip(top, picked, strict=True):
            ok[slot] = c
    for i in top:
        basis[i] = "routed"
    out = [Ranked(c, i + 1, b) for i, (c, b) in enumerate(zip(ok, basis, strict=True))]
    out += [Ranked(c, len(ok) + i + 1, "coarse") for i, c in enumerate(bad)]
    return out
