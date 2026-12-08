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


# ---- guards, high-impedance nets and shunt chains of the electrometer / current-sense boards

CONN = "Connector:Conn_01x02"


def electrometer(*extra: str) -> str:
    """An electrometer amplifier whose guard pins sit on /GUARD, driven by a follower through a series resistor."""
    return board(
        part(
            "U6",
            20,
            10,
            [
                ("1", "+", "/HIZ", "input"),
                ("2", "", "/GUARD"),
                ("3", "", "GNDA"),
                ("4", "", "/OUT", "output"),
                ("6", "", "+5V"),
                ("7", "", "/GUARD"),
                ("8", "-", "/FB", "input"),
            ],
            value="LMP7721",
        ),
        part(
            "U5",
            40,
            10,
            [
                ("1", "", "/DRV", "output"),
                ("2", "", "GNDA"),
                ("3", "+", "/HIZ", "input"),
                ("4", "-", "/DRV", "input"),
                ("5", "", "+5V"),
            ],
            value="LMP7715",
        ),
        part("R7", 30, 10, [("1", "", "/DRV"), ("2", "", "/GUARD")], value="470", lib=RES),
        part("R8", 30, 20, [("1", "", "/OUT"), ("2", "", "/FB")], value="100k", lib=RES),
        part("J1", 2, 10, [("1", "", "/HIZ"), ("2", "", "GNDA")], value="Conn", lib=CONN),
        *extra,
    )


def test_guard_driven_through_a_series_resistor_with_unnamed_pins() -> None:
    (g,) = propose(electrometer()).sections["guards"]
    assert g["guard"] == "/GUARD" and g["drive"] == "driven" and g["drivers"] == ["U5.1"]
    # the driver-side net is the output of the guard buffer: same potential, not judged by the clearance rule
    assert g["ignore_nets"] == ["/DRV"]
    assert g["guarded"] == ["/FB", "/HIZ"]
    ev = g["provenance"]["evidence"]
    assert "series resistor R7" in ev and "electrometer-grade" in ev
    # the board shows no number: nothing else is proposed
    assert set(g) == {"id", "guarded", "guard", "drive", "drivers", "ignore_nets", "provenance", "status"}


def test_a_guard_pin_of_the_part_is_its_own_driver() -> None:
    pins = [
        ("1", "+IN", "GNDA", "input"),
        ("2", "GRD", "GRD1", "unspecified"),
        ("6", "OUT", "/OUT", "output"),
        ("8", "-IN", "/IN", "input"),
    ]
    text = board(
        part("U1", 20, 10, pins, value="ADA4530-1"),
        part("R1", 30, 10, [("1", "", "/OUT"), ("2", "", "/IN")], value="1G", lib=RES),
        part("J1", 2, 10, [("1", "", "/IN"), ("2", "", "GNDA")], value="Conn", lib=CONN),
    )
    (g,) = propose(text).sections["guards"]
    assert (g["guard"], g["guarded"], g["drivers"]) == ("GRD1", ["/IN"], ["U1.2"])
    assert "guard pin of its own part" in g["provenance"]["evidence"]
    # the loop through R1 holds /IN at the potential of +IN (ground): not judged
    assert g["ignore_nets"] == ["GNDA"]


def tia(rf: str, source: str = "") -> str:
    extra = (
        [part("R5", 10, 5, [("1", "", "/SRC"), ("2", "", "/IN")], value=source, lib=RES)] if source else []
    )
    return board(
        part(
            "U1",
            20,
            10,
            [("1", "OUT", "/OUT", "output"), ("2", "-IN", "/IN", "input"), ("3", "+IN", "VB", "input")],
            value="OPA2380",
        ),
        part("R1", 30, 10, [("1", "", "/OUT"), ("2", "", "/IN")], value=rf, lib=RES),
        part(
            "J1", 2, 10, [("1", "", "/SRC" if source else "/IN"), ("2", "", "GNDA")], value="Conn", lib=CONN
        ),
        *extra,
    )


