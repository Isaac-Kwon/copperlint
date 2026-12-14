"""Decoupling targets drafted from the netlist, and the placer's warning about capacitors out of reach."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from board_support import board, part
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.placing import _decap_warnings  # pyright: ignore[reportPrivateUsage]
from copperlint.rules.engine import lint
from copperlint.tools.label_miner import mine_board

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8")),
    format_checker=FormatChecker(),
)
IC_PADS = [("1", "VDD", "+3V3", "power_in"), ("2", "GND", "GND", "power_in"), ("3", "IO", "/IO")]
CAP = [("1", "", "+3V3"), ("2", "", "GND")]


def far_cap_board(*extra: str) -> str:
    """One IC and one capacitor of its rail, far outside the decoupling reach."""
    return board(
        part("U1", 10, 10, IC_PADS, value="MCU"),
        part("C1", 60, 40, CAP, value="100n", lib="Capacitor_SMD:C_0603"),
        *extra,
    )


def lint_body_of(text: str, intent: dict[str, Any]) -> dict[str, Any]:
    rr = parse_board(text)
    facts = extract_facts(rr.static, rr.routing, intent, {})
    return lint(rr.static, rr.placement, rr.routing, intent, {}, default_ruleset(), facts=facts)["body"]


def test_sole_ic_on_the_rail_is_proposed_as_target() -> None:
    doc = mine_board("t", far_cap_board(), mixed=True).doc
    (entry,) = doc["proximity_rules"]
    assert entry["rule"] == "PROX-DECAP" and entry["status"] == "proposed"
    assert (entry["component"], entry["target"]) == ("C1", {"ref": "U1"})
    assert not list(VALIDATOR.iter_errors(doc))
    assert "proximity_rules" not in mine_board("t", far_cap_board()).doc


def test_two_ics_on_one_sheet_are_not_guessed() -> None:
    text = far_cap_board(part("U2", 30, 10, IC_PADS, value="MCU"))
    assert "proximity_rules" not in mine_board("t", text, mixed=True).doc


def test_a_capacitor_with_an_approved_target_gets_no_second_entry() -> None:
    intent = mine_board("t", far_cap_board(), mixed=True).doc
    intent["proximity_rules"][0]["status"] = "approved"
    assert "proximity_rules" not in mine_board("t", far_cap_board(), mixed=True, intent=intent).doc


def test_an_approved_proposal_makes_the_far_capacitor_a_finding() -> None:
    doc = mine_board("t", far_cap_board(), mixed=True).doc
    intent = {k: doc[k] for k in ("schema", "project", "components", "proximity_rules")}
    before = lint_body_of(far_cap_board(), intent)
    assert not [v for v in before["violations"] if v["rule"] == "PROX-DECAP-HOME"]
    intent["proximity_rules"][0]["status"] = "approved"
    after = lint_body_of(far_cap_board(), intent)
    assert [v for v in after["violations"] if v["rule"] == "PROX-DECAP-HOME"]


def test_warning_names_the_capacitors_out_of_reach() -> None:
    (warning,) = _decap_warnings(lint_body_of(far_cap_board(), {}))
    assert "C1" in warning
    near = board(
        part("U1", 10, 10, IC_PADS, value="MCU"),
        part("C1", 10, 13, CAP, value="100n", lib="Capacitor_SMD:C_0603"),
    )
    assert _decap_warnings(lint_body_of(near, {})) == ()
