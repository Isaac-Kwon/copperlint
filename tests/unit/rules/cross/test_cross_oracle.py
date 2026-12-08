"""The indexed CROSS against the frozen first implementation: same violations, same deltas, same state."""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

import numpy as np
from cross_oracle import Cross as OldCross
from hypothesis import given
from hypothesis import strategies as st
from place_boards import synth
from soft_board_builder import prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.geometry import segments_cross
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.base import Move
from copperlint.rules.builtin import cross as new_cross
from copperlint.rules.builtin.cross import Cross

NEW, OLD = Cross(), OldCross()


def random_move(rng: random.Random, static: BoardStatic, pl: Placement) -> Move:
    n = len(static.footprints)
    ow = int(max(pl.x.max(), 20_000_000))
    rows = tuple(sorted(rng.sample(range(n), rng.choice([1, 1, 1, 2, 3]))))
    return Move(
        rows,
        tuple(rng.randrange(0, ow, 100_000) for _ in rows),
        tuple(rng.randrange(0, ow * 3 // 4, 100_000) for _ in rows),
        tuple(rng.choice([0, 90_000, 180_000, 270_000, 45_000]) for _ in rows),
        tuple(rng.choice([0, 0, 1]) for _ in rows),
    )


def check_board(
    n: int, seed: int, off_board: bool, moves: int, facts: Mapping[str, Any] | None = None
) -> None:
    static, pl, rt, f = synth(n, seed, off_board=off_board)
    facts = facts or f
    vn, _ = run(NEW, static, pl, rt, facts=facts)
    vo, _ = run(OLD, static, pl, rt, facts=facts)
    assert vn == vo
    sn, so = prepared(NEW, static, pl, facts=facts), prepared(OLD, static, pl, facts=facts)
    assert NEW.total_cost(sn) == OLD.total_cost(so)
    rng = random.Random(seed * 7919 + n)
    for _ in range(moves):
        mv = random_move(rng, static, pl)
        assert NEW.delta_cost(sn, mv) == OLD.delta_cost(so, mv)
        if rng.random() < 0.6:
            sn, so = NEW.apply(sn, mv), OLD.apply(so, mv)
            assert NEW.total_cost(sn) == OLD.total_cost(so)
            assert sn.edges == so.edges  # pyright: ignore[reportAttributeAccessIssue]
    # after the moves the full evaluation still agrees (cache cleared)
    sn2, so2 = prepared(NEW, static, pl, facts=facts), prepared(OLD, static, pl, facts=facts)
    assert NEW.total_cost(sn2) == OLD.total_cost(so2)


@given(seed=st.integers(0, 10_000), n=st.integers(8, 48), off=st.booleans())
def test_same_as_the_first_implementation(seed: int, n: int, off: bool) -> None:
    check_board(n, seed, off, moves=12)


def test_dense_board_identical() -> None:
    check_board(120, 3, True, moves=25)


COORD = st.integers(-(1 << 31) + 1, (1 << 31) - 1)
SMALL = st.integers(-4, 4)


@given(
    st.lists(st.tuples(st.one_of(SMALL, COORD), st.one_of(SMALL, COORD)), min_size=8, max_size=8),
    st.booleans(),
)
def test_vector_test_equals_the_exact_python_test(pts: list[tuple[int, int]], big: bool) -> None:
    # touching, collinear and T-shaped pairs come from the small grid, range extremes from the big window
    scale = 1 << 28 if big else 1
    p = [(x * scale, y * scale) for x, y in pts]
    a = np.array([[*p[0], *p[1]], [*p[2], *p[3]]], dtype=np.int64)
    b = np.array([[*p[4], *p[5]], [*p[6], *p[7]]], dtype=np.int64)
    got = new_cross._cross_flags(a, b)  # pyright: ignore[reportPrivateUsage]
    want = [segments_cross(p[0], p[1], p[4], p[5]), segments_cross(p[2], p[3], p[6], p[7])]
    assert got.tolist() == want


@given(
    st.integers(2, 150),
    st.sampled_from([3, 20, 1000, 1 << 30]),
    st.integers(0, 10_000),
)
def test_mst_is_the_first_implementations_tree(n: int, span: int, seed: int) -> None:
    from cross_oracle import mst_pairs as old_mst

    rng = random.Random(seed)
    pts = [(rng.randrange(-span, span), rng.randrange(-span, span)) for _ in range(n)]  # many ties at span 3
    assert new_cross.mst_pairs(pts) == old_mst(pts)
