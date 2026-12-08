from __future__ import annotations

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from facts_builder import Info, board, by_id, cap, fp, mcu, pad, res
from jsonschema import Draft202012Validator

from copperlint.core.model import PadKind
from copperlint.intent.facts import (
    DECAP_REACH_MM,
    classify_net,
    classify_role,
    extract_facts,
    parse_capacitance,
    parse_voltage,
    summarize,
)

ROOT = Path(__file__).resolve().parents[3]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
SCHEMA = json.loads((ROOT / "schemas" / "facts.schema.json").read_text(encoding="utf-8"))


def facts_of(
    *fps: Any, intent: dict[str, Any] | None = None, comps: dict[str, Info] | None = None
) -> dict[str, Any]:
    return extract_facts(board(*fps), None, intent, comps or {})


def schema_errors(facts: dict[str, Any]) -> list[str]:
    doc = json.loads(json.dumps(facts))
    return [e.message for e in Draft202012Validator(SCHEMA).iter_errors(doc)]


# --------------------------------------------------------------------------- values


@pytest.mark.parametrize(
    ("text", "farads"),
    [
        ("100n", "1E-7"),
        ("100nF", "1E-7"),
        ("0.1uF", "1E-7"),
        ("0,1u", "1E-7"),
        ("4u7", "4.7E-6"),
        ("4U7", "4.7E-6"),
        ("1µF", "1E-6"),
        ("1μF", "1E-6"),
        ("10u", "1E-5"),
        ("22pF", "2.2E-11"),
        ("2n2", "2.2E-9"),
        ("1000n", "1E-6"),
        ("100nF/50V", "1E-7"),
        ("10uF 6.3V", "1E-5"),
        ("u1", "1E-7"),
        ("n47", "4.7E-10"),
        ("u1F", "1E-7"),
    ],
)
def test_capacitance_parse(text: str, farads: str) -> None:
    assert parse_capacitance(text) == Decimal(farads)


@pytest.mark.parametrize(
    "text", ["", "   ", "C", "CP1", "10k", "100", "DNP", "n.c.", "0.1.2u", "1.5u7", "abc"]
)
def test_capacitance_unparsed(text: str) -> None:
    assert parse_capacitance(text) is None


# --------------------------------------------------------------------------- nets


def _p(pintype: str | None = None) -> Any:
    return pad("1", "N", pintype)


NET_CASES: list[tuple[str, str, float | None]] = [
    ("GND", "ground", None),
    ("AGND", "ground", None),
    ("/GND1", "ground", None),
    ("/sheet/DGND", "ground", None),
    ("GNDA", "ground", None),
    ("PGND", "ground", None),
    ("VSS", "ground", None),
    ("VSSA", "ground", None),
    ("0V", "ground", None),
    ("EARTH", "ground", None),
    ("CHASSIS", "ground", None),
    ("PE", "ground", None),
    ("SIGNAL_GND", "ground", None),
    ("+3V3", "power", 3.3),
    ("+5V", "power", 5.0),
    ("5V", "power", 5.0),
    ("-12V", "power", -12.0),
    ("+12V", "power", 12.0),
    ("VCC", "power", None),
    ("VCC_IO", "power", None),
    ("VDD", "power", None),
    ("VBUS", "power", None),
    ("VBAT", "power", None),
    ("/pwr/+1V8", "power", 1.8),
    ("3V3_ANALOG", "power", 3.3),
    ("SDA", "signal", None),
    ("SPI_SCK", "signal", None),
    ("USB_D+", "signal", None),
    ("Net-(R1-Pad2)", "signal", None),
    ("unconnected-(U1-Pad3)", "no_connect", None),
]


@pytest.mark.parametrize(("name", "kind", "volt"), NET_CASES)
def test_net_kind_table(name: str, kind: str, volt: float | None) -> None:
    f = fp("U1", "Package_SO:SOIC-8", [pad("1", name)])
    other = (
        fp("R1", "Resistor_SMD:R_0402", [pad("1", name), pad("2", "OTHER")]) if kind != "no_connect" else None
    )
    fps = [f] + ([other] if other else [])
    facts = facts_of(*fps)
    row = by_id(facts["nets"], "name", name)
    assert row["kind"] == kind
    assert row.get("voltage_v") == volt


