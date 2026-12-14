"""``wire`` on the committed fixtures gives the tracks it gave before the obstacle index learned about vias.

The hashes are over the planned tracks (not file bytes), so line endings do not matter."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from wire_support import strip_copper

from copperlint.wiring import wire_board

ROOT = Path(__file__).resolve().parents[2]
BOARDS = {b.stem: b for b in (ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb")}
EXPECTED = {
    "HASwitchPlate": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    "i2c-moist-sensor": "71305fb43e23720198dc590e8cb4ce6c783c4344d775d11018443d27c138cf33",
    "n0183to2k": "49f56c7e8df1d4017d72f68d7cb36331a16eec7c25b0b3bf850ad133b732c315",
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_wire_tracks_are_unchanged(name: str, tmp_path: Path) -> None:
    src = tmp_path / f"in_{name}.kicad_pcb"
    src.write_bytes(strip_copper(BOARDS[name].read_bytes().decode("utf-8")).encode("utf-8"))
    plan = wire_board(src, tmp_path / "out.kicad_pcb").plan
    rows = [[t.start, t.end, t.width, t.layer, t.net, t.uuid] for t in plan.tracks]
    assert hashlib.sha256(json.dumps(rows).encode()).hexdigest() == EXPECTED[name]
