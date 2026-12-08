"""``add_tracks``: new segments appended, every other byte untouched, read back exactly."""

from __future__ import annotations

from pathlib import Path

import pytest
from wire_support import strip_copper

from copperlint.bridge.model_backend import read_text
from copperlint.core.model import Track
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import (
    WriterError,
    _top_level,  # pyright: ignore[reportPrivateUsage]
    add_tracks,
    zone_clearances,
)

ROOT = Path(__file__).resolve().parents[3]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
UUID = "11111111-2222-4333-8444-555555555555"


def _track(net: str, x0: int = 100_000_000, y0: int = 50_000_000) -> Track:
    return Track((x0, y0), (x0 + 2_500_000, y0), 250_000, "F.Cu", net, UUID)


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_nothing_to_add_is_the_same_text(board: Path) -> None:
    text = read_text(board)
    assert add_tracks(text, []) == text


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_only_an_insertion_changes_and_the_track_reads_back(board: Path) -> None:
    text = read_text(board)
    before = parse_board(text)
    net = before.static.nets[0].name
    ox, oy = before.static.origin
    t = Track((1_000_000, 2_000_000), (3_500_000, 2_000_000), 250_000, "F.Cu", net, UUID)
    out = add_tracks(text, [t], before.static.origin)
    # the only difference is one inserted block: remove it and the text is the input again
    start = out.rindex("	(segment", 0, out.index(UUID))
    end = out.index("	)", out.index(UUID)) + 2
    assert out[: start - 1] + out[end:] == text
    assert out.count("(segment") == text.count("(segment") + 1
    after = parse_board(out)
    assert len(after.routing.tracks) == len(before.routing.tracks) + 1
    new = [x for x in after.routing.tracks if x.uuid == UUID]
    assert new == [t]
    assert after.static == before.static and after.placement == before.placement
    assert (ox, oy) == after.static.origin


def test_the_block_goes_after_the_last_track_and_without_tracks_before_the_end() -> None:
    board = BOARDS[0]
    text = read_text(board)
    net = parse_board(text).static.nets[0].name
    out = add_tracks(text, [_track(net)])
    pos = out.index(UUID)
    last = max(n.end for n in _top_level(text, frozenset({"segment", "via", "arc"})))
    assert pos > last  # after every existing track, via and arc
    bare = strip_copper(text)
    assert "(segment" not in bare
    out2 = add_tracks(bare, [_track(net)])
    assert out2.endswith(")\n") and out2.count("(segment") == 1
    assert parse_board(out2).routing.tracks[0].net == net


def test_crlf_text_keeps_its_line_ending() -> None:
    text = read_text(BOARDS[0]).replace("\n", "\r\n")
    net = parse_board(text).static.nets[0].name
    out = add_tracks(text, [_track(net)])
    assert "\n" not in out.replace("\r\n", "")


def test_quotes_in_a_net_name_are_escaped() -> None:
    text = read_text(BOARDS[0])
    out = add_tracks(text, [_track('we"ird\\name')])
    assert '(net "we\\"ird\\\\name")' in out


def test_a_track_without_net_or_uuid_is_refused() -> None:
    text = read_text(BOARDS[0])
    with pytest.raises(WriterError):
        add_tracks(text, [Track((0, 0), (1, 0), 100, "F.Cu", None, UUID)])
    with pytest.raises(WriterError):
        add_tracks(text, [Track((0, 0), (1, 0), 100, "F.Cu", "N", None)])


def test_zone_clearances_read_the_local_values() -> None:
    values = {p.stem: zone_clearances(read_text(p)) for p in BOARDS}
    assert any(v for v in values.values())
    assert all(c >= 0 for v in values.values() for c in v)
