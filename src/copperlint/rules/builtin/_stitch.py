"""Shared by STITCH and EMC-EDGE-STITCH: the ground nets judged, a sampling grid on the board outline box and
integer rasters of pour islands on it.

The grid is anchored at the minimum corner of the outline bounding box; a sample is the centre of a cell
(``step`` wide), so a sample never sits on a round-number pour edge. A ring is rasterised by scanlines with
the even-odd rule and half-open spans, in exact integer arithmetic, so a raster does not depend on where
the board sits or on the order of the zones. Reading a pour costs its edge count once, not once per sample.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.copper import CopperModel
from copperlint.copper.kernels import Ring
from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._mixed import quiet, read_ground_domains

Mask = NDArray[np.bool_]
Ints = NDArray[np.int64]

MAX_CELLS = 40_000_000
"""Most cells a grid may have (a finer ``sample_mm`` than the board can afford is coarsened to fit)."""


# numpy's stubs leave a few calls partly unknown under strict checking; these typed wrappers are the only
# places that say so.
def repeat(a: Ints, counts: Ints) -> Ints:
    return np.repeat(a, counts)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def cumsum(a: Ints, axis: int | None = None) -> Ints:
    return np.cumsum(a, axis=axis)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def where(cond: Mask, a: NDArray[Any], b: NDArray[Any]) -> NDArray[Any]:
    return np.where(cond, a, b)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def clip(a: Ints, lo: int, hi: int) -> Ints:
    return np.clip(a, lo, hi)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def lexsort(keys: tuple[Ints, Ints]) -> Ints:
    return np.lexsort(keys)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def meshgrid(x: Ints, y: Ints) -> tuple[Ints, Ints]:
    gx, gy = np.meshgrid(x, y)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    return gx, gy


def argwhere(m: Mask) -> Ints:
    return np.argwhere(m)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def stack(arrays: Sequence[NDArray[Any]], axis: int = 0) -> NDArray[Any]:
    return np.stack(arrays, axis=axis)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def argmax(a: Ints) -> int:
    return int(np.argmax(a))  # pyright: ignore[reportUnknownMemberType]


def ground_nets(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, rule_id: str
) -> tuple[str, ...]:
    """Sorted ground nets: the nets of the approved ``ground_domains`` when there are any, else the nets the
    facts classify as ground."""
    known = {n.name for n in static.nets}
    domains = {n for gd in read_ground_domains(static, intent, quiet(ctx), rule_id) for n in gd.nets()}
    if domains:
        return tuple(sorted(domains & known))
    return tuple(sorted(n for n, k in rc.net_kinds(ctx).items() if k == "ground" and n in known))


def copper_model(
    static: BoardStatic, placement: Any, routing: Any, ctx: RuleContext, plane: frozenset[str]
) -> CopperModel:
    return (
        ctx.copper
        if isinstance(ctx.copper, CopperModel)
        else CopperModel(static, placement, routing, plane_nets=plane)
    )


def ceil_div(a: Any, b: Any) -> Any:
    return -((-a) // b)


@dataclass(frozen=True, slots=True)
class Win:
    """A boolean raster of ``m[row, col]`` whose cell ``(x0, y0)`` is ``m[0, 0]``."""

    x0: int
    y0: int
    m: Mask

    @property
    def x1(self) -> int:
        return self.x0 + int(self.m.shape[1])

    @property
    def y1(self) -> int:
        return self.y0 + int(self.m.shape[0])


def overlap(a: Win, b: Win) -> Win | None:
    """The cells set in both rasters, as a window of their common box (``None`` when the boxes miss)."""
    x0, y0, x1, y1 = max(a.x0, b.x0), max(a.y0, b.y0), min(a.x1, b.x1), min(a.y1, b.y1)
    if x0 >= x1 or y0 >= y1:
        return None
    m = a.m[y0 - a.y0 : y1 - a.y0, x0 - a.x0 : x1 - a.x0] & b.m[y0 - b.y0 : y1 - b.y0, x0 - b.x0 : x1 - b.x0]
    return Win(x0, y0, m)


class Grid:
    """Cell centres at ``(ox + step // 2 + i * step, oy + step // 2 + j * step)``."""

    __slots__ = ("half", "nx", "ny", "ox", "oy", "step")

    def __init__(self, box: tuple[int, int, int, int], step: int) -> None:
        w, h = box[2] - box[0], box[3] - box[1]
        step = max(step, 1)
        while (w // step + 1) * (h // step + 1) > MAX_CELLS:
            step *= 2
        self.step = step
        self.half = step // 2
        self.ox, self.oy = box[0], box[1]
        self.nx = max((w - self.half) // step + 1, 0)
        self.ny = max((h - self.half) // step + 1, 0)

    def cx(self, i: int) -> int:
        return self.ox + self.half + i * self.step

    def cy(self, j: int) -> int:
        return self.oy + self.half + j * self.step

    def col_of(self, x: int) -> int:
        """Index of the cell that holds the coordinate (floor; may lie outside the grid)."""
        return (x - self.ox) // self.step

    def row_of(self, y: int) -> int:
        return (y - self.oy) // self.step

    def cols(self, lo: int, hi: int) -> tuple[int, int]:
        """First and last column with a centre in ``[lo, hi]``, clipped to the grid (none if first > last)."""
        return (
            max(0, int(ceil_div(lo - self.ox - self.half, self.step))),
            min(self.nx - 1, (hi - self.ox - self.half) // self.step),
        )

    def rows(self, lo: int, hi: int) -> tuple[int, int]:
        return (
            max(0, int(ceil_div(lo - self.oy - self.half, self.step))),
            min(self.ny - 1, (hi - self.oy - self.half) // self.step),
        )

    def centres(self, win: Win) -> tuple[Ints, Ints]:
        """Centre coordinates of the cells of a window, ``(xs per column, ys per row)``."""
        xs = self.ox + self.half + (win.x0 + np.arange(win.m.shape[1], dtype=np.int64)) * self.step
        ys = self.oy + self.half + (win.y0 + np.arange(win.m.shape[0], dtype=np.int64)) * self.step
        return xs, ys


def rasterise(grid: Grid, ring: Ring) -> Win | None:
    """The cells whose centre lies inside the ring (even-odd, half-open: a centre on the left or lower edge is
    in, on the right or upper edge out). ``None`` when no cell centre can be inside."""
    bx0, by0, bx1, by1 = ring.bbox
    wx0, wx1 = grid.cols(bx0, bx1)
    wy0, wy1 = grid.rows(by0, by1)
    if wx0 > wx1 or wy0 > wy1:
        return None
    step, half, ox, oy = grid.step, grid.half, grid.ox, grid.oy
    ax, ay, bx, by = ring.x0, ring.y0, ring.x1, ring.y1
    live = ay != by
    ax, ay, bx, by = ax[live], ay[live], bx[live], by[live]
    ymin, ymax = np.minimum(ay, by), np.maximum(ay, by)
    jlo = np.maximum(ceil_div(ymin - oy - half, step), wy0)
    jhi = np.minimum(ceil_div(ymax - oy - half, step) - 1, wy1)
    cnt = np.maximum(jhi - jlo + 1, 0)
    total = int(cnt.sum())
    height, width = wy1 - wy0 + 1, wx1 - wx0 + 2
    if total == 0:
        return Win(wx0, wy0, np.zeros((height, width - 1), dtype=np.bool_))
    which = repeat(np.arange(cnt.shape[0], dtype=np.int64), cnt)
    start = cumsum(cnt) - cnt
    rows = jlo[which] + (np.arange(total, dtype=np.int64) - repeat(start, cnt))
    y = oy + half + rows * step
    den = (by - ay)[which]
    num = (ax[which] - ox - half) * den + (y - ay[which]) * (bx - ax)[which]
    neg = den < 0
    den = where(neg, -den, den)
    num = where(neg, -num, num)
    col = clip(ceil_div(num, den * step), wx0, wx1 + 1)
    order = lexsort((col, rows))
    flat = (rows[order] - wy0) * width + (col[order] - wx0)
    size = height * width
    diff = np.bincount(flat[0::2], minlength=size) - np.bincount(flat[1::2], minlength=size)
    inside = cumsum(diff.reshape(height, width), axis=1) > 0
    return Win(wx0, wy0, np.ascontiguousarray(inside[:, :-1]))


def paint(target: Mask, win: Win | None, *, xor: bool = False) -> None:
    """OR (or XOR) a window into a full-grid mask."""
    if win is None:
        return
    view = target[win.y0 : win.y1, win.x0 : win.x1]
    if xor:
        view ^= win.m
    else:
        view |= win.m


def near_edges(grid: Grid, rings: list[Ring], margin: int) -> Mask:
    """Cells whose centre is closer than ``margin`` to an edge of any ring (a full-grid mask).

    The distance is decided in exact integers: a float estimate settles every cell that is not within a part
    in 10^9 of the limit, the few left are compared with Python integers."""
    out = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    if margin <= 0 or grid.nx == 0 or grid.ny == 0:
        return out
    r2 = margin * margin
    for ring in rings:
        for ax, ay, bx, by in ring.edge_list():
            c0, c1 = grid.cols(min(ax, bx) - margin, max(ax, bx) + margin)
            r0, r1 = grid.rows(min(ay, by) - margin, max(ay, by) + margin)
            if c0 > c1 or r0 > r1:
                continue
            px = grid.ox + grid.half + np.arange(c0, c1 + 1, dtype=np.int64) * grid.step
            py = grid.oy + grid.half + np.arange(r0, r1 + 1, dtype=np.int64) * grid.step
            qx, qy = meshgrid(px, py)
            dx, dy = bx - ax, by - ay
            l2 = dx * dx + dy * dy
            ex, ey = qx - ax, qy - ay
            d2a = ex * ex + ey * ey
            fx, fy = qx - bx, qy - by
            d2b = fx * fx + fy * fy
            if l2 == 0:
                near = d2a < r2
            else:
                dot = ex * dx + ey * dy
                cross = ex * dy - ey * dx
                mid = cross.astype(np.float64) ** 2 / l2
                tol = r2 * 1e-9
                near = where(dot <= 0, d2a < r2, where(dot >= l2, d2b < r2, mid < r2))
                edge = (dot > 0) & (dot < l2) & (np.abs(mid - r2) <= tol)
                for iy, ix in zip(*np.nonzero(edge), strict=True):
                    near[iy, ix] = int(cross[iy, ix]) ** 2 < r2 * l2
            out[r0 : r1 + 1, c0 : c1 + 1] |= near
    return out


def reach_d2(points: Ints, centres: Ints) -> Ints:
    """Squared distance from each point ``(n, 2)`` to its nearest centre ``(m, 2)``, in chunks."""
    best = np.full(points.shape[0], np.iinfo(np.int64).max, dtype=np.int64)
    chunk = max(1, 2_000_000 // max(centres.shape[0], 1))
    for lo in range(0, points.shape[0], chunk):
        p = points[lo : lo + chunk]
        dx = p[:, None, 0] - centres[None, :, 0]
        dy = p[:, None, 1] - centres[None, :, 1]
        best[lo : lo + chunk] = (dx * dx + dy * dy).min(axis=1)
    return best