def test_high_value_feedback_resistor_marks_a_high_impedance_node() -> None:
    (e,) = propose(tia("100M")).sections["guards"]
    assert e["guarded"] == ["/IN"] and "guard" not in e and "drive" not in e
    assert e["ignore_nets"] == ["VB"]  # the loop holds /IN at the potential of the non-inverting input
    assert "R1 100M" in e["provenance"]["evidence"] and "not proposed" in e["provenance"]["evidence"]
    assert not propose(tia("1M")).sections["guards"]
    # a source resistor below 1 megohm is a low-impedance path: the 100M feedback alone proves nothing
    assert not propose(tia("100M", source="1k")).sections["guards"]


def test_net_with_an_output_driving_it_is_not_high_impedance() -> None:
    text = tia("100M").replace('(net "/OUT")', '(net "/IN")', 1)
    assert not propose(text).sections["guards"]


def test_input_without_a_resistive_path_is_high_impedance_only_with_polarity_pin_names() -> None:
    def amp(fn: str, extra: str = "") -> str:
        return board(
            part("U1", 20, 10, [("1", fn, "/IN", "input"), ("2", "OUT", "/O", "output")], value="OPA333"),
            part("J1", 2, 10, [("1", "", "/IN"), ("2", "", "GNDA")], value="Conn", lib=CONN),
            part("C1", 10, 10, [("1", "", "/IN"), ("2", "", "GNDA")], value="1n", lib=CAP),
            extra,
        )

    (e,) = propose(amp("IN+")).sections["guards"]
    assert "no resistive path" in e["provenance"]["evidence"]
    assert not propose(amp("IN")).sections["guards"]  # a plain IN pin (RF amplifier, regulator) says nothing
    bias = part("R3", 12, 10, [("1", "", "/IN"), ("2", "", "GNDA")], value="1M", lib=RES)
    assert not propose(amp("IN+", bias)).sections["guards"]


NETTIE = "Lib:NetTie-2_SMD_Pad0.25mm"


def test_shunt_chain_through_net_ties_to_an_amplifier_without_pin_names() -> None:
    text = board(
        part("R4", 10, 10, [("1", "", "/MOTOR"), ("2", "", "/INV")], value="5m", lib="Lib:R_2512_Sense"),
        part("NT1", 14, 10, [("1", "", "/MOTOR"), ("2", "", "/SP")], value="Net-Tie_2", lib=NETTIE),
        part("NT2", 16, 10, [("1", "", "/INV"), ("2", "", "/SN")], value="Net-Tie_2", lib=NETTIE),
        part("C4", 18, 10, [("1", "", "/SP"), ("2", "", "/SN")], value="100n", lib=CAP),
        part(
            "U2",
            24,
            10,
            [("1", "", "/SN"), ("2", "", "GNDA"), ("3", "", "+5V"), ("5", "", "/O"), ("8", "", "/SP")],
            value="INA240A1D",
        ),
    )
    (c,) = propose(text).sections["sensor_chains"]
    assert (c["shunt"], c["amp"], c["filter"]) == ("R4", "U2", ["C4"])
    assert [c["p"], c["n"]] == ["/MOTOR+/SP", "/INV+/SN"]
    # without a known current-sense family and without pin names no pad is a sense input
    assert not propose(text.replace("INA240A1D", "TLV9001")).sections["sensor_chains"]


def test_the_two_sides_of_a_shunt_are_no_symmetric_pair() -> None:
    pins = [
        ("1", "IN-", "/SN", "input"),
        ("8", "IN+", "/SP", "input"),
        ("2", "GND", "GNDA"),
        ("6", "V+", "+5V"),
    ]
    text = board(
        part("R10", 10, 10, [("1", "", "/SN"), ("2", "", "/SP")], value="0.01R", lib=RES),
        part("U6", 24, 10, pins, value="INA282"),
    )
    sec = propose(text).sections
    assert len(sec["sensor_chains"]) == 1 and not sec["symmetric_pairs"]


