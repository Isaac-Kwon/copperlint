"""Edge tabs: an edge connector's own Edge.Cuts chain is part data, not an open outline."""

from __future__ import annotations

import pytest
from boards import OUTLINE, board, footprint

from copperlint.core.model import canonical_json, static_hash
from copperlint.io.kicad_file.reader import OutlineOpen, parse_board

MM = 1_000_000

# A finger tab 4 mm wide and 3 mm deep, open at the top (y = -1): the board edge closes it there.
TAB = (
    '(fp_line (start -2 -1) (end -2 2) (layer "Edge.Cuts"))'
    '(fp_line (start -2 2) (end 2 2) (layer "Edge.Cuts"))'
    '(fp_line (start 2 2) (end 2 -1) (layer "Edge.Cuts"))'
)
TAB_NM = ((-2 * MM, -MM), (-2 * MM, 2 * MM), (2 * MM, 2 * MM), (2 * MM, -MM))
TAB_REVERSED = (
    '(fp_line (start 2 -1) (end 2 2) (layer "Edge.Cuts"))'
    '(fp_line (start 2 2) (end -2 2) (layer "Edge.Cuts"))'
    '(fp_line (start -2 2) (end -2 -1) (layer "Edge.Cuts"))'
)
# The board of boards.OUTLINE with its bottom edge (y = 120) split around x = 108..112.
SPLIT = OUTLINE.replace(
    '(gr_line (start 120 120) (end 100 120) (layer "Edge.Cuts") (uuid "e3"))',
    '(gr_line (start 120 120) (end 112 120) (layer "Edge.Cuts") (uuid "e3a"))'
    '(gr_line (start 108 120) (end 100 120) (layer "Edge.Cuts") (uuid "e3b"))',
)


def kinds(r) -> list[str]:  # noqa: ANN001
    return [w.kind for w in r.warnings]


def test_a_tab_off_the_board_is_read_as_the_parts_edge_tab() -> None:
    r = parse_board(board(footprint("J1", "110 135", extra=TAB, uuid="a")))
    (fp,) = r.static.footprints
    assert fp.edge_tab == TAB_NM
    o = r.placement.outline
    assert len(o.outer) == 4 and o.holes == ()
    assert "outline_missing" not in kinds(r)


def test_a_tab_with_no_board_outline_still_reads() -> None:
    r = parse_board(board(footprint("J1", "110 135", extra=TAB, uuid="a"), outline=""))
    assert r.static.footprints[0].edge_tab is not None
    assert "outline_missing" in kinds(r)


def test_a_tab_the_split_board_edge_meets_joins_the_outline() -> None:
    r = parse_board(board(footprint("J1", "110 121", extra=TAB, uuid="a"), outline=SPLIT))
    o = r.placement.outline
    ys = o.outer.pts[:, 1]
    assert int(ys.max()) - int(ys.min()) == 23 * MM  # 20 mm board plus the 3 mm tab
    assert r.static.footprints[0].edge_tab is not None


def test_the_tab_direction_does_not_change_the_hash() -> None:
    a = parse_board(board(footprint("J1", "110 135", extra=TAB, uuid="a")))
    b = parse_board(board(footprint("J1", "110 135", extra=TAB_REVERSED, uuid="a")))
    assert a.static.footprints[0].edge_tab == b.static.footprints[0].edge_tab
    assert static_hash(a.static) == static_hash(b.static)


def test_a_bottom_side_tab_is_unmirrored_into_the_footprint_frame() -> None:
    mirrored = TAB.replace(" -1)", " 1)").replace(" 2)", " -2)")
    r = parse_board(board(footprint("J1", "110 135", bottom=True, extra=mirrored, uuid="a")))
    assert r.static.footprints[0].edge_tab == TAB_NM


def test_parts_without_a_tab_keep_their_hash_form() -> None:
    r = parse_board(board(footprint("U1", "110 110", uuid="a")))
    assert r.static.footprints[0].edge_tab is None
    assert b"edge_tab" not in canonical_json(r.static)


def test_a_split_board_edge_without_the_tab_is_still_an_open_outline() -> None:
    with pytest.raises(OutlineOpen, match="108"):
        parse_board(board(footprint("J1", "150 150", extra=TAB, uuid="a"), outline=SPLIT))


def test_an_open_chain_that_reaches_a_tab_names_the_part() -> None:
    # Only the left end of the tab meets the split edge: board and tab form one open chain.
    with pytest.raises(OutlineOpen, match="J1"):
        short = TAB.replace("(end 2 -1)", "(end 2 -0.5)")
        parse_board(board(footprint("J1", "110 121", extra=short, uuid="a"), outline=SPLIT))


def test_a_footprint_with_two_open_chains_is_an_open_outline() -> None:
    two = (
        '(fp_line (start 0 0) (end 0 5) (layer "Edge.Cuts"))'
        '(fp_line (start 3 0) (end 3 5) (layer "Edge.Cuts"))'
    )
    with pytest.raises(OutlineOpen):
        parse_board(board(footprint("J1", "110 135", extra=two, uuid="a")))