def test_power_out_and_power_in_rules() -> None:
    regulator = fp(
        "U2", "Package_TO_SOT_SMD:SOT-223", [pad("1", "RAIL", "power_out", "OUT"), pad("2", "GND")]
    )
    load_a = fp("U3", "Package_SO:SOIC-8", [pad("1", "RAIL", "power_in"), pad("2", "OTHER_RAIL", "power_in")])
    load_b = fp("U4", "Package_SO:SOIC-8", [pad("1", "OTHER_RAIL", "power_in"), pad("2", "SIG", "output")])
    facts = facts_of(regulator, load_a, load_b)
    rail = by_id(facts["nets"], "name", "RAIL")
    assert rail["kind"] == "power"
    assert rail["evidence"] == "power_out pin U2.1"
    assert by_id(facts["nets"], "name", "OTHER_RAIL")["kind"] == "power"
    assert by_id(facts["nets"], "name", "SIG")["kind"] == "signal"
    # a pin_in net that also has a bidirectional pad is not a power net
    mixed = fp("U5", "Package_SO:SOIC-8", [pad("1", "M", "power_in"), pad("2", "M", "bidirectional")])
    assert classify_net("M", [(mixed, mixed.pads[0]), (mixed, mixed.pads[1])])[0] == "signal"


def test_all_no_connect_pintype() -> None:
    f = fp("U1", "Package_SO:SOIC-8", [pad("1", "X", "no_connect"), pad("2", "X", "no_connect")])
    assert facts_of(f)["nets"][0]["kind"] == "no_connect"


def test_voltage_ambiguity_omitted() -> None:
    assert parse_voltage("+3V3_5V") is None
    assert parse_voltage("SDA") is None
    assert parse_voltage("VCC_3V3") == 3.3
    assert parse_voltage("12V_IN") == 12.0


def test_plane_flag_from_zone_or_pin_count() -> None:
    pads = [pad(str(i), "GND") for i in range(8)]
    small = [pad(str(i), "+3V3") for i in range(3)]
    f = fp("U1", "Package_SO:SOIC-8", pads + small)
    facts = facts_of(f)
    assert by_id(facts["nets"], "name", "GND")["plane_net"] is True
    assert by_id(facts["nets"], "name", "GND")["evidence"] == "name; pins>=8"
    assert by_id(facts["nets"], "name", "+3V3")["plane_net"] is False

    class Z:
        net = "+3V3"

    class R:
        zones = (Z(),)

    zoned = extract_facts(board(f), R(), None, {})  # type: ignore[arg-type]
    row = by_id(zoned["nets"], "name", "+3V3")
    assert row["plane_net"] is True and row["has_zone"] is True and row["evidence"] == "name; zone"


def test_intent_override_approved_only() -> None:
    f = fp("U1", "Package_SO:SOIC-8", [pad("1", "ODD_RAIL"), pad("2", "SDA")])
    f2 = fp("R1", "Resistor_SMD:R_0402", [pad("1", "ODD_RAIL"), pad("2", "SDA")])
    proposed = {"net_classes": [{"id": "a", "status": "proposed", "kind": "power", "nets": ["ODD_RAIL"]}]}
    approved = {
        "net_classes": [
            {"id": "b", "status": "approved", "kind": "power", "nets": ["ODD_RAIL"]},
            {"id": "c", "status": "approved", "kind": "high_speed", "nets": ["SDA"]},
        ]
    }
    assert by_id(facts_of(f, f2, intent=proposed)["nets"], "name", "ODD_RAIL")["kind"] == "signal"
    nets = facts_of(f, f2, intent=approved)["nets"]
    assert by_id(nets, "name", "ODD_RAIL")["kind"] == "power"
    assert by_id(nets, "name", "ODD_RAIL")["evidence"].startswith("intent b")
    assert by_id(nets, "name", "SDA")["kind"] == "signal"


def test_ground_named_net_stays_ground_in_an_approved_power_class() -> None:
    f = fp("U1", "Package_SO:SOIC-8", [pad("1", "GNDREF"), pad("2", "ODD_RAIL")])
    f2 = fp("C1", "Capacitor_SMD:C_0603", [pad("1", "GNDREF"), pad("2", "ODD_RAIL")])
    intent = {
        "net_classes": [
            {"id": "p", "status": "approved", "kind": "power", "nets": ["GNDREF", "ODD_RAIL"]},
        ]
    }
    nets = facts_of(f, f2, intent=intent)["nets"]
    assert by_id(nets, "name", "GNDREF")["kind"] == "ground"
    assert by_id(nets, "name", "ODD_RAIL")["kind"] == "power"


