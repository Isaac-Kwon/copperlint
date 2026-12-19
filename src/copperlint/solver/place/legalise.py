"""Spiral legaliser: move rows out of HARD violations to the nearest free grid point.

Candidates for a row are the grid points on square rings around its pose (ring spacing a quarter of the
smaller courtyard side, snapped up to the grid), each with every rotation of the row's set, current rotation
first. A cheap box test against the other courtyard boxes and the outline box filters candidates; the truth
is the HARD rules' change, which must be negative. Among the accepted candidates of the first ring that has
one the lowest ``(hard change, search value)`` wins, ties by enumeration order.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint import _native as native
from copperlint.core.geometry import overlap_area
from copperlint.core.model import Polygon
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import Move
from copperlint.rules.builtin._canopy import free_span, is_through_hole
from copperlint.rules.builtin._courtyard import courtyard_area, is_stand_in
from copperlint.rules.builtin._parts import has_nets, is_mounting_hole, is_overlap_exempt
from copperlint.rules.builtin.hard_keepout import area_sides
from copperlint.solver.evaluate import HardFindings
from copperlint.solver.legalise import Site, ring_points, search_site
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective

__all__ = [
    "LegaliseResult",
    "Occupancy",
    "legalise",
    "legalise_row",
    "push_row",
    "reserve_sites",
    "ring_points",
]

_FAR = 1 << 40
PUSH_ENUM_LIMIT = 12_000
FREE_SITE_ENUM_LIMIT = 30_000
FULL_COVER_ENUM_LIMIT = 1_000_000
"""Most candidates (points times rotations) one ``legalise_row`` call may enumerate beyond the base limit,
shared by its passes (coarse spacing first, so the board is covered coarsely before fine spacing spends
the rest). A count, not a clock, so runs stay reproducible and a part that fits nowhere ends in bounded
time; the exact checks stay limited to the candidate limit."""
RESERVE_ENUM_LIMIT = 120_000
OVERHANG_PENALTY = 1 << 60
"""Added to a push site whose courtyard leaves the board, so such sites come last."""
"""Candidate poses a push looks at before it takes the best few (a count, so runs stay reproducible)."""


@dataclass(frozen=True, slots=True)
class Tolerance:
    """What the overlap rule lets through, so that the box filter does not drop sites it would accept.

    ``marker``: never reported. ``canopy``: a through-hole body that stands over free area; a part with at
    most ``ratio`` of its courtyard area may sit under it (the exact check still looks at its pads).
    ``tht``: through-hole rows (two of them may overlap up to the library margin). ``hole``: mounting holes,
    which nothing may sit under; two of them may overlap."""

    marker: NDArray[np.bool_]
    canopy: NDArray[np.bool_]
    tht: NDArray[np.bool_]
    area: NDArray[np.int64]
    ratio: float
    tol: int
    tol_tht: int
    hole: NDArray[np.bool_]
    standin: NDArray[np.bool_] | None = None
    """Rows whose courtyard is the stand-in made of their pads (see ``stand_in_courtyard``)."""
    tol_standin: int = 0
    """Penetration below which a pair of one stand-in and one real courtyard is noise."""

    def lax(self, row: int) -> NDArray[np.bool_]:
        """Rows the filter must not let block ``row`` (and that ``row`` must not be blocked by)."""
        m = self.marker | bool(self.marker[row])
        if self.canopy[row]:
            m = m | ((self.area <= self.ratio * self.area[row]) & ~self.hole)
        if self.hole[row]:
            return m | self.hole
        return m | (self.canopy & (self.area[row] <= self.ratio * self.area))

    def margin(self, row: int) -> NDArray[np.int64]:
        """Per other row, the box penetration (nm) below which an overlap with ``row`` is noise."""
        si = self.standin
        if si is not None and si.any():
            both = si == bool(si[row])  # same kind: plain limit; one stand-in only: its own, never lower
            base = np.where(both, self.tol, max(self.tol, self.tol_standin)).astype(np.int64)  # pyright: ignore[reportUnknownMemberType]
            if self.tht[row] and not si[row]:
                return np.where(self.tht & ~si, max(self.tol, self.tol_tht), base).astype(np.int64)  # pyright: ignore[reportUnknownMemberType]
            return base
        if self.tht[row]:
            return np.where(self.tht, self.tol_tht, self.tol).astype(np.int64)  # pyright: ignore[reportUnknownMemberType]
        return np.full(len(self.tht), self.tol, dtype=np.int64)


def tolerance(obj: Objective) -> Tolerance:
    roles = {str(c["id"]): str(c.get("role", "")) for c in obj.facts.get("components", ())}
    has = has_nets(obj.static)
    fps = obj.static.footprints
    span = mm_to_nm(obj.param("HARD-OVERLAP", "stack_free_span_mm", 6.0))
    hole = [is_mounting_hole(fp) for fp in fps]
    tht = [is_through_hole(fp) and not h for fp, h in zip(fps, hole, strict=True)]
    tol = mm_to_nm(obj.param("HARD-OVERLAP", "min_penetration_mm", 0.05))
    return Tolerance(
        np.array([is_overlap_exempt(fp, roles.get(fp.key), has) for fp in fps], dtype=np.bool_),
        np.array(
            [t and span > 0 and free_span(fp) >= span for fp, t in zip(fps, tht, strict=True)], dtype=np.bool_
        ),
        np.array(tht, dtype=np.bool_),
        np.array(
            [courtyard_area(fp) for fp in fps],
            dtype=np.int64,
        ),
        obj.param("HARD-OVERLAP", "stack_size_ratio", 0.5),
        tol,
        max(tol, mm_to_nm(obj.param("HARD-OVERLAP", "min_penetration_tht_mm", 1.0))),
        np.array(hole, dtype=np.bool_),
        np.array([is_stand_in(fp) for fp in fps], dtype=np.bool_),
        mm_to_nm(obj.param("HARD-OVERLAP", "min_penetration_stand_in_mm", 0.25)),
    )


class Occupancy:
    """Courtyard boxes per board side for the box filter, kept in step with the objective's poses."""

    def __init__(self, shapes: Shapes, obj: Objective) -> None:
        self.shapes = shapes
        n = obj.n
        self.tole = tolerance(obj)
        self._row_filter: dict[int, tuple[NDArray[np.int64], NDArray[np.bool_]]] = {}
        self.boxes: NDArray[np.int64] = np.empty((2, 4, n), dtype=np.int64)
        self.boxes[:, 0:2, :] = _FAR
        self.boxes[:, 2:4, :] = -_FAR
        self.areas: list[tuple[Box, Polygon, tuple[int, ...]]] = []
        for a in obj.static.rule_areas:
            if "footprints" in a.forbids or "pads" in a.forbids:
                pts = a.polygon.pts
                box = (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max()))
                self.areas.append((box, a.polygon, area_sides(a)))
        for r in range(n):
            self.update(r, obj.pose(r))

    def in_keepout(self, side: int, box: Box | None) -> bool:
        """The box on board side ``side`` overlaps a rule area that forbids footprints or pads there."""
        if box is None:
            return False
        for abox, poly, sides in self.areas:
            if side in sides and boxes_overlap(box, abox):
                ring = Polygon(
                    np.array(
                        [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]],
                        dtype=np.int64,
                    )
                )
                if overlap_area(ring, poly) > 0:
                    return True
        return False

    def update(self, row: int, pose: tuple[int, int, int, int]) -> None:
        x, y, rot, side = pose
        placed = self.shapes.placed(row, x, y, rot, side)
        for s in (0, 1):
            b = placed[s]
            if b is None:
                self.boxes[s, 0:2, row] = _FAR
                self.boxes[s, 2:4, row] = -_FAR
            else:
                self.boxes[s, :, row] = b

    def row_filter(self, row: int) -> tuple[NDArray[np.int64], NDArray[np.bool_]]:
        """``(margin, lax)`` of ``row`` (see ``Tolerance``); they depend on the row only, so they are kept."""
        hit = self._row_filter.get(row)
        if hit is None:
            hit = self._row_filter[row] = (self.tole.margin(row), self.tole.lax(row))
        return hit

    def free(self, row: int, placed: tuple[Box | None, Box | None]) -> bool:
        """No other row's box on the same side overlaps (positive area), apart from the overlaps the rule
        lets through (see ``Tolerance``)."""
        return bool(self.tole.marker[row]) or self._free(row, placed, True)

    def _free(self, row: int, placed: tuple[Box | None, Box | None], skip_lax: bool) -> bool:
        margin, lax = self.row_filter(row)
        for s in (0, 1):
            b = placed[s]
            if b is None:
                continue
            arr = self.boxes[s]
            hit = (arr[0] < b[2]) & (arr[2] > b[0]) & (arr[1] < b[3]) & (arr[3] > b[1])
            hit[row] = False
            if skip_lax:
                ox = np.minimum(b[2], arr[2]) - np.maximum(b[0], arr[0])
                oy = np.minimum(b[3], arr[3]) - np.maximum(b[1], arr[1])
                hit &= (np.minimum(ox, oy) >= margin) & ~lax
            if bool(hit.any()):
                return False
        return True

    def conflicts(self, row: int, placed: tuple[Box | None, Box | None]) -> dict[int, int]:
        """Rows whose box would clash with ``placed`` (as ``free`` judges it), with the overlap area (nm2)."""
        out: dict[int, int] = {}
        if self.tole.marker[row]:
            return out
        margin, lax = self.row_filter(row)
        for s in (0, 1):
            b = placed[s]
            if b is None:
                continue
            arr = self.boxes[s]
            ox = np.minimum(b[2], arr[2]) - np.maximum(b[0], arr[0])
            oy = np.minimum(b[3], arr[3]) - np.maximum(b[1], arr[1])
            hit = (ox > 0) & (oy > 0) & (np.minimum(ox, oy) >= margin) & ~lax
            hit[row] = False
            for k in np.flatnonzero(hit).tolist():  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                out[int(k)] = out.get(int(k), 0) + int(ox[k]) * int(oy[k])
        return out

    def overlaps_any(self, row: int) -> bool:
        placed = (
            (
                int(self.boxes[0, 0, row]),
                int(self.boxes[0, 1, row]),
                int(self.boxes[0, 2, row]),
                int(self.boxes[0, 3, row]),
            ),
            (
                int(self.boxes[1, 0, row]),
                int(self.boxes[1, 1, row]),
                int(self.boxes[1, 2, row]),
                int(self.boxes[1, 3, row]),
            ),
        )
        out: list[Box | None] = [None, None]
        for s in (0, 1):
            b = placed[s]
            out[s] = None if b[0] > b[2] else b
        return not self._free(row, (out[0], out[1]), True)


