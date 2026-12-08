"""Analog front end proposer: filters, symmetric pairs, guards and sensor chains on small synthetic boards."""
# ruff: noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from board_support import board, part
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.tools.mixed_proposer import SECTIONS, propose_mixed

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8")),
    format_checker=FormatChecker(),
)
CAP = "Capacitor_SMD:C_0603"
RES = "Resistor_SMD:R_0603"

DIFF_ADC = [
    ("1", "AIN0P", "/AIN0P_ADC"),
    ("2", "AIN0N", "/AIN0N_ADC"),
    ("3", "AGND", "GNDA"),
    ("4", "AVDD", "AVDD"),
    ("5", "SCLK", "/SCLK"),
    ("6", "DOUT", "/DOUT"),
    ("7", "~{CS}", "/CS"),
    ("8", "DGND", "GNDD"),
]


def propose(text: str) -> Any:
    rr = parse_board(text)
    return propose_mixed(
        rr.static, rr.routing, extract_facts(rr.static, rr.routing, None, {}), placement=rr.placement
    )


def front_end(*extra: str, adc_value: str = "ADS1115") -> str:
    """A differential input with a series resistor and a capacitor to ground on each leg."""
    return board(
        part("U1", 20, 20, DIFF_ADC, value=adc_value),
        part("R1", 12, 18, [("1", "", "/IN0P"), ("2", "", "/AIN0P_ADC")], value="1k", lib=RES),
        part("R2", 12, 22, [("1", "", "/IN0N"), ("2", "", "/AIN0N_ADC")], value="1k", lib=RES),
        part("C1", 15, 17, [("1", "", "/AIN0P_ADC"), ("2", "", "GNDA")], value="1n", lib=CAP),
        part("C2", 15, 23, [("1", "", "/AIN0N_ADC"), ("2", "", "GNDA")], value="1n", lib=CAP),
        part(
            "J1",
            2,
            20,
            [("1", "", "/IN0P"), ("2", "", "/IN0N"), ("3", "", "GNDA")],
            value="Conn",
            lib="Connector:Conn_01x03",
        ),
        part("C9", 30, 30, [("1", "", "AVDD"), ("2", "", "GNDA")], value="100n", lib=CAP),
        part("C8", 34, 30, [("1", "", "AVDD"), ("2", "", "GNDD")], value="100n", lib=CAP),
        *extra,
    )


def test_input_rc_filter_per_converter_input_pin() -> None:
    sec = propose(front_end()).sections
    by_target = {e["target"]: e for e in sec["filters"] if e["kind"] == "adc_input_rc"}
    assert set(by_target) == {"U1.1", "U1.2"}
    e = by_target["U1.1"]
    assert e["components"] == ["R1", "C1"]
    assert e["status"] == "proposed" and e["provenance"]["by"] == "auto"
    assert "R1 1k" in e["provenance"]["evidence"] and "C1 1n" in e["provenance"]["evidence"]
    # the board shows no distance, so none is proposed (the rule default applies)
    assert "max_distance_mm" not in e


def test_series_resistor_without_a_capacitor_is_no_filter() -> None:
    text = board(
        part("U1", 20, 20, DIFF_ADC, value="ADS1115"),
        part("R1", 12, 18, [("1", "", "/IN0P"), ("2", "", "/AIN0P_ADC")], value="1k", lib=RES),
        part("R2", 12, 22, [("1", "", "/IN0N"), ("2", "", "/AIN0N_ADC")], value="1k", lib=RES),
        part("J1", 2, 20, [("1", "", "/IN0P"), ("2", "", "/IN0N")], value="Conn", lib="Connector:Conn_01x02"),
        part("C9", 30, 30, [("1", "", "AVDD"), ("2", "", "GNDA")], value="100n", lib=CAP),
        part("C8", 34, 30, [("1", "", "AVDD"), ("2", "", "GNDD")], value="100n", lib=CAP),
    )
    assert not [e for e in propose(text).sections["filters"] if e["kind"] == "adc_input_rc"]


