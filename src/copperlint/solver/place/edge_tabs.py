"""Stage 0 for edge connectors: put each part's edge tab on the nearest straight board edge, tab outward.

A part with an edge tab (``Footprint.edge_tab``) is frozen for the later stages (reason ``edge_tab``): the
spiral legaliser and the annealer test sites against the outline box, which a tab hangs over by design. So
the tab gets its site here, once, from geometry alone: for each quarter turn of the part (current rotation
first) whose tab opening runs along an axis, every axis-aligned outer edge that is long enough and faces the
way the tab points (a notch: the other way); the opening goes onto that edge at the point nearest to where
it is now. The nearest site wins (ties: rotation order, then edge order). Parts whose tab is already on the
edge are left alone.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from copperlint.core.geometry import point_in, to_board
from copperlint.core.model import Footprint, Outline
from copperlint.core.units import mm_to_nm
from copperlint.rules.builtin._edge_tab import bulges_out, measure, tab_points, tip_index
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.builtin.hard_edge_tab import PARAMS as TAB_PARAMS

QUARTER = 90_000
FULL = 360_000

Site = tuple[int, int, int]
"""(x, y, rot) board-local nm / mdeg."""


def _edges(outline: Outline) -> list[tuple[str, int, int, int, int]]:
    """Axis-aligned outer edges as ``(axis, fixed, lo, hi, outward)``: ``axis`` ``"h"`` for an edge along x
    (``fixed`` = its y) or ``"v"`` along y; ``outward`` = +1 / -1 along the other axis."""
    ring = [(int(a), int(b)) for a, b in outline.outer.pts.tolist()]
    out: list[tuple[str, int, int, int, int]] = []
    for k, p in enumerate(ring):
        q = ring[(k + 1) % len(ring)]
        if p[1] == q[1] and p[0] != q[0]:
            mid = ((p[0] + q[0]) // 2, p[1])
            probe = (mid[0], mid[1] + 1_000)
            outward = 1 if point_in(probe, outline.outer) < 0 else -1
            out.append(("h", p[1], min(p[0], q[0]), max(p[0], q[0]), outward))
        elif p[0] == q[0] and p[1] != q[1]:
            mid = (p[0], (p[1] + q[1]) // 2)
            probe = (mid[0] + 1_000, mid[1])
            outward = 1 if point_in(probe, outline.outer) < 0 else -1
            out.append(("v", p[0], min(p[1], q[1]), max(p[1], q[1]), outward))
    return out


def tab_site(fp: Footprint, outline: Outline, x: int, y: int, rot: int, side: int) -> Site | None:
    """The nearest pose that puts the tab of ``fp`` on a straight outer edge; ``None`` when no edge fits."""
    if fp.edge_tab is None:
        return None
    chain = np.array(fp.edge_tab, dtype=np.int64)
    tip = tip_index(fp.edge_tab)
    sign = 1 if bulges_out(fp) else -1  # a notch's tip points into the board
    edges = _edges(outline)
    best: tuple[int, int, int, Site] | None = None
    for k in range(4):
        r = (rot + k * QUARTER) % FULL
        pts = to_board(chain, 0, 0, r, side).tolist()
        (ax, ay), (bx, by), (tx, ty) = pts[0], pts[-1], pts[tip]
        if ay == by:
            axis, along, fixed, half = "h", (ax + bx) // 2, ay, abs(bx - ax) // 2
            outward = 1 if ty > fixed else -1
        elif ax == bx:
            axis, along, fixed, half = "v", (ay + by) // 2, ax, abs(by - ay) // 2
            outward = 1 if tx > fixed else -1
        else:
            continue
        for e, (eaxis, efixed, lo, hi, eout) in enumerate(edges):
            if eaxis != axis or eout != outward * sign or hi - lo < 2 * half:
                continue
            if axis == "h":
                mid = min(max(x + along, lo + half), hi - half)
                site = (mid - along, efixed - fixed, r)
            else:
                mid = min(max(y + along, lo + half), hi - half)
                site = (efixed - fixed, mid - along, r)
            d2 = (site[0] - x) ** 2 + (site[1] - y) ** 2
            cand = (d2, k, e, site)
            if best is None or cand[:3] < best[:3]:
                best = cand
    return best[3] if best is not None else None


def off_edge_rows(
    footprints: Sequence[Footprint], outline: Outline, poses: Sequence[tuple[int, int, int, int]]
) -> list[int]:
    """Rows whose tab is not on the edge within the HARD-EDGE-TAB default tolerance."""
    idx = OutlineIndex(outline)
    tol = mm_to_nm(float(TAB_PARAMS["tolerance_mm"].default))  # type: ignore[arg-type]
    out: list[int] = []
    for i, fp in enumerate(footprints):
        if fp.edge_tab is None:
            continue
        x, y, rot, side = poses[i]
        tm = measure(idx, tab_points(fp, x, y, rot, side), tip_index(fp.edge_tab), bulges_out(fp))
        if tm.shortfall(tol) > 0:
            out.append(i)
    return out
