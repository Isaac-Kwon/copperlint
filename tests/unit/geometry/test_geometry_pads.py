"""Pad outlines as polygons, arc segment counts, the Decimal sin / cos helper and symmetric penetration."""

import math
from decimal import Decimal, localcontext

import numpy as np
import pytest

from copperlint.core import geometry as g
from copperlint.core.model import Pad, PadKind, PadShape, Polygon

MM = 1_000_000


def pad(shape: PadShape, size: tuple[int, int], ratio: int = 0, angle: int = 0) -> Pad:
    return Pad("1", PadKind.SMD, shape, (0, 0), angle, size, ("F.Cu",), roundrect_ratio_ppm=ratio)


def _box(p: Polygon) -> tuple[int, int, int, int]:
    b = g.polygon_boxes([p])[0]
    return int(b[0]), int(b[1]), int(b[2]), int(b[3])


def _max_chord_error(p: Polygon, centre: tuple[int, int], r: int) -> float:
    """Largest distance of an edge midpoint from the circle (the sagitta of that edge)."""
    pts = p.pts.tolist()
    worst = 0.0
    for i in range(len(pts)):
        mx = (pts[i][0] + pts[i - 1][0]) / 2 - centre[0]
        my = (pts[i][1] + pts[i - 1][1]) / 2 - centre[1]
        worst = max(worst, r - math.hypot(mx, my))
    return worst


def test_arc_segments_rule() -> None:
    assert g.arc_segments(0) == 8  # floor
    assert g.arc_segments(500_000) == 50
    assert g.arc_segments(500_000, multiple=4) == 52
    assert g.arc_segments(10**12) == g.ARC_MAX_SEGMENTS  # cap
    assert g.arc_segments(10**12, cap=None) > g.ARC_MAX_SEGMENTS
    assert g.arc_segments(7_000_000, 5_000, cap=None) == 84  # the reader's courtyard rule
    with pytest.raises(ValueError):
        g.arc_segments(-1)


@pytest.mark.parametrize("r", [50_000, 150_000, 500_000, 2_500_000, 20_000_000])
def test_arc_segments_keep_the_chord_error_near_one_micron(r: int) -> None:
    n = g.arc_segments(r)
    sag = r * (1 - math.cos(math.pi / n))
    assert sag <= g.ARC_MAX_CHORD_ERROR_NM * 1.05 or n == 8


def test_dec_sincos_values() -> None:
    s, c = g.dec_sincos(Decimal(0))
    assert (s, c) == (0, 1)
    with localcontext() as ctx:
        ctx.prec = 50
        s, c = g.dec_sincos(g.DEC_PI / 6)
        assert abs(s - Decimal("0.5")) < Decimal("1e-25")
        s, c = g.dec_sincos(-g.DEC_TWO_PI * 3 + g.DEC_PI / 2)  # range reduction
        assert abs(s - 1) < Decimal("1e-25") and abs(c) < Decimal("1e-25")


def test_rect_pad_polygon_equals_pad_box() -> None:
    p = pad(PadShape.RECT, (1_000_001, 500_000))
    for rot in (0, 90_000, 30_500):
        a = g.pad_polygon_on_board(p, 123, -77, rot, 0)
        b = g.pad_box_on_board(p, 123, -77, rot, 0)
        assert np.array_equal(a.pts, b.pts)


