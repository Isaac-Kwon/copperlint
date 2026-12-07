from fractions import Fraction

import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st
from synth import P, nm, rect

from copperlint.copper import (
    Capsule,
    Ring,
    area_vector_3d,
    capsule_polygon_overlap,
    capsules_overlap,
    closest_points,
    flatten_arc,
    point_segment_dist2,
    polyline_covered_length,
    polyline_length,
    segment_polygon_intervals,
    segment_segment_dist2,
    vector_area_magnitude,
)
from copperlint.copper.kernels import GridIndex, idist, isqrt_round, rings_touch
from copperlint.core.model import Polygon


def ring(*pts: tuple[int, int]) -> Ring:
    return Ring(Polygon(np.array(pts, dtype=np.int64)))


def test_isqrt_round_exact() -> None:
    assert [isqrt_round(n) for n in range(0, 13)] == [0, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3]
    assert isqrt_round(10**30) == 10**15
    assert isqrt_round(10**30 + 10**15) == 10**15
    assert isqrt_round(10**30 + 10**15 + 1) == 10**15 + 1


def test_idist() -> None:
    assert idist((0, 0), (3, 4)) == 5
    assert idist((0, 0), (1, 1)) == 1  # 1.414
    assert idist((0, 0), (2, 1)) == 2  # 2.236


def test_point_segment_dist2() -> None:
    assert point_segment_dist2((5, 5), (0, 0), (10, 0)) == 25
    assert point_segment_dist2((-3, 4), (0, 0), (10, 0)) == 25
    assert point_segment_dist2((13, 4), (0, 0), (10, 0)) == 25
    assert point_segment_dist2((1, 1), (0, 0), (3, 3)) == 0
    assert point_segment_dist2((0, 1), (0, 0), (1, 1)) == Fraction(1, 2)
    assert point_segment_dist2((4, 4), (1, 1), (1, 1)) == 18


def test_segment_segment_dist2() -> None:
    assert segment_segment_dist2((0, 0), (10, 0), (5, -5), (5, 5)) == 0  # crossing
    assert segment_segment_dist2((0, 0), (10, 0), (10, 0), (10, 5)) == 0  # touching ends
    assert segment_segment_dist2((0, 0), (10, 0), (3, 4), (8, 4)) == 16  # parallel
    assert segment_segment_dist2((0, 0), (10, 0), (13, 4), (13, 9)) == 25
    assert segment_segment_dist2((0, 0), (4, 0), (2, 0), (9, 0)) == 0  # collinear overlap
    assert segment_segment_dist2((0, 0), (4, 0), (6, 0), (9, 0)) == 4  # collinear gap


def test_capsules_overlap_limit() -> None:
    a1, b1 = (0, 0), (1000, 0)
    # widths 200 and 300: copper touches when centre lines are 250 apart
    assert capsules_overlap(a1, b1, 200, (0, 250), (1000, 250), 300)
    assert not capsules_overlap(a1, b1, 200, (0, 251), (1000, 251), 300)
    # round ends: end to end along a line
    assert capsules_overlap(a1, b1, 200, (1200, 0), (2000, 0), 300)
    assert not capsules_overlap(a1, b1, 200, (1251, 0), (2000, 0), 300)


def test_closest_points() -> None:
    assert closest_points((0, 0), (10, 0), (5, -5), (5, 5)) == ((5, 0), (5, 0))
    pa, pb = closest_points((0, 0), (10, 0), (3, 4), (8, 4))
    assert pa[1] == 0 and pb == (3, 4) and pa == (3, 0)
    # shared end point
    assert closest_points((0, 0), (10, 0), (10, 0), (10, 10)) == ((10, 0), (10, 0))
    # T junction: end of the second on the side of the first
    assert closest_points((0, 0), (10, 0), (4, 7), (4, 0)) == ((4, 0), (4, 0))


SQUARE = ring((0, 0), (10_000, 0), (10_000, 10_000), (0, 10_000))


def test_ring_contains_and_boundary() -> None:
    assert SQUARE.contains((5, 5)) == 1
    assert SQUARE.contains((0, 5)) == 0
    assert SQUARE.contains((10_000, 10_000)) == 0
    assert SQUARE.contains((-1, 5)) == -1
    assert SQUARE.contains_scaled(5, 5, 2) == 1  # (2.5, 2.5)
    assert SQUARE.contains_scaled(-1, 5, 2) == -1


def test_big_ring_contains_matches_small_path() -> None:
    # a 200-vertex staircase ring forces the numpy path
    pts = [(0, 0)]
    for i in range(1, 100):
        pts.append((i * 100, (i - 1) * 100))
        pts.append((i * 100, i * 100))
    pts.append((0, 10_000))
    r = ring(*pts)
    assert r.n > 48
    assert r.contains((50, 60)) == 1
    assert r.contains((9_000, 100)) == -1
    assert r.contains((9_000, 9_500)) == 1
    assert r.contains((300, 200)) == 0


