"""Converter I/O proposer: pin lists, sample clocks, input channels and AC-coupling networks."""
# ruff: noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from board_support import board, part
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.tools.mixed_proposer import propose_mixed

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8")),
    format_checker=FormatChecker(),
)
RES = "Resistor_SMD:R_0603"
CAP = "Capacitor_SMD:C_0603"
ADC_PADS = [
    ("1", "AIN0", "/AIN0"),
    ("2", "AIN1", "/AIN1B"),
    ("3", "REFP", "/VREF"),
    ("4", "AGND", "GNDA"),
    ("5", "DGND", "GNDD"),
    ("6", "SCLK", "/SCLK"),
    ("7", "D0", "/D0", "output"),
    ("12", "DOUT", "/DOUT", "output"),
    ("8", "~{CS}", "/CS"),
    ("9", "CLKIN", "/MCLK"),
    ("10", "AVDD", "+5V"),
    ("11", "DVDD", "+3V3"),
]


def propose(text: str) -> Any:
    rr = parse_board(text)
    return propose_mixed(rr.static, rr.routing, extract_facts(rr.static, rr.routing, None, {}))


def decaps() -> str:
    return part("C20", 40, 5, [("1", "", "+5V"), ("2", "", "GNDA")], value="1u", lib=CAP) + part(
        "C21", 44, 5, [("1", "", "+3V3"), ("2", "", "GNDD")], value="1u", lib=CAP
    )


def base(*extra: str) -> str:
    return board(part("U1", 30, 20, ADC_PADS, value="ADS1115"), decaps(), *extra)


def load() -> str:
    return part("J1", 50, 5, [("1", "", "/D0")], value="out", lib="Connector:Pin")


def test_unconnected_output_pin_is_not_proposed() -> None:
    (conv,) = propose(base()).sections["data_converters"]
    assert "output_pins" not in conv  # /D0 has no other pad: nothing to damp


def test_supply_and_output_pins() -> None:
    (conv,) = propose(base(load())).sections["data_converters"]
    assert conv["output_pins"] == ["U1.7"]  # the serial DOUT is not proposed
    assert conv["analog_supply_pins"] == ["U1.10"] and conv["digital_supply_pins"] == ["U1.11"]
    assert (
        "supply" not in conv and "analog_supply_filter" not in conv and "max_output_resistor_mm" not in conv
    )


def test_clock_source_direct() -> None:
    text = base(
        part(
            "U2",
            10,
            20,
            [("1", "", "GNDD"), ("3", "OUT", "/MCLK", "output")],
            value="osc",
            lib="Oscillator:XO",
        )
    )
    (clk,) = propose(text).sections["clocks"]
    assert clk["source"] == "U2.3" and clk["loads"] == ["U1.9"] and clk["kind"] == "sample"
    assert clk["status"] == "proposed" and clk["provenance"]["evidence"]
    for k in ("matched", "topology", "rise_time_ns"):
        assert k not in clk


def test_clock_two_drivers_is_skipped() -> None:
    text = base(
        part("U2", 10, 20, [("3", "OUT", "/MCLK", "output")], value="osc", lib="Oscillator:XO"),
        part("U3", 10, 30, [("3", "OUT", "/MCLK", "output")], value="osc", lib="Oscillator:XO"),
    )
    prop = propose(text)
    assert not prop.sections.get("clocks")
    assert prop.summary["clock_pins_without_unique_source"] == 1


def test_channel_connector_series_converter() -> None:
    text = base(
        part("J1", 5, 20, [("1", "", "/IN0")], value="conn", lib="Connector:Conn_01x01"),
        part("R1", 15, 20, [("1", "", "/IN0"), ("2", "", "/AIN0")], value="1k", lib=RES),
        part("C1", 20, 25, [("1", "", "/AIN0"), ("2", "", "GNDA")], value="1n", lib=CAP),
    )
    (ch,) = propose(text).sections["analog_channels"]
    roles = [s["role"] for s in ch["stages"]]
    assert roles == ["connector", "series_r", "filter", "converter"]
    assert ch["stages"][-1]["pin"] == "U1.1"
    assert ch["status"] == "proposed" and "walked from U1.1" in ch["provenance"]["evidence"]
    assert "max_stage_mm" not in ch


def test_single_stage_is_not_a_channel() -> None:
    text = base(part("R1", 15, 20, [("1", "", "/IN0"), ("2", "", "/AIN0")], value="1k", lib=RES))
    assert not propose(text).sections.get("analog_channels")


def test_ac_coupling_with_bias() -> None:
    text = base(
        part("C5", 10, 20, [("1", "", "/SIG"), ("2", "", "/AIN1B")], value="1u", lib=CAP),
        part("R5", 12, 26, [("1", "", "/AIN1B"), ("2", "", "GNDA")], value="100k", lib=RES),
    )
    acs = propose(text).sections["ac_couplings"]
    (ac,) = [a for a in acs if a["cap"] == "C5"]
    assert ac["bias_parts"] == ["R5"] and ac["bias_net"] == "GNDA" and ac["end_pin"] == "U1.2"
    assert "min_signal_hz" not in ac and "min_signal_hz is not proposed" in ac["provenance"]["evidence"]


def test_schema_valid_and_deterministic() -> None:
    text = base(
        part("U2", 10, 20, [("3", "OUT", "/MCLK", "output")], value="osc", lib="Oscillator:XO"),
        part("J1", 5, 20, [("1", "", "/IN0")], value="conn", lib="Connector:Conn_01x01"),
        part("R1", 15, 20, [("1", "", "/IN0"), ("2", "", "/AIN0")], value="1k", lib=RES),
        part("C1", 20, 25, [("1", "", "/AIN0"), ("2", "", "GNDA")], value="1n", lib=CAP),
    )
    a, b = propose(text).document("t"), propose(text).document("t")
    assert a == b
    assert not sorted(VALIDATOR.iter_errors(a), key=str)
