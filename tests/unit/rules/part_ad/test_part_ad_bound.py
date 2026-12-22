"""PART-AD: ``soft_lower_bound`` never exceeds ``delta_cost`` (exactly, in floats) over random moves."""

from __future__ import annotations

import random
from typing import cast

from part_ad_support import BOARDS, WEIGHT, mixed_board, random_move
from soft_board_builder import MM, prepared
from test_part_ad import RULE

from copperlint.rules.base import BoundedRule, Move
from copperlint.rules.builtin.part_ad import PartState


def test_part_ad_is_a_bounded_rule() -> None:
    assert isinstance(RULE, BoundedRule)


def test_the_bound_never_exceeds_the_exact_delta() -> None:
    rng = random.Random(20)
    checked = member = 0
    for make in BOARDS:
        static, pl, intent = make()
        state = prepared(RULE, static, pl, intent=intent, weight=WEIGHT)
        assert isinstance(state, PartState)
        n = len(static.footprints)
        for step in range(500):
            mv = random_move(rng, pl, n)
            lb = RULE.soft_lower_bound(state, mv)
            assert lb is not None
            exact = RULE.delta_cost(state, mv).soft
            assert lb <= exact, (make.__name__, step, lb, exact)
            checked += 1
            if any(sp.fixed is None and set(mv.rows) & sp.member_set for sp in cast(PartState, state).specs):
                member += 1
            if rng.random() < 0.5:  # walk on, so the states vary (merged and split clusters)
                state = RULE.apply(state, mv)
                for k, r in enumerate(mv.rows):
                    pl = pl.with_pose(r, x=mv.x[k], y=mv.y[k], rot=mv.rot[k], side=mv.side[k])  # type: ignore[arg-type]
    assert checked >= 2000 and member > 500


def test_a_part_without_a_role_gets_zero_and_a_member_the_affected_terms() -> None:
    static, pl, intent = mixed_board()
    state = prepared(RULE, static, pl, intent=intent, weight=WEIGHT)
    assert isinstance(state, PartState)
    row = {fp.ref: i for i, fp in enumerate(static.footprints)}
    roles = {r for sp in state.specs for r in (*sp.members, *sp.eligible, *sp.boundary)}
    free = [i for i in range(len(static.footprints)) if i not in roles]
    for r in free:
        mv = Move((r,), (int(pl.x[r]) + MM,), (int(pl.y[r]),), (int(pl.rot[r]),), (int(pl.side[r]),))
        assert RULE.soft_lower_bound(state, mv) == 0.0
    a1 = row["A1"]
    mv = Move((a1,), (int(pl.x[a1]) + MM,), (int(pl.y[a1]),), (int(pl.rot[a1]),), (int(pl.side[a1]),))
    lb = RULE.soft_lower_bound(state, mv)
    assert lb is not None and lb <= 0.0
    assert RULE.soft_lower_bound(state, mv) == lb  # the cached sums give the same value