# --------------------------------------------------------------------------- roles


def _npth() -> Any:
    return pad("", None, kind=PadKind.NPTH)


ROLE_CASES: list[tuple[str, Any, str]] = [
    ("board_only", fp("X9", "Misc:Logo", [pad("1", "A")], attributes=("board_only",)), "mechanical"),
    ("mounting", fp("H1", "MountingHole:MountingHole_3.2mm_M3", [pad("1", "GND")]), "mechanical"),
    ("fiducial", fp("FID1", "Fiducial:Fiducial_1mm", []), "mechanical"),
    ("npth_only", fp("M1", "Misc:Post", [_npth(), _npth()]), "mechanical"),
    ("testpoint_lib", fp("X2", "TestPoint:TestPoint_Pad_D1.0mm", [pad("1", "A")]), "test_point"),
    ("testpoint_prefix", fp("TP3", "Misc:Pad", [pad("1", "A")]), "test_point"),
    (
        "crystal_lib",
        fp("Y1", "Crystal:Crystal_SMD_3225-4Pin", [pad(str(i), "N") for i in range(4)]),
        "crystal",
    ),
    ("crystal_name", fp("Z1", "Misc:XTAL_5x3", [pad("1", "A"), pad("2", "B")]), "crystal"),
    (
        "active_osc",
        fp(
            "Y2",
            "Oscillator:Osc_3225",
            [pad("1", "A"), pad("2", "G"), pad("3", "O"), pad("4", "V", "power_in")],
        ),
        "ic",
    ),
    (
        "connector_lib",
        fp("J1", "Connector_PinHeader_2.54mm:PinHeader_1x04", [pad("1", "A")] * 4),
        "connector",
    ),
    ("connector_prefix", fp("P1", "Misc:Thing", [pad("1", "A")]), "connector"),
    ("connector_name", fp("X1", "Misc:USB_C_Receptacle", [pad("1", "A")] * 6), "connector"),
    ("resistor", fp("R1", "Resistor_SMD:R_0402", [pad("1", "A"), pad("2", "B")]), "passive"),
    ("cap_prefix", fp("C1", "Misc:Cap", [pad("1", "A"), pad("2", "B")]), "passive"),
    (
        "res_array",
        fp("RN1", "Resistor_SMD:R_Array_Convex_4x0603", [pad(str(i), "A") for i in range(8)]),
        "passive",
    ),
    ("cap_array_cn", fp("CN1", "Capacitor_SMD:C_Array_4", [pad(str(i), "A") for i in range(8)]), "passive"),
    ("inductor_lib", fp("Z5", "Inductor_SMD:L_0603", [pad("1", "A"), pad("2", "B")]), "inductor"),
    ("ferrite", fp("FB1", "Misc:FB", [pad("1", "A"), pad("2", "B")]), "inductor"),
    ("diode_lib", fp("Z6", "Diode_SMD:D_SOD-123", [pad("1", "A"), pad("2", "B")]), "diode"),
    ("led_prefix", fp("LED1", "Misc:L", [pad("1", "A"), pad("2", "B")]), "diode"),
    (
        "transistor",
        fp("Q1", "Package_TO_SOT_SMD:SOT-23", [pad("1", "A"), pad("2", "B"), pad("3", "C")]),
        "transistor",
    ),
    ("q_sot_name", fp("Q3", "gsg-modules:SOT23-3", [pad("1", "A")]), "transistor"),
    ("testpoint_name", fp("P7", "hackrf:GSG-TESTPOINT-50MIL", [pad("1", "A")]), "test_point"),
    ("q_other_lib", fp("Q2", "Misc:Weird", [pad("1", "A")]), "unknown"),
    ("ic_prefix", fp("U1", "Package_SO:SOIC-8", [pad("1", "A")]), "ic"),
    (
        "ic_by_power_in",
        fp("M1", "Misc:Module", [pad("1", "A", "power_in"), pad("2", "B"), pad("3", "C")]),
        "ic",
    ),
    ("known_prefix", fp("SW1", "Button:SW", [pad("1", "A"), pad("2", "B")]), "other"),
    ("unknown_prefix", fp("ZZ1", "Misc:What", [pad("1", "A")]), "unknown"),
]


@pytest.mark.parametrize(("label", "footprint", "role"), ROLE_CASES, ids=[c[0] for c in ROLE_CASES])
def test_role_table(label: str, footprint: Any, role: str) -> None:
    del label
    got = classify_role(footprint)
    assert (got or "unknown") == role


