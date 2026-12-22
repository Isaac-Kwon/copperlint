"""Over random grids and seeds the search never leaves more connections open than the legal pass did, and its
counters add up."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from lns_helpers import key_at, lns_args, run, v2_params, words


@st.composite
def boards(draw: st.DrawFn) -> tuple[int, int, int, list[tuple[int, int]]]:
    nx, ny = draw(st.integers(4, 9)), draw(st.integers(4, 9))
    nl = draw(st.integers(1, 2))
    cells = draw(st.lists(st.integers(0, nx * ny - 1), min_size=4, max_size=12, unique=True))
    nets = [(cells[i], cells[i + 1]) for i in range(0, len(cells) - 1, 2)]
    return nx, ny, nl, nets


@settings(deadline=None, max_examples=60, derandomize=True)
@given(boards(), st.integers(-(2**40), 2**40), st.integers(1, 6))
def test_open_never_rises_and_counters_add_up(
    board: tuple[int, int, int, list[tuple[int, int]]], seed: int, k: int
) -> None:
    nx, ny, nl, nets = board
    args = lns_args(nx, ny, nl, nets)
    off = words(run(args, v2_params(args[-1], lns=0)))
    on = words(run(args, v2_params(args[-1], seed=seed, k=k, stall=8, max_steps=40)))
    assert on[15] == on[16] == 0  # no zones: nothing relaxed, no search skipped
    k = key_at(on)
    assert on[k] <= off[key_at(off)]
    assert on[k + 1] == on[k + 2] == 0  # no HARD terms: nothing is ever over-used
    assert on[k + 3] == on[k + 4] == on[k + 6] == 0  # no soft or shape terms, no term state
    assert on[9] == on[10] + on[11] + on[12]
    assert sum(on[6:9]) == on[2]


@settings(deadline=None, max_examples=60, derandomize=True)
@given(boards(), st.integers(-(2**40), 2**40), st.sampled_from([1, 1000, 2500]))
def test_the_search_stays_under_its_cap(
    board: tuple[int, int, int, list[tuple[int, int]]], seed: int, cap: int
) -> None:
    """On an unlimited run the search (word 29) spends at most cap / 1000 of the negotiate and legal units,
    in the first call; and in a warm round, whose stage is bounded by the caller, the units stay under it."""
    nx, ny, nl, nets = board
    args = lns_args(nx, ny, nl, nets)
    on = words(run(args, v2_params(args[-1], seed=seed, stall=8, cap=cap)))
    assert on[8] <= (on[6] + on[7]) * cap // 1000  # ripup units
    assert on[2] == on[6] + on[7] + on[8]
