"""The routing key order and the fixed-point formulas F1..F3 and F8."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from copperlint.solver.route.key import LIM, Key, f1, f2, f3, f8, gain, hard_not_worse


def test_key_order_is_lexicographic() -> None:
    assert Key(0, 0, 0, 99, 99) < Key(1)
    assert Key(0, 1) > Key(0, 0, 99, 99, 99)
    assert Key(0, 0, 0, 1, 0) > Key(0, 0, 0, 0, 99)


def test_tie_is_never_a_gain() -> None:
    a, b = Key(0, 0, 0, 0, 5), Key(0)
    assert b < a
    assert not gain(a, b)
    assert not gain(b, a)
    assert gain(Key(0, 0, 0, 1), Key(0, 0, 0, 2))


def test_hard_not_worse_ignores_soft_and_tie() -> None:
    assert hard_not_worse(Key(0, 0, 0, 9, 9), Key(0))
    assert not hard_not_worse(Key(1), Key(0, 5, 5))
    assert hard_not_worse(Key(0, 0, 3), Key(0, 0, 3, 7, 7))


def test_formulas_floor_once() -> None:
    assert f1(65536, 10, 10, 4) == 65536 * 16 // 4
    assert f1(65536, 0, 100, 4) == 0
    assert f2(3, 7, 10, 2) == 3 * 25 // 2
    assert f3(65536, 15, 10, 3) == 65536 * 5 // 3
    assert f3(65536, 5, 10, 3) == 0
    assert f8(100, 15) == 93


def test_out_of_range_inputs_are_declined() -> None:
    assert f1(1, 0, 0, 0) is None
    assert f1(1, 2**63 - 1, 0, 1) is None
    assert f1(1, LIM + 1, 0, 1) is None
    assert f3(-1, 0, 0, 1) is None
    assert f3(1, 0, 0, 0) is None
    assert f8(1, 17) is None


@given(st.integers(0, LIM), st.integers(-LIM, LIM), st.integers(-LIM, LIM), st.integers(1, LIM))
def test_f1_f2_are_nonnegative_and_flat_inside_the_margin(w: int, x: int, limit: int, m: int) -> None:
    h1, h2 = f1(w, x, limit, m), f2(w, x, limit, m)
    assert h1 is None or h1 >= 0
    assert h2 is None or h2 >= 0
    if x <= limit - m:
        assert h1 == 0
    if x >= limit + m:
        assert h2 == 0