def test_circle_pad_polygon() -> None:
    p = pad(PadShape.CIRCLE, (MM, MM))
    poly = g.pad_polygon_on_board(p, 0, 0, 0, 0)
    assert len(poly.pts) == g.arc_segments(MM // 2, multiple=4) == 52
    assert _box(poly) == (-500_000, -500_000, 500_000, 500_000)
    assert g.area2(poly) > 0
    assert _max_chord_error(poly, (0, 0), 500_000) <= g.ARC_MAX_CHORD_ERROR_NM
    area = g.area2(poly) / 2
    assert 0.995 * math.pi * 500_000**2 < area < math.pi * 500_000**2


def test_oval_pad_polygon_is_a_stadium() -> None:
    p = pad(PadShape.OVAL, (2 * MM, MM))
    poly = g.pad_polygon_on_board(p, 0, 0, 0, 0)
    assert _box(poly) == (-MM, -500_000, MM, 500_000)
    # a point on the straight part and the centre are inside, the box corner is outside
    assert g.point_in((0, 499_999), poly) == 1
    assert g.point_in((MM - 1, 400_000), poly) == -1
    rot = g.pad_polygon_on_board(p, 0, 0, 90_000, 0)
    assert _box(rot) == (-500_000, -MM, 500_000, MM)


def test_roundrect_pad_polygon() -> None:
    p = pad(PadShape.ROUNDRECT, (2 * MM, MM), ratio=250_000)  # radius 0.25 * 1 mm
    poly = g.pad_polygon_on_board(p, 10, 20, 0, 0)
    assert _box(poly) == (10 - MM, 20 - 500_000, 10 + MM, 20 + 500_000)
    box_area = 2 * MM * MM
    corner_loss = (4 - math.pi) * 250_000**2
    assert abs(g.area2(poly) / 2 - (box_area - corner_loss)) < 0.03 * corner_loss
    assert g.point_in((10 + MM - 1, 20 + 500_000 - 1), poly) == -1  # cut corner
    assert g.point_in((10 + MM - 1, 20), poly) == 1


def test_roundrect_ratio_zero_is_a_rectangle() -> None:
    p = pad(PadShape.ROUNDRECT, (MM, MM), ratio=0)
    assert len(g.pad_polygon_on_board(p, 0, 0, 0, 0).pts) == 4


def test_chamfered_rect_pad_polygon() -> None:
    p = pad(PadShape.CHAMFERED_RECT, (2 * MM, MM), ratio=200_000)  # cut 0.2 mm
    poly = g.pad_polygon_on_board(p, 0, 0, 0, 0)
    assert len(poly.pts) == 8
    assert g.area2(poly) // 2 == 2 * MM * MM - 4 * (200_000 * 200_000 // 2)


def test_pad_polygon_mirror_and_rotation_symmetry() -> None:
    p = pad(PadShape.ROUNDRECT, (2 * MM, MM), ratio=250_000, angle=90_000)
    top = g.pad_polygon_on_board(p, 0, 0, 0, 0)
    assert _box(top) == (-500_000, -MM, 500_000, MM)
    bottom = g.pad_polygon_on_board(p, 0, 0, 0, 1)  # mirrored footprint: absolute angle -90 deg
    assert _box(bottom) == (-500_000, -MM, 500_000, MM)


def test_trapezoid_and_custom_fall_back_to_the_box() -> None:
    p = pad(PadShape.TRAPEZOID, (MM, 500_000))
    assert np.array_equal(
        g.pad_polygon_on_board(p, 5, 6, 12_000, 0).pts, g.pad_box_on_board(p, 5, 6, 12_000, 0).pts
    )


def test_pad_polygon_is_deterministic_and_in_the_box() -> None:
    p = pad(PadShape.CIRCLE, (1_234_567, 1_234_567))
    a = g.pad_polygon_on_board(p, 0, 0, 33_300, 0)
    b = g.pad_polygon_on_board(p, 0, 0, 33_300, 0)
    assert np.array_equal(a.pts, b.pts)
    box = g.pad_box_on_board(p, 0, 0, 33_300, 0)
    assert g.overlap_area(a, box) == g.area2(a) // 2 or abs(g.overlap_area(a, box) - g.area2(a) // 2) <= 1


def _d4(p: Polygon, k: int, mirror: bool, dx: int, dy: int, start: int, rev: bool) -> Polygon:
    pts = [(int(a), int(b)) for a, b in p.pts.tolist()]
    pts = pts[start % len(pts) :] + pts[: start % len(pts)]
    if rev:
        pts = pts[::-1]
    out = []
    for u, v in pts:
        if mirror:
            v = -v
        for _ in range(k):
            u, v = v, -u
        out.append((u + dx, v + dy))
    return Polygon(np.array(out, dtype=np.int64))


PLUS = Polygon(
    np.array(
        [(MM, 0), (2 * MM, 0), (2 * MM, MM), (3 * MM, MM), (3 * MM, 2 * MM), (2 * MM, 2 * MM)]
        + [(2 * MM, 3 * MM), (MM, 3 * MM), (MM, 2 * MM), (0, 2 * MM), (0, MM), (MM, MM)],
        dtype=np.int64,
    )
)
L_SHAPE = Polygon(
    np.array([(0, 0), (4 * MM, 0), (4 * MM, MM), (MM, MM), (MM, 4 * MM), (0, 4 * MM)], dtype=np.int64)
)
PROBE = Polygon(np.array([(500_000, 700_000), (2_300_000, 900_000), (1_400_000, 2_600_000)], dtype=np.int64))


@pytest.mark.parametrize("shape", [PLUS, L_SHAPE], ids=["plus", "l"])
def test_symmetric_non_convex_penetration_is_invariant_under_every_move(shape: Polygon) -> None:
    ref = g.penetration(shape, PROBE)
    assert ref > 0
    for k in range(4):
        for mirror in (False, True):
            for start in range(len(shape.pts)):
                for rev in (False, True):
                    a = _d4(shape, k, mirror, 7, -9, start, rev)
                    b = _d4(PROBE, k, mirror, 7, -9, 0, False)
                    assert g.penetration(a, b) == ref
                    assert g.penetration(b, a) == ref
