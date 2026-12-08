"""Mixed-signal proposer: converters, references and ground domains from facts on small synthetic boards."""
# ruff: noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from board_support import board, part
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.tools.label_miner import dump_yaml, mine_board
from copperlint.tools.mixed_proposer import SECTIONS, propose_mixed
from copperlint.tools.sch_pins import PinDef

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8")),
    format_checker=FormatChecker(),
)
ADC_PADS = [
    ("1", "AIN0", "/AIN0"),
    ("2", "AIN1", "/AIN1"),
    ("3", "REFP", "/VREF"),
    ("4", "AGND", "GNDA"),
    ("5", "DGND", "GNDD"),
    ("6", "SCLK", "/SCLK"),
    ("7", "DOUT", "/DOUT"),
    ("8", "~{CS}", "/CS"),
    ("9", "CLKIN", "/MCLK"),
    ("10", "AVDD", "+5V"),
]


def decaps() -> str:
    """A capacitor on each ground net: a net with pads on fewer than three parts is not a domain."""
    return part(
        "C7", 40, 5, [("1", "", "+5V"), ("2", "", "GNDA")], value="1u", lib="Capacitor_SMD:C_0603"
    ) + part("C8", 44, 5, [("1", "", "+5V"), ("2", "", "GNDD")], value="1u", lib="Capacitor_SMD:C_0603")


def propose(text: str) -> Any:
    rr = parse_board(text)
    return propose_mixed(rr.static, rr.routing, extract_facts(rr.static, rr.routing, None, {}))


def full_board() -> str:
    return board(
        part("U1", 10, 10, ADC_PADS, value="ADS1115"),
        part(
            "U2",
            30,
            10,
            [("1", "", "+5V"), ("2", "", "/VREF"), ("3", "", "GNDA"), ("4", "", "GNDA")],
            value="REF5025",
        ),
        part("C1", 14, 20, [("1", "", "/VREF"), ("2", "", "GNDA")], value="10u", lib="Capacitor_SMD:C_0603"),
        part("C2", 18, 20, [("1", "", "+5V"), ("2", "", "GNDD")], value="100n", lib="Capacitor_SMD:C_0603"),
        part(
            "FB1", 40, 30, [("1", "", "GNDA"), ("2", "", "GNDD")], value="Ferrite", lib="Inductor_SMD:L_0603"
        ),
    )


def test_converter_pins_from_pin_functions() -> None:
    sec = propose(full_board()).sections
    (conv,) = sec["data_converters"]
    assert conv["part"] == "U1" and conv["kind"] == "adc"
    assert conv["analog_pins"] == ["U1.1", "U1.2"]
    assert conv["reference_pins"] == ["U1.3"]
    assert conv["digital_pins"] == ["U1.6", "U1.7", "U1.8"]
    assert conv["clock_pins"] == ["U1.9"]
    assert conv["analog_ground_nets"] == ["GNDA"] and conv["digital_ground_nets"] == ["GNDD"]
    # vendor default (TI part), proposed only, with the evidence that says so
    assert conv["ground_pin_policy"] == "split" and conv["status"] == "proposed"
    assert (
        "vendor guidance" in conv["provenance"]["evidence"]
        and "confirm in the data sheet" in conv["provenance"]["evidence"]
    )
    assert "ground_pins" not in conv  # pin functions already say which pins are grounds


def test_reference_ic_with_caps_and_load() -> None:
    (ref,) = propose(full_board()).sections["references"]
    assert ref["part"] == "U2" and ref["output_pin"] == "U2.2"
    assert ref["ground_pin"] == "U2.3"
    assert ref["load_pins"] == ["U1.3"]
    assert ref["caps"] == ["C1"]  # the decoupling capacitor to ground, not the one on +5V
    assert ref["return_pin"] == "U1.4"


def test_ground_domains_bridge_and_star_point() -> None:
    (gd,) = propose(full_board()).sections["ground_domains"]
    doms = {d["name"]: d for d in gd["domains"]}
    assert doms["analog"]["nets"] == ["GNDA"] and doms["analog"]["role"] == "analog"
    assert doms["digital"]["nets"] == ["GNDD"] and doms["digital"]["role"] == "digital"
    assert gd["bridge"] == {"parts": ["FB1"], "kind": "ferrite"}
    assert gd["star_point"] == "U1"  # its AGND and DGND pins sit in the two domains
    assert gd["sense_pins"] == ["U1.4"]


