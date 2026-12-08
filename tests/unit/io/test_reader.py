from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from boards import OUTLINE, board, footprint

from copperlint.core.model import PadKind, PadShape, Side, ViaKind, static_hash
from copperlint.io.kicad_file.reader import (
    BoardTooLarge,
    DuplicateIdentity,
    OutlineOpen,
    ReadError,
    UnsupportedVersion,
    load_board,
    parse_board,
)

REPO = Path(__file__).resolve().parents[3]
FIXTURES = sorted((REPO / "fixtures" / "boards").glob("*/*.kicad_pcb"))
MM = 1_000_000


def kinds(result) -> list[str]:  # noqa: ANN001
    return [w.kind for w in result.warnings]


def test_origin_is_outline_centre_snapped_to_whole_mm() -> None:
    r = parse_board(board())
    assert r.static.origin == (110 * MM, 110 * MM)
    assert r.placement.outline.outer.pts.min() == -10 * MM
    assert r.placement.outline.outer.pts.max() == 10 * MM
    assert r.placement.outline.holes == ()


def test_origin_rounds_half_even_to_whole_mm() -> None:
    odd = OUTLINE.replace("120", "121")  # bbox centre 110.5 mm
    assert parse_board(board(outline=odd)).static.origin[0] == 110 * MM
    odd = OUTLINE.replace("120", "123")  # 111.5 mm -> 112
    assert parse_board(board(outline=odd)).static.origin[0] == 112 * MM


def test_top_and_bottom_footprints_are_brought_into_the_library_frame() -> None:
    top = footprint("U1", "105 106 90", pad_angle=" 90", path="/aaaa/bbbb")
    bot = footprint(
        "U2", "110 110 90", bottom=True, pad_angle=" 90", uuid="11111111-1111-1111-1111-111111111111"
    )
    r = parse_board(board(top + bot))
    assert [f.key for f in r.static.footprints] == ["/aaaa/bbbb", "fp:11111111-1111-1111-1111-111111111111"]
    t, b = r.static.footprints
    pl = r.placement
    assert (int(pl.x[0]), int(pl.y[0]), int(pl.rot[0]), int(pl.side[0])) == (
        -5 * MM,
        -4 * MM,
        90_000,
        Side.TOP,
    )
    assert (int(pl.x[1]), int(pl.y[1]), int(pl.rot[1]), int(pl.side[1])) == (0, 0, 90_000, Side.BOTTOM)

    # top: pad angle in the file is absolute (90), local angle is 0
    assert t.pads[0].at == (-1 * MM, 500_000) and t.pads[0].angle == 0
    assert t.pads[0].layers == ("F.Cu", "F.Mask", "F.Paste")
    # bottom: file stores mirrored y and B.* layers; the reader returns the top-side library view
    assert b.pads[0].at == (-1 * MM, 500_000) and b.pads[1].at == (2 * MM, 1 * MM)
    assert b.pads[0].angle == 0
    assert b.pads[0].layers == ("F.Cu", "F.Mask", "F.Paste")

    def bbox(poly) -> tuple[int, ...]:  # noqa: ANN001
        return (*map(int, poly.pts.min(axis=0)), *map(int, poly.pts.max(axis=0)))

    assert (
        [bbox(p) for p in b.courtyard_mount]
        == [bbox(p) for p in t.courtyard_mount]
        == [(-MM, -500_000, 3 * MM, 1_500_000)]
    )
    assert b.courtyard_opposite == ()
    # unrelated pad data
    p1 = t.pads[0]
    assert (p1.kind, p1.shape, p1.size) == (PadKind.SMD, PadShape.ROUNDRECT, (MM, 600_000))
    assert p1.roundrect_ratio_ppm == 250_000
    assert (p1.net, p1.pinfunction, p1.pintype) == ("N1", "A", "passive")
    assert t.pads[1].net is None and t.pads[1].pinfunction is None


