"""G5 kit for router terms: (a) zero inside, (b) monotone, (c) Python reference equals the kernel term,
(d) a term never reaches the report. (c) and (d) wait for a kernel term and a rule term."""

from __future__ import annotations

import random

import pytest

from copperlint.rules.base import FieldSpec, PathSpec
from copperlint.solver.route import copper_shaping as cs

W = 65536


def _field(kind: str, limit: int = 1_000_000, margin: int = 200_000) -> FieldSpec:
    return FieldSpec("NOISE-3W", W, kind, ("F.Cu",), "nets", ("A",), ("B",), limit, margin, W)  # type: ignore[arg-type]


def test_zero_when_clear_of_limit_and_margin() -> None:
    at_most = _field("at_most")
    at_least = _field("at_least")
    assert cs.field_value(at_most, 1_000_000 - 200_000) == 0
    assert cs.field_value(at_least, 1_000_000 + 200_000) == 0
    assert cs.field_cell_cost(at_least, 5_000_000, 707) == 0
    assert cs.f3(W, 900, 1000, 1000) == 0


def test_monotone_in_the_measure() -> None:
    rng = random.Random(7)
    for _ in range(200):
        a, b = sorted(rng.randrange(0, 4_000_000) for _ in range(2))
        assert cs.field_value(_field("at_most"), a) <= cs.field_value(_field("at_most"), b)
        assert cs.field_value(_field("at_least"), a) >= cs.field_value(_field("at_least"), b)
        assert cs.f3(W, a, 1000, 1000) <= cs.f3(W, b, 1000, 1000)
    spec = PathSpec("ROUTE-VIA", W, "vias", ("A",), 2, W)
    prev = W
    for n in range(0, 12):
        cur = cs.path_multiplier(spec, W, n)
        assert cur >= prev or n <= 2
        assert W <= cur <= cs.MULT_MAX
        prev = cur


def test_multiplier_decays_under_budget_and_is_clamped() -> None:
    spec = PathSpec("ROUTE-VIA", W, "vias", ("A",), 4, W)
    assert cs.path_multiplier(spec, 4 * W, 0) < 4 * W
    assert cs.path_multiplier(spec, W, 0) == W
    assert cs.path_multiplier(spec, cs.MULT_MAX, 10_000) == cs.MULT_MAX


def test_floor_once_integers_only() -> None:
    assert cs.f1(W, 1_100_000, 1_000_000, 200_000) == W * 300_000 * 300_000 // 200_000
    assert cs.f5(1000, W + W // 2) == 1500
    assert isinstance(cs.f4(W, W, 707), int)


@pytest.mark.skip(reason="needs a kernel term (R2-8) and a rule that declares one (R2-7)")
def test_python_equals_kernel_and_report_unchanged() -> None:
    raise AssertionError