def test_everything_is_proposed_with_evidence_and_schema_valid() -> None:
    prop = propose(full_board())
    doc = prop.document("t")
    assert not sorted(VALIDATOR.iter_errors(doc), key=str)
    for s in SECTIONS:
        for e in doc.get(s, []):
            assert e["status"] == "proposed"
            assert e["provenance"]["by"] == "auto" and e["provenance"]["evidence"]


def test_capacitor_between_grounds_is_not_a_bridge() -> None:
    text = board(
        part("U1", 10, 10, ADC_PADS, value="ADS1115"),
        part("C9", 20, 20, [("1", "", "GNDA"), ("2", "", "GNDD")], value="100n", lib="Capacitor_SMD:C_0603"),
        part("R9", 30, 20, [("1", "", "GNDA"), ("2", "", "GNDD")], value="10k", lib="Resistor_SMD:R_0603"),
    )
    (gd,) = propose(text).sections["ground_domains"]
    assert "bridge" not in gd


def test_zero_ohm_and_net_tie_kinds() -> None:
    zero = board(
        part("U1", 10, 10, ADC_PADS, value="ADS1115"),
        part("R9", 30, 20, [("1", "", "GNDA"), ("2", "", "GNDD")], value="0R", lib="Resistor_SMD:R_0603"),
        decaps(),
    )
    assert propose(zero).sections["ground_domains"][0]["bridge"]["kind"] == "zero_ohm"
    tie = board(
        part("U1", 10, 10, ADC_PADS, value="ADS1115"),
        part(
            "NT1",
            30,
            20,
            [("1", "", "GNDA"), ("2", "", "GNDD")],
            value="NetTie",
            lib="NetTie:NetTie-2_SMD_Pad0.5mm",
        ),
        decaps(),
    )
    assert propose(tie).sections["ground_domains"][0]["bridge"] == {"parts": ["NT1"], "kind": "net_tie"}


def test_single_ground_net_proposes_no_domains() -> None:
    text = board(
        part("U1", 10, 10, [(n, f, "GND" if "GND" in f else net) for n, f, net in ADC_PADS], value="ADS1115"),
        part("C1", 20, 20, [("1", "", "+5V"), ("2", "", "GND")], value="1u", lib="Capacitor_SMD:C_0603"),
    )
    sec = propose(text).sections
    assert sec["data_converters"] and not sec["ground_domains"]


def test_non_converter_ic_is_not_proposed() -> None:
    text = board(
        part("U1", 10, 10, ADC_PADS, value="TPS62130"), part("U2", 30, 10, ADC_PADS, value="OPA2376")
    )
    assert not propose(text).sections["data_converters"]


def test_pins_without_pin_functions_use_net_names_and_series_passives() -> None:
    pads = [
        ("1", "", "Net-(R1-Pad2)"),
        ("2", "", "/SCLK"),
        ("3", "", "/VREF"),
        ("4", "", "GND"),
        ("5", "", "/DOUT"),
        ("6", "", "Net-(C5-Pad1)"),
        ("7", "", "/CS"),
        ("8", "", "+3V3"),
    ]
    text = board(
        part("U1", 10, 10, pads, value="AD7794"),
        part(
            "R1",
            20,
            10,
            [("1", "", "/AIN1"), ("2", "", "Net-(R1-Pad2)")],
            value="1k",
            lib="Resistor_SMD:R_0603",
        ),
        part(
            "C5",
            25,
            10,
            [("1", "", "Net-(C5-Pad1)"), ("2", "", "/AIN2")],
            value="1n",
            lib="Capacitor_SMD:C_0603",
        ),
    )
    (conv,) = propose(text).sections["data_converters"]
    assert conv["analog_pins"] == ["U1.1", "U1.6"]
    assert conv["reference_pins"] == ["U1.3"]
    assert conv["digital_pins"] == ["U1.2", "U1.5", "U1.7"]
    assert conv["ground_pins"] == ["U1.4"]  # no pin function, so the pad on the ground net is named


