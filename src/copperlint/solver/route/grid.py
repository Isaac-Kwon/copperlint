"""The routing grid: pitch rule, frame and index math.

Cell centres are ``(x0 + i*p, y0 + j*p)`` with ``(x0, y0)`` the minimum of the outline's bounding box
(board-local), so the grid moves with the board. ``cell = j*nx + i`` and ``state = l*nx*ny + cell``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

Pt = tuple[int, int]

MIN_PITCH_NM: Final = 50_000
PITCH_STEP_NM: Final = 5_000
MAX_CELLS: Final = 2**24
"""Heuristic cap on cells per layer."""

DIRS: Final[tuple[Pt, ...]] = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
"""Directions 0..7 in the board frame (y down); even ones are orthogonal."""
NO_DIR: Final = 8
"""No direction: at a source and after a via."""


def pitch_for(width: int, clearance: int, margin: int) -> int:
    """``max(50 um, ceil((w + c + margin) / 2) rounded up to 5 um)``, so two tracks of the smallest class
    fit two cells apart."""
    half = -(-(width + clearance + margin) // 2)
    return max(MIN_PITCH_NM, -(-half // PITCH_STEP_NM) * PITCH_STEP_NM)


@dataclass(frozen=True, slots=True)
class Grid:
    x0: int
    y0: int
    p: int
    nx: int
    ny: int

    @property
    def n(self) -> int:
        return self.nx * self.ny

    def cell(self, i: int, j: int) -> int:
        return j * self.nx + i

    def ij(self, cell: int) -> tuple[int, int]:
        j, i = divmod(cell, self.nx)
        return i, j

    def center(self, cell: int) -> Pt:
        i, j = self.ij(cell)
        return (self.x0 + i * self.p, self.y0 + j * self.p)

    def span(self, lo: int, hi: int, origin: int, count: int) -> tuple[int, int]:
        """Half-open index range of the cell centres in ``[lo, hi]``, clipped to the grid."""
        a = -((origin - lo) // self.p)
        b = (hi - origin) // self.p + 1
        a = min(max(a, 0), count)
        return a, min(max(b, a), count)


def make_grid(outline: Sequence[Pt], pitch: int) -> Grid:
    """Grid over the outline's bounding box; the pitch is raised (in 5 um steps) above the cell cap."""
    x0, y0 = min(p[0] for p in outline), min(p[1] for p in outline)
    x1, y1 = max(p[0] for p in outline), max(p[1] for p in outline)
    p = max(pitch, MIN_PITCH_NM)
    while ((x1 - x0) // p + 1) * ((y1 - y0) // p + 1) > MAX_CELLS:
        p = (p // PITCH_STEP_NM + 1) * PITCH_STEP_NM
    return Grid(x0, y0, p, (x1 - x0) // p + 1, (y1 - y0) // p + 1)
