# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, finish, run
from soft_board_builder import check_deltas, move_of
from switcher_support import intent, regulator

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_cin_order import PwrCinOrder
from copperlint.rules.registry import REGISTRY

RULE = PwrCinOrder()
VALUES = {"C1": "100n", "C2": "10u", "C3": "22u"}


def board(
    small_x: float = 2.0, big_x: float = 6.0, third: bool = False, values: dict[str, str] | None = None
):  # noqa: ANN201
    """U1 VIN pad at the origin; the small capacitor C1 at ``small_x`` and the bulk C2 at ``big_x`` on the x axis."""
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "VIN"), PadSpec("2", (0, 3), "SW")], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), "VIN"), PadSpec("2", (0, 1), "GND")], at=(small_x, 0)),
        PartSpec("C2", [PadSpec("1", (0, 0), "VIN"), PadSpec("2", (0, 1), "GND")], at=(big_x, 0)),
    ]
    if third:
        parts.append(PartSpec("C3", [PadSpec("1", (0, 0), "VIN"), PadSpec("2", (0, 1), "GND")], at=(9, 0)))
    return finish(BoardSpec(parts=parts), values=values or VALUES)


def entry(**kw: Any) -> dict[str, Any]:
    return intent(regulator(input_net="VIN", input_caps=["C1", "C2"], **kw))


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, intent=it or entry(), **kw)


def test_registered() -> None:
    r = REGISTRY.get("PWR-CIN-ORDER")
    assert r.tier == "SOFT" and r.needs == frozenset()


def test_small_capacitor_nearest_the_pin_is_clean() -> None:
    vs, ctx = go(board(2.0, 6.0))
    assert vs == [] and ctx.not_applicable_reason is None


def test_swapped_order_fires_with_the_excess() -> None:
    (v,) = go(board(6.0, 2.0))[0]
    assert (v.measured, v.limit, v.unit) == (4_000_000, 500_000, "mm")
    assert v.extra["cap"] == "C1" and v.extra["larger"] == "C2" and v.refs[0] == "C1"
    assert v.nets == ("VIN",)


@pytest.mark.parametrize(("big_x", "fires"), [(1.5, False), (1.499, True)])
def test_tolerance_is_strict_to_the_micrometre(big_x: float, fires: bool) -> None:
    vs, _ = go(board(2.0, big_x))
    assert bool(vs) is fires
    if fires:
        assert vs[0].measured == 501_000


def test_similar_values_are_not_ordered() -> None:
    vals = {"C1": "10u", "C2": "22u"}
    assert go(board(6.0, 2.0, values=vals))[0] == []
    vals = {"C1": "10u", "C2": "47u"}
    assert len(go(board(6.0, 2.0, values=vals))[0]) == 1


def test_ratio_param_changes_the_classes() -> None:
    vals = {"C1": "10u", "C2": "22u"}
    vs, _ = go(board(6.0, 2.0, values=vals), params={"min_value_ratio": 2.0})
    assert len(vs) == 1


def test_three_capacitors_report_each_misplaced_small_one_once() -> None:
    b = board(6.0, 2.0, third=True)  # C1 100n at 6, C2 10u at 2, C3 22u at 9
    vs, _ = go(b, intent(regulator(input_net="VIN", input_caps=["C1", "C2", "C3"])))
    assert [v.extra["cap"] for v in vs] == ["C1"]
    assert vs[0].extra["larger"] == "C2"  # the larger capacitor it loses to by the most


def test_unreadable_value_is_unknown_and_left_out() -> None:
    vs, ctx = go(board(6.0, 2.0, values={"C1": "DNP", "C2": "10u"}))
    assert vs == [] and any("cap_value" in u.kind for u in ctx.unknowns)
    assert ctx.not_applicable_reason is not None


def test_instance_limit_on_the_regulator_entry() -> None:
    vs, _ = go(board(6.0, 2.0), entry(cin_order_tol_mm=5.0))
    assert vs == []
    vs, _ = go(board(6.0, 2.0), entry(cin_order_tol_mm=3.0))
    assert source(vs[0])["layer"] in ("instance", "board") and vs[0].limit == 3_000_000


def test_not_applicable_without_two_input_caps_or_an_input_net() -> None:
    one = intent(regulator(input_net="VIN", input_caps=["C1"]))
    assert go(board(), one)[1].not_applicable_reason
    nonet = intent(regulator(input_caps=["C1", "C2"]))
    assert go(board(), nonet)[1].not_applicable_reason
    assert go(board(), {"regulators": []})[1].not_applicable_reason


def test_translation_invariance() -> None:
    from perturb import translate

    b = board(6.0, 2.0)
    base = [(v.measured, v.discriminator) for v in go(b)[0]]
    assert base == [(4_000_000, "R1|C1")]
    assert [(v.measured, v.discriminator) for v in go(translate(b))[0]] == base


def test_part_not_in_the_entry_changes_nothing() -> None:
    from perturb import translate  # noqa: F401

    base = go(board(6.0, 2.0))[0]
    b = board(6.0, 2.0, third=True)  # C3 exists on the board but is not listed
    assert [(v.measured, v.discriminator) for v in go(b)[0]] == [(v.measured, v.discriminator) for v in base]


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(0, 12),
    st.integers(0, 6),
    st.sampled_from([0, 90_000, 180_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board(6.0, 2.0)
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    from mixed_support import facts_of

    check_deltas(RULE, static, pl, moves, intent=entry(), facts=facts_of(static))
