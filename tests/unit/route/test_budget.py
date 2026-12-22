"""The work-unit budget: shares of the remainder, failed spends spend nothing, unlimited stays unlimited."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from copperlint.solver.route.budget import SHARES, Budget, Stage


def test_split_takes_a_share_of_the_remainder() -> None:
    b = Budget(1000)
    a = b.split(600)
    assert (a.cap, b.left) == (600, 400)
    c = b.split(500)
    assert (c.cap, b.left) == (200, 200)
    assert Budget(7).split(500).cap == 3


def test_failed_spend_spends_nothing_and_give_back_returns_the_rest() -> None:
    b = Budget(100)
    s = b.split(500)
    assert s.spend(30)
    assert not s.spend(21)
    assert (s.used, s.left()) == (30, 20)
    assert s.spend(20)
    assert s.exhausted()
    b2 = Budget(100)
    s2 = b2.split(500)
    s2.spend(10)
    b2.give_back(s2)
    assert b2.left == 90


def test_unlimited_stays_unlimited() -> None:
    b = Budget(-1)
    s = b.split(300)
    assert (s.cap, s.left(), b.left) == (-1, -1, -1)
    assert s.spend(1 << 40)
    assert not s.exhausted()
    b.give_back(s)
    assert b.left == -1


def test_negative_spend_is_refused() -> None:
    s = Stage(10)
    assert not s.spend(-1)
    assert s.used == 0


@given(st.integers(0, 10**9), st.lists(st.integers(0, 1000), max_size=6))
def test_units_are_conserved(total: int, shares: list[int]) -> None:
    """Whatever the stages spend, what is left plus what was spent is the total."""
    b = Budget(total)
    spent = 0
    for permille in shares:
        s = b.split(permille)
        n = s.cap // 2
        assert s.spend(n)
        spent += n
        b.give_back(s)
    assert b.left + spent == total


def test_default_shares() -> None:
    assert SHARES == {"negotiate": 600, "legal": 500, "ripup": 800, "retry": 500, "joins": 1000}
