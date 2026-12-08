from __future__ import annotations

import pytest
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_dig_away import MsDigAway
from copperlint.rules.registry import REGISTRY

RULE = MsDigAway()


def board(gap: float = 0.5, layer: str = "F.Cu", cross: bool = False):  # noqa: ANN201
    clk = trk(0, gap, 20, gap, w=0.2, layer=layer, net="CLK")
    if cross:
        clk = trk(10, -5, 10, 5, w=0.2, layer=layer, net="CLK")
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(40, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.2, net="AIN"), clk],
    )
    return finish(spec)


def intent(**more: object) -> dict[str, object]:
    return {
        "data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])],
        "net_classes": [entry(id="N1", nets=["CLK"], kind="clock")],
        **more,
    }


def go(b, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(
        RULE, b, facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}), intent=kw.pop("intent", intent()), **kw
    )


def test_registered() -> None:
    assert REGISTRY.get("MS-DIG-AWAY").tier == "SOFT"


def test_parallel_run_inside_three_widths_is_counted_whole() -> None:
    (v,) = go(board(0.5))[0]
    assert (v.measured, v.limit, v.nets) == (nm(20), nm(5), ("AIN", "CLK"))
    assert go(board(0.59))[0] != [] and go(board(0.61))[0] == []


def test_a_right_angle_crossing_stays_under_the_limit() -> None:
    assert go(board(cross=True))[0] == []


def test_other_layer_does_not_count() -> None:
    assert go(board(layer="B.Cu"))[0] == []


@pytest.mark.parametrize(("limit", "fires"), [(20.0, False), (19.999999, True)])
def test_coupled_limit_per_net(limit: float, fires: bool) -> None:
    lim = entry(id="L1", rule="MS-DIG-AWAY", param="max_coupled_mm", value=limit, on={"net": "AIN"})
    vs, _ = go(board(0.5), intent=intent(limits=[lim]))
    assert bool(vs) is fires
    if fires:
        assert source(vs[0])["layer"] == "instance"


def test_spacing_limit_changes_the_verdict() -> None:
    lim = entry(id="L1", rule="MS-DIG-AWAY", param="spacing_w", value=1.0, on={"net": "CLK"})
    assert go(board(0.5), intent=intent(limits=[lim]))[0] == []  # 0.5 mm is over one width of 0.2 mm
    assert go(board(0.5), params={"spacing_w": 1.0})[0] == []


def test_not_applicable_and_proposed_entries_are_ignored() -> None:
    b = board()
    assert go(b, intent={})[1].not_applicable_reason
    prop = intent(data_converters=[{**intent()["data_converters"][0], "status": "proposed"}])  # type: ignore[index]
    assert go(b, intent=prop)[1].not_applicable_reason


def test_translation_invariance() -> None:
    from perturb import translate

    b = board(0.5)
    base = [(v.measured, v.discriminator) for v in go(b)[0]]
    moved = translate(b)
    assert [(v.measured, v.discriminator) for v in go(moved)[0]] == base
