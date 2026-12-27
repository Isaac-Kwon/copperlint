"""``stage_cluster``: build one cluster in a slot beside the board (or in place) and judge it by the
cluster-local lint (pure; deterministic per seed, a wall-clock cut result is flagged).

Each placer run stops on ``budget`` candidates (the work budget: the result depends only on the inputs and the
seed). ``time_cap_s`` is a wall-clock safety stop behind it: the caller passes the clock
(``clock=time.monotonic``); without one ``time_cap_s`` is ignored and the run is deterministic. The time cap
holds for the whole stage (every placer run of it shares one deadline)."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from copperlint.core.geometry import point_in, point_to_board
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import COORD_LIMIT_NM, FULL_TURN_MDEG
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.registry import RuleSet
from copperlint.solver.actions import dfa_base_gap, frozen_rows
from copperlint.solver.assemble.body import ChildBody, body_box, make_rel, rigid_poses
from copperlint.solver.assemble.routed import routed_hard
from copperlint.solver.assemble.subboard import SubBoard, local_lint, strip_frozen_intent, sub_board
from copperlint.solver.evaluate import Key
from copperlint.solver.place.config import BodySpec, PlaceConfig
from copperlint.solver.place.constraints import copper_attached, grid_of
from copperlint.solver.place.fence import FenceSpec
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.run import PlaceResult, goto_poses, place

__all__ = [
    "DEFAULT_STAGE_BUDGET",
    "ChildBody",
    "NoStagingSpace",
    "StageRequest",
    "StageResult",
    "StageMemo",
    "layout_lead_rot",
    "layout_rel",
    "stage_key",
    "stage_cluster",
]

DEFAULT_STAGE_BUDGET = 40_000
"""Candidate evaluations one stage may spend (heuristic; the plan's ``split.stage_budget`` overrides)."""
SLOT_GAP_NM = 1_000_000
"""Gap inside a slot and between slots (heuristic)."""
GROW = (5, 4)
"""Slot growth step 1.25 (heuristic) when the slot's HARD-OUTLINE fails."""
GROW_STEPS = 2
ROOM_NM = 3_000_000
"""Free width on every side of a built cluster when it is improved again with room around it (heuristic: a
small capacitor and its gap)."""
SIDES = "ESWN"
LIFT_GAP_NM = 20_000_000
"""Gap between the outline and parts lifted beside it (heuristic)."""
FRAME_LIMIT_NM = COORD_LIMIT_NM // 2
SEAT_STEP_NM = 500_000
SEAT_REACH_NM = 20_000_000
SEAT_MARGIN_NM = 2_000_000
"""Search for a site next to a pinned seed: step, farthest offset, and how far beyond the nearest free site a
better connected one is still looked for (heuristic)."""
SEAT_COMMON_NET = 8
"""A net on more parts than this does not count as a connection there (heuristic)."""


class NoStagingSpace(Exception):
    """No slot fits inside the coordinate limits (error code ``no_staging_space``)."""

    code = "no_staging_space"


@dataclass(frozen=True, slots=True)
class StageRequest:
    rows: tuple[int, ...]
    seed_row: int
    children: tuple[ChildBody, ...] = ()
    at: Literal["beside", "in_place", "auto"] = "auto"
    slot_origin_nm: tuple[int, int] | None = None
    seed: int = 1
    budget: int = DEFAULT_STAGE_BUDGET
    time_cap_s: float | None = None
    tether_permille: int = 0
    """Slack multiplier (permille of each child member's radius) for the settle after the rigid phase."""
    frozen: tuple[int, ...] = ()
    """Rows the session froze (held parts) besides locks, intent locks and anchors."""
    other_slots: tuple[Box, ...] = ()
    """Boxes of live slots of other clusters."""
    fresh: bool = False
    """The placement found is untrusted: every movable member is staged anew, never built around where it
    is. When moving the members beside would add HARD findings to the board, or ``at`` is ``in_place``, the
    members are lifted and placed constructively in place. A member copper is attached to counts as frozen."""
    copper_in_frozen: bool = False
    """``frozen`` already holds the parts their copper holds, as the caller judges them (the runner leaves
    out a part it put onto copper itself): copper on a pad freezes no further part."""
    fences: tuple[FenceSpec, ...] = ()
    """Regions the members stay in when the cluster is built in place (beside the board: none)."""


@dataclass(frozen=True, slots=True)
class StageResult:
    poses: Mapping[int, tuple[int, int, int]]
    frame: tuple[int, int, int]
    local_key: Key
    local_by_rule: Mapping[str, tuple[int, int, float]]
    slot_box: Box | None
    body_box: Box
    fixed_rows: tuple[int, ...]
    time_capped: bool
    deterministic: bool
    at: str = "beside"
    notes: tuple[str, ...] = field(default=())
    out_of_budget: bool = False
    """A placer run of the stage stopped on its candidate budget (a retry with another seed may help)."""


def layout_lead_rot(lead_rot: int, mirror: str = "none", rot_deg: int = 0) -> int:
    """The rotation (millidegrees) the copy's lead starts at: the source lead's rotation after the mirror,
    plus ``rot_deg``. The turn lives here, not in ``layout_rel``: the arrangement is expressed about the
    lead's frame, so turning the lead turns the whole copy as one rigid body."""
    if mirror == "x":
        rot = (FULL_TURN_MDEG // 2 - lead_rot) % FULL_TURN_MDEG
    elif mirror == "y":
        rot = -lead_rot % FULL_TURN_MDEG
    else:
        rot = lead_rot % FULL_TURN_MDEG
    return (rot + rot_deg * 1000) % FULL_TURN_MDEG


def layout_rel(
    lead: int,
    poses: Mapping[int, tuple[int, int, int]],
    mirror: str = "none",
) -> dict[int, tuple[int, int, int]]:
    """The arrangement of ``poses`` (row to ``(x, y, rot)`` of a source cluster's members) as a body ``rel``
    about ``lead``: each member's offset from the lead origin when the lead is at rotation 0, and its
    rotation relative to the lead's. ``mirror`` ``x`` or ``y`` reflects the arrangement (a mirrored copy:
    ``mirror_pose``). A turn of the copy is the lead's start rotation (``layout_lead_rot``), never part of
    ``rel``. Integer arithmetic, exact in nm at quarter turns."""
    lf = poses[lead]
    if mirror == "none":
        return {r: pat.rel_of(lf, p) for r, p in poses.items()}
    relation = "mirror_x" if mirror == "x" else "mirror_y"
    rot = layout_lead_rot(lf[2], mirror)
    copy = (0, 0, rot)
    return {r: pat.rel_of(copy, pat.mirror_pose(relation, lf, copy, p)) for r, p in poses.items()}


class StageMemo:
    """Memo of stage and floor results of one set of runs, keyed by what the result is a function of
    (``stage_key``, ``floor_key``). A hit returns the very result a recompute gives; a result cut by the
    wall-clock stop is never stored."""

    def __init__(self, limit: int = 256) -> None:
        self._items: dict[str, StageResult] = {}
        self._floors: dict[str, tuple[Any, ...]] = {}
        self._limit = limit
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> StageResult | None:
        hit = self._items.get(key)
        if hit is None:
            self.misses += 1
        else:
            self.hits += 1
        return hit

    def put(self, key: str, res: StageResult) -> None:
        if res.time_capped or not res.deterministic:
            return
        if key not in self._items and len(self._items) >= self._limit:
            del self._items[next(iter(self._items))]  # oldest first: insertion order is deterministic
        self._items[key] = res

    def get_floor(self, key: str) -> tuple[Any, ...] | None:
        """The floor candidates (``body.Candidate``) stored under ``key``."""
        hit = self._floors.get(key)
        if hit is None:
            self.misses += 1
        else:
            self.hits += 1
        return hit

    def put_floor(self, key: str, cands: Sequence[Any]) -> None:
        if any(getattr(c, "time_capped", False) for c in cands):
            return
        if key not in self._floors and len(self._floors) >= self._limit:
            del self._floors[next(iter(self._floors))]
        self._floors[key] = tuple(cands)

    def __len__(self) -> int:
        return len(self._items) + len(self._floors)


def stage_key(cluster: str, step_seed: int, plan_hash: str, state_hash: str, req: StageRequest) -> str:
    """Key of a stage result: the cluster, the step seed, the plan, the board state the stage reads and the
    full request (members, child bodies, mode, budgets, frozen rows, fences)."""
    text = repr((cluster, int(step_seed), plan_hash, state_hash, req))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def floor_key(cluster: str, step_seed: int, plan_hash: str, state_hash: str, req: Any) -> str:
    """Key of a floor search (``body.body_candidates``): as ``stage_key``, over a ``BodyRequest``. Region
    polygons go in as their integer points (an array's repr may be shortened)."""

    def region(r: Any) -> Any:
        if r is None:
            return None
        return (r.id, None if r.rows is None else tuple(sorted(r.rows)),
                tuple((int(x), int(y)) for x, y in r.polygon.pts))  # fmt: skip

    rest = replace(req, region=None, regions=())
    text = repr((cluster, int(step_seed), plan_hash, state_hash, rest, region(req.region),
                 tuple(region(r) for r in req.regions)))  # fmt: skip
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sides(placement: Placement, rows: Any) -> dict[int, int]:
    return {int(r): int(placement.side[r]) for r in rows}


def _box_of(shapes: Shapes, placement: Placement, r: int) -> Box:
    b = shapes.both(
        r, int(placement.x[r]), int(placement.y[r]), int(placement.rot[r]), int(placement.side[r])
    )
    if b is None:
        x, y = int(placement.x[r]), int(placement.y[r])
        return (x - 500_000, y - 500_000, x + 500_000, y + 500_000)
    return b


def _slot_side(shapes: Shapes, placement: Placement, rows: list[int]) -> int:
    area = 0
    longest = 0
    for r in rows:
        b = _box_of(shapes, placement, r)
        w, h = b[2] - b[0], b[3] - b[1]
        area += w * h
        longest = max(longest, w, h)
    return max(math.isqrt(area), longest) + 2 * SLOT_GAP_NM


def _find_slot(
    static: BoardStatic,
    placement: Placement,
    shapes: Shapes,
    members: set[int],
    side: int,
    req: StageRequest,
) -> Box:
    if req.slot_origin_nm is not None:
        x0, y0 = req.slot_origin_nm
        return _checked((x0, y0, x0 + side, y0 + side))
    ob = outline_box(placement.outline)
    obstacles: list[Box] = list(req.other_slots)
    for r in range(len(static.footprints)):
        if r not in members:
            obstacles.append(_box_of(shapes, placement, r))
    step = side + SLOT_GAP_NM
    for d in SIDES:
        for k in range(4):
            reach = SLOT_GAP_NM + k * step
            span = (ob[3] - ob[1]) if d in "EW" else (ob[2] - ob[0])
            for j in range(max(1, -(-span // step)) + 3):
                off = j * step
                if d == "E":
                    box = (ob[2] + reach, ob[1] + off, ob[2] + reach + side, ob[1] + off + side)
                elif d == "W":
                    box = (ob[0] - reach - side, ob[1] + off, ob[0] - reach, ob[1] + off + side)
                elif d == "S":
                    box = (ob[0] + off, ob[3] + reach, ob[0] + off + side, ob[3] + reach + side)
                else:
                    box = (ob[0] + off, ob[1] - reach - side, ob[0] + off + side, ob[1] - reach)
                if not all(abs(v) < FRAME_LIMIT_NM for v in box):
                    continue
                grown = (
                    box[0] - SLOT_GAP_NM,
                    box[1] - SLOT_GAP_NM,
                    box[2] + SLOT_GAP_NM,
                    box[3] + SLOT_GAP_NM,
                )
                if not any(boxes_overlap(grown, o) for o in obstacles):
                    return box
    raise NoStagingSpace("no free area for the staging slot")


def _checked(box: Box) -> Box:
    if not all(abs(v) < FRAME_LIMIT_NM for v in box):
        raise NoStagingSpace("slot outside the coordinate limits")
    return box


def _shelf(
    shapes: Shapes,
    placement: Placement,
    units: list[tuple[list[int], dict[int, tuple[int, int, int]]]],
    slot: Box,
) -> dict[int, tuple[int, int, int]]:
    """Rigidly move each unit (rows with poses) into the slot, left to right, wrapping rows (shelf pack)."""
    out: dict[int, tuple[int, int, int]] = {}
    x = slot[0] + SLOT_GAP_NM
    y = slot[1] + SLOT_GAP_NM
    shelf_h = 0
    sides = {r: int(placement.side[r]) for u in units for r in u[0]}
    for rows, poses in units:
        b = body_box(shapes, sides, poses)
        w, h = b[2] - b[0], b[3] - b[1]
        if x + w > slot[2] - SLOT_GAP_NM and shelf_h:
            x = slot[0] + SLOT_GAP_NM
            y += shelf_h + SLOT_GAP_NM // 2
            shelf_h = 0
        dx, dy = x - b[0], y - b[1]
        for r in rows:
            p = poses[r]
            out[r] = (p[0] + dx, p[1] + dy, p[2])
        x += w + SLOT_GAP_NM // 2
        shelf_h = max(shelf_h, h)
    return out


def _run(
    sb_static: BoardStatic,
    sb_pl: Placement,
    routing: Routing,
    intent: dict[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    member_keys: list[str],
    held: tuple[str, ...],
    children: list[tuple[str, str, tuple[str, ...]]],
    tethers: tuple[tuple[str, int, int, int], ...],
    mode: Literal["improve", "scratch"],
    req: StageRequest,
    clock: Callable[[], float] | None,
    deadline: float | None,
    obj: Objective | None = None,
    fences: tuple[FenceSpec, ...] = (),
) -> tuple[Placement, Key, dict[str, tuple[int, int, float]], bool, bool, Objective]:
    """One placer run over the stage's frame and the cluster-local lint of its result. ``obj``: an
    objective of the same frame to run on (the stage's earlier run leaves one); one is built otherwise.
    Returns the objective too, at the result."""
    if obj is None:
        obj = Objective.create(sb_static, sb_pl, routing, intent, fab, ruleset, facts, PlaceConfig())
    cap = None
    if clock is not None and deadline is not None:
        cap = deadline - clock()
        if cap <= 0:
            goto_poses(obj, _poses_of(sb_pl))
            key, by_rule = local_lint(obj, member_keys)
            return sb_pl, key, by_rule, True, False, obj
    cfg = PlaceConfig(
        mode=mode,
        seed=req.seed,
        held=held,
        move_routed=req.copper_in_frozen,
        scope=tuple(member_keys),
        bodies=tuple(BodySpec(i, lead, mem) for i, lead, mem in children),
        tethers=tethers,
        max_candidates=max(req.budget, 1),
        legalise_max_candidates=min(2000, max(req.budget, 1)),
        time_cap_s=cap,
        drift_check="off",
        fences=fences,
    )
    res: PlaceResult = place(
        sb_static,
        sb_pl,
        routing,
        intent,
        fab,
        ruleset,
        facts,
        cfg,
        clock=clock if cap is not None else None,
        objective=obj,
    )
    key, by_rule = local_lint(obj, member_keys)  # the objective is at the result
    spent = any(st.stopped == "budget" for st in res.stages)
    return res.placement, key, by_rule, not res.deterministic, spent, obj


def _poses_of(pl: Placement) -> list[tuple[int, int, int, int]]:
    return [(int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i])) for i in range(pl.n)]


def lift_rows(pl: Placement, rows: Sequence[int], gap_nm: int = LIFT_GAP_NM) -> Placement:
    """``pl`` with ``rows`` moved rigidly beside the outline (east), their layout kept."""
    x0, _, x1, _ = outline_box(pl.outline)
    lo = min((int(pl.x[r]) for r in rows), default=x0)
    dx = x1 - lo + (x1 - x0) // 2 + gap_nm
    x = pl.x.copy()
    for r in rows:
        x[r] = int(pl.x[r]) + dx
    return Placement(x, pl.y.copy(), pl.rot.copy(), pl.side, pl.locked, pl.outline)


def _pose_at(pl: Placement, r: int) -> tuple[int, int, int]:
    return int(pl.x[r]), int(pl.y[r]), int(pl.rot[r])


def _on_board(pl: Placement, rows: Sequence[int]) -> bool:
    """Whether any of ``rows`` has its origin inside the outline (``flow.inputs.off_board_rows``' test)."""
    outer = pl.outline.outer
    return len(outer.pts) >= 3 and any(point_in((int(pl.x[r]), int(pl.y[r])), outer) >= 0 for r in rows)


def _gate_hard_at(obj: Objective, poses: Sequence[tuple[int, int, int, int]]) -> int:
    goto_poses(obj, poses)
    return obj.key()[0] + len(routed_hard(obj))


def _gate_hard(obj: Objective, pl: Placement) -> int:
    """The HARD count the step's gate sees at ``pl`` (the loop's HARD rules and those that need routing); the
    objective is left at ``pl``."""
    goto_poses(obj, _poses_of(pl))
    return obj.key()[0] + len(routed_hard(obj))


def _seat_off_board(
    static: BoardStatic,
    placement: Placement,
    fab: Mapping[str, Any],
    obj: Objective,
    req: StageRequest,
    movable: list[int],
) -> tuple[Placement, set[int]]:
    """Put the movable members that are wholly off the board next to the pinned seed, so that the build keeps
    them with it (an improve run only takes small steps, and a body whose lead cannot move never travels).
    Only for a cluster that is the seed's own: no child bodies, or just the one the seed leads (a wider block
    whose first child happens to be pinned is not crowded around it). A child body goes as one unit. Each unit
    takes the free site nearest the seed and, among the sites that near, the one with the shortest signal
    connections to the parts already seated. Returns the placement and the rows moved."""
    if req.children and [c.lead_row for c in req.children] != [req.seed_row]:
        return placement, set()
    shapes = Shapes(static)
    ob = outline_box(placement.outline)
    seed_box = _box_of(shapes, placement, req.seed_row)
    if not boxes_overlap(seed_box, ob):
        return placement, set()
    off = {r for r in movable if not boxes_overlap(_box_of(shapes, placement, r), ob)}
    if not off:
        return placement, set()
    units: list[list[int]] = []
    seen: set[int] = set()
    for c in sorted(req.children, key=lambda c: c.id):
        rows = [r for r in sorted(c.rows) if r in off]
        if rows:
            units.append(rows)
            seen.update(rows)
    units += [[r] for r in sorted(off - seen)]
    nets = {r: {p.net for p in static.footprints[r].pads if p.net} for r in {*movable, req.seed_row}}
    plane = _common_nets(static)
    links = {r: nets[r] - plane for r in nets}
    near: list[int] = [req.seed_row]
    x, y, rot = placement.x.copy(), placement.y.copy(), placement.rot.copy()

    def pins(r: int, pose: tuple[int, int, int], want: set[str]) -> list[tuple[str, int, int]]:
        return [
            (p.net, *point_to_board(p.at, pose[0], pose[1], pose[2], int(placement.side[r])))
            for p in static.footprints[r].pads
            if p.net is not None and p.net in want
        ]

    gap = dfa_base_gap(obj, fab)
    grid, _ = grid_of(static, obj.intent)
    step = max(grid, SEAT_STEP_NM)
    taken = [_box_of(shapes, placement, r) for r in range(placement.n) if r not in off]
    cx, cy = (seed_box[0] + seed_box[2]) // 2, (seed_box[1] + seed_box[3]) // 2
    reach = SEAT_REACH_NM // step
    ring = sorted(
        ((i, j) for i in range(-reach, reach + 1) for j in range(-reach, reach + 1)),
        key=lambda ij: (ij[0] * ij[0] + ij[1] * ij[1], ij[1], ij[0]),
    )
    moved: set[int] = set()
    # the units with the most connections to the seed go first
    units.sort(key=lambda u: (-len(set[str]().union(*(links[r] for r in u)) & links[req.seed_row]), u[0]))
    for unit in units:
        lead = unit[0]
        rel = make_rel(placement, lead, unit)
        want = set[str]().union(*(links[r] for r in unit))
        there: dict[str, list[tuple[int, int]]] = {}
        for r in near:
            for net, px, py in pins(r, (int(x[r]), int(y[r]), int(rot[r])), want):
                there.setdefault(net, []).append((px, py))
        turns: list[tuple[dict[int, tuple[int, int, int]], Box, list[tuple[str, int, int]]]] = []
        for q in range(4):
            poses = rigid_poses((0, 0, (int(placement.rot[lead]) + q * 90_000) % FULL_TURN_MDEG), rel)
            box = body_box(shapes, _sides(placement, unit), poses)
            turns.append((poses, box, [pin for r in unit for pin in pins(r, poses[r], want)]))
        best: tuple[int, int, int, int, int] | None = None  # connection length, ring order, turn, dx, dy
        first: int | None = None
        for order, (i, j) in enumerate(ring):
            dist = math.isqrt(i * i + j * j) * step
            if first is not None and dist > first + SEAT_MARGIN_NM:
                break
            for q, (_poses, box, mine) in enumerate(turns):
                dx = cx + i * step - (box[0] + box[2]) // 2
                dy = cy + j * step - (box[1] + box[3]) // 2
                at = (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)
                if at[0] < ob[0] + gap or at[1] < ob[1] + gap or at[2] > ob[2] - gap or at[3] > ob[3] - gap:
                    continue
                grown = (at[0] - gap, at[1] - gap, at[2] + gap, at[3] + gap)
                if any(boxes_overlap(grown, o) for o in taken):
                    continue
                first = dist if first is None else first
                length = sum(
                    min((abs(px + dx - tx) + abs(py + dy - ty) for tx, ty in there[net]), default=0)
                    for net, px, py in mine
                    if net in there
                )
                cand = (length, order, q, dx, dy)
                if best is None or cand < best:
                    best = cand
        if best is None:
            continue  # no free site in reach: it stays where it is for the placer run
        _, _, q, dx, dy = best
        for r, (px, py, pr) in turns[q][0].items():
            x[r], y[r], rot[r] = px + dx, py + dy, pr
        taken.append(
            body_box(shapes, _sides(placement, unit), {r: (int(x[r]), int(y[r]), int(rot[r])) for r in unit})
        )
        near += unit
        moved.update(unit)
    return Placement(x, y, rot, placement.side, placement.locked, placement.outline), moved


def _common_nets(static: BoardStatic) -> set[str]:
    """Nets with many parts (supplies): their pins say nothing about where one part should sit."""
    count: dict[str, int] = {}
    for fp in static.footprints:
        for net in {p.net for p in fp.pads if p.net}:
            count[net] = count.get(net, 0) + 1
    return {n for n, k in count.items() if k > SEAT_COMMON_NET}


def stage_cluster(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    req: StageRequest,
    *,
    clock: Callable[[], float] | None = None,
) -> StageResult:
    """Stage one cluster: its seed, loose members and child bodies (see the module docstring).

    ``beside``: the members are cut into a sub-board whose outline is a slot next to the board; frozen
    members stay where they are and are left out of the body. ``in_place``: the board is the frame, only the
    unfrozen members move, the rest of the board is scenery. ``auto``: in place when the seed cannot move
    (locked in KiCad or by intent, anchored, held, an edge tab), else beside."""
    fps = static.footprints
    members = sorted({*req.rows, req.seed_row, *(r for c in req.children for r in c.rows)})
    why = frozen_rows(static, placement, intent)
    frozen = {r for r in members if r in why or r in req.frozen or fps[r].edge_tab is not None}
    if req.fresh and not req.copper_in_frozen:
        # lifted fresh, a member would leave its copper: copper holds it where it is, as the placer's
        # routed_copper rule does in a build in place on a trusted placement
        frozen |= copper_attached(static, placement, routing) & set(members)
    seed_frozen = req.seed_row in frozen
    at = req.at
    if at == "auto":
        # a pinned seed: the cluster is built around it (offsets taken in a slot beside the board would put
        # the members that far from a seed that never goes there)
        at = "in_place" if seed_frozen else "beside"
    if req.time_cap_s is None:
        clock = None
    deadline = None if clock is None or req.time_cap_s is None else clock() + req.time_cap_s
    shapes = Shapes(static)
    notes: list[str] = []
    movable = [r for r in members if r not in frozen]
    child_rows = {r for c in req.children for r in c.rows}
    loose = [r for r in movable if r not in child_rows]
    if at == "in_place":
        keys = [fps[r].key for r in movable]
        children = _child_specs(fps, req.children, frozen)
        held = tuple(fps[r].key for r in sorted(req.frozen))
        mode: Literal["improve", "scratch"] = "improve"
        seated: set[int] = set()
        if req.fresh:  # lifted off the board, placed constructively: nothing kept from where they were
            obj = Objective.create(
                static, placement, routing, dict(intent), fab, ruleset, facts, PlaceConfig()
            )
            start_hard = obj.key()[0] + len(routed_hard(obj))
            pl0, mode = lift_rows(placement, movable), "scratch"
            notes.append("placed fresh in place")
            if seed_frozen:
                pl0, seated = _seat_off_board(static, pl0, fab, obj, req, movable)
                if seated == set(movable):
                    mode = "improve"
        else:
            pl0, obj, start_hard = _pre_pack(
                static, placement, routing, intent, fab, ruleset, facts, req, movable, frozen, notes
            )
            if seed_frozen:
                pl0, seated = _seat_off_board(static, pl0, fab, obj, req, movable)
        if seated:
            goto_poses(obj, _poses_of(pl0))
            notes.append(f"{len(seated)} parts seated next to the pinned seed")
        out, key, by_rule, capped, spent, obj = _run(
            static,
            pl0,
            routing,
            dict(intent),
            fab,
            ruleset,
            facts,
            keys,
            held,
            children,
            (),
            mode,
            req,
            clock,
            deadline,
            obj,
            req.fences,
        )
        if req.tether_permille > 0 and children and key[0] > 0:
            tethers = tuple(
                (
                    fps[r].key,
                    int(out.x[r]),
                    int(out.y[r]),
                    c.radius_nm.get(r, 0) * req.tether_permille // 1000,
                )
                for c in req.children
                for r in c.rows
                if r not in frozen
            )
            out2, key2, by2, cap2, spent2, _ = _run(
                static,
                out,
                routing,
                dict(intent),
                fab,
                ruleset,
                facts,
                keys,
                held,
                [],
                tethers,
                "improve",
                req,
                clock,
                deadline,
                obj,
                req.fences,
            )
            capped = capped or cap2
            spent = spent or spent2
            if key2 < key:
                out, key, by_rule = out2, key2, by2
        # gate-neutral: a stage in place never adds a HARD finding to the board (the step's HARD gate would
        # roll it back, again on every retry). Without the satellite packing, then not at all.
        if _gate_hard(obj, out) > start_hard and pl0 is not placement and not req.fresh:
            out_b, key_b, by_b, cap_b, spent_b, obj = _run(
                static, placement, routing, dict(intent), fab, ruleset, facts, keys, held, children, (),
                "improve", req, clock, deadline, obj, req.fences,
            )  # fmt: skip
            capped, spent = capped or cap_b, spent or spent_b
            # (a run cut by the deadline returns the start: that is "left as it is" below, not a build)
            if out_b is not placement and _gate_hard(obj, out_b) <= start_hard:
                out, key, by_rule = out_b, key_b, by_b
                notes.append("built in place without packing: the packing added HARD findings")
        if _gate_hard(obj, out) > start_hard:
            out = placement
            goto_poses(obj, _poses_of(out))
            key, by_rule = local_lint(obj, keys)
            notes.append("left as it is: building it in place adds HARD findings")
        poses = {r: (int(out.x[r]), int(out.y[r]), int(out.rot[r])) for r in members}
        bb = body_box(shapes, _sides(placement, members), poses)
        return StageResult(
            poses,
            poses[req.seed_row],
            key,
            by_rule,
            None,
            bb,
            tuple(sorted(frozen)),
            capped,
            not capped,
            "in_place",
            tuple(notes),
            spent,
        )
    # beside
    body_rows = [r for r in members if r not in frozen]
    if req.fresh and _on_board(placement, body_rows):  # stage beside only when the board keeps its HARD count
        res = stage_cluster(
            static, placement, routing, intent, fab, ruleset, facts, replace(req, fresh=False, at="beside"),
            clock=clock,
        )  # fmt: skip
        obj = Objective.create(static, placement, routing, dict(intent), fab, ruleset, facts, PlaceConfig())
        start_hard = obj.key()[0] + len(routed_hard(obj))
        moved = [(r, *res.poses[r], int(placement.side[r])) for r in sorted(res.poses)]
        at_slot = [obj.pose(i) for i in range(obj.n)]
        for r, x, y, rot, side in moved:
            at_slot[r] = (x, y, rot, side)
        if _gate_hard_at(obj, at_slot) <= start_hard:
            return res
        return stage_cluster(
            static, placement, routing, intent, fab, ruleset, facts, replace(req, at="in_place"), clock=clock
        )  # fmt: skip
    if frozen:
        notes.append("frozen members left out of the body: " + ", ".join(fps[r].ref for r in sorted(frozen)))
    if not body_rows:
        raise NoStagingSpace("every member is frozen")
    side = _slot_side(shapes, placement, body_rows)
    best: tuple[Key, Placement, dict[str, tuple[int, int, float]], Box, SubBoard, bool, bool] | None = None
    for _step in range(GROW_STEPS + 1):
        slot = _find_slot(static, placement, shapes, set(members), side, req)
        # start poses: child bodies keep their relative layout, loose parts keep theirs; all go to the slot
        units: list[tuple[list[int], dict[int, tuple[int, int, int]]]] = []
        for c in sorted(req.children, key=lambda c: c.id):
            lead = (
                int(placement.x[c.lead_row]),
                int(placement.y[c.lead_row]),
                int(placement.rot[c.lead_row]),
            )
            rows_c = [r for r in sorted(c.rows) if r not in frozen]
            rp = rigid_poses(lead, {r: c.rel[r] for r in rows_c})
            if rows_c:  # a child whose rows are all frozen adds nothing to the slot
                units.append((rows_c, rp))
        for r in loose:
            units.append(([r], {r: (int(placement.x[r]), int(placement.y[r]), int(placement.rot[r]))}))
        units.sort(key=lambda u: (-(len(u[0])), u[0][0]))
        start = _shelf(shapes, placement, units, slot) if req.children else {}
        sb = sub_board(static, placement, facts, body_rows, slot, poses=start or None, strict=False)
        keys = [fps[r].key for r in body_rows]
        children = _child_specs(fps, req.children, frozen)
        mode: Literal["improve", "scratch"] = "improve" if req.children else "scratch"
        isub = strip_frozen_intent(intent)
        out, key, by_rule, capped, spent, sobj = _run(
            sb.static,
            sb.placement,
            sb.routing,
            isub,
            fab,
            ruleset,
            sb.facts,
            keys,
            (),
            children,
            (),
            mode,
            req,
            clock,
            deadline,
        )
        if req.tether_permille > 0 and children and key[0] > 0:
            tethers = tuple(
                (fps[r].key, int(out.x[sb.sub_row(r)]), int(out.y[sb.sub_row(r)]),
                 c.radius_nm.get(r, 0) * req.tether_permille // 1000)
                for c in req.children
                for r in c.rows
                if r not in frozen
            )  # fmt: skip
            out2, key2, by2, cap2, spent2, _ = _run(
                sb.static,
                out,
                sb.routing,
                isub,
                fab,
                ruleset,
                sb.facts,
                keys,
                (),
                [],
                tethers,
                "improve",
                req,
                clock,
                deadline,
                sobj,
            )
            capped = capped or cap2
            spent = spent or spent2
            if key2 < key:
                out, key, by_rule = out2, key2, by2
        if best is None or key < best[0]:
            best = (key, out, by_rule, slot, sb, capped, spent)
        if "HARD-OUTLINE" not in by_rule or req.slot_origin_nm is not None:
            break
        if clock is not None and deadline is not None and clock() >= deadline:
            break
        side = side * GROW[0] // GROW[1]
        notes.append("slot grown after a HARD-OUTLINE finding")
    assert best is not None
    if req.slot_origin_nm is None and best[0][0] == 0 and any(k.startswith("PROX-") for k in best[2]):
        # the slot is sized by area, so the packing can end with the main part against its wall and no room
        # for a part at the pins on that side: improve once more with free room all round
        key0, out, by0, slot0, sb0, capped0, spent0 = best
        at = {r: _pose_at(out, sb0.sub_row(r)) for r in body_rows}
        b = body_box(shapes, _sides(placement, body_rows), at)
        w, h = b[2] - b[0], b[3] - b[1]
        room: Box | None = None
        try:
            room = _find_slot(
                static, placement, shapes, set(members), max(w, h) + 2 * (ROOM_NM + SLOT_GAP_NM), req
            )
        except NoStagingSpace:
            pass
        if room is not None:
            grid = grid_of(static, intent)[0]
            dx = ((room[0] + room[2] - w) // 2 - b[0]) // grid * grid
            dy = ((room[1] + room[3] - h) // 2 - b[1]) // grid * grid
            start = {r: (x + dx, y + dy, rot) for r, (x, y, rot) in at.items()}
            sb = sub_board(static, placement, facts, body_rows, room, poses=start, strict=False)
            out1, key1, by1, capped1, spent1, _ = _run(
                sb.static, sb.placement, sb.routing, strip_frozen_intent(intent), fab, ruleset, sb.facts,
                [fps[r].key for r in body_rows], (), _child_specs(fps, req.children, frozen), (), "improve",
                req, clock, deadline,
            )  # fmt: skip
            if key1 < key0:
                best = (key1, out1, by1, room, sb, capped0 or capped1, spent1)
                notes.append("improved with room around it")
            elif capped1:
                best = (
                    key0,
                    out,
                    by0,
                    slot0,
                    sb0,
                    True,
                    spent0,
                )  # cut by the clock: another run may do better
    key, out, by_rule, slot, sb, capped, spent = best
    poses: dict[int, tuple[int, int, int]] = {}
    for r in members:
        if r in frozen:
            poses[r] = (int(placement.x[r]), int(placement.y[r]), int(placement.rot[r]))
        else:
            i = sb.sub_row(r)
            poses[r] = (int(out.x[i]), int(out.y[i]), int(out.rot[i]))
    bb = body_box(shapes, _sides(placement, body_rows), {r: poses[r] for r in body_rows})
    return StageResult(
        poses, poses[req.seed_row] if req.seed_row in poses else poses[body_rows[0]], key, by_rule, slot, bb,
        tuple(sorted(frozen)), capped, not capped, "beside", tuple(notes), spent,
    )  # fmt: skip


def _child_specs(
    fps: Any, children: tuple[ChildBody, ...], frozen: set[int]
) -> list[tuple[str, str, tuple[str, ...]]]:
    """Rigid bodies of the children's movable rows: a child with every row frozen is no body (its rows stay
    where they are); a child whose lead is frozen moves with its first movable row as lead."""
    out: list[tuple[str, str, tuple[str, ...]]] = []
    for c in children:
        rows = [r for r in sorted(c.rows) if r not in frozen]
        if not rows:
            continue
        lead = c.lead_row if c.lead_row in rows else rows[0]
        out.append((c.id, fps[lead].key, tuple(fps[r].key for r in rows)))
    return out


def _pre_pack(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    req: StageRequest,
    movable: list[int],
    frozen: set[int],
    notes: list[str],
) -> tuple[Placement, Objective, int]:
    """In place the seed may be frozen, which makes the placer skip packing: put each tied satellite next
    to the seed (first free side, as the scratch packer does) so the improve run starts from a sane layout.
    Returns the objective too, at the result, and the gate's HARD count of ``placement``."""
    from copperlint.solver.place.constraints import build_constraints
    from copperlint.solver.place.explain import Recorder
    from copperlint.solver.place.groups import derive
    from copperlint.solver.place.initial import pack_groups
    from copperlint.solver.place.moves import Mover

    cfg = PlaceConfig(
        scope=tuple(static.footprints[r].key for r in movable),
        held=tuple(static.footprints[r].key for r in sorted(req.frozen)),
        move_routed=req.copper_in_frozen,
        drift_check="off",
        fences=req.fences,
    )
    cons = build_constraints(static, placement, routing, dict(intent), facts, cfg)
    obj = Objective.create(static, placement, routing, dict(intent), fab, ruleset, facts, cfg)
    start_hard = obj.key()[0] + len(routed_hard(obj))
    groups, _ = derive(static, facts, cons, [obj.pose(i) for i in range(obj.n)], 0, anywhere=True)
    mine = [g for g in groups if g.lead in req.rows or g.lead == req.seed_row]
    if not mine:
        return placement, obj, start_hard
    # pack_groups skips a frozen lead; a frozen seed is the very case here, so pack against a scratch
    # constraint set in which the lead counts as free and only the satellites move
    free = _unfreeze_leads(cons, [g.lead for g in mine])
    mover = Mover(obj, free, Shapes(static), mine)
    rec = Recorder(static, cfg, None, 0.0)
    rec.attach(obj)
    n = pack_groups(obj, free, mover, [g for g in mine if g.kind != "body"], rec)
    if n:
        notes.append(f"{n} satellites packed next to the seed")
        return obj.current_placement(), obj, start_hard
    return placement, obj, start_hard


def _unfreeze_leads(cons: Any, leads: list[int]) -> Any:
    from dataclasses import replace

    reasons = list(cons.reasons)
    for lead in leads:
        reasons[lead] = ()
    return replace(cons, reasons=tuple(reasons))
