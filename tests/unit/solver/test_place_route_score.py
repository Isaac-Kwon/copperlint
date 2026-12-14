"""The opt-in coarse route score: off by default, deterministic, and no effect on poses or lint."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from place_boards import synth
from placer_helpers import FAB, RULESET, full_lint, poses, run

from copperlint.core.model import StackLayer, StackUp
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.route_score import rank_key, rank_seeds, route_score


def board() -> tuple[Any, ...]:
    """A synthetic board with the two copper layers the coarse route needs."""
    static, pl, rt, facts = synth(14, 3)
    copper = (StackLayer("F.Cu", "copper"), StackLayer("B.Cu", "copper"))
    return replace(static, stackup=StackUp(copper, 1_600_000)), pl, rt, facts


def test_off_by_default_and_hash_unchanged() -> None:
    assert not PlaceConfig().route_score
    assert not any(k.startswith("route_score") for k in PlaceConfig().as_dict())
    assert PlaceConfig(route_score=True).config_hash() != PlaceConfig().config_hash()
    static, pl, rt, facts = board()
    assert run(static, pl, rt, facts).route_score is None


def test_deterministic_and_changes_nothing() -> None:
    static, pl, rt, facts = board()
    off = run(static, pl, rt, facts)
    a = run(static, pl, rt, facts, route_score=True)
    b = run(static, pl, rt, facts, route_score=True)
    assert a.route_score is not None
    assert a.route_score == b.route_score
    assert 0 <= a.route_score.unrouted <= a.route_score.connections
    assert poses(a.placement) == poses(off.placement)
    assert full_lint(static, a.placement, rt, facts) == full_lint(static, off.placement, rt, facts)


def test_tiny_budget_leaves_more_open() -> None:
    static, pl, rt, facts = board()
    big = route_score(static, pl, rt, {}, FAB, facts, PlaceConfig(route_score=True))
    small = route_score(static, pl, rt, {}, FAB, facts, PlaceConfig(route_score_budget=1))
    assert small.connections == big.connections
    assert small.unrouted >= big.unrouted


def test_rank_seeds_is_ordered_and_repeatable() -> None:
    static, pl, rt, facts = board()
    cfg = PlaceConfig(route_score=True, polish_max_passes=3, max_candidates=6000)
    args = (static, pl, rt, {}, FAB, RULESET, facts, cfg, (3, 1, 2))
    first, again = rank_seeds(*args), rank_seeds(*args)
    assert [r.seed for r in first] == [r.seed for r in again]
    assert sorted(r.seed for r in first) == [1, 2, 3]
    assert [rank_key(r) for r in first] == sorted(rank_key(r) for r in first)
