from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, move_of, placed, prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.place_spread import PlaceSpread
from copperlint.rules.registry import REGISTRY

RULE = PlaceSpread()


def row(*xs: int):  # noqa: ANN201
    """1 x 1 mm courtyards on one line: the hull is ``(max - min + 1 mm) x 1 mm``."""
    return build([Part(f"R{i + 1}", at=(x, 0)) for i, x in enumerate(xs)])


def test_registered() -> None:
    assert REGISTRY.get("PLACE-SPREAD").tier == "SOFT"


def test_fires_only_beyond_the_ratio() -> None:
    # three 1 mm2 parts: the limit is a 6 mm2 hull, a 5 mm span of centres
    static, pl, _ = row(0, 2 * MM, 5 * MM)
    assert run(RULE, static, pl)[0] == []
    static, pl, _ = row(0, 2 * MM, 5 * MM + 1)
    (v,) = run(RULE, static, pl)[0]
    assert (v.measured, v.limit, v.ids, v.discriminator) == (6 * MM * MM + MM, 6 * MM * MM, (), "total")
    assert v.extra["farthest"] == "R3" and v.extra["parts"] == 3


def test_needs_three_free_parts() -> None:
    static, pl, _ = build([Part("R1"), Part("R2", at=(50 * MM, 0)), Part("R3", locked=True)])
    vs, ctx = run(RULE, static, pl)
    assert vs == [] and ctx.not_applicable_reason


def test_anchored_part_does_not_stretch_the_hull() -> None:
    static, pl, _ = row(0, 2 * MM, 4 * MM, 80 * MM)
    intent = {"anchors": [{"id": "a", "component": "R4", "status": "approved"}]}
    assert run(RULE, static, pl, intent=intent)[0] == []
    assert len(run(RULE, static, pl)[0]) == 1


MOVE = st.tuples(st.integers(0, 6), st.integers(-12, 12), st.integers(-12, 12), st.sampled_from([0, 45_000]))


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=12))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int]]) -> None:
    # four outer parts make a hull that the three inner ones move inside of
    corners = [(-10, -10), (10, -10), (10, 10), (-10, 10), (0, 0), (2, 1), (-1, 3)]
    static, pl, _ = build([Part(f"R{i + 1}", at=(x * MM, y * MM)) for i, (x, y) in enumerate(corners)])
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot) for r, x, y, rot in seq]
    check_deltas(RULE, static, pl, moves)
    state = prepared(RULE, static, pl)
    total = RULE.shaping_total(state)
    cur = pl
    for mv in moves:
        total += RULE.shaping(state, mv)
        state = RULE.apply(state, mv)
        cur = placed(cur, mv)
    assert abs(total - RULE.shaping_total(prepared(RULE, static, cur))) < 1e-9
