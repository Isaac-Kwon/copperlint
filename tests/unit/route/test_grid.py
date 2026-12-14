"""Pitch rule, grid index math and translation invariance."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from copperlint.solver.route.grid import MAX_CELLS, make_grid, pitch_for

coord = st.integers(-50_000_000, 50_000_000)


def test_pitch_rule() -> None:
    assert pitch_for(200_000, 200_000, 5_000) == 205_000
    assert pitch_for(10_000, 10_000, 0) == 50_000
    assert pitch_for(250_000, 200_000, 5_000) == 230_000


@given(st.integers(50_000, 2_000_000), st.integers(0, 1_000_000))
def test_two_tracks_fit_two_cells_apart(width: int, clearance: int) -> None:
    assert 2 * pitch_for(width, clearance, 5_000) >= width + clearance + 5_000


@given(coord, coord, st.integers(1, 40_000_000), st.integers(1, 40_000_000), coord, coord)
def test_index_math_and_translation(x: int, y: int, w: int, h: int, dx: int, dy: int) -> None:
    ring = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    g = make_grid(ring, 205_000)
    moved = make_grid([(a + dx, b + dy) for a, b in ring], 205_000)
    assert (moved.p, moved.nx, moved.ny) == (g.p, g.nx, g.ny)
    assert (moved.x0 - g.x0, moved.y0 - g.y0) == (dx, dy)
    for cell in (0, g.n // 2, g.n - 1):
        i, j = g.ij(cell)
        assert g.cell(i, j) == cell
        assert g.center(cell) == (x + i * g.p, y + j * g.p)
    lo, hi = g.span(x + w // 3, x + w // 2, g.x0, g.nx)
    assert [i for i in range(g.nx) if x + w // 3 <= x + i * g.p <= x + w // 2] == list(range(lo, hi))


def test_the_cell_cap_raises_the_pitch() -> None:
    g = make_grid([(0, 0), (1_000_000_000, 1_000_000_000)], 50_000)
    assert g.n <= MAX_CELLS and g.p > 50_000 and g.p % 5_000 == 0
