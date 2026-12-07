"""Performance checks (not part of the gate: ``pytest -m bench``)."""

import time

import numpy as np
import pytest

from copperlint.core import geometry as g
from copperlint.core.model import Polygon

pytestmark = pytest.mark.bench


def _rect(x: int, y: int, w: int, h: int) -> Polygon:
    return Polygon(np.array([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], dtype=np.int64))


def _best(fn, repeat: int = 5) -> float:  # type: ignore[no-untyped-def]
    t = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        t.append(time.perf_counter() - t0)
    return min(t)


def test_broad_phase_1000_parts_under_10_ms() -> None:
    rng = np.random.default_rng(1)
    xy = rng.integers(0, 200_000_000, size=(1000, 2))
    boxes = np.concatenate([xy, xy + 3_000_000], axis=1).astype(np.int64)
    assert _best(lambda: g.aabb_pairs(boxes)) < 0.010


def test_exact_overlap_two_rectangles_under_200_us() -> None:
    a, b = _rect(0, 0, 2_000_000, 1_000_000), _rect(500_000, 300_000, 2_000_000, 1_000_000)
    t = _best(lambda: [g.overlap_area(a, b) for _ in range(100)]) / 100
    assert t < 200e-6


def test_exact_overlap_two_rotated_rectangles_under_200_us() -> None:
    def rot(p: Polygon, a: int) -> Polygon:
        return Polygon(g.to_board(p.pts, 0, 0, a, 0))

    a, b = (
        rot(_rect(0, 0, 2_000_000, 1_000_000), 30_500),
        rot(_rect(500_000, 300_000, 2_000_000, 1_000_000), 12_000),
    )
    t = _best(lambda: [g.overlap_area(a, b) for _ in range(50)]) / 50
    assert t < 200e-6


def test_batch_gap_300_footprints() -> None:
    rng = np.random.default_rng(2)
    xy = rng.integers(0, 100_000_000, size=(300, 2))
    polys = [_rect(int(x), int(y), 3_000_000, 2_000_000) for x, y in xy]
    assert _best(lambda: g.gap_pairs(polys, 5_000_000), 3) < 0.5
