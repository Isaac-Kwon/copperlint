"""Body candidates: where a staged body may land on the board (pure).

A body is a lead part plus members at fixed offsets (``rel``). ``body_candidates`` tries a deterministic list
of sites, keeps the ``k`` best distinct frames by the fast evaluator, settles them (scoped legalise and polish
with tethers) and ranks by the lint score key. One time cap holds for the whole call (the settles share a
deadline; a settle that would start after it is not run and the result is flagged). Regions, the
abutting list and the lattice only restrict which sites are tried (I-9): there is no score term for region,
order or distance to neighbours.

A region holds the courtyard boxes of the members it names (all of them for ``BodyRequest.region``): a site
is tried only when every such box lies in it, an edge part's box cut to the outline's box first (it hangs
over the edge on purpose). Sites flush with the corners of each region's box are tried besides the lattice,
so a body that only just fits finds them. The settle keeps every fenced part in its fence
(``BodyRequest.fences``), so no member drifts out of its region and no evicted part out of its own.

One objective serves the whole call: each candidate is applied to it as a move, settled there by a scoped
placer run (only the body and the parts it evicts move), read, and moved back; the HARD findings are kept in
step (``HardFindings``) rather than evaluated in full per candidate. The HARD rules the loop leaves out
because they need routing (VIA-IN-PAD, ...) are evaluated per candidate too and counted in its key and its
new findings, so the HARD gate's full lint, which counts them, does not roll back the chosen candidate. The
cluster-local key (``local``, a full evaluation) is left to the caller for the candidate it commits
(``candidate_local``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Final

from copperlint.core.geometry import rotate
from copperlint.core.model import BoardStatic, Outline, Placement, Polygon, Routing
from copperlint.core.units import FULL_TURN_MDEG
from copperlint.rules.base import Move
from copperlint.rules.builtin._extent import cover, cover_area
from copperlint.rules.builtin._soft_common import off_board, outline_index, polygon_box
from copperlint.rules.builtin.hard_anchor import parse_anchors
from copperlint.rules.registry import RuleSet
from copperlint.solver.actions import dfa_base_gap
from copperlint.solver.assemble.routed import (
    finding_counts,
    new_findings,
    routed_hard,
    violation_keys,
    with_routed,
)
from copperlint.solver.evaluate import HardFindings, Key, Pose
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.constraints import grid_of, mechanical_rows
from copperlint.solver.place.fence import FenceSpec, box_in, clip_box, poly_box, rect_of
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.run import goto_poses, place

__all__ = [
    "BodyRequest",
    "Candidate",
    "ChildBody",
    "body_box",
    "body_candidates",
    "candidate_local",
    "make_rel",
    "routed_hard",
    "rigid_poses",
]

Frame = tuple[int, int, int]
"""``(x, y, rot)`` of the body's lead, board-local nm / mdeg."""


SOFT_TIE: Final = 6
"""Decimals of the soft cost that rank floor candidates (far above float noise, far below a real gain)."""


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
    """A polygon members' courtyard boxes must lie in (board-local nm). ``rows``: the members it holds;
    ``None`` (as ``BodyRequest.region``): every member of the body."""

    polygon: Polygon
    id: str = ""
    rows: frozenset[int] | None = None


