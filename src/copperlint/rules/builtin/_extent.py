"""Shared geometry of the group and separation rules: the area a part covers and the hull of several parts.

A part covers its mount-side courtyard; a part without one covers the box around its pads. Everything is
integer arithmetic on nanometres. The module name starts with an underscore, so the rule loader does not
import it.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from copperlint.core.geometry import area2, pad_box_on_board
from copperlint.core.model import Footprint, Point, Polygon
from copperlint.rules.builtin._soft_common import Pose, convex_hull, mount_polygons

__all__ = ["cover", "cover_area", "hull_area", "hull_points"]


def cover(fp: Footprint, pose: Pose) -> tuple[Polygon, ...]:
    """Mount-side courtyard polygons of ``fp`` at ``pose``, else the hull of its pad boxes, else nothing."""
    polys = mount_polygons(fp, pose)
    if polys:
        return polys
    pts = [
        (int(a), int(b))
        for pad in fp.pads
        for a, b in pad_box_on_board(pad, pose[0], pose[1], pose[2], pose[3]).pts.tolist()
    ]
    hull = convex_hull(pts)
    if len(hull) < 3:
        return ()
    return (Polygon(np.array(hull, dtype=np.int64)),)


def cover_area(fp: Footprint) -> int:
    """Area the part needs (nm2), independent of its pose: courtyard area, else the box around its pads."""
    if fp.courtyard_mount:
        return sum(abs(area2(p)) // 2 for p in fp.courtyard_mount)
    boxes = [pad_box_on_board(p, 0, 0, 0, 0).pts for p in fp.pads]
    if not boxes:
        return 0
    lo = np.min([b.min(axis=0) for b in boxes], axis=0)
    hi = np.max([b.max(axis=0) for b in boxes], axis=0)
    return int(hi[0] - lo[0]) * int(hi[1] - lo[1])


def hull_points(polys: Sequence[Polygon]) -> list[Point]:
    """Convex hull of every corner of ``polys`` (counter-clockwise, collinear points dropped)."""
    return convex_hull([(int(a), int(b)) for p in polys for a, b in p.pts.tolist()])


def hull_area(polys: Sequence[Polygon]) -> int:
    """Area (nm2) of the convex hull of ``polys``; 0 when they span no area."""
    h = hull_points(polys)
    if len(h) < 3:
        return 0
    twice = sum(h[i][0] * h[(i + 1) % len(h)][1] - h[(i + 1) % len(h)][0] * h[i][1] for i in range(len(h)))
    return abs(twice) // 2
