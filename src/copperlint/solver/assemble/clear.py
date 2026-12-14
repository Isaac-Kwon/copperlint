"""``clear_grid``: the poses that take parts off the board into a grid beside the outline (pure).

Used by the person's "Clear the board" action. The parts keep their rotation and side; only the position
changes. Parts are ordered by reference (natural order, then row), packed left to right in shelves whose
width follows from the total courtyard area, east of the outline with the same gap the assembly lifts parts
by. The result depends only on the inputs: same board, same rows, same poses."""

from __future__ import annotations

import math
from collections.abc import Sequence

from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import COORD_LIMIT_NM
from copperlint.solver.assemble.stage import LIFT_GAP_NM, NoStagingSpace
from copperlint.solver.place.geom import Box, Shapes, outline_box

__all__ = ["CELL_GAP_NM", "clear_grid"]

CELL_GAP_NM = 2_000_000
"""Gap between neighbouring courtyards in the grid (heuristic)."""
_EMPTY_NM = 1_000_000
"""Side of the box assumed for a part without a courtyard."""


def _natural(ref: str) -> tuple[tuple[int, int | str], ...]:
    out: list[tuple[int, int | str]] = []
    digits = ""
    text = ""
    for ch in ref:
        if ch.isdigit():
            if text:
                out.append((1, text))
                text = ""
            digits += ch
        else:
            if digits:
                out.append((0, int(digits)))
                digits = ""
            text += ch
    if text:
        out.append((1, text))
    if digits:
        out.append((0, int(digits)))
    return tuple(out)


def clear_grid(static: BoardStatic, placement: Placement, rows: Sequence[int]) -> dict[int, tuple[int, int]]:
    """Footprint origins (x, y in board-relative nm) for ``rows`` in a grid east of the outline.

    Raises ``NoStagingSpace`` when the grid would leave the coordinate limits."""
    if not rows:
        return {}
    shapes = Shapes(static)
    boxes: dict[int, Box] = {}
    for r in sorted(set(rows)):
        x, y = int(placement.x[r]), int(placement.y[r])
        b = shapes.both(r, x, y, int(placement.rot[r]), int(placement.side[r]))
        if b is None:
            b = (x - _EMPTY_NM // 2, y - _EMPTY_NM // 2, x + _EMPTY_NM // 2, y + _EMPTY_NM // 2)
        boxes[r] = b
    order = sorted(boxes, key=lambda r: (_natural(static.footprints[r].ref), r))
    area = sum((b[2] - b[0] + CELL_GAP_NM) * (b[3] - b[1] + CELL_GAP_NM) for b in boxes.values())
    widest = max(b[2] - b[0] for b in boxes.values())
    shelf = max(math.isqrt(area) * 3 // 2, widest + CELL_GAP_NM)
    _, oy0, ox1, _ = outline_box(placement.outline)
    left = ox1 + LIFT_GAP_NM
    cx, cy, height = 0, 0, 0
    out: dict[int, tuple[int, int]] = {}
    for r in order:
        b = boxes[r]
        w, h = b[2] - b[0], b[3] - b[1]
        if cx > 0 and cx + w > shelf:
            cx, cy, height = 0, cy + height + CELL_GAP_NM, 0
        tx = left + cx - (b[0] - int(placement.x[r]))
        ty = oy0 + cy - (b[1] - int(placement.y[r]))
        if abs(tx) > COORD_LIMIT_NM // 2 or abs(ty) > COORD_LIMIT_NM // 2:
            raise NoStagingSpace("the grid beside the board leaves the coordinate range")
        out[r] = (tx, ty)
        cx += w + CELL_GAP_NM
        height = max(height, h)
    return out
