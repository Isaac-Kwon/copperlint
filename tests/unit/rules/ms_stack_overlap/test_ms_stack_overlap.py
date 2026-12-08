from __future__ import annotations

from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_stack_overlap import MsStackOverlap
from copperlint.rules.registry import REGISTRY

RULE = MsStackOverlap()
LAYERS4 = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def board(clk_layer: str = "B.Cu", clk_dy: float = 0.1, cross: bool = False, layers=("F.Cu", "B.Cu")):  # noqa: ANN001, ANN201
    clk = trk(0, clk_dy, 20, clk_dy, w=0.2, layer=clk_layer, net="CLK")
    if cross:
        clk = trk(10, -5, 10, 5, w=0.2, layer=clk_layer, net="CLK")
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(40, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.2, net="AIN"), clk],
        copper=layers,
    )
    return finish(spec)


INTENT = {
    "net_classes": [entry(id="A", nets=["AIN"], kind="analog"), entry(id="D", nets=["CLK"], kind="clock")],
}


def go(b, intent=INTENT, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], {}), intent=intent, **kw)


def test_registered() -> None:
    assert REGISTRY.get("MS-STACK-OVERLAP").tier == "SOFT"


def test_clock_over_analog_on_the_next_layer_fires() -> None:
    (v,) = go(board())[0]
    assert (v.measured, v.limit, v.nets) == (nm(20), nm(2), ("AIN", "CLK"))


def test_crossing_at_a_right_angle_is_one_width_long() -> None:
    assert go(board(cross=True))[0] == []


def test_offset_beyond_the_copper_overlap_does_not_fire() -> None:
    assert go(board(clk_dy=0.19))[0] != [] and go(board(clk_dy=0.21))[0] == []


def test_layers_with_a_plane_between_are_not_adjacent() -> None:
    assert go(board("In2.Cu", layers=LAYERS4))[0] == []
    assert go(board("In1.Cu", layers=LAYERS4))[0] != []


def test_same_layer_is_not_this_rule() -> None:
    assert go(board("F.Cu"))[0] == []


def test_limit_per_net_and_board_param() -> None:
    lim = entry(id="L1", rule="MS-STACK-OVERLAP", param="max_overlap_mm", value=20.0, on={"net": "CLK"})
    assert go(board(), intent={**INTENT, "limits": [lim]})[0] == []
    assert go(board(), params={"max_overlap_mm": 25.0})[0] == []


def test_not_applicable_without_domains_and_on_one_layer() -> None:
    assert go(board(), intent={})[1].not_applicable_reason
    assert go(board("F.Cu", layers=("F.Cu",)))[1].not_applicable_reason
