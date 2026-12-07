"""Nested Edge.Cuts rings: depth decides outline, cut-out and island."""

from __future__ import annotations

from boards import OUTLINE, board, footprint

from copperlint.io.kicad_file.reader import parse_board

MM = 1_000_000


def rect(x0: float, y0: float, x1: float, y1: float, tag: str) -> str:
    return f'(gr_rect (start {x0} {y0}) (end {x1} {y1}) (layer "Edge.Cuts") (uuid "{tag}"))'


def read(extra: str, parts: str = ""):  # noqa: ANN201
    return parse_board(board(parts, outline=OUTLINE + extra))


def kinds(r) -> list[str]:  # noqa: ANN001
    return [w.kind for w in r.warnings]


def test_hole_with_parts_on_material_is_a_plain_cutout() -> None:
    r = read(rect(105, 105, 110, 110, "h"), footprint("U1", "115 115", uuid="a"))
    o = r.placement.outline
    assert len(o.holes) == 1 and o.outer.pts.max() == 10 * MM
    assert not any(k.startswith("outline_") for k in kinds(r))


def test_parts_all_inside_the_inner_ring_use_it_as_outline_with_a_warning() -> None:
    inner = rect(105, 105, 115, 115, "in")
    parts = footprint("U1", "108 108", uuid="a") + footprint("U2", "112 110", uuid="b")
    r = read(inner, parts)
    o = r.placement.outline
    assert (int(o.outer.pts.min()), int(o.outer.pts.max())) == (-5 * MM, 5 * MM)
    assert o.holes == ()
    assert "outline_nested" in kinds(r)


def test_island_inside_a_cutout_is_an_outline_when_it_holds_the_parts() -> None:
    ring2 = rect(103, 103, 117, 117, "r2")
    ring3 = rect(108, 108, 112, 112, "r3")
    r = read(ring2 + ring3, footprint("U1", "110 110", uuid="a"))
    o = r.placement.outline
    assert (int(o.outer.pts.max()), o.holes) == (2 * MM, ())
    assert "outline_island" in kinds(r)


def test_three_deep_with_parts_on_the_outer_material_keeps_depth_zero() -> None:
    ring2 = rect(103, 103, 117, 117, "r2")
    ring3 = rect(108, 108, 112, 112, "r3")
    r = read(ring2 + ring3, footprint("U1", "101 101", uuid="a"))
    o = r.placement.outline
    assert o.outer.pts.max() == 10 * MM and len(o.holes) == 1
    assert "outline_rings_dropped" in kinds(r)


def test_disjoint_rings_pick_the_one_with_most_parts() -> None:
    far = rect(200, 100, 210, 110, "far")
    parts = footprint("U1", "205 105", uuid="a") + footprint("U2", "206 106", uuid="b")
    parts += footprint("U3", "110 110", uuid="c")
    r = read(far, parts)
    assert "outline_rings_dropped" in kinds(r)
    assert int(r.placement.outline.outer.pts[:, 0].min()) == 45 * MM  # the far ring, local frame


def test_no_parts_keeps_the_outermost_ring() -> None:
    r = read(rect(105, 105, 115, 115, "in"))
    assert r.placement.outline.outer.pts.max() == 10 * MM and len(r.placement.outline.holes) == 1


def test_result_does_not_depend_on_ring_order() -> None:
    parts = footprint("U1", "108 108", uuid="a")
    a = parse_board(board(parts, outline=rect(105, 105, 115, 115, "in") + OUTLINE))
    b = parse_board(board(parts, outline=OUTLINE + rect(105, 105, 115, 115, "in")))
    assert a.placement.outline.outer.pts.tolist() == b.placement.outline.outer.pts.tolist()