def test_differential_pair_chains_the_series_resistor_and_matches_parts() -> None:
    (pair,) = propose(front_end()).sections["symmetric_pairs"]
    assert pair["nets"] == ["/AIN0P_ADC+/IN0P", "/AIN0N_ADC+/IN0N"]
    assert pair["parts"] == [["R1", "R2"], ["C1", "C2"]]
    assert pair["relation"] == "translate"  # the two legs sit with the same rotation
    assert "differential input" in pair["provenance"]["evidence"]
    assert "max_length_diff_mm" not in pair and "max_offset_mm" not in pair


def test_unequal_values_are_not_matched_parts() -> None:
    text = front_end().replace(
        '(property "Value" "1n" (at 0 0 0) (layer "F.Fab"))',
        '(property "Value" "2n" (at 0 0 0) (layer "F.Fab"))',
        1,
    )
    (pair,) = propose(text).sections["symmetric_pairs"]
    assert pair["parts"] == [["R1", "R2"]]  # C1 and C2 differ now: not proposed as a matched pair


def test_single_ended_input_against_ground_is_no_pair() -> None:
    pads = [(n, f, "GNDA" if f == "AIN0N" else net) for n, f, net in DIFF_ADC]
    assert not propose(board(part("U1", 20, 20, pads, value="ADS1115"))).sections["symmetric_pairs"]


def test_analog_supply_filter_with_a_ferrite() -> None:
    text = front_end(
        part(
            "FB1",
            30,
            10,
            [("1", "", "+5V"), ("2", "", "AVDD")],
            value="BLM18 600R@100MHz",
            lib="Inductor_SMD:L_0603",
        ),
        part("C7", 36, 10, [("1", "", "+5V"), ("2", "", "GNDD")], value="1u", lib=CAP),
    )
    (f,) = [e for e in propose(text).sections["filters"] if e["kind"] == "psu_filter"]
    assert (f["element"], f["raw_net"], f["clean_net"], f["loads"]) == ("FB1", "+5V", "AVDD", ["U1.4"])
    assert "analog supply pin" in f["provenance"]["evidence"]


def test_supply_resistor_filter_needs_a_capacitor_on_the_clean_net() -> None:
    res = part("R5", 30, 10, [("1", "", "+5V"), ("2", "", "AVDD")], value="10R", lib=RES)
    assert [e for e in propose(front_end(res)).sections["filters"] if e["kind"] == "psu_filter"]
    no_cap = (
        front_end(res)
        .replace('(net "AVDD") (uuid "C9-p1")', '(net "+5V") (uuid "C9-p1")')
        .replace('(net "AVDD") (uuid "C8-p1")', '(net "+5V") (uuid "C8-p1")')
    )
    assert not [e for e in propose(no_cap).sections["filters"] if e["kind"] == "psu_filter"]


def test_digital_supply_ferrite_is_not_an_analog_filter() -> None:
    pads = [(n, f, "DVDD" if f == "AVDD" else net) for n, f, net in DIFF_ADC]
    pads[3] = ("4", "DVDD", "DVDD")
    text = board(
        part("U1", 20, 20, pads, value="ADS1115"),
        part("FB1", 30, 10, [("1", "", "+5V"), ("2", "", "DVDD")], value="600R", lib="Inductor_SMD:L_0603"),
        part("C9", 30, 30, [("1", "", "DVDD"), ("2", "", "GNDD")], value="100n", lib=CAP),
    )
    assert not [e for e in propose(text).sections["filters"] if e["kind"] == "psu_filter"]


OPAMP = [
    ("1", "OUT", "/GUARD"),
    ("2", "IN-", "/GUARD"),
    ("3", "IN+", "/HIZ"),
    ("4", "V-", "GNDA"),
    ("5", "V+", "+5V"),
]


