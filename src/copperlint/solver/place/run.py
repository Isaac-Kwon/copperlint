"""Stage orchestration: anchor snap, constructive start, legalise, anneal (opt-in), greedy polish."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.builtin.hard_anchor import Anchor
from copperlint.rules.registry import RuleSet
from copperlint.solver.evaluate import HardFindings
from copperlint.solver.place.anneal import _better, anneal  # pyright: ignore[reportPrivateUsage]
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.constraints import Constraints, build_constraints, on_edge
from copperlint.solver.place.edge_tabs import off_edge_rows, tab_site
from copperlint.solver.place.evaluator import Key, Pose
from copperlint.solver.place.explain import Recorder, StageRecord
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.groups import Group, derive
from copperlint.solver.place.initial import initial_stage
from copperlint.solver.place.legalise import fence_strays, legalise
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.polish import Polisher, tolerance
from copperlint.solver.place.route_score import RouteScore, route_score
from copperlint.solver.rng import Rng

FROZEN_BY_USER = ("locked", "intent_lock", "held")


@dataclass(slots=True)
class PlaceResult:
    """What a run produced. Keys exclude rules that need routing (the caller's full lint reports them)."""

    placement: Placement
    start: Placement
    constraints: Constraints
    groups: tuple[Group, ...]
    group_notes: tuple[str, ...]
    stages: list[StageRecord]
    recorder: Recorder
    key_before: Key
    key_after: Key
    unplaceable: list[tuple[int, str]]
    snapped_anchors: tuple[int, ...]
    anchor_notes: list[str]
    side_proposals: list[tuple[int, float]]
    skipped_rules: dict[str, str]
    frozen_cost_rules: tuple[str, ...]
    deterministic: bool
    moved: tuple[int, ...] = field(default=())
    packed: tuple[int, ...] = field(default=())
    """Rows of the groups a scratch run packed (movable members only): what ``lock_packed_groups`` locks."""
    notes: tuple[str, ...] = ()
    """Why the run fell back to earlier poses or moved nothing, in plain words (empty otherwise)."""
    route_score: RouteScore | None = None
    """Set only with ``config.route_score``, and not on a run that was capped or cancelled."""


def _into_span(
    cons: Constraints, shapes: Shapes, a: Anchor, ob: Box, x: int, y: int, rot: int, side: int
) -> tuple[int, int]:
    """``(x, y)`` moved along the anchor's edge so that the courtyard lies within the edge's span (centred
    when it is longer than the edge); unchanged when it does already."""
    assert a.row is not None
    box = shapes.mount_box(a.row, x, y, rot, side)
    if box is None:
        return x, y
    k = 0 if a.edge in ("N", "S") else 1
    under, over = ob[k] - box[k], box[k + 2] - ob[k + 2]
    if under <= 0 and over <= 0:
        return x, y
    v = x if k == 0 else y
    snap, ceil, floor = (
        (cons.snap_x, cons.ceil_x, cons.floor_x) if k == 0 else (cons.snap_y, cons.ceil_y, cons.floor_y)
    )
    if box[k + 2] - box[k] > ob[k + 2] - ob[k]:
        v = snap(v + (under - over) // 2)
    elif under > 0:
        v = ceil(v + under)
    else:
        v = floor(v - over)
    return (v, y) if k == 0 else (x, v)


def snap_anchors(
    obj: Objective, cons: Constraints, shapes: Shapes, rec: Recorder
) -> tuple[list[int], list[str]]:
    """Stage 0: move each anchored part (not frozen by lock, intent lock or hold) onto its anchor."""
    done: list[int] = []
    notes: list[str] = []
    ob = outline_box(obj.base.outline)
    for a in cons.anchors:
        r = a.row
        assert r is not None
        ref = obj.static.footprints[r].ref
        if "out_of_scope" in cons.reasons[r]:
            continue
        if any(why in FROZEN_BY_USER for why in cons.reasons[r]):
            notes.append(f"{ref}: anchor {a.entry} not applied, part is locked or held")
            continue
        x, y, rot, side = obj.pose(r)
        if a.side is not None and side != a.side:
            notes.append(f"{ref}: anchor {a.entry} needs the other side; side changes are proposals")
        if a.rot is not None:
            rot = a.rot
        if a.at is not None:
            x, y = a.at
        if a.edge is not None:
            x, y = on_edge(shapes, a, ob, x, y, rot, side)
            if a.at is None:
                x, y = _into_span(cons, shapes, a, ob, x, y, rot, side)
        if (x, y, rot) == obj.pose(r)[:3]:
            continue
        from copperlint.rules.base import Move

        mv = Move((r,), (x,), (y,), (rot,), (side,))
        rec.commit(obj, "anchor", mv, obj.evaluate(mv, exact=False))
        done.append(r)
    return done, notes


def snap_edge_tabs(obj: Objective, cons: Constraints, rec: Recorder) -> tuple[list[int], list[str]]:
    """Stage 0: put each edge tab that is off the edge onto the nearest straight board edge (not for parts
    frozen by lock, intent lock or hold, nor for anchored parts: the anchor places those)."""
    done: list[int] = []
    notes: list[str] = []
    fps = obj.static.footprints
    outline = obj.base.outline
    poses = [obj.pose(i) for i in range(obj.n)]
    for r in off_edge_rows(fps, outline, poses):
        ref = fps[r].ref
        if "out_of_scope" in cons.reasons[r]:
            continue
        if any(why in FROZEN_BY_USER for why in cons.reasons[r]):
            notes.append(f"{ref}: edge tab is off the board edge; not moved, part is locked or held")
            continue
        if "anchor" in cons.reasons[r] or r in cons.slide:
            continue
        x, y, rot, side = obj.pose(r)
        site = tab_site(fps[r], outline, x, y, rot, side)
        if site is None:
            notes.append(f"{ref}: no straight board edge is long enough for its edge tab")
            continue
        from copperlint.rules.base import Move

        mv = Move((r,), (site[0],), (site[1],), (site[2],), (side,))
        rec.commit(obj, "anchor", mv, obj.evaluate(mv, exact=False))
        done.append(r)
    return done, notes


def spread_on_edges(
    obj: Objective, cons: Constraints, shapes: Shapes, rec: Recorder
) -> tuple[list[int], list[str]]:
    """Move edge-anchored parts without a position (``Constraints.slide``) along their edge until their
    courtyard boxes are clear of the frozen parts, the edge tabs and each other: each to the nearest free
    place on the edge, the longest part first. A part clear at its turn stays; one with no free place stays
    too, with a note."""
    ob = outline_box(obj.base.outline)
    fps = obj.static.footprints

    def box(r: int) -> Box | None:
        return shapes.both(r, *obj.pose(r))

    entry = {a.row: a.entry for a in cons.anchors}
    size: dict[int, int] = {}
    for r, (axis, _value) in cons.slide.items():
        b = box(r)
        if b is not None and "out_of_scope" not in cons.reasons[r]:
            size[r] = b[3 - axis] - b[1 - axis]
    taken: list[Box] = []
    for r in range(obj.n):
        if r in size or not (cons.reasons[r] or r in cons.slide or fps[r].edge_tab is not None):
            continue
        b = box(r)
        if b is not None:
            taken.append(b)
    done: list[int] = []
    notes: list[str] = []
    for r in sorted(size, key=lambda q: (-size[q], q)):
        b = box(r)
        assert b is not None
        near = [t for t in taken if _across(b, t, cons.slide[r][0])]
        if any(boxes_overlap(b, t) for t in near):
            k = 1 - cons.slide[r][0]  # the axis along the edge
            x, y, rot, side = obj.pose(r)
            v = (x, y)[k]
            ceil, floor = (cons.ceil_x, cons.floor_x) if k == 0 else (cons.ceil_y, cons.floor_y)
            tries = [ceil(v + ob[k] - b[k]), floor(v + ob[k + 2] - b[k + 2])]
            for t in near:
                tries += [ceil(v + t[k + 2] - b[k]), floor(v + t[k] - b[k + 2])]
            free: list[tuple[int, int]] = []
            for u in tries:
                lo, hi = b[k] + u - v, b[k + 2] + u - v
                if lo >= ob[k] and hi <= ob[k + 2] and all(hi <= t[k] or lo >= t[k + 2] for t in near):
                    free.append((abs(u - v), u))
            if free:
                from copperlint.rules.base import Move

                u = min(free)[1]
                x, y = (u, y) if k == 0 else (x, u)
                mv = Move((r,), (x,), (y,), (rot,), (side,))
                rec.commit(obj, "anchor", mv, obj.evaluate(mv, exact=False))
                done.append(r)
                b = box(r)
                assert b is not None
            else:
                notes.append(f"{fps[r].ref}: anchor {entry.get(r, '')} leaves no free place on its edge")
        taken.append(b)
    return done, notes


def _across(a: Box, b: Box, axis: int) -> bool:
    """Whether two boxes share a stretch of ``axis``."""
    return a[axis] < b[axis + 2] and a[axis + 2] > b[axis]


def snap_sites(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    config: PlaceConfig,
) -> tuple[dict[int, tuple[int, int, int]], list[str]]:
    """Stage 0 alone: the poses that put anchored parts on their anchors and edge tabs on the board edge
    (rows frozen by lock, intent lock, hold or scope are left alone), and the notes of what was not done.
    Parts whose anchor names only an edge are spread along it (``spread_on_edges``), as the caller keeps them
    where this puts them; ``place`` slides them in its later stages instead."""
    cons = build_constraints(static, placement, routing, intent, facts, config)
    obj = Objective.create(static, placement, routing, intent, fab, ruleset, facts, config)
    rec = Recorder(static, config, None, 0.0)
    rec.attach(obj)
    rec.begin("anchor_snap", obj)
    shapes = Shapes(static)
    snapped, notes = snap_anchors(obj, cons, shapes, rec)
    tabbed, tab_notes = snap_edge_tabs(obj, cons, rec)
    spread, spread_notes = spread_on_edges(obj, cons, shapes, rec)
    out = {r: obj.pose(r)[:3] for r in sorted({*snapped, *tabbed, *spread})}
    return out, notes + tab_notes + spread_notes


def _neighbours(static: BoardStatic, rows: set[int], plane: set[str]) -> set[int]:
    nets: set[str] = set()
    for r in rows:
        nets.update(p.net for p in static.footprints[r].pads if p.net is not None and p.net not in plane)
    out = set(rows)
    for i, fp in enumerate(static.footprints):
        if any(p.net in nets for p in fp.pads):
            out.add(i)
    return out


def place(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    config: PlaceConfig,
    *,
    clock: Callable[[], float] | None = None,
    started: float | None = None,
    cancel: Callable[[], bool] | None = None,
    on_recorder: Callable[[Recorder], None] | None = None,
    objective: Objective | None = None,
) -> PlaceResult:
    """Run the stages for ``config.mode`` and return the incumbent placement.

    ``started`` is the clock reading the time cap counts from (default: now, after the set-up below has
    not yet run, so loading the constraints and the objective is inside the cap). With a cap the run stops
    at the next poll after it: a poll is at most ``STOP_POLL`` enumerated sites or one stage step, so the
    run ends within about a second of the cap, plus the stage-end bookkeeping. A capped run skips the
    full-evaluation drift check (it is the single biggest post-cap cost) and is not deterministic.

    ``cancel`` is polled at every budget check; once it returns True the run winds down at the next check
    (``result.recorder.cancelled``) and the caller drops the result. ``on_recorder`` receives the recorder as
    soon as it exists, so a caller on another thread can read ``recorder.progress()``.

    ``objective``: run on this objective (for the same board, rules and inputs) instead of building one;
    it is first brought to ``placement`` and its config becomes ``config``. Moves are then made
    incrementally, also the return to an earlier incumbent, so its key keeps the soft cost within float
    rounding of a fresh one, and the objective is left at the result. A caller that runs many scoped
    settles on a large board saves a full build per run."""
    if config.allow_side:
        raise NotImplementedError("side changes are proposals only; allow_side is not supported yet")
    t_start = started if started is not None else (clock() if clock else 0.0)
    cons = build_constraints(static, placement, routing, intent, facts, config)
    restore: Callable[[Sequence[Pose]], None] | None = None
    if objective is None:
        obj = Objective.create(static, placement, routing, intent, fab, ruleset, facts, config)
    else:
        obj = objective
        # the same board, and the same rules priced lazily (they are fixed when the objective is built)
        assert obj.static is static, "objective built for another board"
        assert obj.deferred_ids == frozenset(config.deferred), "objective built with other deferred rules"
        obj.config = config
        start = [
            (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i]))
            for i in range(placement.n)
        ]
        goto_poses(obj, start)
        restore = partial(goto_poses, obj)
    shapes = Shapes(static)
    limit = mm_to_nm(obj.param("PROX-DECAP", "max_distance_mm", 2.0))
    groups, notes = derive(
        static, facts, cons, [obj.pose(i) for i in range(obj.n)], limit, anywhere=config.mode == "scratch"
    )
    mover = Mover(obj, cons, shapes, groups)
    rec = Recorder(static, config, clock, t_start)
    rec.cancel = cancel
    if on_recorder is not None:
        on_recorder(rec)
    rec.attach(obj)
    try:
        out = run_stages(obj, cons, shapes, groups, mover, rec, facts, restore=restore)
    finally:
        if objective is not None:
            obj.on_jump = None  # the recorder of this run stops listening to a caller's objective
    result = obj.current_placement()
    key_after = obj.key()
    moved = tuple(i for i in range(obj.n) if obj.pose(i) != out.start_poses[i])
    score = None
    if config.route_score and not rec.halted():
        score = route_score(static, result, routing, intent, fab, facts, config)
    return PlaceResult(
        result,
        placement,
        cons,
        groups,
        notes,
        rec.records,
        rec,
        out.key_before,
        key_after,
        out.unplaceable,
        tuple(out.snapped),
        out.anchor_notes,
        _side_proposals(obj, cons) if "SIDE" in obj.rule_ids else [],
        dict(obj.skipped),
        tuple(obj.frozen_cost),
        not rec.time_capped,
        moved,
        tuple(
            sorted({r for g in groups if config.mode == "scratch" for r in g.members if not cons.frozen(r)})
        ),
        tuple(out.notes),
        score,
    )


