"""``add_zones``, ``add_rule_areas``, ``add_vias`` and ``remove_items``: insertions only, read back exactly,
and removal gives the input text back byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.bridge.model_backend import read_text
from copperlint.core.model import Via
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import (
    WriterError,
    add_rule_areas,
    add_vias,
    add_zones,
    file_vias,
    named_zones,
    remove_items,
)
from copperlint.solver.pour import (
    POUR_PREFIX,
    SPLIT_PREFIX,
    PourZone,
    SplitArea,
    item_uuid,
    stitch_uuid,
)

ROOT = Path(__file__).resolve().parents[3]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def _items(text: str) -> tuple[list[PourZone], list[SplitArea], list[Via], tuple[int, int]]:
    read = parse_board(text)
    s, pl = read.static, read.placement
    net = s.nets[0].name
    outline = tuple((int(x), int(y)) for x, y in pl.outline.outer.pts.tolist())
    zones = [
        PourZone(f"{POUR_PREFIX}{net}:{layer}", net, layer, outline, 0, 200_000, 250_000, 500_000, 500_000,
                 item_uuid(f"{POUR_PREFIX}{net}:{layer}"))
        for layer in ("F.Cu", "B.Cu")
    ]  # fmt: skip
    x0, y0 = (int(v) for v in pl.outline.outer.pts.min(axis=0))
    square = (
        (x0 + 1_000_000, y0 + 1_000_000),
        (x0 + 3_000_000, y0 + 1_000_000),
        (x0 + 3_000_000, y0 + 2_000_000),
    )
    areas = [SplitArea(f"{SPLIT_PREFIX}P:0", "P", ("B.Cu", "F.Cu"), square, item_uuid(f"{SPLIT_PREFIX}P:0"))]
    ox, oy = s.origin
    at = (x0 + 2_000_000, y0 + 2_000_000)
    vias = [
        Via(at, 600_000, 300_000, ("F.Cu", "B.Cu"), net=net, uuid=stitch_uuid(net, at[0] + ox, at[1] + oy))
    ]
    return zones, areas, vias, s.origin


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_items_read_back_and_removal_restores_the_text(board: Path) -> None:
    text = read_text(board)
    zones, areas, vias, origin = _items(text)
    assert add_zones(text, []) == text and add_rule_areas(text, []) == text and add_vias(text, []) == text
    out = add_vias(add_rule_areas(add_zones(text, zones, origin), areas, origin), vias, origin)
    before, after = parse_board(text), parse_board(out)
    assert after.static.footprints == before.static.footprints and after.placement == before.placement
    new = [z for z in after.routing.zones if z.name.startswith(POUR_PREFIX)]
    assert [(z.name, z.net, z.layers, z.priority, z.uuid, z.is_filled, z.filled) for z in new] == [
        (z.name, z.net, (z.layer,), 0, z.uuid, False, ()) for z in zones
    ]
    assert [tuple(map(tuple, z.outline.pts.tolist())) for z in new] == [z.outline for z in zones]
    ra = [a for a in after.static.rule_areas if a.name.startswith(SPLIT_PREFIX)]
    assert [(a.name, a.layers, a.forbids, a.uuid) for a in ra] == [
        (areas[0].name, ("B.Cu", "F.Cu"), ("copperpour",), areas[0].uuid)
    ]
    got = [v for v in after.routing.vias if v.uuid == vias[0].uuid]
    assert got == vias
    assert named_zones(out, POUR_PREFIX) == [(z.name, False) for z in zones]
    assert named_zones(out, SPLIT_PREFIX) == [(areas[0].name, True)]
    mine = [v for v in file_vias(out) if v.uuid == vias[0].uuid]
    assert len(mine) == 1 and mine[0].net == vias[0].net
    assert stitch_uuid(vias[0].net or "", *mine[0].at) == vias[0].uuid
    back, counts = remove_items(
        out, zone_prefix=POUR_PREFIX, area_prefix=SPLIT_PREFIX, via_uuids=[vias[0].uuid or ""]
    )
    assert back == text
    assert counts == {"zones": 2, "rule_areas": 1, "vias": 1}


def test_crlf_text_keeps_its_line_ending_and_removal_still_restores_it() -> None:
    text = read_text(BOARDS[0]).replace("\n", "\r\n")
    zones, areas, vias, origin = _items(text)
    out = add_vias(add_rule_areas(add_zones(text, zones, origin), areas, origin), vias, origin)
    assert "\n" not in out.replace("\r\n", "")
    back, _ = remove_items(
        out, zone_prefix=POUR_PREFIX, area_prefix=SPLIT_PREFIX, via_uuids=[vias[0].uuid or ""]
    )
    assert back == text


def test_removal_leaves_the_persons_items_alone() -> None:
    text = read_text(BOARDS[2])  # n0183to2k: a GND zone and vias of the person's
    back, counts = remove_items(text, zone_prefix=POUR_PREFIX, area_prefix=SPLIT_PREFIX, via_uuids=["nope"])
    assert back == text and counts == {"zones": 0, "rule_areas": 0, "vias": 0}
    # a via whose uuid does not recompute from its own net and position is never ours
    assert all(v.uuid != stitch_uuid(v.net or "", *v.at) for v in file_vias(text))


def test_a_via_without_net_or_uuid_is_refused() -> None:
    text = read_text(BOARDS[0])
    with pytest.raises(WriterError):
        add_vias(text, [Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net=None, uuid="u")])
    with pytest.raises(WriterError):
        add_vias(text, [Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net="N", uuid=None)])


def test_zone_names_with_quotes_are_escaped() -> None:
    text = read_text(BOARDS[0])
    z = PourZone(
        'copperlint:pour:we"ird:F.Cu', 'we"ird', "F.Cu", ((0, 0), (10, 0), (10, 10)), 1, 1, 1, 1, 1, "u"
    )
    out = add_zones(text, [z])
    assert '(name "copperlint:pour:we\\"ird:F.Cu")' in out and "(priority 1)" in out
