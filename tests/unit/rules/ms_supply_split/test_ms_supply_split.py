from __future__ import annotations

from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_supply_split import MsSupplySplit
from copperlint.rules.registry import REGISTRY

RULE = MsSupplySplit()
KINDS = {"GND": "ground", "AVDD": "power", "DVDD": "power", "VIN": "power", "AV2": "power"}


def board(
    shared: bool = False,
    decap_a: bool = True,
    decap_d: bool = True,
    bead: bool = True,
    ldo: bool = False,
    load: bool = True,
):  # noqa: ANN201
    dv = "AVDD" if shared else "DVDD"
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "AVDD"), PadSpec("2", (1, 0), dv), PadSpec("3", (2, 0), "GND")]),
        PartSpec(
            "FB1", [PadSpec("1", (0, 0), "AVDD"), PadSpec("2", (1, 0), "VIN" if bead else "SIG")], at=(10, 0)
        ),
    ]
    if load:
        parts.append(PartSpec("J1", [PadSpec("1", (0, 0), dv)], at=(0, 12)))  # a second pad: a rail
    if decap_a:
        parts.append(PartSpec("C1", [PadSpec("1", (0, 0), "AVDD"), PadSpec("2", (1, 0), "GND")], at=(0, 5)))
    if decap_d and not shared:
        parts.append(PartSpec("C2", [PadSpec("1", (0, 0), "DVDD"), PadSpec("2", (1, 0), "GND")], at=(0, 8)))
    if ldo:
        parts.append(
            PartSpec(
                "U2",
                [PadSpec("1", (0, 0), "AVDD"), PadSpec("2", (1, 0), "VIN"), PadSpec("3", (2, 0), "GND")],
                at=(20, 0),
            )
        )
    return finish(BoardSpec(parts=parts), functions={"U2.1": "VOUT", "U2.2": "VIN"} if ldo else None)


def intent(**kw: object) -> dict[str, object]:
    return {
        "data_converters": [
            entry(id="ADC1", part="U1", analog_supply_pins=["U1.1"], digital_supply_pins=["U1.2"], **kw)
        ]
    }


def go(b, i=None, **kw):  # noqa: ANN001, ANN003, ANN201
    roles = {"U1": "ic", "U2": "ic", "C1": "passive", "C2": "passive", "FB1": "passive", "J1": "connector"}
    facts = facts_of(b[0], roles, KINDS)
    return run(RULE, b, facts=facts, intent=i if i is not None else intent(), **kw)


def kinds(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["check"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("MS-SUPPLY-SPLIT").tier == "SOFT"


def test_clean_split_supply_is_quiet() -> None:
    assert go(board())[0] == []


def test_shared_rail_is_judged_only_when_the_supply_is_declared_split() -> None:
    assert kinds(go(board(shared=True), intent(supply="split"))[0]) == ["shared_rail"]
    assert go(board(shared=True), intent(supply="single"))[0] == []
    assert go(board(shared=True))[0] == []


def test_supply_pin_alone_on_its_net_is_not_a_rail() -> None:
    assert go(board(decap_d=False, load=False))[0] == []


def test_each_rail_needs_a_decoupling_capacitor() -> None:
    vs, _ = go(board(decap_d=False))
    assert kinds(vs) == ["no_decap"] and vs[0].nets == ("DVDD",)
    assert kinds(go(board(decap_a=False, decap_d=False))[0]) == ["no_decap", "no_decap"]


def test_filter_is_judged_only_when_declared() -> None:
    assert go(board(bead=False))[0] == []
    assert kinds(go(board(bead=False), intent(analog_supply_filter="bead"))[0]) == ["unfiltered"]
    assert go(board(), intent(analog_supply_filter="bead"))[0] == []


def test_ldo_filter() -> None:
    assert go(board(bead=False, ldo=True), intent(analog_supply_filter="ldo"))[0] == []
    assert kinds(go(board(), intent(analog_supply_filter="ldo"))[0]) == ["unfiltered"]
    assert go(board(), intent(analog_supply_filter="either"))[0] == []


def test_not_applicable_without_supply_pins_and_proposed_ignored() -> None:
    b = board()
    assert go(b, {"data_converters": [entry(id="A", part="U1")]})[1].not_applicable_reason
    prop = intent()
    prop["data_converters"][0]["status"] = "proposed"  # type: ignore[index]
    assert go(b, prop)[1].not_applicable_reason


def test_capacitor_reference_with_underscores_counts() -> None:
    from copperlint.rules.builtin import _mixed as mx

    assert mx.is_capacitor("C_AVDD_1", "passive")
    assert mx.is_capacitor("CFILT2", None)
    assert not mx.is_capacitor("R_AVDD_1", "passive")
