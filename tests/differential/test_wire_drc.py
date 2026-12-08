"""``copperlint wire`` then the real ``kicad-cli pcb drc``: the new tracks must add no finding.

The committed boards are used without their copper, so every group has something to wire. DRC runs on the
input and on the copy with the same project (every check an error); ``clean`` means no finding other than a
remaining ratsnest line involves a new track and no check type has more findings than before."""

from __future__ import annotations

from pathlib import Path

import pytest
from wire_support import strip_copper

from copperlint.io.kicad_file.kicad_cli import locate_kicad_cli
from copperlint.wiring import wire_board

pytestmark = pytest.mark.kicad

ROOT = Path(__file__).resolve().parents[2]
# the third committed board has no decoupling or crystal group, so there is nothing to wire
BOARDS = [
    p for p in sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb")) if p.stem != "HASwitchPlate"
]

if locate_kicad_cli() is None:
    pytest.skip("kicad-cli not found", allow_module_level=True)


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_new_tracks_are_drc_clean(board: Path, tmp_path: Path) -> None:
    src = tmp_path / f"{board.stem}.kicad_pcb"
    src.write_bytes(strip_copper(board.read_bytes().decode("utf-8")).encode("utf-8"))
    res = wire_board(src, tmp_path / "copy.kicad_pcb", verify_drc=True)
    drc = res.result["body"]["drc"]
    assert drc["findings_on_new_tracks"] == [], drc
    assert drc["worse_types"] == [], drc
    assert drc["clean"]
    assert res.result["body"]["counts"]["routed"] > 0
