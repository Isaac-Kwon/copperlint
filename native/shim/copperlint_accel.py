"""Spike shim: native kernels when ``copperlint_native`` imports, the pure-Python ones otherwise.

Every function has the signature and result of the Python original in ``copperlint.core.geometry`` /
``copperlint.rules.builtin._prox``. The native module returns ``None`` (or raises ``OverflowError`` for an
integer beyond 128 bits) when a case is outside what it implements: a coordinate at or beyond 2**30, a
non-convex ring, a cost beyond 2**100. The shim then runs the Python code, so results never depend on which
side ran. ``HAVE_NATIVE`` tells which implementation is loaded; ``COPPERLINT_NO_NATIVE=1`` forces Python.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core import geometry as _g
from copperlint.core.model import Polygon
from copperlint.core.units import check_coords
from copperlint.rules.builtin import _prox as _p

try:
    if os.environ.get("COPPERLINT_NO_NATIVE") == "1":
        raise ImportError("disabled")
    import copperlint_native as _n  # pyright: ignore[reportMissingImports]
except ImportError:  # pragma: no cover - depends on the build
    _n = None

HAVE_NATIVE: bool = _n is not None
_BAD_ARG = (TypeError, ValueError, BufferError, OverflowError)


def _flat(poly: Polygon) -> NDArray[np.int64]:
    pts = poly.pts
    if pts.dtype != np.int64 or not pts.flags.c_contiguous:
        pts = np.ascontiguousarray(pts, dtype=np.int64)
    return pts


# --------------------------------------------------------------------------- broad phase


def aabb_pairs(boxes: NDArray[np.int64], margin: int = 0) -> NDArray[np.int64]:
    if _n is None:
        return _g.aabb_pairs(boxes, margin)
    b = check_coords(boxes)
    if b.ndim != 2 or b.shape[1] != 4:
        raise ValueError("boxes must have shape (n, 4)")
    if margin < 0:
        raise ValueError("margin must be >= 0")
    if b.shape[0] < 2:
        return np.empty((0, 2), dtype=np.int64)
    try:
        raw = _n.aabb_pairs(np.ascontiguousarray(b), margin, False)
    except _BAD_ARG:
        return _g.aabb_pairs(boxes, margin)
    return np.frombuffer(raw, dtype=np.int64).reshape(-1, 2)


def overlapping_rows(boxes: NDArray[np.int64], side: int, box: tuple[int, int, int, int]) -> NDArray[np.intp]:
    """Native form of ``_courtyard.overlapping_rows`` (single box against one side's rows)."""
    if _n is None:
        from copperlint.rules.builtin import _courtyard

        return _courtyard.overlapping_rows(boxes, side, box)
    b = boxes[side]
    raw = _n.rows_overlapping(b, b.shape[1], box[0], box[1], box[2], box[3])
    return np.frombuffer(raw, dtype=np.intp)


# --------------------------------------------------------------------------- polygons


def overlap_area(a: Polygon, b: Polygon) -> int:
    if _n is not None:
        try:
            r = _n.overlap_area(_flat(a), _flat(b))
        except _BAD_ARG:
            r = None
        if r is not None:
            return r
    return _g.overlap_area(a, b)


def penetration(a: Polygon, b: Polygon) -> int:
    if _n is not None:
        try:
            r = _n.penetration(_flat(a), _flat(b))
        except _BAD_ARG:
            r = None
        if r is not None:
            return r
    return _g.penetration(a, b)


def gap(a: Polygon, b: Polygon) -> int:
    if _n is not None:
        try:
            r = _n.gap(_flat(a), _flat(b))
        except _BAD_ARG:
            r = None
        if r is not None:
            return r
    return _g.gap(a, b)


def pair_overlap(a: Any, b: Any) -> tuple[int, int, bool, int]:
    """Drop-in for ``_courtyard.pair_overlap``: same flow, area and penetration from one native call that
    reads the pieces' relative rings and offsets directly (no shifted polygon is built)."""
    w = min(a.x1, b.x1) - max(a.x0, b.x0)
    h = min(a.y1, b.y1) - max(a.y0, b.y0)
    if w <= 0 or h <= 0:
        return 0, 0, True, 1
    res = None
    if _n is not None:
        try:
            res = _n.overlap_pen(a.rel.pts, b.rel.pts, a.ox, a.oy, b.ox, b.oy)
        except _BAD_ARG:
            res = None
    if res is None:
        pa, pb = a.poly(), b.poly()
        area = _g.overlap_area(pa, pb)
        if area <= 0:
            return 0, 0, True, 1
        pen = _g.penetration(pa, pb)
    else:
        area, pen = res
        if area <= 0:
            return 0, 0, True, 1
    # direction hint: identical to the Python original
    if a.rel.rect and b.rel.rect:
        right, left = b.x1 - a.x0, a.x1 - b.x0
        up, down = b.y1 - a.y0, a.y1 - b.y0
        if min(right, left) <= min(up, down):
            return area, pen, True, 1 if right <= left else -1
        return area, pen, False, 1 if up <= down else -1
    axis_x = w <= h
    if axis_x:
        sign = 1 if a.x0 + a.x1 >= b.x0 + b.x1 else -1
    else:
        sign = 1 if a.y0 + a.y1 >= b.y0 + b.y1 else -1
    return area, pen, axis_x, sign


# --------------------------------------------------------------------------- assignment


def hungarian(cost: Sequence[Sequence[int]]) -> list[int]:
    if _n is not None:
        try:
            r = _n.hungarian(cost)
        except _BAD_ARG:
            r = None
        if r is not None:
            return r
    return _p.hungarian_py(cost)
