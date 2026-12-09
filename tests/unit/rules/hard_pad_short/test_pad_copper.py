"""The grown-core depth of two pads against the polygon outline the geometry kernel draws."""

from __future__ import annotations

import random

import pytest

from copperlint.core.geometry import overlap_area, pad_polygon_on_board, penetration
from copperlint.core.model import Pad, PadKind, PadShape
from copperlint.rules.builtin._pad_copper import depth2, rounded_pad

ARC_TOLERANCE_NM = 2_000
"""Polygon arcs are drawn to about 1 um inside the true outline; two pads, so twice that at most."""


def _pad(rng: random.Random, shape: PadShape) -> Pad:
    w = rng.randint(3, 30) * 100_000
    h = rng.randint(3, 30) * 100_000
    ratio = 0
    if shape in (PadShape.ROUNDRECT, PadShape.CHAMFERED_RECT):
        ratio = rng.choice((0, 100_000, 250_000, 500_000))
    return Pad(
        "1",
        PadKind.SMD,
        shape,
        (rng.randint(-2, 2) * 500_000, rng.randint(-2, 2) * 500_000),
        rng.choice((0, 30_000, 45_000, 90_000, 137_500)),
        (w, h),
        ("F.Cu",),
        roundrect_ratio_ppm=ratio,
    )


@pytest.mark.parametrize("seed", range(4))
def test_depth_matches_the_polygon_outline_within_the_arc_tolerance(seed: int) -> None:
    rng = random.Random(seed)
    shapes = (PadShape.CIRCLE, PadShape.OVAL, PadShape.RECT, PadShape.ROUNDRECT, PadShape.CHAMFERED_RECT)
    checked = 0
    for _ in range(150):
        a = _pad(rng, rng.choice(shapes))
        b = _pad(rng, rng.choice(shapes))
        ra, sa = rng.choice((0, 45_000, 90_000, 200_000)), rng.choice((0, 1))
        rb, sb = rng.choice((0, 45_000, 90_000, 200_000)), rng.choice((0, 1))
        bx, by = rng.randint(-3_000_000, 3_000_000), rng.randint(-3_000_000, 3_000_000)
        ga, gb = rounded_pad(a, ra, sa), rounded_pad(b, rb, sb)
        assert ga is not None and gb is not None
        depth = depth2(ga, gb, 2 * bx, 2 * by) / 2
        pa = pad_polygon_on_board(a, 0, 0, ra, sa)
        pb = pad_polygon_on_board(b, bx, by, rb, sb)
        if overlap_area(pa, pb) > 0:
            assert depth == pytest.approx(penetration(pa, pb), abs=ARC_TOLERANCE_NM)
            checked += 1
        else:
            assert depth <= ARC_TOLERANCE_NM
    assert checked > 20


def test_two_round_pads_depth_is_the_sum_of_radii_less_the_centre_distance() -> None:
    disc = Pad("1", PadKind.THT, PadShape.CIRCLE, (0, 0), 0, (1_000_000, 1_000_000), ("*.Cu",))
    g = rounded_pad(disc, 0, 0)
    assert g is not None
    assert depth2(g, g, 2 * 300_000, 2 * 400_000) == 2 * (1_000_000 - 500_000)
    assert depth2(g, g, 0, 0) == 2 * 1_000_000
    assert depth2(g, g, 2 * 1_000_000, 0) == 0  # touching


def test_an_oval_core_is_a_segment_and_a_custom_pad_has_no_core() -> None:
    oval = Pad("1", PadKind.THT, PadShape.OVAL, (0, 0), 90_000, (2_000_000, 1_000_000), ("*.Cu",))
    g = rounded_pad(oval, 0, 0)
    assert g is not None and len(g.core) == 2 and g.r2 == 1_000_000
    custom = Pad("1", PadKind.SMD, PadShape.CUSTOM, (0, 0), 0, (500_000, 500_000), ("F.Cu",))
    assert rounded_pad(custom, 0, 0) is None
