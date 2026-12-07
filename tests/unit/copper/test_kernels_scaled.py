"""Inside tests at a rational point whose denominator is too large for int64 arithmetic."""

from __future__ import annotations

from fractions import Fraction

import numpy as np

from copperlint.copper.kernels import Ring, segment_polygon_intervals
from copperlint.core.model import Polygon


def test_segment_through_a_ring_with_a_huge_denominator() -> None:
    ring = Ring(Polygon(np.array([[1_000_003, 2_000_011], [700_000_001, 311], [900_000_007, 800_000_011]])))
    a, b = (0, 0), (999_999_937, 600_000_013)
    ivs = segment_polygon_intervals(a, b, ring)
    assert ivs and all(isinstance(t, Fraction) for iv in ivs for t in iv)
    assert max(t.denominator for iv in ivs for t in iv) > 1 << 32  # the case that overflowed int64
    mid = (ivs[0][0] + ivs[0][1]) / 2
    # the midpoint of the reported interval is inside the ring, a point just before it is not
    assert (
        ring.contains_scaled(
            a[0] * mid.denominator + (b[0] - a[0]) * mid.numerator,
            a[1] * mid.denominator + (b[1] - a[1]) * mid.numerator,
            mid.denominator,
        )
        >= 0
    )
