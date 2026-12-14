"""Constructive start for scratch mode: pack groups, spread by a star-model quadratic placement, legalise.

Floats here use only ``+ - * /``; results are rounded half to even to integer nanometres and snapped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.geometry import point_to_board
from copperlint.rules.base import Move
from copperlint.rules.builtin import prox_plane_home as ph
from copperlint.rules.builtin._parts import is_courtyard_detached, is_mounting_hole
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.groups import Group
from copperlint.solver.place.legalise import legalise, reserve_sites
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective

MAX_NET_PADS = 64
DIRS = ("E", "W", "S", "N")


def pack_groups(
    obj: Objective, cons: Constraints, mover: Mover, groups: Sequence[Group], rec: Recorder
) -> int:
    """Place the satellites of every soft group around its lead, in an isolated frame (other parts are
    ignored). Macros keep their relative poses. Returns the number of satellites moved."""
    moved = 0
    for g in groups:
        if g.macro or cons.frozen(g.lead):
            continue
        if rec.halted():
            break
        placed: list[Box] = []
        lead_box = mover.box_of(g.lead)
        if lead_box is not None:
            placed.append(lead_box)
        for k, (sat, pad) in enumerate(g.targets):
            if not cons.movable(sat):
                b = mover.box_of(sat)
                if b is not None:
                    placed.append(b)
                continue
            direction = None if pad is not None else DIRS[k % len(DIRS)]
            cands = mover.adjacent_candidates(sat, g.lead, pad, direction)
            chosen: Move | None = None
            for mv in cands:
                x, y, rot, side = mv.x[0], mv.y[0], mv.rot[0], mv.side[0]
                box = mover.shapes.both(sat, x, y, rot, side)
                if box is None or not any(boxes_overlap(box, p) for p in placed):
                    chosen = mv
                    break
            if chosen is None and cands:
                chosen = cands[0]
            if chosen is None:
                b = mover.box_of(sat)
                if b is not None:
                    placed.append(b)
                continue
            ev = obj.evaluate(chosen, exact=False)
            rec.commit(obj, "pack", chosen, ev)
            moved += 1
            b = mover.box_of(sat)
            if b is not None:
                placed.append(b)
    return moved


def _units(obj: Objective, cons: Constraints, groups: Sequence[Group]) -> list[tuple[int, tuple[int, ...]]]:
    """Movable units as ``(lead row, member rows)``."""
    in_group: set[int] = set()
    units: list[tuple[int, tuple[int, ...]]] = []
    for g in groups:
        if any(cons.frozen(r) or r in cons.slide or r in in_group for r in g.members):
            continue
        units.append((g.lead, g.members))
        in_group.update(g.members)
    for r in range(obj.n):
        if r not in in_group and cons.movable(r):
            units.append((r, (r,)))
    units.sort(key=lambda u: u[0])
    return units


def quadratic_targets(
    obj: Objective,
    cons: Constraints,
    groups: Sequence[Group],
    facts: Mapping[str, Any],
    sweeps: int,
) -> dict[int, tuple[int, int]]:
    """Target origin of every unit's lead from Gauss-Seidel sweeps of a star-model quadratic placement."""
    static = obj.static
    units = _units(obj, cons, groups)
    unit_of: dict[int, int] = {}
    for ui, (_, members) in enumerate(units):
        for r in members:
            unit_of[r] = ui
    plane = {str(n["name"]) for n in facts.get("nets", ()) if n.get("plane_net")}
    # net -> pins as (unit index or -1, x offset or absolute x, y offset or absolute y); -1 = frozen part
    pos: list[list[float]] = [[float(obj.x[lead]), float(obj.y[lead])] for lead, _ in units]
    nets: dict[str, list[tuple[int, float, float]]] = {}
    for r, fp in enumerate(static.footprints):
        x, y, rot, side = obj.pose(r)
        for pad in fp.pads:
            if pad.net is None or pad.net in plane:
                continue
            px, py = point_to_board(pad.at, x, y, rot, side)
            if r in unit_of:
                lead = units[unit_of[r]][0]
                nets.setdefault(pad.net, []).append(
                    (unit_of[r], float(px - obj.x[lead]), float(py - obj.y[lead]))
                )
            elif cons.frozen(r):
                nets.setdefault(pad.net, []).append((-1, float(px), float(py)))
    names = sorted(n for n, pins in nets.items() if 2 <= len(pins) <= MAX_NET_PADS)
    weight = {n: 1.0 / (len(nets[n]) - 1) for n in names}
    by_unit: dict[int, list[str]] = {}
    for n in names:
        for u, _, _ in nets[n]:
            if u >= 0 and n not in by_unit.setdefault(u, []):
                by_unit[u].append(n)
    if ph.RULE_ID in obj.rule_ids:
        _plane_ties(obj, cons, facts, units, unit_of, nets, weight, by_unit)
    ob = outline_box(obj.base.outline)
    cx, cy = (ob[0] + ob[2]) / 2.0, (ob[1] + ob[3]) / 2.0
    for _ in range(sweeps):
        for ui in range(len(units)):
            sx = sy = sw = 0.0
            for n in by_unit.get(ui, ()):
                pins = nets[n]
                mx = my = 0.0
                for u, ox, oy in pins:
                    if u < 0:
                        mx += ox
                        my += oy
                    else:
                        mx += pos[u][0] + ox
                        my += pos[u][1] + oy
                mx /= len(pins)
                my /= len(pins)
                w = weight[n]
                for u, ox, oy in pins:
                    if u == ui:
                        sx += w * (mx - ox)
                        sy += w * (my - oy)
                        sw += w
            sx += 0.01 * cx
            sy += 0.01 * cy
            sw += 0.01
            pos[ui][0], pos[ui][1] = sx / sw, sy / sw
            s = cons.slide.get(units[ui][0])
            if s is not None:
                pos[ui][s[0]] = float(s[1])
    out: dict[int, tuple[int, int]] = {}
    lo_x, lo_y, hi_x, hi_y = ob
    for ui, (lead, _) in enumerate(units):
        x = min(max(round(pos[ui][0]), lo_x), hi_x)
        y = min(max(round(pos[ui][1]), lo_y), hi_y)
        out[lead] = cons.project(lead, cons.snap_x(x), cons.snap_y(y))
    return out


