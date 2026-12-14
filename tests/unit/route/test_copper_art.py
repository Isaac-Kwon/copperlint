"""Copper graphics, custom pad primitives, Margin lines and local clearances are obstacles for new copper."""

from __future__ import annotations

from dataclasses import replace

from routed_board_builder import BoardSpec, P, PadSpec, PartSpec, nm, rect

from copperlint.copper import CopperModel
from copperlint.copper.kernels import capsules_overlap
from copperlint.core.model import BoardStatic, CopperArt, LocalClearance, Placement, Routing, static_hash
from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.route import RouteOptions, route_board
from copperlint.solver.wire import Obstacles, WireRules


def board() -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        PartSpec("R1", [PadSpec("1", (0, 0), "A")], at=(2, 5)),
        PartSpec("R2", [PadSpec("1", (0, 0), "A")], at=(12, 5)),
    ]
    return BoardSpec(parts=parts, outline=rect(0, 0, 14, 10)).build()


def art(points: list[tuple[float, float]], filled: bool = False, layer: str = "F.Cu") -> CopperArt:
    return CopperArt(None, None, (layer,), tuple(P(x, y) for x, y in points), nm(0.3), filled, None)


def test_a_graphic_wall_is_never_touched() -> None:
    static, pl, rt = board()
    wall = art([(7, 2), (7, 8)])
    walled = replace(static, copper_art=(wall,))
    res = route_board(walled, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert res.nets[0].status == "routed"
    a, b = wall.points
    for t in res.tracks:
        if t.layer == "F.Cu":
            assert not capsules_overlap(t.start, t.end, t.width + 2 * nm(0.2), a, b, wall.width)
    assert static_hash(walled) == static_hash(static)


def test_blocker_sees_region_margin_and_local_clearance() -> None:
    static, pl, rt = board()

    def why(changed: BoardStatic, y: float) -> str | None:
        obs = Obstacles(changed, pl, rt, CopperModel(changed, pl, rt), WireRules())
        return obs.blocker(0, (P(5, y), P(9, y)), nm(0.2), "B", ())

    assert why(static, 3) is None
    region = art([(6, 2), (8, 2), (8, 4), (6, 4)], filled=True)
    assert "copper graphic" in str(why(replace(static, copper_art=(region,)), 3))
    margin = art([(5, 3.4), (9, 3.4)], layer="Margin")
    assert "margin line" in str(why(replace(static, copper_art=(margin,)), 3))
    wide = replace(static, local_clearances=(LocalClearance(static.footprints[0].key, 0, nm(1.5)),))
    obs = Obstacles(wide, pl, rt, CopperModel(wide, pl, rt), WireRules())
    assert obs.blocker(0, (P(1, 6), P(3, 6)), nm(0.2), "B", ()) is not None


BOARD = """(kicad_pcb (version 20241229)
 (net 0 "") (net 1 "A")
 (footprint "x:jumper" (layer "F.Cu") (uuid "u1") (at 5 5)
  (property "Reference" "JP1" (at 0 0) (layer "F.SilkS"))
  (clearance 0.6)
  (fp_poly (pts (xy -1 -1) (xy 1 -1) (xy 1 1)) (stroke (width 0)) (fill yes) (layer "F.Cu"))
  (pad "1" smd custom (at 0 0) (size 1 0.5) (layers "F.Cu") (net 1 "A")
   (primitives (gr_circle (center 0 0.5) (end 0.5 0.5) (width 0) (fill yes)))))
 (gr_rect (start 1 1) (end 9 9) (stroke (width 1)) (fill no) (layer "F.Cu") (net 1 "A"))
 (gr_line (start 0 0) (end 9 0) (stroke (width 0.1)) (layer "Margin")))
"""


def test_the_reader_collects_art_and_clearances() -> None:
    static = parse_board(BOARD).static
    found = {(a.footprint is not None, a.pad, a.layers, a.filled, a.net) for a in static.copper_art}
    assert found == {
        (True, None, ("F.Cu",), True, None),
        (True, 0, ("F.Cu",), True, "A"),
        (False, None, ("F.Cu",), False, "A"),
        (False, None, ("Margin",), False, None),
    }
    assert [(c.pad, c.clearance) for c in static.local_clearances] == [(0, nm(0.6))]


def test_a_solder_mask_opening_keeps_other_nets_out() -> None:
    static, pl, rt = board()
    opening = art([(6, 4), (8, 4), (8, 6), (6, 6)], filled=True, layer="F.Mask")
    opened = replace(static, copper_art=(opening,))
    obs = Obstacles(opened, pl, rt, CopperModel(opened, pl, rt), WireRules())
    assert "mask opening" in str(obs.blocker(0, (P(5, 5), P(9, 5)), nm(0.2), "A", ()))
    assert obs.blocker(1, (P(5, 5), P(9, 5)), nm(0.2), "A", ()) is None
    assert "mask opening" in str(obs.via_blocker(P(7, 5), nm(0.6), nm(0.3), (0, 1), "A"))
    res = route_board(opened, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert res.nets[0].status == "routed"
    for t in res.tracks:
        if t.layer == "F.Cu":
            assert obs.blocker(0, (t.start, t.end), t.width, "A", ()) is None


MASKED = """(kicad_pcb (version 20241229)
 (setup (pad_to_mask_clearance 0.3))
 (net 0 "") (net 1 "A")
 (footprint "x:r" (layer "F.Cu") (uuid "u1") (at 5 5)
  (property "Reference" "R1" (at 0 0) (layer "F.SilkS"))
  (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 1 "A"))
  (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Mask") (solder_mask_margin 0.5))
  (pad "3" smd rect (at 0 2) (size 1 1) (layers "F.Cu")))
 (gr_rect (start 1 1) (end 9 9) (stroke (width 0.1)) (fill no) (layer "Edge.Cuts")))
"""


def test_the_mask_margin_of_a_pad_is_a_clearance() -> None:
    found = parse_board(MASKED).static.local_clearances
    assert sorted((c.pad, c.clearance) for c in found) == [(0, nm(0.3)), (1, nm(0.5))]


def test_trace_only_routes_a_poured_net_with_tracks() -> None:
    static, pl, rt = board()
    facts = {"nets": [{"name": "A", "kind": "ground"}]}
    res = route_board(static, pl, rt, {}, {}, facts, WireRules(), RouteOptions(trace_only=True))
    assert res.nets[0].method == "trace" and res.nets[0].status == "routed"
    assert res.tracks and not res.zones
