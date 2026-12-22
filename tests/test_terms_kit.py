"""G5 kit for router terms: (a) zero inside, (b) monotone, (c) Python reference equals the kernel term,
(d) a term never reaches the report. (c) and (d) wait for a kernel term and a rule term.

The hinge values themselves are the key's formulas (``key.py``) and are tested there; here the field is
checked to call them with its band and margin, and the G1 sums to count what the lint counts."""

from __future__ import annotations

import random

import pytest

from copperlint.rules.base import FieldSpec, PathSpec
from copperlint.solver.route import copper_shaping as cs
from copperlint.solver.route import key

W = 65536
PITCH = 100_000
BAND = 1_000_000
MARGIN = 200_000
ALLOW = 5_000_000


def _field(kind: str = "at_least", *, margin: int = MARGIN, axis_only: bool = False) -> FieldSpec:
    return FieldSpec(
        "NOISE-3W",
        W,
        kind,  # type: ignore[arg-type]
        ("F.Cu",),
        "nets",
        ("A",),
        ("B",),
        BAND,
        margin,
        ALLOW,
        ALLOW,
        W,
        200_000,
        200_000,
        axis_only,
    )


def _run(distance: int, n: int, step: int = 1000, **kw: bool) -> list[cs.FieldMove]:
    return [cs.FieldMove(distance, step, **kw)] * n


def test_zero_when_clear_of_band_and_margin() -> None:
    at_most = _field("at_most")
    at_least = _field("at_least")
    assert cs.field_value(at_most, BAND - MARGIN) == 0
    assert cs.field_value(at_least, BAND + MARGIN) == 0
    assert cs.field_cell_cost(at_least, 5_000_000, 707) == 0
    assert cs.pair_cost(at_least, ALLOW - 1) == 0
    assert cs.payer_value(at_least, [_run(BAND + MARGIN, 50)], PITCH) == (0, 0)


def test_field_calls_the_key_hinges_with_band_and_margin() -> None:
    rng = random.Random(3)
    for _ in range(200):
        d = rng.randrange(0, 3 * BAND)
        assert cs.field_value(_field("at_least"), d) == key.f2(W, d, BAND, MARGIN)
        assert cs.field_value(_field("at_most"), d) == key.f1(W, d, BAND, MARGIN)
    assert cs.pair_cost(_field(), ALLOW + 1_000_000) == key.f3(W, ALLOW + 1_000_000, ALLOW, ALLOW)


def test_declines_outside_the_domain_instead_of_clamping() -> None:
    assert cs.field_value(_field(margin=0), BAND) is None
    assert cs.field_cell_cost(_field(margin=0), BAND, 1000) is None
    assert cs.payer_value(_field(margin=0), [_run(BAND // 2, 3)], PITCH, pull_below_allowance=True) is None
    assert cs.in_band_nm(_field(), _run(0, 1), 0) is None
    assert key.f9([(W, 1000)], 0) is None
    assert key.f9([(-1, 1000)], PITCH) is None
    assert key.f10([-1], PITCH) is None


def test_monotone_in_the_measure() -> None:
    rng = random.Random(7)
    for _ in range(200):
        a, b = sorted(rng.randrange(0, 4_000_000) for _ in range(2))
        lo_most, hi_most = cs.field_value(_field("at_most"), a), cs.field_value(_field("at_most"), b)
        lo_least, hi_least = cs.field_value(_field("at_least"), a), cs.field_value(_field("at_least"), b)
        assert lo_most is not None and hi_most is not None and lo_most <= hi_most
        assert lo_least is not None and hi_least is not None and lo_least >= hi_least
        pa, pb = cs.pair_cost(_field(), a + ALLOW), cs.pair_cost(_field(), b + ALLOW)
        assert pa is not None and pb is not None and pa <= pb
    spec = PathSpec("ROUTE-VIA", W, "vias", ("A",), 2, W)
    prev = W
    for n in range(0, 12):
        cur = cs.path_multiplier(spec, W, n)
        assert cur >= prev or n <= 2
        assert W <= cur <= cs.MULT_MAX
        prev = cur


def test_in_band_length_counts_what_the_lint_counts() -> None:
    f = _field()
    inside = _run(BAND - 1, 10) + _run(BAND - 1, 2, 1414)
    assert cs.in_band_nm(f, inside, PITCH) == (10 * 1000 + 2 * 1414) * PITCH // 1000
    assert cs.in_band_nm(f, _run(BAND, 10), PITCH) == 0  # the band is strict
    assert cs.in_band_nm(f, _run(0, 10, via=True), PITCH) == 0  # a via has no length in the band
    axis = _field(axis_only=True)
    crossing = _run(0, 4, along_source=False) + _run(0, 6)
    assert cs.in_band_nm(axis, crossing, PITCH) == 6 * PITCH
    assert cs.in_band_nm(f, crossing, PITCH) == 10 * PITCH


def test_soft_is_the_rule_cost_per_source_store_and_shape_is_the_pull() -> None:
    f = _field()
    n_over = ALLOW // PITCH + 10  # 10 pitches over the allowance in one store
    soft, shape = cs.payer_value(f, [_run(0, n_over)], PITCH) or (-1, -1)
    want = key.f3(W, n_over * PITCH, ALLOW, ALLOW)
    assert want is not None and want > 0 and soft == want
    assert shape > 0
    # the same length split over two stores is two pairs, each under the allowance: no reported cost
    half = n_over // 2
    soft2, shape2 = cs.payer_value(f, [_run(0, half), _run(0, n_over - half)], PITCH) or (-1, -1)
    assert soft2 == 0
    assert shape2 == shape  # the pull is summed over the stores and floored once


def test_under_the_allowance_pulls_only_through_shape() -> None:
    f = _field()
    under = [_run(BAND // 2, 10)]
    pull = cs.shape_q16(f, under[0], PITCH)
    assert pull is not None and pull > 0
    assert cs.payer_value(f, under, PITCH, pull_below_allowance=True) == (0, pull)
    assert cs.payer_value(f, under, PITCH, pull_below_allowance=False) == (0, 0)
    assert cs.payer_value(f, under, PITCH) == (0, pull if cs.PULL_BELOW_ALLOWANCE else 0)
    over = [_run(0, ALLOW // PITCH + 1)]
    assert cs.payer_value(f, over, PITCH, pull_below_allowance=False) == cs.payer_value(
        f, over, PITCH, pull_below_allowance=True
    )


def test_floor_once_integers_only() -> None:
    assert key.f9([(W, 1000)] * 10, PITCH) == W * 1000 * 10 * PITCH // 1_000_000_000
    assert key.f9([(1, 1)] * 3, 1) == 0
    assert key.f10([1000, 1414], PITCH) == 2414 * PITCH // 1000
    assert cs.f5(1000, W + W // 2) == 1500
    assert isinstance(cs.f4(W, W, 707), int)


def test_multiplier_decays_under_budget_and_is_clamped() -> None:
    spec = PathSpec("ROUTE-VIA", W, "vias", ("A",), 4, W)
    assert cs.path_multiplier(spec, 4 * W, 0) < 4 * W
    assert cs.path_multiplier(spec, W, 0) == W
    assert cs.path_multiplier(spec, cs.MULT_MAX, 10_000) == cs.MULT_MAX


@pytest.mark.skip(reason="needs a kernel term (R2-8) and a rule that declares one (R2-7)")
def test_python_equals_kernel_and_report_unchanged() -> None:
    raise AssertionError