def test_codec_recognised_by_pin_names_when_the_value_is_blank() -> None:
    pads = [
        ("1", "MCLK", "/MCLK"),
        ("2", "BCLK", "/BCLK"),
        ("3", "DIN", "/DIN"),
        ("4", "DOUT", "/DOUT"),
        ("5", "MIC1LP/LINE1LP", "/MIC"),
        ("6", "MIC1LM/LINE1LM", "/MICN"),
        ("7", "HPLOUT", "/HPL"),
        ("8", "HPROUT", "/HPR"),
        ("9", "AVSS1", "GND"),
    ]
    (conv,) = propose(board(part("U1", 10, 10, pads, value="~"))).sections["data_converters"]
    assert conv["kind"] == "codec"
    assert conv["analog_pins"] == ["U1.5", "U1.6", "U1.7", "U1.8"]


def test_deterministic_and_miner_hook() -> None:
    text = full_board()
    a = yaml.safe_dump(propose(text).document("t"), sort_keys=True)
    assert a == yaml.safe_dump(propose(text).document("t"), sort_keys=True)
    plain = mine_board("t", text)
    assert "data_converters" not in plain.doc  # off by default: existing drafts stay as they were
    res = mine_board("t", text, mixed=True)
    assert not sorted(VALIDATOR.iter_errors(res.doc), key=str)
    assert res.summary["counts"]["data_converters"] == 1
    assert dump_yaml(res.doc) == dump_yaml(mine_board("t", text, mixed=True).doc)
    assert res.doc["components"]["U1"]["ref"] == "U1"  # alias table shared with the other sections


def test_board_without_converters_gives_empty_sections() -> None:
    text = board(part("R1", 10, 10, [("1", "", "A"), ("2", "", "B")], value="1k", lib="Resistor_SMD:R_0603"))
    prop = propose(text)
    assert all(not v for v in prop.sections.values())
    assert prop.document("t").get("data_converters") is None


def test_vendor_ground_policy_is_a_proposal_per_vendor() -> None:
    def policy(value: str) -> tuple[str | None, str]:
        (conv,) = propose(board(part("U1", 10, 10, ADC_PADS, value=value), decaps())).sections[
            "data_converters"
        ]
        return conv.get("ground_pin_policy"), conv["provenance"]["evidence"]

    assert policy("AD7794BRUZ")[0] == "all_to_analog"
    assert policy("ADS1262")[0] == "split"
    none, ev = policy("MCP3208")
    assert none is None and "the data sheet decides" in ev
    # a proposal, never an approval
    (conv,) = propose(board(part("U1", 10, 10, ADC_PADS, value="AD7794"), decaps())).sections[
        "data_converters"
    ]
    assert conv["status"] == "proposed" and conv["provenance"]["by"] == "auto"


def test_supply_pins_and_internal_reference_output_are_not_signal_pins() -> None:
    pads = [
        ("1", "AIN0", "/AIN0"),
        ("2", "AIN1", "/AIN1"),
        ("3", "HPVDD", "/AVDD"),
        ("4", "AVSS", "-12V"),
        ("5", "REFOUT", "/REFOUT"),
        ("6", "SCLK", "/SCLK"),
        ("7", "DOUT", "/DOUT"),
        ("8", "~{CS}", "/CS"),
        ("9", "AGND", "GNDA"),
        ("10", "SIG_GND", "GNDA"),
    ]
    text = board(
        part("U1", 10, 10, pads, value="ADS1115"),
        part("C1", 20, 20, [("1", "", "/AVDD"), ("2", "", "GNDA")], value="1u", lib="Capacitor_SMD:C_0603"),
        part("C2", 24, 20, [("1", "", "/REFOUT"), ("2", "", "GNDA")], value="1u", lib="Capacitor_SMD:C_0603"),
        part("C3", 28, 20, [("1", "", "-12V"), ("2", "", "GNDA")], value="1u", lib="Capacitor_SMD:C_0603"),
    )
    (conv,) = propose(text).sections["data_converters"]
    assert conv["analog_pins"] == ["U1.1", "U1.2"]  # HPVDD is a supply, not an analog signal
    assert "reference_pins" not in conv  # REFOUT drives the reference net, it is no load on it
    # SIG_GND is a ground the rules' own pin-function match would not find: listed explicitly
    assert conv["ground_pins"] == ["U1.9", "U1.10"]