def test_no_connect_pins_tied_to_the_follower_output_are_a_guard() -> None:
    """An electrometer follower whose NC pins sit on its own output net (the guard trick) is a driven guard."""
    pins = [
        ("1", "NC", "/BUF", "no_connect"),
        ("2", "-IN", "/BUF", "input"),
        ("3", "+IN", "/IN", "input"),
        ("4", "V-", "GNDA", "power_in"),
        ("6", "OUT", "/BUF", "output"),
        ("7", "V+", "+5V", "power_in"),
        ("8", "NC", "/BUF", "no_connect"),
    ]
    text = board(
        part("U1", 20, 10, pins, value="OPA129"),
        part("J1", 2, 10, [("1", "", "/IN"), ("2", "", "GNDA")], value="Conn", lib=CONN),
    )
    (g,) = propose(text).sections["guards"]
    assert (g["guard"], g["guarded"], g["drive"], g["drivers"]) == ("/BUF", ["/IN"], "driven", ["U1.6"])
    assert "no-connect pins" in g["provenance"]["evidence"] and g["status"] == "proposed"


def test_no_connect_pins_on_their_own_nets_are_no_guard() -> None:
    pins = [
        ("1", "NC", "", "no_connect"),
        ("3", "+IN", "/IN", "input"),
        ("6", "OUT", "/OUT", "output"),
        ("8", "NC", "", "no_connect"),
    ]
    text = board(
        part("U1", 20, 10, pins, value="OPA129"),
        part("J1", 2, 10, [("1", "", "/IN"), ("2", "", "GNDA")], value="Conn", lib=CONN),
    )
    (e,) = propose(text).sections["guards"]
    assert "guard" not in e and e["guarded"] == ["/IN"]  # only the high-impedance entry, no guard net


def mux_shunt_board() -> str:
    """A shunt whose two sense nets reach the in-amp through an analog switch (sections A and B)."""
    mux = [
        ("1", "S1A", "/SNS_P"),
        ("2", "S2A", "/OTHER_P"),
        ("3", "DA", "/AMP_P"),
        ("4", "DB", "/AMP_N"),
        ("5", "S2B", "/OTHER_N"),
        ("6", "S1B", "/SNS_N"),
    ]
    amp = [
        ("1", "-", "/AMP_N"),
        ("2", "Rg", "/RG1"),
        ("3", "Rg", "/RG2"),
        ("4", "+", "/AMP_P"),
        ("5", "REF", "GNDA"),
    ]
    return board(
        part(
            "R9",
            10,
            10,
            [("1", "", "/BUS"), ("2", "", "/SNS_P"), ("3", "", "/SNS_N"), ("4", "", "/LOAD")],
            value="0.01",
            lib="Resistor_SMD:R_2512",
        ),
        part("U2", 16, 10, mux, value="ADG1609"),
        part("U3", 24, 10, amp, value="AD8421"),
        part("J2", 2, 10, [("1", "", "/BUS"), ("2", "", "/LOAD")], value="Conn", lib=CONN),
    )


def test_a_shunt_chain_follows_the_sense_nets_through_an_analog_switch() -> None:
    (c,) = propose(mux_shunt_board()).sections["sensor_chains"]
    assert c["shunt"] == "R9" and c["amp"] == "U3"
    assert [c["p"], c["n"]] == ["/SNS_P+/AMP_P", "/SNS_N+/AMP_N"]
    assert "analog switch U2" in c["provenance"]["evidence"]


def test_a_part_without_source_pins_is_no_analog_switch() -> None:
    text = (
        mux_shunt_board()
        .replace('(pinfunction "S1A")', '(pinfunction "X1A")')
        .replace('(pinfunction "S1B")', '(pinfunction "X1B")')
    )
    assert not propose(text).sections["sensor_chains"]
