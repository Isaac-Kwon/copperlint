"""Polygon operations at exact values and at +-1 nm limits."""

import numpy as np

from copperlint.core import geometry as g
from copperlint.core.model import Outline, Polygon

MM = 1_000_000


def poly(*pts: tuple[int, int]) -> Polygon:
    return Polygon(np.array(pts, dtype=np.int64))


def rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return poly((x0, y0), (x1, y0), (x1, y1), (x0, y1))


L_SHAPE = poly((0, 0), (4 * MM, 0), (4 * MM, MM), (MM, MM), (MM, 4 * MM), (0, 4 * MM))


def test_area2_signed() -> None:
    assert g.area2(rect(0, 0, 3, 2)) == 12
    assert g.area2(poly((0, 0), (0, 2), (3, 2), (3, 0))) == -12


def test_overlap_half_offset_squares() -> None:
    assert g.overlap_area(rect(0, 0, MM, MM), rect(MM // 2, 0, 3 * MM // 2, MM)) == 5 * 10**11


def test_overlap_contact_is_zero_and_one_nm_is_not() -> None:
    a = rect(0, 0, MM, MM)
    assert g.overlap_area(a, rect(MM, 0, 2 * MM, MM)) == 0
    assert g.overlap_area(a, rect(MM, MM, 2 * MM, 2 * MM)) == 0
    assert g.overlap_area(a, rect(MM - 1, 0, 2 * MM, MM)) == MM
    assert g.penetration(a, rect(MM, 0, 2 * MM, MM)) == 0
    assert g.penetration(a, rect(MM - 1, 0, 2 * MM, MM)) == 1


def test_overlap_winding_independent() -> None:
    a = rect(0, 0, MM, MM)
    b = poly((MM // 2, 0), (MM // 2, MM), (3 * MM // 2, MM), (3 * MM // 2, 0))
    assert g.overlap_area(a, b) == g.overlap_area(b, a) == 5 * 10**11


def test_overlap_rotated_square_diamond() -> None:
    sq = rect(-MM, -MM, MM, MM)
    diamond = poly((-MM, 0), (0, -MM), (MM, 0), (0, MM))
    assert g.overlap_area(sq, diamond) == 2 * MM * MM  # diamond fully inside
    h = 3 * MM // 2
    big = poly((-h, 0), (0, -h), (h, 0), (0, h))
    # diamond of half-diagonal 1.5 clipped to the square: 4 - 4 * (0.5 * 0.5 / 2) = 3.5 mm2
    assert g.overlap_area(sq, big) == 7 * MM * MM // 2


def test_overlap_rounding_half_even() -> None:
    tri = poly((0, 0), (3, 0), (0, 1))  # area 1.5
    assert g.overlap_area(tri, rect(-1, -1, 10, 10)) == 2
    tri2 = poly((0, 0), (5, 0), (0, 1))  # area 2.5
    assert g.overlap_area(tri2, rect(-1, -1, 10, 10)) == 2


def test_overlap_non_convex() -> None:
    # L shape area 7 mm2; a 2x2 mm square at the elbow covers 1 + 1 + 1 = 3 mm2 of it
    assert g.overlap_area(L_SHAPE, rect(0, 0, 2 * MM, 2 * MM)) == 3 * MM * MM
    # the notch of the L is empty
    assert g.overlap_area(L_SHAPE, rect(MM, MM, 4 * MM, 4 * MM)) == 0
    assert g.overlap_area(L_SHAPE, rect(MM + 1, MM + 1, 4 * MM, 4 * MM)) == 0
    assert g.overlap_area(L_SHAPE, L_SHAPE) == 7 * MM * MM


def test_overlap_disjoint_and_degenerate() -> None:
    assert g.overlap_area(rect(0, 0, 1, 1), rect(5, 5, 6, 6)) == 0
    assert g.overlap_area(poly((0, 0), (5, 0), (10, 0)), rect(0, -1, 10, 1)) == 0


def test_penetration_axis_aligned_min_width() -> None:
    a = rect(0, 0, 3 * MM, 2 * MM)
    b = rect(2 * MM, MM // 2, 5 * MM, 5 * MM)
    assert g.penetration(a, b) == MM  # x overlap 1 mm, y overlap 1.5 mm
    c = rect(MM, -MM, 2 * MM, MM)  # overlaps a, y width 1 mm, x width 1 mm
    assert g.penetration(a, c) == MM


def test_penetration_containment_exact() -> None:
    outer = rect(0, 0, 10, 10)
    inner = rect(2, 3, 4, 5)
    # way out of the container: min over axes of min(b1 - a0, a1 - b0); x: min(4 - 0, 10 - 2) = 4
    assert g.penetration(outer, inner) == 4
    assert g.penetration(inner, outer) == 4


def test_penetration_containment_convex_triangles() -> None:
    big = poly((0, 0), (100, 0), (0, 100))
    small = poly((10, 10), (30, 10), (10, 30))
    # axes: x and y give 30, big's hypotenuse 60 / sqrt 2 = 42.4, small's hypotenuse 40 / sqrt 2 = 28.28
    assert g.penetration(big, small) == 28
    assert g.penetration(small, big) == 28


def test_penetration_non_convex_containment_is_lower_bound_of_the_way_out() -> None:
    # a square inside the corner of the L: the true way out is MM / 2 (move the L up or right); the
    # piece-wise depth never exceeds it and is positive
    inner = rect(MM // 4, MM // 4, MM // 2, MM // 2)
    pen = g.penetration(L_SHAPE, inner)
    assert 0 < pen <= MM // 2
    assert pen == g.penetration(inner, L_SHAPE)


def test_penetration_diagonal_rounding() -> None:
    tri_a = poly((0, 0), (10, 0), (0, 10))
    tri_b = poly((0, 0), (10, 0), (10, 10))
    assert g.penetration(tri_a, tri_b) > 0
    assert g.penetration(tri_a, tri_b) == g.penetration(tri_b, tri_a)


def test_penetration_non_convex_notch() -> None:
    assert g.penetration(L_SHAPE, rect(MM + 1, MM + 1, 4 * MM, 4 * MM)) == 0
    assert g.penetration(L_SHAPE, rect(MM - 1, MM - 1, 4 * MM, 4 * MM)) == 1


def test_gap_rects() -> None:
    a = rect(0, 0, MM, MM)
    assert g.gap(a, rect(MM + 300, 0, 3 * MM, MM)) == 300
    assert g.gap(a, rect(MM, 0, 3 * MM, MM)) == 0
    assert g.gap(a, rect(MM - 1, 0, 3 * MM, MM)) == 0
    assert g.gap(a, rect(MM + 1, 0, 3 * MM, MM)) == 1
    assert g.gap(a, rect(MM + 3, MM + 4, 3 * MM, 3 * MM)) == 5  # corner to corner 3-4-5
    assert g.gap(a, rect(MM + 1, MM + 1, 3 * MM, 3 * MM)) == 1  # sqrt(2) rounds to 1


def test_gap_containment_and_cross_are_zero() -> None:
    assert g.gap(rect(0, 0, 10, 10), rect(2, 2, 4, 4)) == 0
    assert g.gap(rect(2, 2, 4, 4), rect(0, 0, 10, 10)) == 0
    plus_h, plus_v = rect(0, 4, 10, 6), rect(4, 0, 6, 10)
    assert g.gap(plus_h, plus_v) == 0


def test_gap_non_convex_notch() -> None:
    assert g.gap(L_SHAPE, rect(2 * MM, 2 * MM, 3 * MM, 3 * MM)) == MM
    assert g.gap(L_SHAPE, rect(2 * MM + 5, 2 * MM + 5, 3 * MM, 3 * MM)) == MM + 5


def test_gap_half_even_rounding() -> None:
    # distance sqrt(2.25) = 1.5 exactly is impossible with integers; use 3-4-5 scaled by 1/2 via cross
    a = poly((0, 0), (2, 0), (0, 2))
    b = poly((4, 4), (6, 4), (4, 6))
    assert g.gap(a, b) == 4  # (4,4) to the hypotenuse: sqrt(18) = 4.24


def test_point_in() -> None:
    sq = rect(0, 0, 10, 10)
    assert g.point_in((5, 5), sq) == 1
    assert g.point_in((0, 5), sq) == 0
    assert g.point_in((10, 10), sq) == 0
    assert g.point_in((-1, 5), sq) == -1
    assert g.point_in((11, 5), sq) == -1
    assert g.point_in((1, 1), L_SHAPE) == 1
    assert g.point_in((2 * MM, 2 * MM), L_SHAPE) == -1
    assert g.point_in((MM, 2 * MM), L_SHAPE) == 0


def test_segments_cross() -> None:
    assert g.segments_cross((0, 0), (10, 10), (0, 10), (10, 0))
    assert not g.segments_cross((0, 0), (10, 0), (10, 0), (10, 10))  # shared endpoint
    assert not g.segments_cross((0, 0), (10, 0), (5, 0), (5, 10))  # T touch
    assert not g.segments_cross((0, 0), (10, 0), (5, 0), (15, 0))  # collinear overlap
    assert not g.segments_cross((0, 0), (10, 0), (0, 1), (10, 1))
    assert g.segments_cross((0, 0), (2_000_000_000, 1), (1, -1), (1, 2))  # large values stay exact


def test_dist_and_through_board() -> None:
    assert g.dist((0, 0), (3, 4)) == 5
    assert g.dist((0, 0), (1, 1)) == 1
    assert g.dist((0, 0), (0, 0)) == 0
    assert g.through_board((0, 0), 0, (3, 0), 0, 4) == 3
    assert g.through_board((0, 0), 0, (3, 0), 1, 4) == 5
    assert g.through_board((0, 0), 1, (0, 0), 0, 1_600_000) == 1_600_000
    big = 2**31 - 1
    assert g.dist((-big, -big), (big, big)) == 6_074_000_997  # sqrt(2) * (2**32 - 2)


def test_outside_distance() -> None:
    outline = Outline(rect(0, 0, 10 * MM, 10 * MM))
    assert g.outside_distance(rect(MM, MM, 2 * MM, 2 * MM), outline) == 0
    assert g.outside_distance(rect(0, 0, 10 * MM, 10 * MM), outline) == 0  # boundary counts as inside
    assert g.outside_distance(rect(-1, 0, MM, MM), outline) == 1
    assert g.outside_distance(rect(9 * MM, 9 * MM, 10 * MM + 3, 10 * MM + 4), outline) == 5
    assert g.outside_distance(rect(-5, -5, 5, 5), outline) == 7  # corner (-5,-5): hypot 7.07 -> 7


def test_outside_distance_edge_leaves_and_reenters() -> None:
    notch = Outline(
        poly(
            (0, 0),
            (10 * MM, 0),
            (10 * MM, 10 * MM),
            (6 * MM, 10 * MM),
            (6 * MM, 5 * MM),
            (4 * MM, 5 * MM),
            (4 * MM, 10 * MM),
            (0, 10 * MM),
        )
    )
    bridge = rect(MM, 8 * MM, 9 * MM, 9 * MM)  # all vertices inside, spans the notch
    assert g.outside_distance(bridge, notch) > 0


def test_outside_distance_holes_count_as_outside() -> None:
    hole = rect(4 * MM, 4 * MM, 6 * MM, 6 * MM)
    outline = Outline(rect(0, 0, 10 * MM, 10 * MM), (hole,))
    assert g.outside_distance(rect(MM, MM, 2 * MM, 2 * MM), outline) == 0
    assert (
        g.outside_distance(rect(5 * MM, 5 * MM, 7 * MM, 7 * MM), outline) == MM
    )  # corner (5,5) is 1 mm inside the hole
    assert g.outside_distance(rect(3 * MM, 3 * MM, 7 * MM, 7 * MM), outline) > 0  # swallows the hole
    assert g.outside_distance(rect(4 * MM, 4 * MM, 6 * MM, 6 * MM), outline) == MM  # lies on the hole


def test_aabb_pairs() -> None:
    boxes = np.array([[0, 0, 10, 10], [10, 0, 20, 10], [30, 30, 40, 40], [5, 5, 6, 6]], dtype=np.int64)
    assert g.aabb_pairs(boxes).tolist() == [[0, 1], [0, 3]]
    assert g.aabb_pairs(boxes, 10).tolist() == [[0, 1], [0, 3], [1, 3]]
    assert g.aabb_pairs(boxes[:1]).shape == (0, 2)
    assert g.aabb_pairs(np.empty((0, 4), dtype=np.int64)).shape == (0, 2)
    gap_one = np.array([[0, 0, 10, 10], [11, 0, 20, 10]], dtype=np.int64)
    assert g.aabb_pairs(gap_one).shape[0] == 0
    assert g.aabb_pairs(gap_one, 1).tolist() == [[0, 1]]


def test_box_gap_sq_and_gap_pairs() -> None:
    polys = [rect(0, 0, MM, MM), rect(MM + 100, 0, 2 * MM, MM), rect(10 * MM, 0, 11 * MM, MM)]
    boxes = g.polygon_boxes(polys)
    pairs = g.aabb_pairs(boxes, 1000)
    assert pairs.tolist() == [[0, 1]]
    assert g.box_gap_sq(boxes, pairs).tolist() == [100 * 100]
    assert g.gap_pairs(polys, 1000) == [(0, 1, 100)]
    assert g.gap_pairs(polys, 0) == []
    assert g.gap_pairs(polys, 20 * MM) == [(0, 1, 100), (0, 2, 9 * MM), (1, 2, 8 * MM)]


def test_boundary_distance_nested_crossing_and_apart() -> None:
    from copperlint.core.geometry import boundary_distance

    def sq(x0: int, y0: int, x1: int, y1: int) -> Polygon:
        return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))

    outer = sq(0, 0, 10_000, 10_000)
    assert boundary_distance(sq(2_000, 3_000, 4_000, 5_000), outer) == 2_000  # nested: depth of the outline
    assert boundary_distance(sq(9_000, 3_000, 12_000, 5_000), outer) == 0  # outlines cross
    assert boundary_distance(sq(10_000, 3_000, 12_000, 5_000), outer) == 0  # touching
    assert boundary_distance(sq(10_001, 3_000, 12_000, 5_000), outer) == 1  # apart by 1 nm
    assert boundary_distance(outer, sq(2_000, 3_000, 4_000, 5_000)) == 2_000  # symmetric
