"""The shared geometry of the layout patterns: entries, channel frames, mirrors, lattice sites, boxes."""

from __future__ import annotations

from typing import Any

import pytest
from soft_board_builder import MM, Part, build

from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin._prox import Poses


def _board() -> Any:
    parts = [
        Part("U1", at=(10 * MM, 10 * MM), half=(MM, MM)),
        Part("R1", at=(13 * MM, 11 * MM)),
        Part("U2", at=(10 * MM, 20 * MM), rot=90_000, half=(MM, MM)),
        Part("R2", at=(50 * MM, 50 * MM)),
    ]
    return build(parts)


STATIC, PLACEMENT, _ = _board()
POSES = Poses.of(PLACEMENT)
ROW = {fp.ref: i for i, fp in enumerate(STATIC.footprints)}


def table_entry(kind: str = "array", status: str = "approved", **over: Any) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": "a",
        "kind": kind,
        "status": status,
        "channels": [{"id": "CH1", "parts": ["U1", "R1"]}, {"id": "CH2", "parts": ["U2", "R2"]}],
    }
    e.update(over)
    return e


def intent(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"layout_patterns": list(entries)}


def test_only_approved_current_entries_are_read() -> None:
    doc = intent(
        table_entry(),
        table_entry(status="proposed", id="p"),
        table_entry(id="s", bound={"parts": {STATIC.footprints[0].key: "sha256:" + "0" * 64}}),
        {"id": "c", "kind": "chain", "status": "approved", "links": []},
    )
    assert [e["id"] for e in pat.pattern_entries(STATIC, doc)] == ["a", "c"]
    assert [e["id"] for e in pat.pattern_entries(STATIC, doc, ("array",))] == ["a"]
    assert [e["id"] for e in pat.pattern_entries(STATIC, doc, ("array",), proposed=True)] == ["a", "p"]


def test_channel_table_resolves_tokens_and_reports_the_unknown_ones() -> None:
    entry = table_entry(channels=[{"id": "A", "parts": ["U1", None]}, {"id": "B", "parts": ["U2", "R9"]}])
    table, unresolved = pat.channel_table(STATIC, {}, entry)
    assert table is not None
    assert table.rows == ((ROW["U1"], None), (ROW["U2"], None))
    assert unresolved == ("R9",)
    assert table.members(1) == [(0, ROW["U2"])]
    assert pat.channel_table(STATIC, {}, table_entry(lead=2)) == (None, ())


def test_relative_pose_and_composition_are_inverse_at_quarter_turns() -> None:
    lead = (MM, 2 * MM, 90_000)
    member = (4 * MM, 3 * MM, 180_000)
    rel = pat.rel_of(lead, member)
    assert rel[2] == 90_000
    assert pat.compose(lead, rel) == member
    assert pat.compose((0, 0, 0), rel) == (rel[0], rel[1], 90_000)


def test_expected_poses_of_a_translated_channel() -> None:
    table, _ = pat.channel_table(STATIC, {}, table_entry())
    assert table is not None
    got = pat.expected_poses(table, POSES.at, 1)
    assert got[ROW["U2"]] == (10 * MM, 20 * MM, 90_000)
    # the reference member sits 3 mm right, 1 mm down; turned with the frame at 90 degrees
    assert got[ROW["R2"]] == (11 * MM, 17 * MM, 90_000)
    moved = pat.expected_poses(table, POSES.at, 1, frame=(0, 0, 0))
    assert moved[ROW["R2"]] == (3 * MM, MM, 0)


def test_mirror_pose_and_axis() -> None:
    assert pat.mirror_pose("mirror_x", (0, 0, 0), (100, 7, 0), (10, 20, 90_000)) == (90, 27, 90_000)
    assert pat.mirror_pose("mirror_y", (0, 0, 0), (100, 7, 0), (10, 20, 90_000)) == (110, -13, 270_000)
    assert pat.mirror_about("mirror_x", 50, (10, 20, 0)) == (90, 20, 180_000)
    assert pat.mirror_about("mirror_y", 50, (10, 20, 90_000)) == (10, 80, 270_000)
    table, _ = pat.channel_table(STATIC, {}, table_entry("mirror", relation="mirror_x", axis_mm=30))
    assert table is not None and table.axis_nm == 30 * MM
    got = pat.expected_poses(table, POSES.at, 1)
    assert got[ROW["R2"]] == (7 * MM, 21 * MM, 180_000)


@pytest.mark.parametrize("serpentine", [False, True])
def test_lattice_sites_and_ranks(serpentine: bool) -> None:
    lat = pat.Lattice((5 * MM, 0), (0, 8 * MM), 3, serpentine)
    for i in range(9):
        col, row = pat.site_coords(lat, i)
        assert pat.rank_of(lat, col, row) == i
        assert pat.nearest_site(lat, (MM, MM), 4, pat.site(lat, (MM, MM), 4, i)) == (col, row)
    assert pat.site_coords(lat, 3) == ((2, 1) if serpentine else (0, 1))


def test_lattice_of_one_row_and_of_a_skewed_basis() -> None:
    row = pat.lattice_of({"pitch_mm": [0, 7.5]}, 4)
    assert row is not None and row == pat.Lattice((0, 7_500_000), None, 4)
    assert pat.site(row, (0, 0), 1, 3) == (0, 15_000_000)
    assert pat.nearest_site(row, (0, 0), 0, (900_000, 11_300_000)) == (2, 0)
    skew = pat.Lattice((10, 0), (5, 10), 2)
    assert pat.nearest_site(skew, (0, 0), 0, (16, 9)) == (1, 1)
    assert pat.lattice_of({"pitch_mm": [0, 0]}, 2) is None
    assert pat.lattice_of({"pitch_mm": [1, 0], "per_row": 1}, 2) is None
    assert pat.lattice_of({"pitch_mm": [1, 0], "per_row": 1, "row_pitch_mm": [2, 0]}, 2) is None
    assert pat.lattice_of(None, 2) is None


def test_channel_box_is_the_union_of_the_member_courtyards() -> None:
    table, _ = pat.channel_table(STATIC, {}, table_entry())
    assert table is not None
    box = pat.channel_box(ShapeCache(STATIC), table, POSES.at, 0)
    assert box == (9 * MM, 9 * MM, 13 * MM + MM // 2, 11 * MM + MM // 2)
