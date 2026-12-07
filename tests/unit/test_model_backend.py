"""``ModelBackend``: a fake KiCad over a board file whose text the reader can parse, and safe copies."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.port import FootprintTransform, Refused, Step
from copperlint.bridge.model_backend import ModelBackend
from copperlint.io.kicad_file.reader import parse_board

ROOT = Path(__file__).resolve().parents[2]
BOARD = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


@pytest.fixture
def board(tmp_path: Path) -> Path:
    dest = tmp_path / "src" / BOARD.name
    dest.parent.mkdir()
    shutil.copyfile(BOARD, dest)
    return dest


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_board_text_parses_and_follows_committed_moves(board: Path) -> None:
    backend = ModelBackend(board)
    assert backend.board_text() == board.read_text(encoding="utf-8")
    bridge = Bridge(backend)
    fp = parse_board(backend.board_text()).static.footprints[0]
    pose = backend.pose(fp.fp_uuid)
    bridge.apply_step(Step(transforms=(FootprintTransform(fp.fp_uuid, x=pose.x + 1_000_000),), message="m"))
    again = parse_board(backend.board_text())
    row = again.static.index[fp.key]
    assert int(again.placement.x[row]) + again.static.origin[0] == pose.x + 1_000_000


def test_text_answers_while_a_modal_is_open(board: Path) -> None:
    backend = ModelBackend(board)
    backend.modal_open = True
    assert parse_board(backend.board_text()).static.footprints


def test_save_as_writes_a_copy_never_the_source(board: Path, tmp_path: Path) -> None:
    backend = ModelBackend(board)
    before = _sha(board)
    with pytest.raises(Refused):
        backend.save_as(str(board))
    with pytest.raises(Refused):
        backend.save_as(str(board.parent / "other.kicad_pcb"))
    with pytest.raises(Refused):
        backend.save_as("relative.kicad_pcb")
    out = tmp_path / "out" / "copy.kicad_pcb"
    backend.save_as(str(out))
    assert out.read_bytes() == board.read_bytes()
    assert _sha(board) == before