def test_pad_angle_relative_to_footprint_top_and_bottom() -> None:
    # file angle 120 on a footprint rotated 30: local 90 on top, -90 (=270) on the bottom
    top = footprint("U1", "110 110 30", pad_angle=" 120", uuid="a")
    bot = footprint("U2", "110 110 30", bottom=True, pad_angle=" 120", uuid="b")
    r = parse_board(board(top + bot))
    t, b = r.static.footprints
    assert t.pads[0].angle == 90_000
    assert b.pads[0].angle == 270_000


def test_bottom_courtyard_layers_are_swapped_into_mount_and_opposite() -> None:
    extra_crt = '(fp_rect (start -2 -2) (end 4 2) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "c9"))'  # noqa: E501
    from boards import COURTYARD_BOTTOM_FILE

    bot = footprint("U2", "110 110", bottom=True, courtyard=COURTYARD_BOTTOM_FILE + extra_crt)
    fp = parse_board(board(bot)).static.footprints[0]
    assert len(fp.courtyard_mount) == 1 and len(fp.courtyard_opposite) == 1
    # F.CrtYd of a bottom part (file frame mirrored) becomes the opposite side, un-mirrored too
    ys = sorted({int(v) for v in fp.courtyard_opposite[0].pts[:, 1]})
    assert ys == [-2 * MM, 2 * MM]


def test_locks_attributes_fields_model_and_height() -> None:
    extra = (
        '(locked yes) (sheetname "pwr") (sheetfile "pwr.kicad_sch")'
        '(property "Height" "1.2 mm" (at 0 0 0) (layer "F.Fab"))'
        '(model "${KICAD6_3DMODEL_DIR}/x.wrl" (offset (xyz 0 0 0)))'
    )
    fp = footprint("U1", "105 105", extra=extra, uuid="a")
    r = parse_board(board(fp))
    f = r.static.footprints[0]
    assert bool(r.placement.locked[0]) is True
    assert f.attributes == ("smd",)
    assert f.height == 1_200_000
    assert f.model_path == "${KICAD6_3DMODEL_DIR}/x.wrl"
    assert f.field("Sheetname") == "pwr" and f.field("Value") == "10k"
    assert [k for k, _ in f.fields] == sorted(k for k, _ in f.fields)
    assert f.package_class == "unknown"


@pytest.mark.parametrize(("text", "nm"), [("1.2", 1_200_000), ("0.5mm", 500_000), (".5 MM", 500_000)])
def test_height_forms(text: str, nm: int) -> None:
    fp = footprint(
        "U1", "105 105", extra=f'(property "Height" "{text}" (at 0 0 0) (layer "F.Fab"))', uuid="a"
    )
    assert parse_board(board(fp)).static.footprints[0].height == nm


def test_unparsable_height_gives_none_and_warning() -> None:
    fp = footprint("U1", "105 105", extra='(property "Height" "tall" (at 0 0 0) (layer "F.Fab"))', uuid="a")
    r = parse_board(board(fp))
    assert r.static.footprints[0].height is None
    assert "height_unparsed" in kinds(r)


def test_unlocked_footprint_without_optional_fields() -> None:
    r = parse_board(board(footprint("U1", "105 105", uuid="a")))
    f = r.static.footprints[0]
    assert bool(r.placement.locked[0]) is False
    assert f.symbol_path is None and f.model_path is None and f.height is None
    assert f.key == "fp:a"


def test_duplicate_identity_lists_refs() -> None:
    text = board(
        footprint("U1", "105 105", path="/aa/bb", uuid="a")
        + footprint("U2", "106 105", path="/aa/bb", uuid="b")
    )
    with pytest.raises(DuplicateIdentity, match="U1, U2"):
        parse_board(text)


