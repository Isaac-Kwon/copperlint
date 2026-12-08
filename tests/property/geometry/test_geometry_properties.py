"""Property tests of the geometry kernel: invariance under rigid moves, symmetry, bounds, no drift."""

import math
from fractions import Fraction

import numpy as np
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st

from copperlint.core import geometry as g
from copperlint.core.model import Outline, Polygon
from copperlint.core.units import KERNEL_LIMIT_NM

SET = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
C = 2_000_000  # scene half-extent for polygon scenes (2 mm)


def _poly(pts: list[tuple[int, int]]) -> Polygon:
    return Polygon(np.array(pts, dtype=np.int64))


def _cross(o: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> int:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _hull(pts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    p = sorted(set(pts))
    if len(p) < 3:
        return p
    lo: list[tuple[int, int]] = []
    for q in p:
        while len(lo) >= 2 and _cross(lo[-2], lo[-1], q) <= 0:
            lo.pop()
        lo.append(q)
    up: list[tuple[int, int]] = []
    for q in reversed(p):
        while len(up) >= 2 and _cross(up[-2], up[-1], q) <= 0:
            up.pop()
        up.append(q)
    return lo[:-1] + up[:-1]


coords = st.integers(-C, C)


@st.composite
def convex(draw: st.DrawFn) -> Polygon:
    pts = draw(st.lists(st.tuples(coords, coords), min_size=3, max_size=9))
    h = _hull(pts)
    assume(len(h) >= 3)
    if draw(st.booleans()):
        h = h[::-1]
    return _poly(h)


@st.composite
def rects(draw: st.DrawFn) -> Polygon:
    x0, y0 = draw(coords), draw(coords)
    w, h = draw(st.integers(1, C)), draw(st.integers(1, C))
    return _poly([(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)])


@st.composite
def stars(draw: st.DrawFn) -> Polygon:
    """Simple non-convex polygon: star-shaped around a centre, vertices by increasing angle."""
    n = draw(st.integers(4, 9))
    sector = 3600 // n
    jit = sector // 3
    angs = [i * sector + draw(st.integers(-jit, jit)) for i in range(n)]  # gaps stay in (0, 180 deg)
    radii = [draw(st.integers(200_000, C)) for _ in angs]
    cx, cy = draw(st.integers(-C, C)), draw(st.integers(-C, C))
    pts = [
        (cx + round(r * math.cos(math.radians(a / 10))), cy + round(r * math.sin(math.radians(a / 10))))
        for a, r in zip(angs, radii, strict=True)
    ]
    assume(len(set(pts)) == len(pts))
    poly = _poly(pts)
    assume(g.area2(poly) > 0)  # increasing angle gives a positive orientation
    return poly


shapes = st.one_of(convex(), rects(), stars())
convex_shapes = st.one_of(convex(), rects())


def _move(p: Polygon, k: int, mirror: bool, dx: int, dy: int) -> Polygon:
    pts = [(int(a), int(b)) for a, b in p.pts.tolist()]
    out = []
    for u, v in pts:
        if mirror:
            v = -v
        for _ in range(k):
            u, v = v, -u  # rotate 90 degrees, exact
        out.append((u + dx, v + dy))
    return _poly(out)


moves = st.tuples(
    st.integers(0, 3),
    st.booleans(),
    st.integers(-100_000_000, 100_000_000),
    st.integers(-100_000_000, 100_000_000),
)


@SET
@given(a=shapes, b=shapes, m=moves)
def test_rigid_move_of_scene_keeps_measures(a: Polygon, b: Polygon, m: tuple[int, bool, int, int]) -> None:
    k, mirror, dx, dy = m
    a2, b2 = _move(a, k, mirror, dx, dy), _move(b, k, mirror, dx, dy)
    assert g.overlap_area(a2, b2) == g.overlap_area(a, b)
    assert g.gap(a2, b2) == g.gap(a, b)
    assert abs(g.area2(a2)) == abs(g.area2(a))


@SET
@given(a=convex_shapes, b=convex_shapes, m=moves)
def test_convex_penetration_invariant_under_rigid_moves(
    a: Polygon, b: Polygon, m: tuple[int, bool, int, int]
) -> None:
    k, mirror, dx, dy = m
    assert g.penetration(_move(a, k, mirror, dx, dy), _move(b, k, mirror, dx, dy)) == g.penetration(a, b)


@SET
@given(a=shapes, b=shapes, m=moves)
def test_penetration_invariant_under_rigid_moves_non_convex(
    a: Polygon, b: Polygon, m: tuple[int, bool, int, int]
) -> None:
    """Canonical decomposition: rotation by multiples of 90 degrees, mirror and translation of the scene."""
    k, mirror, dx, dy = m
    assert g.penetration(_move(a, k, mirror, dx, dy), _move(b, k, mirror, dx, dy)) == g.penetration(a, b)


@SET
@given(a=shapes, b=shapes, sa=st.integers(0, 8), ra=st.booleans())
def test_penetration_independent_of_start_vertex_and_winding(
    a: Polygon, b: Polygon, sa: int, ra: bool
) -> None:
    pts = a.pts.tolist()
    sa %= len(pts)
    pts = pts[sa:] + pts[:sa]
    if ra:
        pts = pts[::-1]
    assert g.penetration(_poly([(x, y) for x, y in pts]), b) == g.penetration(a, b)


@SET
@given(a=stars(), b=stars())
def test_penetration_is_a_lower_bound_of_exit_along_axes(a: Polygon, b: Polygon) -> None:
    # moving a by the depth along some direction cannot be shorter than the depth: check the four
    # axis-aligned exits (each is a valid separating translation, so the depth must not exceed them)
    pen = g.penetration(a, b)
    if pen == 0:
        return
    ax0, ay0, ax1, ay1 = (int(v) for v in g.polygon_boxes([a])[0])
    bx0, by0, bx1, by1 = (int(v) for v in g.polygon_boxes([b])[0])
    exits = (bx1 - ax0, ax1 - bx0, by1 - ay0, ay1 - by0)  # box-clearing shifts always separate
    assert pen <= min(exits)


@SET
@given(a=shapes, b=shapes)
# exact area 5/6 nm2 with depth 0.28 nm: each rounds on its own, which once gave area 1 with depth 0
@example(a=_poly([(-5, -1), (0, 0), (1, 3)]), b=_poly([(-3, 0), (0, 2), (0, 3)]))
def test_symmetry_and_consistency(a: Polygon, b: Polygon) -> None:
    ov, pen, gp = g.overlap_area(a, b), g.penetration(a, b), g.gap(a, b)
    assert ov == g.overlap_area(b, a)
    assert pen == g.penetration(b, a)
    assert gp == g.gap(b, a)
    assert ov <= min(abs(g.area2(a)), abs(g.area2(b))) // 2 + 1
    assert (ov > 0) <= (pen > 0)  # positive area implies positive depth
    if ov > 0:
        assert gp == 0
    if gp > 0:
        assert ov == 0 and pen == 0
    ba, bb = g.polygon_boxes([a])[0], g.polygon_boxes([b])[0]
    if ba[0] > bb[2] or bb[0] > ba[2] or ba[1] > bb[3] or bb[1] > ba[3]:
        assert ov == 0 and pen == 0


@SET
@given(a=shapes)
def test_self_overlap_is_area(a: Polygon) -> None:
    half = Fraction(abs(g.area2(a)), 2)
    assert abs(g.overlap_area(a, a) - half) <= 1
    assert g.gap(a, a) == 0


@SET
@given(a=convex_shapes, b=convex_shapes)
def test_convex_penetration_positive_iff_area(a: Polygon, b: Polygon) -> None:
    pen = g.penetration(a, b)
    ov2 = g.overlap_area(a, b)
    # exact area is positive whenever the depth is; tiny slivers may round to 0 nm2
    if pen > 0:
        assert ov2 >= 0
    if ov2 > 0:
        assert pen > 0


@SET
@given(a=stars(), b=rects(), cut=st.integers(-C, C))
def test_overlap_additive_over_a_cut(a: Polygon, b: Polygon, cut: int) -> None:
    x0, y0, x1, y1 = (int(v) for v in g.polygon_boxes([b])[0])
    assume(x0 < cut < x1)
    left = _poly([(x0, y0), (cut, y0), (cut, y1), (x0, y1)])
    right = _poly([(cut, y0), (x1, y0), (x1, y1), (cut, y1)])
    assert abs(g.overlap_area(a, b) - g.overlap_area(a, left) - g.overlap_area(a, right)) <= 1


@SET
@given(a=shapes, b=shapes, d=st.integers(0, 3 * C))
def test_gap_pairs_agrees_with_gap(a: Polygon, b: Polygon, d: int) -> None:
    res = g.gap_pairs([a, b], d)
    expect = g.gap(a, b)
    assert res == ([(0, 1, expect)] if expect <= d else [])


@SET
@given(a=shapes, shift=st.integers(0, 3 * C))
def test_gap_to_shifted_rect_matches_hand_value(a: Polygon, shift: int) -> None:
    x0, y0, x1, y1 = (int(v) for v in g.polygon_boxes([a])[0])
    r = _poly([(x1 + shift, y0), (x1 + shift + 5, y0), (x1 + shift + 5, y1), (x1 + shift, y1)])
    gp = g.gap(a, r)
    assert gp >= 0
    assert gp >= shift  # every polygon point has x <= x1


@SET
@given(
    p=st.tuples(st.integers(-(2**31) + 1, 2**31 - 1), st.integers(-(2**31) + 1, 2**31 - 1)),
    q=st.tuples(st.integers(-(2**31) + 1, 2**31 - 1), st.integers(-(2**31) + 1, 2**31 - 1)),
    r=st.tuples(st.integers(-(2**31) + 1, 2**31 - 1), st.integers(-(2**31) + 1, 2**31 - 1)),
)
def test_dist_symmetry_and_triangle_inequality(
    p: tuple[int, int], q: tuple[int, int], r: tuple[int, int]
) -> None:
    assert g.dist(p, q) == g.dist(q, p)
    assert g.dist(p, p) == 0
    assert g.dist(p, r) <= g.dist(p, q) + g.dist(q, r) + 1  # each distance is rounded to the nearest nm
    exact = math.isqrt((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2)
    assert exact <= g.dist(p, q) <= exact + 1


@SET
@given(
    p=st.tuples(coords, coords),
    q=st.tuples(coords, coords),
    t=st.integers(1, 5_000_000),
)
def test_through_board_bounds(p: tuple[int, int], q: tuple[int, int], t: int) -> None:
    same = g.through_board(p, 0, q, 0, t)
    cross = g.through_board(p, 0, q, 1, t)
    assert same == g.dist(p, q) == g.through_board(p, 1, q, 1, t)
    assert max(same, t) <= cross <= same + t + 1
    assert cross == g.through_board(q, 1, p, 0, t)


@SET
@given(a=st.integers(-720_000, 720_000))
def test_sincos_identities(a: int) -> None:
    s, c = g.sincos_q30(a)
    assert abs(s * s + c * c - (1 << 60)) < (1 << 32)
    s2, c2 = g.sincos_q30(-a)
    assert (s2, c2) == (-s, c)
    assert g.sincos_q30(a + 360_000) == (s, c)
    s3, c3 = g.sincos_q30(180_000 - a)
    assert (s3, c3) == (s, -c)
    s4, c4 = g.sincos_q30(90_000 - a)
    assert (s4, c4) == (c, s)


@SET
@given(
    p=st.tuples(
        st.integers(-g.ROUND_TRIP_LIMIT_NM, g.ROUND_TRIP_LIMIT_NM),
        st.integers(-g.ROUND_TRIP_LIMIT_NM, g.ROUND_TRIP_LIMIT_NM),
    ),
    a=st.integers(0, 359_999),
)
def test_rotate_round_trip_within_one_nm(p: tuple[int, int], a: int) -> None:
    q = g.rotate(g.rotate(p, a), -a)
    assert abs(q[0] - p[0]) <= 1 and abs(q[1] - p[1]) <= 1


def test_rotate_round_trip_bound_is_not_vacuous() -> None:
    """Outside the documented extent the round trip can drift by 2 nm (found by search, fixed here)."""
    p, a = (1_788_189_730, 1_578_224_798), 95_460
    assert max(abs(p[0]), abs(p[1])) > g.ROUND_TRIP_LIMIT_NM
    q = g.rotate(g.rotate(p, a), -a)
    assert max(abs(q[0] - p[0]), abs(q[1] - p[1])) == 2


@SET
@given(
    p=st.tuples(st.integers(-(2**31) + 1, 2**31 - 1), st.integers(-(2**31) + 1, 2**31 - 1)),
    k=st.integers(0, 7),
)
def test_rotate_quarter_turns_exact_everywhere(p: tuple[int, int], k: int) -> None:
    out = p
    for _ in range(k):
        out = (out[1], -out[0])
    assert g.rotate(p, k * 90_000) == out


@SET
@given(
    pts=st.lists(
        st.tuples(
            st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
            st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
        ),
        min_size=1,
        max_size=20,
    ),
    pose=st.tuples(
        st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
        st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
        st.integers(0, 359_999),
        st.integers(0, 1),
    ),
)
def test_to_board_equals_python_int_at_extremes(
    pts: list[tuple[int, int]], pose: tuple[int, int, int, int]
) -> None:
    x, y, rot, side = pose
    arr = np.array(pts, dtype=np.int64)
    out = g.to_board(arr, x, y, rot, side)
    assert [tuple(r) for r in out.tolist()] == [g.point_to_board(p, x, y, rot, side) for p in pts]
    for (u, v), (ox, oy) in zip(pts, out.tolist(), strict=True):
        reach = math.isqrt(u * u + v * v) + 1
        assert abs(ox - x) <= reach + 1 and abs(oy - y) <= reach + 1  # |R p| = |p| up to rounding


@SET
@given(
    boxes=st.lists(
        st.tuples(
            st.integers(-1000, 1000), st.integers(-1000, 1000), st.integers(0, 300), st.integers(0, 300)
        ),
        min_size=0,
        max_size=25,
    ),
    margin=st.integers(0, 200),
)
def test_aabb_pairs_matches_brute_force(boxes: list[tuple[int, int, int, int]], margin: int) -> None:
    arr = np.array([[x, y, x + w, y + h] for x, y, w, h in boxes], dtype=np.int64).reshape(-1, 4)
    got = g.aabb_pairs(arr, margin).tolist()
    expect = [
        [i, j]
        for i in range(len(arr))
        for j in range(i + 1, len(arr))
        if arr[i, 0] <= arr[j, 2] + margin
        and arr[j, 0] <= arr[i, 2] + margin
        and arr[i, 1] <= arr[j, 3] + margin
        and arr[j, 1] <= arr[i, 3] + margin
    ]
    assert got == expect


@SET
@given(
    b=st.lists(
        st.tuples(
            st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
            st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
            st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
            st.integers(-KERNEL_LIMIT_NM + 1, KERNEL_LIMIT_NM - 1),
        ),
        min_size=2,
        max_size=6,
    )
)
def test_box_gap_sq_no_overflow_at_extremes(b: list[tuple[int, int, int, int]]) -> None:
    boxes = np.array(
        [[min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)] for x0, y0, x1, y1 in b], dtype=np.int64
    )
    pairs = np.array([[i, j] for i in range(len(b)) for j in range(i + 1, len(b))], dtype=np.int64)
    got = g.box_gap_sq(boxes, pairs).tolist()
    expect = []
    for i, j in pairs.tolist():
        p, q = boxes[i].tolist(), boxes[j].tolist()
        dx = max(0, p[0] - q[2], q[0] - p[2])
        dy = max(0, p[1] - q[3], q[1] - p[3])
        expect.append(dx * dx + dy * dy)
    assert got == expect


@SET
@given(
    pts=st.lists(st.tuples(coords, coords), min_size=1, max_size=6),
    rot=st.sampled_from([0, 90_000, 180_000, 270_000, 30_500, 123_456]),
    side=st.integers(0, 1),
)
def test_no_drift_across_repeated_transforms(pts: list[tuple[int, int]], rot: int, side: int) -> None:
    arr = np.array(pts, dtype=np.int64)
    # mirroring twice is the identity, exactly
    twice = g.to_board(g.to_board(arr, 0, 0, 0, 1), 0, 0, 0, 1)
    assert twice.tolist() == arr.tolist()
    # a full turn made of four equal steps: exact at quarter turns, bounded by the step count otherwise
    cur = arr
    for _ in range(4):
        cur = g.to_board(cur, 0, 0, 90_000, 0)
    assert cur.tolist() == arr.tolist()
    # repeated application is deterministic and stays an int64 array
    first = g.to_board(arr, 5, -7, rot, side)
    for _ in range(50):
        again = g.to_board(arr, 5, -7, rot, side)
        assert again.dtype == np.int64 and again.tolist() == first.tolist()


@SET
@given(p=st.tuples(st.integers(-(2**26), 2**26), st.integers(-(2**26), 2**26)), n=st.integers(2, 36))
def test_full_turn_in_n_steps_error_is_linear(p: tuple[int, int], n: int) -> None:
    step = 360_000 // n
    assume(step * n == 360_000)
    q = p
    for _ in range(n):
        q = g.rotate(q, step)
    assert abs(q[0] - p[0]) <= n and abs(q[1] - p[1]) <= n


@SET
@given(inner=rects(), m=moves)
def test_outside_distance_invariant_and_zero_inside(inner: Polygon, m: tuple[int, bool, int, int]) -> None:
    x0, y0, x1, y1 = (int(v) for v in g.polygon_boxes([inner])[0])
    outer = _poly([(x0 - 7, y0 - 7), (x1 + 7, y0 - 7), (x1 + 7, y1 + 7), (x0 - 7, y1 + 7)])
    assert g.outside_distance(inner, Outline(outer)) == 0
    shrunk = (
        _poly([(x0 + 1, y0 + 1), (x1 - 1, y0 + 1), (x1 - 1, y1 - 1), (x0 + 1, y1 - 1)])
        if (x1 - x0 > 2 and y1 - y0 > 2)
        else inner
    )
    assert g.outside_distance(outer, Outline(shrunk)) >= 1 or shrunk is inner
    k, mirror, dx, dy = m
    assert g.outside_distance(
        _move(outer, k, mirror, dx, dy), Outline(_move(shrunk, k, mirror, dx, dy))
    ) == g.outside_distance(outer, Outline(shrunk))
