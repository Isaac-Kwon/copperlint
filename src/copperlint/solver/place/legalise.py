"""Spiral legaliser: move rows out of HARD violations to the nearest free grid point.

Candidates for a row are the grid points on square rings around its pose (ring spacing a quarter of the
smaller courtyard side, snapped up to the grid), each with every rotation of the row's set, current rotation
first. A cheap box test against the other courtyard boxes and the outline box filters candidates; the truth
is the HARD rules' change, which must be negative. Among the accepted candidates of the first ring that has
one the lowest ``(hard change, search value)`` wins, ties by enumeration order.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from copperlint import _native as native
from copperlint.core.geometry import area2, overlap_area
from copperlint.core.model import Polygon
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import Move
from copperlint.rules.builtin._canopy import free_span, is_through_hole
from copperlint.rules.builtin._parts import has_nets, is_marker
from copperlint.rules.builtin.hard_keepout import area_sides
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
RESERVE_ENUM_LIMIT = 120_000
OVERHANG_PENALTY = 1 << 60
"""Added to a push site whose courtyard leaves the board, so such sites come last."""
"""Candidate poses a push looks at before it takes the best few (a count, so runs stay reproducible)."""


@dataclass(frozen=True, slots=True)
class Tolerance:
    """What the overlap rule lets through, so that the box filter does not drop sites it would accept.

    ``marker``: never reported. ``canopy``: a through-hole body that stands over free area; a part with at
    most ``ratio`` of its courtyard area may sit under it (the exact check still looks at its pads).
    ``tht``: through-hole rows (two of them may overlap up to the library margin)."""

    marker: NDArray[np.bool_]
    canopy: NDArray[np.bool_]
    tht: NDArray[np.bool_]
    area: NDArray[np.int64]
    ratio: float
    tol: int
    tol_tht: int

    def lax(self, row: int) -> NDArray[np.bool_]:
        """Rows the filter must not let block ``row`` (and that ``row`` must not be blocked by)."""
        m = self.marker | bool(self.marker[row])
        if self.canopy[row]:
            m = m | (self.area <= self.ratio * self.area[row])
        m = m | (self.canopy & (self.area[row] <= self.ratio * self.area))
        return m

    def margin(self, row: int) -> NDArray[np.int64]:
        """Per other row, the box penetration (nm) below which an overlap with ``row`` is noise."""
        if self.tht[row]:
            return np.where(self.tht, self.tol_tht, self.tol).astype(np.int64)  # pyright: ignore[reportUnknownMemberType]
        return np.full(len(self.tht), self.tol, dtype=np.int64)


def tolerance(obj: Objective) -> Tolerance:
    roles = {str(c["id"]): str(c.get("role", "")) for c in obj.facts.get("components", ())}
    has = has_nets(obj.static)
    fps = obj.static.footprints
    span = mm_to_nm(obj.param("HARD-OVERLAP", "stack_free_span_mm", 6.0))
    tht = [is_through_hole(fp) for fp in fps]
    tol = mm_to_nm(obj.param("HARD-OVERLAP", "min_penetration_mm", 0.05))
    return Tolerance(
        np.array([is_marker(fp, roles.get(fp.key), has) for fp in fps], dtype=np.bool_),
        np.array(
            [t and span > 0 and free_span(fp) >= span for fp, t in zip(fps, tht, strict=True)], dtype=np.bool_
        ),
        np.array(tht, dtype=np.bool_),
        np.array(
            [sum(abs(area2(c)) for c in (*fp.courtyard_mount, *fp.courtyard_opposite)) // 2 for fp in fps],
            dtype=np.int64,
        ),
        obj.param("HARD-OVERLAP", "stack_size_ratio", 0.5),
        tol,
        max(tol, mm_to_nm(obj.param("HARD-OVERLAP", "min_penetration_tht_mm", 1.0))),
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
        for s in (0, 1):
            b = placed[s]
            if b is None:
                continue
            arr = self.boxes[s]
            ox = np.minimum(b[2], arr[2]) - np.maximum(b[0], arr[0])
            oy = np.minimum(b[3], arr[3]) - np.maximum(b[1], arr[1])
            hit = (ox > 0) & (oy > 0) & (np.minimum(ox, oy) >= self.tole.margin(row)) & ~self.tole.lax(row)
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


def _centre(cons: Constraints, x: int, y: int, oline: Box) -> tuple[int, int]:
    """Where a site search starts: the row's pose snapped to the grid; a pose outside the outline box
    (a part parked beside the board) starts at the nearest point of the box instead, because the rings
    reach only a board's width from the centre and the enumeration limit ends them sooner still."""
    cx = cons.snap_x(min(max(x, oline[0]), oline[2]))
    cy = cons.snap_y(min(max(y, oline[1]), oline[3]))
    return cx, cy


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
) -> bool | None:
    """Try to move ``row`` out of its violations. True: moved. False: no free spot. None: budget over."""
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
            if not cons.tether_ok(row, x, y):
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
    for strict, spacing in [(t, sp) for t in (True, False) for sp in steps]:
        reach = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
        site = search_site(
            obj,
            row,
            centre=_centre(cons, x0, y0, oline),
            rots=rots,
            spacing=spacing,
            rings=reach,
            prefilter=prefilter(strict),
            ring_mask=_native_ring_mask(occ, shapes, row, side, rots, oline, strict),
            max_checks=max_candidates,
            max_enum=max_candidates * 40,
            spend=rec.spend,
            stop=rec.halted,
            shaping_scale=obj.config.shaping_scale,
        )
        if site.status in ("found", "spent"):
            break
    assert site is not None
    if site.status == "spent":
        return None
    if site.pose is None:
        return False
    x, y, rot = site.pose
    move = Move((row,), (x,), (y,), (rot,), (side,))
    rec.commit(obj, kind, move, obj.evaluate(move, exact=False))
    occ.update(row, obj.pose(row))
    return True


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
    cx, cy = _centre(cons, x0, y0, oline)
    lax = occ.tole.lax(row)
    margin = occ.tole.margin(row)
    for strict, spacing in [(t, sp) for t in (True, False) for sp in _steps(cons, coarse)]:
        reach = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
        enumerated = 0
        for k in range(reach + 1):
            if enumerated > limit:
                break
            for i, j in ring_points(k):
                x, y = cx + i * spacing, cy + j * spacing
                for rot in rots:
                    enumerated += 1
                    if (
                        (x, y, rot) == (x0, y0, rot0)
                        or not cons.tether_ok(row, x, y)
                        or not _on_board(shapes, row, x, y, rot, side, oline, strict)
                    ):
                        continue
                    placed = shapes.placed(row, x, y, rot, side)
                    if any(k not in pending for k in occ.conflicts(row, placed)):
                        continue  # (the old boxes of the rows in pending are about to be vacated)
                    if occ.in_keepout(0, placed[0]) or occ.in_keepout(1, placed[1]):
                        continue
                    clash = False
                    for other, ob in pending.items():
                        if lax[other]:
                            continue
                        for s in (0, 1):
                            a, b = placed[s], ob[s]
                            if a is not None and b is not None and boxes_overlap(a, b):
                                ox = min(a[2], b[2]) - max(a[0], b[0])
                                oy = min(a[3], b[3]) - max(a[1], b[1])
                                if min(ox, oy) >= int(margin[other]):
                                    clash = True
                    if not clash:
                        return (x, y, rot)
    return None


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
    x0, y0, rot0, side = obj.pose(row)
    oline = outline_box(obj.base.outline)
    sides = [b for b in shapes.rel(row, rot0, side) if b is not None]
    min_side = min((min(b[2] - b[0], b[3] - b[1]) for b in sides), default=cons.grid * 4)
    coarse = max(cons.grid, -(-(min_side // 4) // cons.grid) * cons.grid)
    rots = [rot0, *[r for r in cons.rot_sets[row] if r != rot0]]
    cx, cy = _centre(cons, x0, y0, oline)
    cands: list[tuple[int, int, tuple[int, int, int], dict[int, int]]] = []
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
                        or not cons.tether_ok(row, x, y)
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
                    cands.append((est, order, (x, y, rot), hit))
        if len(cands) >= sites:
            break
    cands.sort(key=lambda c: (c[0], c[1]))
    for _est, _o, (x, y, rot), hit in cands[:sites]:
        placed = shapes.placed(row, x, y, rot, side)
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
    """Legalise ``rows`` (default: every unfrozen, non-macro row involved in a HARD violation).

    ``hold``: reserved rows (see ``reserve_sites``). A held row is not moved to resolve an overlap with
    movable parts that are not held: they make room. It still moves for a violation that no other part can
    resolve (the outline, a frozen part)."""
    cfg = obj.config
    held = frozenset(hold)
    n_pass = cfg.legalise_passes if passes is None else passes
    occ = Occupancy(shapes, obj)
    moved: list[int] = []
    unplaceable: dict[int, str] = {}

    solo: set[int] = set()

    def involvement() -> tuple[dict[int, int], dict[int, set[str]]]:
        mag: dict[int, int] = {}
        why: dict[int, set[str]] = {}
        solo.clear()
        for v in obj.hard_violations():
            members = [obj.static.index.get(key) for key in v.ids]
            for r in members:
                if r is not None:
                    mag[r] = max(mag.get(r, 0), v.magnitude or 0)
                    why.setdefault(r, set()).add(v.rule)
                    if not any(
                        o is not None and o != r and cons.movable(o) and o not in held for o in members
                    ):
                        solo.add(r)
        return mag, why

    for _ in range(n_pass):
        mag, why = involvement()
        targets = [
            r for r in mag if cons.movable(r) and (rows is None or r in rows) and (r not in held or r in solo)
        ]
        if by_area is None:
            targets.sort(key=lambda r: (-mag[r], r))
        else:
            targets.sort(key=lambda r: (-by_area.get(r, 0), r))
        if not targets:
            break
        progress = False
        now = why
        dirty = False
        for r in targets:
            if rec.halted():
                return LegaliseResult(moved, sorted(unplaceable.items()))
            if dirty:
                # earlier moves of this pass may have cleared the row; the exact answer, not a box test
                _, now = involvement()
                dirty = False
            if r not in now or (r in held and r not in solo):
                continue
            res = legalise_row(
                obj, cons, shapes, occ, rec, r, max_candidates=cfg.legalise_max_candidates, kind=kind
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
                progress = dirty = True
                unplaceable.pop(r, None)
                moved.extend(m for m in shifted if m not in moved)
            else:
                unplaceable[r] = "no free grid point accepted within the candidate limit"
        if not progress:
            break
    left = {r for v in obj.hard_violations() for key in v.ids if (r := obj.static.index.get(key)) is not None}
    return LegaliseResult(moved, [(r, why) for r, why in sorted(unplaceable.items()) if r in left])