@dataclass(slots=True)
class StagesOut:
    """What ``run_stages`` leaves besides the objective's poses."""

    start_poses: tuple[Pose, ...]
    key_before: Key
    unplaceable: list[tuple[int, str]]
    snapped: list[int]
    anchor_notes: list[str]
    notes: list[str] = field(default_factory=lambda: [])


def _score(key: Key) -> str:
    return f"HARD {key[0]}, placement SOFT {key[2]:.2f}"


def goto_poses(obj: Objective, poses: Sequence[Pose]) -> None:
    """Bring the objective to ``poses`` by one move of the rows that differ (incremental: the rule states
    are advanced, not rebuilt). The running key then equals that of a fresh objective at ``poses`` (HARD
    exactly, the soft cost within float rounding)."""
    from copperlint.rules.base import Move

    rows = tuple(i for i in range(obj.n) if obj.pose(i) != poses[i])
    if rows:
        mv = Move(
            rows,
            tuple(poses[r][0] for r in rows),
            tuple(poses[r][1] for r in rows),
            tuple(poses[r][2] for r in rows),
            tuple(poses[r][3] for r in rows),
        )
        obj.apply(mv)


def run_stages(
    obj: Objective,
    cons: Constraints,
    shapes: Shapes,
    groups: Sequence[Group],
    mover: Mover,
    rec: Recorder,
    facts: Mapping[str, Any],
    *,
    restore: Callable[[Sequence[Pose]], None] | None = None,
) -> StagesOut:
    """The stages of ``obj.config.mode`` on an objective that is set up already (``place`` builds one per
    run; a caller that settles several candidates on one board shares one). Leaves the incumbent in ``obj``.
    ``restore`` brings the objective back to the incumbent's poses (default ``obj.set_poses``, a rebuild)."""
    config = obj.config
    static = obj.static
    rng = Rng(config.seed)
    start_poses: tuple[Pose, ...] = obj.snapshot()
    key_before = obj.key()
    inc_key, inc_shape, inc_poses = key_before, obj.shape(), start_poses
    # rows outside their fence rank before the key: a start that leaves a part outside its region is never
    # the incumbent once a stage has brought it in
    inc_strays = len(fence_strays(obj, cons))

    def better(strays: int, key: Key, shape: float, ref_strays: int, ref: Key, ref_shape: float) -> bool:
        if strays != ref_strays:
            return strays < ref_strays
        return _better(key, shape, ref, ref_shape)

    unplaceable: list[tuple[int, str]] = []
    touched: set[int] = set()
    snapped: list[int] = []
    anchor_notes: list[str] = []
    mode = config.mode
    notes: list[str] = []

    def close(stopped: str = "converged") -> None:
        nonlocal inc_key, inc_shape, inc_poses, inc_strays
        name = rec.current.name if rec.current else ""
        if rec.halted():
            obj.refresh_deferred()  # past the cap or cancelled: no full re-evaluation
        elif config.drift_check == "stage" or (config.drift_check == "final" and name == "polish"):
            obj.check_drift(name)
        else:
            obj.refresh_deferred()
        rec.end(obj, stopped)
        key, shape, strays = obj.key(), obj.shape(), len(fence_strays(obj, cons))
        if better(strays, key, shape, inc_strays, inc_key, inc_shape):
            inc_key, inc_shape, inc_poses, inc_strays = key, shape, obj.snapshot(), strays

    def moved_since(before: tuple[Pose, ...]) -> set[int]:
        return {i for i in range(obj.n) if obj.pose(i) != before[i]}

    # stage 0 (also in improve mode when an edge tab is off the edge: no later stage moves a tab part)
    tabs_off = bool(off_edge_rows(static.footprints, obj.base.outline, [obj.pose(i) for i in range(obj.n)]))
    if mode in ("readjust", "scratch") or config.snap_anchors or tabs_off:
        before = obj.snapshot()
        rec.begin("anchor_snap", obj)
        snapped, anchor_notes = snap_anchors(obj, cons, shapes, rec)
        tabbed, tab_notes = snap_edge_tabs(obj, cons, rec)
        snapped, anchor_notes = snapped + tabbed, anchor_notes + tab_notes
        close()
        touched |= moved_since(before)
    else:
        rec.skipped("anchor_snap", obj)
    # stage 1
    if mode == "scratch":
        before = obj.snapshot()
        before_key = obj.key()
        rec.begin("initial", obj, int(config.max_candidates * config.initial_share))
        initial_stage(obj, cons, shapes, mover, groups, facts, rec)
        if obj.key()[:2] > before_key[:2]:
            notes.append(
                f"the constructive start was undone: it gave {_score(obj.key())} "
                f"against {_score(before_key)} before it"
            )
            obj.set_poses(before)
            rec.records[-1].status = "rejected"
        close()
        touched |= moved_since(before)
    else:
        rec.skipped("initial", obj)
    # stage 2
    if mode in ("readjust", "scratch") or obj.key()[0] > 0 or fence_strays(obj, cons):
        before = obj.snapshot()
        rec.begin("legalise", obj)
        res = legalise(obj, cons, shapes, rec)
        unplaceable = res.unplaceable
        close(rec.stop_reason() if rec.exhausted else "converged")
        touched |= moved_since(before)
    else:
        rec.skipped("legalise", obj)
    # stage 3
    if config.anneal and mode != "readjust":
        rec.begin("anneal", obj)
        why = anneal(obj, cons, mover, groups, rec, rng)
        close(why)
    else:
        rec.skipped("anneal", obj)
    # stage 4
    plane = {str(n["name"]) for n in facts.get("nets", ()) if n.get("plane_net")}
    rows = _neighbours(static, touched, plane) if mode == "readjust" else None
    rec.begin("polish", obj)
    why = Polisher(obj, cons, shapes, mover, groups, rec, rows=rows).run()
    close(why)
    # incumbent
    if better(inc_strays, inc_key, inc_shape, len(fence_strays(obj, cons)), obj.key(), obj.shape()):
        what = "the input positions" if inc_poses == start_poses else "the poses of an earlier stage"
        notes.append(f"kept {what} ({_score(inc_key)}): the {mode} result scored worse ({_score(obj.key())})")
        (restore or obj.set_poses)(inc_poses)
    if rec.exhausted:
        why = {"budget": "the candidate budget was used up", "time_cap": "the time cap was reached"}
        notes.append(f"the search stopped early: {why.get(rec.stop_reason(), 'the run was cancelled')}")
    if obj.snapshot() == start_poses:
        if not any(cons.movable(r) for r in range(obj.n)):
            notes.append("nothing moved: every part is frozen (locked, held, anchored or out of scope)")
        elif not notes:
            notes.append("nothing moved: no stage found a pose that scores better than the input")
    if unplaceable:
        # the polish may have freed a part the legaliser gave up on: only parts still at fault are reported
        left = {key for _rule, ids, _m in HardFindings(obj).findings() for key in ids}
        strays = set(fence_strays(obj, cons))
        unplaceable = [(r, why) for r, why in unplaceable if static.footprints[r].key in left or r in strays]
    return StagesOut(start_poses, key_before, unplaceable, snapped, anchor_notes, notes)


def _side_proposals(obj: Objective, cons: Constraints) -> list[tuple[int, float]]:
    """Rows whose side flip alone would not raise HARD and lowers the soft cost (evaluated, not applied)."""
    from copperlint.rules.base import Move

    out: list[tuple[int, float]] = []
    tau = tolerance(obj.soft)
    for r in range(obj.n):
        if not cons.movable(r):
            continue
        x, y, rot, side = obj.pose(r)
        ev = obj.evaluate(Move((r,), (x,), (y,), (rot,), (1 - side,)), forbid_hard_increase=True, exact=False)
        if not ev.rejected and ev.hard <= (0, 0) and ev.dsoft < -tau:
            out.append((r, -ev.dsoft))
    return out
