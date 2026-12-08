"""The mixed-signal intent sections: schema, token and net checks of the linter, merge and approval kinds."""

from __future__ import annotations

from typing import Any

from intent_support import clone, doc, entry, fake_rules
from test_intent_lint import PLACEMENT, STATIC, codes, ctx

from copperlint.intent.entries import ENTRY_KINDS, entry_tokens
from copperlint.intent.lint import check


def mixed(d: dict[str, Any]) -> dict[str, Any]:
    d = clone(d)
    d["data_converters"] = [
        entry(
            "ADC1",
            part="U_MCU",
            analog_pins=["U_MCU.1"],
            digital_pins=["U_MCU.3"],
            ground_pin_policy="all_to_analog",
            analog_ground_nets=["GND"],
        )
    ]
    d["references"] = [entry("REF1", part="J_IN", output_pin="J_IN.1", load_pins=["U_MCU.1"], caps=["C_DEC"])]
    d["ground_domains"] = [
        entry(
            "GD1",
            domains=[{"name": "a", "role": "analog", "nets": ["GND"]}, {"name": "b", "nets": ["VCC"]}],
            bridge={"parts": ["C_DEC"], "kind": "any"},
            star_point="U_MCU.2",
            sense_pins=["U_MCU.2"],
            return_pins=["J_IN.2"],
        )
    ]
    return d


def test_sections_are_entry_kinds_and_clean() -> None:
    for k in ("data_converters", "references", "ground_domains"):
        assert k in ENTRY_KINDS
    errors = [f for f in check(mixed(doc()), ctx()) if f.severity == "error"]
    assert errors == [], errors


def test_tokens_of_the_new_sections_are_found() -> None:
    d = mixed(doc())
    toks = {(loc, t, p) for loc, t, p in entry_tokens("references", d["references"][0])}
    assert ("output_pin", "J_IN", "1") in toks and ("caps[0]", "C_DEC", None) in toks
    toks = {(loc, t, p) for loc, t, p in entry_tokens("ground_domains", d["ground_domains"][0])}
    assert ("star_point", "U_MCU", "2") in toks and ("bridge.parts[0]", "C_DEC", None) in toks


def test_unknown_part_pin_and_net_are_reported() -> None:
    d = mixed(doc())
    d["data_converters"][0]["part"] = "NOPE"
    d["references"][0]["load_pins"] = ["U_MCU.99"]
    d["ground_domains"][0]["domains"][1]["nets"] = ["NO_SUCH_NET"]
    c = codes(check(d, ctx()))
    assert "unknown-name" in c and "unknown-pin" in c and "unknown-net" in c


def test_a_net_in_two_domains_is_an_error_and_a_bridge_part_must_touch_two_domains() -> None:
    d = mixed(doc())
    d["ground_domains"][0]["domains"][1]["nets"] = ["GND"]
    assert "net-in-two-domains" in codes(check(d, ctx()), "error")
    d = mixed(doc())
    d["ground_domains"][0]["bridge"]["parts"] = ["R_ONE"]
    assert "bridge-part-not-between-domains" in codes(check(d, ctx()), "warning")


def test_fake_rules_helper_is_importable() -> None:
    assert fake_rules() is not None and STATIC is not None and PLACEMENT is not None