def test_guard_only_when_a_guard_net_exists_and_a_driver_is_found() -> None:
    with_guard = front_end(part("U5", 40, 10, OPAMP, value="OPA333"))
    (g,) = propose(with_guard).sections["guards"]
    assert (g["guard"], g["guarded"], g["drive"], g["drivers"]) == ("/GUARD", ["/HIZ"], "driven", ["U5.1"])
    assert "named like a guard" in g["provenance"]["evidence"]
    assert "min_clearance_mm" not in g and "guard_gap_mm" not in g
    assert not propose(front_end()).sections["guards"]
    # a guard-named net with no op-amp driving it: nothing is guessed
    lone = front_end(part("R7", 40, 10, [("1", "", "/GUARD"), ("2", "", "/HIZ")], value="1M", lib=RES))
    assert not propose(lone).sections["guards"]


AMP = [
    ("1", "OUT", "/ISENSE"),
    ("2", "GND", "GNDA"),
    ("3", "VS", "+5V"),
    ("4", "IN-", "/SENSE_N"),
    ("5", "IN+", "/SENSE_P"),
    ("6", "REF", "GNDA"),
]


def shunt_board() -> str:
    return board(
        part("R9", 10, 10, [("1", "", "/BUS"), ("2", "", "/LOAD")], value="0.01", lib="Resistor_SMD:R_2512"),
        part("R3", 14, 4, [("1", "", "/BUS"), ("2", "", "/SENSE_P")], value="100R", lib=RES),
        part("R4", 14, 16, [("1", "", "/LOAD"), ("2", "", "/SENSE_N")], value="100R", lib=RES),
        part("C3", 20, 10, [("1", "", "/SENSE_P"), ("2", "", "/SENSE_N")], value="10n", lib=CAP),
        part("U3", 24, 10, AMP, value="INA180"),
        part("J2", 2, 10, [("1", "", "/BUS"), ("2", "", "/LOAD")], value="Conn", lib="Connector:Conn_01x02"),
    )


def test_shunt_sense_chain_and_filter_at_the_amplifier() -> None:
    sec = propose(shunt_board()).sections
    (c,) = sec["sensor_chains"]
    assert c["kind"] == "shunt" and c["shunt"] == "R9" and c["amp"] == "U3"
    assert [c["p"], c["n"]] == ["/BUS+/SENSE_P", "/LOAD+/SENSE_N"]
    assert c["filter"] == ["C3", "R3", "R4"]
    assert "gap and length limits not proposed" in c["provenance"]["evidence"]
    sense = {e["target"]: e for e in sec["filters"] if e["kind"] == "sense_rc"}
    assert set(sense) == {"U3.4", "U3.5"} and sense["U3.5"]["components"] == ["C3", "R3"]


def test_ordinary_resistor_is_not_a_shunt() -> None:
    assert not propose(shunt_board().replace('"0.01"', '"10k"')).sections["sensor_chains"]


def test_afe_sections_are_proposed_schema_valid_and_deterministic() -> None:
    text = front_end(
        part("FB1", 30, 10, [("1", "", "+5V"), ("2", "", "AVDD")], value="600R", lib="Inductor_SMD:L_0603"),
        part("U5", 40, 10, OPAMP, value="OPA333"),
    )
    a, b = propose(text), propose(text)
    assert a.document("t") == b.document("t")
    doc = a.document("t")
    assert not sorted(VALIDATOR.iter_errors(doc), key=str)
    for s in SECTIONS:
        for e in doc.get(s, []):
            assert (
                e["status"] == "proposed" and e["provenance"]["by"] == "auto" and e["provenance"]["evidence"]
            )
    assert {s: len(doc.get(s, [])) for s in ("filters", "symmetric_pairs", "guards")} == {
        "filters": 3,
        "symmetric_pairs": 1,
        "guards": 1,
    }
