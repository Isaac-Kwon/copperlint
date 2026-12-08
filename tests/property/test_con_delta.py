"""Full evaluation equals the sum of deltas for the placement-stage constraint rules."""

from __future__ import annotations

import random

import pytest
from con_support import MM, move_of, of_kind, scene
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import check_deltas

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Move
from copperlint.rules.registry import REGISTRY

PLACEMENT_KINDS = ["CON-DIST", "CON-REGION", "CON-SIDE", "CON-ORIENT", "CON-SPREAD", "CON-NET-LEN"]
ROTS = [0, 90_000, 180_000, 45_000, 270_000, 12_345]


def random_moves(placement, seed: int, n: int = 200) -> list[Move]:
    rng = random.Random(seed)
    out: list[Move] = []
    for _ in range(n):
        row = rng.randrange(len(placement.x))
        if rng.random() < 0.15:  # a swap of two rows
            other = (row + 1 + rng.randrange(len(placement.x) - 1)) % len(placement.x)
            out.append(
                Move(
                    (row, other),
                    (int(placement.x[other]), int(placement.x[row])),
                    (int(placement.y[other]), int(placement.y[row])),
                    (int(placement.rot[row]), int(placement.rot[other])),
                    (int(placement.side[row]), int(placement.side[other])),
                )
            )
            continue
        out.append(
            move_of(
                placement,
                row,
                x=rng.randrange(-20, 40) * MM + rng.randrange(-999, 999),
                y=rng.randrange(-20, 30) * MM,
                rot=rng.choice(ROTS),
                side=rng.choice([0, 1]),
            )
        )
    return out


@pytest.mark.parametrize("kind", PLACEMENT_KINDS)
def test_full_equals_sum_of_deltas_over_200_seeded_moves(kind: str) -> None:
    static, pl, intent = scene()
    sub = of_kind(intent, kind)
    rule = REGISTRY.get(kind)
    # a move changes the state for the next one, so check in short runs from the same start
    moves = random_moves(pl, seed=7)
    for i in range(0, len(moves), 5):
        check_deltas(rule, static, pl, moves[i : i + 5], intent=sub)


MOVE = st.tuples(
    st.integers(0, 5),
    st.integers(-20, 40),
    st.integers(-20, 30),
    st.sampled_from(ROTS),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.sampled_from(PLACEMENT_KINDS), st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas_property(kind: str, seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, intent = scene()
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(REGISTRY.get(kind), static, pl, moves, intent=of_kind(intent, kind))
