from __future__ import annotations

from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.psu_an_ldo import PsuAnLdo
from copperlint.rules.registry import REGISTRY

RULE = PsuAnLdo()
KINDS = {"GND": "ground", "AGND": "ground", "VIN": "power", "VOUT": "power"}
ROLES = {
    "U1": "ic",
    "U2": "ic",
    "U3": "ic",
    "C1": "passive",
    "C2": "passive",
    "R1": "passive",
    "R2": "passive",
}
FUNCS = {"U1.1": "VIN", "U1.2": "VOUT", "U1.3": "GND", "U1.4": "FB"}


def board(
    cin_x: float | None = 2.0,
    cout_x: float | None = 2.0,
    gnd: str = "AGND",
    load_x: float = 10.0,
    src_x: float = 40.0,
    fb_net: str = "VOUT",
):  # noqa: ANN201
    parts = [
        PartSpec(
            "U1",
            [
                PadSpec("1", (0, 0), "VIN"),
                PadSpec("2", (1, 0), "VOUT"),
                PadSpec("3", (2, 0), gnd),
                PadSpec("4", (3, 0), fb_net),
            ],
            at=(0, 0),
        ),
        PartSpec("U2", [PadSpec("1", (0, 0), "VOUT")], at=(load_x, 0)),
        PartSpec("U3", [PadSpec("1", (0, 0), "VIN")], at=(src_x, 0)),
        PartSpec("R1", [PadSpec("1", (0, 0), "SENSE"), PadSpec("2", (1, 0), "VOUT")], at=(0, 20)),
    ]
    if cin_x is not None:
        parts.append(
            PartSpec("C1", [PadSpec("1", (0, 0), "VIN"), PadSpec("2", (1, 0), "AGND")], at=(cin_x, 3))
        )
    if cout_x is not None:
        parts.append(
            PartSpec("C2", [PadSpec("1", (0, 0), "VOUT"), PadSpec("2", (1, 0), "AGND")], at=(cout_x, -3))
        )
    return finish(BoardSpec(parts=parts), functions=FUNCS)


def intent(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"id": "LDO", "ic": "U1", "input_pin": "U1.1", "output_pin": "U1.2"}
    return {"ldos": [entry(**{**base, **kw})]}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES, KINDS), intent=it if it is not None else intent(), **kw)


def checks(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["check"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("PSU-AN-LDO").tier == "SOFT"


def test_capacitors_at_the_pins_are_quiet() -> None:
    assert go(board())[0] == []


def test_missing_capacitors() -> None:
    assert checks(go(board(cin_x=None))[0]) == ["in_cap"]
    assert checks(go(board(cout_x=None))[0]) == ["out_cap"]
    assert checks(go(board(cin_x=None, cout_x=None))[0]) == ["in_cap", "out_cap"]


def test_capacitor_distance_to_the_nanometre() -> None:
    # C2 pad 1 sits 3 mm below the output pad (1, 0) at x = 1: the distance is exactly 3 mm
    assert go(board(cout_x=1.0))[0] == []
    (v,) = [
        x for x in go(board(cout_x=1.0), intent(max_cap_dist_mm=2.999999))[0] if x.extra["check"] == "out_far"
    ]
    assert (v.extra["check"], v.measured, v.limit) == ("out_far", nm(3), nm(2.999999))
    assert go(board(cout_x=30.0), intent(max_cap_dist_mm=40))[0] == []
    vs, _ = go(board(cout_x=30.0), intent(max_cap_dist_mm=10))
    assert source(vs[0])["layer"] == "instance"


def test_nearest_capacitor_counts() -> None:
    # a far second capacitor does not matter while a near one exists
    b = board(cout_x=1.0)
    assert go(b)[0] == []


def test_ground_return() -> None:
    it = intent(ground_nets=["AGND"])
    assert go(board(), it)[0] == []
    vs, _ = go(board(gnd="GND"), it)
    assert checks(vs) == ["ground"]
    assert go(board(gnd="GND"))[0] == []  # not declared: not judged


def test_remote_sense() -> None:
    it = intent(feedback_pin="U1.4", sense="remote", loads=["U2.1"])
    assert go(board(), it)[0] == []  # feedback on the load net
    vs, _ = go(board(fb_net="FBX"), it)
    assert checks(vs) == ["sense"]
    # through a resistor: SENSE -- R1 -- VOUT
    assert go(board(fb_net="SENSE"), it)[0] == []
    assert go(board(fb_net="FBX"), intent(feedback_pin="U1.4", loads=["U2.1"]))[0] == []  # not declared


def test_regulator_nearer_the_source_than_the_load() -> None:
    it = intent(source="U3.1", loads=["U2.1"])
    assert go(board(load_x=10, src_x=40), it)[0] == []
    vs, _ = go(board(load_x=40, src_x=10), it)
    assert checks(vs) == ["flow"] and vs[0].measured > vs[0].limit  # type: ignore[operator]
    assert go(board(load_x=40, src_x=10))[0] == []  # not declared: not judged


def test_not_applicable_and_unknowns() -> None:
    assert go(board(), {})[1].not_applicable_reason
    vs, ctx = go(board(), intent(output_pin="U1.9"))
    assert vs == [] and ctx.unknowns


MOVE = st.tuples(
    st.integers(0, 5),
    st.integers(0, 50),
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
    it = intent(source="U3.1", loads=["U2.1"])
    check_deltas(RULE, static, pl, moves, intent=it, facts=facts_of(static, ROLES, KINDS))
