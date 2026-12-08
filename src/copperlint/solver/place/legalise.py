"""Spiral legaliser: move rows out of HARD violations to the nearest free grid point.

Candidates for a row are the grid points on square rings around its pose (ring spacing a quarter of the
smaller courtyard side, snapped up to the grid), each with every rotation of the row's set, current rotation
first. A cheap box test against the other courtyard boxes and the outline box filters candidates; the truth
is the HARD rules' change, which must be negative. Among the accepted candidates of the first ring that has
one the lowest ``(hard change, search value)`` wins, ties by enumeration order.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import overlap_area
from copperlint.core.model import Polygon
from copperlint.rules.base import Move
from copperlint.rules.builtin.hard_keepout import area_sides
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective

_FAR = 1 << 40


class Occupancy:
    """Courtyard boxes per board side for the box filter, kept in step with the objective's poses."""

    def __init__(self, shapes: Shapes, obj: Objective) -> None:
        self.shapes = shapes
        n = obj.n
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

    def free(self, row: int, placed: tuple[Box | None, Box | None]) -> bool:
        """No other row's box on the same side overlaps (positive area)."""
        for s in (0, 1):
            b = placed[s]
            if b is None:
                continue
            arr = self.boxes[s]
            hit = (arr[0] < b[2]) & (arr[2] > b[0]) & (arr[1] < b[3]) & (arr[3] > b[1])
            hit[row] = False
            if bool(hit.any()):
                return False
        return True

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
        return not self.free(row, (out[0], out[1]))


def ring_points(k: int) -> Iterator[tuple[int, int]]:
    """Integer points on the square ring of radius ``k`` from the north-west corner, clockwise (y down)."""
    if k == 0:
        yield (0, 0)
        return
    for i in range(-k, k):
        yield (i, -k)
    for j in range(-k, k):
        yield (k, j)
    for i in range(k, -k, -1):
        yield (i, k)
    for j in range(k, -k, -1):
        yield (-k, j)


@dataclass(slots=True)
class LegaliseResult:
    moved: list[int]
    unplaceable: list[tuple[int, str]]


def _inside(b: Box | None, o: Box) -> bool:
    return b is None or (b[0] >= o[0] and b[1] >= o[1] and b[2] <= o[2] and b[3] <= o[3])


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
    spacing = max(cons.grid, -(-(min_side // 4) // cons.grid) * cons.grid)
    cx, cy = cons.snap_x(x0), cons.snap_y(y0)
    rots = [rot0, *[r for r in cons.rot_sets[row] if r != rot0]]
    reach = max(oline[2] - oline[0], oline[3] - oline[1]) // spacing + 2
    evaluated = 0
    enumerated = 0
    limit_enum = max_candidates * 40
    for k in range(reach + 1):
        best: tuple[tuple[int, int, float], int, Move] | None = None
        order = 0
        for i, j in ring_points(k):
            x, y = cx + i * spacing, cy + j * spacing
            for rot in rots:
                enumerated += 1
                if enumerated > limit_enum:
                    return False
                if (x, y, rot) == (x0, y0, rot0):
                    continue
                placed = shapes.placed(row, x, y, rot, side)
                if not (_inside(placed[0], oline) and _inside(placed[1], oline)):
                    continue
                if not occ.free(row, placed):
                    continue
                if occ.in_keepout(0, placed[0]) or occ.in_keepout(1, placed[1]):
                    continue
                if evaluated >= max_candidates:
                    return False
                if not rec.spend():
                    return None
                evaluated += 1
                move = Move((row,), (x,), (y,), (rot,), (side,))
                if obj.hard_delta(move) >= (0, 0):
                    continue
                ev = obj.evaluate(move, exact=False)
                cost = (ev.dc, ev.dm, ev.dsoft + obj.config.shaping_scale * ev.dshape)
                order += 1
                if best is None or cost < best[0]:
                    best = (cost, order, move)
        if best is not None:
            move = best[2]
            ev = obj.evaluate(move, exact=False)
            rec.commit(obj, kind, move, ev)
            occ.update(row, obj.pose(row))
            return True
    return False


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
) -> LegaliseResult:
    """Legalise ``rows`` (default: every unfrozen, non-macro row involved in a HARD violation)."""
    cfg = obj.config
    n_pass = cfg.legalise_passes if passes is None else passes
    occ = Occupancy(shapes, obj)
    moved: list[int] = []
    unplaceable: dict[int, str] = {}
    for _ in range(n_pass):
        viol = obj.hard_violations()
        if not viol:
            break
        mag: dict[int, int] = {}
        why: dict[int, set[str]] = {}
        for v in viol:
            for key in v.ids:
                r = obj.static.index.get(key)
                if r is not None:
                    mag[r] = max(mag.get(r, 0), v.magnitude or 0)
                    why.setdefault(r, set()).add(v.rule)
        targets = [r for r in mag if cons.movable(r) and (rows is None or r in rows)]
        if by_area is None:
            targets.sort(key=lambda r: (-mag[r], r))
        else:
            targets.sort(key=lambda r: (-by_area.get(r, 0), r))
        if not targets:
            break
        progress = False
        for r in targets:
            if why[r] == {"HARD-OVERLAP"} and not occ.overlaps_any(r):
                continue  # a neighbour moved away and cleared it
            res = legalise_row(
                obj, cons, shapes, occ, rec, r, max_candidates=cfg.legalise_max_candidates, kind=kind
            )
            if res is None:
                return LegaliseResult(moved, sorted(unplaceable.items()))
            if res:
                progress = True
                unplaceable.pop(r, None)
                if r not in moved:
                    moved.append(r)
            else:
                unplaceable[r] = "no free grid point accepted within the candidate limit"
        if not progress:
            break
    left = {r for v in obj.hard_violations() for key in v.ids if (r := obj.static.index.get(key)) is not None}
    return LegaliseResult(moved, [(r, why) for r, why in sorted(unplaceable.items()) if r in left])
