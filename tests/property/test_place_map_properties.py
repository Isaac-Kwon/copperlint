"""Placement colour map: the colour function, the percentile and the single clip sort."""

from __future__ import annotations

import sys
from fractions import Fraction
from math import ceil
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "solver"))

from place_map_helpers import UNROUTED, load_model  # type: ignore[import-not-found]  # noqa: E402  # pyright: ignore[reportMissingImports]

from copperlint.solver import place_map  # noqa: E402
from copperlint.solver.place_map import colour_index, p95_clip  # noqa: E402

DS = st.integers(min_value=-(10**9), max_value=10**9)
CLIP = st.integers(min_value=0, max_value=10**9)


@given(DS, CLIP)
def test_colour_is_symmetric_and_in_range(ds: int, clip: int) -> None:
    c = colour_index(ds, clip)
    assert 0 <= c <= 8
    assert colour_index(-ds, clip) == 8 - c


@given(DS, CLIP)
def test_colour_is_neutral_only_for_zero_or_no_clip(ds: int, clip: int) -> None:
    assert (colour_index(ds, clip) == 4) == (ds == 0 or clip == 0)


@given(st.integers(min_value=0, max_value=10**9), st.integers(min_value=0, max_value=10**9), CLIP)
def test_colour_grows_with_the_size_of_the_change(a: int, b: int, clip: int) -> None:
    lo, hi = sorted((a, b))
    assert colour_index(lo, clip) <= colour_index(hi, clip)
    assert colour_index(-lo, clip) >= colour_index(-hi, clip)


@given(st.lists(st.integers(min_value=0, max_value=10**9), max_size=300))
def test_p95_is_nearest_rank(values: list[int]) -> None:
    got = p95_clip(values)
    if not values:
        assert got == 0
        return
    rank = ceil(Fraction(95 * len(values), 100))
    assert got == sorted(values)[rank - 1]


def test_the_clip_sort_runs_once_per_map(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real = place_map.p95_clip

    def spy(values: object) -> int:
        calls.append(1)
        return real(values)  # type: ignore[arg-type]

    monkeypatch.setattr(place_map, "p95_clip", spy)
    load_model(UNROUTED, routed=False).map(radius_nm=2_000_000, exact_cells=1)
    assert len(calls) == 1
