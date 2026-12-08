"""Body candidates: where a staged body may land on the board (pure).

A body is a lead part plus members at fixed offsets (``rel``). ``body_candidates`` tries a deterministic list
of sites, keeps the ``k`` best distinct frames by the fast evaluator, settles them (scoped legalise and polish
with tethers) and ranks by the lint score key. One time cap holds for the whole call (the settles share a
deadline; a settle that would start after it is not run and the result is flagged). Regions, the
abutting list and the lattice only restrict which sites are tried (I-9): there is no score term for region,
order or distance to neighbours.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from copperlint.core.geometry import point_in, rotate
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing
from copperlint.core.units import FULL_TURN_MDEG
from copperlint.rules.base import Move
from copperlint.rules.registry import RuleSet
from copperlint.solver.actions import dfa_base_gap
from copperlint.solver.evaluate import Key, Pose
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.constraints import grid_of
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.run import place

__all__ = [
    "BodyRequest",
    "Candidate",
    "ChildBody",
    "body_box",
    "body_candidates",
    "make_rel",
    "rigid_poses",
]

Frame = tuple[int, int, int]
"""``(x, y, rot)`` of the body's lead, board-local nm / mdeg."""


@dataclass(frozen=True, slots=True)
class ChildBody:
    """A staged body. ``rel[row] = (dx, dy, drot)``: the member's origin offset from the lead origin when
    the lead is at rotation 0 (turned with the lead), and its rotation relative to the lead's."""

    id: str
    lead_row: int
    rows: tuple[int, ...]
    rel: Mapping[int, tuple[int, int, int]]
    radius_nm: Mapping[int, int] = field(default_factory=lambda: {})


@dataclass(frozen=True, slots=True)
class Region:
    """A polygon the body's lead origin must lie in (board-local nm)."""

    polygon: Polygon


@dataclass(frozen=True, slots=True)
class BodyRequest:
    body: ChildBody
    region: Region | None
    near_rows: tuple[int, ...]
    """Placed parts or bodies connected to the body by a signal net: abutting sites go beside each."""
    k: int = 3
    sites_max: int = 400
    settle_budget: int = 3000
    seed: int = 1
    attempt: int = 0
    tether_permille: int = 1000
    frozen: tuple[int, ...] = ()
    """Rows the session froze (held ...) besides locks and intent locks."""
    time_cap_s: float | None = None
    """Wall-clock cap of the whole call (every settle), with the caller's clock; ``None``: no cap."""
    evict: bool = False
    """Each settle also releases the movable parts the body lands on (untethered), so a body that finds no
    free floor can push placed parts aside; their new poses are part of the candidate."""


@dataclass(frozen=True, slots=True)
class Candidate:
    index: int
    frame: Frame
    poses: Mapping[int, Frame]
    delta: Key
    key_after: Key
    new_hard: int
    local: Key
    out_of_slack: int
    near: str | None
    time_capped: bool


def make_rel(placement: Placement, lead: int, rows: Sequence[int]) -> dict[int, tuple[int, int, int]]:
    """``rel`` of ``rows`` from their current poses about ``lead``."""
    lx, ly, lrot = int(placement.x[lead]), int(placement.y[lead]), int(placement.rot[lead])
    out: dict[int, tuple[int, int, int]] = {}
    for r in sorted(rows):
        dx, dy = rotate((int(placement.x[r]) - lx, int(placement.y[r]) - ly), -lrot)
        out[r] = (dx, dy, (int(placement.rot[r]) - lrot) % FULL_TURN_MDEG)
    return out


def rigid_poses(frame: Frame, rel: Mapping[int, tuple[int, int, int]]) -> dict[int, Frame]:
    """Poses of the members when the lead is at ``frame`` (exact at quarter turns)."""
    x, y, rot = frame
    out: dict[int, Frame] = {}
    for r in sorted(rel):
        dx, dy, drot = rel[r]
        ox, oy = rotate((dx, dy), rot)
        out[r] = (x + ox, y + oy, (rot + drot) % FULL_TURN_MDEG)
    return out


def body_box(
    shapes: Shapes, sides: Mapping[int, int], poses: Mapping[int, Frame], default_half: int = 500_000
) -> Box:
    """Bounding box of the members' courtyards (a member without one counts as a small square)."""
    xs0: list[int] = []
    ys0: list[int] = []
    xs1: list[int] = []
    ys1: list[int] = []
    for r, (x, y, rot) in poses.items():
        b = shapes.both(r, x, y, rot, sides[r])
        if b is None:
            b = (x - default_half, y - default_half, x + default_half, y + default_half)
        xs0.append(b[0])
        ys0.append(b[1])
        xs1.append(b[2])
        ys1.append(b[3])
    return (min(xs0), min(ys0), max(xs1), max(ys1))