def test_pin_names_from_the_schematic_fill_pads_without_pin_functions() -> None:
    # nets that say nothing about the pin: only the schematic symbol knows what each pin is
    pads = [(n, "", f"/N{n}") for n, _f, _net in ADC_PADS]
    pads[3], pads[4], pads[9] = ("4", "", "GNDA"), ("5", "", "GNDD"), ("10", "", "+5V")
    rr = parse_board(board(part("U1", 10, 10, pads, value="ADS1115"), decaps()))
    names = {
        fp.key: {n: PinDef(f, "unspecified") for n, f, _net in ADC_PADS}
        for fp in rr.static.footprints
        if fp.ref == "U1"
    }
    facts = extract_facts(rr.static, rr.routing, None, {})
    bare = propose_mixed(rr.static, rr.routing, facts)
    named = propose_mixed(rr.static, rr.routing, facts, pin_names=names)
    assert not bare.sections["data_converters"][0].get("analog_pins")
    (conv,) = named.sections["data_converters"]
    assert conv["analog_pins"] == ["U1.1", "U1.2"] and conv["reference_pins"] == ["U1.3"]
    assert conv["digital_pins"] == ["U1.6", "U1.7", "U1.8"]
    assert "pin names read from the schematic symbol" in conv["provenance"]["evidence"]
    assert named.summary["pin_names_from_schematic"] == 1 and bare.summary["pin_names_from_schematic"] == 0
    # a pad's own pin function wins over the schematic name
    own = [(n, "SCLK" if n == "1" else "", net) for n, _f, net in pads]
    rr2 = parse_board(board(part("U1", 10, 10, own, value="ADS1115"), decaps()))
    names2 = {fp.key: names[next(iter(names))] for fp in rr2.static.footprints if fp.ref == "U1"}
    facts2 = extract_facts(rr2.static, rr2.routing, None, {})
    (conv2,) = propose_mixed(rr2.static, rr2.routing, facts2, pin_names=names2).sections["data_converters"]
    assert "U1.1" in conv2["digital_pins"] and "U1.1" not in conv2.get("analog_pins", [])


# --------------------------------------------------------------------------- internal references

DAC_PADS = [
    ("1", "VOUTA", "/OUTA"),
    ("2", "VOUTB", "/OUTB"),
    ("3", "REFOUT", "/REFOUT"),
    ("4", "AGND", "GNDA"),
    ("5", "DGND", "GNDD"),
    ("6", "SCLK", "/SCLK"),
    ("7", "SDIN", "/SDIN"),
    ("8", "~{SYNC}", "/SYNC"),
    ("9", "LDAC", "/LDAC"),
    ("10", "AVDD", "+5V"),
]


def dac_board(refout_cap: bool = True, extra: str = "") -> str:
    parts = [
        part("U1", 10, 10, DAC_PADS, value="AD5764"),
        part("C7", 40, 5, [("1", "", "+5V"), ("2", "", "GNDA")], value="1u", lib="Capacitor_SMD:C_0603"),
        part("C8", 44, 5, [("1", "", "+5V"), ("2", "", "GNDD")], value="1u", lib="Capacitor_SMD:C_0603"),
    ]
    if refout_cap:
        parts.append(
            part(
                "C1",
                14,
                20,
                [("1", "", "/REFOUT"), ("2", "", "GNDA")],
                value="100n",
                lib="Capacitor_SMD:C_0603",
            )
        )
    return board(*parts, extra) if extra else board(*parts)


def test_refout_pin_makes_an_internal_reference_entry() -> None:
    (ref,) = propose(dac_board()).sections["references"]
    assert ref["internal"] is True and ref["part"] == "U1"
    assert ref["output_pin"] == "U1.3" and ref["load_pins"] == ["U1.3"]
    assert ref["caps"] == ["C1"] and ref["status"] == "proposed"
    assert ref["provenance"]["by"] == "auto" and "REFOUT" in ref["provenance"]["evidence"]
    assert not sorted(VALIDATOR.iter_errors(propose(dac_board()).document("t")), key=str)


