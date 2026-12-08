"""Native ring queries (point in ring, edges in a box) equal the Python ones, for small rings (scanned) and
large rings (interval tree), integer and rational points, also at the edge of the supported range."""

from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("copperlint_native")

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from native_support import both  # noqa: E402  # pyright: ignore[reportMissingImports]

from copperlint.copper.kernels import Ring  # noqa: E402
from copperlint.core.model import Polygon  # noqa: E402

pytestmark = pytest.mark.native

LIMIT = (1 << 31) - 1


@st.composite
def rings(draw: st.DrawFn) -> Ring:
    """Any closed point list, simple or not: both implementations use the same formula on its edges."""
    kind = draw(st.sampled_from(["small", "small", "large", "grid", "rect"]))
    ext = draw(st.sampled_from([6, 40, 50_000, 10_000_000, 1 << 28, LIMIT]))
    if kind == "rect":
        x0, y0 = draw(st.integers(-ext, ext - 1)), draw(st.integers(-ext, ext - 1))
        x1, y1 = draw(st.integers(x0 + 1, ext)), draw(st.integers(y0 + 1, ext))
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    elif kind == "grid":  # a staircase with many collinear and axis-parallel edges (touching cases)
        n = draw(st.integers(3, 80))
        step = max(1, ext // (n + 1))
        pts = [(i * step, (i % 3) * step) for i in range(n)]
        pts.append((n * step, -step))
    else:
        n = draw(st.integers(3, 12) if kind == "small" else st.integers(49, 160))
        pts = [(draw(st.integers(-ext, ext)), draw(st.integers(-ext, ext))) for _ in range(n)]
    while len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        pts = [(0, 0), (4, 0), (0, 4)]
    return Ring(Polygon(np.array(pts, dtype=np.int64)))


@st.composite
def probe(draw: st.DrawFn, ring: Ring) -> tuple[int, int, int]:
    """A point ``(px / den, py / den)``: on a vertex, on an edge, near the ring, or anywhere."""
    den = draw(st.sampled_from([1, 1, 1, 2, 3, 7, 1000, 1 << 20, (1 << 32) - 1, 1 << 40, 1 << 62, 1 << 100]))
    mode = draw(st.sampled_from(["vertex", "edge", "near", "any"]))
    ex = ring.pts[draw(st.integers(0, ring.n - 1))]
    if mode == "vertex":
        px, py = ex[0] * den, ex[1] * den
    elif mode == "edge":
        a = ring.pts[draw(st.integers(0, ring.n - 1))]
        b = ring.pts[(ring.pts.index(a) + 1) % ring.n]
        t = draw(st.integers(0, 4))
        px, py = (a[0] * (4 - t) + b[0] * t) * den // 4, (a[1] * (4 - t) + b[1] * t) * den // 4
    elif mode == "near":
        px = ex[0] * den + draw(st.integers(-3, 3)) * max(1, den // 5)
        py = ex[1] * den + draw(st.integers(-3, 3)) * max(1, den // 5)
    else:
        px = draw(st.integers(-LIMIT, LIMIT)) * den // draw(st.sampled_from([1, 3, 1000]))
        py = draw(st.integers(-LIMIT, LIMIT)) * den // draw(st.sampled_from([1, 3, 1000]))
    return px, py, den


@settings(deadline=None)
@given(data=st.data())
def test_contains(data: st.DataObject) -> None:
    ring = data.draw(rings())
    px, py, den = data.draw(probe(ring))
    if den == 1:
        fast, slow = both(lambda: ring.contains((px, py)))
    else:
        fast, slow = both(lambda: ring.contains_scaled(px, py, den))
    assert fast == slow


@settings(deadline=None)
@given(data=st.data())
def test_edges_in_box(data: st.DataObject) -> None:
    ring = data.draw(rings())
    x0, y0, x1, y1 = ring.bbox
    span = max(x1 - x0, y1 - y0, 1)
    ax = data.draw(st.integers(x0 - span, x1 + span))
    ay = data.draw(st.integers(y0 - span, y1 + span))
    bx = data.draw(st.integers(ax, ax + span))
    by = data.draw(st.integers(ay, ay + span))
    fast, slow = both(lambda: ring.edges_in_box(ax, ay, bx, by))
    assert fast == slow
    assert all(type(v) is int for e in fast for v in e)


def test_rectangle_boundary_and_corners() -> None:
    ring = Ring(Polygon(np.array([(0, 0), (10, 0), (10, 10), (0, 10)], dtype=np.int64)))
    for p, want in (((5, 5), 1), ((0, 5), 0), ((10, 10), 0), ((11, 5), -1), ((5, -1), -1), ((0, 0), 0)):
        fast, slow = both(lambda p=p: ring.contains(p))
        assert fast == slow == want
    fast, slow = both(lambda: ring.contains_scaled(15, 5, 3))  # (5, 5/3)
    assert fast == slow == 1


def test_rational_beyond_128_bits_falls_back() -> None:
    ring = Ring(Polygon(np.array([(0, 0), (10, 0), (10, 10), (0, 10)], dtype=np.int64)))
    den = 1 << 140
    fast, slow = both(lambda: ring.contains_scaled(5 * den, 5 * den, den))
    assert fast == slow == 1


def test_a_big_ring_is_answered_by_the_tree() -> None:
    n = 4000
    pts = [
        (int(1_000_000 * math.cos(2 * math.pi * i / n)), int(1_000_000 * math.sin(2 * math.pi * i / n)))
        for i in range(n)
    ]
    ring = Ring(Polygon(np.array(pts, dtype=np.int64)))
    for p in (
        (0, 0),
        (999_999, 0),
        (1_000_000, 0),
        (1_000_001, 0),
        (0, 999_999),
        (-1_000_000, 0),
        (700_000, 700_000),
    ):
        fast, slow = both(lambda p=p: ring.contains(p))
        assert fast == slow
