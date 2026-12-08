"""The ``regulators`` section and the hot-loop extensions: schema, linter, tokens, limits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from intent_support import board, doc, entry, fake_rules
from jsonschema import Draft202012Validator

from copperlint.intent.entries import entry_tokens
from copperlint.intent.lint import CheckContext, check

STATIC, PLACEMENT = board()
SCHEMA = json.loads(
    (Path(__file__).resolve().parents[3] / "schemas" / "intent.schema.json").read_text("utf-8")
)
VALIDATOR = Draft202012Validator(SCHEMA)


def schema_errors(d: dict[str, Any]) -> list[str]:
    return sorted(e.message for e in VALIDATOR.iter_errors(d))


def with_section(name: str, *entries: dict[str, Any]) -> dict[str, Any]:
    d = doc()
    d[name] = list(entries)
    return d


def ctx() -> CheckContext:
    return CheckContext(static=STATIC, placement=PLACEMENT, rules=fake_rules())


GOOD = entry(
    "REG1",
    ic="U_MCU",
    topology="buck",
    switch_nets=["SIG"],
    inductor="R_ONE",
    output_net="VCC",
    output_caps=["C_DEC"],
    divider=["R_ONE"],
    feedback_pin="U_MCU.1",
    fb_max_length_mm=8,
    sw_min_clearance_mm=1.5,
    input_net="VCC",
    input_caps=["C_DEC"],
    fb_max_tap_mm=12,
    cin_order_tol_mm=0.4,
    fb_node_max_spread_mm=4,
    fb_node_max_copper_mm=15,
    fb_node_max_pour_mm2=0.5,
)


def test_good_entry_passes_schema_and_linter() -> None:
    d = with_section("regulators", GOOD)
    assert schema_errors(d) == []
    assert [f for f in check(d, ctx()) if f.severity == "error"] == []


def test_ic_and_switch_nets_are_required_and_keys_are_closed() -> None:
    bad = dict(GOOD)
    del bad["switch_nets"]
    assert schema_errors(with_section("regulators", bad))
    assert schema_errors(with_section("regulators", {**GOOD, "colour": "red"}))
    assert schema_errors(with_section("regulators", {**GOOD, "topology": "linear"}))


def test_linter_names_unknown_nets() -> None:
    d = with_section("regulators", {**GOOD, "switch_nets": ["NOPE"], "feedback_net": "ALSO_NOPE"})
    found = {(f.code, f.path) for f in check(d, ctx())}
    assert ("unknown-net", "regulators[0].switch_nets[0]") in found
    assert ("unknown-net", "regulators[0].feedback_net") in found


def test_tokens_are_found() -> None:
    toks = {t for _, t, _ in entry_tokens("regulators", GOOD)}
    assert toks == {"U_MCU", "R_ONE", "C_DEC"}


def test_hot_loop_kind_and_loop_limits() -> None:
    loop = entry(
        "HL1",
        pins=["U_MCU.1", "R_ONE.1", "C_DEC.1"],
        kind="gate",
        params={"max_vias": 1, "max_uncovered_ratio": 0.2},
    )
    assert schema_errors(with_section("hot_loops", loop)) == []
    assert schema_errors(with_section("hot_loops", {**loop, "kind": "weird"}))


def test_example_document_has_regulators() -> None:
    import yaml

    text = (Path(__file__).resolve().parents[3] / "schemas" / "examples" / "intent.example.yaml").read_text(
        "utf-8"
    )
    assert yaml.safe_load(text)["regulators"]


# ---- power_stages (gate drive of a discrete stage)

STAGE = entry(
    "PS1",
    driver="U_MCU",
    gates=[{"driver_pin": "U_MCU.1", "gate_pin": "R_ONE.1", "resistor": "C_DEC"}],
    gate_max_length_mm=10,
    gate_max_vias=1,
    gate_min_width_mm=0.25,
)


def test_power_stage_passes_schema_and_linter_and_has_tokens() -> None:
    d = with_section("power_stages", STAGE)
    assert schema_errors(d) == []
    assert [f for f in check(d, ctx()) if f.severity == "error"] == []
    assert {t for _, t, _ in entry_tokens("power_stages", STAGE)} == {"U_MCU", "R_ONE", "C_DEC"}


def test_power_stage_needs_a_driver_and_a_gate_and_keys_are_closed() -> None:
    bad = dict(STAGE)
    del bad["gates"]
    assert schema_errors(with_section("power_stages", bad))
    assert schema_errors(with_section("power_stages", {**STAGE, "gates": []}))
    assert schema_errors(with_section("power_stages", {**STAGE, "colour": "red"}))
    gate = {"driver_pin": "U_MCU.1", "gate_pin": "R_ONE.1", "extra": 1}
    assert schema_errors(with_section("power_stages", {**STAGE, "gates": [gate]}))
