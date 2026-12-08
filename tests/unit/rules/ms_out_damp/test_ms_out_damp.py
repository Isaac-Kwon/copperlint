from __future__ import annotations

from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_out_damp import MsOutDamp
from copperlint.rules.registry import REGISTRY

RULE = MsOutDamp()
ROLES = {"U1": "ic", "U2": "ic", "R1": "passive"}
KINDS = {"GND": "ground"}


def board(r_x: float | None = 2.0, value: str = "22", direct: bool = False):  # noqa: ANN201
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "DOUT" if direct or r_x is None else "ADC_OUT")], at=(0, 0)),
        PartSpec("U2", [PadSpec("1", (0, 0), "DOUT")], at=(30, 0)),
    ]
    if r_x is not None and not direct:
        parts.append(
            PartSpec("R1", [PadSpec("1", (0, 0), "ADC_OUT"), PadSpec("2", (1, 0), "DOUT")], at=(r_x, 0))
        )
    return finish(BoardSpec(parts=parts), values={"R1": value})


def intent(**kw: Any) -> dict[str, Any]:
    return {"data_converters": [entry(id="ADC1", part="U1", output_pins=["U1.1"], **kw)]}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES, KINDS), intent=it if it is not None else intent(), **kw)


def checks(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["check"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("MS-OUT-DAMP").tier == "SOFT"


def test_damped_output_next_to_the_pin_is_quiet() -> None:
    assert go(board())[0] == []


def test_output_without_a_series_resistor() -> None:
    assert checks(go(board(r_x=None))[0]) == ["missing"]
    assert checks(go(board(direct=True))[0]) == ["missing"]


def test_distance_limit_to_the_nanometre() -> None:
    assert go(board(r_x=3.0))[0] == []
    (v,) = go(board(r_x=3.000001))[0]
    assert (v.extra["check"], v.measured, v.limit) == ("far", nm(3.000001), nm(3))
    assert go(board(r_x=6.0), intent(max_output_resistor_mm=6.0))[0] == []
    vs, _ = go(board(r_x=4.0), intent(max_output_resistor_mm=3.5))
    assert source(vs[0])["layer"] == "instance"


def test_value_range() -> None:
    assert checks(go(board(value="1k"))[0]) == ["value"]
    assert checks(go(board(value="4R7"))[0]) == ["value"]
    assert go(board(value="100"))[0] == [] and go(board(value="10"))[0] == []
    vs, ctx = go(board(value="DNP"))
    assert vs == [] and ctx.unknowns


def test_not_applicable() -> None:
    assert go(board(), {"data_converters": [entry(id="A", part="U1")]})[1].not_applicable_reason


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(0, 30),
    st.integers(0, 30),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board()
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent(), facts=facts_of(static, ROLES, KINDS))


def test_one_pin_can_carry_two_findings() -> None:
    # a far resistor of the wrong value: two findings on one output, so the instance counts must allow it
    vs, _ = go(board(r_x=10.0, value="1k"))
    assert checks(vs) == ["far", "value"]