def test_nets_from_every_source_and_both_syntaxes() -> None:
    body = (
        footprint("U1", "105 105", uuid="a")
        + '(segment (start 101 101) (end 105 101) (width 0.25) (layer "F.Cu") (net "SIG") (uuid "s1"))'
        + '(segment (start 101 102) (end 105 102) (width 0.25) (layer "F.Cu") (net 7) (uuid "s2"))'
        + '(segment (start 101 103) (end 105 103) (width 0.25) (layer "F.Cu") (net 0) (uuid "s3"))'
    )
    text = board(body).replace("(paper", '(net 0 "") (net 7 "OLD") (paper')
    r = parse_board(text)
    assert [n.name for n in r.static.nets] == ["N1", "OLD", "SIG"]
    assert all(not n.plane_net and n.net_class == "Default" for n in r.static.nets)
    assert [t.net for t in r.routing.tracks] == ["SIG", "OLD", None]


def test_routing_items_in_file_order_and_board_local() -> None:
    body = (
        '(segment (start 101 101) (end 105 101) (width 0.25) (layer "F.Cu") (net "A") (uuid "s1"))'
        '(arc (start 101 105) (mid 102 106) (end 103 107) (width 0.2) (layer "B.Cu") (net "A") (uuid "a1"))'
        '(via (at 110 110) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A") (uuid "v1"))'
        '(via micro (at 111 110) (size 0.3) (drill 0.1) (layers "F.Cu" "In1.Cu") (net "A") (uuid "v2"))'
        '(via blind (at 112 110) (size 0.5) (drill 0.2) (layers "F.Cu" "In1.Cu") (uuid "v3"))'
        '(segment (start 101 102) (end 105 102) (width 0.1) (layer "F.Cu") (uuid "s2"))'
    )
    r = parse_board(board(body)).routing
    assert [t.uuid for t in r.tracks] == ["s1", "s2"]
    assert r.tracks[0].start == (-9 * MM, -9 * MM) and r.tracks[0].width == 250_000
    assert r.arcs[0].mid == (-8 * MM, -4 * MM)
    assert [v.kind for v in r.vias] == [ViaKind.THROUGH, ViaKind.MICRO, ViaKind.BLIND_BURIED]
    assert r.vias[0].at == (0, 0) and r.vias[1].layers == ("F.Cu", "In1.Cu")


def test_zone_fill_and_rule_area() -> None:
    body = (
        '(zone (net 0) (net_name "GND") (layer "F.Cu") (uuid "z1") (name "gnd") (priority 2)'
        " (polygon (pts (xy 100 100) (xy 120 100) (xy 120 120) (xy 100 120)))"
        ' (filled_polygon (layer "F.Cu") (pts (xy 101 101) (xy 110 101) (xy 110 110))))'
        '(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (uuid "k1") (name "ra")'
        " (keepout (tracks not_allowed) (vias allowed) (pads allowed) (copperpour not_allowed) (footprints allowed))"  # noqa: E501
        " (polygon (pts (xy 100 100) (xy 105 100) (xy 105 105))))"
    )
    res = parse_board(board(body))
    z = res.routing.zones[0]
    assert (z.layers, z.net, z.name, z.priority, z.uuid) == (("F.Cu",), "GND", "gnd", 2, "z1")
    assert z.filled[0].layer == "F.Cu" and tuple(z.filled[0].polygon.pts[0]) == (-9 * MM, -9 * MM)
    assert len(res.routing.zones) == 1
    ra = res.static.rule_areas[0]
    assert (ra.name, ra.layers, ra.forbids, ra.uuid) == (
        "ra",
        ("B.Cu", "F.Cu"),
        ("copperpour", "tracks"),
        "k1",
    )


def test_footprint_keepout_is_ignored_with_warning() -> None:
    extra = (
        '(zone (layer "F.Cu") (name "x") (keepout (tracks not_allowed))'
        " (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1))))"
    )
    r = parse_board(board(footprint("U1", "105 105", extra=extra, uuid="a")))
    assert "footprint_keepout" in kinds(r)
    assert r.static.rule_areas == ()