def test_unknown_role_goes_to_unknowns() -> None:
    facts = facts_of(fp("ZZ1", "Misc:What", [pad("1", "A")]))
    assert by_id(facts["components"], "ref", "ZZ1")["role"] == "unknown"
    assert any(u["kind"] == "other" and u["detail"] == "role not classified" for u in facts["unknowns"])


# --------------------------------------------------------------------------- regression tables

NET_REGRESSION: list[tuple[str, str]] = [
    # ground names with "+" joins; an isolated converter's power_out pin must not override them
    ("/GND_1+2", "ground"),
    ("/GND_3+4", "ground"),
    # voltage suffix on a signal stem is a signal
    ("/LiDAR Sensor/SCL_1V8", "signal"),
    ("/LiDAR Sensor/SDA_3V3", "signal"),
    ("/LED_DATA_5V", "signal"),
    ("/LiDAR Sensor/LIDAR_CLK_1V8", "signal"),
    ("/LiDAR Sensor/LIDAR_INTR_1V8", "signal"),
    ("/LiDAR Sensor/LIDAR_SHDN_1V8", "signal"),
    ("/IO_Banks/VIO_EN", "signal"),
    ("/mcu/usb/power/EN1V8", "signal"),
    ("/VBUS_DETECT", "signal"),
    ("/mcu/usb/power/VBUSCTRL", "signal"),
    ("VBUS_DET", "signal"),
    ("VIN_CHRG_DET", "signal"),
    ("VINT", "signal"),
    ("/12V_ON", "signal"),
    # supplies the old patterns missed
    ("/AVDD1", "power"),
    ("/AVDD2", "power"),
    ("/DVDD", "power"),
    ("/xVBUS", "power"),
    ("EXT_VBUS", "power"),
    ("/VCO_A/LOCAL_2V5_REF", "power"),
    ("/LAN_VDDCR", "power"),
    # unchanged
    ("VBUS", "power"),
    ("VIN", "power"),
    ("/VBUS_1+2", "power"),
    ("+5V_USBOTG", "power"),
    ("I2C_3V3", "power"),
    ("LED_5V", "power"),
]


@pytest.mark.parametrize(("name", "kind"), NET_REGRESSION)
def test_net_kind_regression(name: str, kind: str) -> None:
    assert classify_net(name, [])[0] == kind


def test_ground_name_beats_power_out_pin() -> None:
    f = fp("U1", "Package_SO:SOIC-8", [pad("1", "/GND_1+2", "power_out")])
    assert classify_net("/GND_1+2", [(f, f.pads[0])])[0] == "ground"


def test_reference_rail_is_power_with_voltage() -> None:
    f = facts_of(
        fp("U1", "Package_SO:SOIC-8", [pad("1", "/A/LOCAL_2V5_REF")]),
        res("R1", "1k", "/A/LOCAL_2V5_REF", "X"),
    )
    row = by_id(f["nets"], "name", "/A/LOCAL_2V5_REF")
    assert (row["kind"], row.get("voltage_v")) == ("power", 2.5)


def _auto_net(*extra: Any, with_cap: bool, other_out: str | None = None) -> tuple[str, str]:
    n = "Net-(U1-SW)"
    pads = [pad("1", n, "power_out")]
    if other_out:
        pads.append(pad("2", n, other_out))
    u1 = fp("U1", "Package_SO:SOIC-8", pads)
    parts = [u1, res("R1", "10k", n, "FB"), *extra]
    if with_cap:
        parts.append(cap("C1", "10u", n, "GND"))
    f = board(*parts)
    facts = extract_facts(f, None, None, {})
    row = by_id(facts["nets"], "name", n)
    return row["kind"], row["evidence"]


def test_auto_named_net_needs_cap_to_ground_for_power_out() -> None:
    assert _auto_net(with_cap=False)[0] == "signal"  # switch node / feedback divider
    kind, evidence = _auto_net(with_cap=True)
    assert kind == "power" and "cap to ground" in evidence
    assert _auto_net(with_cap=True, other_out="bidirectional")[0] == "signal"


def test_named_net_with_power_out_pin_stays_power() -> None:
    f = fp("U1", "Package_SO:SOIC-8", [pad("1", "RAIL", "power_out")])
    assert classify_net("RAIL", [(f, f.pads[0])])[0] == "power"


