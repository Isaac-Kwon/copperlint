"""Text writer: unchanged boards round-trip byte for byte; moved footprints re-read to their new poses."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from copperlint.bridge.model_backend import read_text
from copperlint.core.model import Placement, static_hash
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import (
    FilePose,
    WriterError,
    apply_poses,
    board_layers,
    file_poses,
    format_deg,
    format_mm,
    lock_footprints,
    patch_board,
)

ROOT = Path(__file__).resolve().parents[3]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_unchanged_round_trip_is_byte_identical(board: Path) -> None:
    text = read_text(board)
    assert apply_poses(text, {}) == text
    poses = file_poses(text)
    assert apply_poses(text, poses) == text  # same poses: nothing to edit
    assert apply_poses(text, {u: (p.x, p.y, p.rot) for u, p in poses.items()}) == text


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_moved_footprints_reread_exactly(board: Path) -> None:
    text = read_text(board)
    before = parse_board(text)
    static, pl = before.static, before.placement
    ox, oy = static.origin
    movable = [i for i in range(pl.n) if not bool(pl.locked[i])][:5]
    assert movable
    new: dict[str, tuple[int, int, int]] = {}
    for k, i in enumerate(movable):
        x = int(pl.x[i]) + ox + (k + 1) * 123_400
        y = int(pl.y[i]) + oy - (k + 1) * 56_700
        rot = (int(pl.rot[i]) + (90_000, 180_000, 270_000, 45_000, 12_500)[k]) % 360_000
        new[static.footprints[i].fp_uuid] = (x, y, rot)
    out = apply_poses(text, new)
    after = parse_board(out)
    assert after.static.origin == static.origin
    assert static_hash(after.static) == static_hash(
        static
    )  # pads, courtyards in the footprint frame unchanged
    a = after.placement
    for i, fp in enumerate(static.footprints):
        if fp.fp_uuid in new:
            assert (int(a.x[i]) + ox, int(a.y[i]) + oy, int(a.rot[i])) == new[fp.fp_uuid], fp.ref
        else:
            assert (int(a.x[i]), int(a.y[i]), int(a.rot[i])) == (int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]))
    # only the moved footprints' text changed
    old_fp, new_fp = file_poses(text), file_poses(out)
    assert {u for u in old_fp if old_fp[u] != new_fp[u]} == set(new)
    # moving back restores the original board (angle spellings may follow KiCad's current convention)
    back = parse_board(apply_poses(out, {u: old_fp[u] for u in new}))
    assert static_hash(back.static) == static_hash(static)
    assert np.array_equal(back.placement.x, pl.x) and np.array_equal(back.placement.rot, pl.rot)


def test_number_formatting() -> None:
    assert format_mm(0) == "0"
    assert format_mm(-1) == "-0.000001"
    assert format_mm(123_450_000) == "123.45"
    assert format_mm(-100_000_000) == "-100"
    assert format_deg(0) == "0"
    assert format_deg(90_000) == "90"
    assert format_deg(12_500) == "12.5"
    assert format_deg(-500) == "-0.5"


def test_unknown_or_duplicate_uuid_raises() -> None:
    text = read_text(BOARDS[0])
    with pytest.raises(WriterError):
        apply_poses(text, {"no-such-uuid": FilePose(0, 0, 0)})


def test_patch_board_writes_only_changed_rows_and_refuses_side_changes() -> None:
    board = next(b for b in BOARDS if b.stem == "n0183to2k")
    text = read_text(board)
    read = parse_board(text)
    start = read.placement
    x = start.x.copy()
    x[0] += 1_000_000
    moved = Placement(
        x=x, y=start.y, rot=start.rot, side=start.side, locked=start.locked, outline=start.outline
    )
    out = patch_board(text, read.static, start, moved)
    again = parse_board(out).placement
    assert int(again.x[0]) == int(x[0])
    assert np.array_equal(again.y, start.y)
    side = start.side.copy()
    side[0] = 1 - side[0]
    flipped = Placement(
        x=start.x, y=start.y, rot=start.rot, side=side, locked=start.locked, outline=start.outline
    )
    with pytest.raises(WriterError):
        patch_board(text, read.static, start, flipped)


def test_board_layers_lists_the_layer_table() -> None:
    layers = board_layers(read_text(BOARDS[0]))
    assert "F.Cu" in layers and "Edge.Cuts" in layers


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_lock_footprints_locks_only_the_named_ones(board: Path) -> None:
    text = read_text(board)
    before = parse_board(text)
    pl = before.placement
    free = [i for i in range(pl.n) if not bool(pl.locked[i])][:3]
    assert free
    named = [before.static.footprints[i].fp_uuid for i in free]
    out = lock_footprints(text, named)
    after = parse_board(out)
    assert static_hash(after.static) == static_hash(before.static)
    for i in range(pl.n):
        assert bool(after.placement.locked[i]) == (bool(pl.locked[i]) or i in free)
    assert lock_footprints(out, named) == out  # already locked: nothing to do
    assert lock_footprints(text, []) == text
    removed = [ln for ln in out.splitlines() if ln.strip() != "(locked yes)"]
    assert len(out.splitlines()) - len(removed) == len(free) and removed == text.splitlines()


def test_lock_footprints_names_a_missing_footprint() -> None:
    text = read_text(BOARDS[0])
    with pytest.raises(WriterError, match="not in the board text"):
        lock_footprints(text, ["00000000-0000-0000-0000-000000000000"])
