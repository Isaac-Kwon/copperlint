"""Domain and kind of proposed clusters when no approved intent entry names them: evidence from the facts."""

from __future__ import annotations

from typing import Any

import pytest

from copperlint.core.model import Pad, PadKind, PadShape
from copperlint.intent.assembly import domain as dm
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan

from .boards import build, cap, clusters_by_seed, conn, entry, ic, part


def _draft(parts, intent=None):  # type: ignore[no-untyped-def]
    static, facts, doc = build(parts, intent)
    return propose_plan(static, facts, doc, DEFAULT, None, board_file="b.kicad_pcb")


def _kd(d: Any, ref: str) -> tuple[str, str | None]:
    c = clusters_by_seed(d.doc)[ref]
    return c["kind"], c["domain"]


def _pad(number: str, net: str | None, pintype: str | None, fn: str | None) -> Pad:
    return Pad(number, PadKind.SMD, PadShape.RECT, (0, 0), 0, (500_000, 500_000), ("F.Cu",), net, fn, pintype)


@pytest.mark.parametrize(
    ("nets", "want"),
    [
        (["AVDD12", "GNDA"], "analog"),
        (["/sub/AVSS15"], "analog"),
        (["DVDD5", "GNDD"], "digital"),
        (["VIO_HOST"], "digital"),
        (["AVDD", "DVDD"], "mixed"),
        (["+5V", "GND", "+3V3"], None),
        ([], None),
    ],
)
def test_rail_names(nets: list[str], want: str | None) -> None:
    assert dm.rail_domain(nets) == want


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("/Power/", "power"),
        ("/CH1/Channel Analog/", "analog"),
        ("/CH1/Logic/", "digital"),
        ("/CH1/DAC/", "mixed"),
        ("/Analog/MCU/", "digital"),  # the deepest sheet that says something wins
        ("/Radio/", None),  # the plan schema has no RF domain
        ("/Sheet1/", None),
        ("", None),
    ],
)
def test_sheet_names(name: str, want: str | None) -> None:
    fp = part("U1", "Package_SO:SOIC-8", [("1", "X", None, None)], fields={"Sheetname": name} if name else {})
    assert dm.sheet_domain(fp) == want


def test_supply_pin_names() -> None:
    assert dm.is_supply_pin(_pad("8", "+5V", "unspecified", "V_{CC}_8"))
    assert dm.is_supply_pin(_pad("4", "-15V", "passive", "V-_4"))
    assert dm.is_supply_pin(_pad("1", "+5V", "power_in", "X"))
    assert not dm.is_supply_pin(_pad("5", "+5V", "unspecified", "EN_5"))
    assert not dm.is_supply_pin(_pad("10", "+5V", "passive", "COM_10"))


def test_op_amp_on_analog_rails_is_an_analog_front_end() -> None:
    d = _draft([ic("U1", ["AVDD", "AVSS"], ["IN"]), cap("C1", "AVDD", "GNDA")])
    assert _kd(d, "U1") == ("analog_fe", "analog")


def test_logic_on_digital_rails_is_digital() -> None:
    d = _draft([ic("U1", ["DVDD"], ["D0"])])
    assert _kd(d, "U1") == ("digital", "digital")


def test_part_with_analog_and_digital_supply_pins_is_a_converter() -> None:
    d = _draft([ic("U1", ["AVDD", "DVDD"], ["SCLK"])])
    assert _kd(d, "U1") == ("converter", "mixed")


def test_a_rail_on_a_non_supply_pin_says_nothing() -> None:
    drv = part(
        "U1",
        "Package_SO:SOIC-18",
        [("9", "DGND", "power_in", "GND"), ("10", "AVDD", "passive", "COM"), ("1", "IN1", "input", "I1")],
        value="U1",
    )
    d = _draft([drv, ic("U2", ["AVDD"], sheet="B")])
    assert _kd(d, "U1") == ("digital", "digital")