def test_stackup_present_and_absent() -> None:
    setup = (
        '(stackup (layer "F.SilkS" (type "Top Silk Screen")) (layer "F.Cu" (type "copper") (thickness 0.035))'
        ' (layer "dielectric 1" (type "core") (thickness 1.51) (material "FR4") (epsilon_r 4.5))'
        ' (layer "B.Cu" (type "copper") (thickness 0.035)))'
    )
    su = parse_board(board(setup=setup)).static.stackup
    assert su.board_thickness == 1_600_000
    assert su.copper_layers == ("F.Cu", "B.Cu")
    assert [layer.kind for layer in su.layers] == ["silkscreen", "copper", "core", "copper"]
    assert su.layers[2].epsilon_r_milli == 4500 and su.layers[2].material == "FR4"

    bare = parse_board(board(general="")).static
    assert bare.stackup.copper_layers == ("F.Cu", "In1.Cu", "B.Cu")
    assert bare.stackup.board_thickness == 1_600_000


def test_courtyard_open_chain_gives_hull_and_missing_gives_empty() -> None:
    open_chain = (
        '(fp_line (start 0 0) (end 2 0) (layer "F.CrtYd")) (fp_line (start 2 0) (end 2 2) (layer "F.CrtYd"))'
        '(fp_line (start 2 2) (end 0.5 2) (layer "F.CrtYd"))'
    )
    r = parse_board(board(footprint("U1", "105 105", courtyard=open_chain, uuid="a")))
    assert "courtyard_open" in kinds(r)
    assert len(r.static.footprints[0].courtyard_mount) == 1
    r = parse_board(board(footprint("U1", "105 105", courtyard="", uuid="a")))
    assert "courtyard_missing" in kinds(r)
    assert r.static.footprints[0].courtyard_mount == ()


def test_courtyard_chains_lines_within_one_micrometre() -> None:
    lines = (
        '(fp_line (start 0 0) (end 2 0) (layer "F.CrtYd")) (fp_line (start 2.0005 0) (end 2 2) (layer "F.CrtYd"))'  # noqa: E501
        '(fp_line (start 2 2) (end 0 2) (layer "F.CrtYd")) (fp_line (start 0 2) (end 0 0.0004) (layer "F.CrtYd"))'  # noqa: E501
    )
    r = parse_board(board(footprint("U1", "105 105", courtyard=lines, uuid="a")))
    assert "courtyard_open" not in kinds(r)
    assert len(r.static.footprints[0].courtyard_mount[0]) == 4


def test_courtyard_arc_and_circle_are_tessellated_deterministically() -> None:
    circle = '(fp_circle (center 0 0) (end 1 0) (layer "F.CrtYd"))'
    r = parse_board(board(footprint("U1", "105 105", courtyard=circle, uuid="a")))
    poly = r.static.footprints[0].courtyard_mount[0]
    assert len(poly) >= 8
    assert tuple(poly.pts[0]) == (-MM, 0)  # canonical start: lexicographic minimum vertex
    assert (MM, 0) in map(tuple, poly.pts.tolist())
    assert int(poly.pts[:, 0].max()) == MM and int(poly.pts[:, 1].max()) <= MM
    # half circle arc closed by a line: all vertices on the circle within the sag bound
    arc = '(fp_arc (start 1 0) (mid 0 1) (end -1 0) (layer "F.CrtYd")) (fp_line (start -1 0) (end 1 0) (layer "F.CrtYd"))'  # noqa: E501
    r = parse_board(board(footprint("U1", "105 105", courtyard=arc, uuid="a")))
    arc_poly = r.static.footprints[0].courtyard_mount[0]
    for x, y in arc_poly.pts.tolist():
        assert abs((x * x + y * y) ** 0.5 - MM) < 2


