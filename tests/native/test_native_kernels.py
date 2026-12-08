"""Native geometry, broad-phase and assignment kernels give exactly the Python results (hypothesis, edge
values near the kernel limit). The whole file skips when the native module is not built."""

from __future__ import annotations

from typing import Any

import pytest

nat: Any = pytest.importorskip("copperlint_native")

import numpy as np  # noqa: E402
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from native_support import both, python_only  # noqa: E402  # pyright: ignore[reportMissingImports]

from copperlint.core import geometry as g  # noqa: E402
from copperlint.core.model import Polygon  # noqa: E402
from copperlint.rules.builtin import _courtyard as cy  # noqa: E402
from copperlint.rules.builtin import _prox as prox  # noqa: E402

pytestmark = pytest.mark.native
SET = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
KERNEL = 1 << 30  # native range: |coord| < KERNEL
COORD = 1 << 31  # model range: |coord| < COORD

# --------------------------------------------------------------------------- strategies


@st.composite
def extent(draw: st.DrawFn) -> int:
    """Half-extent of the coordinate window: tiny, board scale, near the kernel limit, past it."""
    return draw(st.sampled_from([8, 1_000, 50_000_000, 1 << 28, KERNEL - 1, COORD - 1]))


def _hull(pts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts

    def cross(o: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> int:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lo: list[tuple[int, int]] = []
    for p in pts:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    up: list[tuple[int, int]] = []
    for p in reversed(pts):
        while len(up) >= 2 and cross(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def _poly(ring: list[tuple[int, int]]) -> Polygon:
    return Polygon(np.array(ring, dtype=np.int64))


@st.composite
def rect_ring(draw: st.DrawFn, ext: int) -> list[tuple[int, int]]:
    x0 = draw(st.integers(-ext, ext - 1))
    y0 = draw(st.integers(-ext, ext - 1))
    x1 = draw(st.integers(x0 + 1, min(ext, x0 + 2 * ext)))
    y1 = draw(st.integers(y0 + 1, min(ext, y0 + 2 * ext)))
    ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if draw(st.booleans()):
        ring.reverse()
    k = draw(st.integers(0, 3))
    return ring[k:] + ring[:k]


@st.composite
def convex_ring(draw: st.DrawFn, ext: int) -> list[tuple[int, int]]:
    n = draw(st.integers(3, 12))
    pts = [(draw(st.integers(-ext, ext)), draw(st.integers(-ext, ext))) for _ in range(n)]
    h = _hull(pts)
    if len(h) < 3:
        h = [(0, 0), (ext // 2 + 1, 0), (0, ext // 2 + 1)]
    if draw(st.booleans()):  # collinear and duplicate-free midpoints on the first edge
        a, b = h[0], h[1]
        m = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)
        if m != a and m != b and (a[0] - b[0]) % 2 == 0 and (a[1] - b[1]) % 2 == 0:
            h = [a, m, *h[1:]]
    if draw(st.booleans()):
        h.reverse()
    k = draw(st.integers(0, len(h) - 1))
    return h[k:] + h[:k]


@st.composite
def star_ring(draw: st.DrawFn, ext: int) -> list[tuple[int, int]]:
    """A simple, usually non-convex ring: points sorted by angle around the origin."""
    import math

    n = draw(st.integers(4, 9))
    pts = {(draw(st.integers(-ext, ext)), draw(st.integers(-ext, ext))) for _ in range(n)}
    pts = {p for p in pts if p != (0, 0)}
    ring = sorted(pts, key=lambda p: (math.atan2(p[1], p[0]), p[0] * p[0] + p[1] * p[1]))
    ang = [math.atan2(p[1], p[0]) for p in ring]
    if len(ring) < 3 or len(set(ang)) != len(ang):
        return [(-ext, -ext), (ext, -ext), (ext, ext)]
    # reject rings with zero area or a closing edge through the origin side (still a simple star polygon)
    return ring


@st.composite
def pair(draw: st.DrawFn, kind: str, hits: bool = True) -> tuple[Polygon, Polygon]:
    ext = draw(extent())
    mk = {"rect": rect_ring, "convex": convex_ring, "star": star_ring}
    ka = draw(st.sampled_from(["rect", "convex"] if kind == "mixed" else [kind]))
    kb = draw(st.sampled_from(["rect", "convex"] if kind == "mixed" else [kind]))
    ra = draw(mk[ka](ext))
    rb = draw(mk[kb](ext))
    if hits:  # move b so that the two usually overlap
        dx = draw(st.integers(-ext // 2, ext // 2))
        dy = draw(st.integers(-ext // 2, ext // 2))
        rb = [(x + dx, y + dy) for x, y in rb]
    lim = COORD - 1
    ra = [(max(-lim, min(lim, x)), max(-lim, min(lim, y))) for x, y in ra]
    rb = [(max(-lim, min(lim, x)), max(-lim, min(lim, y))) for x, y in rb]
    try:
        return _poly(ra), _poly(rb)
    except ValueError:
        return _poly([(0, 0), (4, 0), (4, 4), (0, 4)]), _poly([(2, 2), (6, 2), (6, 6), (2, 6)])


def _inside_kernel(*polys: Polygon) -> bool:
    return all(int(np.abs(p.pts).max()) < KERNEL for p in polys)


# --------------------------------------------------------------------------- polygon kernels


@pytest.mark.parametrize("kind", ["rect", "convex", "mixed"])
@SET
@given(data=st.data())
def test_overlap_and_penetration(kind: str, data: st.DataObject) -> None:
    a, b = data.draw(pair(kind))
    for x, y in ((a, b), (b, a)):
        assert g.overlap_area(x, y) == g.overlap_area_py(x, y)
        assert g.penetration(x, y) == g.penetration_py(x, y)
        if _inside_kernel(x, y):  # convex / rect inside the kernel range: the native path must run
            ra = nat.overlap_area(x.pts, y.pts)
            rp = nat.penetration(x.pts, y.pts)
            assert ra == g.overlap_area_py(x, y)
            assert rp == g.penetration_py(x, y)
        else:
            assert nat.overlap_area(x.pts, y.pts) is None


@SET
@given(data=st.data())
def test_non_convex_falls_back_exactly(data: st.DataObject) -> None:
    a, b = data.draw(pair("star"))
    try:
        want = (g.overlap_area_py(a, b), g.penetration_py(a, b))
    except ValueError:
        return  # not a simple ring: the Python kernel refuses it too
    assert (g.overlap_area(a, b), g.penetration(a, b)) == want


@pytest.mark.parametrize("kind", ["rect", "convex", "star", "mixed"])
@SET
@given(data=st.data())
def test_gap(kind: str, data: st.DataObject) -> None:
    a, b = data.draw(pair(kind, hits=data.draw(st.booleans())))
    assert g.gap(a, b) == g.gap_py(a, b)
    if _inside_kernel(a, b):
        assert nat.gap(a.pts, b.pts) == g.gap_py(a, b)
    else:
        assert nat.gap(a.pts, b.pts) is None


def test_limit_values() -> None:
    k = KERNEL - 1
    a = _poly([(-k, -k), (k, -k), (k, k), (-k, k)])
    b = _poly([(-k, -k), (0, -k), (0, 0), (-k, 0)])
    for f in ("overlap_area", "penetration", "gap"):
        assert getattr(g, f)(a, b) == getattr(g, f + "_py")(a, b)
        assert getattr(nat, f)(a.pts, b.pts) == getattr(g, f + "_py")(a, b)
    # a convex diamond at the extreme corners
    d = _poly([(-k, 0), (0, -k), (k, 0), (0, k)])
    for f in ("overlap_area", "penetration", "gap"):
        assert getattr(nat, f)(a.pts, d.pts) == getattr(g, f + "_py")(a, d)
        assert getattr(nat, f)(d.pts, d.pts) == getattr(g, f + "_py")(d, d)
    # at the model bound the native module declines and the shim answers
    big = COORD - 1
    c = _poly([(-big, -big), (big, -big), (big, big), (-big, big)])
    assert nat.overlap_area(c.pts, c.pts) is None
    for f in ("overlap_area", "penetration", "gap"):
        assert getattr(g, f)(c, c) == getattr(g, f + "_py")(c, c)


@SET
@given(data=st.data())
def test_pair_overlap_with_offsets(data: st.DataObject) -> None:
    ext = data.draw(st.sampled_from([8, 1_000, 5_000_000, 1 << 27]))
    kinds = data.draw(st.sampled_from(["rect", "convex"]))
    mk = rect_ring if kinds == "rect" else convex_ring
    ra, rb = data.draw(mk(ext)), data.draw(convex_ring(ext) if kinds == "convex" else mk(ext))
    off = [data.draw(st.integers(-ext, ext)) for _ in range(4)]
    rel_a, rel_b = cy.Rel(np.array(ra, dtype=np.int64)), cy.Rel(np.array(rb, dtype=np.int64))
    rel_a.memo = rel_b.memo = False  # no shared memo between the native and the Python run
    a, b = cy.Piece(rel_a, off[0], off[1]), cy.Piece(rel_b, off[2], off[3])
    for x, y in ((a, b), (b, a)):
        fast, slow = both(lambda x=x, y=y: cy.pair_overlap(x, y))
        assert fast == slow


# --------------------------------------------------------------------------- broad phase


@st.composite
def boxes_arr(draw: st.DrawFn) -> np.ndarray:
    n = draw(st.integers(0, 60))
    ext = draw(st.sampled_from([5, 100, 10_000_000, KERNEL - 1, COORD - 1]))
    rows = []
    for _ in range(n):
        x0 = draw(st.integers(-ext, ext))
        y0 = draw(st.integers(-ext, ext))
        w = draw(st.integers(0, max(1, ext // 2)))
        h = draw(st.integers(0, max(1, ext // 2)))
        if draw(st.integers(0, 40)) == 0:  # inverted box
            w, h = -w, -h
        lim = COORD - 1
        rows.append((x0, y0, max(-lim, min(x0 + w, lim)), max(-lim, min(y0 + h, lim))))
    return np.array(rows, dtype=np.int64).reshape(-1, 4)


@SET
@given(b=boxes_arr(), margin=st.sampled_from([0, 1, 7, 1000, 1 << 20, 1 << 31, 1 << 40]))
def test_aabb_pairs(b: np.ndarray, margin: int) -> None:
    want = g.aabb_pairs_py(b, margin)
    got = g.aabb_pairs(b, margin)
    assert got.dtype == want.dtype == np.int64 and got.shape == want.shape
    assert np.array_equal(got, want)


@SET
@given(b=boxes_arr())
def test_rows_overlapping(b: np.ndarray) -> None:
    n = b.shape[0]
    store = np.empty((2, 4, max(n, 1)), dtype=np.int64)
    store[:] = 0
    store[:, 0:2, :] = cy.EMPTY_BIG
    store[:, 2:4, :] = -cy.EMPTY_BIG
    for i in range(n):
        store[1, :, i] = b[i]
    store = np.ascontiguousarray(store)
    for q in b[:5].tolist() + [[-3, -3, 3, 3]]:
        got, want = both(lambda q=q: cy.overlapping_rows(store, 1, tuple(q)))
        assert np.array_equal(got, want) and got.dtype == want.dtype


def test_aabb_pairs_edges() -> None:
    assert g.aabb_pairs(np.empty((0, 4), dtype=np.int64)).shape == (0, 2)
    one = np.array([[0, 0, 1, 1]], dtype=np.int64)
    assert g.aabb_pairs(one).shape == (0, 2)
    touch = np.array([[0, 0, 1, 1], [1, 0, 2, 1], [3, 0, 4, 1]], dtype=np.int64)
    assert g.aabb_pairs(touch).tolist() == [[0, 1]] == g.aabb_pairs_py(touch).tolist()
    with pytest.raises(ValueError):
        g.aabb_pairs(touch, -1)
    with pytest.raises(ValueError):
        g.aabb_pairs(touch[:, :3])


# --------------------------------------------------------------------------- Hungarian


@st.composite
def cost_matrix(draw: st.DrawFn) -> list[list[int]]:
    n = draw(st.integers(0, 14))
    m = n + draw(st.integers(0, 6))
    style = draw(st.sampled_from(["ties", "small", "assign", "big", "neg", "limit"]))
    if style == "ties":
        el = st.integers(0, 2)
    elif style == "small":
        el = st.integers(0, 100)
    elif style == "assign":  # the shape _prox.assign_cost produces
        el = st.builds(lambda e, d: e * (1 << 48) + d, st.integers(0, 10**9), st.integers(0, 10**7))
    elif style == "big":
        el = st.integers(0, (1 << 99))
    elif style == "neg":
        el = st.integers(-(1 << 60), 1 << 60)
    else:
        el = st.sampled_from([0, (1 << 100) - 1, -(1 << 100) + 1, 1 << 100, -(1 << 100), 1 << 120, 1 << 250])
    return [[draw(el) for _ in range(m)] for _ in range(n)]


@SET
@given(c=cost_matrix())
def test_hungarian_identical(c: list[list[int]]) -> None:
    assert prox.hungarian(c) == prox.hungarian_py(c)
    with python_only():
        assert prox.hungarian(c) == prox.hungarian_py(c)


@given(n=st.integers(1, 12), m=st.integers(1, 12), data=st.data())
@settings(deadline=None)
def test_hungarian_ties_everywhere(n: int, m: int, data: st.DataObject) -> None:
    m = max(m, n)
    c = [[data.draw(st.integers(0, 1)) * 5 for _ in range(m)] for _ in range(n)]
    assert nat.hungarian(c) == prox.hungarian_py(c)
    zero = [[0] * m for _ in range(n)]
    assert nat.hungarian(zero) == prox.hungarian_py(zero)


def test_hungarian_errors_like_python() -> None:
    with pytest.raises(ValueError):
        prox.hungarian([[1], [2]])
    assert prox.hungarian([]) == []
    assert nat.hungarian([[1 << 100]]) is None  # beyond the native range: Python answers
    assert prox.hungarian([[1 << 100]]) == [0]
    with pytest.raises(OverflowError):
        nat.hungarian([[1 << 130]])
    assert prox.hungarian([[1 << 130, 5]]) == prox.hungarian_py([[1 << 130, 5]])


# --------------------------------------------------------------------------- rotations


ANGLES = st.one_of(
    st.sampled_from([0, 90_000, 180_000, 270_000, 45_000, 359_999, 1, 123_457]),
    st.integers(0, 359_999),
)
SIDES = st.sampled_from([0, 1])


@st.composite
def frame_points(draw: st.DrawFn) -> np.ndarray:
    ext = draw(st.sampled_from([10, 5_000_000, 1 << 29, COORD - 1]))
    n = draw(st.integers(0, 12))
    return np.array(
        [(draw(st.integers(-ext, ext)), draw(st.integers(-ext, ext))) for _ in range(n)], dtype=np.int64
    ).reshape(-1, 2)


@SET
@given(
    pts=frame_points(),
    x=st.integers(-COORD + 1, COORD - 1),
    y=st.integers(-COORD + 1, COORD - 1),
    rot=ANGLES,
    side=SIDES,
)
def test_to_board_and_point_to_board(pts: np.ndarray, x: int, y: int, rot: int, side: int) -> None:
    fast, slow = both(lambda: g.to_board(pts, x, y, rot, side))
    assert fast.dtype == slow.dtype == np.int64 and fast.shape == slow.shape
    assert np.array_equal(fast, slow)
    for u, v in pts.tolist()[:4]:
        fast_p, slow_p = both(lambda u=u, v=v: g.point_to_board((u, v), x, y, rot, side))
        assert fast_p == slow_p and all(type(c) is int for c in fast_p)


def test_to_board_out_of_range_raises_like_python() -> None:
    bad = np.array([[COORD, 0]], dtype=np.int64)
    for run in (lambda: g.to_board(bad, 0, 0, 0, 0),):
        with pytest.raises(ValueError):
            run()
        with python_only(), pytest.raises(ValueError):
            run()


@SET
@given(
    w=st.integers(1, 1 << 33),
    h=st.integers(1, 1 << 33),
    x=st.integers(-COORD + 1, COORD - 1),
    y=st.integers(-COORD + 1, COORD - 1),
    rot=ANGLES,
    side=SIDES,
    angle=ANGLES,
)
def test_pad_box_on_board(w: int, h: int, x: int, y: int, rot: int, side: int, angle: int) -> None:
    from copperlint.core.model import Pad, PadKind, PadShape

    pad = Pad(
        number="1",
        kind=PadKind.SMD,
        shape=PadShape.RECT,
        at=(x // 3, y // 5),
        angle=angle,
        size=(w, h),
        layers=("F.Cu",),
    )
    try:
        fast, slow = both(lambda: g.pad_box_on_board(pad, x, y, rot, side))
    except ValueError:  # a corner beyond the model range: Python raises, and so must the native run
        with pytest.raises(ValueError):
            g.pad_box_on_board(pad, x, y, rot, side)
        return
    assert np.array_equal(fast.pts, slow.pts) and fast.pts.dtype == slow.pts.dtype