ROLE_REGRESSION: list[tuple[str, str, int, str]] = [
    ("POT1", "Potentiometer_THT:Pot_RightAngle_LongPin_16mm", 3, "passive"),
    ("RV203", "Potentiometer_THT:Potentiometer_Bourns_3296W_Vertical", 3, "passive"),
    ("AE1", "RF_Antenna:KH-5220-A56", 2, "other"),
    ("F1", "Fuse:Fuse_0603_1608Metric", 2, "passive"),
    ("F2", "Fuse:Fuse_1206_3216Metric", 2, "passive"),
    ("XF1", "Fuse:Keystone-Fuse-3557-2", 2, "passive"),
    ("T1", "RF:GSG-B0310J50100AHF", 4, "inductor"),
    ("T3", "RF:GSG-2500BL14M100", 6, "inductor"),
    ("T5", "Package_TO_SOT_SMD:SOT-23", 3, "transistor"),
    ("R4", "Resistor_SMD:R-Shunt_2512_6332Metric_Pad1.4", 4, "passive"),
    ("R50", "Resistor_SMD:WSK1206R0100FEA18", 4, "passive"),
    ("CN1", "Connector_PinHeader_2.54mm:PinHeader_1x04", 4, "connector"),
    ("CN2", "Capacitor_SMD:C_Array_0508", 4, "passive"),
    ("RN1", "Resistor_SMD:R_Array_Convex_4x0603", 8, "passive"),
]


@pytest.mark.parametrize(
    ("ref", "lib_id", "npads", "role"),
    ROLE_REGRESSION,
    ids=[c[0] + "_" + c[1].split(":")[1] for c in ROLE_REGRESSION],
)
def test_role_regression(ref: str, lib_id: str, npads: int, role: str) -> None:
    f = fp(ref, lib_id, [pad(str(i + 1), f"N{i}") for i in range(npads)])
    assert classify_role(f) == role


# --------------------------------------------------------------------------- decap


def _decap_board(*caps: Any) -> dict[str, Any]:
    ic = mcu()
    return facts_of(ic, *caps, comps={})


def _cand(facts: dict[str, Any], ref: str) -> dict[str, Any] | None:
    return next((d for d in facts["decap_candidates"] if d["component"]["ref"] == ref), None)


def test_decap_classes() -> None:
    caps = [
        cap("C1", "100n", "+3V3", "GND"),
        cap("C2", "10u", "+3V3", "GND", "Capacitor_SMD:C_0805_2012Metric"),
        cap("C3", "1uF", "+3V3", "GND"),
        cap("C4", "1u1", "+3V3", "GND"),
        cap("C5", "?", "+3V3", "GND"),
        cap("C6", "100n", "+3V3", "+5V"),
        cap("C7", "100n", "+3V3", "SIG"),
        cap("C8", "100n", "RAIL_NOIC", "GND"),
        cap("C9", "100n", "+3V3", "GND", "Capacitor_SMD:CP_Elec_4x5.4"),
        cap("C10", "100n", "+3V3", "GND", "Capacitor_SMD:C_1206_3216Metric"),
    ]
    other = [fp("U9", "Package_SO:SOIC-8", [pad("1", "+5V", "power_in"), pad("2", "SIG", "output")])]
    facts = facts_of(mcu(), *caps, *other)
    assert _cand(facts, "C1")["class"] == "decap"  # type: ignore[index]
    assert _cand(facts, "C1")["nets"] == ["+3V3", "GND"]  # type: ignore[index]
    assert _cand(facts, "C1")["evidence"] == "100n between +3V3 and GND; unknown"  # type: ignore[index]
    assert _cand(facts, "C1")["pins"][0]["ref"] == "U1"  # type: ignore[index]
    assert _cand(facts, "C2")["class"] == "bulk"  # type: ignore[index]
    assert _cand(facts, "C3")["class"] == "decap"  # type: ignore[index]  # 1 uF itself is a decap
    assert _cand(facts, "C4")["class"] == "bulk"  # type: ignore[index]
    c5 = _cand(facts, "C5")
    assert c5 is not None and c5["class"] == "other" and "value_f" not in c5
    assert any(u["detail"] == "value unparsed" and u["component"]["ref"] == "C5" for u in facts["unknowns"])
    assert _cand(facts, "C6") is None  # power to power
    assert _cand(facts, "C7") is None  # signal to power
    assert _cand(facts, "C8") is None  # signal net
    assert _cand(facts, "C9")["class"] == "bulk"  # type: ignore[index]  # polarised
    assert _cand(facts, "C10")["class"] == "decap"  # type: ignore[index]  # package class comes from the table