@dataclass(frozen=True, slots=True)
class BodyRequest:
    body: ChildBody
    region: Region | None
    near_rows: tuple[int, ...]
    """Parts on the board the body is tied to: abutting sites go beside each. With none, the lattice sites are
    tried nearest the parts on the board first."""
    k: int = 3
    sites_max: int = 400
    settle_budget: int = 3000
    seed: int = 1
    attempt: int = 0
    tether_permille: int = 1000
    frozen: tuple[int, ...] = ()
    """Rows the session froze (held ...) besides locks and intent locks."""
    copper_in_frozen: bool = False
    """``frozen`` already holds the parts their copper holds, as the caller judges them (the runner leaves
    out a part it put onto copper itself): copper on a pad freezes no further part in a settle."""
    time_cap_s: float | None = None
    """Wall-clock cap of the whole call (every settle), with the caller's clock; ``None``: no cap."""
    evict: bool = False
    """Each settle also releases the movable parts the body lands on (untethered), so a body that finds no
    free floor can push placed parts aside; their new poses are part of the candidate."""
    regions: tuple[Region, ...] = ()
    """Regions of some members each (``Region.rows``), besides ``region``."""
    settle: bool = True
    """``False``: the body is rigid, a person's group: each site is scored as it is, no member moves in a
    settle (poses are exactly ``rigid_poses(frame, rel)``) and nothing is evicted."""
    edge_rows: tuple[int, ...] = ()
    """Members that hang over the board edge on purpose: their boxes are cut to the outline's box."""
    fences: tuple[FenceSpec, ...] = ()
    """Fences of the settles: the members' regions and those of any part an eviction may move."""
    sites_only: tuple[Frame, ...] = ()
    """When set, the only frames tried (those that fit), such as the lattice site of a channel."""
    quarter_order: tuple[int, ...] = (0, 1, 2, 3)
    """The quarter turns from the lead's rotation the sites try, in this order (a strategy hook: it changes
    which sites come first, never what a site scores)."""
    target: tuple[int, int, int] | None = None
    """``(x, y, radius)``, board-local nm: only sites whose body box is centred within ``radius`` of the point
    are candidates (a floorplan's place for the body). It never changes what a site scores, and when no site
    there settles without a new HARD finding the search runs as without it."""


@dataclass(frozen=True, slots=True)
class Candidate:
    index: int
    frame: Frame
    poses: Mapping[int, Frame]
    delta: Key
    key_after: Key
    new_hard: int
    local: Key | None
    """Cluster-local key; ``None`` until ``candidate_local`` computes it for the candidate that is used."""
    out_of_slack: int
    near: str | None
    time_capped: bool
    local_of: Callable[[], Key] | None = field(default=None, compare=False, repr=False)
    """Computes ``local`` on the call's objective (a full evaluation of the SOFT rules)."""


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


