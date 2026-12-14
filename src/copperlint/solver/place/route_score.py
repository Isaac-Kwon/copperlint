"""Coarse route score of a placement, and seed ranking with it (opt-in, ``PlaceConfig.route_score``).

A big grid pitch, a budget counted in search expansions and no exact check: the count of open connections
compares placements of one board, it is not the ROUTE-OPEN result of a real routing. It only reads the
placement, so it changes neither the poses nor the lint. Widths and clearances are the defaults raised to
the fab minima unless the caller gives the board's rules. Pure and deterministic.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.solver.place.config import PlaceConfig

if TYPE_CHECKING:
    from copperlint.rules.registry import RuleSet
    from copperlint.solver.place.run import PlaceResult
    from copperlint.solver.wire import WireRules

ITERATIONS = 4
"""Heuristic: negotiation rounds of the coarse route."""


@dataclass(frozen=True, slots=True)
class RouteScore:
    unrouted: int
    connections: int
    expansions: int


@dataclass(frozen=True, slots=True)
class RankedSeed:
    seed: int
    result: PlaceResult


def _fab_rules(fab: Mapping[str, Any]) -> WireRules:
    from copperlint.solver.wire import DEFAULT_CLEARANCE_NM, DEFAULT_WIDTH_NM, NetRule, WireRules

    values = cast("Mapping[str, Any]", fab.get("values") or {})

    def floor(*keys: str) -> int:
        found = [values[k].get("hard_min") for k in keys if k in values]
        return max((mm_to_nm(v) for v in found if isinstance(v, int | float)), default=0)

    width = floor("min_track_width_1oz", "min_track_width")
    clearance = floor("min_clearance_1oz", "min_clearance")
    return WireRules(
        default=NetRule(max(DEFAULT_WIDTH_NM, width), max(DEFAULT_CLEARANCE_NM, clearance)),
        min_width=width,
    )


def route_score(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    config: PlaceConfig,
    rules: WireRules | None = None,
) -> RouteScore:
    """Open connections of a coarse route of ``placement``. Existing tracks, vias and zone fills are left
    out: they belong to the old poses."""
    from copperlint.solver.route import RouteOptions, count_unrouted

    bare = Routing((), (), (), tuple(replace(z, filled=()) for z in routing.zones))
    options = RouteOptions(
        pitch=config.route_score_pitch_nm, budget=config.route_score_budget, iterations=ITERATIONS
    )
    found = count_unrouted(static, placement, bare, intent, fab, facts, rules or _fab_rules(fab), options)
    return RouteScore(*found)


def rank_key(ranked: RankedSeed) -> tuple[int, float, int, float, int]:
    """HARD count and magnitude, then open connections (0 without a score), then SOFT cost, then seed."""
    key, score = ranked.result.key_after, ranked.result.route_score
    return (key[0], key[1], score.unrouted if score else 0, key[2], ranked.seed)


def rank_seeds(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    config: PlaceConfig,
    seeds: Sequence[int],
) -> list[RankedSeed]:
    """Place once per seed, best first. With ``config.route_score`` off the lint key alone ranks. Seeds only
    differ where the search draws random numbers (``config.anneal``)."""
    from copperlint.solver.place.run import place

    ranked = [
        RankedSeed(
            seed,
            place(static, placement, routing, intent, fab, ruleset, facts, replace(config, seed=seed)),
        )
        for seed in seeds
    ]
    return sorted(ranked, key=rank_key)