def test_decap_bulk_by_package_and_no_ic() -> None:
    c = cap("C1", "100n", "+3V3", "GND", "Capacitor_SMD:C_1206_3216Metric")
    facts = extract_facts(board(mcu(), c), None, None, {c.key: Info("chip_1206plus")})
    assert _cand(facts, "C1")["class"] == "bulk"  # type: ignore[index]
    # LDO output cap: supply net without an IC power_in pin
    reg = fp("U2", "Package_TO_SOT_SMD:SOT-223", [pad("1", "+1V8", "power_out"), pad("2", "GND", "power_in")])
    c2 = cap("C2", "10u", "+1V8", "GND")
    facts = facts_of(reg, c2)
    assert _cand(facts, "C2")["class"] == "other"  # type: ignore[index]
    assert _cand(facts, "C2")["pins"] == []  # type: ignore[index]


def test_no_pintypes_fallback_and_unknown() -> None:
    ic = mcu(typed=False)
    c = cap("C1", "100n", "+3V3", "GND")
    facts = facts_of(ic, c)
    cand = _cand(facts, "C1")
    assert cand is not None and cand["class"] == "decap"
    assert [p["pad"] for p in cand["pins"]] == ["1"]
    notes = [u for u in facts["unknowns"] if u["kind"] == "pin_type"]
    assert len(notes) == 1 and notes[0]["component"]["ref"] == "U1"
    # more caps on the same IC do not repeat the unknown
    facts = facts_of(ic, c, cap("C2", "100n", "+3V3", "GND"))
    assert len([u for u in facts["unknowns"] if u["kind"] == "pin_type"]) == 1


# --------------------------------------------------------------------------- crystals


def _xtal_board(series_r: bool, nets: tuple[str, str] = ("XIN", "XOUT")) -> dict[str, Any]:
    ic = fp(
        "U1",
        "Package_QFP:LQFP-32",
        [
            pad("1", "+3V3", "power_in", "VDD"),
            pad("2", "GND", "power_in", "VSS"),
            pad("5", "XIN", "input", "OSC_IN"),
            pad("6", "XOUT_IC" if series_r else "XOUT", "output", "OSC_OUT"),
        ],
    )
    y = fp(
        "Y1",
        "Crystal:Crystal_SMD_3225-4Pin",
        [pad("1", nets[0]), pad("2", "GND"), pad("3", nets[1]), pad("4", "GND")],
    )
    parts = [ic, y, cap("C1", "12p", "XIN", "GND"), cap("C2", "12p", "XOUT", "GND")]
    if series_r:
        parts.append(res("R1", "0", "XOUT", "XOUT_IC"))
    return facts_of(*parts)


def test_crystal_direct_and_series_resistor() -> None:
    direct = _xtal_board(False)["crystals"][0]
    assert [p["pad"] for p in direct["clock_pins"]] == ["5", "6"]
    assert [c["ref"] for c in direct["load_caps"]] == ["C1", "C2"]
    hop = _xtal_board(True)["crystals"][0]
    assert [p["pad"] for p in hop["clock_pins"]] == ["5", "6"]
    assert "U1.6 via R1" in hop["evidence"]


def test_crystal_without_ic_and_with_three_nets() -> None:
    y = fp(
        "Y1", "Crystal:Crystal_SMD_3225-4Pin", [pad("1", "A"), pad("2", "B"), pad("3", "C"), pad("4", "GND")]
    )
    parts = [y, cap("C1", "10p", "A", "GND"), cap("C2", "10p", "B", "GND"), cap("C3", "10p", "C", "GND")]
    facts = facts_of(*parts)
    assert facts["crystals"] == []
    assert any("crystal with 3 usable nets" in u["detail"] for u in facts["unknowns"])
    y2 = fp("Y1", "Crystal:Crystal_SMD_3225-4Pin", [pad("1", "A"), pad("2", "B")])
    facts = facts_of(y2, cap("C1", "10p", "A", "GND"), cap("C2", "10p", "B", "GND"))
    assert facts["crystals"][0]["clock_pins"] == []
    assert len(facts["crystals"][0]["load_caps"]) == 2