def test_vmid_pin_is_not_an_internal_reference() -> None:
    # a codec's mid-rail bias pin, bypassed by one capacitor: not a reference output
    pads = [("3", "VMID", "/VMID") if n == "3" else (n, f, net) for n, f, net in ADC_PADS]
    text = board(
        part("U1", 10, 10, pads, value="WM8960"),
        part("C1", 14, 20, [("1", "", "/VMID"), ("2", "", "GNDA")], value="2u2", lib="Capacitor_SMD:C_0603"),
        decaps(),
    )
    assert propose(text).sections["references"] == []


def test_common_mode_names_are_not_internal_references() -> None:
    from copperlint.tools.internal_ref_proposer import MIDRAIL_FN, _is_midrail

    for name in ("VMID", "VCOM", "VCM", "CM", "CMOUT", "VMID_FILT"):
        assert MIDRAIL_FN.match(name), name
    assert _is_midrail(None, "/codec/VMID") and _is_midrail("VCOM", None)
    assert not _is_midrail("REFOUT", "/REFOUT")


def test_refout_without_a_capacitor_is_still_proposed_with_a_note() -> None:
    (ref,) = propose(dac_board(refout_cap=False)).sections["references"]
    assert "caps" not in ref and "no capacitor" in ref["provenance"]["evidence"]


def test_bare_reference_pin_with_only_capacitors_is_internal() -> None:
    pads = [("3", "VREF", "/VREFA") if n == "3" else (n, f, net) for n, f, net in ADC_PADS]
    text = board(
        part("U1", 10, 10, pads, value="ADS1115"),
        part("C1", 14, 20, [("1", "", "/VREFA"), ("2", "", "GNDA")], value="10u", lib="Capacitor_SMD:C_0603"),
        decaps(),
    )
    (ref,) = propose(text).sections["references"]
    assert ref["internal"] is True and ref["output_pin"] == "U1.3" and ref["caps"] == ["C1"]


def test_reference_pin_fed_through_a_resistor_is_not_called_internal() -> None:
    text = board(
        part("U1", 10, 10, ADC_PADS, value="ADS1115"),
        part("R1", 20, 20, [("1", "", "/VREF"), ("2", "", "/VIN")], value="10k", lib="Resistor_SMD:R_0603"),
        part("C1", 14, 20, [("1", "", "/VREF"), ("2", "", "GNDA")], value="10u", lib="Capacitor_SMD:C_0603"),
        decaps(),
    )
    assert propose(text).sections["references"] == []


def test_external_reference_net_is_not_also_internal() -> None:
    refs = propose(full_board()).sections["references"]
    assert [r.get("internal") for r in refs] == [None]


def test_internal_reference_from_schematic_pin_names() -> None:
    # nets say nothing about the pin; only the schematic symbol knows pin 3 is REFOUT
    pads = [(n, "", f"/N{n}") for n, _f, _net in DAC_PADS]
    pads[3], pads[4], pads[9] = ("4", "", "GNDA"), ("5", "", "GNDD"), ("10", "", "+5V")
    text = board(
        part("U1", 10, 10, pads, value="AD5764"),
        part("C1", 14, 20, [("1", "", "/N3"), ("2", "", "GNDA")], value="100n", lib="Capacitor_SMD:C_0603"),
        decaps(),
    )
    rr = parse_board(text)
    facts = extract_facts(rr.static, rr.routing, None, {})
    fp = next(f for f in rr.static.footprints if f.ref == "U1")
    names = {
        fp.key: {n: PinDef(f.replace("~{", "").replace("}", ""), "unspecified") for n, f, _net in DAC_PADS}
    }
    assert propose_mixed(rr.static, rr.routing, facts).sections["references"] == []
    (ref,) = propose_mixed(rr.static, rr.routing, facts, pin_names=names).sections["references"]
    assert ref["internal"] is True and ref["output_pin"] == "U1.3" and ref["caps"] == ["C1"]
