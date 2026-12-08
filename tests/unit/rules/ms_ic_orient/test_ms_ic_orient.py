from __future__ import annotations

from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_ic_orient import MsIcOrient
from copperlint.rules.registry import REGISTRY

RULE = MsIcOrient()
ROLES = {"U1": "ic", "A1": "passive", "D1": "passive"}


def board(rot: int = 0, a_x: float = 0.0, d_x: float = 40.0):  # noqa: ANN201
    """Converter at (20, 0): analog pins on its west side, digital pins on the east side."""
    u1 = PartSpec(
        "U1",
        [
            PadSpec("1", (-2, 0), "AIN"),
            PadSpec("2", (-2, 1), "AIN2"),
            PadSpec("3", (2, 0), "SCLK"),
            PadSpec("4", (2, 1), "CS"),
        ],
        at=(20, 0),
        rot_deg=rot,
    )
    a1 = PartSpec("A1", [PadSpec("1", (0, 0), "AIN")], at=(a_x, 0))
    d1 = PartSpec("D1", [PadSpec("1", (0, 0), "SCLK")], at=(d_x, 0))
    return finish(BoardSpec(parts=[u1, a1, d1]))


def intent(**kw: Any) -> dict[str, Any]:
    return {
        "data_converters": [
            entry(
                id="ADC1",
                part="U1",
                analog_pins=["U1.1", "U1.2"],
                digital_pins=["U1.3", "U1.4"],
                **kw,
            )
        ],
        "partitions": [
            entry(id="PA", kind="analog", components=["A1"], ground_policy="split_at_boundary"),
            entry(id="PD", kind="digital", components=["D1"], ground_policy="split_at_boundary"),
        ],
    }


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it or intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("MS-IC-ORIENT").tier == "SOFT"


def test_analog_side_toward_analog_region_is_clean() -> None:
    assert go(board(0))[0] == []


def test_flipped_converter_is_180_degrees_off() -> None:
    (v,) = go(board(180))[0]
    assert (v.measured, v.limit, v.unit) == (180_000, 45_000, "deg")
    assert v.extra["converter"] == "ADC1"


@pytest.mark.parametrize(("limit", "fires"), [(90.0, False), (89.999, True)])
def test_limit_is_strict_at_ninety_degrees(limit: float, fires: bool) -> None:
    vs, _ = go(board(90), params={"max_angle_deg": limit})
    assert bool(vs) is fires and (not fires or vs[0].measured == 90_000)


def test_instance_limit_on_the_part() -> None:
    lim = entry(id="L1", rule="MS-IC-ORIENT", param="max_angle_deg", value=100.0, on={"part": "U1"})
    vs, _ = go(board(90), {**intent(), "limits": [lim]})
    assert vs == []
    vs, _ = go(board(180), {**intent(), "limits": [lim]})
    assert source(vs[0])["layer"] == "instance"


def test_one_partition_is_not_judged() -> None:
    it = intent()
    it["partitions"] = it["partitions"][:1]
    vs, ctx = go(board(180), it)
    assert vs == [] and ctx.not_applicable_reason


def test_coinciding_regions_are_not_judged() -> None:
    vs, ctx = go(board(180, a_x=20.0, d_x=20.0))
    assert vs == [] and any("no_axis" in u.kind for u in ctx.unknowns)


def test_not_applicable_without_partitions_or_pins() -> None:
    assert go(board(), {"data_converters": intent()["data_converters"]})[1].not_applicable_reason
    assert go(board(), {"partitions": intent()["partitions"]})[1].not_applicable_reason


def test_translation_invariance() -> None:
    from perturb import translate

    b = board(180)
    base = [(v.measured, v.discriminator) for v in go(b)[0]]
    assert base == [(180_000, "ADC1")]
    assert [(v.measured, v.discriminator) for v in go(translate(b))[0]] == base


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(0, 50),
    st.integers(0, 50),
    st.sampled_from([0, 90_000, 180_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board(0)
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent(), facts=facts_of(static, ROLES))
