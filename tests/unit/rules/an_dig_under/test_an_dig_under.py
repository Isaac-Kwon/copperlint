from __future__ import annotations

import pytest
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.an_dig_under import AnDigUnder
from copperlint.rules.registry import REGISTRY

RULE = AnDigUnder()
ROLES = {"U1": "ic", "U2": "ic"}


def board(clk_y: float = 12.0, layer: str = "F.Cu", extra_via: bool = False):  # noqa: ANN201
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(10, 10)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK"), PadSpec("2", (1, 0), "SCLK")], at=(40, 10)),
        ],
        tracks=[trk(5, clk_y, 15, clk_y, w=0.2, layer=layer, net="CLK"), trk(5, 8, 15, 8, net="SCLK")],
        vias=[via(10, clk_y, net="CLK")] if extra_via else [],
    )
    return finish(spec, courtyards={"U1": 3})


def intent(**more: object) -> dict[str, object]:
    return {
        "data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])],
        "net_classes": [entry(id="N1", nets=["CLK"], kind="clock")],
        **more,
    }


def go(b, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=kw.pop("intent", intent()), **kw)


def test_registered() -> None:
    assert REGISTRY.get("AN-DIG-UNDER").tier == "SOFT"


def test_clock_under_the_body_is_measured_inside_the_courtyard_only() -> None:
    (v,) = go(board())[0]
    assert (v.measured, v.limit, v.unit, v.nets) == (nm(6), 0, "mm", ("CLK",))
    assert v.refs == ("U1",) and v.cost == pytest.approx(6.0)


def test_any_layer_counts_and_a_via_adds_its_diameter() -> None:
    (v,) = go(board(layer="B.Cu"))[0]
    assert v.measured == nm(6)
    (v,) = go(board(extra_via=True))[0]
    assert v.measured == nm(6) + nm(0.6)


def test_outside_the_courtyard_and_own_nets_do_not_fire() -> None:
    assert go(board(clk_y=13.5))[0] == []  # the courtyard ends at 13: 0.5 mm outside
    vs, _ = go(board())
    assert {v.nets for v in vs} == {("CLK",)}  # SCLK is a pin net of the converter itself


def test_edge_of_the_courtyard_to_the_nanometre() -> None:
    b = board(clk_y=13.0)  # on the boundary: inside, the boundary counts
    assert go(b)[0] != []
    b = board(clk_y=13.000001)
    assert go(b)[0] == []


@pytest.mark.parametrize(("limit", "fires"), [(6.0, False), (5.999999, True)])
def test_instance_limit_is_strict_and_reported(limit: float, fires: bool) -> None:
    lim = entry(id="L1", rule="AN-DIG-UNDER", param="max_under_mm", value=limit, on={"part": "U1"})
    vs, _ = go(board(), intent=intent(limits=[lim]))
    assert bool(vs) is fires
    if fires:
        assert source(vs[0])["layer"] == "instance" and source(vs[0])["entry"] == "limits/L1"


def test_a_net_limit_and_the_board_param() -> None:
    b = board()
    lim = entry(id="L2", rule="AN-DIG-UNDER", param="max_under_mm", value=7, on={"net": "CLK"})
    assert go(b, intent=intent(limits=[lim]))[0] == []
    assert go(b, params={"max_under_mm": 7.0})[0] == []


def test_not_applicable_without_intent_or_digital_nets() -> None:
    b = board()
    vs, ctx = go(b, intent={})
    assert vs == [] and ctx.not_applicable_reason
    only = {"data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"])]}
    vs, ctx = go(b, intent=only)
    assert ctx.not_applicable_reason  # no digital net known
    proposed = intent(data_converters=[{**intent()["data_converters"][0], "status": "proposed"}])  # type: ignore[index]
    assert go(b, intent=proposed)[1].not_applicable_reason


def test_a_board_whose_only_digital_nets_are_the_converters_own_is_not_applicable() -> None:
    own_only = {"data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])]}
    vs, ctx = go(board(), intent=own_only)
    assert vs == []
    assert "foreign digital net" in str(ctx.not_applicable_reason)  # nothing to measure, and it says so


def test_a_converter_pin_tied_to_a_ground_net_does_not_make_the_ground_analog() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec(
                "U1",
                [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "GND"), PadSpec("3", (2, 0), "SCLK")],
                at=(10, 10),
            ),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK"), PadSpec("2", (1, 0), "GND")], at=(40, 10)),
        ],
        tracks=[trk(5, 12, 15, 12, w=0.2, net="CLK")],
    )
    b = finish(spec, courtyards={"U1": 3})
    roles = {"U1": "ic", "U2": "ic"}
    conv = entry(
        id="ADC1", part="U1", analog_pins=["U1.1", "U1.2"], digital_pins=["U1.3"]
    )  # U1.2: an input tied low
    vs, ctx = run(
        RULE,
        b,
        facts=facts_of(b[0], roles),
        intent={"data_converters": [conv], "net_classes": [entry(id="N1", nets=["CLK"], kind="clock")]},
    )
    assert [v.nets for v in vs] == [("CLK",)]
    assert not [u for u in ctx.unknowns if u.kind.startswith("MIXED")]  # no analog / ground conflict reported


def test_translation_and_an_uninvolved_part_change_nothing() -> None:
    base = go(board())[0]
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(110, 110)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK"), PadSpec("2", (1, 0), "SCLK")], at=(140, 10)),
        ],
        tracks=[trk(105, 112, 115, 112, net="CLK"), trk(105, 108, 115, 108, net="SCLK")],
    )
    moved = go(finish(spec, courtyards={"U1": 3}))[0]
    assert [(v.measured, v.limit, v.discriminator) for v in moved] == [
        (v.measured, v.limit, v.discriminator) for v in base
    ]