def _snap(v: int, o: int, g: int) -> int:
    return o + ((v - o + g // 2) // g) * g


def _sites(
    obj: Objective,
    shapes: Shapes,
    fab: Mapping[str, Any],
    req: BodyRequest,
    static: BoardStatic,
    placement: Placement,
) -> list[tuple[Frame, str | None]]:
    body = req.body
    sides = {r: int(placement.side[r]) for r in body.rows}
    lead_rot = int(placement.rot[body.lead_row])
    rots = [(lead_rot + q * 90_000) % FULL_TURN_MDEG for q in range(4)]
    grid, (gox, goy) = grid_of(static, obj.intent)
    gap = dfa_base_gap(obj, fab)
    rel_box = {rot: body_box(shapes, sides, rigid_poses((0, 0, rot), body.rel)) for rot in rots}
    ob = outline_box(placement.outline)
    inset = gap
    out: list[tuple[Frame, str | None]] = []
    seen: set[Frame] = set()

    def add(frame: Frame, near: str | None) -> None:
        if frame not in seen:
            seen.add(frame)
            out.append((frame, near))

    def inside(frame: Frame) -> bool:
        b = rel_box[frame[2]]
        x0, y0, x1, y1 = b[0] + frame[0], b[1] + frame[1], b[2] + frame[0], b[3] + frame[1]
        if not (ob[0] + inset <= x0 and ob[1] + inset <= y0 and x1 <= ob[2] - inset and y1 <= ob[3] - inset):
            return False
        return req.region is None or point_in((frame[0], frame[1]), req.region.polygon) >= 0

    # (a) abutting sites beside each connected part, four sides, then each rotation
    for t in req.near_rows:
        x, y, rot, side = obj.pose(t)
        tb = shapes.both(t, x, y, rot, side)
        if tb is None:
            continue
        name = static.footprints[t].key
        cx, cy = (tb[0] + tb[2]) // 2, (tb[1] + tb[3]) // 2
        for rot_b in rots:
            b = rel_box[rot_b]
            bcx, bcy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
            for d in "ESWN":
                if d == "E":
                    fx, fy = tb[2] + gap - b[0], cy - bcy
                elif d == "W":
                    fx, fy = tb[0] - gap - b[2], cy - bcy
                elif d == "S":
                    fx, fy = cx - bcx, tb[3] + gap - b[1]
                else:
                    fx, fy = cx - bcx, tb[1] - gap - b[3]
                frame = (_snap(fx, gox, grid), _snap(fy, goy, grid), rot_b)
                if inside(frame):
                    add(frame, name)
    # (b) lattice; the stride doubles until the site count fits
    short = min(min(b[2] - b[0], b[3] - b[1]) for b in rel_box.values())
    stride = max(grid, short // 2)
    while True:
        shift = req.attempt * stride // 2
        lattice: list[tuple[Frame, str | None]] = []
        py = ob[1] + inset + shift
        while py <= ob[3]:
            px = ob[0] + inset + shift
            while px <= ob[2]:
                for rot_b in rots:
                    b = rel_box[rot_b]
                    frame = (_snap(px - b[0], gox, grid), _snap(py - b[1], goy, grid), rot_b)
                    if inside(frame):
                        lattice.append((frame, None))
                px += stride
            py += stride
        if len({f for f, _ in lattice} - seen) + len(out) <= req.sites_max or stride > 1 << 40:
            break
        stride *= 2
    for frame, near in lattice:
        add(frame, near)
    return out[: req.sites_max]


def body_candidates(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    req: BodyRequest,
    *,
    clock: Callable[[], float] | None = None,
) -> tuple[Candidate, ...]:
    """Up to ``req.k`` distinct frames for the body, best first (see the module docstring)."""
    body = req.body
    rows = tuple(sorted(body.rows))
    keys = [static.footprints[r].key for r in rows]
    cfg0 = PlaceConfig(seed=req.seed, held=(), drift_check="off")
    obj = Objective.create(static, placement, routing, intent, fab, ruleset, facts, cfg0)
    shapes = Shapes(static)
    start_key = obj.key()
    start_ids = {_vid(v) for v in obj.hard_violations()}
    from copperlint.solver.actions import frozen_rows

    frozen = set(frozen_rows(static, placement, intent)) | set(req.frozen)
    pinned = body.lead_row in frozen
    lead = (
        int(placement.x[body.lead_row]),
        int(placement.y[body.lead_row]),
        int(placement.rot[body.lead_row]),
    )
    if pinned:
        sites: list[tuple[Frame, str | None]] = [(lead, None)]
    else:
        sites = _sites(obj, shapes, fab, req, static, placement)
    # fast score of every site
    scored: list[tuple[tuple[int, int, float], int, Frame, str | None]] = []
    for order, (frame, near) in enumerate(sites):
        poses = rigid_poses(frame, body.rel)
        mv = Move(
            rows,
            tuple(poses[r][0] for r in rows),
            tuple(poses[r][1] for r in rows),
            tuple(poses[r][2] for r in rows),
            tuple(int(placement.side[r]) for r in rows),
        )
        ev = obj.evaluate(mv, exact=False)
        scored.append(((ev.dc, ev.dm, ev.dsoft), order, frame, near))
    scored.sort(key=lambda s: (s[0], s[1]))
    short = min(
        min(b[2] - b[0], b[3] - b[1])
        for b in [body_box(shapes, {r: int(placement.side[r]) for r in rows}, rigid_poses(lead, body.rel))]
    )
    # the k best distinct frames (heuristic: the fast score ranks sites well enough that settling more of
    # them rarely changes the choice, and each settle is a full scoped placer run)
    pool: list[tuple[tuple[int, int, float], int, Frame, str | None]] = []
    for s in scored:
        f = s[2]
        if any(abs(f[0] - p[2][0]) <= short // 2 and abs(f[1] - p[2][1]) <= short // 2 for p in pool):
            continue
        pool.append(s)
        if len(pool) >= max(1, req.k):
            break
    deadline = None if clock is None or req.time_cap_s is None else clock() + req.time_cap_s
    # settle
    results: list[tuple[Any, ...]] = []
    cut = False
    for _score, order, frame, near in pool:
        cap = None
        if deadline is not None and clock is not None:
            cap = deadline - clock()
            if cap <= 0 and results:
                cut = True
                break
            cap = max(cap, 0.001)
        poses = rigid_poses(frame, body.rel)
        extra = _in_the_way(shapes, placement, poses, set(rows) | frozen) if req.evict else []
        moved = Placement(
            _with(placement.x, poses, 0),
            _with(placement.y, poses, 1),
            _with(placement.rot, poses, 2),
            placement.side,
            placement.locked,
            placement.outline,
        )
        tethers = tuple(
            (
                static.footprints[r].key,
                poses[r][0],
                poses[r][1],
                body.radius_nm.get(r, 0) * req.tether_permille // 1000,
            )
            for r in rows
        )
        cfg = PlaceConfig(
            mode="improve",
            seed=req.seed,
            held=tuple(static.footprints[r].key for r in sorted(req.frozen)),
            scope=tuple(keys) + tuple(static.footprints[r].key for r in extra),
            tethers=tethers,
            max_candidates=req.settle_budget,
            polish_max_passes=6,
            time_cap_s=cap,
            drift_check="off",
        )
        res = place(
            static, moved, routing, intent, fab, ruleset, facts, cfg, clock=clock if cap is not None else None
        )
        final = res.placement
        fin = Objective.create(static, final, routing, intent, fab, ruleset, facts, cfg0)
        key_after = fin.key()
        new_hard = sum(1 for v in fin.hard_violations() if _vid(v) not in start_ids)
        fposes = {r: (int(final.x[r]), int(final.y[r]), int(final.rot[r])) for r in (*rows, *extra)}
        out_of_slack = sum(
            1
            for r in rows
            if (fposes[r][0] - poses[r][0]) ** 2 + (fposes[r][1] - poses[r][1]) ** 2
            > body.radius_nm.get(r, 0) ** 2
        )
        fframe = fposes[body.lead_row]
        local, _ = _local(fin, keys)
        delta: Key = (key_after[0] - start_key[0], key_after[1] - start_key[1], key_after[2] - start_key[2])
        results.append(
            (
                key_after,
                new_hard,
                fframe,
                order,
                fposes,
                delta,
                local,
                out_of_slack,
                near,
                not res.deterministic,
            )
        )
    if cut:
        results = [(*t[:9], True) for t in results]
    results.sort(key=lambda t: (t[0], t[1], t[2], t[3]))
    kept: list[Candidate] = []
    for key_after, new_hard, fframe, _order, fposes, delta, local, oos, near, capped in results:
        if any(
            abs(fframe[0] - c.frame[0]) <= short // 2 and abs(fframe[1] - c.frame[1]) <= short // 2
            for c in kept
        ):
            continue
        kept.append(
            Candidate(len(kept), fframe, fposes, delta, key_after, new_hard, local, oos, near, capped)
        )
        if len(kept) >= req.k:
            break
    return tuple(kept)


def _in_the_way(
    shapes: Shapes, placement: Placement, poses: Mapping[int, Frame], skip: set[int]
) -> list[int]:
    """Rows outside ``skip`` whose courtyard box overlaps the body's box at ``poses``."""
    bb = body_box(shapes, {r: int(placement.side[r]) for r in poses}, poses)
    out: list[int] = []
    for r in range(placement.n):
        if r in skip:
            continue
        x, y, rot, side = (
            int(placement.x[r]),
            int(placement.y[r]),
            int(placement.rot[r]),
            int(placement.side[r]),
        )
        b = shapes.both(r, x, y, rot, side)
        if b is not None and boxes_overlap(b, bb):
            out.append(r)
    return out


def _local(ev: Objective, keys: Sequence[str]) -> tuple[Key, dict[str, tuple[int, int, float]]]:
    from copperlint.solver.assemble.subboard import local_lint

    return local_lint(ev, keys)


def _vid(v: Any) -> tuple[str, tuple[str, ...], str]:
    return (v.rule, tuple(v.ids), v.discriminator)


def _with(arr: Any, poses: Mapping[int, Pose | Frame], k: int) -> Any:
    out = arr.copy()
    for r, p in poses.items():
        out[r] = p[k]
    return out