def test_outline_with_arcs_and_hole() -> None:
    outline = OUTLINE + (
        '(gr_rect (start 105 105) (end 110 110) (layer "Edge.Cuts") (uuid "h1"))'
        '(gr_circle (center 115 115) (end 116 115) (layer "Edge.Cuts") (uuid "h2"))'
    )
    o = parse_board(board(outline=outline)).placement.outline
    assert len(o.holes) == 2 and len(o.outer) == 4


def test_open_outline_names_the_gap() -> None:
    bad = OUTLINE.replace(
        '(end 100 100) (layer "Edge.Cuts") (uuid "e4")', '(end 100 101) (layer "Edge.Cuts") (uuid "e4")'
    )
    with pytest.raises(OutlineOpen, match="100"):
        parse_board(board(outline=bad))


def test_missing_outline_falls_back_to_footprint_bbox() -> None:
    r = parse_board(
        board(footprint("U1", "10 20", uuid="a") + footprint("U2", "30 60", uuid="b"), outline="")
    )
    assert "outline_missing" in kinds(r)
    assert r.static.origin == (20 * MM, 40 * MM)
    assert len(r.placement.outline.outer) == 4


def test_edge_cuts_inside_a_footprint_closes_the_outline() -> None:
    outline = (
        '(gr_line (start 100 100) (end 120 100) (layer "Edge.Cuts"))'
        '(gr_line (start 120 100) (end 120 120) (layer "Edge.Cuts"))'
        '(gr_line (start 120 120) (end 100 120) (layer "Edge.Cuts"))'
    )
    side = '(fp_line (start 0 0) (end 0 20) (layer "Edge.Cuts"))'
    r = parse_board(board(footprint("U1", "100 100", extra=side, uuid="a"), outline=outline))
    assert len(r.placement.outline.outer) == 4
    # rotated by 90 degrees the same segment runs along +x/-y instead and cannot close this outline
    side90 = '(fp_line (start 0 0) (end 0 20) (layer "Edge.Cuts"))'
    with pytest.raises(OutlineOpen):
        parse_board(board(footprint("U1", "100 100 90", extra=side90, uuid="a"), outline=outline))


def test_unknown_tokens_are_ignored_and_counted_once() -> None:
    text = board(footprint("U1", "105 105", extra="(frobnicate 1) (zork)", uuid="a")).replace(
        "(paper", "(wibble 3) (paper"
    )
    r = parse_board(text)
    unknown = [w for w in r.warnings if w.kind == "unknown_tokens"]
    assert (
        len(unknown) == 1
        and "board.wibble" in unknown[0].detail
        and "footprint.frobnicate" in unknown[0].detail
    )
    assert "3 unknown tokens" in unknown[0].detail


@pytest.mark.parametrize("version", ["20221018", "20231231"])
def test_old_versions_name_the_version(version: str) -> None:
    with pytest.raises(UnsupportedVersion, match=version):
        parse_board(board(version=version))


def test_not_a_board_and_missing_version() -> None:
    with pytest.raises(ReadError):
        parse_board("(kicad_sch (version 1))")
    with pytest.raises(UnsupportedVersion):
        parse_board("(kicad_pcb (general))")
    with pytest.raises(ReadError):
        parse_board("(kicad_pcb (version 20260206)")


def test_board_too_large() -> None:
    far = (
        footprint("U1", "105 105", uuid="a")
        + '(segment (start 100 100) (end 900000 100) (width 0.2) (layer "F.Cu"))'
    )
    with pytest.raises(BoardTooLarge):
        parse_board(board(far))


def test_numbers_never_pass_through_float() -> None:
    # 0.1234565 mm = 123456.5 nm, half to even -> 123456; a float() detour could give 123457
    body = '(segment (start 100.1234565 100) (end 101 100) (width 0.2) (layer "F.Cu"))'
    r = parse_board(board(body))
    assert (r.routing.tracks[0].start[0] + r.static.origin[0]) == 100_123_456


