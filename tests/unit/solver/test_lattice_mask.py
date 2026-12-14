"""The numpy lattice box filter of the site search decides exactly as the Python prefilter's box tests
(``_on_board`` and ``Occupancy.free``) on every lattice point it answers, and gives no answer off its grid."""

from __future__ import annotations

from typing import Any

import numpy as np
from hypothesis import given
from hypothesis import strategies as st

from copperlint.solver.legalise import ring_points
from copperlint.solver.place.geom import Shapes, boxes_overlap
from copperlint.solver.place.legalise import (
    Occupancy,
    Tolerance,
    _lattice_grids,  # pyright: ignore[reportPrivateUsage]
    _lattice_reach,  # pyright: ignore[reportPrivateUsage]
    _lattice_ring_mask,  # pyright: ignore[reportPrivateUsage]
    _on_board,  # pyright: ignore[reportPrivateUsage]
)

FAR = 1 << 40
Scenario = tuple[Occupancy, Shapes, int, int, list[int], tuple[int, int, int, int], int]


def _box(draw: Any, ext: int) -> tuple[int, int, int, int]:
    x0, y0 = draw(st.integers(-ext, ext)), draw(st.integers(-ext, ext))
    return (x0, y0, x0 + draw(st.integers(1, ext)), y0 + draw(st.integers(1, ext)))


