from __future__ import annotations

import pytest
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_clk_adc import MsClkAdc
from copperlint.rules.registry import REGISTRY

RULE = MsClkAdc()


def board(
    length: float = 20.0,
    ain_gap: float | None = None,
    dig_gap: float | None = None,
    with_via: bool = False,
    series: bool = False,
):  # noqa: ANN201
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "CLKO")], at=(0, 0)),
        PartSpec("U2", [PadSpec("1", (0, 0), "CLKI"), PadSpec("2", (0, 3), "AIN")], at=(length, 0)),
        PartSpec("R1", [PadSpec("1", (0, 0), "CLKO"), PadSpec("2", (1, 0), "CLKI")], at=(2, 0)),
    ]
    if not series:
        parts = [
            PartSpec("U1", [PadSpec("1", (0, 0), "CLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK"), PadSpec("2", (0, 3), "AIN")], at=(length, 0)),
        ]
    n1, n2 = ("CLKO", "CLKI") if series else ("CLK", "CLK")
    tracks = []
    if series:
        tracks += [trk(0, 0, 2, 0, w=0.2, net="CLKO"), trk(3, 0, length, 0, w=0.2, net="CLKI")]
    elif with_via:
        tracks += [
            trk(0, 0, 5, 0, w=0.2, net="CLK"),
            trk(5, 0, length - 2, 0, w=0.2, layer="B.Cu", net="CLK"),
            trk(length - 2, 0, length, 0, w=0.2, net="CLK"),
        ]
    else:
        tracks += [trk(0, 0, length, 0, w=0.2, net="CLK")]
    del n1, n2
    if ain_gap is not None:
        tracks.append(trk(5, ain_gap, length, ain_gap, w=0.2, net="AIN"))
    if dig_gap is not None:
        tracks.append(trk(5, -dig_gap, length, -dig_gap, w=0.2, net="DIG"))
    vias = [via(5, 0, net="CLK"), via(length - 2, 0, net="CLK")] if with_via else []
    return finish(BoardSpec(parts=parts, tracks=tracks, vias=vias))


def intent(series: bool = False, **more: object) -> dict[str, object]:
    return {
        "data_converters": [entry(id="ADC1", part="U2", analog_pins=["U2.2"], clock_pins=["U2.1"])],
        "clocks": [entry(id="CLK1", source="U1.1", loads=["U2.1"])],
        **more,
    }


def go(b, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(
        RULE,
        b,
        facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}),
        intent=kw.pop("intent", intent()),
        **kw,
    )


def by_check(vs):  # noqa: ANN001, ANN201
    return {v.extra["check"]: v for v in vs}


def test_registered() -> None:
    assert REGISTRY.get("MS-CLK-ADC").tier == "SOFT"


def test_clean_board_is_quiet() -> None:
    vs, ctx = go(board(10.0))
    assert vs == [] and ctx.not_applicable_reason is None


@pytest.mark.parametrize(("length", "fires"), [(24.9, False), (25.1, True)])
def test_length_limit(length: float, fires: bool) -> None:
    vs, _ = go(board(length))
    assert ("length" in by_check(vs)) is fires


def test_length_limit_exact_axis_aligned() -> None:
    vs, _ = go(board(20.0), params={"max_length_mm": 19.999999})
    (v,) = vs
    assert (v.extra["check"], v.measured, v.limit) == ("length", nm(20), nm(19.999999))
    assert go(board(20.0), params={"max_length_mm": 20.0})[0] == []


def test_per_clock_limit_comes_from_the_entry() -> None:
    i = intent(clocks=[entry(id="CLK1", source="U1.1", loads=["U2.1"], max_length_mm=10)])
    (v,) = go(board(20.0), intent=i)[0]
    assert source(v)["layer"] == "instance" and v.limit == nm(10)


def test_via_counts() -> None:
    vs, _ = go(board(10.0, with_via=True))
    v = by_check(vs)["vias"]
    assert (v.measured, v.limit) == (2, 0)
    assert go(board(10.0, with_via=True), params={"max_vias": 2})[0] == []


def test_series_resistor_link_is_followed() -> None:
    i = intent()
    b = board(10.0, series=True)
    vs, ctx = go(b, intent=i)
    assert vs == [] and not ctx.unknowns
    assert go(b, params={"max_length_mm": 9.0})[0] == []
    vs2, _ = go(b, params={"max_length_mm": 8.999999})
    assert by_check(vs2)["length"].measured == nm(9)


def test_analog_net_alongside_is_reported_once_per_net() -> None:
    i = intent(net_classes=[entry(id="A", nets=["AIN"], kind="analog")])
    vs, _ = go(board(20.0, ain_gap=0.5), intent=i)
    v = by_check(vs)["analog_near"]
    assert v.extra["other"] == "AIN" and nm(15.4) < v.measured < nm(15.6)  # round pin ends add 0.49 mm
    assert "analog_near" not in by_check(go(board(20.0, ain_gap=0.95), intent=i)[0])
    assert "analog_near" not in by_check(go(board(20.0, ain_gap=1.2), intent=i)[0])


def test_digital_net_alongside() -> None:
    i = intent(net_classes=[entry(id="D", nets=["DIG"], kind="high_speed")])
    vs, _ = go(board(20.0, dig_gap=0.5), intent=i)
    assert by_check(vs)["digital_near"].extra["other"] == "DIG"
    assert go(board(20.0, dig_gap=1.2), intent=i)[0] == []


def test_two_sources_on_one_load_net() -> None:
    i = intent(
        clocks=[
            entry(id="CLK1", source="U1.1", loads=["U2.1"]),
            entry(id="CLK2", source="U2.2", loads=["U2.1"], kind="sample"),
        ]
    )
    vs, _ = go(board(10.0), intent=i)
    assert any(v.extra["check"] == "multiple_sources" for v in vs)


def test_not_applicable_and_proposed() -> None:
    b = board()
    assert go(b, intent={})[1].not_applicable_reason
    prop = intent(clocks=[{**intent()["clocks"][0], "status": "proposed"}])  # type: ignore[index]
    assert go(b, intent=prop)[1].not_applicable_reason


def test_unrouted_link_is_an_unknown_not_a_finding() -> None:
    b = finish(
        BoardSpec(
            parts=[
                PartSpec("U1", [PadSpec("1", (0, 0), "CLK")], at=(0, 0)),
                PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(50, 0)),
            ],
            tracks=[],
        )
    )
    vs, ctx = go(b)
    assert vs == [] and any("unrouted" in u.kind for u in ctx.unknowns)


def test_translation_invariance() -> None:
    from perturb import translate

    b = board(30.0, ain_gap=0.5)
    i = intent(net_classes=[entry(id="A", nets=["AIN"], kind="analog")])
    base = [(v.measured, v.discriminator) for v in go(b, intent=i)[0]]
    assert base
    assert [(v.measured, v.discriminator) for v in go(translate(b), intent=i)[0]] == base