def _ceil(v: int, o: int, g: int) -> int:
    return o + -((o - v) // g) * g


def _floor(v: int, o: int, g: int) -> int:
    return o + ((v - o) // g) * g


def _regions_of(req: BodyRequest) -> list[Region]:
    return ([req.region] if req.region is not None else []) + list(req.regions)


def _region_test(
    shapes: Shapes,
    sides: Mapping[int, int],
    body: ChildBody,
    req: BodyRequest,
    rots: Sequence[int],
    ob: Box,
) -> Callable[[Frame], bool]:
    """``fits(frame)``: every member a region names has its courtyard box in it at ``frame`` (an edge
    member: the part of its box on the outline's box). A rectangle holds the members' union box exactly
    when it holds each box, so it is tested once; any other region is tested member by member (the union
    box of an L-shaped region's members may cross its notch while every member is inside)."""
    # per region: polygon, rectangle (or None), and per rotation the boxes to test (inner, edge members)
    tests: list[tuple[Polygon, Box | None, dict[int, tuple[list[Box], list[Box]]]]] = []
    edge = set(req.edge_rows)
    for reg in _regions_of(req):
        rows = [r for r in body.rows if reg.rows is None or r in reg.rows]
        if not rows:
            continue
        rect = rect_of([(int(x), int(y)) for x, y in reg.polygon.pts])
        per: dict[int, tuple[list[Box], list[Box]]] = {}
        for rot in rots:
            poses = rigid_poses((0, 0, rot), {r: body.rel[r] for r in rows})
            inner = {r: p for r, p in poses.items() if r not in edge}
            outer = {r: p for r, p in poses.items() if r in edge}
            if rect is not None:
                groups = [[inner] if inner else [], [outer] if outer else []]
            else:
                groups = [[{r: p} for r, p in inner.items()], [{r: p} for r, p in outer.items()]]
            boxes = [[body_box(shapes, sides, g) for g in gs] for gs in groups]
            per[rot] = (boxes[0], boxes[1])
        tests.append((reg.polygon, rect, per))

    exact = {id(poly): (poly_box(poly), Outline(poly)) for poly, rect, _ in tests if rect is None}

    def inside(b: Box, rect: Box | None, poly: Polygon) -> bool:
        if rect is not None:
            return box_in(b, rect, poly)
        bound, outline = exact[id(poly)]
        return box_in(b, None, poly, bound=bound, outline=outline)

    def fits(frame: Frame) -> bool:
        fx, fy, rot = frame
        for poly, rect, per in tests:
            inner, outer = per[rot]
            for c in inner:
                if not inside((c[0] + fx, c[1] + fy, c[2] + fx, c[3] + fy), rect, poly):
                    return False
            for h in outer:
                cut = clip_box((h[0] + fx, h[1] + fy, h[2] + fx, h[3] + fy), ob)
                if cut is None or not inside(cut, rect, poly):
                    return False
        return True

    return fits


def _settle_fences(static: BoardStatic, req: BodyRequest, rows: Sequence[int]) -> tuple[FenceSpec, ...]:
    """The settle's fences: each member in the region that holds it here, every other part in its fence from
    ``req.fences``."""
    own: list[FenceSpec] = []
    mine: set[str] = set()
    for i, reg in enumerate(_regions_of(req)):
        keys = tuple(static.footprints[r].key for r in rows if reg.rows is None or r in reg.rows)
        keys = tuple(k for k in keys if k not in mine)
        if keys:
            pts = tuple((int(x), int(y)) for x, y in reg.polygon.pts)
            own.append(FenceSpec(f"{i:02d}:{reg.id}", pts, keys))
            mine.update(keys)
    rest = [replace(f, members=tuple(k for k in f.members if k not in mine)) for f in req.fences]
    return (*own, *(f for f in rest if f.members))


def _sites(
    obj: Objective,
    shapes: Shapes,
    fab: Mapping[str, Any],
    req: BodyRequest,
    static: BoardStatic,
    placement: Placement,
    facts: Mapping[str, Any],
) -> list[tuple[Frame, str | None]]:
    body = req.body
    sides = {r: int(placement.side[r]) for r in body.rows}
    lead_rot = int(placement.rot[body.lead_row])
    rots = [(lead_rot + q * 90_000) % FULL_TURN_MDEG for q in req.quarter_order]
    rots += sorted({f[2] for f in req.sites_only} - set(rots))
    grid, (gox, goy) = grid_of(static, obj.intent)
    gap = dfa_base_gap(obj, fab)
    rel_box = {rot: body_box(shapes, sides, rigid_poses((0, 0, rot), body.rel)) for rot in rots}
    ob = outline_box(placement.outline)
    inset = gap
    fits = _region_test(shapes, sides, body, req, rots, ob)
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
        return fits(frame)

    if req.sites_only:
        return [(f, None) for f in req.sites_only if inside(f)]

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
    # (c) flush with the corners of each region's box (inside the inset outline) and at its centre
    for reg in _regions_of(req):
        pts = reg.polygon.pts
        rb = (
            max(int(pts[:, 0].min()), ob[0] + inset),
            max(int(pts[:, 1].min()), ob[1] + inset),
            min(int(pts[:, 0].max()), ob[2] - inset),
            min(int(pts[:, 1].max()), ob[3] - inset),
        )
        for rot_b in rots:
            b = rel_box[rot_b]
            xs = (_ceil(rb[0] - b[0], gox, grid), _floor(rb[2] - b[2], gox, grid),
                  _snap((rb[0] + rb[2] - b[0] - b[2]) // 2, gox, grid))  # fmt: skip
            ys = (_ceil(rb[1] - b[1], goy, grid), _floor(rb[3] - b[3], goy, grid),
                  _snap((rb[1] + rb[3] - b[1] - b[3]) // 2, goy, grid))  # fmt: skip
            for fx, fy in ((xs[0], ys[0]), (xs[1], ys[0]), (xs[0], ys[1]), (xs[1], ys[1]), (xs[2], ys[2])):
                frame = (fx, fy, rot_b)
                if inside(frame):
                    add(frame, None)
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
    if not req.near_rows:
        cx, cy = centroid(static, placement, facts, set(body.rows))

        def away(site: tuple[Frame, str | None]) -> tuple[int, int, int]:
            (fx, fy, _), b = site[0], rel_box[site[0][2]]
            mx, my = fx + (b[0] + b[2]) // 2, fy + (b[1] + b[3]) // 2
            return ((mx - cx) ** 2 + (my - cy) ** 2, fy, fx)

        lattice.sort(key=away)
    if req.target is not None:
        tx, ty, radius = req.target
        step = max(grid, radius // 4)
        for dy in range(-radius, radius + 1, step):
            for dx in range(-radius, radius + 1, step):
                if dx * dx + dy * dy > radius * radius:
                    continue
                for rot_b in rots:
                    b = rel_box[rot_b]
                    fx, fy = tx + dx - (b[0] + b[2]) // 2, ty + dy - (b[1] + b[3]) // 2
                    frame = (_snap(fx, gox, grid), _snap(fy, goy, grid), rot_b)
                    if inside(frame):
                        add(frame, None)
    for frame, near in lattice:
        add(frame, near)
    if req.target is not None:
        near_target = [s for s in out if _on_target(rel_box[s[0][2]], s[0], req.target)]
        kept = set(near_target)
        out = near_target + [s for s in out if s not in kept]
    return out[: req.sites_max]


def _on_target(box: Box, frame: Frame, target: tuple[int, int, int]) -> bool:
    """Whether a body box placed at ``frame`` is centred within the target's radius."""
    mx, my = frame[0] + (box[0] + box[2]) // 2, frame[1] + (box[1] + box[3]) // 2
    return (mx - target[0]) ** 2 + (my - target[1]) ** 2 <= target[2] ** 2


def centroid(
    static: BoardStatic, placement: Placement, facts: Mapping[str, Any], skip: set[int]
) -> tuple[int, int]:
    """Area-weighted centre of the parts on the board that are not mechanical and not in ``skip``; the centre
    of the outline's box when there are none."""
    ob = outline_box(placement.outline)
    idx = outline_index(placement.outline)
    left = skip | mechanical_rows(static, facts)
    area = sx = sy = 0
    for r, fp in enumerate(static.footprints):
        if r in left:
            continue
        pose = (int(placement.x[r]), int(placement.y[r]), int(placement.rot[r]), int(placement.side[r]))
        polys = cover(fp, pose)
        if not polys or off_board(fp, pose, idx):
            continue
        x0, y0, x1, y1 = polygon_box(polys)
        a = cover_area(fp)
        area += a
        sx += a * ((x0 + x1) // 2)
        sy += a * ((y0 + y1) // 2)
    if area == 0:
        return (ob[0] + ob[2]) // 2, (ob[1] + ob[3]) // 2
    return sx // area, sy // area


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
    """Up to ``req.k`` distinct frames for the body, best first (see the module docstring); those on
    ``req.target`` when one of them brings no new HARD finding, else those of the whole search."""
    args = (static, placement, routing, intent, fab, ruleset, facts)
    if req.target is not None:
        found = _body_candidates(*args, req, clock=clock)
        if any(c.new_hard == 0 for c in found):
            return found
        req = replace(req, target=None)
    return _body_candidates(*args, req, clock=clock)


def _body_candidates(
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
    """``body_candidates`` for one request, as it is (none when no site is on its target)."""
    body = req.body
    rows = tuple(sorted(body.rows))
    keys = [static.footprints[r].key for r in rows]
    cfg0 = PlaceConfig(seed=req.seed, held=(), drift_check="off")
    obj = Objective.create(static, placement, routing, intent, fab, ruleset, facts, cfg0)
    shapes = Shapes(static)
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
        sites = _sites(obj, shapes, fab, req, static, placement, facts)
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
    if req.target is not None and not pinned:
        sides = {r: int(placement.side[r]) for r in rows}
        rel_box = {
            rot: body_box(shapes, sides, rigid_poses((0, 0, rot), body.rel))
            for rot in {s[2][2] for s in scored}
        }
        scored = [s for s in scored if _on_target(rel_box[s[2][2]], s[2], req.target)]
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
    fences = _settle_fences(static, req, rows)
    deadline = None if clock is None or req.time_cap_s is None else clock() + req.time_cap_s
    # settle each frame on the one objective, then move it back
    settler = Settler(obj, routing, intent, fab, ruleset, facts)
    start_key = settler.start_key
    # stage 0 of a settle can move only an anchored part or an edge tab of the scope: without one it is
    # skipped (it would move nothing; its stage end refreshes the deferred rules in full)
    snapping = {a.row for a in parse_anchors(static, intent) if a.row is not None} | {
        i for i, fp in enumerate(static.footprints) if fp.edge_tab is not None
    }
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
        extra = _in_the_way(shapes, placement, poses, set(rows) | frozen) if req.evict and req.settle else []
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
            move_routed=req.copper_in_frozen,
            scope=tuple(keys) + tuple(static.footprints[r].key for r in extra),
            tethers=tethers,
            max_candidates=req.settle_budget,
            polish_max_passes=6,
            polish_soft_fixes=False,
            snap_anchors=any(r in snapping for r in (*rows, *extra)),
            time_cap_s=cap,
            drift_check="off",
            fences=fences,
        )
        st = settler.settle(
            poses, (*rows, *extra), cfg, keys, clock=clock if cap is not None else None, run=req.settle
        )
        fposes = st.poses
        out_of_slack = sum(
            1
            for r in rows
            if (fposes[r][0] - poses[r][0]) ** 2 + (fposes[r][1] - poses[r][1]) ** 2
            > body.radius_nm.get(r, 0) ** 2
        )
        fframe = fposes[body.lead_row]
        key_after = st.key_after
        delta: Key = (key_after[0] - start_key[0], key_after[1] - start_key[1], key_after[2] - start_key[2])
        results.append(
            (
                key_after,
                st.new_hard,
                fframe,
                order,
                fposes,
                delta,
                st.local_of,
                out_of_slack,
                near,
                not st.deterministic,
            )
        )
    if cut:
        results = [(*t[:9], True) for t in results]
    # rank on the soft cost rounded (SOFT_TIE): the shared objective's running sum differs from a fresh one in
    # the last bits, which must not reorder candidates that tie exactly (the site order decides those)
    # (left as is: two candidates whose soft costs differ by less than half a unit of the sixth decimal
    # are ranked by site order too, a cost difference no lint report shows)
    results.sort(key=lambda t: ((t[0][0], t[0][1], round(t[0][2], SOFT_TIE)), t[1], t[2], t[3]))
    kept: list[Candidate] = []
    for key_after, new_hard, fframe, _order, fposes, delta, local_of, oos, near, capped in results:
        if any(
            abs(fframe[0] - c.frame[0]) <= short // 2 and abs(fframe[1] - c.frame[1]) <= short // 2
            for c in kept
        ):
            continue
        kept.append(
            Candidate(
                len(kept), fframe, fposes, delta, key_after, new_hard, None, oos, near, capped, local_of
            )
        )
        if len(kept) >= req.k:
            break
    return tuple(kept)


@dataclass(frozen=True, slots=True)
class Settled:
    """One settled site: the final poses of the rows asked for, the lint key with the routed HARD rules,
    the HARD findings that are new against the start, and how to compute the cluster-local key."""

    poses: dict[int, Frame]
    key_after: Key
    new_hard: int
    deterministic: bool
    local_of: Callable[[], Key]


class Settler:
    """Settles poses of a few rows on one objective of the whole board and moves it back each time.

    ``settle`` is what a scoped placer run (``place`` with ``config``) on the board with those poses gives,
    without building an objective per run: the poses are applied as one move, the run works on the shared
    objective, the result is read, the objective returns to the start. ``new_hard`` and ``key_after`` count
    the HARD findings of the loop rules from the kept findings (``HardFindings``), plus those of the HARD
    rules the loop leaves out because they need routing, evaluated per site."""

    def __init__(
        self,
        obj: Objective,
        routing: Routing,
        intent: Mapping[str, Any],
        fab: Mapping[str, Any],
        ruleset: RuleSet,
        facts: Mapping[str, Any],
    ) -> None:
        self.obj = obj
        self.args = (routing, intent, fab, ruleset, facts)
        self.config = obj.config
        self.found = HardFindings(obj)
        self.start_poses = obj.snapshot()
        routed = routed_hard(obj)
        self.start_found = finding_counts([*_loop_keys(self.found), *violation_keys(routed)])
        self.start_key = with_routed(obj.key(), routed)

    def settle(
        self,
        poses: Mapping[int, Frame],
        rows: Sequence[int],
        config: PlaceConfig,
        keys: Sequence[str],
        *,
        clock: Callable[[], float] | None = None,
        run: bool = True,
    ) -> Settled:
        """Settle from the start poses with ``poses`` applied; ``rows``: whose final poses to return;
        ``keys``: the members the cluster-local key is for. ``run=False`` skips the placer run: the keys
        are those of ``poses`` as they are (a rigid body)."""
        obj, start = self.obj, self.start_poses
        routing, intent, fab, ruleset, facts = self.args
        goto_poses(obj, [(*poses[i], start[i][3]) if i in poses else start[i] for i in range(obj.n)])
        try:
            deterministic = True
            if run:
                res = place(
                    obj.static,
                    obj.placement,
                    routing,
                    intent,
                    fab,
                    ruleset,
                    facts,
                    config,
                    clock=clock,
                    objective=obj,
                )
                deterministic = res.deterministic
            routed = routed_hard(obj)
            after = finding_counts([*_loop_keys(self.found), *violation_keys(routed)])
            new_hard = new_findings(after, self.start_found)
            return Settled(
                {r: obj.pose(r)[:3] for r in rows},
                with_routed(obj.key(), routed),
                new_hard,
                deterministic,
                partial(_local_at, obj, self.found, tuple(keys), obj.snapshot(), start),
            )
        finally:
            goto_poses(obj, start)
            obj.config = self.config


def candidate_local(cand: Candidate) -> Key:
    """The cluster-local key of ``cand``: ``HARD`` findings that name a member, ``SOFT`` findings whose
    parts are all members (``subboard.local_lint``). Computed on first use: only the committed candidate
    needs it."""
    if cand.local is not None:
        return cand.local
    assert cand.local_of is not None
    return cand.local_of()


def _local_at(
    obj: Objective, found: HardFindings, keys: Sequence[str], poses: Sequence[Pose], back: Sequence[Pose]
) -> Key:
    """``local_lint(obj, keys)[0]`` with the objective at ``poses`` (then back at ``back``); the HARD part
    from the kept findings, so only the SOFT rules are evaluated in full."""
    goto_poses(obj, poses)
    try:
        ks = set(keys)
        hard = [m or 0 for _rule, ids, m in found.findings() if any(i in ks for i in ids)]
        hard += [v.magnitude or 0 for v in routed_hard(obj) if any(i in ks for i in v.ids)]
        weights = obj.weights
        soft = [
            (v.cost or 0.0) * weights.get(rule.id, 0.0)
            for rule, v in obj.tagged_violations("SOFT")
            if v.ids and all(i in ks for i in v.ids)
        ]
        return (len(hard), sum(hard), math.fsum(soft))
    finally:
        goto_poses(obj, back)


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


def _loop_keys(found: HardFindings) -> list[tuple[str, tuple[str, ...]]]:
    return [(rule, tuple(ids)) for rule, ids, _m in found.findings()]