def test_same_text_same_hash_across_processes_and_seeds() -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from boards import board, footprint;"
        "from copperlint.io.kicad_file.reader import parse_board;"
        "from copperlint.core.model import static_hash;"
        "t = board(footprint('U1','105 106 90', uuid='a') + footprint('U2','110 110', bottom=True, uuid='b'));"  # noqa: E501
        "print(static_hash(parse_board(t).static))"
    )
    outs = set()
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        res = subprocess.run(
            [sys.executable, "-c", code, str(Path(__file__).parent)],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        outs.add(res.stdout.strip())
    assert len(outs) == 1
    here = parse_board(
        board(footprint("U1", "105 106 90", uuid="a") + footprint("U2", "110 110", bottom=True, uuid="b"))
    )
    assert outs == {static_hash(here.static)}


def test_load_board_reads_a_file(tmp_path: Path) -> None:
    p = tmp_path / "b.kicad_pcb"
    p.write_text(board(footprint("U1", "105 105", uuid="a")), encoding="utf-8")
    before = p.read_bytes()
    assert len(load_board(p).static.footprints) == 1
    assert p.read_bytes() == before


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.parent.name)
def test_committed_boards_parse(path: Path) -> None:
    r = load_board(path)
    assert len(r.static.footprints) > 5
    assert r.placement.n == len(r.static.footprints)
    assert len(r.routing.tracks) > 0
    assert len(r.placement.outline.outer) >= 4
    assert all(fp.courtyard_mount or "courtyard_missing" in kinds(r) for fp in r.static.footprints)
    # coordinates are board-local and centred
    assert abs(int(r.placement.x.mean())) < 200 * MM


def test_via_protection_tokens() -> None:
    body = (
        '(via (at 110 110) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (capping yes)'
        " (covering (front yes) (back no)) (plugging (front no) (back yes)) (filling yes)"
        ' (net "A") (uuid "v1"))'
        '(via (at 111 110) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A") (uuid "v2"))'
    )
    v1, v2 = parse_board(board(body)).routing.vias
    assert (v1.filling, v1.capping, v1.plugging, v1.covering) == (True, True, (False, True), (True, False))
    assert (v2.filling, v2.capping, v2.plugging, v2.covering) == (None, None, None, None)


_ZONE = (
    '(zone (net 0) (net_name "GND") (layer "F.Cu") (uuid "{u}") {extra}'
    " (polygon (pts (xy 100 100) (xy 120 100) (xy 120 120) (xy 100 120))) {tail})"
)


@pytest.mark.parametrize(
    ("extra", "tail", "expect"),
    [
        (
            "(connect_pads (clearance 0.2)) (min_thickness 0.25) (fill yes (thermal_gap 0.3) "
            "(thermal_bridge_width 0.4))",
            "",
            (True, False, "thermal", 300_000, 400_000, 250_000, False),
        ),
        (
            "(connect_pads yes (clearance 0.2)) (fill yes (mode hatch) (hatch_thickness 1))",
            "",
            (True, True, "solid", None, None, None, False),
        ),
        (
            "(connect_pads thru_hole_only (clearance 0.2)) (fill (thermal_gap 0.5))",
            "",
            (False, False, "tht_only", 500_000, None, None, False),
        ),
        ("(connect_pads no (clearance 0.2))", "", (False, False, "none", None, None, None, False)),
        ("(attr (teardrop (type padvia)))", "", (False, False, "thermal", None, None, None, True)),
    ],
)
def test_zone_attributes(extra: str, tail: str, expect: tuple[object, ...]) -> None:
    z = parse_board(board(_ZONE.format(u="z1", extra=extra, tail=tail))).routing.zones[0]
    got = (
        z.is_filled,
        z.hatched,
        z.connect_pads,
        z.thermal_gap,
        z.thermal_bridge_width,
        z.min_thickness,
        z.teardrop,
    )
    assert got == expect


