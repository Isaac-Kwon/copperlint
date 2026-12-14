"""The reach-limited gap gives the same value as the full gap whenever that is below the reach."""

from __future__ import annotations

import math
import random

import numpy as np

from copperlint.copper import Capsule, Ring
from copperlint.core.model import Polygon
from copperlint.rules.builtin import _hiz as hz


def _blob(rng: random.Random, cx: int, cy: int, r: int, n: int) -> Ring:
    """A star-shaped polygon of ``n`` points around ``(cx, cy)``: convex or not, a pad or a pour piece."""
    pts: list[tuple[int, int]] = []
    for i in range(n):
        a = 2 * math.pi * i / n
        rr = r * rng.uniform(0.5, 1.0)
        pts.append((cx + round(rr * math.cos(a)), cy + round(rr * math.sin(a))))
    return Ring(Polygon(np.array(pts, dtype=np.int64)))


def _shape(rng: random.Random) -> hz.Shape:
    cx, cy = rng.randint(-3_000_000, 3_000_000), rng.randint(-3_000_000, 3_000_000)
    kind = rng.random()
    if kind < 0.4:
        return Capsule(
            (cx, cy),
            (cx + rng.randint(-2_000_000, 2_000_000), cy + rng.randint(-2_000_000, 2_000_000)),
            rng.choice((150_000, 250_000, 600_000)),
        )
    if kind < 0.8:
        return _blob(rng, cx, cy, rng.randint(200_000, 1_000_000), rng.randint(3, 12))
    return _blob(rng, cx, cy, rng.randint(1_000_000, 4_000_000), rng.randint(60, 400))


def test_gap_below_matches_the_full_gap() -> None:
    rng = random.Random(20261214)
    for _ in range(300):
        a, b = _shape(rng), _shape(rng)
        full = hz.gap(a, b)
        for reach in (1, 100_000, 600_000, 2_500_000, 10_000_000):
            want = full if full < reach else None
            assert hz.gap_below(a, b, reach) == want, (a, b, reach)
            assert hz.gap_below(b, a, reach) == want, (b, a, reach)


def test_touching_shapes_are_zero_and_a_zero_reach_finds_nothing() -> None:
    big = Ring(
        Polygon(np.array([(0, 0), (1_000_000, 0), (1_000_000, 1_000_000), (0, 1_000_000)], dtype=np.int64))
    )
    inner = Ring(
        Polygon(np.array([(400_000, 400_000), (600_000, 400_000), (500_000, 600_000)], dtype=np.int64))
    )
    assert hz.gap_below(big, inner, 10) == 0
    assert hz.gap_below(inner, big, 10) == 0
    assert hz.gap_below(Capsule((500_000, 500_000), (500_000, 500_000), 100_000), big, 10) == 0
    assert hz.gap_below(big, inner, 0) is None
