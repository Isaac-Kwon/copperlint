"""The pruned ring distance and crossing test give what trying every edge gives."""

from fractions import Fraction

from hypothesis import given
from hypothesis import strategies as st

from copperlint.core import geometry as g

Ring = list[tuple[int, int]]

points = st.tuples(st.integers(-50, 50), st.integers(-50, 50))
rings = st.lists(points, min_size=3, max_size=8)


def edges(r: Ring) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    return [(r[i - 1], r[i]) for i in range(len(r))]


@given(rings, rings)
def test_ring_gap_equals_brute_force(a: Ring, b: Ring) -> None:
    brute = min(
        Fraction(*g._pt_seg_d2(p, u, v))  # pyright: ignore[reportPrivateUsage, reportArgumentType]
        for src, dst in ((a, b), (b, a))
        for p in src
        for u, v in edges(dst)
    )
    n, d = g._ring_gap2(a, b)  # pyright: ignore[reportPrivateUsage]
    assert Fraction(n) / Fraction(d) == brute


@given(rings, rings)
def test_rings_cross_equals_brute_force(a: Ring, b: Ring) -> None:
    brute = any(g.segments_cross(p, q, u, v) for p, q in edges(a) for u, v in edges(b))
    assert g._rings_cross(a, b) == brute  # pyright: ignore[reportPrivateUsage]