def _plane_ties(
    obj: Objective,
    cons: Constraints,
    facts: Mapping[str, Any],
    units: Sequence[tuple[int, tuple[int, ...]]],
    unit_of: Mapping[int, int],
    nets: dict[str, list[tuple[int, float, float]]],
    weight: dict[str, float],
    by_unit: dict[int, list[str]],
) -> None:
    """A part held by plane nets only is pulled to a pin of its IC as by a two-pin net. The pull acts on the
    part's unit alone, so it does not drag the IC."""
    static = obj.static

    def pin(row: int, pad: int) -> tuple[int, float, float] | None:
        x, y, rot, side = obj.pose(row)
        px, py = point_to_board(static.footprints[row].pads[pad].at, x, y, rot, side)
        if row in unit_of:
            lead = units[unit_of[row]][0]
            return (unit_of[row], float(px - obj.x[lead]), float(py - obj.y[lead]))
        return (-1, float(px), float(py)) if cons.frozen(row) else None

    for row, pad, ic, ic_pad in ph.home_pads(static, obj.intent, facts, obj.base.locked.tolist()):
        own, home = pin(row, pad), pin(ic, ic_pad)
        if own is None or home is None or own[0] < 0 or own[0] == home[0]:
            continue
        key = f"plane-home:{row}"
        nets[key], weight[key] = [own, home], 1.0
        by_unit.setdefault(own[0], []).append(key)


def spread(
    obj: Objective,
    cons: Constraints,
    mover: Mover,
    groups: Sequence[Group],
    facts: Mapping[str, Any],
    rec: Recorder,
    sweeps: int,
) -> None:
    targets = quadratic_targets(obj, cons, groups, facts, sweeps)
    by_lead = {g.lead: g for g in groups}
    for lead in sorted(targets):
        if rec.halted():
            break
        tx, ty = targets[lead]
        g = by_lead.get(lead)
        x, y, _, _ = obj.pose(lead)
        if g is not None and not any(cons.frozen(r) for r in g.members):
            mv = mover.group_move(g, tx - x, ty - y)
        else:
            mv = mover.pose_move(lead, tx, ty)
        if mv is not None:
            rec.commit(obj, "spread", mv, obj.evaluate(mv, exact=False))


CORNERS = ((False, False), (True, False), (True, True), (False, True))
"""``(east, south)`` of the outline box's corners in the order NW, NE, SE, SW."""


def corner_holes(obj: Objective, cons: Constraints, shapes: Shapes, rec: Recorder) -> list[int]:
    """Give the movable mounting holes (by reference) the corners of the outline box that no other frozen
    courtyard or earlier hole takes, courtyard touching both edges. Returns the rows placed."""
    fps = obj.static.footprints
    holes = sorted(
        (
            r
            for r in range(obj.n)
            if cons.movable(r) and is_mounting_hole(fps[r]) and not is_courtyard_detached(fps[r])
        ),
        key=lambda r: (fps[r].ref, r),
    )
    if not holes:
        return []
    ob = outline_box(obj.base.outline)
    taken = [b for r in range(obj.n) if cons.frozen(r) and (b := shapes.both(r, *obj.pose(r))) is not None]
    free = list(CORNERS)
    done: list[int] = []
    for r in holes:
        if rec.halted():
            break
        x, y, rot, side = obj.pose(r)
        box = shapes.mount_box(r, x, y, rot, side)
        if box is None:
            continue
        while free:
            east, south = free.pop(0)
            cx = cons.floor_x(x + ob[2] - box[2]) if east else cons.ceil_x(x + ob[0] - box[0])
            cy = cons.floor_y(y + ob[3] - box[3]) if south else cons.ceil_y(y + ob[1] - box[1])
            new = shapes.both(r, cx, cy, rot, side)
            if new is None or any(boxes_overlap(new, t) for t in taken) or not cons.tether_ok(r, cx, cy, rot):
                continue
            mv = Move((r,), (cx,), (cy,), (rot,), (side,))
            rec.commit(obj, "spread", mv, obj.evaluate(mv, exact=False))
            taken.append(new)
            done.append(r)
            break
    return done


def initial_stage(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    mover: Mover,
    groups: Sequence[Group],
    facts: Mapping[str, Any],
    rec: Recorder,
) -> None:
    pack_groups(obj, cons, mover, groups, rec)
    spread(obj, cons, mover, groups, facts, rec, obj.config.qp_iterations)
    cornered = corner_holes(obj, cons, shapes, rec)
    area: dict[int, int] = {}
    for r in range(obj.n):
        b = mover.box_of(r)
        area[r] = 0 if b is None else (b[2] - b[0]) * (b[3] - b[1])
    held = reserve_sites(obj, cons, shapes, rec, area)
    legalise(obj, cons, shapes, rec, by_area=area, hold=[*held, *cornered])
