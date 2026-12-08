"""Regulator proposer: a buck stage with and without pin names, and what it refuses to guess."""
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
RES = "Resistor_SMD:R_0603"
IND = "Inductor_SMD:L_1210"


def propose(text: str) -> Any:
    rr = parse_board(text)
    return propose_mixed(
        rr.static, rr.routing, extract_facts(rr.static, rr.routing, None, {}), placement=rr.placement
    )


def buck(named: bool = True, ferrite: bool = False) -> str:
    fn = (lambda n: n) if named else (lambda n: "")
    return board(
        part(
            "U1",
            20,
            20,
            [
                ("1", fn("SW"), "/SW"),
                ("2", fn("VIN"), "+12V"),
                ("3", fn("GND"), "GND"),
                ("4", fn("FB"), "/FB"),
                ("5", fn("EN"), "+12V"),
                ("6", fn("BST"), "/BST"),
            ],
            value="MP2315",
        ),
        part(
            "L1",
            30,
            20,
            [("1", "", "/SW"), ("2", "", "+3V3")],
            value="BLM18 600R@100MHz" if ferrite else "4.7u",
            lib=IND,
        ),
        part("R1", 36, 14, [("1", "", "+3V3"), ("2", "", "/FB")], value="31.6k", lib=RES),
        part("R2", 36, 24, [("1", "", "/FB"), ("2", "", "GND")], value="10k", lib=RES),
        part("C1", 40, 20, [("1", "", "+3V3"), ("2", "", "GND")], value="22u", lib=CAP),
        part("C2", 44, 20, [("1", "", "+3V3"), ("2", "", "GND")], value="22u", lib=CAP),
        part("C3", 14, 20, [("1", "", "+12V"), ("2", "", "GND")], value="10u", lib=CAP),
        part("J1", 2, 20, [("1", "", "+12V"), ("2", "", "GND")], value="Conn", lib="Connector:Conn_01x02"),
    )


def test_buck_stage_is_read_with_evidence() -> None:
    p = propose(buck())
    (e,) = p.sections["regulators"]
    assert (e["ic"], e["switch_nets"], e["inductor"], e["output_net"]) == ("U1", ["/SW"], "L1", "+3V3")
    assert (e["feedback_net"], e["feedback_pin"], e["divider"]) == ("/FB", "U1.4", ["R1", "R2"])
    assert e["output_caps"] == ["C1", "C2"] and e["input_net"] == "+12V"
    assert e["status"] == "proposed" and e["provenance"]["by"] == "auto"
    assert "named like a switch pin" in e["provenance"]["evidence"]
    for k in ("topology", "fsw_khz", "fb_max_length_mm", "sw_min_clearance_mm"):
        assert k not in e
    doc = p.document()
    assert sorted(x.message for x in VALIDATOR.iter_errors(doc)) == []


def test_unnamed_pins_give_the_same_stage_when_unambiguous() -> None:
    (e,) = propose(buck(named=False)).sections["regulators"]
    assert (e["ic"], e["switch_nets"], e["feedback_net"]) == ("U1", ["/SW"], "/FB")
    assert "pin names absent" in e["provenance"]["evidence"]
    assert "input_net" not in e


def test_ferrite_bead_is_no_regulator() -> None:
    assert propose(buck(ferrite=True)).sections["regulators"] == []


def test_deterministic() -> None:
    assert propose(buck()).sections == propose(buck()).sections


def test_board_without_inductors_has_none() -> None:
    assert (
        propose(
            board(part("U1", 20, 20, [("1", "", "A"), ("2", "", "B"), ("3", "", "C"), ("4", "", "D")]))
        ).sections["regulators"]
        == []
    )


def test_boost_output_is_found_behind_the_diode() -> None:
    text = board(
        part(
            "U1",
            20,
            20,
            [
                ("1", "SW", "/SW"),
                ("2", "GND", "GND"),
                ("3", "FB", "/FB"),
                ("4", "EN", "+5V"),
                ("5", "VIN", "+5V"),
            ],
            value="LMR62014",
        ),
        part("L1", 30, 20, [("1", "", "+5V"), ("2", "", "/SW")], value="10u", lib=IND),
        part("D1", 34, 20, [("1", "", "/SW"), ("2", "", "+12V")], value="SS14", lib="Diode_SMD:D_SMA"),
        part("R1", 38, 14, [("1", "", "+12V"), ("2", "", "/FB")], value="100k", lib=RES),
        part("R2", 38, 24, [("1", "", "/FB"), ("2", "", "GND")], value="10k", lib=RES),
        part("C1", 42, 20, [("1", "", "+12V"), ("2", "", "GND")], value="10u", lib=CAP),
    )
    (e,) = propose(text).sections["regulators"]
    assert (e["ic"], e["switch_nets"], e["output_net"], e["feedback_pin"]) == ("U1", ["/SW"], "+12V", "U1.3")
    assert "behind diode D1" in e["provenance"]["evidence"]


def test_inductor_between_two_switch_pins_has_no_output_side() -> None:
    text = board(
        part(
            "U1",
            20,
            20,
            [
                ("1", "LX1", "/A"),
                ("2", "LX2", "/B"),
                ("3", "VIN", "VBAT"),
                ("4", "VOUT", "+3V3"),
                ("5", "GND", "GND"),
            ],
            value="TPS63900",
        ),
        part("L1", 30, 20, [("1", "", "/A"), ("2", "", "/B")], value="2.2u", lib=IND),
    )
    (e,) = propose(text).sections["regulators"]
    assert e["switch_nets"] == ["/A", "/B"] and "output_net" not in e