def test_regulator_feeding_a_rail_is_power() -> None:
    ldo = part(
        "U1",
        "Package_TO_SOT_SMD:SOT-23-5",
        [
            ("1", "+12V", "power_in", "VIN"),
            ("2", "GND", "power_in", "GND"),
            ("3", "AVDD", "power_out", "VOUT"),
        ],
        value="U1",
    )
    d = _draft([ldo, ic("U2", ["AVDD"], ["IN"], sheet="B"), cap("C1", "AVDD", sheet="B")])
    assert _kd(d, "U1") == ("power", "power")
    assert _kd(d, "U2") == ("analog_fe", "analog")


def test_internal_regulator_pin_does_not_make_a_power_part() -> None:
    adc = part(
        "U1",
        "Package_QFP:LQFP-32",
        [
            ("1", "DVDD", "power_in", "DVDD"),
            ("2", "GND", "power_in", "GND"),
            ("3", "VREG", "power_out", "REGCAP"),
            ("4", "SDO", "output", "SDO"),
        ],
        value="U1",
    )
    d = _draft([adc, cap("C1", "VREG")])
    assert _kd(d, "U1") == ("digital", "digital")


def test_sheet_name_decides_when_rails_say_nothing() -> None:
    def on(sheet_name: str, ref: str, sheet: str) -> Any:
        return part(
            ref,
            "Package_SO:SOIC-8",
            [("1", "+5V", "power_in", "VCC"), ("2", "GND", "power_in", "GND"), ("3", "S" + ref, None, None)],
            sheet=sheet,
            value=ref,
            fields={"Sheetname": sheet_name},
        )

    d = _draft([on("/Power/", "U1", "P"), on("/Front end/", "U2", "F"), on("/Sheet9/", "U3", "S")])
    assert _kd(d, "U1") == ("power", "power")
    assert _kd(d, "U2") == ("analog_fe", "analog")
    assert _kd(d, "U3") == ("digital", None)  # weak evidence: no domain


def test_power_sheet_beats_the_rail_names_its_regulators_make() -> None:
    ldo = part(
        "U1",
        "Package_TO_SOT_SMD:SOT-23-5",
        [
            ("1", "+15V", "unspecified", "VIN"),
            ("2", "GND", "power_in", "GND"),
            ("3", "AVDD", "unspecified", "VOUT"),
        ],
        value="U1",
        fields={"Sheetname": "/Power/"},
    )
    assert _kd(_draft([ldo]), "U1") == ("power", "power")


def test_approved_entries_still_come_first() -> None:
    parts = [ic("U1", ["DVDD"]), ic("U2", ["AVDD"], sheet="B"), conn("J1", ["X", "GND"], sheet="C")]
    intent = {
        "partitions": [entry("p", kind="analog", components=["U1"])],
        "data_converters": [entry("adc", part="U2")],
    }
    d = _draft(parts, intent)
    assert _kd(d, "U1") == ("digital", "analog")
    assert _kd(d, "U2") == ("converter", "mixed")


def test_sheet_block_mixes_its_children() -> None:
    parts = [ic("U1", ["AVDD"], sheet="A"), ic("U2", ["DVDD"], sheet="A"), ic("U3", ["AVDD"], sheet="B")]
    d = _draft(parts)
    by = clusters_by_seed(d.doc)
    block = next(c for c in d.doc["clusters"] if c["id"] == by["U1"]["parent"])
    assert block["kind"] == "block" and block["domain"] == "mixed"
    assert by["U3"]["domain"] == "analog"


def test_domains_are_in_the_schema() -> None:
    parts = [ic("U1", ["AVDD", "DVDD"]), ic("U2", ["+5V"]), conn("J1", ["+5V", "GND"])]
    d = _draft(parts)
    assert {c["domain"] for c in d.doc["clusters"]} <= dm.DOMAINS | {None}