@st.composite
def scenario(draw: st.DrawFn) -> Scenario:
    n = draw(st.integers(2, 40))
    ext = draw(st.sampled_from([5, 100, 5_000_000]))
    boxes = np.empty((2, 4, n), dtype=np.int64)
    boxes[:, 0:2, :] = FAR
    boxes[:, 2:4, :] = -FAR
    for s in (0, 1):
        for k in range(n):
            if draw(st.integers(0, 3)):
                boxes[s, :, k] = _box(draw, ext)
    flags = st.lists(st.booleans(), min_size=n, max_size=n)
    tole = Tolerance(
        marker=np.array(draw(st.lists(st.integers(0, 5), min_size=n, max_size=n)), dtype=np.int64) == 0,
        canopy=np.array(draw(flags), dtype=np.bool_),
        tht=np.array(draw(flags), dtype=np.bool_),
        area=np.array([draw(st.integers(1, ext * ext)) for _ in range(n)], dtype=np.int64),
        ratio=0.5,
        tol=draw(st.sampled_from([0, 1, ext // 10 + 1])),
        tol_tht=draw(st.sampled_from([0, 3, ext // 3 + 1])),
        hole=np.array(draw(flags), dtype=np.bool_),
    )
    occ = Occupancy.__new__(Occupancy)
    occ.boxes = boxes
    occ.tole = tole
    occ._row_filter = {}  # pyright: ignore[reportPrivateUsage]
    row = draw(st.integers(0, n - 1))
    side = draw(st.integers(0, 1))
    rots = draw(
        st.lists(st.sampled_from([0, 90_000, 180_000, 270_000, 45_000]), min_size=1, max_size=4, unique=True)
    )
    shapes = Shapes.__new__(Shapes)
    shapes._rel = {}  # pyright: ignore[reportPrivateUsage]
    shapes._pads = {}  # pyright: ignore[reportPrivateUsage]
    for r in rots:
        has = [draw(st.integers(0, 3)) > 0, draw(st.booleans())]
        shapes._rel[(row, r, side)] = (  # pyright: ignore[reportPrivateUsage]
            _box(draw, ext) if has[0] else None,
            _box(draw, ext) if has[1] else None,
        )
        shapes._pads[(row, r, side)] = _box(draw, ext) if draw(st.booleans()) else None  # pyright: ignore[reportPrivateUsage]
    oline = (-ext, -ext, ext, ext) if draw(st.booleans()) else _box(draw, ext)
    return occ, shapes, row, side, rots, oline, ext


@given(sc=scenario(), strict=st.booleans(), data=st.data())
def test_lattice_mask_equals_the_python_box_tests(sc: Scenario, strict: bool, data: st.DataObject) -> None:
    occ, shapes, row, side, rots, oline, ext = sc
    spacing = data.draw(st.integers(1, max(1, ext // 3)))
    centre = (data.draw(st.integers(-ext, ext)), data.draw(st.integers(-ext, ext)))
    k_max = data.draw(st.integers(0, 12))
    mask = _lattice_ring_mask(occ, shapes, row, side, rots, oline, strict, centre, spacing, k_max)
    for k in range(k_max + 1):
        pts = [(centre[0] + i * spacing, centre[1] + j * spacing) for i, j in ring_points(k)]
        got = mask(pts)
        assert got is not None and len(got) == len(pts) * len(rots)
        for p, (x, y) in enumerate(pts):
            for r, rot in enumerate(rots):
                want = _on_board(shapes, row, x, y, rot, side, oline, strict) and occ.free(
                    row, shapes.placed(row, x, y, rot, side)
                )
                assert bool(got[p * len(rots) + r]) == want, (x, y, rot)
    beyond = [(centre[0] + i * spacing, centre[1] + j * spacing) for i, j in ring_points(k_max + 1)]
    assert mask(beyond) is None
    if spacing > 1:
        assert mask([(centre[0] + 1, centre[1])]) is None  # not a lattice point
    assert mask([]) == ()


def test_lattice_reach_covers_every_ring_the_enumeration_limit_lets_a_search_reach() -> None:
    for max_enum in (1, 7, 80_000, 4_800_000):
        for n_rots in (1, 2, 4, 8):
            k = _lattice_reach(max_enum, n_rots, 10**6)
            assert (2 * k - 1) ** 2 * n_rots > max_enum  # ring k cannot be started within the limit
    assert _lattice_reach(80_000, 1, 5) == 5


@given(sc=scenario(), strict=st.booleans(), data=st.data())
def test_lattice_grids_judge_pending_rows_as_the_push_search_does(
    sc: Scenario, strict: bool, data: st.DataObject
) -> None:
    """Rows about to move: their old boxes are vacated and their new boxes block (even a marker row)."""
    occ, shapes, row, side, rots, oline, ext = sc
    n = occ.boxes.shape[2]
    pending: dict[int, tuple[tuple[int, int, int, int] | None, tuple[int, int, int, int] | None]] = {}
    for k in data.draw(st.lists(st.integers(0, n - 1), max_size=4, unique=True)):
        if k != row:
            pending[k] = (
                _box(data.draw, ext) if data.draw(st.booleans()) else None,
                _box(data.draw, ext) if data.draw(st.booleans()) else None,
            )
    spacing = data.draw(st.integers(1, max(1, ext // 3)))
    centre = (data.draw(st.integers(-ext, ext)), data.draw(st.integers(-ext, ext)))
    k_max = data.draw(st.integers(0, 8))
    grids = _lattice_grids(
        occ, shapes, row, side, rots, oline, strict, centre, spacing, k_max, vacate=pending, extra=pending
    )
    margin, lax = occ.row_filter(row)
    for j in range(-k_max, k_max + 1):
        for i in range(-k_max, k_max + 1):
            x, y = centre[0] + i * spacing, centre[1] + j * spacing
            for r, rot in enumerate(rots):
                placed = shapes.placed(row, x, y, rot, side)
                want = _on_board(shapes, row, x, y, rot, side, oline, strict) and not any(
                    k not in pending for k in occ.conflicts(row, placed)
                )
                for other, ob in pending.items():
                    for s in (0, 1):
                        a, b = placed[s], ob[s]
                        if lax[other] or a is None or b is None or not boxes_overlap(a, b):
                            continue
                        ox = min(a[2], b[2]) - max(a[0], b[0])
                        oy = min(a[3], b[3]) - max(a[1], b[1])
                        if min(ox, oy) >= int(margin[other]):
                            want = False
                assert bool(grids[r, j + k_max, i + k_max]) == want, (x, y, rot)
