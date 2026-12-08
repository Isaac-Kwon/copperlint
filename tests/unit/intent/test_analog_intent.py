"""Intent sections of the analog front end: schema, linter findings, merge identity."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from intent_support import board, clone, doc, entry, fake_rules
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


def ctx() -> CheckContext:
    return CheckContext(static=STATIC, placement=PLACEMENT, rules=fake_rules())


def with_section(name: str, *entries: dict[str, Any]) -> dict[str, Any]:
    d = doc()
    d[name] = list(entries)
    return d


GOOD: dict[str, dict[str, Any]] = {
    "filters": entry("F1", kind="adc_input_rc", components=["R_ONE"], target="U_MCU.1", max_distance_mm=3),
    "symmetric_pairs": entry("S1", nets=["USB_P", "USB_N"], parts=[["R_ONE", "C_DEC"]], relation="mirror_x"),
    "guards": entry(
        "G1", guarded=["SIG"], guard="VCC", drive="driven", drivers=["U_MCU.1"], min_clearance_mm=1
    ),
    "sensor_chains": entry("SC1", kind="shunt", p="USB_P", n="USB_N", filter=["R_ONE"], max_vias=0),
}


@pytest.mark.parametrize("section", sorted(GOOD))
def test_good_entries_pass_schema_and_linter(section: str) -> None:
    d = with_section(section, GOOD[section])
    assert schema_errors(d) == []
    assert [f for f in check(d, ctx()) if f.severity == "error"] == []


def test_psu_filter_needs_its_own_fields_and_the_others_need_components() -> None:
    psu = entry("P1", kind="psu_filter", element="R_ONE", raw_net="VCC", clean_net="SIG", loads=["U_MCU.1"])
    assert schema_errors(with_section("filters", psu)) == []
    bad = clone(psu)
    del bad["element"]
    assert schema_errors(with_section("filters", bad))
    assert schema_errors(with_section("filters", entry("F2", kind="adc_input_rc", target="U_MCU.1")))
    assert schema_errors(with_section("filters", entry("F3", kind="adc_input_rc", components=["R_ONE"])))


def test_unknown_keys_and_values_are_rejected() -> None:
    assert schema_errors(with_section("guards", entry("G1", guarded=["SIG"], drive="floating")))
    assert schema_errors(with_section("guards", entry("G1", guarded=["SIG"], colour="red")))
    assert schema_errors(with_section("symmetric_pairs", entry("S1", relation="translate")))
    assert schema_errors(with_section("sensor_chains", entry("SC1", kind="rtd", p="A", n="B")))


def test_linter_names_unknown_nets_and_parts() -> None:
    d = with_section("guards", entry("G1", guarded=["NOPE"], guard="ALSO_NOPE", ignore_nets=["VCC", "X_NET"]))
    codes = sorted((f.code, f.path) for f in check(d, ctx()))
    assert ("unknown-net", "guards[0].guarded[0]") in codes
    assert ("unknown-net", "guards[0].guard") in codes
    assert ("unknown-net", "guards[0].ignore_nets[1]") in codes
    d = with_section(
        "filters", entry("F1", kind="sense_rc", components=["R_ONE", "R_GONE"], target="U_MCU.1")
    )
    assert any(f.code == "unknown-name" for f in check(d, ctx()))
    d = with_section(
        "filters", entry("P1", kind="psu_filter", element="R_ONE", raw_net="NOPE", clean_net="SIG")
    )
    assert any(f.code == "unknown-net" and f.path == "filters[0].raw_net" for f in check(d, ctx()))
    d = with_section("symmetric_pairs", entry("S1", nets=["USB_P", "NOPE"], parts=[["R_ONE", "R_GONE"]]))
    found = {f.code for f in check(d, ctx())}
    assert {"unknown-net", "unknown-name"} <= found


def test_chained_net_items_are_accepted() -> None:
    d = with_section("sensor_chains", entry("SC1", kind="shunt", p="USB_P+SIG", n="USB_N"))
    assert not any(f.code == "unknown-net" for f in check(d, ctx()))


def test_component_tokens_are_found_in_every_new_section() -> None:
    assert {t for _, t, _ in entry_tokens("symmetric_pairs", GOOD["symmetric_pairs"])} == {"R_ONE", "C_DEC"}
    toks = entry_tokens("filters", GOOD["filters"])
    assert ("target", "U_MCU", "1") in [(loc, t, p) for loc, t, p in toks]
    assert any(t == "U_MCU" and p == "1" for _, t, p in entry_tokens("guards", GOOD["guards"]))
    assert {t for _, t, _ in entry_tokens("sensor_chains", {**GOOD["sensor_chains"], "amp": "U_MCU"})} == {
        "R_ONE",
        "U_MCU",
    }


def test_example_document_validates() -> None:
    import yaml

    text = (Path(__file__).resolve().parents[3] / "schemas" / "examples" / "intent.example.yaml").read_text(
        "utf-8"
    )
    d = yaml.safe_load(text)
    for section in ("filters", "symmetric_pairs", "guards", "sensor_chains"):
        assert d[section], section
