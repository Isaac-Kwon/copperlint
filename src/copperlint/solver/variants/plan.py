"""Which runs make a variants set. Pure and deterministic: no clock, no randomness beyond ``run_seed``.

A scope is ``"board"`` or a cluster id. The default strategy list of the scope is cycled in a fixed order
until ``max_runs`` runs exist (one run for a cluster inside another cluster: it is placed again where it
stands, so no strategy varies it); the daemon runs them in run order (any number of workers at a time) until
``cut_index`` says the N-th distinct ``moves_hash`` is there, and ``dedup`` keeps the first N with distinct
``moves_hash``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TypeVar

from copperlint.solver.variants.ids import run_seed

T = TypeVar("T")

BOARD: Final = "board"
STRATEGIES: Final = ("seed", "floor_order", "rotations", "region", "layout_from", "nearest_site")
"""Fixed order of every strategy; the rank tie-break uses the index here."""
NOT_BUILT: Final = ("region", "layout_from")
"""Strategies the contract names but no run carries out yet: a request for one is refused, no default lists it
(``region`` ran as a plain run, ``layout_from`` always failed)."""
N_MIN: Final = 2
N_MAX: Final = 8
TOP_K_MAX: Final = 3
RUN_FACTOR: Final = 3
"""At most this many runs per wanted variant, a count, never time."""


@dataclass(frozen=True, slots=True)
class Request:
    n: int
    strategies: tuple[str, ...] = ()
    route_top_k: int = 2
    seed: int = 0
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class Run:
    index: int
    kind: str
    params: tuple[tuple[str, int | str | bool], ...]
    seed: int


def check_request(request: Request) -> None:
    if not N_MIN <= request.n <= N_MAX:
        raise ValueError(f"n must be {N_MIN}..{N_MAX}, got {request.n}")
    if not 0 <= request.route_top_k <= TOP_K_MAX:
        raise ValueError(f"route_top_k must be 0..{TOP_K_MAX}, got {request.route_top_k}")
    for s in request.strategies:
        if s not in STRATEGIES:
            raise ValueError(f"unknown strategy {s!r}")
        if s in NOT_BUILT:
            raise ValueError(f"strategy {s!r} is not built yet")
    if len(set(request.strategies)) != len(request.strategies):
        raise ValueError("strategies repeat")


def default_strategies(scope: str, *, has_plan: bool) -> tuple[str, ...]:
    """The scope's own list (none of ``NOT_BUILT``)."""
    if scope == BOARD:
        return ("floor_order", "seed", "rotations", "nearest_site") if has_plan else ("seed",)
    return ("seed", "rotations")


def max_runs(n: int) -> int:
    return RUN_FACTOR * n


def plan_runs(scope: str, has_plan: bool, request: Request, *, nested: bool = False) -> list[Run]:
    """Up to ``3n`` runs, strategies cycled in the request's order (the scope default when empty). A
    strategy that appears again gets a new index, so a new seed; ``mode`` belongs to the caller. ``nested``:
    the scope is a cluster inside another cluster, which is placed again where it stands whatever the
    strategy, so it gets one run (of the first strategy) and one candidate."""
    check_request(request)
    kinds = request.strategies or default_strategies(scope, has_plan=has_plan)
    runs: list[Run] = []
    uses: dict[str, int] = {}
    for i in range(1 if nested else max_runs(request.n)):
        kind = kinds[i % len(kinds)]
        k = uses.get(kind, 0)
        uses[kind] = k + 1
        runs.append(Run(i, kind, (("round", k),), run_seed(request.seed, scope, kind, k)))
    return runs


def dedup(
    ordered: Sequence[tuple[str, str, T]], n: int
) -> tuple[list[tuple[str, str, T]], list[tuple[str, str]]]:
    """``ordered`` = (id, moves_hash, payload) in run order. Keeps the first ``n`` with a new
    ``moves_hash``; each later duplicate goes to ``dropped`` as (id, same_as). Runs past the n-th kept one are
    left out (they were not needed)."""
    kept: list[tuple[str, str, T]] = []
    seen: dict[str, str] = {}
    dropped: list[tuple[str, str]] = []
    for vid, mh, payload in ordered:
        if mh in seen:
            dropped.append((vid, seen[mh]))
        elif len(kept) < n:
            seen[mh] = vid
            kept.append((vid, mh, payload))
    return kept, dropped


def cut_index(hashes: Sequence[str | None], n: int) -> int | None:
    """``hashes``: the ``moves_hash`` of each run computed so far, in run order (``None``: a failed run).
    The end (exclusive) of the set: one past the run where the ``n``-th distinct hash appears, or ``None``
    while fewer than ``n`` are there. Runs past the end are not part of the set, however many were
    computed, so the set does not depend on the number of workers."""
    seen: set[str] = set()
    for i, h in enumerate(hashes):
        if h is None:
            continue
        seen.add(h)
        if len(seen) >= n:
            return i + 1
    return None


def strategy_index(kind: str) -> int:
    return STRATEGIES.index(kind)


def params_dict(run: Run) -> Mapping[str, int | str | bool]:
    return dict(run.params)