def test_segment_polygon_intervals_basic() -> None:
    f = Fraction
    assert segment_polygon_intervals((-5000, 5000), (15_000, 5000), SQUARE) == [(f(1, 4), f(3, 4))]
    assert segment_polygon_intervals((1000, 5000), (9000, 5000), SQUARE) == [(f(0), f(1))]
    assert segment_polygon_intervals((-5000, -1), (15_000, -1), SQUARE) == []
    # along the boundary counts as inside
    assert segment_polygon_intervals((0, -1000), (0, 11_000), SQUARE) == [(f(1, 12), f(11, 12))]
    # zero length
    assert segment_polygon_intervals((5, 5), (5, 5), SQUARE) == [(f(0), f(1))]
    assert segment_polygon_intervals((-5, 5), (-5, 5), SQUARE) == []


def test_segment_polygon_intervals_hole_bridge() -> None:
    # square with a square hole joined by a zero-width bridge (fractured ring)
    r = ring(
        (0, 0), (10_000, 0), (10_000, 10_000), (0, 10_000), (0, 5_000),
        (4_000, 5_000), (4_000, 6_000), (6_000, 6_000), (6_000, 4_000), (4_000, 4_000), (4_000, 5_000),
        (0, 5_000),
    )  # fmt: skip
    iv = segment_polygon_intervals((1000, 5500), (9000, 5500), r)
    f = Fraction
    assert iv == [(f(0), f(3, 8)), (f(5, 8), f(1))]
    # exactly 2.000 mm of the 8.000 mm line is in the hole
    assert sum((b - a) for a, b in iv) * 8000 == 6000


@given(st.integers(-20, 30), st.integers(-20, 30), st.integers(-20, 30), st.integers(-20, 30))
@settings(max_examples=50, deadline=None)
def test_segment_intervals_agree_with_midpoint_sampling(x0: int, y0: int, x1: int, y1: int) -> None:
    a, b = (x0 * 400, y0 * 400), (x1 * 400, y1 * 400)
    ivs = segment_polygon_intervals(a, b, SQUARE)
    total = sum(t1 - t0 for t0, t1 in ivs)
    # the same quantity by dense exact sampling of 2000 midpoints
    n = 2000
    inside = 0
    for k in range(n):
        t = Fraction(2 * k + 1, 2 * n)
        p = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        if 0 <= p[0] <= 10_000 and 0 <= p[1] <= 10_000:
            inside += 1
    assert abs(float(total) - inside / n) < 2 / n + 1e-9


def test_capsule_polygon_overlap() -> None:
    assert capsule_polygon_overlap((-5000, 5000), (5000, 5000), 100, SQUARE)  # end inside
    assert capsule_polygon_overlap((-5000, 5000), (15_000, 5000), 100, SQUARE)  # crossing
    assert capsule_polygon_overlap((-1000, 5000), (-200, 5000), 400, SQUARE)  # touches by width
    assert not capsule_polygon_overlap((-1000, 5000), (-201, 5000), 400, SQUARE)
    assert capsule_polygon_overlap((5000, 5000), (5000, 5000), 10, SQUARE)  # disc inside


def test_rings_touch() -> None:
    small = ring((9_000, 4_000), (12_000, 4_000), (12_000, 6_000), (9_000, 6_000))
    far = ring((11_000, 0), (12_000, 0), (12_000, 1_000), (11_000, 1_000))
    edge = ring((10_000, 4_000), (11_000, 4_000), (11_000, 6_000), (10_000, 6_000))
    inside = ring((100, 100), (200, 100), (200, 200), (100, 200))
    assert rings_touch(small, SQUARE) and rings_touch(SQUARE, small)
    assert not rings_touch(far, SQUARE)
    assert rings_touch(edge, SQUARE)
    assert rings_touch(inside, SQUARE) and rings_touch(SQUARE, inside)


def test_polyline_covered_length_exact_strip() -> None:
    # a 0.2 mm wide horizontal track across a vertical line: covered length is the width
    line = [(0, -1_000_000), (0, 1_000_000)]
    assert polyline_covered_length(line, [Capsule((-500_000, 0), (500_000, 0), 200_000)]) == 200_000
    # a track that ends in the middle of the line leaves a round end: covered = r + sqrt(r2 - d2) form
    cap = Capsule((-500_000, 0), (0, 0), 200_000)
    assert polyline_covered_length(line, [cap]) == 200_000
    # the line touching only the cap of the track: disc chord at distance 60 um from the centre
    cap2 = Capsule((-500_000, 0), (-60_000, 0), 200_000)
    assert polyline_covered_length(line, [cap2]) == 2 * 80_000  # 3-4-5: half chord sqrt(100^2-60^2) = 80


