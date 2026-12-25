"""The routing key order and the fixed-point formulas F1..F3 and F8."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from copperlint.solver.route.key import (
    KEY_WORDS,
    LIM,
    Key,
    f1,
    f2,
    f3,
    f8,
    f9,
    f10,
    from_words,
    gain,
    hard_not_worse,
    key_sum,
)


def test_key_order_is_lexicographic() -> None:
    assert Key(open=0, soft=99, shape=99, tie=99) < Key(open=1)
    assert Key(open=0, hard_count=1) > Key(open=0, hard_magnitude=99, soft=99, shape=99, tie=99)
    assert Key(open=0, soft=1) > Key(open=0, shape=99, tie=99)
    assert Key(open=0, shape=1) > Key(open=0, tie=99)
    assert Key._fields == ("open", "hard_count", "hard_magnitude", "soft", "shape", "tie")


def test_tie_and_shape_are_never_a_gain() -> None:
    a, b = Key(open=0, tie=5), Key(open=0)
    assert b < a
    assert not gain(a, b)
    assert not gain(b, a)
    assert gain(Key(open=0, soft=1), Key(open=0, soft=2))
    lower, higher = Key(open=0, shape=1, tie=9), Key(open=0, shape=2)
    assert lower < higher
    assert not gain(lower, higher)


def test_lower_shape_with_higher_soft_is_worse() -> None:
    """Shaping breaks a tie between equal reported costs and never buys a reported cost."""
    assert Key(open=0, soft=1, shape=900) < Key(open=0, soft=2, shape=0)
    assert gain(Key(open=0, soft=1, shape=900), Key(open=0, soft=2, shape=0))


def test_hard_not_worse_ignores_soft_shape_and_tie() -> None:
    assert hard_not_worse(Key(open=0, soft=9, shape=9, tie=9), Key(open=0))
    assert not hard_not_worse(Key(open=1), Key(open=0, hard_count=5, hard_magnitude=5))
    assert hard_not_worse(Key(open=0, hard_magnitude=3), Key(open=0, hard_magnitude=3, soft=7, tie=7))


def test_from_words_reads_six_words_by_name() -> None:
    assert KEY_WORDS == 6
    want = Key(open=1, hard_count=2, hard_magnitude=3, soft=4, shape=5, tie=6)
    assert from_words([1, 2, 3, 4, 5, 6]) == want
    with pytest.raises(ValueError):
        from_words([1, 2, 3, 4, 6])  # a five-word block of the old layout: tie would land in shape
    with pytest.raises(ValueError):
        from_words([1, 2, 3, 4, 5, 6, 7])


def test_key_sum_adds_field_by_field() -> None:
    keys = [Key(open=1, tie=5), Key(open=0, soft=2, shape=3, tie=1)]
    assert key_sum(keys) == Key(open=1, soft=2, shape=3, tie=6)
    assert key_sum([]) == Key(open=0)


def test_formulas_floor_once() -> None:
    assert f1(65536, 10, 10, 4) == 65536
    assert f1(65536, 0, 100, 4) == 0
    assert f2(3, 7, 10, 2) == 3
    assert f3(65536, 15, 10, 3) == 65536 * 5 // 3
    assert f3(65536, 5, 10, 3) == 0
    assert f8(100, 15) == 93


def test_f9_f10_floor_once_at_the_end() -> None:
    assert f9([(65536, 1000), (65536, 1414)], 250_000) == 65536 * 2414 * 250_000 // 1_000_000_000
    assert f9([(1, 1)], 999_999_999) == 0
    assert f9([], 1) == 0
    assert f9([(1, 1)], 0) is None
    assert f9([(-1, 1)], 1) is None
    assert f9([(1, LIM + 1)], 1) is None
    assert f9([(LIM, LIM)], LIM) is None
    assert f10([1000, 1414, 1000], 250_000) == 3414 * 250
    assert f10([1], 999) == 0
    assert f10([], 1) == 0
    assert f10([1], LIM + 1) is None
    assert f10([-1], 1) is None
    assert f10([LIM] * 8, LIM) is None
    assert f10([LIM], 1000) == LIM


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


def test_vectors_of_the_kernel_score_tests() -> None:
    """The same cases as the ``formulas_floor_once`` and ``f9_f10_floor_once_at_the_end`` tests in the
    kernel's score.rs: the formulas are not exposed to Python, so both sides pin one table of values."""
    lim = 1 << 40
    assert f1(65536, 99, 10, 4) == 65536
    assert f1(65536, 8, 10, 4) == 65536 * 4 // 16
    assert f1(7, 9, 10, 3) == 7 * 4 // 9
    assert f2(3, 9, 10, 2) == 3 * 4 // 4
    assert f2(3, 11, 10, 2) == 0
    assert f1(1, 0, 0, 0) is None
    assert f1(1, (1 << 63) - 1, 0, 1) is None
    assert f1(lim, lim, -lim, lim) == lim
    assert f9([(1, 1)], 0) is None
    assert f9([(-1, 1)], 1) is None
    assert f9([(1, lim + 1)], 1) is None
    assert f9([(lim, lim)], lim) is None
    assert f10([1000, 1414, 1000], 250_000) == 3414 * 250
    assert f10([1], 999) == 0
    assert f10([1], lim + 1) is None
    assert f10([-1], 1) is None
    assert f10([lim] * 8, lim) is None
    assert f10([lim], 1000) == lim