def _oscillator_board(power_net: str, pintype: str | None = None) -> dict[str, Any]:
    ic = fp(
        "U1",
        "Package_QFP:LQFP-32",
        [pad("1", "+3V3", "power_in", "VDD"), pad("2", "GND", "power_in", "VSS"), pad("5", "CLK", "input")],
    )
    x = fp(
        "X1",
        "Oscillator:Oscillator_SMD_3225-4Pin",
        [pad("1", None), pad("2", "GND"), pad("3", "CLK"), pad("4", power_net, pintype)],
    )
    return facts_of(ic, x, cap("C1", "100n", "+3V3", "GND"), cap("C2", "10p", "CLK", "GND"))


def test_crystal_with_a_supply_pad_is_an_oscillator_not_a_crystal() -> None:
    facts = _oscillator_board("+3V3")
    assert facts["crystals"] == []
    role = {c["ref"]: c["role"] for c in facts["components"]}
    assert role["X1"] == "ic"
    assert any(u["component"]["ref"] == "X1" and "oscillator" in u["detail"] for u in facts["unknowns"])


def test_crystal_with_a_power_in_pin_is_not_a_crystal() -> None:
    facts = _oscillator_board("OSC_VDD", "power_in")
    assert facts["crystals"] == []
    assert {c["ref"]: c["role"] for c in facts["components"]}["X1"] == "ic"


def test_crystal_with_signal_and_ground_pads_stays_a_crystal() -> None:
    facts = _xtal_board(False)
    assert [c["component"]["ref"] for c in facts["crystals"]] == ["Y1"]
    assert not any("oscillator" in u["detail"] for u in facts["unknowns"])


def test_extractor_version_and_decap_reach_are_pinned() -> None:
    assert facts_of(cap("C1", "100n", "+3V3", "GND"))["extractor"]["version"] == "0.4.0"
    assert DECAP_REACH_MM == 6.0


# --------------------------------------------------------------------------- connectors, pairs, heights


def test_connectors_and_diff_pairs() -> None:
    j = fp("J1", "Connector_USB:USB_C_Receptacle_Horizontal", [pad(str(i), "SIG") for i in range(1, 5)])
    j2 = fp(
        "J2", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", [pad("1", "A"), pad("2", None)]
    )
    nets = [
        fp("R1", "Resistor_SMD:R_0402", [pad("1", n), pad("2", "X")])
        for n in ("USB_D+", "USB_D-", "CLK_P", "CLK_N", "DATA_DP", "DATA_DM", "LVDSP", "LVDSN", "LONE_P")
    ]
    for i, r in enumerate(nets):
        object.__setattr__(r, "ref", f"R{i + 1}")
    facts = facts_of(
        j,
        j2,
        *[fp(f"R{i + 1}", "Resistor_SMD:R_0402", [r.pads[0], pad("2", "X")]) for i, r in enumerate(nets)],
    )
    con = {c["component"]["ref"]: c for c in facts["connectors"]}
    assert con["J1"]["edge_candidate"] is True and con["J1"]["pin_count"] == 4
    assert con["J2"]["edge_candidate"] is False and con["J2"]["pin_count"] == 1
    assert [(d["p"], d["n"]) for d in facts["diff_pair_candidates"]] == [
        ("CLK_P", "CLK_N"),
        ("DATA_DP", "DATA_DM"),
        ("LVDSP", "LVDSN"),
        ("USB_D+", "USB_D-"),
    ]


def test_heights_and_unknowns() -> None:
    a = fp("U1", "Package_SO:SOIC-8", [pad("1", "A")], fields={"Height": "1.75mm"})
    b = fp("U2", "Package_SO:SOIC-8", [pad("1", "A")])
    c = fp("U3", "Package_SO:SOIC-8", [pad("1", "A")])
    h = fp("H1", "MountingHole:MountingHole_3.2mm_M3", [])
    facts = extract_facts(board(a, b, c, h), None, None, {b.key: Info("soic", 2_100_000)})
    rows = {r["ref"]: r for r in facts["components"]}
    assert (rows["U1"]["height_nm"], rows["U1"]["height_source"], rows["U1"]["height_mm"]) == (
        1_750_000,
        "field",
        1.75,
    )
    assert (rows["U2"]["height_nm"], rows["U2"]["height_source"], rows["U2"]["package_class"]) == (
        2_100_000,
        "model",
        "soic",
    )
    assert (
        rows["U3"]["height_nm"] is None
        and rows["U3"]["height_source"] == "none"
        and rows["U3"]["height_mm"] is None
    )
    kinds = [(u["kind"], u["component"]["ref"]) for u in facts["unknowns"]]
    assert ("height", "U3") in kinds and ("package_class", "U3") in kinds
    assert all(ref != "H1" for _, ref in kinds)
    assert isinstance(rows["U1"]["height_nm"], int)