@dataclass(slots=True)
class LegaliseResult:
    moved: list[int]
    unplaceable: list[tuple[int, str]]


def _inside(b: Box | None, o: Box) -> bool:
    return b is None or (b[0] >= o[0] and b[1] >= o[1] and b[2] <= o[2] and b[3] <= o[3])


def _steps(cons: Constraints, coarse: int) -> list[int]:
    """Ring spacings to try, coarse first: a big part can have a narrow feasible region that a quarter-side
    step steps over, so the step is halved, quartered and finally cut to 1 mm (never below the grid)."""
    out = [coarse]
    for fine in (coarse // 2, coarse // 4, 1_000_000):
        fine = max(cons.grid, -(-fine // cons.grid) * cons.grid)
        if fine < out[-1]:
            out.append(fine)
    return out


def _centre(cons: Constraints, x: int, y: int, oline: Box, row: int | None = None) -> tuple[int, int]:
    """Where a site search starts: the row's pose snapped to the grid; a pose outside the outline box
    (a part parked beside the board) starts at the nearest point of the box instead, because the rings
    reach only a board's width from the centre and the enumeration limit ends them sooner still. A row
    outside its fence starts at the fence's centre.
    A row that slides along an edge starts on its edge line."""
    fc = cons.fence_centre(row, x, y) if row is not None else None
    if fc is not None:
        x, y = fc
    cx = cons.snap_x(min(max(x, oline[0]), oline[2]))
    cy = cons.snap_y(min(max(y, oline[1]), oline[3]))
    return (cx, cy) if row is None else cons.project(row, cx, cy)


def _on_board(
    shapes: Shapes, row: int, x: int, y: int, rot: int, side: int, oline: Box, strict: bool
) -> bool:
    """``strict``: the whole courtyard is on the board (what a human wants). Otherwise only what the outline
    rule asks: the pads are (a part without pads: its courtyard)."""
    placed = shapes.placed(row, x, y, rot, side)
    if not strict:
        pads = shapes.pads_placed(row, x, y, rot, side)
        if pads is not None:
            return _inside(pads, oline)
    return _inside(placed[0], oline) and _inside(placed[1], oline)


def _native_ring_mask(
    occ: Occupancy,
    shapes: Shapes,
    row: int,
    side: int,
    rots: Sequence[int],
    oline: Box,
    strict: bool,
) -> Callable[[Sequence[tuple[int, int]]], Sequence[int] | None] | None:
    """The native box filter for a whole ring of candidates: 1 where the pose is on the board and free (what
    ``_on_board`` and ``Occupancy.free`` decide together), else 0. ``None`` without the native module."""
    mod = native.NATIVE
    if mod is None:
        return None
    n = occ.boxes.shape[2]
    rel = np.zeros((len(rots), 2, 5), dtype=np.int64)
    pads = np.zeros((len(rots), 5), dtype=np.int64)
    for r, rot in enumerate(rots):
        for s, b in enumerate(shapes.rel(row, rot, side)):
            if b is not None:
                rel[r, s] = (*b, 1)
        p = shapes.pad_rel(row, rot, side)
        if p is not None:
            pads[r] = (*p, 1)
    margin, lax = occ.row_filter(row)
    margin = np.ascontiguousarray(margin, dtype=np.int64)
    lax8 = np.ascontiguousarray(lax, dtype=np.bool_).view(np.uint8)
    marker = bool(occ.tole.marker[row])
    boxes = np.ascontiguousarray(occ.boxes)

    def mask(pts: Sequence[tuple[int, int]]) -> Sequence[int] | None:
        if not pts:
            return ()
        try:
            out = mod.site_scan(
                boxes, n, row, marker, margin, lax8, rel, pads, oline, strict,
                np.array(pts, dtype=np.int64), len(rots),
            )  # fmt: skip
        except native.BAD_ARGUMENT:
            return None
        return None if out is None else bytes(out)

    return mask


def _lattice_reach(max_enum: int, n_rots: int, reach: int) -> int:
    """Rings of a search that its enumeration limit can let it reach (ring ``k`` starts after
    ``(2k - 1)**2 * n_rots`` enumerated candidates), capped at ``reach``."""
    return min(reach, math.isqrt(max_enum // max(1, n_rots)) // 2 + 2)


def _span(lo: Any, hi: Any, c: int, sp: int) -> tuple[Any, Any]:
    """Lattice indices ``i`` with ``lo <= c + i * sp <= hi`` (ceil and floor division; ints or arrays)."""
    return -((c - lo) // sp), (hi - c) // sp


def _lattice_grids(
    occ: Occupancy,
    shapes: Shapes,
    row: int,
    side: int,
    rots: Sequence[int],
    oline: Box,
    strict: bool,
    centre: tuple[int, int],
    spacing: int,
    rings: int,
    *,
    vacate: Collection[int] = (),
    extra: Mapping[int, tuple[Box | None, Box | None]] | None = None,
) -> NDArray[np.bool_]:
    """The box tests of the site searches for every point of the lattice ``centre + spacing * (i, j)`` with
    ``|i|, |j| <= rings``: ``grids[r, j + rings, i + rings]`` is True where ``row`` at rotation ``rots[r]`` is
    on the board (``_on_board``) and clear of the other rows' boxes (``Occupancy.free``; the rows in
    ``vacate`` do not count, and the boxes in ``extra`` count as those rows' boxes even for a marker row, as
    ``_free_site`` judges ``pending``).

    With the courtyard box ``a`` of a rotation fixed, the lattice points where it lies inside the outline box
    form one rectangle, and so do the points where it clashes with another box ``o``: the overlap
    ``min(a2 + x, o2) - max(a0 + x, o0)`` is at least the margin ``t`` (at least 1) exactly when
    ``o0 - a2 + t <= x <= o2 - a0 - t`` and both widths are at least ``t``; likewise in y. The clash
    rectangles are summed in a difference array, so a grid costs one pass over the rows."""
    k_max = rings
    size = 2 * k_max + 1
    cx, cy = centre
    sp = spacing
    margin, lax = occ.row_filter(row)
    t_all = np.maximum(margin, 1)
    keep = ~lax
    keep[row] = False
    for v in vacate:
        keep[v] = False
    marker = bool(occ.tole.marker[row])
    sources: list[tuple[NDArray[np.int64], NDArray[np.int64]]] = []
    """Per board side: boxes (4 x m) that block, and their margins."""
    for s in (0, 1):
        o = occ.boxes[s][:, keep] if not marker else np.empty((4, 0), dtype=np.int64)
        t = t_all[keep] if not marker else np.empty(0, dtype=np.int64)
        if extra:
            add = [(b[s], int(t_all[k])) for k, b in extra.items() if not lax[k] and b[s] is not None]
            if add:
                o = np.concatenate((o, np.array([b for b, _ in add], dtype=np.int64).T), axis=1)  # pyright: ignore[reportUnknownMemberType]
                t = np.concatenate((t, np.array([m for _, m in add], dtype=np.int64)))  # pyright: ignore[reportUnknownMemberType]
        sources.append((o, t))

    grids = np.zeros((len(rots), size, size), dtype=np.bool_)
    for r, rot in enumerate(rots):
        rel = shapes.rel(row, rot, side)
        inside: list[Box] = [b for b in rel if b is not None]
        if not strict:
            pads = shapes.pad_rel(row, rot, side)
            if pads is not None:
                inside = [pads]
        xlo, ylo, xhi, yhi = -_FAR, -_FAR, _FAR, _FAR
        for a in inside:
            xlo, xhi = max(xlo, oline[0] - a[0]), min(xhi, oline[2] - a[2])
            ylo, yhi = max(ylo, oline[1] - a[1]), min(yhi, oline[3] - a[3])
        i0, i1 = _span(xlo, xhi, cx, sp)
        j0, j1 = _span(ylo, yhi, cy, sp)
        i0, i1, j0, j1 = max(i0, -k_max), min(i1, k_max), max(j0, -k_max), min(j1, k_max)
        if i0 > i1 or j0 > j1:
            continue
        grids[r, j0 + k_max : j1 + k_max + 1, i0 + k_max : i1 + k_max + 1] = True
        diff = np.zeros((size + 1, size + 1), dtype=np.int32)
        painted = False
        for s in (0, 1):
            a = rel[s]
            o, t = sources[s]
            if a is None or not o.shape[1]:
                continue
            sel = (o[2] - o[0] >= t) & (o[3] - o[1] >= t) & (a[2] - a[0] >= t) & (a[3] - a[1] >= t)
            o, t = o[:, sel], t[sel]
            bi0, bi1 = _span(o[0] - a[2] + t, o[2] - a[0] - t, cx, sp)
            bj0, bj1 = _span(o[1] - a[3] + t, o[3] - a[1] - t, cy, sp)
            bi0, bi1 = np.maximum(bi0, -k_max), np.minimum(bi1, k_max)
            bj0, bj1 = np.maximum(bj0, -k_max), np.minimum(bj1, k_max)
            hit = (bi0 <= bi1) & (bj0 <= bj1)
            lo_i: NDArray[np.int64] = bi0[hit] + k_max
            hi_i: NDArray[np.int64] = bi1[hit] + k_max + 1
            lo_j: NDArray[np.int64] = bj0[hit] + k_max
            hi_j: NDArray[np.int64] = bj1[hit] + k_max + 1
            if not len(lo_i):
                continue
            painted = True
            # the corners of each clash rectangle in a 2-D difference array (summed up below)
            rows_ = np.concatenate((lo_j, lo_j, hi_j, hi_j))  # pyright: ignore[reportUnknownMemberType]
            cols_ = np.concatenate((lo_i, hi_i, lo_i, hi_i))  # pyright: ignore[reportUnknownMemberType]
            ones = np.ones(len(lo_i), dtype=np.int32)
            np.add.at(diff, (rows_, cols_), np.concatenate((ones, -ones, -ones, ones)))  # pyright: ignore[reportUnknownMemberType]
        if painted:
            grids[r] &= diff.cumsum(axis=0).cumsum(axis=1)[:size, :size] == 0
    return grids


def _lattice_ring_mask(
    occ: Occupancy,
    shapes: Shapes,
    row: int,
    side: int,
    rots: Sequence[int],
    oline: Box,
    strict: bool,
    centre: tuple[int, int],
    spacing: int,
    rings: int,
) -> Callable[[Sequence[tuple[int, int]]], Sequence[int] | None]:
    """``_native_ring_mask`` in numpy (``_lattice_grids``), for the lattice ``centre + spacing * (i, j)``
    with ``|i|, |j| <= rings``. A point off the grid gets no answer (``None``: the caller runs the
    prefilter)."""
    k_max = rings
    cx, cy = centre
    sp = spacing
    grids = _lattice_grids(occ, shapes, row, side, rots, oline, strict, centre, spacing, rings)

    def mask(pts: Sequence[tuple[int, int]]) -> Sequence[int] | None:
        if not pts:
            return ()
        p = np.array(pts, dtype=np.int64)
        dx, dy = p[:, 0] - cx, p[:, 1] - cy
        i, j = dx // sp, dy // sp
        if bool((i * sp != dx).any() or (j * sp != dy).any()):
            return None
        if int(np.abs(i).max()) > k_max or int(np.abs(j).max()) > k_max:
            return None
        return grids[:, j + k_max, i + k_max].T.astype(np.uint8).tobytes()

    return mask


def _ring_offsets(k: int) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
    """``ring_points(k)`` as two index arrays, in the same order."""
    if k == 0:
        return np.zeros(1, dtype=np.int64), np.zeros(1, dtype=np.int64)
    up = np.arange(-k, k, dtype=np.int64)
    down = np.arange(k, -k, -1, dtype=np.int64)
    full_k = np.full(2 * k, k, dtype=np.int64)
    i = np.concatenate((up, full_k, down, -full_k))  # pyright: ignore[reportUnknownMemberType]
    j = np.concatenate((-full_k, up, full_k, down))  # pyright: ignore[reportUnknownMemberType]
    return i, j


def legalise_row(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    occ: Occupancy,
    rec: Recorder,
    row: int,
    *,
    max_candidates: int,
    kind: str = "legalise",
    stray: bool = False,
    why: dict[int, str] | None = None,
) -> bool | None:
    """Try to move ``row`` out of its violations. True: moved. False: no free spot. None: budget over.

    ``stray``: the row is in no HARD violation but outside its fence; it moves to a site inside where it is
    in none either (the prefilter keeps the search inside the fence). ``why``: when no site is found,
    the reason is stored under ``row``."""
    x0, y0, rot0, side = obj.pose(row)
    oline = outline_box(obj.base.outline)
    cmin = shapes.rel(row, rot0, side)
    sides = [b for b in cmin if b is not None]
    if sides:
        min_side = min(min(b[2] - b[0], b[3] - b[1]) for b in sides)
    else:
        min_side = cons.grid * 4
    coarse = max(cons.grid, -(-(min_side // 4) // cons.grid) * cons.grid)
    rots = [rot0, *[r for r in cons.rot_sets[row] if r != rot0]]

    def prefilter(strict: bool) -> Callable[[int, int, int], bool]:
        def ok(x: int, y: int, rot: int) -> bool:
            if not cons.tether_ok(row, x, y, rot):
                return False
            if not _on_board(shapes, row, x, y, rot, side, oline, strict):
                return False
            placed = shapes.placed(row, x, y, rot, side)
            return (
                occ.free(row, placed)
                and not occ.in_keepout(0, placed[0])
                and not occ.in_keepout(1, placed[1])
            )

        return ok

    # Sites with the whole courtyard on the board come first; only when there are none, sites that overhang
    # with their pads inside.
    steps = _steps(cons, coarse)
    site: Site | None = None
    tried = 0
    capped = False
    spare = FULL_COVER_ENUM_LIMIT
    centre = _centre(cons, x0, y0, oline, row)
    for strict in (True, False):
        # Spacings run coarse to fine, but a find does not end the tier: a finer spacing may hold a nearer
        # site (a narrow gap the coarse lattice steps over), so it searches only the rings closer than the
        # best site so far.
        best: Site | None = None
        best_d: int = 0
        for spacing in steps:
            reach: int = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
            if best is not None:
                reach = min(reach, (best_d - 1) // spacing)
                if reach < 0:
                    continue
            # every ring up to the board's reach is enumerated (a fine ring spacing on a large board would
            # otherwise end on the enumeration limit before it has seen the far side of the board)
            full = (2 * reach + 1) ** 2 * len(rots)
            base = max_candidates * 40
            max_enum = base + max(0, min(full - base, spare))
            spare -= max_enum - base
            ring_mask = _native_ring_mask(occ, shapes, row, side, rots, oline, strict)
            if ring_mask is None:
                k_max = _lattice_reach(max_enum, len(rots), reach)
                ring_mask = _lattice_ring_mask(
                    occ, shapes, row, side, rots, oline, strict, centre, spacing, k_max
                )
            site = search_site(
                obj,
                row,
                centre=centre,
                rots=rots,
                spacing=spacing,
                rings=reach,
                prefilter=prefilter(strict),
                ring_mask=_within_tether(cons, row, len(rots), ring_mask),
                max_checks=max_candidates,
                max_enum=max_enum,
                spend=rec.spend,
                stop=rec.halted,
                clear={} if stray else None,
                must_move=stray,
                shaping_scale=obj.config.shaping_scale,
            )
            tried += site.checks
            capped = capped or site.status == "budget"
            if site.status == "spent":
                return None
            if site.status == "found" and site.pose is not None:
                best = site
                best_d = max(abs(site.pose[0] - centre[0]), abs(site.pose[1] - centre[1]))
                if not obj.config.nearest_site:
                    break
        if best is not None:
            site = best
            break
    assert site is not None
    if site.pose is None:
        if why is not None:
            why[row] = _no_site_reason(cmin, oline, tried, capped)
        return False
    x, y, rot = site.pose
    move = Move((row,), (x,), (y,), (rot,), (side,))
    rec.commit(obj, kind, move, obj.evaluate(move, exact=False))
    occ.update(row, obj.pose(row))
    return True


def _within_tether(
    cons: Constraints,
    row: int,
    n_rots: int,
    base: Callable[[Sequence[tuple[int, int]]], Sequence[int] | None] | None,
) -> Callable[[Sequence[tuple[int, int]]], Sequence[int] | None] | None:
    """``base`` with the edge line and the tether of the row added: ``tether_ok`` drops a point off the line
    or beyond the tether at once, so the mask does too (the search still counts it) instead of running the
    prefilter on it. The fence depends on the rotation and stays with the prefilter."""
    slide = cons.slide.get(row)
    tether = cons.tether.get(row)
    if slide is None and tether is None:
        return base
    start = cons.tether_start_d2.get(row)

    def mask(pts: Sequence[tuple[int, int]]) -> Sequence[int] | None:
        got = base(pts) if base is not None else None
        on = np.ones(len(pts), dtype=np.bool_)
        if slide is not None:
            on &= np.array([p[slide[0]] == slide[1] for p in pts], dtype=np.bool_)
        if tether is not None:
            for k, p in enumerate(pts):
                if on[k]:
                    d2 = (p[0] - tether[0]) ** 2 + (p[1] - tether[1]) ** 2
                    on[k] = d2 <= tether[2] * tether[2] or (start is not None and d2 <= start)
        keep = on.astype(np.uint8).repeat(n_rots)
        if got is None:
            return bytes(keep)
        flags = np.asarray(bytearray(got) if isinstance(got, (bytes, bytearray)) else got, dtype=np.uint8)
        return bytes(flags & keep)

    return mask


def _no_site_reason(cmin: tuple[Box | None, Box | None], oline: Box, tried: int, capped: bool) -> str:
    """Why a site search found nothing: a count of exact checks that did not lower HARD, the candidate
    limit, or no free area for the courtyard (sizes in mm)."""
    boxes = [b for b in cmin if b is not None]
    size = ""
    if boxes:
        w = max(b[2] - b[0] for b in boxes)
        h = max(b[3] - b[1] for b in boxes)
        bw, bh = (oline[2] - oline[0]) / 1e6, (oline[3] - oline[1]) / 1e6
        size = f" ({w / 1e6:.1f} x {h / 1e6:.1f} mm courtyard, {bw:.1f} x {bh:.1f} mm board)"
    if capped:
        return f"no free grid point accepted within the candidate limit{size}"
    if tried:
        return f"{tried} candidate sites passed the box filter but none lowered the HARD violations{size}"
    return f"no free site: the courtyard fits nowhere among the other parts and the board outline{size}"


def _free_site(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    occ: Occupancy,
    row: int,
    pending: Mapping[int, tuple[Box | None, Box | None]],
    oline: Box,
    *,
    limit: int = FREE_SITE_ENUM_LIMIT,
) -> tuple[int, int, int] | None:
    """Nearest pose of ``row`` that is free by the box filter, treating the boxes in ``pending`` (rows that
    are about to move, at their new poses) as occupied. No exact check: the caller prices the whole move."""
    x0, y0, rot0, side = obj.pose(row)
    sides = [b for b in shapes.rel(row, rot0, side) if b is not None]
    min_side = min((min(b[2] - b[0], b[3] - b[1]) for b in sides), default=cons.grid * 4)
    coarse = max(cons.grid, -(-(min_side // 4) // cons.grid) * cons.grid)
    rots = [rot0, *[r for r in cons.rot_sets[row] if r != rot0]]
    cx, cy = _centre(cons, x0, y0, oline, row)
    n_rots = len(rots)
    for strict, spacing in [(t, sp) for t in (True, False) for sp in _steps(cons, coarse)]:
        reach = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
        # the box tests of every point the limit lets the search reach (the old boxes of the rows in
        # pending are about to be vacated, their new boxes count instead)
        k_max = _lattice_reach(limit, n_rots, reach)
        grids = _lattice_grids(
            occ,
            shapes,
            row,
            side,
            rots,
            oline,
            strict,
            (cx, cy),
            spacing,
            k_max,
            vacate=pending,
            extra=pending,
        )
        enumerated = 0
        for k in range(reach + 1):
            if enumerated > limit:
                break
            assert k <= k_max  # (see _lattice_reach)
            ii, jj = _ring_offsets(k)
            enumerated += len(ii) * n_rots
            hits = np.flatnonzero(grids[:, jj + k_max, ii + k_max].T)  # pyright: ignore[reportUnknownMemberType]
            for flat in hits.tolist():  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                p, r = divmod(int(flat), n_rots)  # pyright: ignore[reportUnknownArgumentType]
                x, y, rot = cx + int(ii[p]) * spacing, cy + int(jj[p]) * spacing, rots[r]
                if (x, y, rot) == (x0, y0, rot0) or not cons.tether_ok(row, x, y, rot):
                    continue
                placed = shapes.placed(row, x, y, rot, side)
                if occ.in_keepout(0, placed[0]) or occ.in_keepout(1, placed[1]):
                    continue
                return (x, y, rot)
    return None


def _push_candidates(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    occ: Occupancy,
    row: int,
    rots: Sequence[int],
    oline: Box,
    coarse: int,
    sites: int,
) -> list[tuple[int, int, tuple[int, int, int]]]:
    """Poses where ``row`` lands only on movable parts, as ``(estimate, order, pose)``: the estimate is the
    summed box overlap (nm2) with the parts it lands on (``OVERHANG_PENALTY`` added when the courtyard leaves
    the board), ``order`` counts the accepted poses in enumeration order (rings outward, coarse spacing
    first; a spacing ends the search once ``sites`` poses are found). The pads must be on the board, the
    pose must not be the current one, and tether and keepouts must allow it.

    A ring is judged at once in numpy: candidate boxes against the other rows' boxes near the searched
    region, with ``Occupancy.conflicts``'s test (positive overlap, at least the margin, not let through)."""
    x0, y0, rot0, side = obj.pose(row)
    cx, cy = _centre(cons, x0, y0, oline, row)
    n_rots = len(rots)
    out: list[tuple[int, int, tuple[int, int, int]]] = []
    if occ.tole.marker[row]:
        return out  # a marker clashes with nothing (``conflicts`` is empty)
    margin, lax = occ.row_filter(row)
    others = ~lax
    others[row] = False
    movable = np.array([cons.movable(r) for r in range(len(lax))], dtype=np.bool_)
    rel = [shapes.rel(row, rot, side) for rot in rots]
    pad_rel = [shapes.pad_rel(row, rot, side) for rot in rots]
    order = 0
    for spacing in _steps(cons, coarse):
        reach = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
        k_max = _lattice_reach(PUSH_ENUM_LIMIT, n_rots, reach)
        # the boxes any candidate of this spacing can touch
        boxes = [b for per in rel for b in per if b is not None]
        span = k_max * spacing
        near = others.copy()
        if boxes:
            lo_x, hi_x = cx - span + min(b[0] for b in boxes), cx + span + max(b[2] for b in boxes)
            lo_y, hi_y = cy - span + min(b[1] for b in boxes), cy + span + max(b[3] for b in boxes)
            for s in (0, 1):
                arr = occ.boxes[s]
                near_s = (arr[0] < hi_x) & (arr[2] > lo_x) & (arr[1] < hi_y) & (arr[3] > lo_y)
                near &= near_s | (arr[0] > arr[2])  # (a side without a box never conflicts)
        idx = np.flatnonzero(near)  # pyright: ignore[reportUnknownMemberType]
        side_boxes = [occ.boxes[s][:, idx] for s in (0, 1)]
        m_near, mov_near = margin[idx], movable[idx]
        enumerated = 0
        for k in range(reach + 1):
            if enumerated > PUSH_ENUM_LIMIT:
                break
            assert k <= k_max  # (see _lattice_reach)
            ii, jj = _ring_offsets(k)
            enumerated += len(ii) * n_rots
            xs, ys = cx + ii * spacing, cy + jj * spacing
            ok = np.zeros((len(ii), n_rots), dtype=np.bool_)
            strict = np.zeros((len(ii), n_rots), dtype=np.bool_)
            est = np.zeros((len(ii), n_rots), dtype=np.int64)
            for r, rot in enumerate(rots):
                court = [b for b in rel[r] if b is not None]
                inside_c = np.ones(len(ii), dtype=np.bool_)
                for a in court:
                    inside_c &= (xs + a[0] >= oline[0]) & (ys + a[1] >= oline[1])
                    inside_c &= (xs + a[2] <= oline[2]) & (ys + a[3] <= oline[3])
                pads = pad_rel[r]
                if pads is None:
                    inside_p = inside_c
                else:
                    inside_p = (xs + pads[0] >= oline[0]) & (ys + pads[1] >= oline[1])
                    inside_p &= (xs + pads[2] <= oline[2]) & (ys + pads[3] <= oline[3])
                hit_any = np.zeros(len(ii), dtype=np.bool_)
                frozen = np.zeros(len(ii), dtype=np.bool_)
                total = np.zeros(len(ii), dtype=np.int64)
                for s in (0, 1):
                    a = rel[r][s]
                    arr = side_boxes[s]
                    if a is None or not arr.shape[1]:
                        continue
                    if len(idx) * (a[2] - a[0]) * (a[3] - a[1]) >= 1 << 61:
                        return _push_candidates_slow(obj, cons, shapes, occ, row, rots, oline, coarse, sites)
                    ox = np.minimum((xs + a[2])[:, None], arr[2][None, :]) - np.maximum(
                        (xs + a[0])[:, None], arr[0][None, :]
                    )
                    oy = np.minimum((ys + a[3])[:, None], arr[3][None, :]) - np.maximum(
                        (ys + a[1])[:, None], arr[1][None, :]
                    )
                    hit = (ox > 0) & (oy > 0) & (np.minimum(ox, oy) >= m_near[None, :])
                    hit_any |= hit.any(axis=1)
                    frozen |= (hit & ~mov_near[None, :]).any(axis=1)
                    total += (ox * oy * hit).sum(axis=1)  # (products off the hits are dropped)
                start = (xs == x0) & (ys == y0) if rot == rot0 else np.zeros(len(ii), dtype=np.bool_)
                ok[:, r] = inside_p & hit_any & ~frozen & ~start
                strict[:, r] = inside_c
                est[:, r] = total
            for flat in np.flatnonzero(ok).tolist():  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                p, r = divmod(int(flat), n_rots)  # pyright: ignore[reportUnknownArgumentType]
                x, y, rot = int(xs[p]), int(ys[p]), rots[r]
                if not cons.tether_ok(row, x, y, rot):
                    continue
                placed = shapes.placed(row, x, y, rot, side)
                if occ.in_keepout(0, placed[0]) or occ.in_keepout(1, placed[1]):
                    continue
                order += 1
                e = int(est[p, r]) + (0 if strict[p, r] else OVERHANG_PENALTY)
                out.append((e, order, (x, y, rot)))
        if len(out) >= sites:
            break
    return out


def _push_candidates_slow(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    occ: Occupancy,
    row: int,
    rots: Sequence[int],
    oline: Box,
    coarse: int,
    sites: int,
) -> list[tuple[int, int, tuple[int, int, int]]]:
    """``_push_candidates`` one pose at a time (the reference; also taken when an overlap sum could leave
    64 bits)."""
    x0, y0, rot0, side = obj.pose(row)
    cx, cy = _centre(cons, x0, y0, oline, row)
    out: list[tuple[int, int, tuple[int, int, int]]] = []
    order = 0
    for spacing in _steps(cons, coarse):
        reach = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
        enumerated = 0
        for k in range(reach + 1):
            if enumerated > PUSH_ENUM_LIMIT:
                break
            for i, j in ring_points(k):
                x, y = cx + i * spacing, cy + j * spacing
                for rot in rots:
                    enumerated += 1
                    if (
                        (x, y, rot) == (x0, y0, rot0)
                        or not cons.tether_ok(row, x, y, rot)
                        or not _on_board(shapes, row, x, y, rot, side, oline, False)
                    ):
                        continue
                    placed = shapes.placed(row, x, y, rot, side)
                    if occ.in_keepout(0, placed[0]) or occ.in_keepout(1, placed[1]):
                        continue
                    hit = occ.conflicts(row, placed)
                    if not hit or any(not cons.movable(o) for o in hit):
                        continue  # free sites were searched already; frozen parts do not make room
                    order += 1
                    est = sum(hit.values())
                    if not _on_board(shapes, row, x, y, rot, side, oline, True):
                        est += OVERHANG_PENALTY
                    out.append((est, order, (x, y, rot)))
        if len(out) >= sites:
            break
    return out


def push_row(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    occ: Occupancy,
    rec: Recorder,
    row: int,
    *,
    sites: int = 6,
    kind: str = "legalise",
) -> list[int] | None:
    """Make room for a row that has no free site: put it where it clashes least, and move the movable parts
    it lands on to free sites. One compound move, priced exactly; taken only when the HARD key gets better.
    Returns the rows moved (empty: nothing found), None when the budget is over."""
    _, _, rot0, side = obj.pose(row)
    oline = outline_box(obj.base.outline)
    sides = [b for b in shapes.rel(row, rot0, side) if b is not None]
    min_side = min((min(b[2] - b[0], b[3] - b[1]) for b in sides), default=cons.grid * 4)
    coarse = max(cons.grid, -(-(min_side // 4) // cons.grid) * cons.grid)
    rots = [rot0, *[r for r in cons.rot_sets[row] if r != rot0]]
    cands = _push_candidates(obj, cons, shapes, occ, row, rots, oline, coarse, sites)
    cands.sort(key=lambda c: (c[0], c[1]))
    for _est, _o, (x, y, rot) in cands[:sites]:
        placed = shapes.placed(row, x, y, rot, side)
        hit = occ.conflicts(row, placed)
        pending: dict[int, tuple[Box | None, Box | None]] = {row: placed}
        poses: dict[int, tuple[int, int, int]] = {row: (x, y, rot)}
        ok = True
        for other in sorted(hit):
            site = _free_site(obj, cons, shapes, occ, other, pending, oline)
            if site is None:
                ok = False
                break
            poses[other] = site
            pending[other] = shapes.placed(other, *site, obj.pose(other)[3])
        if not ok:
            continue
        rows = tuple(poses)
        move = Move(
            rows,
            tuple(poses[r][0] for r in rows),
            tuple(poses[r][1] for r in rows),
            tuple(poses[r][2] for r in rows),
            tuple(obj.pose(r)[3] for r in rows),
        )
        if not rec.spend():
            return None
        ev = obj.evaluate(move, exact=False)
        if ev.rejected or (ev.dc, ev.dm) >= (0, 0):
            continue
        rec.commit(obj, kind, move, ev)
        for r in rows:
            occ.update(r, obj.pose(r))
        return list(rows)
    return []


BIG_SHARE = 0.06
"""A part whose courtyard box covers this share of the outline box is big enough to need a site of its own."""
MAX_RESERVED = 4


def reserve_sites(
    obj: Objective, cons: Constraints, shapes: Shapes, rec: Recorder, area: Mapping[int, int]
) -> list[int]:
    """Give the biggest movable parts their sites before the rest is legalised.

    A part that covers a large share of the board only fits where nothing else has been put, and the small
    parts fill the board first when everything is legalised in one go. Largest first (ties by row), each
    big part takes the nearest pose that is on the board and clear of the frozen parts and of the big parts
    placed before it, ignoring every other movable part (those make room afterwards). A part whose pose
    already qualifies stays. Returns the reserved rows; the search is bounded by counts only."""
    oline = outline_box(obj.base.outline)
    share = (oline[2] - oline[0]) * (oline[3] - oline[1]) * BIG_SHARE
    bigs = sorted(
        (r for r in range(obj.n) if cons.movable(r) and area.get(r, 0) >= share), key=lambda r: (-area[r], r)
    )
    bigs = bigs[:MAX_RESERVED]
    if not bigs:
        return []
    occ = Occupancy(shapes, obj)
    for r in range(obj.n):
        if cons.movable(r):
            occ.boxes[:, 0:2, r] = _FAR
            occ.boxes[:, 2:4, r] = -_FAR
    reserved: list[int] = []
    for r in bigs:
        x, y, rot, side = obj.pose(r)
        placed = shapes.placed(r, x, y, rot, side)
        if not (
            _on_board(shapes, r, x, y, rot, side, oline, True)
            and occ.free(r, placed)
            and not occ.in_keepout(0, placed[0])
            and not occ.in_keepout(1, placed[1])
        ):
            site = _free_site(obj, cons, shapes, occ, r, {}, oline, limit=RESERVE_ENUM_LIMIT)
            if site is not None:
                mv = Move((r,), (site[0],), (site[1],), (site[2],), (side,))
                rec.commit(obj, "reserve", mv, obj.evaluate(mv, exact=False))
        occ.update(r, obj.pose(r))
        reserved.append(r)
    return reserved


def _outside_fence(obj: Objective, cons: Constraints, row: int) -> bool:
    f = cons.fence.get(row)
    if f is None:
        return False
    x, y, rot, _side = obj.pose(row)
    return not f.ok(x, y, rot)


def fence_strays(obj: Objective, cons: Constraints) -> list[int]:
    """Movable rows whose courtyard is outside their fence (a part that starts outside its region: no
    HARD rule sees it, so the legaliser takes it as due and moves it to a free site inside)."""
    return [r for r in sorted(cons.fence) if cons.movable(r) and _outside_fence(obj, cons, r)]


def legalise(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    rec: Recorder,
    rows: Sequence[int] | None = None,
    *,
    passes: int | None = None,
    kind: str = "legalise",
    by_area: Mapping[int, int] | None = None,
    hold: Collection[int] = (),
) -> LegaliseResult:
    """Legalise ``rows`` (default: every unfrozen, non-macro row involved in a HARD violation or with its
    courtyard outside its fence: such a row is moved to a free site inside, see ``fence_strays``).

    ``hold``: reserved rows (see ``reserve_sites``). A held row is not moved to resolve an overlap with
    movable parts that are not held: they make room. It still moves for a violation that no other part can
    resolve (the outline, a frozen part)."""
    cfg = obj.config
    held = frozenset(hold)
    n_pass = cfg.legalise_passes if passes is None else passes
    occ = Occupancy(shapes, obj)
    moved: list[int] = []
    unplaceable: dict[int, str] = {}
    reasons: dict[int, str] = {}

    # The HARD findings are kept in step move by move (only the moved rows are evaluated again); they always
    # equal the full evaluation, which is compared once at the end.
    found = HardFindings(obj)

    def alone(r: int, members: Sequence[int | None]) -> bool:
        """No other member of the finding can make room (frozen, held or off the board)."""
        return not any(o is not None and o != r and cons.movable(o) and o not in held for o in members)

    def involvement() -> tuple[dict[int, int], set[int]]:
        """Row -> largest magnitude of its findings, and the rows that are alone in one of them."""
        mag: dict[int, int] = {}
        solo: set[int] = set()
        index = obj.static.index
        for _rule, ids, magnitude in found.findings():
            members = [index.get(key) for key in ids]
            for r in members:
                if r is not None:
                    mag[r] = max(mag.get(r, 0), magnitude or 0)
                    if alone(r, members):
                        solo.add(r)
        return mag, solo

    def still_due(r: int) -> bool:
        """``r`` still takes part in a finding, and is not a held row that others can make room for, or it
        is still outside its fence."""
        hits = found.involving(r)
        if hits and (r not in held or any(alone(r, members) for _f, members in hits)):
            return True
        return _outside_fence(obj, cons, r)

    for _ in range(n_pass):
        mag, solo = involvement()
        targets = [
            r for r in mag if cons.movable(r) and (rows is None or r in rows) and (r not in held or r in solo)
        ]
        due = set(targets)
        targets += [r for r in fence_strays(obj, cons) if r not in due and (rows is None or r in rows)]
        if by_area is None:
            targets.sort(key=lambda r: (-mag.get(r, 0), r))
        else:
            targets.sort(key=lambda r: (-by_area.get(r, 0), r))
        if not targets:
            break
        progress = False
        for r in targets:
            if rec.halted():
                return LegaliseResult(moved, sorted(unplaceable.items()))
            # earlier moves of this pass may have cleared the row (the exact answer, not a box test)
            if not still_due(r):
                continue
            res = legalise_row(
                obj,
                cons,
                shapes,
                occ,
                rec,
                r,
                max_candidates=cfg.legalise_max_candidates,
                kind=kind,
                stray=not found.involving(r),
                why=reasons,
            )
            if res is None:
                return LegaliseResult(moved, sorted(unplaceable.items()))
            shifted = [r] if res else []
            if not res:
                pushed = push_row(obj, cons, shapes, occ, rec, r, kind=kind)
                if pushed is None:
                    return LegaliseResult(moved, sorted(unplaceable.items()))
                shifted = pushed
            if shifted:
                progress = True
                unplaceable.pop(r, None)
                moved.extend(m for m in shifted if m not in moved)
            else:
                unplaceable[r] = reasons.get(r, "no free grid point accepted within the candidate limit")
        if not progress:
            break
    if cfg.drift_check != "off":
        found.check(obj.hard_violations())
    # the kept findings equal the full evaluation (checked above when the run checks drift)
    left = {
        r
        for _rule, ids, _m in found.findings()
        for key in ids
        if (r := obj.static.index.get(key)) is not None
    }
    left.update(fence_strays(obj, cons))
    return LegaliseResult(moved, [(r, why) for r, why in sorted(unplaceable.items()) if r in left])
