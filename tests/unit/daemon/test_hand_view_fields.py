"""The window hand detail carries what the placement pane draws (pkg, geom, tier, region and staged boxes);
an MCP page leaves them out. board.svg can leave a group parts out."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError

from .hand_support import LEAF, PERSON, hand_session

AGENT = "agent:t"


@pytest.fixture
def hs(tmp_path: Path) -> Iterator[BoardSession]:
    s, _be, _board = hand_session(tmp_path)
    try:
        yield s
    finally:
        s.close()


def _members(d: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in d["rows"] if r["t"] == "m"]


def test_window_members_carry_pkg_and_geom_and_findings_a_tier(hs: BoardSession) -> None:
    d = hs.get_assembly("hand", LEAF, None, PERSON)
    nets = [r for r in d["rows"] if r["t"] == "n"]
    for m in _members(d):
        assert m["pkg"]
        geom = m["geom"]
        assert len(geom["court_mm"]) >= 3
        assert geom["pads"]
        for num, _x, _y, w, h, _rot, net_i in geom["pads"]:
            assert isinstance(num, str) and w > 0 and h > 0
            assert net_i == -1 or nets[net_i]["i"] == net_i
    assert d["findings"] and all(f["tier"] == "HARD" for f in d["findings"])


def test_window_geometry_is_rounded_to_three_places(hs: BoardSession) -> None:
    d = hs.get_assembly("hand", LEAF, None, PERSON)
    for m in _members(d):
        vals = [v for pt in m["geom"]["court_mm"] for v in pt]
        vals += [v for p in m["geom"]["pads"] for v in p[1:6]]
        assert all(v == round(v, 3) for v in vals)


def test_a_pad_net_index_points_at_the_net_row(hs: BoardSession) -> None:
    d = hs.get_assembly("hand", LEAF, None, PERSON)
    names = {r["i"]: r["net"] for r in d["rows"] if r["t"] == "n"}
    named = [p for m in _members(d) for p in m["geom"]["pads"] if p[6] >= 0]
    assert named and all(p[6] in names for p in named)


def test_the_mcp_read_leaves_the_pane_fields_out(hs: BoardSession) -> None:
    d = hs.get_assembly("hand", LEAF, None, AGENT, compact=True)
    assert "region_box_mm" not in d and "slot_box_mm" not in d
    assert all("tier" not in f for f in d["findings"])
    for m in _members(d):
        assert "geom" not in m and "pkg" not in m


def test_region_box_of_a_group_in_a_region(hs: BoardSession) -> None:
    assert "region_box_mm" not in hs.get_assembly("hand", LEAF, None, PERSON)
    ops = [
        {"op": "set_region", "region": {"id": "edge-n", "edge_band": {"edge": "N", "depth_mm": 5}}},
        {"op": "set", "cluster": LEAF, "fields": {"region": "edge-n"}},
    ]
    assert hs.propose_assembly({"ops": ops}, PERSON)["written"]
    box = hs.get_assembly("hand", LEAF, None, PERSON)["region_box_mm"]
    assert len(box) == 4 and box[0] < box[2] and box[1] < box[3]
    shape = next(s for s in hs.assembly_shapes("edge-n")["shapes"] if s["kind"] == "region")
    xs = [p[0] for p in shape["points_mm"]]
    assert box[0] == pytest.approx(min(xs), abs=0.002) and box[2] == pytest.approx(max(xs), abs=0.002)


def test_slot_box_of_a_staged_group(tmp_path: Path) -> None:
    s, _be, _board = hand_session(tmp_path, placement=None)
    try:
        assert "slot_box_mm" not in s.get_assembly("hand", LEAF, None, PERSON)
        s.assembly_step({"answer": "auto", "max_steps": 3, "wait_s": 60}, PERSON)
        body = next(x for x in s.assembly_shapes(None)["shapes"] if x["kind"] == "body" and x["id"] == LEAF)
        box = s.get_assembly("hand", LEAF, None, PERSON)["slot_box_mm"]
        xs = [p[0] for p in body["points_mm"]]
        assert box[0] == pytest.approx(min(xs), abs=0.002) and box[2] == pytest.approx(max(xs), abs=0.002)
    finally:
        s.close()


def test_board_svg_omit_leaves_the_group_parts_out(hs: BoardSession) -> None:
    refs = [m["ref"] for m in _members(hs.get_assembly("hand", LEAF, None, PERSON))]
    full = hs.board_svg("top", None, 400)
    part = hs.board_svg("top", None, 400, LEAF)
    assert part != full and part == hs.board_svg("top", None, 400, LEAF)  # cached per omitted group
    for ref in refs:
        assert f">{ref}<" in full and f">{ref}<" not in part
    assert len(re.findall(r"<g", part)) < len(re.findall(r"<g", full))
    with pytest.raises(ServiceError) as exc:
        hs.board_svg("top", None, 400, "no-such-group")
    assert exc.value.code == "invalid_arguments" and "no-such-group" in exc.value.message
