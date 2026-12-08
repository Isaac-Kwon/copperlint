"""The objective: deltas equal full differences, early reject, deferred rules and drift."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from place_boards import synth
from placer_helpers import FAB, RULESET
from sample_rules import MinDistance, Spread, make_board  # pyright: ignore[reportMissingImports]

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Move, Priority, RuleState
from copperlint.rules.registry import CatalogEntry, RuleSet
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective, SolverDriftError


def make(static: BoardStatic, pl: Placement, rt: Routing, facts: Mapping[str, Any]) -> Objective:
    return Objective.create(static, pl, rt, {}, FAB, RULESET, facts, PlaceConfig())


def random_moves(obj: Objective, count: int, seed: int) -> list[Move]:
    cons = build_constraints(obj.static, obj.base, obj.routing, {}, obj.facts, obj.config)
    mover = Mover(obj, cons, Shapes(obj.static), ())
    rng = random.Random(seed)
    out: list[Move] = []
    g = cons.grid
    for _ in range(count * 4):
        row = rng.randrange(obj.n)
        kind = rng.randrange(3)
        mv = (
            mover.translate(row, rng.randrange(-30, 31) * g, rng.randrange(-30, 31) * g)
            if kind < 2
            else mover.rotate(row, rng.choice(cons.rot_sets[row]))
        )
        if mv is not None:
            out.append(mv)
        if len(out) == count:
            break
    return out


@given(seed=st.integers(0, 40), n=st.integers(6, 10))
def test_delta_equals_full_difference(seed: int, n: int) -> None:
    static, pl, rt, facts = synth(n, seed)
    obj = make(static, pl, rt, facts)
    assert obj.full_key()[:2] == obj.key()[:2]
    for mv in random_moves(obj, 6, seed):
        before = obj.full_key()
        ev = obj.evaluate(mv)
        obj.apply(mv, ev)
        after = obj.full_key()
        assert (ev.dc, ev.dm) == (after[0] - before[0], after[1] - before[1])
        assert abs(ev.dsoft - (after[2] - before[2])) <= 1e-6 * max(1.0, abs(after[2]))
    obj.check_drift("test")


def test_spy_soft_rules_are_not_priced_after_a_hard_increase(monkeypatch: pytest.MonkeyPatch) -> None:
    from copperlint.rules.builtin.hpwl import Hpwl

    static, pl, rt, facts = synth(8, 3)
    obj = make(static, pl, rt, facts)
    calls: list[int] = []
    real = Hpwl.delta_cost

    def spy(self: Hpwl, state: RuleState, move: Move) -> Any:
        calls.append(1)
        return real(self, state, move)

    monkeypatch.setattr(Hpwl, "delta_cost", spy)
    # put one part exactly on another: a new overlap
    a, b = 0, 1
    x, y, rot, side = obj.pose(b)
    ax, ay, _, _ = obj.pose(a)
    mv = Move((b,), (ax,), (ay,), (rot,), (side,))
    ev = obj.evaluate(mv, forbid_hard_increase=True)
    assert ev.rejected and ev.dc > 0 and not calls
    ev2 = obj.evaluate(mv)
    assert calls and not ev2.rejected


def test_rules_turned_off_by_the_intent_are_not_in_the_loop() -> None:
    static, pl, rt, facts = synth(6, 1)
    full = Objective.create(static, pl, rt, {}, FAB, RULESET, facts, PlaceConfig())
    intent = {"priorities": {"rules": {"HPWL": "off"}}}
    off = Objective.create(static, pl, rt, intent, FAB, RULESET, facts, PlaceConfig())
    assert "HPWL" in full.rule_ids and "HPWL" not in off.rule_ids
    assert off.skipped["HPWL"]
    assert full.rule_ids == tuple(sorted(full.rule_ids))


# --- deferred rules -------------------------------------------------------------------------------------


class SlowSpread(Spread):
    """Spread with a deferred schedule: the cost is only asked for every ``every_n`` moves."""

    id = "TEST-SLOW"
    every_n = 4

    def every_n_of(self, state: RuleState) -> int:
        return self.every_n

    def total_cost(self, state: RuleState) -> float:
        return 0.0  # unused by the objective, which re-evaluates fully


def toy_ruleset() -> RuleSet:
    rules = (MinDistance(), SlowSpread(), Spread())
    rules = tuple(sorted(rules, key=lambda r: r.id))
    entries: tuple[CatalogEntry, ...] = ()
    return RuleSet("0.0.1", rules, entries)


def toy_objective(config: PlaceConfig) -> Objective:
    static, pl, rt = make_board(6)
    return Objective.create(static, pl, rt, {}, FAB, toy_ruleset(), {}, config)


def test_deferred_rule_holds_its_cost_until_the_refresh() -> None:
    obj = toy_objective(PlaceConfig())
    kinds = {s.rule.id: s.kind for s in obj.slots}
    assert kinds == {"TEST-MINDIST": "hard", "TEST-SLOW": "deferred", "TEST-SPREAD": "soft"}
    soft0 = obj.soft
    jumps: list[float] = []
    obj.on_jump = lambda j: jumps.append(j.delta)
    far = 40_000_000
    moves = [Move((i % 6,), (far + i * 100_000,), (far,), (0,), (0,)) for i in range(5)]
    for mv in moves[:3]:
        ev = obj.evaluate(mv, exact=False)
        obj.apply(mv, ev)
        # lazy mode: only the plain SOFT rule moved the running cost
        assert not jumps
    ev = obj.evaluate(moves[3], exact=False)
    obj.apply(moves[3], ev)  # the fourth accepted move triggers the refresh
    assert len(jumps) == 1 and jumps[0] > 0
    assert obj.soft > soft0
    obj.check_drift("test")  # refreshes again and compares with the full evaluation


def test_exact_mode_prices_the_deferred_rule_per_candidate() -> None:
    obj = toy_objective(PlaceConfig())
    jumps: list[float] = []
    obj.on_jump = lambda j: jumps.append(j.delta)
    far = 40_000_000
    for i in range(8):
        mv = Move((i % 6,), (far + i * 100_000,), (far,), (0,), (0,))
        obj.apply(mv, obj.evaluate(mv, exact=True))
    assert all(abs(j) < 1e-9 for j in jumps)  # exact deltas leave nothing to correct
    obj.check_drift("test")


def test_drift_is_detected() -> None:
    obj = toy_objective(PlaceConfig())
    obj.soft += 1.0
    with pytest.raises(SolverDriftError):
        obj.check_drift("test")


def test_default_weights_are_used() -> None:
    obj = toy_objective(PlaceConfig())
    assert math.isclose(obj.weights["TEST-SPREAD"], obj.weights["TEST-SLOW"])
    assert Priority.P2 is not None
