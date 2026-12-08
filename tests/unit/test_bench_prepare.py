"""The bench board preparer: deterministic, parts off the board, fixed parts stay."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.pipeline import _load_text_and_board  # pyright: ignore[reportPrivateUsage]
from copperlint.solver.place.geom import outline_box
from copperlint.tools.bench_prepare import prepare_board

BOARD = Path(__file__).resolve().parents[2] / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


def test_same_board_gives_identical_bytes(tmp_path: Path) -> None:
    a = prepare_board(BOARD, tmp_path / "a")
    b = prepare_board(BOARD, tmp_path / "b")
    assert a.path.read_bytes() == b.path.read_bytes()
    assert (a.parts, a.moved, a.kept) == (b.parts, b.moved, b.kept)


def test_movable_parts_leave_the_outline_and_fixed_parts_stay(tmp_path: Path) -> None:
    prep = prepare_board(BOARD, tmp_path / "p")
    _, before = _load_text_and_board(BOARD)
    _, after = _load_text_and_board(prep.path)
    x1 = outline_box(before.placement.outline)[2]
    moved = [
        i
        for i in range(len(before.static.footprints))
        if (int(before.placement.x[i]), int(before.placement.y[i]))
        != (int(after.placement.x[i]), int(after.placement.y[i]))
    ]
    assert len(moved) == prep.moved > 0
    assert all(int(after.placement.x[i]) > x1 for i in moved)
    assert prep.parts - prep.moved == 4  # the four mounting holes of this board
    assert not after.routing.tracks and not after.routing.vias


def test_refuses_to_write_next_to_the_source(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="next to the source"):
        prepare_board(BOARD, BOARD.parent)
