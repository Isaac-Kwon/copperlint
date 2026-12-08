"""Edge tabs on the board: an edge connector's open Edge.Cuts chain (``Footprint.edge_tab``) at a pose.

A tab belongs on the board edge: both chain ends on the outline boundary, and the chain bulging out of the
board (its point farthest from the opening, the "tip", outside the outline region or on its boundary when the
outline already runs around the tab). The same footprint data also describes a notch: a jack or RJ45 part
whose Edge.Cuts chain cuts into the board edge. A chain with copper pads inside it is a tab (the gold
fingers sit on the material it adds); one with none is a notch, whose tip belongs inside the board.
``TabMeasure`` gives the distances that say how far a part is from sitting right.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

import numpy as np

from copperlint.core.geometry import point_in, to_board
from copperlint.core.model import Footprint, PadKind, Polygon
from copperlint.rules.builtin._outline import OutlineIndex, Pt, nearest_on_rings, round_sqrt


def tip_index(chain: tuple[Pt, ...]) -> int:
    """Index of the chain point farthest from the line through its two ends (first one on a tie)."""
    (ax, ay), (bx, by) = chain[0], chain[-1]
    best, at = -1, 1
    for k in range(1, len(chain) - 1):
        px, py = chain[k]
        d = abs((bx - ax) * (py - ay) - (by - ay) * (px - ax))
        if d > best:
            best, at = d, k
    return at


def bulges_out(fp: Footprint) -> bool:
    """The chain is a tab (adds material outside the board) rather than a notch: a copper pad centre lies
    inside the chain closed across its opening, or on it."""
    if fp.edge_tab is None:
        return False
    try:
        region = Polygon(np.array(fp.edge_tab, dtype=np.int64))
    except ValueError:
        return False
    return any(pad.kind is not PadKind.NPTH and point_in(pad.at, region) >= 0 for pad in fp.pads)


def tab_points(fp: Footprint, x: int, y: int, rot: int, side: int) -> list[Pt]:
    """The tab chain in the board-local frame at the pose (empty when the part has no tab)."""
    if fp.edge_tab is None:
        return []
    pts = to_board(np.array(fp.edge_tab, dtype=np.int64), x, y, rot, side)
    return [(int(a), int(b)) for a, b in pts.tolist()]


def tab_region(fp: Footprint, x: int, y: int, rot: int, side: int) -> Polygon | None:
    """The tab chain closed across its opening: the board material the tab adds, at the pose."""
    pts = tab_points(fp, x, y, rot, side)
    if len(pts) < 3:
        return None
    try:
        return Polygon(np.array(pts, dtype=np.int64))
    except ValueError:
        return None


def in_region(idx: OutlineIndex, p: Pt) -> bool:
    """``p`` is strictly inside the outline region (on material, not on an edge)."""
    if point_in(p, idx.outline.outer) <= 0:
        return False
    return all(point_in(p, h) < 0 for h in idx.outline.holes)


def edge_distance(idx: OutlineIndex, p: Pt) -> tuple[int, tuple[Fraction, Fraction]]:
    """Distance (nm, rounded) from ``p`` to the nearest outline edge, and that nearest point."""
    near = nearest_on_rings(p, idx.rings)
    assert near is not None
    return round_sqrt(near[0]), near[1]


@dataclass(frozen=True, slots=True)
class TabMeasure:
    start: int
    """Distance from the first chain end to the board edge (nm)."""
    end: int
    """Distance from the last chain end to the board edge (nm)."""
    inward: int
    """How far the tip lies on the wrong side of the edge (nm): inside the board for a tab, outside it for a
    notch; 0 when it is on the right side or on the edge."""
    target: tuple[int, int]
    """Translation (nm) that brings the opening's midpoint onto the nearest edge point."""

    def shortfall(self, tol: int) -> int:
        return max(0, self.start - tol) + max(0, self.end - tol) + (self.inward if self.inward > tol else 0)


def measure(idx: OutlineIndex, pts: list[Pt], tip: int, out: bool = True) -> TabMeasure:
    """``out``: the chain is a tab (``bulges_out``), else a notch."""
    a, b = pts[0], pts[-1]
    da, _ = edge_distance(idx, a)
    db, _ = edge_distance(idx, b)
    t = pts[tip]
    dt, _ = edge_distance(idx, t)
    inward = dt if dt > 0 and in_region(idx, t) == out else 0
    mid = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)
    _, q = edge_distance(idx, mid)
    tx = round(q[0] - mid[0])
    ty = round(q[1] - mid[1])
    return TabMeasure(da, db, inward, (int(tx), int(ty)))
