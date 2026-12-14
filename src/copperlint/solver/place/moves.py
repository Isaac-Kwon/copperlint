"""Move generators. Every generator returns ``rules.base.Move`` values with poses snapped to the grid and
rotations from the row's set, never touching a frozen row, or ``None`` when the move is not legal."""

from __future__ import annotations

from collections.abc import Sequence

from copperlint.core.geometry import pad_center_on_board, rotate
from copperlint.core.model import BoardStatic
from copperlint.core.units import COORD_LIMIT_NM, FULL_TURN_MDEG
from copperlint.rules.base import Move
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.evaluator import Pose
from copperlint.solver.place.geom import Box, Shapes
from copperlint.solver.place.groups import Group
from copperlint.solver.place.objective import Objective

LIMIT = COORD_LIMIT_NM // 2
"""Poses stay inside half the coordinate range, so every kernel intermediate stays in int64."""

DIRECTIONS: tuple[tuple[int, int], ...] = (
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
    (-1, -1),
    (0, -1),
    (1, -1),
)
"""E, SE, S, SW, W, NW, N, NE (y down)."""


def _ok(v: int) -> bool:
    return -LIMIT < v < LIMIT


class Mover:
    """Builds legal moves against the objective's current poses."""

    def __init__(
        self, obj: Objective, cons: Constraints, shapes: Shapes, groups: Sequence[Group] = ()
    ) -> None:
        self.obj = obj
        self.cons = cons
        self.shapes = shapes
        self.static: BoardStatic = obj.static
        self.groups = tuple(groups)
        self.partners = self._partners()

    def _partners(self) -> dict[int, tuple[int, ...]]:
        by_lib: dict[tuple[str, int], list[int]] = {}
        for i, fp in enumerate(self.static.footprints):
            if self.cons.movable(i):
                by_lib.setdefault((fp.lib_id, self.obj.side[i]), []).append(i)
        out: dict[int, tuple[int, ...]] = {}
        for rows in by_lib.values():
            for i in rows:
                out[i] = tuple(j for j in rows if j > i)
        return out

    # ------------------------------------------------------------------ single rows

    def pose_move(self, row: int, x: int, y: int, rot: int | None = None) -> Move | None:
        """Move ``row`` to ``(x, y)`` (snapped to the grid) with rotation ``rot`` (from its set)."""
        if not self.cons.movable(row):
            return None
        cx, cy, crot, side = self.obj.pose(row)
        nx, ny = self.cons.project(row, self.cons.snap_x(x), self.cons.snap_y(y))
        nrot = crot if rot is None else rot
        if not (_ok(nx) and _ok(ny)):
            return None
        if rot is not None and rot != crot and rot not in self.cons.rot_sets[row]:
            return None
        if (nx, ny, nrot) == (cx, cy, crot):
            return None
        if not self.cons.tether_ok(row, nx, ny, nrot):
            return None
        return Move((row,), (nx,), (ny,), (nrot,), (side,))

    def translate(self, row: int, dx: int, dy: int) -> Move | None:
        x, y, _, _ = self.obj.pose(row)
        return self.pose_move(row, x + dx, y + dy)

    def rotate(self, row: int, rot: int) -> Move | None:
        x, y, _, _ = self.obj.pose(row)
        return self.pose_move(row, x, y, rot)

    def rotate_centred(self, row: int, rot: int) -> Move | None:
        """Rotate and keep the courtyard box centre where it was (for parts whose origin is off-centre)."""
        x, y, crot, side = self.obj.pose(row)
        box = self.shapes.both(row, x, y, crot, side)
        if box is None or not self.cons.movable(row):
            return self.rotate(row, rot)
        cx2, cy2 = box[0] + box[2], box[1] + box[3]
        nb = self.shapes.both(row, x, y, rot, side)
        if nb is None:
            return None
        nx = x + (cx2 - nb[0] - nb[2]) // 2
        ny = y + (cy2 - nb[1] - nb[3]) // 2
        return self.pose_move(row, nx, ny, rot)

    def swap(self, a: int, b: int, *, turn: bool = False) -> Move | None:
        """Exchange the poses of two rows with the same footprint and side (``turn`` adds 180 degrees to
        both; only for parts with two pads)."""
        if a == b or not (self.cons.movable(a) and self.cons.movable(b)):
            return None
        fa, fb = self.static.footprints[a], self.static.footprints[b]
        pa, pb = self.obj.pose(a), self.obj.pose(b)
        if fa.lib_id != fb.lib_id or pa[3] != pb[3]:
            return None
        if turn and len(fa.pads) != 2:
            return None
        add = 180_000 if turn else 0
        ra, rb = (pb[2] + add) % FULL_TURN_MDEG, (pa[2] + add) % FULL_TURN_MDEG
        if ra not in self.cons.rot_sets[a] and ra != pa[2]:
            return None
        if rb not in self.cons.rot_sets[b] and rb != pb[2]:
            return None
        ax, ay = self.cons.project(a, self.cons.snap_x(pb[0]), self.cons.snap_y(pb[1]))
        bx, by = self.cons.project(b, self.cons.snap_x(pa[0]), self.cons.snap_y(pa[1]))
        if (ax, ay, ra) == pa[:3] and (bx, by, rb) == pb[:3]:
            return None
        if not (self.cons.tether_ok(a, ax, ay, ra) and self.cons.tether_ok(b, bx, by, rb)):
            return None
        rows = (a, b) if a < b else (b, a)
        vals = {a: (ax, ay, ra, pa[3]), b: (bx, by, rb, pb[3])}
        return Move(
            rows,
            tuple(vals[r][0] for r in rows),
            tuple(vals[r][1] for r in rows),
            tuple(vals[r][2] for r in rows),
            tuple(vals[r][3] for r in rows),
        )

    # ------------------------------------------------------------------ groups

    def group_move(self, g: Group, dx: int, dy: int, drot: int = 0) -> Move | None:
        """Rigid move of the unfrozen members (a member that slides along an edge stays
        where it is): the lead goes to the snapped target, every member shifts by
        the same vector (and turns by ``drot`` about the lead's origin)."""
        cons = self.cons
        members = tuple(r for r in g.members if not cons.frozen(r) and r not in cons.slide)
        if len(members) < 2 or g.lead not in members:
            return None
        lx, ly, _, _ = self.obj.pose(g.lead)
        tx, ty = cons.snap_x(lx + dx), cons.snap_y(ly + dy)
        vx, vy = tx - lx, ty - ly
        xs: list[int] = []
        ys: list[int] = []
        rots: list[int] = []
        sides: list[int] = []
        for r in members:
            px, py, prot, side = self.obj.pose(r)
            ox, oy = px - lx, py - ly
            nrot = prot
            if drot:
                ox, oy = rotate((ox, oy), drot)
                nrot = (prot + drot) % FULL_TURN_MDEG
                if nrot not in cons.rot_sets[r]:
                    return None
            nx, ny = lx + ox + vx, ly + oy + vy
            if not (_ok(nx) and _ok(ny)) or not cons.tether_ok(r, nx, ny, nrot):
                return None
            xs.append(nx)
            ys.append(ny)
            rots.append(nrot)
            sides.append(side)
        same = all(
            (a, b, c) == self.obj.pose(r)[:3] for r, a, b, c in zip(members, xs, ys, rots, strict=True)
        )
        if same:
            return None
        return Move(members, tuple(xs), tuple(ys), tuple(rots), tuple(sides))

    # ------------------------------------------------------------------ directed (place_adjacent)

    def adjacent_candidates(
        self, row: int, target_row: int, target_pin: str | None, direction: str | None = None
    ) -> list[Move]:
        """Placements of ``row`` touching the target's courtyard on the side the pin points to (or
        ``direction`` in N / E / S / W), centred on the pin along the edge, then slid in grid steps; each
        rotation of the row's set. Order: rotation (current first), slide offset 0, +g, -g, +2g, ..."""
        cons, obj = self.cons, self.obj
        if not cons.movable(row) or row == target_row:
            return []
        tx, ty, trot, tside = obj.pose(target_row)
        tbox = self.shapes.mount_box(target_row, tx, ty, trot, tside)
        if tbox is None:
            return []
        fp = self.static.footprints[target_row]
        pin = None
        if target_pin is not None:
            pin = next((p for p in fp.pads if p.number == target_pin), None)
        if pin is not None:
            px, py = pad_center_on_board(pin, tx, ty, trot, tside)
        else:
            px, py = (tbox[0] + tbox[2]) // 2, (tbox[1] + tbox[3]) // 2
        if direction is None:
            vx, vy = px - tx, py - ty
            if abs(vx) >= abs(vy):
                direction = "E" if vx >= 0 else "W"
            else:
                direction = "S" if vy >= 0 else "N"
        rx, ry, rrot, side = obj.pose(row)
        rots = [rrot, *[r for r in cons.rot_sets[row] if r != rrot]]
        span = (tbox[3] - tbox[1]) if direction in ("E", "W") else (tbox[2] - tbox[0])
        steps = [0]
        for k in range(1, span // cons.grid + 2):
            steps += [k * cons.grid, -k * cons.grid]
        out: list[Move] = []
        for rot in rots:
            rel = self.shapes.rel(row, rot, side)[side]
            if rel is None:
                continue
            cx2, cy2 = rel[0] + rel[2], rel[1] + rel[3]
            for s in steps:
                if direction == "E":
                    x = cons.ceil_x(tbox[2] - rel[0])
                    y = cons.snap_y(py - cy2 // 2 + s)
                elif direction == "W":
                    x = cons.floor_x(tbox[0] - rel[2])
                    y = cons.snap_y(py - cy2 // 2 + s)
                elif direction == "S":
                    y = cons.ceil_y(tbox[3] - rel[1])
                    x = cons.snap_x(px - cx2 // 2 + s)
                else:
                    y = cons.floor_y(tbox[1] - rel[3])
                    x = cons.snap_x(px - cx2 // 2 + s)
                x, y = cons.project(row, x, y)
                if not (_ok(x) and _ok(y)):
                    continue
                if (x, y, rot) == (rx, ry, rrot) or not cons.tether_ok(row, x, y, rot):
                    continue
                out.append(Move((row,), (x,), (y,), (rot,), (side,)))
        return out

    def box_of(self, row: int) -> Box | None:
        x, y, rot, side = self.obj.pose(row)
        return self.shapes.both(row, x, y, rot, side)

    def pose(self, row: int) -> Pose:
        return self.obj.pose(row)
