"""Mixed-signal proposer: converters, references and ground domains from facts on small synthetic boards."""
# ruff: noqa: E501

from __future__ import annotations

import json
import zlib
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.tools.label_miner import dump_yaml, mine_board
from copperlint.tools.mixed_proposer import SECTIONS, propose_mixed

ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8")),
    format_checker=FormatChecker(),
)
OUTLINE = '(gr_rect (start 0 0) (end 60 40) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts") (uuid "e1"))\n'


def part(
    ref: str,
    x: float,
    y: float,
    pads: list[tuple[str, str, str]],
    *,
    value: str = "x",
    lib: str = "Lib:Part",
    extra: str = "",
) -> str:
    """``pads``: (number, pin function or "", net or "")."""
    out = ""
    for i, (num, fn, net) in enumerate(pads):
        f = f'(pinfunction "{fn}")' if fn else ""
        n = f'(net "{net}")' if net else ""
        out += f'(pad "{num}" smd rect (at {i * 1.5} 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask") {f} {n} (uuid "{ref}-p{num}"))\n'
    return f"""(footprint "{lib}" (layer "F.Cu") (uuid "00000000-0000-0000-0000-{zlib.crc32(ref.encode()):012d}")
 (at {x} {y})
 (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))
 (property "Value" "{value}" (at 0 0 0) (layer "F.Fab"))
 {extra}
 (attr smd)
 {out}
 (fp_rect (start -1 -1) (end 12 1) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "{ref}-c"))
)
"""


def board(*parts: str) -> str:
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n(setup)\n' + OUTLINE + "".join(parts) + ")\n"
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
    assert "ground_pin_policy" not in conv  # the data sheet decides, never the proposer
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
        for e in doc[s]:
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
