"""The incremental PROX-DECAP against the frozen first implementation: same results, deltas and states."""

from __future__ import annotations

import importlib.util
import random
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from place_boards import MM, synth
from prox_decap_oracle import ProxDecap as OldProx
from prox_decap_oracle import hungarian_reference
from soft_board_builder import prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Placement
from copperlint.rules.base import Move
from copperlint.rules.builtin import _prox
from copperlint.rules.builtin._prox import hungarian, hungarian_py
from copperlint.rules.builtin.prox_decap import ProxDecap

NEW, OLD = ProxDecap(), OldProx()


def digest(state: Any) -> list[Any]:
    return [
        (
            [(p.cap.row, p.cap.pad, p.pin.row, p.pin.pad, p.d, p.limit) for p in r.pairs],
            r.cost,
            r.shaping,
            [c.row for c in r.out_of_reach],
        )
        for r in state.results
    ]


def gridded(pl: Placement, grid: int) -> Placement:
    """Snap every part to a coarse grid: equal distances, so many ties between assignments."""
    return Placement(
        x=(pl.x // grid) * grid,
        y=(pl.y // grid) * grid,
        rot=pl.rot,
        side=pl.side,
        locked=pl.locked,
        outline=pl.outline,
    )


def random_move(rng: random.Random, n: int, pl: Placement, grid: int, near: bool) -> Move:
    rows = tuple(sorted(rng.sample(range(n), rng.choice([1, 1, 1, 2, 3]))))
    span = 6 * MM if near else int(pl.x.max())
    return Move(
        rows,
        tuple(int(pl.x[r]) + rng.randrange(-span, span + 1, grid) for r in rows),
        tuple(int(pl.y[r]) + rng.randrange(-span, span + 1, grid) for r in rows),
        tuple(rng.choice([0, 90_000, 180_000]) for _ in rows),
        tuple(rng.choice([0, 0, 0, 1]) for _ in rows),
    )


def check(n: int, seed: int, grid: int, moves: int, shrink: int = 3) -> None:
    static, pl, rt, facts = synth(n, seed)
    pl = gridded(pl, grid) if grid > 1 else pl
    # pull the parts together so that capacitors are in reach of supply pins
    pl = Placement(
        x=pl.x // shrink, y=pl.y // shrink, rot=pl.rot, side=pl.side, locked=pl.locked, outline=pl.outline
    )
    if grid > 1:
        pl = gridded(pl, grid)
    vn, _ = run(NEW, static, pl, rt, facts=facts)
    vo, _ = run(OLD, static, pl, rt, facts=facts)
    # the frozen copy predates per-instance limits, so it attaches no limit source
    assert [replace(v, limit_ref=None) for v in vn] == vo
    sn, so = prepared(NEW, static, pl, facts=facts), prepared(OLD, static, pl, facts=facts)
    assert digest(sn) == digest(so)
    rng = random.Random(seed * 31 + n)
    for step in range(moves):
        mv = random_move(rng, n, pl, max(grid, 100_000), near=step % 3 != 0)
        assert NEW.delta_cost(sn, mv) == OLD.delta_cost(so, mv)
        assert NEW.shaping(sn, mv) == OLD.shaping(so, mv)
        if rng.random() < 0.5:
            sn, so = NEW.apply(sn, mv), OLD.apply(so, mv)
            assert digest(sn) == digest(so)
    assert NEW.shaping_total(sn) == OLD.shaping_total(so)


@given(
    seed=st.integers(0, 10_000),
    n=st.integers(8, 60),
    grid=st.sampled_from([1, 500_000, 1_000_000]),
    shrink=st.sampled_from([1, 2, 3]),
)
def test_same_as_the_first_implementation(seed: int, n: int, grid: int, shrink: int) -> None:
    check(n, seed, grid, moves=15, shrink=shrink)


def test_dense_supply_net_identical() -> None:
    check(150, 5, 1_000_000, moves=40, shrink=2)


@given(st.integers(1, 12), st.integers(0, 6), st.integers(0, 10_000), st.sampled_from([2, 5, 1 << 90]))
def test_hungarian_trace_equals_the_reference(n: int, extra: int, seed: int, span: int) -> None:
    rng = random.Random(seed)
    cost = [[rng.randrange(span) for _ in range(n + extra)] for _ in range(n)]
    assert hungarian(cost) == hungarian_reference(cost)


@pytest.mark.parametrize(
    "cost",
    [
        [[1 << 250]],
        [[1 << 250, 0], [0, 1 << 250]],
        [[-(1 << 300), 1 << 300, 7], [1 << 300, 3, -(1 << 299)]],
        [[(1 << 400) + k * j for j in range(4)] for k in range(3)],
    ],
)
def test_hungarian_with_costs_far_beyond_its_old_infinity(cost: list[list[int]]) -> None:
    import itertools

    m = len(cost[0])
    best = min(
        itertools.permutations(range(m), len(cost)),
        key=lambda cols: (sum(row[c] for row, c in zip(cost, cols, strict=True)), cols),
    )
    got = hungarian_py(cost)
    assert sum(row[c] for row, c in zip(cost, got, strict=True)) == sum(
        row[c] for row, c in zip(cost, best, strict=True)
    )
    assert hungarian(cost) == got


SPANS = [2, 5, 1 << 40, 1 << 90, (1 << 100) - 1, 1 << 101, 1 << 150]
"""Cost ranges: ties, assign_cost-sized, at the native limit (2**100), beyond it (Python fallback)."""


def _matrix(n: int, extra: int, seed: int, span: int, signed: bool) -> list[list[int]]:
    rng = random.Random(seed)
    lo = -span + 1 if signed else 0
    return [[rng.randrange(lo, span) for _ in range(n + extra)] for _ in range(n)]


@given(
    st.integers(1, 14),
    st.integers(0, 8),
    st.integers(0, 10_000),
    st.sampled_from(SPANS),
    st.booleans(),
)
def test_every_range_equals_the_reference_and_the_python_kernel(
    n: int, extra: int, seed: int, span: int, signed: bool
) -> None:
    """Native inside its range, Python outside: whichever side ran, the result is the same."""
    cost = _matrix(n, extra, seed, span, signed)
    want = hungarian_reference(cost)
    assert hungarian(cost) == want
    assert hungarian_py(cost) == want


@given(st.integers(1, 12), st.integers(0, 6), st.integers(0, 10_000), st.sampled_from(SPANS), st.booleans())
def test_native_kernel_equals_the_reference(n: int, extra: int, seed: int, span: int, signed: bool) -> None:
    """The native function itself (not only the dispatcher): same columns, or a refusal outside its range."""
    native = pytest.importorskip("copperlint_native")
    cost = _matrix(n, extra, seed, span, signed)
    try:
        got = native.hungarian(cost)
    except OverflowError:
        assert span >= 1 << 101
        return
    if span <= 1 << 100:
        assert got == hungarian_reference(cost)
    elif got is not None:
        assert got == hungarian_reference(cost)


def test_native_ties_and_edge_shapes() -> None:
    for cost in ([], [[7]], [[0, 0, 0]], [[5, 5, 5], [5, 5, 5]], [[1, 1], [1, 1]], [[3, 1, 2], [3, 1, 2]]):
        assert hungarian(cost) == hungarian_reference(cost) == hungarian_py(cost)
    with pytest.raises(ValueError):
        hungarian([[1], [2]])


def test_more_rows_than_the_native_limit_falls_back() -> None:
    n = _prox._NATIVE_MAX_ROWS + 3  # pyright: ignore[reportPrivateUsage]
    cost = _matrix(n, 2, 3, 1000, False)
    assert hungarian(cost) == hungarian_py(cost)


def test_env_switch_forces_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPPERLINT_NO_NATIVE", "1")
    assert _prox._load_native() is None  # pyright: ignore[reportPrivateUsage]
    monkeypatch.delenv("COPPERLINT_NO_NATIVE")
    built = importlib.util.find_spec("copperlint_native") is not None
    assert (_prox._load_native() is not None) == built  # pyright: ignore[reportPrivateUsage]
