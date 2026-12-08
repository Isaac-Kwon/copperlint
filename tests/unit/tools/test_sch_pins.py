"""Pin names from schematic symbols: KiCad 4/5 cache libraries and schematics, KiCad 6+ embedded symbols."""

# ruff: noqa: E501
from __future__ import annotations

from board_support import board, part

from copperlint.io.kicad_file.reader import parse_board
from copperlint.tools.sch_pins import (
    PinDef,
    parse_legacy_lib,
    parse_legacy_sch,
    parse_new_sch,
    schematic_pin_names,
)

LIB = """EESchema-LIBRARY Version 2.4
#encoding utf-8
#
# Analog_ADC_AD7794
#
DEF Analog_ADC_AD7794 U 0 20 Y Y 1 F N
F0 "U" -600 950 50 H V L CNN
ALIAS AD7795
DRAW
S -600 900 600 -900 0 1 10 f
X SCLK 1 700 -100 100 L 50 50 1 1 I
X AIN1+ 7 -700 800 100 R 50 50 1 1 I
X ~CS 3 700 0 100 L 50 50 1 1 I
X NC 4 600 -800 100 L 50 50 1 1 N N
X ~ 9 0 0 100 L 50 50 1 1 P
X AVDD 21 0 1000 100 D 50 50 1 1 W
ENDDRAW
ENDDEF
#
# End Library
"""

SCH = """EESchema Schematic File Version 4
$Comp
L Analog_ADC:AD7794 U1
U 1 1 607AABC6
P 2750 1500
F 0 "U1" V 2543 1500 50  0000 C CNN
F 1 "AD7794" V 2634 1500 50  0000 C CNN
$EndComp
$Comp
L power:GND #PWR01
U 1 1 6082B181
F 0 "#PWR01" H 8750 700 50  0001 C CNN
$EndComp
$Comp
L Device:R R1
U 1 1 6082B182
F 0 "R1" H 8750 700 50  0001 C CNN
$EndComp
"""


def test_legacy_library_pins_aliases_and_types() -> None:
    libs = parse_legacy_lib(LIB)
    assert set(libs) == {"Analog_ADC_AD7794", "AD7795"}
    pins = libs["Analog_ADC_AD7794"]
    assert pins["1"] == PinDef("SCLK", "input")
    assert pins["7"] == PinDef("AIN1+", "input")
    assert pins["3"].name == "~CS"  # the overbar marker stays as in the file
    assert pins["4"].pin_type == "no_connect"
    assert pins["21"].pin_type == "power_in"
    assert pins["9"] == PinDef("", "passive")  # an unnamed pin keeps its type


def test_legacy_schematic_symbols_skip_power_symbols() -> None:
    syms = parse_legacy_sch(SCH)
    assert [(s.ref, s.lib_id, s.stamp) for s in syms] == [
        ("U1", "Analog_ADC:AD7794", "607AABC6"),
        ("R1", "Device:R", "6082B182"),
    ]


def _board_with_stamp(stamp_path: str | None) -> str:
    extra = f'(path "{stamp_path}")' if stamp_path else ""
    return board(part("U1", 10, 10, [("1", "", "/A"), ("7", "", "/B"), ("3", "", "/C")], extra=extra))


def test_symbols_match_footprints_by_time_stamp_then_reference() -> None:
    by_stamp = parse_board(_board_with_stamp("/00000000-0000-0000-0000-0000607aabc6"))
    got = schematic_pin_names(by_stamp.static.footprints, {"a.sch": SCH}, {"a-cache.lib": LIB})
    (key,) = got
    assert got[key]["7"].name == "AIN1+"
    # no usable path: the reference designator is used when it is unique
    by_ref = parse_board(_board_with_stamp(None))
    assert schematic_pin_names(by_ref.static.footprints, {"a.sch": SCH}, {"a.lib": LIB})
    # a footprint whose symbol is not in the library gets nothing
    assert not schematic_pin_names(by_ref.static.footprints, {"a.sch": SCH}, {})


NEW = """(kicad_sch (version 20250114) (generator "eeschema") (uuid "root")
  (lib_symbols
    (symbol "Lib:ADC" (pin_names (offset 0))
      (symbol "ADC_1_1"
        (pin input line (at 0 0 0) (length 2) (name "~{CLR}" (effects (font (size 1 1)))) (number "3" (effects (font (size 1 1)))))
        (pin power_in line (at 0 0 0) (length 2) (name "AVDD" (effects (font (size 1 1)))) (number "9" (effects (font (size 1 1)))))
        (pin passive line (at 0 0 0) (length 2) (name "~" (effects (font (size 1 1)))) (number "5" (effects (font (size 1 1)))))
      )
    )
    (symbol "Lib:ADC_B" (extends "ADC"))
  )
  (symbol (lib_id "Lib:ADC") (at 10 10 0) (unit 1) (uuid "abcd0000-0000-0000-0000-000000000001")
    (property "Reference" "U1" (at 0 0 0))
    (property "Value" "x" (at 0 0 0)))
  (symbol (lib_id "power:GND") (at 10 10 0) (uuid "abcd0000-0000-0000-0000-000000000002")
    (property "Reference" "#PWR01" (at 0 0 0)))
)
"""


def test_new_format_schematic_embedded_symbols() -> None:
    libs, placed = parse_new_sch(NEW)
    assert libs["Lib:ADC"]["3"] == PinDef("~{CLR}", "input")
    assert libs["Lib:ADC"]["5"] == PinDef("", "passive")
    assert libs["Lib:ADC_B"] == libs["Lib:ADC"]  # a derived symbol takes the pins of its base
    assert [(p.ref, p.lib_id) for p in placed] == [("U1", "Lib:ADC")]
    rr = parse_board(
        board(
            part(
                "U1",
                10,
                10,
                [("3", "", "/A"), ("9", "", "/B")],
                extra='(path "/abcd0000-0000-0000-0000-000000000001")',
            )
        )
    )
    got = schematic_pin_names(rr.static.footprints, {"x.kicad_sch": NEW}, {})
    assert next(iter(got.values()))["9"].pin_type == "power_in"


def test_label_miner_reads_legacy_schematic_pin_names_only_for_the_mixed_proposer() -> None:
    from copperlint.tools.label_miner import dump_yaml, mine_board

    pads = [(str(n), "", f"/N{n}") for n in (1, 2, 3, 4, 5, 7, 21, 22)]
    pads[6] = ("21", "", "+5V")
    text = board(
        part("U1", 10, 10, pads, value="AD7794", extra='(path "/00000000-0000-0000-0000-0000607aabc6")')
    )
    texts = {"a.sch": SCH, "a-cache.lib": LIB}
    mixed = mine_board("t", text, sch_texts=texts, mixed=True).doc
    (conv,) = mixed["data_converters"]
    assert conv["analog_pins"] == ["U1.7"] and "U1.1" in conv["digital_pins"]
    assert "pin names read from the schematic symbol" in conv["provenance"]["evidence"]
    # without the mixed proposer the legacy files change nothing
    assert dump_yaml(mine_board("t", text, sch_texts=texts).doc) == dump_yaml(mine_board("t", text).doc)