def test_pad_zone_overrides_and_die_length() -> None:
    fp = (
        '(footprint "Lib:Part" (layer "F.Cu") (uuid "u1") (at 105 105)'
        '(property "Reference" "U1" (at 0 0 0) (layer "F.SilkS"))'
        ' (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (zone_connect 2) (thermal_bridge_width 0.3)'
        " (thermal_gap 0.25) (die_length 1.5))"
        ' (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (zone_connect 0))'
        ' (pad "3" smd rect (at 4 0) (size 1 1) (layers "F.Cu")))'
    )
    p1, p2, p3 = parse_board(board(fp)).static.footprints[0].pads
    assert (p1.zone_connect, p1.thermal_bridge_width, p1.thermal_gap, p1.die_length) == (
        "solid",
        300_000,
        250_000,
        1_500_000,
    )
    assert (p2.zone_connect, p2.die_length) == ("none", None)
    assert (p3.zone_connect, p3.thermal_gap) == ("inherit", None)


def test_stackup_usage_and_from_file() -> None:
    su = parse_board(board(general="")).static.stackup
    assert su.from_file is False
    assert [layer.usage for layer in su.layers] == ["signal", "signal", "signal"]
    setup = (
        '(stackup (layer "F.Cu" (type "copper") (thickness 0.035))'
        ' (layer "B.Cu" (type "copper") (thickness 0.035)))'
    )
    su = parse_board(board(setup=setup)).static.stackup
    assert su.from_file is True and [layer.usage for layer in su.layers] == ["signal", "signal"]


def _courtyard(polys: list[str]) -> str:
    return "".join(
        f'(fp_poly (pts {p}) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "c{i}"))\n'
        for i, p in enumerate(polys)
    )


_SQ_A = "(xy -1 -0.5) (xy 3 -0.5) (xy 3 1.5) (xy -1 1.5)"
_SQ_B = "(xy 5 5) (xy 6 5) (xy 6 6) (xy 5 6)"


def _hash_with(polys: list[str]) -> str:
    fp = footprint("R1", "105 106", courtyard=_courtyard(polys))
    return static_hash(parse_board(board(fp)).static)


def test_courtyard_item_and_vertex_order_do_not_change_the_static_hash() -> None:
    base = _hash_with([_SQ_A, _SQ_B])
    assert _hash_with([_SQ_B, _SQ_A]) == base
    # other start vertex and reversed winding
    assert _hash_with(["(xy 3 1.5) (xy -1 1.5) (xy -1 -0.5) (xy 3 -0.5)", _SQ_B]) == base
    assert _hash_with(["(xy 3 1.5) (xy 3 -0.5) (xy -1 -0.5) (xy -1 1.5)", _SQ_B]) == base


def test_courtyard_one_nanometre_noise_is_snapped() -> None:
    base = _hash_with([_SQ_A])
    noisy = "(xy -1.000001 -0.499999) (xy 3.000001 -0.5) (xy 2.999999 1.500001) (xy -1 1.5)"
    assert _hash_with([noisy]) == base
    # a real 1 um change is not noise
    assert _hash_with(["(xy -1.001 -0.5) (xy 3 -0.5) (xy 3 1.5) (xy -1 1.5)"]) != base


def test_outline_gap_within_the_kicad_tolerance_is_closed_with_a_warning() -> None:
    small = OUTLINE.replace(
        '(end 100 100) (layer "Edge.Cuts") (uuid "e4")', '(end 100 100.005) (layer "Edge.Cuts") (uuid "e4")'
    )
    r = parse_board(board(outline=small))
    assert [w.kind for w in r.warnings if w.kind == "outline_gap_closed"] == ["outline_gap_closed"]
    too_big = OUTLINE.replace(
        '(end 100 100) (layer "Edge.Cuts") (uuid "e4")', '(end 100 100.02) (layer "Edge.Cuts") (uuid "e4")'
    )
    with pytest.raises(OutlineOpen, match="0.01 mm"):
        parse_board(board(outline=too_big))
