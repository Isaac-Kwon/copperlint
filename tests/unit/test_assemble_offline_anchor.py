"""Offline ``copperlint assemble`` runs the anchor step: an anchored part that starts off its anchor is moved
onto it, and only locks keep a part where it is."""

from __future__ import annotations

import json
from pathlib import Path

from copperlint.cli import main
from copperlint.io.kicad_file.reader import load_board


def _part(k: int, ref: str, at: tuple[float, float], nets: tuple[str, str], extra: str = "") -> str:
    pads = "".join(
        f'(pad "{n}" smd rect (at {x} 0) (size 1 1.2) (layers "F.Cu") (net "{net}"))'
        for n, x, net in (("1", -0.9, nets[0]), ("2", 0.9, nets[1]))
    )
    return (
        f'(footprint "test:R" (layer "F.Cu") {extra} (uuid "00000000-0000-0000-0000-00000000000{k}") '
        f'(at {at[0]} {at[1]}) (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS")) {pads})\n'
    )


def _board() -> str:
    """A 40 x 30 mm board with every part beside it; R4 is locked in KiCad."""
    return (
        '(kicad_pcb (version 20260206) (generator "test")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        + _part(1, "R1", (60, 5), ("VCC", "SIG"))
        + _part(2, "R2", (60, 10), ("SIG", "GND"))
        + _part(3, "R3", (60, 15), ("VCC", "GND"))
        + _part(4, "R4", (60, 20), ("VCC", "GND"), "(locked yes)")
        + '(gr_rect (start 0 0) (end 40 30) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n)\n'
    )


def _at(board: Path) -> dict[str, tuple[int, int]]:
    read = load_board(board)
    pl = read.placement
    ox, oy = read.static.origin
    return {fp.ref: (int(pl.x[i]) + ox, int(pl.y[i]) + oy) for i, fp in enumerate(read.static.footprints)}


def test_an_anchored_part_off_its_anchor_is_moved_onto_it(tmp_path: Path) -> None:
    board = tmp_path / "src" / "b.kicad_pcb"
    board.parent.mkdir()
    board.write_text(_board(), encoding="utf-8", newline="\n")
    intent = tmp_path / "intent.json"
    anchors = [
        {"id": f"A_{ref}", "status": "approved", "provenance": {"by": "human"}, "component": ref, "at_mm": at}
        for ref, at in (("R1", [5, 15]), ("R4", [35, 15]))
    ]
    doc = {"schema": "copperlint/intent@0", "project": {"name": "b"}, "attestations": [], "anchors": anchors}
    intent.write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["assemble", str(board), "--out", str(out), "--intent", str(intent)]) in (0, 1)
    at = _at(out / board.name)
    assert at["R1"] == (5_000_000, 15_000_000)
    assert at["R4"] == (60_000_000, 20_000_000)  # a KiCad lock wins over the anchor
