"""Outline advice, corner holes and filter channels on a board fresh from the schematic."""

from __future__ import annotations

from typing import Any

from board_support import OUTLINE, board, part

from copperlint.intent.fresh_board import fix_fresh_anchors, outline_advice
from copperlint.intent.patterns.detect import detect_patterns
from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.place.geom import outline_box
from copperlint.tools.label_miner import mine_board


def _two_pad(ref: str, x: float, a: str, b: str, value: str = "1k") -> str:
    return part(ref, x, 20.0, [("1", "", a), ("2", "", b)], value=value, lib="Device:R")


def _channels(n: int) -> str:
    ic = [(str(k + 1), f"AIN{k}", f"AIN{k}") for k in range(n)] + [("9", "GND", "GND")]
    conn = [(str(k + 1), "", f"IN{k}") for k in range(n)] + [("9", "", "GND")]
    parts = [
        part("U1", 5.0, 5.0, ic, lib="Analog_ADC:ADC"),
        part("J1", 5.0, 10.0, conn, lib="Connector_Generic:Conn"),
    ]
    for k in range(n):
        parts.append(_two_pad(f"R{k + 1}", 3.0 + 3 * k, f"IN{k}", f"AIN{k}"))
        parts.append(_two_pad(f"C{k + 1}", 3.0 + 3 * k, f"AIN{k}", "GND", value="10n"))
    return board(*parts)


def test_like_filter_channels_are_an_array_in_pin_order() -> None:
    static = parse_board(_channels(4)).static
    (array,) = [e for e in detect_patterns(static).entries if e["kind"] == "array"]
    refs = {fp.key: fp.ref for fp in static.footprints}
    assert [[refs[t] for t in c["parts"]] for c in array["channels"]] == [
        [f"R{k}", f"C{k}"] for k in range(1, 5)
    ]


def test_two_filter_channels_are_no_array() -> None:
    static = parse_board(_channels(2)).static
    assert not [e for e in detect_patterns(static).entries if e["kind"] == "array"]


def _parked(width: int, height: int, at: float = 150.0) -> tuple[Any, Any, Any, dict[str, Any]]:
    """Four mounting holes, a connector and three resistors in a row from ``at`` (outline from 0, 0)."""
    holes = [part(f"H{k}", at + 2 * k, 20.0, [], lib="MountingHole:MountingHole_3.2mm") for k in range(1, 5)]
    parts = [
        part("J1", at, 30.0, [("1", "", "A")], lib="Connector_Generic:Conn"),
        *(_two_pad(f"R{k}", at + 3 * k, "A", "B") for k in range(1, 4)),
    ]
    outline = OUTLINE.replace("(end 60 40)", f"(end {width} {height})")
    text = board(*holes, *parts).replace(OUTLINE, outline)
    read = parse_board(text)
    return read.static, read.placement, outline_box(read.placement.outline), mine_board("b", text).doc


def test_fresh_board_advice_names_a_size() -> None:
    static, placement, box, _ = _parked(60, 40)
    text = outline_advice(static, placement, box)
    assert text is not None and "propose an outline of about" in text


def test_parked_holes_go_to_the_corners_of_an_outline_that_fits() -> None:
    static, placement, box, doc = _parked(16, 16)
    anchors = fix_fresh_anchors(doc, static, placement, box)["anchors"]
    assert len(anchors) == 4
    assert not any("edge" in a for a in anchors)
    assert len({tuple(a["at_mm"]) for a in anchors}) == 4


def test_parked_anchors_are_dropped_without_an_outline() -> None:
    static, placement, _, doc = _parked(60, 40)
    assert "anchors" not in fix_fresh_anchors(doc, static, placement, None)


def test_a_board_that_is_not_fresh_is_unchanged() -> None:
    static, placement, box, doc = _parked(60, 40, at=10.0)
    assert fix_fresh_anchors(doc, static, placement, box) == doc
    assert outline_advice(static, placement, box) is None