def test_polyline_covered_length_union_and_closed_ring() -> None:
    sq = [(0, 0), (1_000_000, 0), (1_000_000, 1_000_000), (0, 1_000_000)]
    # two overlapping tracks over the same edge count once
    a = Capsule((-100_000, 0), (300_000, 0), 100_000)
    b = Capsule((200_000, 0), (600_000, 0), 100_000)
    # edge y = 0: a covers [0, 350000], b [150000, 650000] -> 650000 once; the closing edge x = 0 meets a
    # for its first 50000 (half the width)
    assert polyline_covered_length(sq, [a, b], closed=True) == 700_000
    assert polyline_covered_length(sq, [a, b], closed=False) == 650_000
    # a full ring polygon covers its whole boundary
    big = ring((-10, -10), (2_000_000, -10), (2_000_000, 2_000_000), (-10, 2_000_000))
    assert polyline_covered_length(sq, [big], closed=True) == 4_000_000
    assert polyline_covered_length(sq, [big], closed=False) == 3_000_000


def test_area_vector_and_magnitude() -> None:
    rectangle = [(0, 0, 0), (10_000_000, 0, 0), (10_000_000, 5_000_000, 0), (0, 5_000_000, 0)]
    assert area_vector_3d(rectangle) == (0, 0, 2 * 50 * 10**12)
    assert vector_area_magnitude(rectangle) == 50 * 10**12
    assert vector_area_magnitude(rectangle[::-1]) == 50 * 10**12
    # figure of eight cancels
    eight = [(0, 0, 0), (10, 10, 0), (10, 0, 0), (0, 10, 0)]
    assert vector_area_magnitude(eight) == 0
    # vertical loop: 10 mm long, 0.2 mm tall
    v = [(0, 0, 0), (10_000_000, 0, 0), (10_000_000, 0, 200_000), (0, 0, 200_000)]
    assert area_vector_3d(v)[0] == 0 and area_vector_3d(v)[2] == 0
    assert vector_area_magnitude(v) == 2_000_000_000_000
    # translation invariance of a closed polygon
    t = [(x + 7_000_001, y - 3, z + 11) for x, y, z in v]
    assert vector_area_magnitude(t) == vector_area_magnitude(v)


def test_flatten_arc_quarter_circle() -> None:
    r = 5_000_000
    pts = flatten_arc((r, 0), (round(r * 0.70710678), round(r * 0.70710678)), (0, r))
    assert pts[0] == (r, 0) and pts[-1] == (0, r)
    # all points lie on the circle within rounding, chords within 1 um of the arc
    for x, y in pts:
        assert abs(isqrt_round(x * x + y * y) - r) <= 1
    for p, q in zip(pts, pts[1:], strict=False):
        mid = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        assert r - (mid[0] ** 2 + mid[1] ** 2) ** 0.5 <= 1_001
    # length close to the true arc length pi r / 2
    assert abs(polyline_length(pts) - 3.141592653589793 * r / 2) < 5_000
    # reversed arc gives the reversed polyline
    back = flatten_arc((0, r), (round(r * 0.70710678), round(r * 0.70710678)), (r, 0))
    assert back == pts[::-1]


def test_flatten_arc_large_sweeps_and_degenerate() -> None:
    r = 2_000_000
    # three quarters of a turn, through the far point
    pts = flatten_arc((r, 0), (-round(r * 0.70710678), -round(r * 0.70710678)), (0, r))
    # direction: from (r, 0) the arc goes the long way through the lower left
    assert min(y for _, y in pts) < -r * 0.99 or min(x for x, _ in pts) < -r * 0.99
    assert abs(polyline_length(pts) - 3.141592653589793 * r * 1.5) < 20_000
    # collinear points: straight chord
    assert flatten_arc((0, 0), (5, 0), (10, 0)) == [(0, 0), (10, 0)]


def test_flatten_arc_translation_covariant() -> None:
    a, m, b = (5_000_000, 0), (3_535_534, 3_535_534), (0, 5_000_000)
    base = flatten_arc(a, m, b)
    dx, dy = 123_456_789, -98_765_432
    moved = flatten_arc((a[0] + dx, a[1] + dy), (m[0] + dx, m[1] + dy), (b[0] + dx, b[1] + dy))
    assert moved == [(x + dx, y + dy) for x, y in base]


def test_grid_index_sorted_and_cell_independent() -> None:
    g = GridIndex()
    g.insert(7, 0, 0, 5_000_000, 100)
    g.insert(3, 4_000_000, 0, 4_000_100, 100)
    g.insert(9, 9_000_000, 9_000_000, 9_000_100, 9_000_100)
    assert g.query(3_900_000, 0, 4_100_000, 50) == [3, 7]
    assert g.query(0, 8_000_000, 100, 8_100_000) == []
    assert P(1, 1) == (nm(1), nm(1))
    assert rect(0, 0, 1, 1).pts.shape == (4, 2)