def test_output_validates_against_schema() -> None:
    facts = _xtal_board(True)
    assert schema_errors(facts) == []


# --------------------------------------------------------------------------- determinism

_SCRIPT = """
import json, sys
sys.path.insert(0, sys.argv[1])
from facts_builder import *
from copperlint.intent.facts import extract_facts
parts = [mcu(), cap("C1", "100n", "+3V3", "GND"), cap("C2", "4u7", "+3V3", "GND"),
         fp("Y1", "Crystal:Crystal_SMD", [pad("1", "XA"), pad("2", "XB")]), cap("C3", "9p", "XA", "GND"),
         fp("R1", "Resistor_SMD:R_0402", [pad("1", "USB_D+"), pad("2", "USB_D-")])]
print(json.dumps(extract_facts(board(*parts), None, None, {}), sort_keys=True))
"""


def test_determinism_across_hash_seeds() -> None:
    outs: set[str] = set()
    here = str(Path(__file__).parent)
    for seed in ("0", "1", "12345"):
        for _ in range(2):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            r = subprocess.run(
                [sys.executable, "-c", _SCRIPT, here], capture_output=True, text=True, env=env, check=True
            )
            outs.add(r.stdout)
    assert len(outs) == 1


# --------------------------------------------------------------------------- committed boards


@pytest.mark.parametrize("path", BOARDS, ids=[p.parent.name for p in BOARDS])
def test_committed_boards(path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from copperlint.io.component_loader import ComponentKnowledge, ModelLocations
    from copperlint.io.facts_inputs import component_infos
    from copperlint.io.kicad_file.reader import load_board

    read = load_board(path)
    # no 3D models directory needed: heights stay None when the models are missing
    ck = ComponentKnowledge(ModelLocations(root=path.parent / "no-models"))
    infos = component_infos(path.read_text(encoding="utf-8"), read, ck)
    facts = extract_facts(read.static, read.routing, None, infos)
    again = extract_facts(read.static, read.routing, None, infos)
    assert json.dumps(facts, sort_keys=True) == json.dumps(again, sort_keys=True)
    assert schema_errors(facts) == []
    assert [n["name"] for n in facts["nets"]] == sorted(n["name"] for n in facts["nets"])
    assert [c["id"] for c in facts["components"]] == sorted(c["id"] for c in facts["components"])
    assert len(facts["components"]) == len(read.static.footprints)
    print(path.parent.name, json.dumps(summarize(facts), sort_keys=True))
    capsys.readouterr()


def test_legacy_board_without_pin_metadata() -> None:
    ic = fp("U1", "Package_SO:SOIC-8", [pad("1", "+3V3"), pad("2", "GND"), pad("3", "SIG")])
    facts = facts_of(ic, cap("C1", "100n", "+3V3", "GND"), cap("C2", "100n", "+3V3", "GND"))
    cand = _cand(facts, "C1")
    assert cand is not None and cand["class"] == "decap" and [p["pad"] for p in cand["pins"]] == ["1"]
    notes = [u for u in facts["unknowns"] if u["kind"] == "pin_type"]
    assert len(notes) == 1 and "no pin metadata" in notes[0]["detail"]


def test_mpn_and_datasheet_in_facts() -> None:
    part = fp("U9", "Package_SO:SOIC-8", [pad("1", "+3V3"), pad("2", "GND")])
    plain = facts_of(part)["components"][0]
    assert "mpn" not in plain and "datasheet" not in plain
    from dataclasses import replace

    with_fields = replace(
        part,
        fields=(
            ("Datasheet", "https://example.invalid/u9.pdf"),
            ("MPN", " ABC123 "),
            ("Value", "ABC"),
        ),
    )
    facts = facts_of(with_fields)
    comp = facts["components"][0]
    assert comp["mpn"] == "ABC123" and comp["datasheet"] == "https://example.invalid/u9.pdf"
    assert schema_errors(facts) == []
    tilde = replace(part, fields=(("Datasheet", "~"), ("Value", "ABC")))
    assert "datasheet" not in facts_of(tilde)["components"][0]
