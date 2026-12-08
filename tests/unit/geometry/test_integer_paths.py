"""Integer-pair geometry (outline distance, penetration, distances) against the frozen ``Fraction`` version.

Every case runs both implementations and requires equal results, over rectangles, convex and non-convex
rings, collinear and repeated points, either winding, holes, polygons that swallow a hole, coordinates up to
the model limit, and witness points on shared edges and vertices.
"""

from __future__ import annotations

import random
from fractions import Fraction

import numpy as np
from geometry_fraction_oracle import _point_in_ring as old_point_in_ring  # pyright: ignore[reportPrivateUsage]
from geometry_fraction_oracle import boundary_distance as old_boundary_distance
from geometry_fraction_oracle import dist as old_dist
from geometry_fraction_oracle import gap as old_gap
from geometry_fraction_oracle import outside_distance as old_outside
from geometry_fraction_oracle import overlap_area as old_overlap
from geometry_fraction_oracle import penetration as old_penetration
from geometry_fraction_oracle import through_board as old_through
from hypothesis import given, settings
from hypothesis import strategies as st

from copperlint.core import geometry as new
from copperlint.core.model import Outline, Polygon

LIMIT = (1 << 31) - 1


def poly(pts: list[tuple[int, int]]) -> Polygon:
    return Polygon(np.array(pts, dtype=np.int64))


def rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def star(rng: random.Random, cx: int, cy: int, r: int, k: int) -> Polygon:
    """Star-shaped ring (non-convex), integer vertices, winding either way."""
    pts: list[tuple[int, int]] = []
    for i in range(k):
        rad = rng.randrange(max(1, r // 3), r + 1)
        a = (i + rng.random() * 0.4) * 2 * np.pi / k
        p = (cx + round(rad * np.cos(a)), cy + round(rad * np.sin(a)))
        if p not in pts:
            pts.append(p)
    if len(pts) < 3:
        pts = [(cx, cy), (cx + r, cy), (cx, cy + r)]
    if rng.random() < 0.5:
        pts.reverse()
    return poly(pts)


def check(a: Polygon, b: Polygon, outline: Outline) -> None:
    assert new.outside_distance(a, outline) == old_outside(a, outline)
    try:
        want = old_penetration(a, b)
    except ValueError:  # self-intersecting ring: both must refuse
        try:
            new.penetration(a, b)
        except ValueError:
            return
        raise AssertionError("old raised, new did not") from None
    assert new.penetration(a, b) == want
    assert new.gap(a, b) == old_gap(a, b)
    assert new.boundary_distance(a, b) == old_boundary_distance(a, b)


@given(
    st.integers(0, 100_000),
    st.sampled_from([8, 1_000, 1_000_000, 1 << 28, LIMIT // 4]),
    st.booleans(),
    st.integers(0, 2),
)
@settings(max_examples=400, deadline=None)
def test_random_rings_against_the_fraction_oracle(
    seed: int, scale: int, off_origin: bool, holes: int
) -> None:
    rng = random.Random(seed)
    base = rng.randrange(-LIMIT // 2, LIMIT // 2) if off_origin else 0

    def blob(r: int) -> Polygon:
        cx = base + rng.randrange(-scale, scale + 1)
        cy = base + rng.randrange(-scale, scale + 1)
        return star(rng, cx, cy, max(2, r), rng.randrange(3, 9))

    outer = (
        rect(base - scale, base - scale, base + scale, base + scale) if rng.random() < 0.5 else blob(scale)
    )
    cut = tuple(blob(max(2, scale // rng.randrange(2, 6))) for _ in range(holes))
    outline = Outline(outer, cut)
    check(blob(max(2, scale // 2)), blob(max(2, scale // 2)), outline)


@given(st.integers(0, 100_000))
@settings(max_examples=200, deadline=None)
def test_polygon_straddling_the_outline_and_a_swallowed_hole(seed: int) -> None:
    rng = random.Random(seed)
    s = rng.choice([10, 1000, 1 << 20])
    outer = rect(0, 0, 10 * s, 10 * s)
    hole = rect(3 * s, 3 * s, 4 * s + rng.randrange(0, s), 4 * s + rng.randrange(0, s))
    # a part that edges across a boundary without a vertex outside, or covers the whole cut-out
    x0, y0 = rng.randrange(-s, 8 * s), rng.randrange(-s, 8 * s)
    part = rect(x0, y0, x0 + rng.randrange(1, 6 * s), y0 + rng.randrange(1, 6 * s))
    outline = Outline(outer, (hole,))
    check(part, hole, outline)
    check(rect(2 * s, 2 * s, 5 * s, 5 * s), hole, outline)  # swallows the hole
    # a notched outline: every vertex of the part lies inside, one edge crosses the notch
    notch = poly([(0, 0), (10 * s, 0), (10 * s, 10 * s), (6 * s, 10 * s), (6 * s, 4 * s), (4 * s, 4 * s)])
    check(rect(2 * s, 5 * s, 8 * s, 6 * s), hole, Outline(notch))
    check(rect(2 * s, 3 * s, 8 * s, 7 * s), hole, Outline(notch))


def test_degenerate_collinear_and_repeated_cases() -> None:
    outer = poly([(0, 0), (50, 0), (100, 0), (100, 100), (0, 100)])  # collinear vertex on an edge
    hole = poly([(40, 40), (60, 40), (60, 60), (40, 60)])
    outline = Outline(outer, (hole,))
    cases = [
        poly([(-10, 0), (0, 0), (10, 0)]),  # zero area, on the boundary line
        poly([(0, 0), (50, 0), (100, 0)]),  # collinear along an edge
        poly([(40, 40), (60, 40), (50, 40)]),  # collinear on a hole edge
        poly([(90, 90), (110, 90), (110, 110), (100, 110), (90, 110)]),  # collinear point, leaves a corner
        poly([(-1, 50), (1, 50), (0, 51)]),  # touches the boundary from outside
        poly([(30, 30), (70, 30), (70, 70), (30, 70)]),  # swallows the hole
        poly([(45, 45), (55, 45), (55, 55), (45, 55)]),  # inside the hole
        poly([(0, 0), (100, 0), (100, 100), (0, 100)]),  # equals the outline
    ]
    for a in cases:
        for b in cases:
            check(a, b, outline)


def test_model_limit_coordinates() -> None:
    lo, hi = -LIMIT, LIMIT
    outer = rect(lo, lo, hi, hi)
    hole = rect(-1000, -1000, 1000, 1000)
    outline = Outline(outer, (hole,))
    for a in (
        rect(hi - 5, hi - 5, hi, hi),
        poly([(hi, hi), (hi, hi - 3), (hi - 7, hi)]),
        rect(lo, lo, lo + 1, lo + 1),
        poly([(lo, hi), (hi, lo), (hi - 1, hi)]),
        rect(-2000, -2000, 2000, 2000),
    ):
        for b in (hole, rect(lo, lo, 0, 0), a):
            check(a, b, outline)


@given(st.integers(-(1 << 31), 1 << 31), st.integers(-(1 << 31), 1 << 31), st.integers(1, 1 << 20))
@settings(max_examples=300, deadline=None)
def test_rational_point_in_ring_matches_fraction_point(px: int, py: int, pw: int) -> None:
    rng = random.Random(px ^ py ^ pw)
    r = [(rng.randrange(-50, 50) * 1000, rng.randrange(-50, 50) * 1000) for _ in range(rng.randrange(3, 8))]
    # points on edges and vertices (w large enough to land exactly) and arbitrary rationals
    for fx, fy, w in ((Fraction(px, pw), Fraction(py, pw), pw), (Fraction(r[0][0]), Fraction(r[0][1]), 1)):
        want = old_point_in_ring((fx, fy), r)
        assert (
            new._point_in_ring_h(
                fx.numerator * (w // fx.denominator), fy.numerator * (w // fy.denominator), w, r
            )
            == want
        )  # pyright: ignore[reportPrivateUsage]


@given(st.integers(0, 1 << 62), st.integers(1, 1 << 62))
def test_round_sqrt_pair_ignores_reduction(n: int, d: int) -> None:
    f = Fraction(n, d)
    k = 3
    assert new._round_sqrt_nd(n * k, d * k) == new._round_sqrt_nd(f.numerator, f.denominator)  # pyright: ignore[reportPrivateUsage]


@given(
    st.integers(-LIMIT, LIMIT),
    st.integers(-LIMIT, LIMIT),
    st.integers(-LIMIT, LIMIT),
    st.integers(-LIMIT, LIMIT),
)
def test_dist_and_through_board(x0: int, y0: int, x1: int, y1: int) -> None:
    assert new.dist((x0, y0), (x1, y1)) == old_dist((x0, y0), (x1, y1))
    for t in (0, 1, 1_600_000):
        assert new.through_board((x0, y0), 0, (x1, y1), 1, t) == old_through((x0, y0), 0, (x1, y1), 1, t)
        assert new.through_board((x0, y0), 1, (x1, y1), 1, t) == old_through((x0, y0), 1, (x1, y1), 1, t)


@given(st.integers(0, 100_000), st.sampled_from([8, 1_000, 1_000_000, 1 << 28]), st.booleans())
@settings(max_examples=400, deadline=None)
def test_overlap_area_against_the_fraction_oracle(seed: int, scale: int, off_origin: bool) -> None:
    """Overlap area of random rectangles, convex and non-convex rings, either winding."""
    rng = random.Random(seed)
    base = rng.randrange(-LIMIT // 2, LIMIT // 2) if off_origin else 0

    def blob() -> Polygon:
        cx = base + rng.randrange(-scale, scale + 1)
        cy = base + rng.randrange(-scale, scale + 1)
        if rng.random() < 0.3:
            w, h = rng.randrange(1, scale + 1), rng.randrange(1, scale + 1)
            return rect(cx, cy, cx + w, cy + h)
        return star(rng, cx, cy, max(2, scale), rng.randrange(3, 9))

    a, b = blob(), blob()
    try:
        want = old_overlap(a, b)
    except ValueError:  # self-intersecting ring: both must refuse
        try:
            new.overlap_area(a, b)
        except ValueError:
            return
        raise AssertionError("old raised, new did not") from None
    assert new.overlap_area(a, b) == want
