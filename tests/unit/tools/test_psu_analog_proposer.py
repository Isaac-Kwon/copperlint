"""Analog-supply proposer: supply chains from proposed filters, and linear regulators."""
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
CAP = "Capacitor_SMD:C_0603"
LDO_PADS = [
    ("1", "VIN", "+5V", "power_in"),
    ("2", "GND", "GNDA", "power_in"),
    ("3", "VOUT", "+3V3A", "power_out"),
]
LOAD_PADS = [("1", "AVDD", "+3V3A", "power_in"), ("2", "AGND", "GNDA", "power_in"), ("3", "OUT", "/OUT")]


def propose(text: str) -> Any:
    rr = parse_board(text)
    return propose_mixed(rr.static, rr.routing, extract_facts(rr.static, rr.routing, None, {}))


def base(value: str = "TPS7A4700 LDO") -> str:
    return board(
        part("U1", 10, 10, LDO_PADS, value=value, lib="Regulator_Linear:TPS7A47"),
        part("U2", 30, 10, LOAD_PADS, value="OPA1612", lib="Amplifier_Operational:OPA1612"),
        part("C1", 14, 10, [("1", "", "+3V3A"), ("2", "", "GNDA")], value="10u", lib=CAP),
    )


def test_linear_regulator_is_proposed_with_its_load_pins() -> None:
    (e,) = propose(base()).sections["ldos"]
    assert (e["ic"], e["input_pin"], e["output_pin"], e["loads"]) == ("U1", "U1.1", "U1.3", ["U2.1"])
    assert e["status"] == "proposed" and e["provenance"]["evidence"]
    for k in ("ground_nets", "source", "sense", "max_cap_dist_mm"):
        assert k not in e


def test_part_not_named_like_a_regulator_is_left_out() -> None:
    assert not propose(base(value="REF5025")).sections["ldos"]


def test_schema_valid_and_deterministic() -> None:
    a, b = propose(base()).document("t"), propose(base()).document("t")
    assert a == b
    assert not sorted(VALIDATOR.iter_errors(a), key=str)
