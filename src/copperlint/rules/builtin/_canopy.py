"""Parts that stand over free board area: through-hole bodies with pads only at their rim.

A socketed module, a toroid or a right-angle potentiometer draws a courtyard far larger than its copper:
the pads sit at the edge or on a pair of rows and the rest of the courtyard is body above the board. Other
parts placed under that body are a stack, decided by height, not a footprint-level collision, as long as
they stay clear of the owner's pads. ``free_span`` measures how far inside the courtyard one can get from
every pad of the footprint.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import pad_box_on_board
from copperlint.core.model import Footprint, PadKind

GRID_NM = 500_000
"""Sampling step of the courtyard interior (0.5 mm)."""


def is_through_hole(fp: Footprint) -> bool:
    return any(p.kind is PadKind.THT for p in fp.pads)


def _inside(pts: NDArray[np.int64], ring: NDArray[np.int64]) -> NDArray[np.bool_]:
    """Even-odd point-in-polygon for many points (float arithmetic is fine: a sampling aid, not a verdict)."""
    x = pts[:, 0].astype(np.float64)
    y = pts[:, 1].astype(np.float64)
    inside = np.zeros(len(pts), dtype=bool)
    n = len(ring)
    for k in range(n):
        x0, y0 = float(ring[k][0]), float(ring[k][1])
        x1, y1 = float(ring[(k + 1) % n][0]), float(ring[(k + 1) % n][1])
        if y0 == y1:
            continue
        crosses = (y0 > y) != (y1 > y)
        xi = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
        inside ^= crosses & (x < xi)
    return inside


def free_span(fp: Footprint) -> int:
    """Largest distance (nm) from a courtyard point to the nearest pad box; 0 without courtyard or pads.

    Sampled on a 0.5 mm grid over the mount courtyard in the footprint frame (a point inside a pad box
    counts 0), so good to about the grid step.
    """
    if not fp.courtyard_mount or not fp.pads:
        return 0
    boxes: list[tuple[int, int, int, int]] = []
    for p in fp.pads:
        b = np.asarray(pad_box_on_board(p, 0, 0, 0, 0).pts, dtype=np.int64)
        boxes.append((int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 0].max()), int(b[:, 1].max())))
    bx = np.asarray(boxes, dtype=np.int64)
    best = 0
    for poly in fp.courtyard_mount:
        ring = np.asarray(poly.pts, dtype=np.int64)
        x0, y0 = int(ring[:, 0].min()), int(ring[:, 1].min())
        x1, y1 = int(ring[:, 0].max()), int(ring[:, 1].max())
        xs = np.arange(x0 + GRID_NM // 2, x1, GRID_NM, dtype=np.int64)
        ys = np.arange(y0 + GRID_NM // 2, y1, GRID_NM, dtype=np.int64)
        if len(xs) == 0 or len(ys) == 0:
            continue
        pts = np.empty((len(xs) * len(ys), 2), dtype=np.int64)
        pts[:, 0] = (xs[None, :] + 0 * ys[:, None]).ravel()
        pts[:, 1] = (ys[:, None] + 0 * xs[None, :]).ravel()
        pts = pts[_inside(pts, ring)]
        if len(pts) == 0:
            continue
        dx = np.maximum(np.maximum(bx[None, :, 0] - pts[:, None, 0], pts[:, None, 0] - bx[None, :, 2]), 0)
        dy = np.maximum(np.maximum(bx[None, :, 1] - pts[:, None, 1], pts[:, None, 1] - bx[None, :, 3]), 0)
        d = np.sqrt(dx.astype(np.float64) ** 2 + dy.astype(np.float64) ** 2).min(axis=1)
        best = max(best, int(d.max()))
    return best
