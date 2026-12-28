"""The assembly runner: a state machine over a ``Backend`` (plan file, board snapshot, one commit per step).

The engine walks the plan (``intent.assembly``), prepares one step at a time with the pure solver pieces
(``solver.assemble``), turns it into a small *card*, applies an answer through the backend as one undoable
commit and records the result in the plan's ``progress`` (outside ``plan_hash``). It imports no KiCad, network
or file module: every read and write goes through the ``Backend`` protocol (the daemon adapter in
``daemon/assembly.py``, the offline CLI, the tests).

Phases, in order: ``anchor`` (put anchored parts on their anchors and edge tabs on the board edge, as the
whole-board placer's first stage does), ``stage`` / ``floor`` per cluster, ``compact`` (whole placed
bodies move toward the board's parts), ``fill`` (loose parts) and
``refine`` (the placer in improve mode over every part that is not locked or held, untethered).

Step ids: ``<an|st|fl|co|fi|re|ha>:<cluster id or "loose">:<attempt>``. The seed of a step is derived from
the plan seed and its id only, so a step does not depend on other steps.

Regions bind: a cluster's region (its own, else the nearest ancestor's) holds the courtyard of every part
under it. The floor tries only sites where every member lies in its region; the anchor step puts an edge
connector on the edge inside its region; a build in place around a fixed seed, the floor's settle, the fill
and the refine fence each part in its region (a search restriction like a tether, no score term, I-9). An
edge part counts only with what of it lies on the board. A part that finds no room in its region stays where
it is and the step says so (the fill waits for a person); ``summary`` lists the parts outside their regions.

Copper holds: a part with a track or arc end, or a via, of its own net on one of its pads (on the pad's
layer; the placer's ``routed_copper`` rule) is never moved by any step, as a locked part is not; the card
(``copper_held``) and the summary name them. Stray or other-net copper under a pad holds nothing, so a step
that places a part over it does not freeze the part. Nor does copper of its own net that a step put the part
onto: each commit records, per part it moved onto copper, the pose and the tracks, arcs and vias on its pads
(``progress.on_copper``); while the part stands there and no other copper reaches its pads, that copper does
not hold it. A track a person draws to its pad later, or a move by hand, holds it again. When copper holds
every part with a net that is not locked, held or mechanical, the run has nothing to move: the card is
``blocked: copper`` with a note and ``auto`` stops with ``copper``. To let the run move such a part, remove
its tracks and vias first.

Work budgets: every search stops on a count of candidates (the plan's ``split.stage_budget``,
``place.settle_budget`` and ``work`` budgets), so a step's result depends only on the board, the plan and the
seed. The wall clock is only a safety stop behind them (``split.stage_time_cap_s`` for a stage or floor step,
``Assembler.max_step_cap_s`` for each fill and refine run; a plan's 30 s stage cap with no ``work`` group is
the old default and is read as 3600 s, ``summary`` notes it). A step it cut is still committed, but flagged:
the card's ``time_capped`` and note, its log entry, ``progress.time_capped``, ``summary`` and the ``auto``
result. Its card id also names its result (``card_id``): preparing it again may give another.

Hand groups: a cluster's ``placement`` (``person`` / ``person_inside``, inherited, see
``intent.assembly.hand``) says a person places it. The walk goes on with every group that does not need it
(it passes over the group, its non-``ai`` descendants and its ancestors), then waits at a ``hand`` card (step
``ha:<cluster>:<n>``, ``needs_person``, answers ``let_ai`` and ``skip`` for a person only; no model, policy or
chat answers it). While one is open fill and refine wait, and its parts are fixed for every step.
``hand_done`` marks a group placed: ``person`` as a body the run never moves, ``person_inside`` as a rigid
body the floor moves; ``hand_state`` reopens, takes over or hands back. Nothing here changes the board: the
poses are the person's.

New HARD findings: the commit gate counts (a step commits when the board's HARD count does not rise), so a
step may add findings while it clears more. Its card names them (``new_hard_refs``; a floor candidate's row
does) and its note counts them; the log entry of such a committed step carries ``new_hard``,
``progress.new_hard`` lists it and ``summary`` counts them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Final, Protocol

import numpy as np

from copperlint.core.geometry import pad_center_on_board, point_in, point_locator
from copperlint.core.model import (
    BoardStatic,
    PadKind,
    Placement,
    Polygon,
    Routing,
    intent_hash,
    static_hash,
)
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.intent.assembly import edits, hand, model, plancheck
from copperlint.intent.assembly.graph import _net_kinds as ng_net_kinds  # pyright: ignore[reportPrivateUsage]
from copperlint.intent.assembly.model import Cluster, Plan, PlanError
from copperlint.intent.assembly.params import DEFAULT as DEFAULT_PARAMS
from copperlint.intent.assembly.params import OLD_STAGE_CAP_NOTE, Params
from copperlint.intent.assembly.params import from_doc as params_from_doc
from copperlint.intent.assembly.propose import part_area, propose_plan
from copperlint.intent.found import found_placement
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.registry import RuleSet
from copperlint.solver.actions import frozen_rows
from copperlint.solver.assemble import policy
from copperlint.solver.assemble.body import (
    BodyRequest,
    Candidate,
    ChildBody,
    Frame,
    Region,
    body_box,
    body_candidates,
    candidate_local,
    make_rel,
    rigid_poses,
)
from copperlint.solver.assemble.compact import TIED_KEEP, CompactBody, compact_bodies
from copperlint.solver.assemble.routed import (
    FindingKey,
    finding_counts,
    routed_hard,
    routed_hard_at,
    violation_keys,
    with_routed,
)
from copperlint.solver.assemble.stage import (
    NoStagingSpace,
    StageMemo,
    StageRequest,
    floor_key,
    layout_lead_rot,
    layout_rel,
    lift_rows,
    stage_cluster,
    stage_key,
)
from copperlint.solver.assemble.subboard import local_lint, strip_frozen_intent, sub_board
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.constraints import CopperItem, copper_contacts, grid_of, mechanical_rows
from copperlint.solver.place.fence import FenceSpec, box_outside, clip_box, rect_of, row_box
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.run import snap_sites

__all__ = [
    "Assembler",
    "AssemblyError",
    "AssemblyHalted",
    "Backend",
    "Commit",
    "Pose",
    "Snapshot",
    "StrategyHooks",
    "lift_redone",
    "movable_share",
    "step_seed",
]

Pose = tuple[int, int, int]
Pose4 = tuple[int, int, int, int]
"""``(x, y, rotation, side)``."""
CARD_BUDGET: Final = 1500
SUMMARY_BUDGET: Final = 1000
MOVABLE_MIN_PERMILLE: Final = 100
"""Below this share of movable parts the board is held (heuristic, A0.1)."""
LOG_KEEP: Final = 50
NEEDS_PERSON_FAILS: Final = 2
STEP_SAFETY_CAP_S: Final = 3600.0
"""The fill's and the refine's wall-clock safety stop (heuristic): their work budgets (``params.work``) end
them first; a step this stop cuts is flagged ``time_capped`` and is not reproducible."""
LIFT_GAP_NM: Final = 20_000_000
"""How far beside the outline the refine repair lifts parts before it places them again (heuristic)."""
TAB_STEPS: Final = 8
"""An edge tab held by a region tries the edge sites nearest a (TAB_STEPS + 1)^2 lattice over the region."""
LARGE_PART_PERMILLE: Final = 50
"""A part this large (permille of the outline box area) puts its root ahead of the plan order (heuristic)."""
ANSWERS: Final[dict[str, list[str]]] = {
    "anchor": ["accept", "skip"],
    "stage": ["accept", "retry", "split", "merge_into", "skip"],
    "floor": ["choose", "retry", "split", "skip"],
    "compact": ["accept", "skip"],
    "fill": ["accept", "retry", "skip"],
    "refine": ["accept", "retry", "skip"],
    "hand": ["let_ai", "skip"],
}
PHASES: Final = {
    "an": "anchor", "st": "stage", "fl": "floor", "co": "compact", "fi": "fill", "re": "refine", "ha": "hand",
}  # fmt: skip
HAND_OPEN_KEEP: Final = 8
"""Open hand groups a card names (``hand_open``, ``hand.open``)."""
HAND_ACTOR: Final = "human:ui"
"""The actor of a plan edit a person makes in the window (``placement``)."""
HAND_FINDINGS_KEEP: Final = 20
HAND_SLOT_PAD_NM: Final = 1_000_000
"""Margin around a ``person_inside`` group's box for its sub-board slot (1 mm, heuristic)."""
"""HARD findings a refused Done lists."""
PAGE: Final = 20
TIME_NOTE: Final = "stopped by time (not reproducible); "
"""Note prefix of a step the wall-clock safety stop cut: its result depends on the machine's speed and
load."""
NEW_HARD_KEEP: Final = 6
"""HARD findings new to a step that its card names (``new_hard_refs``); the note gives the full count."""
NEAR_KEEP: Final = 6
"""Tied parts a floor step tries abutting sites beside (heuristic), besides the cluster's own pinned parts."""
REFINE_STAY_ROUNDS: Final = 3
"""Times a refine runs again with the parts of its new HARD findings kept where they were (heuristic)."""
LOCAL_RAIL_MAX: Final = 8
"""A supply rail on at most this many parts, with no plane, ties them closely enough to stand side by side
(heuristic)."""


class AssemblyError(Exception):
    """A runner problem with a contract error code (the daemon maps it to a ``ServiceError``)."""

    def __init__(
        self, code: str, message: str, *, details: dict[str, Any] | None = None, retryable: bool | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.retryable = retryable


class AssemblyHalted(AssemblyError):
    """The backend refused a commit because the session paused or escalated, a commit waits for the person or
    an agent limit was reached. Not a failed attempt: ``answer``
    lets it through with nothing saved or counted, ``auto`` stops with ``stopped="escalated"``."""

    CODES: Final = frozenset({"escalated", "paused", "pending_commit", "limit_reached"})

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, retryable=True)


@dataclass(frozen=True)
class Snapshot:
    """The board as the session holds it, plus what the runner must not move."""

    static: BoardStatic
    placement: Placement
    routing: Routing
    intent: Mapping[str, Any]
    fab: Mapping[str, Any]
    ruleset: RuleSet
    facts: Mapping[str, Any]
    frozen: frozenset[int]
    """Rows the session froze (held, except parked parts)."""
    parked: frozenset[int]
    """Held rows that sit off the board: movable; a committed step that places one ends its hold."""
    state_hash: str
    hard: int
    board_file: str
    run_copper: Mapping[str, tuple[Pose4, frozenset[CopperItem]]] = field(default_factory=dict)
    """Copper a committed step put a part onto, per part key: the pose it committed and the copper on its pads
    then (the plan's ``progress.on_copper``, read by the runner)."""

    @cached_property
    def copper_held(self) -> frozenset[int]:
        """Rows their copper holds where they stand: a track or arc end, or a via centre, of the pad's net on
        one of their pads (the placer's ``routed_copper`` rule). The runner never moves them, the tracks would
        stay behind; a person who wants such a part moved removes its tracks first. A part a step put onto
        copper is not held by it (``run_copper``) while it stands at the committed pose and no other copper
        reaches its pads."""
        out: set[int] = set()
        for r, items in copper_contacts(self.static, self.placement, self.routing).items():
            rec = self.run_copper.get(self.static.footprints[r].key)
            if rec is not None and rec[0] == _pose4(self.placement, r) and items <= rec[1]:
                continue
            out.add(r)
        return frozenset(out)


@dataclass(frozen=True)
class Commit:
    committed: bool
    hard_before: int | None
    hard_after: int | None
    moved: int
    txn: dict[str, Any] | None = None
    pending: bool = False
    """The move is on the board and waits for the person: the plan must not record it yet."""


@dataclass(frozen=True)
class Deferred:
    """What a step will write to the plan if the person accepts its waiting commit ``txn``."""

    txn: int
    before: dict[str, Any]
    after: dict[str, Any]


def apply_deferred(doc: dict[str, Any], step: Deferred) -> None:
    """Carry what ``step`` changed (cluster statuses and progress) into the plan document as it is now."""
    was = {c["id"]: c.get("status") for c in step.before["clusters"]}
    now = {c["id"]: c.get("status") for c in step.after["clusters"]}
    for c in doc["clusters"]:
        if c["id"] in now and now[c["id"]] != was.get(c["id"]):
            c["status"] = now[c["id"]]
    old, new = step.before.get("progress") or {}, step.after.get("progress") or {}
    prog = doc.setdefault("progress", {})
    for key in sorted(set(old) | set(new)):
        if old.get(key) == new.get(key):
            continue
        if key == "log":
            added = [e for e in new.get(key, []) if e not in old.get(key, [])]
            prog[key] = [*prog.get(key, []), *added]
        elif key in new:
            prog[key] = copy.deepcopy(new[key])
        else:
            prog.pop(key, None)


class Backend(Protocol):
    actor: str

    def snapshot(self) -> Snapshot: ...
    def read_plan(self) -> dict[str, Any] | None: ...
    def write_plan(self, doc: dict[str, Any]) -> None: ...
    def plan_path(self) -> str: ...
    def commit(
        self, poses: Mapping[int, Pose], label: str, release: Sequence[int], expected_state: str
    ) -> Commit: ...
    def now(self) -> str | None: ...


def pattern_site(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    body: ChildBody,
    entry_id: str,
    channel: str,
    unplaced: Collection[int] = (),
) -> tuple[ChildBody, Frame] | None:
    """The body and its only site when it is channel ``channel`` of the approved array ``entry_id``: the
    reference channel's arrangement, held exactly, at the channel's lattice site. ``None`` (the body is
    placed like any other) without a lattice, for the reference channel itself, when the body holds another
    part, or while the reference channel is not placed (a member off the outline or in ``unplaced``)."""
    found = [e for e in pat.pattern_entries(static, intent, ("array",)) if e.get("id") == entry_id]
    if not found:
        return None
    table, unresolved = pat.channel_table(static, intent, found[0])
    if table is None or unresolved or table.lattice is None or channel not in table.channel_ids:
        return None
    k, ref = table.channel_ids.index(channel), table.reference
    lead = table.lead_row(ref)
    column = {r: j for j, r in table.members(k)}
    source = dict(table.members(ref))
    if k == ref or lead is None or not all(r in column and column[r] in source for r in body.rows):
        return None
    inside = point_locator(placement.outline.outer)
    needed = {lead, *(source[column[r]] for r in body.rows)}
    if any(r in unplaced or inside((int(placement.x[r]), int(placement.y[r]))) < 0 for r in needed):
        return None

    def at(row: int) -> Frame:
        return int(placement.x[row]), int(placement.y[row]), int(placement.rot[row])

    frame = at(lead)
    x, y = pat.site(table.lattice, frame[:2], ref, k)
    anchor = source[column[body.lead_row]]
    rel = {r: pat.rel_of(at(anchor), at(source[column[r]])) for r in body.rows}
    target = pat.compose((x, y, frame[2]), pat.rel_of(frame, at(anchor)))
    exact = dict.fromkeys(body.rows, 0)  # no slack: the settle must not bend the copy
    return ChildBody(body.id, body.lead_row, body.rows, rel, exact), target


def step_seed(base: int, step_id: str, override: int | None = None) -> int:
    if override is not None:
        return override
    d = hashlib.sha256(f"{base}:{step_id}".encode()).digest()
    return int.from_bytes(d[:8], "big") % (2**31)


def _user_fixed(snap: Snapshot) -> set[int]:
    """KiCad and intent locks and the session's holds (held parts, pending bulk-change parts, as the session
    passes them in ``frozen``), parked parts included."""
    why = frozen_rows(snap.static, snap.placement, snap.intent)
    return {r for r, w in why.items() if w != "anchor"} | set(snap.frozen)


def _fixed_rows(snap: Snapshot) -> set[int]:
    """Rows the runner never moves: locks and holds (I-1) except parked parts, and the parts their copper
    holds (``Snapshot.copper_held``), parked or not."""
    return (_user_fixed(snap) - set(snap.parked)) | set(snap.copper_held)


def _held_keys(snap: Snapshot) -> tuple[str, ...]:
    """The ``held`` of a runner's placer run: the session's holds and the parts their copper holds (a placer
    run from a lifted start would no longer see their copper)."""
    return tuple(snap.static.footprints[r].key for r in sorted(set(snap.frozen) | snap.copper_held))


def _site_rows(snap: Snapshot) -> set[int]:
    """Anchored parts and edge connectors: the ``anchor`` step puts them on their site, later steps keep them
    there (as the whole-board placer freezes them after its first stage)."""
    why = frozen_rows(snap.static, snap.placement, snap.intent)
    out = {r for r, w in why.items() if w == "anchor"}
    out |= {i for i, fp in enumerate(snap.static.footprints) if fp.edge_tab is not None}
    return out - _fixed_rows(snap)


def _pinned_rows(snap: Snapshot) -> set[int]:
    """Rows the cluster steps treat as fixed: locks, holds, parts their copper holds, anchored parts and edge
    connectors."""
    return _fixed_rows(snap) | _site_rows(snap)


def _tie_nets(snap: Snapshot) -> tuple[set[str], set[str]]:
    """The signal nets and the local rails (power or rail, no plane, on at most ``LOCAL_RAIL_MAX`` parts)."""
    nets = [n for n in snap.facts.get("nets", ()) if isinstance(n, Mapping)]
    parts: dict[str, int] = {}
    for fp in snap.static.footprints:
        for net in {p.net for p in fp.pads if p.net}:
            parts[net] = parts.get(net, 0) + 1
    signal = {str(n["name"]) for n in nets if str(n["kind"]) == "signal"}
    rail = {
        str(n["name"])
        for n in nets
        if str(n["kind"]) in ("power", "rail")
        and not n.get("plane_net")
        and parts.get(str(n["name"]), 0) <= LOCAL_RAIL_MAX
    }
    return signal, rail


def _tree_rows(plan: Plan, c: Cluster) -> set[int]:
    """The rows of ``c`` and everything under it."""
    out: set[int] = set()
    stack = [c]
    while stack:
        d = stack.pop()
        out |= set(d.rows)
        stack += [x for x in (plan.cluster(i) for i in d.children) if x is not None]
    return out


def _redo(doc: Mapping[str, Any], cid: str) -> Mapping[str, Any] | None:
    """``progress.redo[cid]`` (``{how: floor | stage, n}``): a placed cluster a person placed again."""
    redo = (doc.get("progress") or {}).get("redo")
    hit = redo.get(cid) if isinstance(redo, Mapping) else None
    return hit if isinstance(hit, Mapping) else None


def _redo_stage(plan: Plan, doc: Mapping[str, Any], c: Cluster) -> bool:
    """``c`` is, or lies under, a cluster that is staged again in place (``redo`` how ``stage``)."""
    cur: Cluster | None = c
    while cur is not None:
        hit = _redo(doc, cur.id)
        if hit is not None and hit.get("how") == "stage":
            return True
        cur = plan.cluster(cur.parent) if cur.parent else None
    return False


def _layout_waits(plan: Plan, c: Cluster) -> bool:
    """``c`` takes its layout from a cluster that is not staged yet: the walk passes it over. A copy that is
    staged already (its own status is not ``todo``) waits for nothing."""
    lay = c.layout_from
    if lay is None or c.status != "todo":
        return False
    src = plan.cluster(lay.cluster)
    return src is not None and src.status == "todo"


def _copper_refs(snap: Snapshot, rows: Sequence[int] | set[int] | None = None) -> list[str]:
    """References of the parts (of ``rows``, else all) that stay because their copper holds them."""
    held = snap.copper_held if rows is None else snap.copper_held & set(rows)
    return sorted(snap.static.footprints[r].ref for r in held)


def _copper_stop(snap: Snapshot) -> bool:
    """Copper holds every part the run could move: each part with a pad on a net is locked, held,
    mechanical or held by its copper (parts with no net, such as fiducials and holes, leave nothing to
    assemble)."""
    if not snap.copper_held:
        return False
    fixed = _fixed_rows(snap) | mechanical_rows(snap.static, snap.facts)
    return not any(
        i not in fixed and any(p.net is not None and p.kind is not PadKind.NPTH for p in fp.pads)
        for i, fp in enumerate(snap.static.footprints)
    )


def _copper_note(snap: Snapshot) -> str:
    n = len(snap.copper_held)
    if n == 1:
        return "1 part stays where its tracks hold it; remove those tracks in KiCad to let it move"
    return f"{n} parts stay where their tracks hold them; remove those tracks in KiCad to let them move"


def _lifted(pl: Placement, rows: Sequence[int]) -> Placement:
    """``pl`` with ``rows`` moved rigidly beside the outline (east), their layout kept."""
    return lift_rows(pl, rows, LIFT_GAP_NM)


def lift_redone(snap: Snapshot, doc: dict[str, Any], roots: Sequence[str]) -> tuple[Snapshot, list[str]]:
    """The board with the bodies of ``roots`` (top clusters staged again, ``progress.redo``) lifted beside
    the outline in one rigid move, so their floor searches start from a board without them; each lifted
    body's stored frame moves with it (``doc`` is updated), so its rows still match their body. A body
    holding a part the runner never moves (a lock, a hold, its copper, an anchored part or edge connector)
    stays where it is. Returns the new snapshot (another state hash) and the lifted roots."""
    bodies = (doc.get("progress") or {}).get("bodies") or {}
    pinned = _pinned_rows(snap)
    idx = snap.static.index
    rows: set[int] = set()
    lifted: list[str] = []
    for cid in roots:
        b = bodies.get(cid)
        if not isinstance(b, dict):
            continue
        dropped = set(b.get("dropped", []))
        mine = {idx[k] for k in b.get("rel", {}) if k in idx and k not in dropped}
        lead = idx.get(str(b.get("lead")))
        if lead is None or lead not in mine or mine & pinned:
            continue
        rows |= mine
        lifted.append(cid)
    if not rows:
        return snap, []
    pl = snap.placement
    up = lift_rows(pl, sorted(rows), LIFT_GAP_NM)
    r0 = min(rows)
    dx = int(up.x[r0]) - int(pl.x[r0])
    for cid in lifted:
        frame = list(bodies[cid]["frame"])
        frame[0] = int(frame[0]) + dx
        bodies[cid]["frame"] = frame
    digest = hashlib.sha256(f"{snap.state_hash}:lift:{dx}:{sorted(rows)}".encode()).hexdigest()
    return replace(snap, placement=up, state_hash="lift:" + digest[:24]), lifted


def _packages(facts: Mapping[str, Any]) -> dict[str, str]:
    """Package class per footprint key from the facts (the board reader leaves the footprint field unset)."""
    comps = facts.get("components")
    items: list[tuple[str, Any]] = []
    if isinstance(comps, Mapping):
        items = [(str(k), v) for k, v in comps.items()]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    elif isinstance(comps, list):
        items = [(str(c.get("id")), c) for c in comps if isinstance(c, Mapping)]  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
    return {k: str(v["package_class"]) for k, v in items if isinstance(v, Mapping) and "package_class" in v}


def movable_share(snap: Snapshot) -> int:
    n = len(snap.static.footprints)
    if n == 0:
        return 1000
    # locks and holds only: a routed board runs, every step saying which parts their copper keeps
    return (n - len(_user_fixed(snap) - set(snap.parked))) * 1000 // n


def _applied(pl: Placement, poses: Mapping[int, Pose]) -> Placement:
    """``pl`` with ``poses`` applied."""
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    for r, p in poses.items():
        x[r], y[r], rot[r] = p
    return Placement(x, y, rot, pl.side, pl.locked, pl.outline)


def _person_due(prog: Mapping[str, Any], key: str, view: Mapping[str, Any]) -> bool:
    """The step waits for a person: it failed too often, or (``view`` of the prepared step) a region has no
    room for every part it holds, or its cluster asks for a person (``ask_person``, set on the floor step's
    view). The card, ``needs_person()`` and ``answer`` all ask this."""
    if key.startswith("ha:"):  # a hand group is the person's: no model, policy or chat answers its card
        return True
    if key.startswith("fl:") and view.get("ask_person"):  # a breakpoint: only the floor step stops
        return True
    return int(prog["fails"].get(key, 0)) >= NEEDS_PERSON_FAILS or bool(view.get("region_full"))


PrepKey = tuple[str, str, str, tuple[int, ...], tuple[str, ...]]
"""What a prepared step was built on: board state hash, plan hash, step id, held rows, and the clusters whose
``ask_person`` is in effect (the plan hash leaves the breakpoint out)."""


def prep_key(snap: Snapshot, plan: Plan, step_id: str) -> PrepKey:
    """The key a step is prepared under: the prepared card is rebuilt exactly when this changes."""
    asks = tuple(sorted(c.id for c in plan.clusters if plan.ask_person_active(c.id)))
    return (snap.state_hash, plan.plan_hash, step_id, tuple(sorted(snap.frozen)), asks)


def plan_params(snap: Snapshot, old: Mapping[str, Any] | None) -> Params:
    """The params a new or replaced plan starts from: those of the plan being replaced, over the defaults;
    with the person's ``found_placement: ignore`` switch on, over ``placement: untrusted`` (a new plan is
    written for a fresh start; an old plan's file is never rewritten for it, see ``Assembler._effective``)."""
    base = (
        replace(DEFAULT_PARAMS, placement="untrusted")
        if found_placement(snap.intent) == "ignore"
        else DEFAULT_PARAMS
    )
    return params_from_doc((old or {}).get("params"), base)


def card_id(key: PrepKey, result: str | None = None) -> str:
    """The id of the card prepared under ``key``: the same id for the same board state, plan, step and holds,
    another one as soon as any of them changes. An answer that names a card id is taken only for that card.
    ``result``: the digest of a prepared result that is not reproducible (``_result_digest``; the wall-clock
    safety stop cut its search), so preparing it again, say after a board change and its undo, gives a new id
    when it gives another result."""
    parts: list[Any] = [key[0], key[1], key[2], list(key[3])]
    if key[4]:  # only a flagged plan: the id of every other card stays as it was
        parts.append(list(key[4]))
    if result is not None:
        parts.append(result)
    raw = json.dumps(parts, separators=(",", ":"))
    return "card:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _pose4(pl: Placement, r: int) -> Pose4:
    """``(x, y, rotation, side)`` of row ``r``, the rotation normalised."""
    return (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]) % 360_000, int(pl.side[r]))


def _run_copper(doc: Mapping[str, Any]) -> dict[str, tuple[Pose4, frozenset[CopperItem]]]:
    """``progress.on_copper`` of a plan document as ``Snapshot.run_copper`` (malformed entries left out)."""
    raw = (doc.get("progress") or {}).get("on_copper") if isinstance(doc.get("progress"), Mapping) else None
    out: dict[str, tuple[Pose4, frozenset[CopperItem]]] = {}
    if not isinstance(raw, Mapping):
        return out
    for key, rec in raw.items():  # pyright: ignore[reportUnknownVariableType]
        try:
            x, y, rot, side = (int(v) for v in rec["pose"])  # pyright: ignore[reportUnknownVariableType]
            items = frozenset(tuple(it) for it in rec["copper"])  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        except (KeyError, TypeError, ValueError):
            continue
        out[str(key)] = ((x, y, rot % 360_000, side), items)  # pyright: ignore[reportUnknownArgumentType]
    return out


def _record_on_copper(prog: dict[str, Any], snap: Snapshot, final: Placement, moved: Sequence[int]) -> None:
    """Record in ``progress.on_copper`` the copper each row of a committed step stands on at ``final`` (the
    entry of a row that stands on none is dropped)."""
    rec: dict[str, Any] = prog.setdefault("on_copper", {})
    contacts = copper_contacts(snap.static, final, snap.routing)
    for r in sorted(moved):
        key = snap.static.footprints[r].key
        if r in contacts:
            rec[key] = {"pose": list(_pose4(final, r)), "copper": sorted(list(it) for it in contacts[r])}  # pyright: ignore[reportUnknownArgumentType]
        else:
            rec.pop(key, None)
    if not rec:
        del prog["on_copper"]


def _pose(pl: Placement, r: int) -> Pose:
    return (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))


def _result_digest(prep: _Prepared) -> str:
    """A digest of what a prepared step would commit: its poses, and each floor candidate's."""
    data = [
        sorted([r, *(int(v) for v in p)] for r, p in prep.poses.items()),
        [[k.index, sorted([r, *(int(v) for v in p)] for r, p in k.poses.items())] for k in prep.candidates],
    ]
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _prep_card_id(prep: _Prepared) -> str:
    """The card id of ``prep``: a step the safety stop cut adds the digest of its result (another search
    may give another result under the same key); any other step is reproducible, its key names it."""
    return card_id(prep.key, _result_digest(prep) if prep.time_capped else None)


def _moves(snap: Snapshot, poses: Mapping[int, Pose]) -> dict[int, Pose]:
    """The poses of ``poses`` a commit applies: never a lock, a hold or a part its copper holds, and only
    those that change."""
    fixed = _fixed_rows(snap)
    return {r: p for r, p in poses.items() if r not in fixed and p != _pose(snap.placement, r)}


def _found_refs(snap: Snapshot, found: Mapping[FindingKey, int], keep: int = NEW_HARD_KEEP) -> list[str]:
    """``found`` (HARD findings per rule and parts) as short lines, ``"<rule> <ref>,<ref>"`` (`` xN`` when
    the same rule and parts are found more than once), at most ``keep`` of them."""
    idx, fps = snap.static.index, snap.static.footprints
    out: list[str] = []
    for (rule, ids), n in sorted(found.items())[:keep]:
        refs = [fps[idx[k]].ref if k in idx else k for k in ids]
        text = f"{rule} {','.join(refs[:3])}{',...' if len(refs) > 3 else ''}"
        out.append(text if n == 1 else f"{text} x{n}")
    return out


def _new_note(n: int) -> str:
    """The note of a step that adds HARD findings the board did not have (it may clear more: the commit gate
    counts, so it still commits)."""
    return f"adds {n} new HARD finding{'' if n == 1 else 's'}"


@dataclass
class _Prepared:
    step_id: str
    phase: str
    cid: str | None
    key: PrepKey
    card: dict[str, Any]
    view: dict[str, Any]
    poses: dict[int, Pose]
    body: dict[str, Any] | None = None
    rows: tuple[int, ...] = ()
    time_capped: bool = False
    candidates: tuple[Candidate, ...] = ()
    fill_rows: tuple[int, ...] = ()
    copper: tuple[str, ...] = ()
    """References of the step's parts that stay because their copper holds them (the card lists them)."""
    new_found: dict[FindingKey, int] | None = None
    """HARD findings among the parts the step moves that the board does not have now (``poses``); for a
    floor, per candidate index (``cand_found``), computed when a candidate is shown or chosen."""
    cand_found: dict[int, dict[FindingKey, int]] = field(default_factory=lambda: {})


@dataclass
class _Ctx:
    snap: Snapshot
    doc: dict[str, Any]
    plan: Plan
    start_found: list[FindingKey] | None = None
    """The HARD findings of the board as it is (``_new_hard_found``'s start, computed once per load)."""
    overridden: bool = False
    """The person's ``found_placement: ignore`` switch made the plan's trusted placement untrusted for this
    run (the plan file and its hash are untouched)."""
    hand_fixed: frozenset[int] = frozenset()
    """Rows of the open hand groups and the done ``person`` groups: ``snap.frozen`` holds them for every step
    of this run, whatever the session holds say (a person places them, I-1)."""
    session_frozen: frozenset[int] | None = None
    """``snap.frozen`` as the session reported it, before the hand groups' rows joined it."""
    hand_inside: frozenset[int] = frozenset()
    """Rows of the done ``person_inside`` groups: they move only through their body, so fill and refine
    leave them where they stand."""


@dataclass(frozen=True)
class StrategyHooks:
    """Entry points a variant strategy sets to steer a run. Each one only changes the order or the set of
    things the run tries (never a score term, never a pose directly): the lint still ranks every result."""

    floor_order: Callable[[Plan, Snapshot, dict[str, tuple[int, int]]], dict[str, tuple[int, int]]] | None = (
        None
    )
    """Root order key (the plan's ``_root_order`` result in, a new one out; smaller goes first)."""
    rotations: Callable[[Cluster], tuple[int, ...]] | None = None
    """Quarter turns from the lead's rotation a floor search tries, in this order (each of 0..3)."""
    nearest_site: Callable[[str], bool] | None = None
    """Per fill / refine / compact mode: place on the sites nearest the parts' ties."""
    region: Callable[[Cluster], Region | None] | None = None
    """A region the floor search holds a cluster's body in, besides the plan's own regions."""
    target: Callable[[Cluster], tuple[int, int, int] | None] | None = None
    """``(x, y, radius)`` in board-local nm: where a floorplan wants a cluster (``BodyRequest.target``)."""
    floor_skip: Callable[[Cluster], int] | None = None
    """How many of the HARD-clean candidates of a cluster's floor search, best first, are left off its card
    (0: none). The rest keep their order; the gate and the rank still judge what is chosen."""


@dataclass
class Assembler:
    backend: Backend
    max_step_cap_s: float = STEP_SAFETY_CAP_S
    """Wall-clock safety stop of each placer run of the fill and the refine steps. Their work budgets (the
    plan's ``work`` parameters, candidates scaled by part count) are the normal stop, so a result depends
    only on the board, the plan and the seed; a run this stop cuts is flagged ``time_capped`` (not
    reproducible)."""
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    """The clock of the safety stops (tests pass a fast one to stand for a slow or loaded machine)."""
    stage_memo: StageMemo | None = field(default=None, repr=False)
    """Memo of stage results (``stage_key``): a repeated stage of the same cluster, seed, plan and board
    state returns the stored result; with it unset every stage is computed."""
    hooks: StrategyHooks | None = field(default=None, repr=False)
    _prep: _Prepared | None = field(default=None, repr=False)
    deferred: Deferred | None = field(default=None, repr=False)
    """The plan changes of the last step while its commit waits for the person (the session takes them)."""

    # ------------------------------------------------------------------ loading

    @staticmethod
    def _effective(plan: Plan, snap: Snapshot) -> tuple[Plan, bool]:
        """``plan`` as this run reads it: while the intent says ``found_placement: ignore`` the placement is
        untrusted, whatever the plan file says. Only the in-memory params change: ``plan_hash`` was computed
        from the file, so an approved or reviewed plan stays valid."""
        if found_placement(snap.intent) == "ignore" and plan.params.placement != "untrusted":
            return replace(plan, params=replace(plan.params, placement="untrusted")), True
        return plan, False

    @staticmethod
    def _spaced(snap: Snapshot, params: Params) -> Snapshot:
        """``snap`` with the plan's ``place.part_gap_mm`` as the base gap of DFA-SPACE, for the steps only:
        the backend's lint, and so the HARD gate and every report, keeps its own rule set. A gap the rule set
        already carries stays, and an approved one of the intent beats both."""
        rs = snap.ruleset
        if "gap_mm" in rs.param_overrides.get("DFA-SPACE", {}) or all(r.id != "DFA-SPACE" for r in rs.rules):
            return snap
        gap = nm_to_mm(params.place_part_gap_nm)
        return replace(snap, ruleset=rs.with_param_overrides({"DFA-SPACE": {"gap_mm": gap}}))

    def _load(self, *, repair: bool = True) -> _Ctx | None:
        snap = self.backend.snapshot()
        doc = self.backend.read_plan()
        if doc is None:
            return None
        run_copper = _run_copper(doc)
        if run_copper:
            snap = replace(snap, run_copper=run_copper)
        try:
            plan = model.load_plan(doc, snap.static, snap.intent, board_file=snap.board_file)
        except PlanError as exc:
            raise AssemblyError(exc.code, f"{exc.path}: {exc.message}") from exc
        plan, over = self._effective(plan, snap)
        snap = self._spaced(snap, plan.params)
        ctx = self._with_hand(_Ctx(snap, copy.deepcopy(dict(doc)), plan, overridden=over))
        if repair and self._repair(ctx):
            plan = model.load_plan(ctx.doc, snap.static, snap.intent, board_file=snap.board_file)
            plan, over = self._effective(plan, snap)
            ctx = self._with_hand(_Ctx(snap, ctx.doc, plan, overridden=over))
        return ctx

    def _save(self, ctx: _Ctx) -> _Ctx:
        out = model.normalize(ctx.doc, ctx.snap.static)
        self.backend.write_plan(out)
        plan = model.load_plan(out, ctx.snap.static, ctx.snap.intent, board_file=ctx.snap.board_file)
        plan, over = self._effective(plan, ctx.snap)
        return self._with_hand(_Ctx(ctx.snap, out, plan, overridden=over, session_frozen=ctx.session_frozen))

    @staticmethod
    def _with_hand(ctx: _Ctx) -> _Ctx:
        """``ctx`` with the hand groups' rows fixed for the run: they join ``snap.frozen`` (and leave
        ``parked``), so no step moves them. Only adds: a group handed back is free again on the next load."""
        snap, plan = ctx.snap, ctx.plan
        prog = ctx.doc.get("progress") if isinstance(ctx.doc.get("progress"), dict) else None
        fixed = hand.open_rows(plan) | hand.done_person_rows(plan, prog)
        keys = hand.done_inside_keys(prog)
        inside = frozenset(r for k in keys if (r := snap.static.index.get(k)) is not None)
        session = ctx.session_frozen if ctx.session_frozen is not None else snap.frozen
        if fixed - snap.frozen or fixed & snap.parked:
            snap = replace(snap, frozen=snap.frozen | fixed, parked=snap.parked - fixed)
        return replace(ctx, snap=snap, hand_fixed=fixed, hand_inside=inside, session_frozen=session)

    @staticmethod
    def _prog(doc: dict[str, Any], plan: Plan | None = None) -> dict[str, Any]:
        p = doc.get("progress")
        if not isinstance(p, dict):
            p = {}
            doc["progress"] = p
        p.setdefault(
            "seed", plan.params.seed if plan is not None else params_from_doc(doc.get("params")).seed
        )
        for k, v in (
            ("attempts", {}),
            ("bodies", {}),
            ("log", []),
            ("fails", {}),
            ("seeds", {}),
            ("local", {}),
        ):
            p.setdefault(k, copy.deepcopy(v))
        return p

    @staticmethod
    def _cdoc(doc: dict[str, Any], cid: str) -> dict[str, Any]:
        for c in doc["clusters"]:
            if c["id"] == cid:
                return c
        raise AssemblyError("unknown_cluster", f"no cluster {cid}")

    def _repair(self, ctx: _Ctx) -> bool:
        """Reconcile the file with the board (contract 1.6, 3.7). True when the document changed."""
        doc, plan, snap = ctx.doc, ctx.plan, ctx.snap
        prog = self._prog(doc, plan)
        bodies: dict[str, Any] = prog["bodies"]
        changed = False
        by_id = {c.id: c for c in plan.clusters}
        if (
            plan.params.work_compact_budget == 0
            and all(c.status in ("placed", "skipped") for c in plan.clusters if c.parent is None)
            and all(prog.get(k) not in ("done", "skipped") for k in ("compact", "fill", "refine"))
        ):
            prog.update(compact="skipped", compact_note="compact off")
            changed = True
        for c in plan.clusters:
            cd = self._cdoc(doc, c.id)
            st = cd.get("status", "todo")
            if st in ("staged", "placed") and c.id not in bodies and not self._covered(plan, c, bodies):
                cd["status"] = "todo"
                changed = True
        for cid in [k for k in bodies if k not in by_id]:
            del bodies[cid]
            changed = True
        redo = prog.get("redo")
        if isinstance(redo, dict):
            for cid in [k for k in redo if k not in by_id or by_id[k].status == "skipped"]:
                del redo[cid]
                changed = True
            if not redo:
                del prog["redo"]
                changed = True
        grid = grid_of(snap.static, snap.intent)[0]
        for cid in sorted(bodies):
            body = bodies[cid]
            c = by_id[cid]
            lead = snap.static.index.get(body["lead"])
            if lead is None:
                continue
            if body.get("hand") in (hand.BODY_PERSON, hand.BODY_INSIDE):
                changed |= self._repair_hand(ctx, cid, body)
                continue
            frame = tuple(body["frame"])
            rel = {snap.static.index[k]: tuple(v) for k, v in body["rel"].items() if k in snap.static.index}
            want = rigid_poses(frame, rel)  # type: ignore[arg-type]
            dropped = set(body.get("dropped", []))
            new: list[str] = []
            for r, w in want.items():
                key = snap.static.footprints[r].key
                if key in dropped:
                    continue
                x, y, rot = _pose(snap.placement, r)
                if abs(x - w[0]) > grid or abs(y - w[1]) > grid or (rot - w[2]) % 360_000 != 0:
                    new.append(key)
            if not new:
                continue
            dropped |= set(new)
            prog["held"] = sorted(set(prog.get("held", [])) | set(new))
            body["dropped"] = sorted(dropped)
            changed = True
            if c.status == "staged":
                rest = [
                    snap.static.footprints[r].key
                    for r in want
                    if snap.static.footprints[r].key not in dropped
                ]
                if self._local_hard(snap, rest) > 0:
                    self._cdoc(doc, cid)["status"] = "todo"
                    del bodies[cid]
        return changed

    def _repair_hand(self, ctx: _Ctx, cid: str, body: dict[str, Any]) -> bool:
        """A body of a hand group (the person's own work, so no part is dropped from it). When every member
        moved by one rigid transform (the person moved the whole group), only the ``frame`` follows; any
        other change (the person reshaped the group) rebuilds ``rel`` from the poses as they are. True when
        changed."""
        snap = ctx.snap
        idx = snap.static.index
        lead = idx.get(body["lead"])
        if lead is None:
            return False
        grid = grid_of(snap.static, snap.intent)[0]
        rel = {idx[k]: tuple(v) for k, v in body["rel"].items() if k in idx}
        want = rigid_poses(tuple(body["frame"]), rel)  # type: ignore[arg-type]

        def off(w: Mapping[int, Pose]) -> bool:
            for r, p in w.items():
                x, y, rot = _pose(snap.placement, r)
                if abs(x - p[0]) > grid or abs(y - p[1]) > grid or (rot - p[2]) % 360_000 != 0:
                    return True
            return False

        if not off(want):
            return False
        now = _pose(snap.placement, lead)
        if not off(rigid_poses(now, rel)):  # type: ignore[arg-type]
            body["frame"] = list(now)
            return True
        rows = [r for r in rel if r != lead] + [lead]
        made = make_rel(snap.placement, lead, rows)
        body["frame"] = list(now)
        body["rel"] = {snap.static.footprints[r].key: list(v) for r, v in sorted(made.items())}
        prog = self._prog(ctx.doc, ctx.plan)
        prog["log"].append(
            {"step_id": f"ha:{cid}", "answer": "rebased", "result": "hand_rebased", "by": "engine"}
        )
        del prog["log"][:-LOG_KEEP]
        return True

    @staticmethod
    def _covered(plan: Plan, c: Cluster, bodies: Mapping[str, Any]) -> bool:
        """A cluster staged or placed inside an ancestor's body has none of its own."""
        by_id = {x.id: x for x in plan.clusters}
        cur = by_id.get(c.parent) if c.parent else None
        while cur is not None:
            if cur.id in bodies:
                return True
            cur = by_id.get(cur.parent) if cur.parent else None
        return False

    @staticmethod
    def _local_hard(snap: Snapshot, keys: Sequence[str]) -> int:
        obj = Objective.create(
            snap.static, snap.placement, snap.routing, dict(snap.intent), snap.fab, snap.ruleset, snap.facts,
            PlaceConfig(drift_check="off"),
        )  # fmt: skip
        return local_lint(obj, keys)[0][0]

    # ------------------------------------------------------------------ the walk

    @staticmethod
    def _eff_children(plan: Plan, c: Cluster) -> list[Cluster]:
        out: list[Cluster] = []
        for cid in c.children:
            ch = plan.cluster(cid)
            if ch is None:
                continue
            if ch.status == "skipped":
                out.extend(Assembler._eff_children(plan, ch))
            else:
                out.append(ch)
        return out

    @staticmethod
    def _roots(plan: Plan, first: Mapping[str, tuple[int, int]] | None = None) -> list[Cluster]:
        pri = first or {}
        roots = sorted(
            (c for c in plan.clusters if c.parent is None),
            key=lambda c: (pri.get(c.id, (2, 0)), c.order, c.id),
        )
        out: list[Cluster] = []
        for r in roots:
            if r.status == "skipped":
                out.extend(Assembler._eff_children(plan, r))
            else:
                out.append(r)
        return out

    @staticmethod
    def _post(plan: Plan, c: Cluster) -> list[Cluster]:
        out: list[Cluster] = []
        for ch in Assembler._eff_children(plan, c):
            out.extend(Assembler._post(plan, ch))
        out.append(c)
        return out

    def _next(self, plan: Plan, doc: Mapping[str, Any], snap: Snapshot) -> tuple[str, Cluster | None] | None:
        """``(phase, cluster)`` of the next step, ``None`` when the run is over."""
        if self._anchor_pending(doc, snap):
            return "an", None
        roots = self._roots(plan, self._root_order_hooked(plan, snap, doc.get("progress")))
        # a hand group the person has still to place, the clusters that belong to it and those above it are
        # passed over: the run goes on with everything that does not need it
        back = hand.held_back(plan)
        # a cluster that takes its layout from another waits until that one is staged (``layout_from``); when
        # nothing else is left it goes anyway and stages freely
        wait = {c.id for c in plan.clusters if _layout_waits(plan, c)}
        for wid in sorted(wait):  # its ancestors wait with it: a parent is never staged without that child
            up = plan.cluster(wid)
            while up is not None and up.parent is not None:
                wait.add(up.parent)
                up = plan.cluster(up.parent)
        passed: Cluster | None = None
        if plan.params.interleave:
            for r in roots:
                for c in self._post(plan, r):
                    if c.status == "todo" and c.id not in back:
                        if c.id in wait:
                            passed = passed or c
                            continue
                        return "st", c
                if r.status == "staged" and r.id not in back:
                    return "fl", r
        else:
            for r in roots:
                for c in self._post(plan, r):
                    if c.status == "todo" and c.id not in back:
                        if c.id in wait:
                            passed = passed or c
                            continue
                        return "st", c
            for r in roots:
                if r.status == "staged" and r.id not in back:
                    return "fl", r
        if passed is not None:
            return "st", passed
        if self._compact_pending(plan, doc):
            return "co", None
        waiting = set(hand.open_roots(plan))
        if waiting:  # fill and refine move parts board-wide: they wait for the person's group
            for r in roots:
                for c in hand.group_clusters(plan, r.id):
                    if c.id in waiting:
                        return "ha", c
            return "ha", plan.cluster(sorted(waiting)[0])
        if self._fill_pending(plan, doc):
            return "fi", None
        if self._refine_pending(doc):
            return "re", None
        return None

    @staticmethod
    def _floor_first(
        plan: Plan, snap: Snapshot, prog: Mapping[str, Any] | None = None
    ) -> dict[str, tuple[int, int]]:
        """Roots that go before the plan order: those with a pinned seed (their site is fixed), then those
        holding a large part, largest first, so the big bodies find floor space before small ones fill it."""
        x0, y0, x1, y1 = outline_box(snap.placement.outline)
        board = max(1, (x1 - x0) * (y1 - y0))
        pinned = _pinned_rows(snap)
        out: dict[str, tuple[int, int]] = {}
        stays = Assembler._above_person(plan, prog)
        for c in plan.clusters:
            if c.parent is not None:
                continue
            seed = snap.static.index.get(c.seed) if c.seed else None
            if (seed is not None and seed in pinned) or c.id in stays:
                out[c.id] = (0, 0)
                continue
            rows, stack = set(c.rows), list(c.children)
            while stack:
                d = plan.cluster(stack.pop())
                if d is not None:
                    rows |= set(d.rows)
                    stack += list(d.children)
            big = max((part_area(snap.static.footprints[r]) for r in rows), default=0)
            if big * 1000 >= LARGE_PART_PERMILLE * board:
                out[c.id] = (1, -big)
        return out

    @staticmethod
    def _root_order(
        plan: Plan, snap: Snapshot, prog: Mapping[str, Any] | None = None
    ) -> dict[str, tuple[int, int]]:
        """``_floor_first``, then (``place.floor_order: connected``) the other roots by the pins they have on
        signal nets and local rails shared with what is on the board: placed clusters and pinned rows. Ties
        keep the plan order."""
        out = Assembler._floor_first(plan, snap, prog)
        if plan.params.place_floor_order != "connected":
            return out
        signal, rail = _tie_nets(snap)
        nets = signal | rail
        fps = snap.static.footprints
        on = _pinned_rows(snap)
        for c in plan.clusters:
            if c.status == "placed":
                on |= set(c.rows)
        for c in plan.clusters:
            if c.parent is not None or c.id in out:
                continue
            own = _tree_rows(plan, c)
            there = {p.net for r in on - own for p in fps[r].pads if p.net in nets}
            out[c.id] = (2, -sum(1 for r in own for p in fps[r].pads if p.net in there))
        return out

    def _root_order_hooked(
        self, plan: Plan, snap: Snapshot, prog: Mapping[str, Any] | None = None
    ) -> dict[str, tuple[int, int]]:
        out = self._root_order(plan, snap, prog)
        hook = self.hooks.floor_order if self.hooks is not None else None
        return out if hook is None else dict(hook(plan, snap, dict(out)))

    @staticmethod
    def _above_person(plan: Plan, prog: Mapping[str, Any] | None) -> frozenset[str]:
        """Top-level clusters with a done ``person`` group under them (not themselves one): their body can
        only be floored where it stands, a part of it cannot move."""
        out: set[str] = set()
        for cid in sorted((prog or {}).get("bodies") or {}):
            if hand.body_kind(prog, cid) != hand.BODY_PERSON:
                continue
            up = hand.ancestors(plan, cid)
            if up:
                out.add(up[-1])
        return frozenset(out)

    @staticmethod
    def _compact_pending(plan: Plan, doc: Mapping[str, Any]) -> bool:
        """The compact step comes after the last floor and before the fill; a plan whose fill or refine is
        over already has passed it."""
        prog = doc.get("progress") or {}
        if plan.params.work_compact_budget == 0:
            return False
        return all(prog.get(k) not in ("done", "skipped") for k in ("compact", "fill", "refine"))

    @staticmethod
    def _anchor_pending(doc: Mapping[str, Any], snap: Snapshot) -> bool:
        if (doc.get("progress") or {}).get("anchors") in ("done", "skipped"):
            return False
        return bool(_site_rows(snap))

    @staticmethod
    def _refine_pending(doc: Mapping[str, Any]) -> bool:
        return (doc.get("progress") or {}).get("refine") not in ("done", "skipped")

    def _fill_rows(self, plan: Plan, doc: Mapping[str, Any]) -> list[int]:
        bodies = (doc.get("progress") or {}).get("bodies") or {}
        inside: set[str] = set()
        for b in bodies.values():
            inside |= set(b["rel"])
        rows = set(plan.loose)
        for c in plan.clusters:
            if c.status == "skipped":
                rows |= set(c.rows)
        by_key = {}
        return sorted(r for r in rows if r is not None and self._key_of(plan, r, by_key) not in inside)

    @staticmethod
    def _key_of(plan: Plan, row: int, cache: dict[int, str]) -> str:
        if not cache:
            for c in plan.clusters:
                for m in c.members:
                    if m.row is not None:
                        cache[m.row] = m.id
        return cache.get(row, f"#{row}")

    def _fill_pending(self, plan: Plan, doc: Mapping[str, Any]) -> bool:
        if (doc.get("progress") or {}).get("fill") in ("done", "skipped"):
            return False
        return bool(self._fill_rows(plan, doc))

    @staticmethod
    def _counts(plan: Plan) -> dict[str, int]:
        out: dict[str, int] = dict.fromkeys(("todo", "staged", "placed", "skipped"), 0)
        for c in plan.clusters:
            out[c.status] += 1
        return out

    def _progress_numbers(self, plan: Plan, doc: Mapping[str, Any], snap: Snapshot) -> tuple[int, int]:
        counts = self._counts(plan)
        prog = doc.get("progress") or {}
        extra_total = 1 + (1 if prog.get("anchors") in ("done", "skipped") or _site_rows(snap) else 0)
        extra_done = sum(1 for k in ("anchors", "refine") if prog.get(k) in ("done", "skipped"))
        roots = [c for c in plan.clusters if c.parent is None]
        fill = (
            1
            if (doc.get("progress") or {}).get("fill") not in ("skipped",)
            and (self._fill_rows(plan, doc) or (doc.get("progress") or {}).get("fill") == "done")
            else 0
        )
        compact = int(prog.get("compact") == "done" or self._compact_pending(plan, doc))
        total = len(plan.clusters) + len(roots) + fill + compact + extra_total
        done = counts["staged"] + counts["placed"] + counts["skipped"] + extra_done
        done += sum(1 for c in roots if c.status in ("placed", "skipped"))
        done += int(prog.get("compact") == "done")
        done += 1 if (doc.get("progress") or {}).get("fill") in ("done", "skipped") and fill else 0
        return min(done + 1, max(total, 1)), max(total, 1)

    # ------------------------------------------------------------------ preparing a step

    def _step_id(self, prog: Mapping[str, Any], phase: str, cid: str | None) -> tuple[str, str, int]:
        key = f"{phase}:{cid or 'loose'}"
        n = int(prog["attempts"].get(key, 0))
        return f"{key}:{n + 1}", key, n

    def _blocked(self, ctx: _Ctx) -> str | None:
        snap = ctx.snap
        if len(snap.placement.outline.outer.pts) < 3:
            return "no_outline"
        if self._counts(ctx.plan)["staged"] + self._counts(ctx.plan)["placed"] == 0:
            share = movable_share(snap)
            if ctx.hand_fixed:  # a hand group's parts wait for a person, they are not held parts
                n = len(snap.static.footprints)
                share = (n - len((_user_fixed(snap) - set(snap.parked)) - set(ctx.hand_fixed))) * 1000 // n
            if share < MOVABLE_MIN_PERMILLE:
                return "held"
        # copper holds every part the run could move: each step would commit nothing, so stop instead of
        # walking them to done (an anchor step still puts an anchored part or edge tab on its site first)
        anchoring = self._anchor_pending(ctx.doc, snap)
        if _copper_stop(snap) and not anchoring and self._next(ctx.plan, ctx.doc, snap) is not None:
            return "copper"
        return None

    def prepare(self, ctx: _Ctx) -> _Prepared | None:
        nxt = self._next(ctx.plan, ctx.doc, ctx.snap)
        if nxt is None:
            return None
        phase, c = nxt
        prog = self._prog(ctx.doc, ctx.plan)
        step_id, key, n = self._step_id(prog, phase, c.id if c else None)
        pkey = prep_key(ctx.snap, ctx.plan, step_id)
        if self._prep is not None and self._prep.key == pkey:
            return self._prep
        seed = step_seed(int(prog["seed"]), step_id, prog["seeds"].get(key))
        if phase == "an":
            prep = self._prepare_anchor(ctx, step_id, n)
        elif phase == "st":
            assert c is not None
            prep = self._prepare_stage(ctx, c, step_id, n, seed)
        elif phase == "fl":
            assert c is not None
            prep = self._prepare_floor(ctx, c, step_id, n, seed)
            # a breakpoint a person set; a group a person places already waits at its hand card
            if ctx.plan.ask_person_active(c.id):
                prep.view["ask_person"] = True
        elif phase == "ha":
            assert c is not None
            prep = self._prepare_hand(ctx, c, step_id, n)
        elif phase == "co":
            prep = self._prepare_compact(ctx, step_id, n)
        elif phase == "fi":
            prep = self._prepare_fill(ctx, step_id, n, seed)
        else:
            prep = self._prepare_refine(ctx, step_id, n, seed)
        if phase not in ("fl", "ha"):
            # the HARD gate counts: a step may clear more findings than it adds and still commit. Name the
            # ones it adds (fill and refine already counted them; none counted means none to name)
            if phase in ("co", "fi", "re") and not prep.view.get("new_hard"):
                prep.new_found = {}
            else:
                mv = _moves(ctx.snap, prep.poses)
                prep.new_found = self._new_hard_found(ctx, _applied(ctx.snap.placement, mv), list(mv))
            if prep.new_found:
                refs = _found_refs(ctx.snap, prep.new_found)
                prep.view["new_hard_refs"] = refs
                prep.card["new_hard_refs"] = refs
        prep.key = pkey
        self._prep = prep
        return prep

    def _chosen_found(self, ctx: _Ctx, prep: _Prepared, index: int | None) -> dict[FindingKey, int]:
        """The new HARD findings of what a board step of ``prep`` commits (a floor: candidate ``index``)."""
        if prep.phase != "floor":
            return prep.new_found or {}
        if index is None or not 0 <= index < len(prep.candidates):
            return {}
        if index not in prep.cand_found:
            cand = prep.candidates[index]
            if cand.new_hard <= 0:
                return {}
            mv = _moves(ctx.snap, dict(cand.poses))
            prep.cand_found[index] = self._new_hard_found(ctx, _applied(ctx.snap.placement, mv), list(mv))
        return prep.cand_found[index]

    # -- stage

    def _hand_findings(
        self, ctx: _Ctx, rows: Sequence[int], *, inside: bool = False
    ) -> tuple[tuple[int, int, float], dict[str, tuple[int, int, float]], list[dict[str, Any]]]:
        """The local lint of a hand group's parts: score key, per-rule counts and the HARD findings that touch
        a member (``{id, rule, refs}``, rule then refs order). ``inside``: in the group's own sub-board frame
        (the frame a stage step scores in), so a group built beside the board is not failed by the outline."""
        snap = ctx.snap
        fps = snap.static.footprints
        keys = sorted(fps[r].key for r in rows)
        if not keys:
            return (0, 0, 0.0), {}, []
        if inside:
            shapes = Shapes(snap.static)
            sides = {r: int(snap.placement.side[r]) for r in rows}
            poses = {r: _pose(snap.placement, r) for r in rows}
            x0, y0, x1, y1 = body_box(shapes, sides, poses)
            pad = HAND_SLOT_PAD_NM
            sb = sub_board(
                snap.static,
                snap.placement,
                snap.facts,
                rows,
                (x0 - pad, y0 - pad, x1 + pad, y1 + pad),
                strict=False,
            )
            obj = Objective.create(
                sb.static, sb.placement, sb.routing, strip_frozen_intent(snap.intent), snap.fab, snap.ruleset,
                sb.facts, PlaceConfig(drift_check="off"),
            )  # fmt: skip
        else:
            obj = Objective.create(
                snap.static, snap.placement, snap.routing, dict(snap.intent), snap.fab, snap.ruleset,
                snap.facts, PlaceConfig(drift_check="off"),
            )  # fmt: skip
        key, by_rule = local_lint(obj, keys)
        mine = set(keys)
        ref_of = {fp.key: fp.ref for fp in fps}
        found: list[tuple[str, tuple[str, ...]]] = []
        for rule, v in obj.tagged_violations():
            if rule.tier == "HARD" and any(i in mine for i in v.ids):
                found.append((rule.id, tuple(sorted(v.ids))))
        for v in routed_hard(obj):
            if any(i in mine for i in v.ids):
                found.append((v.rule, tuple(sorted(v.ids))))
        found.sort()
        out = [
            {"id": f"{rule}:{'+'.join(ids)}", "rule": rule, "refs": [ref_of.get(i, i) for i in ids]}
            for rule, ids in found
        ]
        return key, by_rule, out

    def _prepare_hand(self, ctx: _Ctx, c: Cluster, step_id: str, n: int) -> _Prepared:
        """The card of a hand group the run waits for: nothing to apply, a person places the group (or hands
        it back). Never answered by a model, the policy or the chat."""
        plan = ctx.plan
        prog = self._prog(ctx.doc, plan)
        rows = hand.group_rows(plan, c.id)
        inside = plan.placement_of(c.id) == "person_inside"
        key, _by_rule, _found = self._hand_findings(ctx, rows, inside=inside)
        opens = hand.open_roots(plan)
        info: dict[str, Any] = {
            "placement": plan.placement_of(c.id),
            "state": str((prog.get("hand") or {}).get(c.id, {}).get("state", "open")),
            "open": list(opens[:HAND_OPEN_KEEP]),
            "local": {"hard": int(key[0]), "soft": round(float(key[2]), 2)},
        }  # fmt: skip
        if len(opens) > HAND_OPEN_KEEP:
            info["open_more"] = len(opens) - HAND_OPEN_KEEP
        card = {**self._card_cluster(ctx, c, list(rows), ()), "hand": info,
                "note": f"a person places {c.label[:40] or c.id} in the Hand placement tab"}  # fmt: skip
        view = {"phase": "hand", "attempts": n, "local_hard": int(key[0])}
        return _Prepared(step_id, "hand", c.id, ("", "", "", (), ()), card, view, {}, rows=rows)

    def _bodies_of(self, ctx: _Ctx, kids: Sequence[Cluster]) -> tuple[list[ChildBody], set[int]]:
        """The staged bodies of ``kids`` and the rows they hold. A member the runner never moves (a lock, a
        hold, its copper) other than the lead stays out of the body, as a stage leaves it out: moving the body
        rigidly would take it along."""
        snap = ctx.snap
        bodies = self._prog(ctx.doc, ctx.plan)["bodies"]
        fixed = _fixed_rows(snap)
        out: list[ChildBody] = []
        used: set[int] = set()
        for ch in kids:
            b = bodies.get(ch.id)
            if b is None or ch.status != "staged":
                continue
            lead = snap.static.index.get(b["lead"])
            dropped = set(b.get("dropped", []))
            rows = tuple(
                sorted(
                    r
                    for k in b["rel"]
                    if k in snap.static.index
                    and k not in dropped
                    and ((r := snap.static.index[k]) == lead or r not in fixed)
                )
            )
            if lead is None or lead not in rows or not rows:
                continue
            rel = {
                snap.static.index[k]: tuple(v)
                for k, v in b["rel"].items()
                if snap.static.index.get(k) in rows
            }
            radius = {r: ctx.plan.slack_table.get(r, ctx.plan.params.slack_nm) for r in rows}
            if b.get("hand") == hand.BODY_INSIDE:  # a person's layout: rigid in every stage
                radius = dict.fromkeys(rows, 0)
            elif b.get("rigid"):
                rigid = {snap.static.index[k] for k in b["rigid"] if k in snap.static.index}
                radius = {r: 0 if r in rigid else v for r, v in radius.items()}
            out.append(ChildBody(ch.id, lead, rows, rel, radius))  # type: ignore[arg-type]
            used |= set(rows)
        return out, used

    def _ancestors_off_board(self, ctx: _Ctx) -> list[str]:
        """Top clusters above a done ``person`` group that would be floored where they stand while their own
        seed is off the board."""
        snap = ctx.snap
        out: list[str] = []
        for cid in sorted(self._above_person(ctx.plan, ctx.doc.get("progress"))):
            c = ctx.plan.cluster(cid)
            row = snap.static.index.get(c.seed) if c is not None and c.seed else None
            if c is not None and c.status != "placed" and row is not None and not self._on_board(snap, [row]):
                out.append(cid)
        return out

    def _person_below(self, ctx: _Ctx, c: Cluster) -> bool:
        """A done ``person`` group lies under ``c``."""
        prog = ctx.doc.get("progress")
        bodies = (prog or {}).get("bodies") or {}
        return any(
            hand.body_kind(prog, k) == hand.BODY_PERSON and c.id in hand.ancestors(ctx.plan, k)
            for k in bodies
        )

    def _own_rows(self, ctx: _Ctx, c: Cluster, used: set[int]) -> list[int]:
        rows = set(c.rows)
        stack = [
            ch
            for ch in (ctx.plan.cluster(i) for i in c.children)
            if ch is not None and ch.status == "skipped"
        ]
        while stack:
            s = stack.pop()
            rows |= set(s.rows)
            stack += [
                x
                for x in (ctx.plan.cluster(i) for i in s.children)
                if x is not None and x.status == "skipped"
            ]
        return sorted(rows - used)

    def _prepare_stage(self, ctx: _Ctx, c: Cluster, step_id: str, n: int, seed: int) -> _Prepared:
        snap, plan = ctx.snap, ctx.plan
        p = plan.params
        kids, used = self._bodies_of(ctx, self._eff_children(plan, c))
        rows = self._own_rows(ctx, c, used)
        seed_row = snap.static.index.get(c.seed) if c.seed else None
        if seed_row is None or seed_row in used:
            seed_row = kids[0].lead_row if kids else (rows[0] if rows else None)
        # layout_from: the members that have a counterpart in the source stand as a rigid body, as the
        # source is (a search restriction: it adds no score term); the others stage freely around it
        layout, lay_note, lay_rot = self._layout(ctx, c, rows, n)
        stage_pl = snap.placement
        if layout is not None:
            lead_x, lead_y, _ = _pose(snap.placement, layout.lead_row)
            lead_pose = (lead_x, lead_y, lay_rot)  # the copy's turn is the lead's start rotation
            arranged = rigid_poses(lead_pose, layout.rel)  # type: ignore[arg-type]
            stage_pl = _applied(snap.placement, arranged)
            kids = [*kids, layout]
            rows = [r for r in rows if r not in layout.rows]
        card_base = self._card_cluster(ctx, c, rows, kids)
        # gate-neutral staging: a part already on the board is never taken off it (that adds a HARD-OUTLINE
        # finding and the step's HARD gate would roll it back). A seed or a child body on the board builds
        # the cluster in place; a loose member on the board stays where it is, out of the body.
        on = self._on_board(snap, [*rows, *(r for k in kids for r in k.rows)])
        at = p.staging_at
        stay: list[int] = []
        # an untrusted placement keeps nothing where it was found: stage_cluster stages every movable member
        # fresh (beside, or placed constructively in place when beside would add HARD findings)
        fresh = p.placement == "untrusted"
        if at != "in_place" and seed_row is not None and not fresh:
            if seed_row in on or any(r in on for k in kids for r in k.rows):
                at = "in_place"
            else:
                stay = sorted(r for r in on if r in rows)
        if self._person_below(ctx, c):  # part of it is a person's and stays: build around it, in place
            at = "in_place"
        if _redo_stage(plan, ctx.doc, c) and seed_row is not None and seed_row in on:
            at, stay = "in_place", []  # placed again: its parts are on the board, staged where they stand
        if seed_row is None:
            view = {"phase": "stage", "attempts": n, "local_hard": 0, "members": 0, "kind": "leaf"}
            return _Prepared(step_id, "stage", c.id, ("", "", "", (), ()), {**card_base, "note": "no resolved members"},  # noqa: E501
                             view, {}, rows=())  # fmt: skip
        fences: tuple[FenceSpec, ...] = ()
        if seed_row in _pinned_rows(snap) and self._in_region(ctx, seed_row):
            # a fixed seed: the cluster is built where it stands and never floored, so its members keep to
            # their regions now (a movable seed's body goes to its region on the floor)
            fences = self._fences(ctx, [*rows, *(r for k in kids for r in k.rows)])
        req = StageRequest(
            rows=tuple(rows),
            seed_row=seed_row,
            children=tuple(kids),
            at=at,  # type: ignore[arg-type]
            seed=seed,
            budget=p.split_stage_budget,
            time_cap_s=p.stage_cap_ms / 1000.0,
            tether_permille=p.permille("assemble"),
            frozen=tuple(sorted(set(snap.frozen) | set(stay) | snap.copper_held)),
            copper_in_frozen=True,
            fresh=fresh,
            fences=fences,
        )
        memo_key = stage_key(c.id, seed, plan.plan_hash, snap.state_hash, req)
        res = self.stage_memo.get(memo_key) if self.stage_memo is not None else None
        if res is None:
            try:
                res = stage_cluster(
                    snap.static,
                    stage_pl,
                    snap.routing,
                    snap.intent,
                    snap.fab,
                    snap.ruleset,
                    snap.facts,
                    req,
                    clock=self.clock,
                )
            except NoStagingSpace as exc:
                raise AssemblyError("no_staging_space", str(exc)) from exc
            if self.stage_memo is not None:
                self.stage_memo.put(memo_key, res)
        lay_kept = False
        if layout is not None:
            lost = self._layout_kept(res.poses, layout, res.fixed_rows)
            lay_kept = lost is None
            lay_note = lost or lay_note
        hard, soft = res.local_key[0], res.local_key[2]
        by_rule = sorted(res.local_by_rule.items(), key=lambda kv: (-kv[1][0], kv[0]))
        local = {
            "hard": int(hard),
            "soft": round(float(soft), 2),
            "by_rule": {k: int(v[0]) for k, v in by_rule[:3]},
        }
        members = len(rows) + sum(len(k.rows) for k in kids)
        view = {
            "phase": "stage", "attempts": n, "local_hard": int(hard), "members": members,
            "kind": "block" if (c.kind == "block" or c.children) else "leaf",
            "time_capped": res.time_capped, "out_of_budget": res.out_of_budget,
        }  # fmt: skip
        card = {**card_base, "local": local}
        if res.at == "in_place":
            fresh_note = "placed fresh in place"
            card["note"] = fresh_note if fresh_note in res.notes else "built in place"
        if fences and res.at == "in_place":
            # a member the run could not bring in (fixed, frozen by its copper, or no free site inside); a
            # body staged beside the board (an untrusted placement) goes to its regions on the floor
            left = self._outside(ctx, _applied(snap.placement, res.poses), [r for f in fences for r in
                                 (snap.static.index[k] for k in f.members)])  # fmt: skip
            if left:
                plan = ctx.plan
                said = ", ".join(
                    f"{snap.static.footprints[r].ref} {nm_to_mm(d):.1f} mm outside {plan.row_region[r]}"
                    for r, d in sorted(left.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
                )
                card["note"] = f"{card.get('note', 'staged')}; stays out of its region: {said}"
                view["region_left"] = len(left)
        if lay_note:
            card["note"] = f"{card['note']}; {lay_note}"[:120] if card.get("note") else lay_note[:120]
        if res.time_capped:
            card["time_capped"] = True
        body_rows = tuple(
            sorted(
                set(res.poses) - set(res.fixed_rows) | ({seed_row} if seed_row in res.fixed_rows else set())
            )
        )
        body: dict[str, Any] = {"lead": seed_row, "frame": list(res.frame)}
        if layout is not None and lay_kept:  # the copied shape stays exact through the floor
            body["rigid"] = sorted(snap.static.footprints[r].key for r in layout.rows if r in body_rows)
        return _Prepared(step_id, "stage", c.id, ("", "", "", (), ()), card, view,
                         {r: res.poses[r] for r in res.poses}, rows=body_rows,
                         time_capped=res.time_capped, body=body,
                         copper=tuple(_copper_refs(snap, [*rows, *(r for k in kids for r in k.rows)])))  # fmt: skip  # noqa: E501

    def _layout(
        self, ctx: _Ctx, c: Cluster, rows: Sequence[int], n: int
    ) -> tuple[ChildBody | None, str | None, int]:
        """The rigid body ``layout_from`` asks for and a note, or ``(None, note)`` when the cluster stages
        freely: no source yet or skipped, a retry (attempt 2 and later), fewer than two members with a
        counterpart that the run may move."""
        lay = c.layout_from
        if lay is None:
            return None, None, 0
        plan, snap = ctx.plan, ctx.snap
        if n >= 1:
            return None, "layout not kept", 0
        src = plan.cluster(lay.cluster)
        if src is None or src.status == "skipped":
            return None, "layout source skipped: staged freely", 0
        if src.status == "todo":
            return None, "layout source not staged yet: staged freely", 0
        pairs = plancheck.layout_pairs(
            snap.static, sorted(_tree_rows(plan, src)), {"by": lay.by, "offset": lay.offset}
        )
        pinned = _pinned_rows(snap) | {
            i for i, fp in enumerate(snap.static.footprints) if fp.edge_tab is not None
        }
        own = set(rows)
        pl = snap.placement
        mapped = {
            s_: t
            for s_, t in sorted(pairs.items())
            if t in own and t not in pinned and int(pl.side[s_]) == int(pl.side[t])
        }
        if len(mapped) < 2:
            return None, f"layout not kept: fewer than 2 parts match {lay.cluster}", 0
        seed_row = snap.static.index.get(src.seed) if src.seed else None
        lead_s = seed_row if seed_row in mapped else min(mapped)
        poses = {s_: _pose(pl, s_) for s_ in mapped}
        rel_s = layout_rel(lead_s, poses, lay.mirror)
        rel = {mapped[s_]: v for s_, v in rel_s.items()}
        lead_t = mapped[lead_s]
        body_rows = tuple(sorted(rel))
        note = f"layout from {src.label[:30] or src.id}: {len(body_rows)} of {len(rows)} parts"
        lead_rot = layout_lead_rot(poses[lead_s][2], lay.mirror, lay.rot_deg)
        body = ChildBody(f"layout:{c.id}", lead_t, body_rows, rel, dict.fromkeys(body_rows, 0))
        return body, note, lead_rot

    @staticmethod
    def _layout_kept(poses: Mapping[int, Pose], layout: ChildBody, fixed: Sequence[int]) -> str | None:
        """A note when the staged poses no longer hold the layout's rigid shape (the stage fell back to
        building in place), else ``None``."""
        want = rigid_poses(poses[layout.lead_row], layout.rel)  # type: ignore[arg-type]
        for r in layout.rows:
            if r in fixed:
                continue
            if tuple(poses[r]) != tuple(want[r]):
                return "layout not kept: the stage changed the shape"
        return None

    @staticmethod
    def _on_board(snap: Snapshot, rows: Sequence[int]) -> set[int]:
        """Rows whose origin lies inside the outline (``flow.inputs.off_board_rows`` uses the same test)."""
        outer = snap.placement.outline.outer
        if len(outer.pts) < 3:
            return set()
        return {r for r in rows if point_in((int(snap.placement.x[r]), int(snap.placement.y[r])), outer) >= 0}

    def _card_cluster(
        self, ctx: _Ctx, c: Cluster, rows: Sequence[int], kids: Sequence[ChildBody]
    ) -> dict[str, Any]:
        snap = ctx.snap
        allrows = sorted(set(rows) | {r for k in kids for r in k.rows})
        pkg = _packages(snap.facts)
        mem = [
            [snap.static.footprints[r].ref, (snap.static.footprints[r].field("Value") or "")[:16],
             pkg.get(snap.static.footprints[r].key, "unknown")[:16]]
            for r in allrows
        ]  # fmt: skip
        ext: dict[str, int] = {}
        inside = set(allrows)
        for r in allrows:
            for pad in snap.static.footprints[r].pads:
                if pad.net:
                    ext[pad.net] = ext.get(pad.net, 0) + 1
        kinds = {str(n["name"]): str(n["kind"]) for n in snap.facts.get("nets", ()) if isinstance(n, Mapping)}
        out_nets = sorted(
            n
            for n in ext
            if kinds.get(n) == "signal"
            and any(
                pad.net == n
                for j, fp in enumerate(snap.static.footprints)
                if j not in inside
                for pad in fp.pads
            )
        )[:6]
        sl = ctx.plan.slack_table.get(allrows[0], ctx.plan.params.slack_nm) if allrows else 0
        return {
            "cluster": {
                "id": c.id, "label": c.label[:40], "kind": c.kind, "domain": c.domain, "parent": c.parent,
                "parts": len(allrows), "members": mem[:8], "more": max(0, len(mem) - 8),
                "ext_nets": out_nets, "slack_mm": round(nm_to_mm(sl), 3),
            }
        }  # fmt: skip

    # -- floor

    def _region_polygon(self, ctx: _Ctx, rid: str | None) -> Region | None:
        if rid is None:
            return None
        r = next((x for x in ctx.plan.regions if x["id"] == rid), None)
        if r is None or len(ctx.snap.placement.outline.outer.pts) < 3:
            return None
        ox, oy = ctx.snap.static.origin
        if "polygon_mm" in r:
            pts = [(mm_to_nm(x) - ox, mm_to_nm(y) - oy) for x, y in r["polygon_mm"]]
        else:
            x0, y0, x1, y1 = outline_box(ctx.snap.placement.outline)
            d = mm_to_nm(r["edge_band"]["depth_mm"])
            e = r["edge_band"]["edge"]
            pts = {
                "N": [(x0, y0), (x1, y0), (x1, y0 + d), (x0, y0 + d)],
                "S": [(x0, y1 - d), (x1, y1 - d), (x1, y1), (x0, y1)],
                "W": [(x0, y0), (x0 + d, y0), (x0 + d, y1), (x0, y1)],
                "E": [(x1 - d, y0), (x1, y0), (x1, y1), (x1 - d, y1)],
            }[e]
        return Region(Polygon(np.array(pts, dtype=np.int64)), rid)

    def _regions(self, ctx: _Ctx) -> dict[str, tuple[Region, Box | None]]:
        """Every region the plan uses, with its rectangle when it is one."""
        out: dict[str, tuple[Region, Box | None]] = {}
        for rid in sorted(set(ctx.plan.row_region.values())):
            reg = self._region_polygon(ctx, rid)
            if reg is not None:
                out[rid] = (reg, rect_of([(int(x), int(y)) for x, y in reg.polygon.pts]))
        return out

    def _fences(self, ctx: _Ctx, rows: Sequence[int] | None = None) -> tuple[FenceSpec, ...]:
        """Fences for ``rows`` (``None``: every part) that a region holds, one per region."""
        snap, plan = ctx.snap, ctx.plan
        want = set(rows) if rows is not None else None
        by: dict[str, list[str]] = {}
        for r, rid in plan.row_region.items():
            if want is None or r in want:
                by.setdefault(rid, []).append(snap.static.footprints[r].key)
        out: list[FenceSpec] = []
        regs = self._regions(ctx) if by else {}
        for rid in sorted(by):
            if rid in regs:
                pts = tuple((int(x), int(y)) for x, y in regs[rid][0].polygon.pts)
                out.append(FenceSpec(rid, pts, tuple(sorted(by[rid]))))
        return tuple(out)

    @staticmethod
    def _edge_rows(snap: Snapshot) -> set[int]:
        """Parts that hang over the board edge on purpose: edge tabs and parts anchored on an edge."""
        from copperlint.rules.builtin.hard_anchor import parse_anchors

        out = {i for i, fp in enumerate(snap.static.footprints) if fp.edge_tab is not None}
        out |= {a.row for a in parse_anchors(snap.static, snap.intent) if a.row is not None and a.edge}
        return out

    def _outside(
        self, ctx: _Ctx, pl: Placement, rows: Sequence[int] | None = None,
        regs: Mapping[str, tuple[Region, Box | None]] | None = None,
    ) -> dict[int, int]:  # fmt: skip
        """Parts (of ``rows``, else every part a region holds) whose courtyard box at ``pl`` reaches out of
        their region, with how far (nm). An edge part: what of it lies on the outline's box."""
        snap, plan = ctx.snap, ctx.plan
        regs = self._regions(ctx) if regs is None else regs
        if not regs:
            return {}
        shapes = Shapes(snap.static)
        edge = self._edge_rows(snap)
        ob = outline_box(pl.outline)
        out: dict[int, int] = {}
        for r in sorted(plan.row_region if rows is None else (x for x in rows if x in plan.row_region)):
            hit = regs.get(plan.row_region[r])
            if hit is None:
                continue
            reg, rect = hit
            b: Box | None = row_box(shapes, r, *_pose(pl, r), int(pl.side[r]))
            if r in edge and b is not None:
                b = clip_box(b, ob)
            if b is None:  # an edge part wholly off the board
                out[r] = 1
                continue
            d = box_outside(b, rect, reg.polygon)
            if d > 0:
                out[r] = d
        return out

    def _in_region(self, ctx: _Ctx, row: int) -> bool:
        """True when ``row`` lies in its region where it stands, or no region holds it."""
        return row not in self._outside(ctx, ctx.snap.placement, [row])

    def _near_rows(self, ctx: _Ctx, c: Cluster, rows: Sequence[int]) -> tuple[int, ...]:
        """The parts on the board a body of ``rows`` may stand against: the pinned parts of its own cluster
        that are not in the body, then the placed or pinned parts it shares signal nets with, then those it
        shares a local rail with (most shared pins first), at most ``NEAR_KEEP`` of the last two."""
        snap = ctx.snap
        fps = snap.static.footprints
        pinned = _pinned_rows(snap)
        body = set(rows)
        signal, rail = _tie_nets(snap)
        own = sorted((_tree_rows(ctx.plan, c) & pinned) - body, key=lambda r: fps[r].key)
        around = {r for d in ctx.plan.clusters if d.status == "placed" for r in d.rows} | pinned
        around -= body | set(own)
        mine_signal = {p.net for r in body for p in fps[r].pads if p.net is not None and p.net in signal}
        mine_rail = {p.net for r in body for p in fps[r].pads if p.net is not None and p.net in rail}

        def shared(r: int, mine: set[str]) -> int:
            return sum(1 for p in fps[r].pads if p.net in mine)

        by_signal = {r: k for r in around if (k := shared(r, mine_signal))}
        by_rail = {r: k for r in around - set(by_signal) if (k := shared(r, mine_rail))}
        tied = [
            r for found in (by_signal, by_rail) for r in sorted(found, key=lambda r: (-found[r], fps[r].key))
        ]
        return (*own, *tied[:NEAR_KEEP])

    def _quarters(self, c: Cluster) -> tuple[int, ...]:
        """The quarter turns to try, in order: the rotations hook's answer when every entry is a distinct
        quarter 0..3, else all four (an answer with any bad entry is refused whole, not trimmed)."""
        hook = self.hooks.rotations if self.hooks is not None else None
        q = tuple(hook(c)) if hook is not None else ()
        ok = bool(q) and all(type(x) is int and 0 <= x <= 3 for x in q) and len(set(q)) == len(q)
        return q if ok else (0, 1, 2, 3)

    @staticmethod
    def _redo_free(ctx: _Ctx, c: Cluster) -> set[int]:
        """Rows a floor search of ``c`` (placed again) may move: its own subtree's, or with
        ``progress.redo_scope: board`` (every top cluster placed again together, as a board variant does)
        those of every cluster still waiting to be placed again."""
        plan = ctx.plan
        prog = ctx.doc.get("progress") or {}
        out = _tree_rows(plan, c)
        if prog.get("redo_scope") == "board":
            for cid in sorted(prog.get("redo") or {}):
                d = plan.cluster(cid)
                if d is not None:
                    out |= _tree_rows(plan, d)
        return out

    def _skip_clean(self, c: Cluster, cands: Sequence[Candidate]) -> tuple[Candidate, ...]:
        """``cands`` without the first HARD-clean ones the ``floor_skip`` hook names, renumbered in order."""
        hook = self.hooks.floor_skip if self.hooks is not None else None
        k = max(0, int(hook(c))) if hook is not None else 0
        if k == 0:
            return tuple(cands)
        out: list[Candidate] = []
        for cand in cands:
            if k > 0 and cand.new_hard == 0 and int(cand.delta[0]) <= 0:
                k -= 1
                continue
            out.append(replace(cand, index=len(out)))
        return tuple(out)

    def _prepare_floor(self, ctx: _Ctx, c: Cluster, step_id: str, n: int, seed: int) -> _Prepared:
        snap, plan = ctx.snap, ctx.plan
        p = plan.params
        kids, _ = self._bodies_of(ctx, [c])
        base = self._card_cluster(ctx, c, [], kids)
        if not kids:
            # no body to search sites for: a retry (pushing placed parts aside) cannot help, so the card says
            # the eviction was tried and the policy goes on to split or skip
            view = {"phase": "floor", "attempts": n, "candidates": [], "has_children": bool(c.children),
                    "evicted": True}  # fmt: skip
            return _Prepared(
                step_id, "floor", c.id, ("", "", "", (), ()), {**base, "note": "no body"}, view, {}
            )
        body = kids[0]
        sites: tuple[Frame, ...] = ()
        if c.pattern is not None and c.channel is not None:
            at = pattern_site(
                snap.static, snap.placement, snap.intent, body, c.pattern, c.channel, self._unplaced(plan)
            )
            if at is not None:
                body, sites = at[0], (at[1],)
        # a done person_inside layout of another body is never pushed aside, not even by an evicting retry
        pinned_set = _pinned_rows(snap) | (set(ctx.hand_inside) - set(body.rows))
        redo = _redo(ctx.doc, c.id)
        free = self._redo_free(ctx, c) if redo is not None else set()
        if redo is not None:  # placed again: every part outside the clusters placed again stays where it is
            pinned_set |= set(range(len(snap.static.footprints))) - free
        pinned_rows = tuple(sorted(pinned_set))
        if not sites and self._person_below(ctx, c):  # part of the body is a person's: only where it stands
            sites = ((int(snap.placement.x[body.lead_row]), int(snap.placement.y[body.lead_row]),
                      int(snap.placement.rot[body.lead_row])),)  # fmt: skip
        stored_body = self._prog(ctx.doc, plan)["bodies"].get(c.id) or {}
        rigid_keys = {snap.static.index[k] for k in stored_body.get("rigid", ()) if k in snap.static.index}
        # a person's layout moves as one piece; so does a body whose every row is such a layout
        rigid = stored_body.get("hand") == hand.BODY_INSIDE or (
            bool(body.rows) and set(body.rows) <= rigid_keys
        )
        regs = self._regions(ctx)
        held_in: dict[str, set[int]] = {}
        for r in body.rows:
            rid = plan.row_region.get(r)
            if rid in regs:
                held_in.setdefault(rid, set()).add(r)
        regions = tuple(
            Region(regs[rid][0].polygon, rid, frozenset(rs)) for rid, rs in sorted(held_in.items())
        )
        req = BodyRequest(
            body=body,
            region=self.hooks.region(c) if self.hooks is not None and self.hooks.region is not None else None,
            quarter_order=self._quarters(c),
            target=self.hooks.target(c) if self.hooks is not None and self.hooks.target is not None else None,
            regions=regions,
            edge_rows=tuple(sorted(self._edge_rows(snap) & set(body.rows))),
            fences=self._fences(ctx),
            near_rows=self._near_rows(ctx, c, body.rows),
            k=p.place_k,
            sites_max=p.place_sites_max,
            settle_budget=p.place_settle_budget,
            seed=seed,
            attempt=n,
            tether_permille=p.permille("floorplan"),
            frozen=pinned_rows,
            copper_in_frozen=True,
            time_cap_s=p.stage_cap_ms / 1000.0,
            evict=n > 0,
            sites_only=sites,
            settle=not rigid,
        )
        memo_key = floor_key(c.id, seed, plan.plan_hash, snap.state_hash, req)
        cands = self.stage_memo.get_floor(memo_key) if self.stage_memo is not None else None
        if cands is None:
            cands = body_candidates(
                snap.static,
                snap.placement,
                snap.routing,
                snap.intent,
                snap.fab,
                snap.ruleset,
                snap.facts,
                req,
                clock=self.clock,
            )
            if self.stage_memo is not None:
                self.stage_memo.put_floor(memo_key, cands)
        cands = self._skip_clean(c, cands)
        ox, oy = snap.static.origin
        rows_c = [
            {
                "i": k.index,
                "at_mm": [round(nm_to_mm(k.frame[0] + ox), 3), round(nm_to_mm(k.frame[1] + oy), 3)],
                "rot_deg": round(k.frame[2] / 1000.0, 1),
                "d": {"hard": int(k.delta[0]), "soft": round(float(k.delta[2]), 2)},
                "new_hard": int(k.new_hard),
                "out_of_slack": int(k.out_of_slack),
                "near": (
                    snap.static.footprints[snap.static.index[k.near]].ref
                    if k.near is not None and k.near in snap.static.index
                    else None
                ),
            }
            for k in cands
        ]  # fmt: skip
        view = {
            "phase": "floor", "attempts": n, "has_children": bool(c.children),
            "candidates": [{"index": k.index, "new_hard": k.new_hard, "d_hard": int(k.delta[0])} for k in cands],  # noqa: E501
        }  # fmt: skip
        capped = any(k.time_capped for k in cands)
        view["time_capped"] = capped
        view["evicted"] = n > 0
        # a shown candidate that adds HARD findings names them (it may still clear more: the gate counts)
        cand_found: dict[int, dict[FindingKey, int]] = {}
        for k, row in zip(cands[:5], rows_c[:5], strict=True):
            if k.new_hard > 0:
                mv = _moves(snap, dict(k.poses))
                cand_found[k.index] = self._new_hard_found(ctx, _applied(snap.placement, mv), list(mv))
                if cand_found[k.index]:
                    row["new_hard_refs"] = _found_refs(snap, cand_found[k.index], 2)
        card = {**base, "candidates": rows_c[:5]}
        if redo is not None:
            card["redo"] = str(redo.get("how"))
            view["out_of_scope"] = len(snap.static.footprints) - len(free)
        if regions and not cands:
            sides = {r: int(snap.placement.side[r]) for r in body.rows}
            bb = body_box(Shapes(snap.static), sides, rigid_poses((0, 0, 0), body.rel))
            names = ", ".join(sorted(held_in))
            card["note"] = (
                f"no site inside region {names} holds the body"
                f" ({nm_to_mm(bb[2] - bb[0]):.1f} x {nm_to_mm(bb[3] - bb[1]):.1f} mm)"
            )[:120]
            view["no_region_site"] = True
        if capped:
            card["time_capped"] = True
        rel = self._prog(ctx.doc, plan)["bodies"].get(c.id, {}).get("rel", {})
        copper = _copper_refs(snap, [r for k in rel if (r := snap.static.index.get(k)) is not None])
        return _Prepared(step_id, "floor", c.id, ("", "", "", (), ()), card, view, {}, rows=body.rows,
                         time_capped=capped, candidates=cands, copper=tuple(copper),
                         cand_found=cand_found)  # fmt: skip

    @staticmethod
    def _unplaced(plan: Plan) -> set[int]:
        """Rows under a top cluster the run has still to place."""
        out: set[int] = set()
        stack = [c for c in plan.clusters if c.parent is None and c.status in ("todo", "staged")]
        while stack:
            c = stack.pop()
            out |= set(c.rows)
            stack += [x for x in (plan.cluster(i) for i in c.children) if x is not None]
        return out

    # -- anchor

    def _prepare_anchor(self, ctx: _Ctx, step_id: str, n: int) -> _Prepared:
        snap = ctx.snap
        poses, notes = snap_sites(
            snap.static, snap.placement, snap.routing, dict(snap.intent), snap.fab, snap.ruleset, snap.facts,
            PlaceConfig(mode="improve", held=_held_keys(snap), move_routed=True, drift_check="off"),
        )  # fmt: skip
        poses = {r: p for r, p in poses.items() if r in _site_rows(snap)}
        # the snap sees the parts their copper holds as held: say why they stay (a lock or hold says so)
        by_copper = {
            snap.static.footprints[r].ref for r in snap.copper_held - (_user_fixed(snap) - set(snap.parked))
        }
        notes = [
            s.replace("part is locked or held", "its tracks hold it") if s.split(":")[0] in by_copper else s
            for s in notes
        ]
        notes = [*notes, *self._tabs_in_regions(ctx, poses)]
        refs = [snap.static.footprints[r].ref for r in sorted(poses)]
        card: dict[str, Any] = {
            "cluster": {"id": "anchors", "label": "anchors and edge connectors", "kind": "anchor",
                        "domain": None, "parent": None, "parts": len(poses),
                        "members": [[r, "", ""] for r in refs[:8]],
                        "more": max(0, len(refs) - 8), "ext_nets": [], "slack_mm": 0.0},
            "note": (f"{len(poses)} parts to their anchor or the board edge" + (f"; {notes[0]}" if notes else ""))[:120],  # noqa: E501
        }  # fmt: skip
        view = {"phase": "anchor", "attempts": n}
        rows = tuple(sorted(poses))
        why = frozen_rows(snap.static, snap.placement, snap.intent)
        sites = {r for r, w in why.items() if w == "anchor"}
        sites |= {i for i, fp in enumerate(snap.static.footprints) if fp.edge_tab is not None}
        return _Prepared(step_id, "anchor", None, ("", "", "", (), ()), card, view, poses, rows=rows,
                         copper=tuple(_copper_refs(snap, sites)))  # fmt: skip

    def _tabs_in_regions(self, ctx: _Ctx, poses: dict[int, Pose]) -> list[str]:
        """Put each movable edge tab that a region holds on the board edge inside that region (the snap puts
        it on the nearest edge from where it stands): of the edge sites nearest the points of a lattice over
        the region's box, the one inside the region nearest the part and clear of the parts this step already
        put down (the other tabs, the snapped anchors). Updates ``poses``; returns notes for the tabs that
        found no such site."""
        from copperlint.rules.builtin.hard_anchor import parse_anchors
        from copperlint.solver.place.edge_tabs import tab_site

        snap, plan = ctx.snap, ctx.plan
        anchored = {a.row for a in parse_anchors(snap.static, snap.intent) if a.row is not None}
        fixed = _fixed_rows(snap)
        tabs = [
            r for r, fp in enumerate(snap.static.footprints)
            if fp.edge_tab is not None and r in plan.row_region and r not in anchored and r not in fixed
        ]  # fmt: skip
        if not tabs:
            return []
        regs = self._regions(ctx)
        shapes = Shapes(snap.static)
        pl0 = snap.placement
        ob = outline_box(pl0.outline)

        def box_at(r: int, pose: Pose) -> Box | None:
            return shapes.both(r, *pose, int(pl0.side[r]))

        def out_of(r: int, pose: Pose, reg: tuple[Region, Box | None]) -> bool:
            b = box_at(r, pose)
            cut = clip_box(b, ob) if b is not None else None  # an edge tab: what lies on the board counts
            return cut is None or box_outside(cut, reg[1], reg[0].polygon) > 0

        # boxes of the parts this step puts down; a tab moved below replaces its own entry
        taken: dict[int, Box] = {q: b for q, pose in poses.items() if (b := box_at(q, pose)) is not None}
        notes: list[str] = []
        for r in tabs:
            rid = plan.row_region[r]
            fp = snap.static.footprints[r]
            reg = regs.get(rid)
            x, y, rot = poses.get(r, _pose(pl0, r))
            side = int(pl0.side[r])
            others = [b for q, b in taken.items() if q != r]

            def clear(pose: Pose, r: int = r, others: list[Box] = others) -> bool:
                b = box_at(r, pose)
                return b is None or not any(boxes_overlap(b, o) for o in others)

            if reg is None or (not out_of(r, (x, y, rot), reg) and clear((x, y, rot))):
                continue
            best: tuple[int, Pose] | None = None
            # the edge site nearest each point of a lattice over the region's box; the one nearest to where
            # the part is now, inside the region and clear of the parts already put down, wins
            pts = reg[0].polygon.pts
            x0, y0 = int(pts[:, 0].min()), int(pts[:, 1].min())
            x1, y1 = int(pts[:, 0].max()), int(pts[:, 1].max())
            tried: set[Pose] = set()
            for i in range(TAB_STEPS + 1):
                for j in range(TAB_STEPS + 1):
                    px, py = x0 + (x1 - x0) * i // TAB_STEPS, y0 + (y1 - y0) * j // TAB_STEPS
                    site = tab_site(fp, pl0.outline, px, py, rot, side)
                    if site is None or site in tried:
                        continue
                    tried.add(site)
                    if out_of(r, site, reg) or not clear(site):
                        continue
                    d2 = (site[0] - x) ** 2 + (site[1] - y) ** 2
                    if best is None or (d2, site) < best:
                        best = (d2, site)
            if best is not None:
                poses[r] = best[1]
                if (b := box_at(r, best[1])) is not None:
                    taken[r] = b
            else:
                notes.append(f"{fp.ref}: no board edge inside region {rid} takes its edge tab")
        return notes

    # -- compact

    def _prepare_compact(self, ctx: _Ctx, step_id: str, n: int) -> _Prepared:
        """Move whole placed root bodies toward the parts on the board and the bodies they are tied to."""
        snap, plan = ctx.snap, ctx.plan
        stored = self._prog(ctx.doc, plan)["bodies"]
        pinned = _pinned_rows(snap) | set(snap.frozen)
        signal, rail = _tie_nets(snap)
        nets = signal | rail
        fps = snap.static.footprints
        rows_of: dict[str, tuple[int, ...]] = {}
        for c in self._roots(plan):
            b = stored.get(c.id)
            if c.status != "placed" or b is None:
                continue
            dropped = set(b.get("dropped", []))
            rows = tuple(
                sorted(snap.static.index[k] for k in b["rel"] if k in snap.static.index and k not in dropped)
            )
            if rows and not (_tree_rows(plan, c) | set(rows)) & pinned:
                rows_of[c.id] = rows
        mine = {c: {p.net for r in rows for p in fps[r].pads if p.net in nets} for c, rows in rows_of.items()}
        bodies: list[CompactBody] = []
        for cid, rows in sorted(rows_of.items()):
            pins = {
                o: sum(1 for r in rr for p in fps[r].pads if p.net in mine[cid])
                for o, rr in rows_of.items()
                if o != cid
            }
            tied = sorted((o for o, k in pins.items() if k > 0), key=lambda o: (-pins[o], o))
            bodies.append(CompactBody(cid, rows, tuple(tied[:TIED_KEEP])))
        before = self._outside(ctx, snap.placement)
        regs = self._regions(ctx)

        def in_regions(pl: Placement, rows: Sequence[int]) -> bool:
            after = self._outside(ctx, pl, rows, regs)
            return all(d <= before.get(r, 0) for r, d in after.items())

        res = compact_bodies(
            snap.static, snap.placement, snap.routing, dict(snap.intent), snap.fab, snap.ruleset, snap.facts,
            bodies, allowed=in_regions, budget=plan.params.work_compact_budget, clock=self.clock,
            time_cap_s=self.max_step_cap_s,
        )  # fmt: skip
        poses = dict(res.poses)
        new_hard = self._new_hard(ctx, _applied(snap.placement, poses), list(poses))
        parts = sum(len(b.rows) for b in bodies)
        spread = (
            "" if res.spread_before is None or res.spread_after is None
            else f"; spread {res.spread_before:.2f} \u2192 {res.spread_after:.2f}"
        )  # fmt: skip
        card: dict[str, Any] = {
            "cluster": {"id": "board", "label": "bodies", "kind": "compact", "domain": None, "parent": None,
                        "parts": parts, "members": [], "more": parts, "ext_nets": [], "slack_mm": 0.0},
            "local": {"hard": res.hard, "soft": round(res.soft, 2), "by_rule": {}},
            "note": f"{res.moved} of {len(bodies)} bodies moved{spread}",
        }  # fmt: skip
        if res.time_capped:
            card["time_capped"] = True
        view = {"phase": "compact", "attempts": n, "bodies": len(bodies), "moved": res.moved,
                "new_hard": new_hard, "out_of_budget": res.out_of_budget,
                "time_capped": res.time_capped}  # fmt: skip
        rows_all = tuple(sorted(r for b in bodies for r in b.rows))
        return _Prepared(step_id, "compact", None, ("", "", "", (), ()), card, view, poses, rows=rows_all,
                         time_capped=res.time_capped, copper=tuple(_copper_refs(snap, rows_all)))  # fmt: skip

    # -- fill and refine

    def _scoped_place(
        self, ctx: _Ctx, *, mode: str, scope: Sequence[str], tethers: tuple[tuple[str, int, int, int], ...],
        budget: int, cap_s: float, seed: int, start: Placement | None = None, nearest_site: bool = False,
    ) -> tuple[Any, int]:  # fmt: skip
        """A scoped placer run over the snapshot; the result and the number of HARD findings it adds among the
        parts it moved (findings not in the start state). Every part a region holds is fenced in it."""
        from copperlint.solver.place import place

        snap = ctx.snap
        cfg = PlaceConfig(
            mode=mode,  # type: ignore[arg-type]
            seed=seed,
            held=tuple(
                sorted({*_held_keys(snap), *(snap.static.footprints[r].key for r in ctx.hand_inside)})
            ),
            move_routed=True,  # the held keys carry the copper holds (none for a part a step put on copper)
            scope=tuple(scope),
            tethers=tethers,
            max_candidates=budget,
            nearest_site=nearest_site
            or bool(
                self.hooks is not None
                and self.hooks.nearest_site is not None
                and self.hooks.nearest_site(mode)
            ),
            drift_check="off",
            time_cap_s=cap_s,
            fences=self._fences(ctx),
        )
        res = place(
            snap.static, snap.placement if start is None else start, snap.routing, dict(snap.intent),
            snap.fab,
            snap.ruleset, snap.facts, cfg, clock=self.clock,
        )  # fmt: skip
        moved = [r for r in range(snap.placement.n) if _pose(res.placement, r) != _pose(snap.placement, r)]
        return res, self._new_hard(ctx, res.placement, moved)

    @staticmethod
    def _repair_rows(ctx: _Ctx, pl: Placement, pinned: set[int]) -> list[int]:
        """Movable parts in a HARD finding of ``pl``, and the movable parts whose boxes overlap theirs."""
        snap = ctx.snap
        obj = Objective.create(snap.static, pl, snap.routing, dict(snap.intent), snap.fab, snap.ruleset,
                               snap.facts, PlaceConfig(drift_check="off"))  # fmt: skip
        idx = snap.static.index
        found = [*obj.hard_violations(), *routed_hard(obj)]
        bad = {idx[k] for v in found for k in v.ids if k in idx} - pinned
        shapes = Shapes(snap.static)

        def box(r: int) -> Any:
            return shapes.both(r, *_pose(pl, r), int(pl.side[r]))

        boxes = [b for b in (box(r) for r in sorted(bad)) if b is not None]
        out = set(bad)
        for r in range(pl.n):
            if r in pinned or r in out:
                continue
            b = box(r)
            if b is not None and any(boxes_overlap(b, o) for o in boxes):
                out.add(r)
        return sorted(out)

    @staticmethod
    def _new_hard(ctx: _Ctx, after: Placement, moved: Sequence[int]) -> int:
        return sum(Assembler._new_hard_found(ctx, after, moved).values())

    @staticmethod
    def _new_hard_found(ctx: _Ctx, after: Placement, moved: Sequence[int]) -> dict[FindingKey, int]:
        """HARD findings (per rule and parts) among the ``moved`` parts that the start state does not have."""
        if not moved:
            return {}
        snap = ctx.snap
        cfg = PlaceConfig(drift_check="off")
        args = (snap.routing, dict(snap.intent), snap.fab, snap.ruleset, snap.facts, cfg)

        # the routing-tier HARD rules (VIA-IN-PAD) count too: the placer loop does not see them, the gate does
        def found(pl: Placement) -> list[FindingKey]:
            obj = Objective.create(snap.static, pl, *args)
            return violation_keys((*obj.hard_violations(), *routed_hard(obj)))

        if ctx.start_found is None:
            ctx.start_found = found(snap.placement)
        keys = {snap.static.footprints[r].key for r in moved}

        def counts(vs: list[FindingKey]) -> dict[FindingKey, int]:
            return finding_counts(k for k in vs if keys & set(k[1]))

        after_n, before_n = counts(found(after)), counts(ctx.start_found)
        return {k: n - before_n.get(k, 0) for k, n in after_n.items() if n > before_n.get(k, 0)}

    @staticmethod
    def _gate_key(ctx: _Ctx, res: Any) -> tuple[Any, ...]:
        """A placer result's score key with the routing-tier HARD findings (which the loop leaves out) added
        to its HARD count, as the commit gate counts them."""
        snap = ctx.snap
        routed = routed_hard_at(snap.static, res.placement, snap.routing, dict(snap.intent), snap.fab,
                                snap.ruleset, snap.facts)  # fmt: skip
        return with_routed(res.key_after, routed)

    def _prepare_fill(self, ctx: _Ctx, step_id: str, n: int, seed: int) -> _Prepared:
        from copperlint.flow.inputs import off_board_rows

        snap, plan = ctx.snap, ctx.plan
        rows = self._fill_rows(plan, ctx.doc)
        keys = [snap.static.footprints[r].key for r in rows]
        off = set(off_board_rows(snap.static, snap.placement))
        # constructive placement when most parts are off the board; improve mode only moves parts one by one
        mode = "scratch" if 2 * sum(1 for r in rows if r in off) >= len(rows) else "improve"
        scope = list(keys)
        tethers: tuple[tuple[str, int, int, int], ...] = ()
        # a fill that added HARD findings among its parts is retried with the placed bodies loosened
        with_slack = plan.params.fill_with_slack or n > 0
        if with_slack:
            tl = []
            for c in plan.clusters:
                if c.status == "placed":
                    for r in c.rows:
                        if r not in rows and r not in ctx.hand_inside:
                            scope.append(snap.static.footprints[r].key)
                            x, y, _ = _pose(snap.placement, r)
                            tl.append((snap.static.footprints[r].key, x, y, plan.slack_nm(r, "fill") or 0))
            tethers = tuple(tl)
        res, new_hard = self._scoped_place(
            ctx, mode=mode, scope=scope, tethers=tethers,
            budget=plan.params.work_budget(plan.params.work_fill_budget, len(scope)),
            cap_s=self.max_step_cap_s, seed=seed, nearest_site=True,
        )  # fmt: skip
        poses = {r: _pose(res.placement, r) for r in res.moved}
        loosened = " with loosened bodies" if with_slack else ""
        # a part a region holds that the fill could not put in it stays where it was: a person decides (a
        # held part is the person's already; an anchored part or an edge connector stays on the site the
        # anchor step chose, which said so if no site was inside: the summary still lists them; a part the
        # fill's run kept, such as one its copper holds, no answer moves either)
        pinned = _pinned_rows(snap)
        kept = res.constraints.reasons
        movable = [r for r in rows if r not in pinned and not kept[r]]
        full = sorted({plan.row_region[r] for r in self._outside(ctx, res.placement, movable)})
        card: dict[str, Any] = {
            "cluster": {"id": "loose", "label": "loose parts", "kind": "fill", "domain": None, "parent": None,
                        "parts": len(rows), "members": [], "more": len(rows), "ext_nets": [], "slack_mm": 0.0},  # noqa: E501
            "local": {"hard": new_hard, "soft": 0.0, "by_rule": {}},
            "note": f"{mode} placement of {len(rows)} loose parts{loosened};"
                    f" {len(res.unplaceable)} unplaceable; {new_hard} new HARD",
        }  # fmt: skip
        if full:
            card["note"] = (f"no room in region {', '.join(full)} for all its parts; " + card["note"])[:120]
        if not res.deterministic:
            card["time_capped"] = True
        view = {"phase": "fill", "attempts": n, "new_hard": new_hard, "with_slack": with_slack,
                "time_capped": not res.deterministic}  # fmt: skip
        if full:
            view["region_full"] = full
        return _Prepared(step_id, "fill", None, ("", "", "", (), ()), card, view, poses, rows=tuple(rows),
                         time_capped=not res.deterministic, fill_rows=tuple(rows),
                         copper=tuple(_copper_refs(snap, rows)))  # fmt: skip

    def _prepare_refine(self, ctx: _Ctx, step_id: str, n: int, seed: int) -> _Prepared:
        snap, plan = ctx.snap, ctx.plan
        pinned = _pinned_rows(snap) | set(ctx.hand_inside)
        rows = [r for r in range(len(snap.static.footprints)) if r not in pinned]
        cap = self.max_step_cap_s
        prm = plan.params

        def budget(parts: int) -> int:
            return prm.work_budget(prm.work_refine_budget, parts)

        res, new_hard = self._scoped_place(
            ctx, mode="improve", scope=[snap.static.footprints[r].key for r in rows], tethers=(),
            budget=budget(len(rows)), cap_s=cap, seed=seed,
        )  # fmt: skip
        # a run the safety stop cut makes the whole step not reproducible, whichever run's result is kept
        capped = not res.deterministic
        repaired = False
        key = self._gate_key(ctx, res)
        # HARD left that moving one part at a time cannot clear (a large part with no free floor): place the
        # parts in those findings and the parts their boxes overlap again, constructively; if HARD is still
        # left, every movable part (the whole-board scratch run). The better result by the score key wins.
        for level in ("local", "all"):
            if key[0] == 0:
                break
            again = self._repair_rows(ctx, res.placement, pinned) if level == "local" else rows
            if not again:
                continue
            # the scratch run starts with those parts lifted off the board (its constructive stage is kept
            # only when it beats the start, which a crowded on-board start would always win)
            res2, nh2 = self._scoped_place(
                ctx, mode="scratch", scope=[snap.static.footprints[r].key for r in again], tethers=(),
                budget=budget(len(again)), cap_s=cap, seed=seed, start=_lifted(res.placement, again),
            )  # fmt: skip
            capped = capped or not res2.deterministic
            key2 = self._gate_key(ctx, res2)
            if key2 < key:
                res, key, new_hard, repaired = res2, key2, nh2, True
        if new_hard > 0:
            # the placer loop does not see the routing-tier HARD rules: a part it moves onto a via
            # (VIA-IN-PAD) would have the gate roll the whole step back. Run again from the start with the
            # moved parts in the new findings kept where they stood before the step, as long as another part
            # turns up in one; the best result wins, only with no more HARD on the board and fewer new
            # findings (the commit gate still decides).
            stay: set[int] = set()
            last = res
            idx = snap.static.index
            for _ in range(REFINE_STAY_ROUNDS):
                moved = [r for r in rows if _pose(last.placement, r) != _pose(snap.placement, r)]
                found = self._new_hard_found(ctx, last.placement, moved)
                more = {idx[k] for f in found for k in f[1] if k in idx} & set(moved)
                if not more:
                    break
                stay |= more
                last, nh2 = self._scoped_place(
                    ctx, mode="improve", scope=[snap.static.footprints[r].key for r in rows if r not in stay],
                    tethers=(), budget=budget(len(rows)), cap_s=cap, seed=seed,
                )  # fmt: skip
                capped = capped or not last.deterministic
                key2 = self._gate_key(ctx, last)
                if (key2[0], nh2, key2) < (key[0], new_hard, key):
                    res, key, new_hard, repaired = last, key2, nh2, False
                if nh2 == 0:
                    break
        poses = {
            r: _pose(res.placement, r)
            for r in range(snap.placement.n)
            if _pose(res.placement, r) != _pose(snap.placement, r)
        }
        card: dict[str, Any] = {
            "cluster": {"id": "board", "label": "whole board", "kind": "refine", "domain": None,
                        "parent": None, "parts": len(rows), "members": [], "more": len(rows), "ext_nets": [],
                        "slack_mm": 0.0},
            "local": {"hard": int(key[0]), "soft": round(float(key[2]), 2),
                      "by_rule": {}},
            "note": f"improve placement of {len(rows)} parts, bodies released; {len(poses)} moved"
                    + ("; HARD parts placed again" if repaired else ""),
        }  # fmt: skip
        if capped:
            card["time_capped"] = True
        view = {"phase": "refine", "attempts": n, "new_hard": new_hard, "time_capped": capped}
        return _Prepared(step_id, "refine", None, ("", "", "", (), ()), card, view, poses, rows=tuple(rows),
                         time_capped=capped, copper=tuple(_copper_refs(snap)))  # fmt: skip

    # ------------------------------------------------------------------ cards

    def card(self) -> dict[str, Any]:
        ctx = self._load()
        if ctx is None:
            return self._base(
                {
                    "status": "blocked",
                    "blocked": "no_plan",
                    "answers": [],
                    "default": "",
                    "needs_person": False,
                },
                None,
                None,
            )
        return self._card_of(ctx)

    def _base(self, body: dict[str, Any], ctx: _Ctx | None, prep: _Prepared | None) -> dict[str, Any]:
        snap = ctx.snap if ctx else None
        out = {
            "kind": "card",
            "plan_hash": ctx.plan.plan_hash if ctx else None,
            "state_hash": snap.state_hash if snap else None,
        }
        if ctx is not None and ctx.overridden:  # the switch, not the plan file, makes this run start fresh
            out.update(found_placement="ignore", placement_effective="untrusted")
        out.update(body)
        return out

    def _card_of(self, ctx: _Ctx) -> dict[str, Any]:
        blocked = self._blocked(ctx)
        n, of = self._progress_numbers(ctx.plan, ctx.doc, ctx.snap)
        if blocked:
            card = self._base(
                {"step_id": None, "n": n, "of": of, "phase": "stage", "status": "blocked", "blocked": blocked,
                 "answers": [], "default": "", "attempt": 0, "needs_person": False, "time_capped": False, "note": ""},  # noqa: E501
                ctx, None,
            )  # fmt: skip
            if blocked == "copper":
                card.update(note=_copper_note(ctx.snap), copper_held=_copper_refs(ctx.snap)[:12])
            return card
        prep = self.prepare(ctx)
        if prep is None:
            return self._base(
                {"step_id": None, "n": n, "of": of, "phase": "fill", "status": "done", "answers": [],
                 "default": "", "attempt": 0, "needs_person": False, "time_capped": False, "note": ""},
                ctx, None,
            )  # fmt: skip
        prog = self._prog(ctx.doc, ctx.plan)
        held_members = sorted(set(prog.get("held", [])))
        refs = [
            ctx.snap.static.footprints[ctx.snap.static.index[k]].ref
            for k in held_members
            if k in ctx.snap.static.index
        ]
        answers = ANSWERS[prep.phase]
        view = dict(prep.view)
        dec = policy.decide(view)
        default: str | None = {"stop": "skip"}.get(dec.action, dec.action)
        if view.get("region_full"):  # what fits is placed; the rest stays where it was
            default = "accept"
        if default not in answers:
            default = answers[0]
        if prep.phase == "hand":  # no default: a person places the group
            default = None
        attempt = int(view.get("attempts", 0)) + 1
        card: dict[str, Any] = {
            "step_id": prep.step_id, "card_id": _prep_card_id(prep), "n": n, "of": of, "phase": prep.phase,
            "status": "ready",
            **{k: v for k, v in prep.card.items()},
            "answers": answers, "default": default, "attempt": attempt,
            "needs_person": _person_due(prog, prep.step_id.rsplit(":", 1)[0], view),
            "time_capped": bool(prep.time_capped), "note": prep.card.get("note", ""),
        }  # fmt: skip
        n_new = sum((prep.new_found or {}).values())
        if n_new and prep.phase != "fill":  # the fill's note counts them already
            card["note"] = (_new_note(n_new) + (f"; {card['note']}" if card["note"] else ""))[:120]
        if prep.time_capped:  # the wall-clock safety stop cut the step: say so first, the note may be cut
            card["note"] = (TIME_NOTE + str(card["note"]))[:120]
        if dec.action == "choose" and dec.candidate is not None:
            card["default_index"] = dec.candidate
        if refs:
            card["held_members"] = refs[:12]
        if prep.copper:
            card["copper_held"] = list(prep.copper[:12])
        opens = hand.open_roots(ctx.plan)
        if opens and prep.phase != "hand":  # a chat sees what waits
            card["hand_open"] = list(opens[:HAND_OPEN_KEEP])
        card = self._base(card, ctx, prep)
        return self._shrink(card)

    @staticmethod
    def _size(x: Any) -> int:
        return len(json.dumps(x, separators=(",", ":"), ensure_ascii=False))

    def _shrink(self, card: dict[str, Any]) -> dict[str, Any]:
        """Bring the card under its byte budget, dropping detail in a fixed order."""
        cl = card.get("cluster")
        steps: list[Callable[[], None]] = []
        if isinstance(cl, dict):
            steps.append(
                lambda: cl.update(more=cl["more"] + max(0, len(cl["members"]) - 8), members=cl["members"][:8])
            )
        steps.append(
            lambda: (
                card.get("local", {}).update(
                    by_rule=dict(list(card.get("local", {}).get("by_rule", {}).items())[:1])
                )
                if "local" in card
                else None
            )
        )
        steps.append(lambda: card.update(candidates=card["candidates"][:3]) if "candidates" in card else None)
        steps.append(
            lambda: card.update(new_hard_refs=card["new_hard_refs"][:2]) if "new_hard_refs" in card else None
        )
        steps.append(lambda: card.update(note=str(card.get("note", ""))[:80]))
        if isinstance(cl, dict):
            steps.append(
                lambda: cl.update(more=cl["more"] + max(0, len(cl["members"]) - 4), members=cl["members"][:4])
            )
            steps.append(lambda: cl.update(ext_nets=cl["ext_nets"][:2]))
            steps.append(lambda: cl.update(members=[]))
        steps.append(lambda: card.update(hand_open=card["hand_open"][:3]) if "hand_open" in card else None)
        steps.append(lambda: card["hand"].update(open=card["hand"]["open"][:3]) if "hand" in card else None)
        steps.append(
            lambda: card.update(held_members=card["held_members"][:4]) if "held_members" in card else None
        )
        steps.append(
            lambda: card.update(copper_held=card["copper_held"][:4]) if "copper_held" in card else None
        )
        for s in steps:
            if self._size(card) <= CARD_BUDGET:
                break
            s()
        return card

    # ------------------------------------------------------------------ answers

    def answer(
        self, step_id: str, answer: str, *, index: int | None = None, seed: int | None = None,
        into: str | None = None, source: str = "model", expected_plan_hash: str | None = None,
        expected_card: str | None = None, login: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """Answer the current step. ``expected_plan_hash`` / ``expected_card`` (optional): the plan hash and
        the card id of the card the answer was given on, compared with this load's plan and with the card
        the current board state, plan, step and holds give (``stale_plan`` / ``stale_state``; a step the
        wall-clock safety stop cut also names its result, see ``card_id``). Without a card id an answer is
        checked only against the card this engine prepared last (``stale_state`` when the board, the plan or
        the holds changed since), which a card read in between rebuilds. Parts their
        copper holds need no key of their own: the board state hash covers the routing. ``login``: the
        window login that sent a person's answer, kept in the step's log entry (an id, never a secret)."""
        ctx = self._load()
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        if expected_plan_hash is not None and expected_plan_hash != ctx.plan.plan_hash:
            raise AssemblyError(
                "stale_plan",
                "the plan changed since the card was shown",
                details={"current_plan_hash": ctx.plan.plan_hash},
            )
        nxt = self._next(ctx.plan, ctx.doc, ctx.snap)
        if nxt is None:
            raise AssemblyError("assembly_done", "every step is done")
        blocked = self._blocked(ctx)
        if blocked:
            raise AssemblyError(
                blocked if blocked == "held" else "invalid_answer", f"the run is blocked: {blocked}"
            )
        prog = self._prog(ctx.doc, ctx.plan)
        cur_id, key, n = self._step_id(prog, nxt[0], nxt[1].id if nxt[1] else None)
        if step_id != cur_id:
            raise AssemblyError(
                "stale_step", f"step {step_id} is not current", details={"current_step_id": cur_id}
            )
        if expected_card is not None:
            # the card prepared now (the one prepared last when the key still matches): a step the safety stop
            # cut names its result, so a card of another such result is refused
            now = self.prepare(ctx)
            assert now is not None
            current_card = _prep_card_id(now)
            if expected_card != current_card:
                raise AssemblyError(
                    "stale_state",
                    "the board or the plan changed since the card was shown",
                    details={"current_card": current_card},
                    retryable=True,
                )
        if source != "person" and _person_due(prog, key, {}):
            raise AssemblyError(
                "needs_person", f"step {step_id} waits for a person's answer", details={"step_id": step_id}
            )
        prep = self._prep if (self._prep is not None and self._prep.step_id == cur_id) else None
        if prep is None:
            prep = self.prepare(ctx)
            assert prep is not None
        if source != "person" and _person_due(prog, key, prep.view):
            raise AssemblyError(
                "needs_person", f"step {step_id} waits for a person's answer", details={"step_id": step_id}
            )
        # the card answered was prepared on another board state, plan or set of holds (a part held or released
        # since): its poses were solved around other fixed parts, so it is refused like a board change
        if prep.key != prep_key(ctx.snap, ctx.plan, cur_id):
            self._prep = None
            raise AssemblyError("stale_state", "the board or the plan changed since the card", retryable=True)
        card = self._card_of(ctx)
        if answer == "restage" and nxt[0] == "fl" and source != "person":
            raise AssemblyError("invalid_answer", "restage is a person's answer, given in the window")
        window = ["restage"] if nxt[0] == "fl" and source == "person" else []
        if answer not in [*card["answers"], *window]:
            raise AssemblyError(
                "invalid_answer", f"{answer} is not allowed here; one of {', '.join(card['answers'])}"
            )
        who = f"{self.backend.actor}/{source}"
        model_agent = self.backend.actor.startswith("agent:") and source == "model"
        out: dict[str, Any] = {"step_id": step_id, "answer": answer, "moved": 0}
        phase = nxt[0]
        cl = nxt[1]
        failed = False
        if answer == "retry":
            prog["attempts"][key] = n + 1
            if seed is not None:
                prog["seeds"][f"{phase}:{cl.id if cl else 'loose'}"] = seed
            out["result"] = "edited"
            failed = True
        elif answer == "skip":
            if cl is not None:
                self._cdoc(ctx.doc, cl.id)["status"] = "skipped"
                prog["bodies"].pop(cl.id, None)
                self._drop_failures(prog, key)
            else:
                prog[{"an": "anchors", "co": "compact", "fi": "fill", "re": "refine"}[phase]] = "skipped"
            out["result"] = "skipped"
        elif answer == "restage":
            # no site holds the staged body: drop it and stage the cluster and all under it again
            assert cl is not None
            self._restage(ctx, cl, prog, key)
            out["result"] = "edited"
        elif answer == "let_ai":
            assert cl is not None
            ctx, kept = self._hand_to_ai(ctx, cl)
            prog = self._prog(ctx.doc, ctx.plan)
            out["result"] = "edited"
            if kept:
                out["kept_holds"] = kept
        elif answer in ("split", "merge_into"):
            assert cl is not None
            if source != "person" and (
                hand.in_group(ctx.plan, cl.id)
                or (answer == "merge_into" and bool(into) and hand.in_group(ctx.plan, str(into)))
            ):
                raise AssemblyError(
                    "hand_group",
                    f"{cl.label or cl.id} is in a group a person places: a person places it in the Hand "
                    "placement tab",
                )
            was = ctx.plan.region_of(cl.id)
            if answer == "merge_into" and was is not None and into and ctx.plan.region_of(into) != was:
                # its members now follow the target's region (or none)
                out["region_lost"] = sorted(m.ref or m.id for m in cl.members)
            ctx = self._edit_structure(ctx, cl, answer, into)
            prog = self._prog(ctx.doc, ctx.plan)
            out["result"] = "edited"
        else:  # accept / choose: a board step
            unrecorded, before = ctx, copy.deepcopy(ctx.doc)
            self._board_step(ctx, prep, answer, index, out, prog, key, n)
            failed = out["result"] == "rolled_back"
        if failed and model_agent:
            prog["fails"][key] = int(prog["fails"].get(key, 0)) + 1
        elif not failed and answer in ("accept", "choose", "skip", "split", "merge_into"):
            prog["fails"].pop(key, None)
        # a waiting commit is written to the plan only when accepted, and then it reads as committed
        waits = out["result"] == "pending"
        recorded = "committed" if waits else out["result"]
        entry: dict[str, Any] = {"step_id": step_id, "answer": answer, "result": recorded, "by": who}
        if login:
            entry["login"] = login
        if prep.time_capped and recorded == "committed":
            # the wall-clock safety stop cut what was committed: the board now depends on the machine's load
            entry["time_capped"] = True
            prog.setdefault("time_capped", []).append(step_id)
        if recorded == "committed" and (n_new := sum(self._chosen_found(ctx, prep, index).values())):
            # committed (the board's HARD count did not rise) with findings it did not have before
            entry["new_hard"] = n_new
            prog.setdefault("new_hard", []).append([step_id, n_new])
        prog["log"].append(entry)
        del prog["log"][:-LOG_KEEP]
        ctx.doc["progress"] = prog
        self._prep = None
        if waits:
            after = model.normalize(ctx.doc, ctx.snap.static)
            self.deferred = Deferred(int(out["txn"]["id"]), model.normalize(before, ctx.snap.static), after)
            ctx = unrecorded
            ctx.doc.clear()
            ctx.doc.update(before)
        else:
            ctx = self._save(ctx)
        out["plan_hash"] = ctx.plan.plan_hash
        out["card"] = self._card_of(self._load() or ctx)
        return out

    def _restage(self, ctx: _Ctx, c: Cluster, prog: dict[str, Any], key: str) -> None:
        """The root's staged body goes and its subtree is ``todo`` again (skipped clusters stay skipped)."""
        sub = self._subtree_of(ctx.plan, c.id)
        for x in sub:
            if ctx.plan.cluster(x).status != "skipped":  # type: ignore[union-attr]
                self._cdoc(ctx.doc, x)["status"] = "todo"
            prog["bodies"].pop(x, None)
            prog["attempts"].pop(f"st:{x}", None)
            prog["local"].pop(x, None)
        prog["attempts"].pop(key, None)
        before = _redo(ctx.doc, c.id)
        if before is None:
            return  # a first run: nothing was placed before, so no redo entry (it would freeze the floor)
        prog.setdefault("redo", {})[c.id] = {"how": "stage", "n": int(before.get("n", 0)) + 1}

    @staticmethod
    def _drop_failures(prog: dict[str, Any], key: str) -> None:
        prog["fails"].pop(key, None)

    def _board_step(
        self, ctx: _Ctx, prep: _Prepared, answer: str, index: int | None, out: dict[str, Any],
        prog: dict[str, Any], key: str, n: int,
    ) -> None:  # fmt: skip
        snap, plan = ctx.snap, ctx.plan
        if prep.phase == "floor":
            if index is None or index >= len(prep.candidates):
                raise AssemblyError("invalid_answer", "index is not a candidate")
            poses = dict(prep.candidates[index].poses)
        else:
            poses = prep.poses
        move = _moves(snap, poses)  # the last guard: no step moves a lock, a hold or a part its copper holds
        cl_now = ctx.plan.cluster(prep.cid) if prep.cid else None
        what = cl_now.label if cl_now else "bodies" if prep.phase == "compact" else "loose parts"
        label = f"copperlint: assemble {prep.phase} {what}"[:80]
        release = [r for r in move if r in snap.parked]
        if move:
            res = self.backend.commit(move, label, release, snap.state_hash)
        else:
            res = Commit(True, snap.hard, snap.hard, 0)
        result = "pending" if res.pending else "committed" if res.committed else "rolled_back"
        out.update(result=result, hard_before=res.hard_before,
                   hard_after=res.hard_after, moved=len(move) if result != "rolled_back" else 0)  # fmt: skip
        if res.txn:
            out["txn"] = res.txn
        if result == "rolled_back":
            prog["attempts"][key] = n + 1
            return
        prog["attempts"].pop(key, None)
        if move:
            _record_on_copper(prog, snap, _applied(snap.placement, move), list(move))
        if prep.phase == "stage":
            assert prep.cid is not None
            c = plan.cluster(prep.cid)
            assert c is not None
            self._cdoc(ctx.doc, c.id)["status"] = "staged"
            loc = prep.card.get("local") or {}
            prog["local"][c.id] = {"hard": int(loc.get("hard", 0)), "soft": float(loc.get("soft", 0.0))}
            final = _applied(snap.placement, move)  # as committed: a fixed row stays where it is
            lead = prep.body["lead"] if prep.body else prep.rows[0]
            rows = [r for r in prep.rows if r != lead] + [lead]
            rel = make_rel(final, lead, rows)
            frame = _pose(final, lead)
            rigid_keys: set[str] = set((prep.body or {}).get("rigid", ()))
            for ch in c.children:
                old = prog["bodies"].get(ch)
                if old is not None and hand.body_kind(prog, ch) == hand.BODY_PERSON:
                    continue  # a person's group stays its own body (its parts are held)
                if old is not None:  # a person's layout the stage kept rigid stays rigid in the parent's body
                    if old.get("hand") == hand.BODY_INSIDE:
                        rigid_keys.update(old["rel"])
                    rigid_keys.update(old.get("rigid", ()))
                prog["bodies"].pop(ch, None)
            prog["bodies"][c.id] = {
                "lead": snap.static.footprints[lead].key,
                "frame": list(frame),
                "rel": {snap.static.footprints[r].key: list(v) for r, v in sorted(rel.items())},
            }
            if rigid_keys:
                prog["bodies"][c.id]["rigid"] = sorted(rigid_keys & set(prog["bodies"][c.id]["rel"]))
            redone = _redo(ctx.doc, c.id)
            if redone is not None and redone.get("how") == "stage" and c.parent is not None:
                # a cluster inside a root, staged again where it stands: it is placed again, its parts
                # belong to the root's body (rebased to the committed poses), none of its own
                prog["bodies"].pop(c.id, None)
                for x in self._subtree_of(plan, c.id):
                    if x == c.id or plan.cluster(x).status != "skipped":  # type: ignore[union-attr]
                        self._cdoc(ctx.doc, x)["status"] = "placed"
                self._rebase(prog, snap, move)
                self._end_redo(prog, c.id)
            elif _redo_stage(plan, ctx.doc, c):
                # a cluster under one that is staged again: its moves change rows of the root's placed body
                self._rebase(prog, snap, move)
        elif prep.phase == "floor":
            assert prep.cid is not None
            cand = prep.candidates[index or 0]
            local = candidate_local(cand)
            prog["local"][prep.cid] = {"hard": int(local[0]), "soft": round(float(local[2]), 2)}
            self._rebase(prog, snap, move, also=(prep.cid,))
            self._cdoc(ctx.doc, prep.cid)["status"] = "placed"
            self._end_redo(prog, prep.cid)
            stack = list(plan.cluster(prep.cid).children)  # type: ignore[union-attr]
            while stack:
                cid = stack.pop()
                ch = plan.cluster(cid)
                if ch is not None:
                    if ch.status != "skipped":
                        self._cdoc(ctx.doc, cid)["status"] = "placed"
                    stack += list(ch.children)
        elif prep.phase == "anchor":
            prog["anchors"] = "done"
        else:
            prog[prep.phase] = "done"
            self._rebase(prog, snap, move)

    @staticmethod
    def _subtree_of(plan: Plan, cid: str) -> list[str]:
        out: list[str] = []
        stack = [cid]
        while stack:
            x = stack.pop()
            out.append(x)
            c = plan.cluster(x)
            if c is not None:
                stack += list(c.children)
        return out

    @staticmethod
    def _end_redo(prog: dict[str, Any], cid: str) -> None:
        """The cluster is placed again: its ``progress.redo`` entry goes (and the map with it when empty, so
        a plan never redone has no key)."""
        redo = prog.get("redo")
        if isinstance(redo, dict):
            redo.pop(cid, None)
            if not redo:
                prog.pop("redo", None)

    @staticmethod
    def _rebase(
        prog: dict[str, Any], snap: Snapshot, moved: Mapping[int, Pose], also: Sequence[str] = ()
    ) -> None:
        """Store each body's members as a committed step left them (frame and ``rel`` about the lead, from the
        poses the step committed, ``moved``), so the runner's own moves are never taken later for a person's
        (``_repair`` would hold those parts). Bodies with no moved member are kept, except those in
        ``also``."""
        final = _applied(snap.placement, moved)
        idx = snap.static.index
        for cid, body in prog["bodies"].items():
            lead = idx.get(body["lead"])
            if lead is None:
                continue
            rows = [idx[k] for k in body["rel"] if k in idx]
            if cid not in also and not any(r in moved for r in rows):
                continue
            rel = make_rel(final, lead, rows)
            if body.get("hand") == hand.BODY_INSIDE:
                old = {k: v for k, v in body["rel"].items()}
                new = {snap.static.footprints[r].key: v for r, v in rel.items()}
                if any(
                    k not in new
                    or max(abs(a - b) for a, b in zip(old[k][:2], new[k][:2], strict=True)) > 1
                    or (old[k][2] - new[k][2]) % 360_000 != 0
                    for k in old
                ):  # a person's layout changed shape: never saved silently
                    prog["log"].append(
                        {
                            "step_id": f"ha:{cid}",
                            "answer": "rebased",
                            "result": "hand_rebased",
                            "by": "engine",
                        }
                    )
                    del prog["log"][:-LOG_KEEP]
                else:  # rigid, up to rounding at other angles: the stored shape stays exactly as made
                    body["frame"] = list(_pose(final, lead))
                    continue
            body["frame"] = list(_pose(final, lead))
            body["rel"] = {snap.static.footprints[r].key: list(v) for r, v in sorted(rel.items())}

    def _edit_structure(self, ctx: _Ctx, c: Cluster, answer: str, into: str | None) -> _Ctx:
        snap = ctx.snap
        ops: list[dict[str, Any]] = []
        if answer == "merge_into":
            tgt = ctx.plan.cluster(into) if into else None
            if tgt is None:
                raise AssemblyError("unknown_cluster", f"no cluster {into}")
            if tgt.id == c.id or tgt.status not in ("todo", "staged"):
                raise AssemblyError("invalid_answer", "into must be another cluster in todo or staged")
            if c.members:
                ops.append({"op": "move_members", "members": [m.id for m in c.members], "to": tgt.id})
            ops.append({"op": "remove", "cluster": c.id})
        elif c.children or c.kind == "block" or len(c.members) < 3:
            if c.children or c.kind == "block":
                region = ctx.plan.region_of(c.id)
                own = [m for m in c.members if m.row is not None]
                up = ctx.plan.region_of(c.parent) if c.parent else None
                if own and region is not None and up != region:
                    # its own members would leave the region with it: they stay in it as a leaf of their own
                    used = {x.id for x in ctx.plan.clusters}
                    k = 1
                    while f"{c.id[:40]}-own{k}" in used:
                        k += 1
                    lead = max(own, key=lambda m: (part_area(snap.static.footprints[m.row]), m.id))  # type: ignore[index]
                    ops += [
                        {"op": "move_members", "members": [m.id for m in own], "to": None},
                        {"op": "add", "id": f"{c.id[:40]}-own{k}", "parent": c.id, "kind": "glue",
                         "seed": lead.id, "members": [m.id for m in own]},
                    ]  # fmt: skip
                ops.append({"op": "remove", "cluster": c.id})  # dissolve: children rise, own members go loose
            else:
                raise AssemblyError("invalid_answer", "a cluster of fewer than 3 parts cannot be split")
        else:
            rest = [m for m in c.members if m.id != c.seed and m.row is not None]
            sat = rest[len(rest) // 2 :]
            if not sat:
                raise AssemblyError("invalid_answer", "nothing to split off")
            sat_seed = max(sat, key=lambda m: (part_area(snap.static.footprints[m.row]), m.id))  # type: ignore[index]
            used = {x.id for x in ctx.plan.clusters}
            k = 1
            while f"{c.id[:40]}-s{k}" in used:
                k += 1
            ops = [
                {"op": "move_members", "members": [m.id for m in sat], "to": None},
                {"op": "add", "id": f"{c.id[:40]}-s{k}", "parent": c.id, "kind": c.kind,
                 "seed": sat_seed.id, "members": [m.id for m in sat]},
            ]  # fmt: skip
        doc, results = edits.apply_ops(
            ctx.doc, ops, snap.static, snap.intent, self.backend.actor, at=self.backend.now()
        )
        bad = [r for r in results if not r["ok"]]
        if bad:
            raise AssemblyError("invalid_answer", str(bad[0]["error"]["message"]))
        prog = self._prog(doc)
        for cl in doc["clusters"]:
            if cl["id"] == c.id:
                cl["status"] = "todo"
        # clusters left staged without a body (their parent dissolved) go back to todo
        for cl in doc["clusters"]:
            if cl.get("status") == "staged" and cl["id"] not in prog["bodies"] and cl.get("parent") is None:
                cl["status"] = "todo"
        doc["review"] = ctx.doc.get("review") or doc.get("review")
        plan = model.load_plan(doc, snap.static, snap.intent, board_file=snap.board_file)
        return _Ctx(snap, doc, plan)

    # ------------------------------------------------------------------ hand groups

    def _hand_check(self, ctx: _Ctx, expected_plan_hash: str | None, expected_state_hash: str | None) -> None:
        if expected_plan_hash is not None and expected_plan_hash != ctx.plan.plan_hash:
            raise AssemblyError(
                "stale_plan",
                "the plan changed since the group was shown",
                details={"current_plan_hash": ctx.plan.plan_hash},
            )
        if expected_state_hash is not None and expected_state_hash != ctx.snap.state_hash:
            raise AssemblyError(
                "stale_state",
                "the board changed since the group was shown",
                details={"current_state_hash": ctx.snap.state_hash},
                retryable=True,
            )

    @staticmethod
    def _hand_set_status(ctx: _Ctx, cid: str, status: str) -> None:
        """``status`` for ``cid`` and its descendants that are not skipped; their bodies go."""
        bodies = ctx.doc["progress"]["bodies"]
        for c in hand.group_clusters(ctx.plan, cid):
            if c.id != cid and c.status == "skipped":
                continue
            Assembler._cdoc(ctx.doc, c.id)["status"] = status
            if status == "todo":
                bodies.pop(c.id, None)

    def _hand_to_ai(self, ctx: _Ctx, c: Cluster) -> tuple[_Ctx, list[str]]:
        """Hand the group of hand root ``c`` back to the run: ``placement`` is set to ``ai`` (kept explicit
        under a hand parent, else removed), the group starts again as ``todo``, its hand record and body go.
        The person's holds on its parts stay (returned as refs)."""
        snap, plan = ctx.snap, ctx.plan
        if c.id not in hand.hand_roots(plan):
            raise AssemblyError("hand_scope", f"{c.label or c.id} is not a group a person places")
        under_hand = c.parent is not None and plan.placement_of(c.parent) != "ai"
        ops = [{"op": "set", "cluster": c.id, "fields": {"placement": "ai" if under_hand else None}}]
        doc, results = edits.apply_ops(
            ctx.doc, ops, snap.static, snap.intent, HAND_ACTOR, at=self.backend.now()
        )
        bad = [r for r in results if not r["ok"]]
        if bad:
            raise AssemblyError("invalid_plan", str(bad[0]["error"]["message"]))
        plan2 = model.load_plan(doc, snap.static, snap.intent, board_file=snap.board_file)
        ctx2 = replace(ctx, doc=doc, plan=plan2)
        prog = self._prog(ctx2.doc, plan2)
        prog.setdefault("hand", {}).pop(c.id, None)
        self._hand_set_status(ctx2, c.id, "todo")
        held = ctx.session_frozen if ctx.session_frozen is not None else snap.frozen
        kept = sorted(snap.static.footprints[r].ref for r in hand.group_rows(plan, c.id) if r in held)
        return ctx2, kept

    def hand_state(
        self, cid: str, to: str, *, login: str | None = None, expected_doc_hash: str | None = None
    ) -> dict[str, Any]:
        """Change who places cluster ``cid`` (a window action, the person's).

        ``to="open"``: on a done hand root, **Reopen** (status ``todo``, body dropped, the person's holds
        stay); on an ``ai`` cluster outside every hand group, **Take over** (``placement: person``,
        ``todo``, body dropped, the AI's poses are the start). ``to="ai"``: **Let the AI do this group**."""
        ctx = self._load()
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        if expected_doc_hash is not None and expected_doc_hash != model.doc_hash(ctx.doc):
            raise AssemblyError(
                "stale_plan",
                "the plan changed since the group was shown",
                details={"current_doc_hash": model.doc_hash(ctx.doc)},
            )
        plan = ctx.plan
        c = plan.cluster(cid)
        if c is None:
            raise AssemblyError("unknown_cluster", f"no cluster {cid}")
        prog = self._prog(ctx.doc, plan)
        out: dict[str, Any] = {}
        if to == "ai":
            ctx, kept = self._hand_to_ai(ctx, c)
            if kept:
                out["kept_holds"] = kept
        elif to == "open":
            roots = hand.hand_roots(plan)
            if cid in roots:  # Reopen
                if c.status == "todo":
                    return {
                        "plan_hash": plan.plan_hash,
                        "doc_hash": model.doc_hash(ctx.doc),
                        "status": "todo",
                    }
                self._hand_set_status(ctx, cid, "todo")
                prog.setdefault("hand", {}).setdefault(cid, {})["state"] = "started"
            elif plan.placement_of(cid) == "ai" and not any(
                plan.placement_of(up) != "ai" for up in hand.ancestors(plan, cid)
            ):  # Take over
                ops = [{"op": "set", "cluster": cid, "fields": {"placement": "person"}}]
                doc, results = edits.apply_ops(
                    ctx.doc, ops, ctx.snap.static, ctx.snap.intent, HAND_ACTOR, at=self.backend.now()
                )
                bad = [r for r in results if not r["ok"]]
                if bad:
                    raise AssemblyError("invalid_plan", str(bad[0]["error"]["message"]))
                plan2 = model.load_plan(doc, ctx.snap.static, ctx.snap.intent, board_file=ctx.snap.board_file)
                ctx = replace(ctx, doc=doc, plan=plan2)
                self._prog(ctx.doc, plan2)
                self._hand_set_status(ctx, cid, "todo")
            else:
                raise AssemblyError(
                    "hand_scope",
                    f"{c.label or cid} is inside a group a person places: open its hand root instead",
                )
        else:
            raise AssemblyError("invalid_answer", "to must be open or ai")
        entry: dict[str, Any] = {"step_id": f"ha:{cid}", "answer": f"to_{to}", "result": "edited",
                                 "by": f"{self.backend.actor}/person"}  # fmt: skip
        if login:
            entry["login"] = login
        p2 = self._prog(ctx.doc, ctx.plan)
        p2["log"].append(entry)
        del p2["log"][:-LOG_KEEP]
        self._prep = None
        ctx = self._save(ctx)
        reread = ctx.plan.cluster(cid)
        out.update(plan_hash=ctx.plan.plan_hash, doc_hash=model.doc_hash(ctx.doc),
                   status=reread.status if reread else "todo")  # fmt: skip
        return out

    def _centre_on_board(self, snap: Snapshot, rows: Sequence[int]) -> set[int]:
        """Rows whose courtyard centre lies inside the outline (the origin when a part has no courtyard)."""
        outer = snap.placement.outline.outer
        if len(outer.pts) < 3:
            return set()
        shapes = Shapes(snap.static)
        out: set[int] = set()
        for r in rows:
            x, y, rot = _pose(snap.placement, r)
            box = shapes.both(r, x, y, rot, int(snap.placement.side[r]))
            c = (x, y) if box is None else ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
            if point_in(c, outer) >= 0:
                out.add(r)
        return out

    def hand_done(
        self, cid: str, *, anyway: bool = False, login: str | None = None,
        expected_plan_hash: str | None = None, expected_state_hash: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """The person marks hand root ``cid`` placed (``Done``). No board change: the poses are the person's.

        Checks in order: ``cid`` is an open hand root (``hand_scope``); ``person``: every member's courtyard
        centre is on the board, ``person_inside``: every member resolves (``hand_incomplete``, not
        overridable); local HARD findings (``hand_hard`` unless ``anyway``; they stay in the lint report).

        ``person``: the group is ``placed`` as a body the run never moves, its parts join the session holds
        (``hold`` lists their keys). ``person_inside``: the group is ``staged`` as a rigid body the floor
        moves, the holds on its parts end (``release``); when its top cluster is placed already no floor step
        will run again and Done acts as ``person`` (``acted_as``). The plan's ``edited_by`` is not changed."""
        ctx = self._load()
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        self._hand_check(ctx, expected_plan_hash, expected_state_hash)
        snap, plan = ctx.snap, ctx.plan
        c = plan.cluster(cid)
        if c is None:
            raise AssemblyError("unknown_cluster", f"no cluster {cid}")
        if cid not in hand.hand_roots(plan):
            raise AssemblyError("hand_scope", f"{c.label or cid} is not a group a person places")
        if c.status != "todo":
            raise AssemblyError("hand_scope", f"{c.label or cid} is already done: Reopen it first")
        fps = snap.static.footprints
        waiting = sorted(
            g.label or g.id
            for g in hand.group_clusters(plan, cid)
            if plan.placement_of(g.id) == "ai" and g.status == "todo"
        )
        if waiting:
            raise AssemblyError(
                "hand_scope",
                "stage the AI groups inside it first: " + ", ".join(waiting[:8]),
                details={"clusters": waiting},
            )
        rows = list(hand.group_rows(plan, cid))
        kind = plan.placement_of(cid)
        inside = kind == "person_inside"
        top = (hand.ancestors(plan, cid) or (cid,))[-1]
        top_c = plan.cluster(top)
        acted_as = None
        if inside and top != cid and top_c is not None and top_c.status in ("placed", "staged"):
            # its top cluster is staged or placed already: no floor step will carry this group (a reopened
            # group would stay beside the board), so it stays where the person built it, on the board
            inside, acted_as = False, "person"
        if inside:
            lost = sorted(
                m.ref or m.id for g in hand.group_clusters(plan, cid) for m in g.members if m.row is None
            )
            if lost:
                raise AssemblyError(
                    "hand_incomplete",
                    f"{len(lost)} parts of the group are not on the board: " + ", ".join(lost[:8]),
                    details={"refs": lost},
                )
            fixed = {
                r for r, w in frozen_rows(snap.static, snap.placement, snap.intent).items() if w != "anchor"
            }
            stuck = sorted(fps[r].ref for r in (fixed | set(snap.copper_held)) & set(rows))
            if stuck:  # a rigid body cannot take a part the run never moves along
                raise AssemblyError(
                    "hand_incomplete",
                    f"{len(stuck)} parts of the group are locked or held by their copper and cannot move "
                    "with it: "
                    + ", ".join(stuck[:8])
                    + "; leave them out of the group or place it as person",
                    details={"refs": stuck},
                )
        else:
            off = sorted(fps[r].ref for r in set(rows) - self._centre_on_board(snap, rows))
            if off:
                raise AssemblyError(
                    "hand_incomplete",
                    f"{len(off)} parts of the group are off the board: " + ", ".join(off[:8]),
                    details={"refs": off},
                )
        key, _by_rule, found = self._hand_findings(ctx, rows, inside=inside)
        hard = int(key[0])
        if hard > 0 and not anyway:
            raise AssemblyError(
                "hand_hard",
                f"{hard} HARD findings touch the group's parts",
                details={"hard": hard, "findings": found[:HAND_FINDINGS_KEEP]},
            )
        prog = self._prog(ctx.doc, plan)
        lead_row = snap.static.index.get(c.seed) if c.seed else None
        if lead_row is None or lead_row not in rows:
            lead_row = min(rows, key=lambda r: fps[r].key) if rows else None
        for g in hand.group_clusters(plan, cid):
            prog["bodies"].pop(g.id, None)
        if lead_row is None:  # an empty group has nothing to place: Done closes it as skipped
            self._hand_set_status(ctx, cid, "skipped")
        else:
            order = [r for r in rows if r != lead_row] + [lead_row]
            made = make_rel(snap.placement, lead_row, order)
            prog["bodies"][cid] = {
                "lead": fps[lead_row].key,
                "frame": list(_pose(snap.placement, lead_row)),
                "rel": {fps[r].key: list(v) for r, v in sorted(made.items())},
                "hand": hand.BODY_INSIDE if inside else hand.BODY_PERSON,
            }
            self._hand_set_status(ctx, cid, "staged" if inside else "placed")
        prog["local"][cid] = {"hard": hard, "soft": round(float(key[2]), 2)}
        step_id, fkey, _n = self._step_id(prog, "ha", cid)
        rec = dict(prog.setdefault("hand", {}).get(cid) or {})
        rec.update(state="done", by=f"{self.backend.actor}/person", applies=int(rec.get("applies", 0)))
        if login:
            rec["login"] = login
        at = self.backend.now()
        if at is not None:
            rec["at"] = at
        if hard:
            rec["hard"] = hard
        if acted_as:
            rec["acted_as"] = acted_as
        prog["hand"][cid] = rec
        entry: dict[str, Any] = {
            "step_id": step_id, "answer": "done_anyway" if anyway and hard else "done", "result": "done",
            "by": f"{self.backend.actor}/person", "placed_by": "person",
        }  # fmt: skip
        if login:
            entry["login"] = login
        if hard:
            entry["hard"] = hard
        prog["log"].append(entry)
        del prog["log"][:-LOG_KEEP]
        prog["fails"].pop(fkey, None)
        held = ctx.session_frozen if ctx.session_frozen is not None else snap.frozen
        released = sorted(fps[r].key for r in rows if r in held) if inside else []
        hold = sorted(fps[r].key for r in rows if r not in held) if not inside else []
        self._prep = None
        ctx = self._save(ctx)
        out: dict[str, Any] = {
            "done": True, "hard": hard,
            "status": "skipped" if lead_row is None else "staged" if inside else "placed",
            "placement": "person_inside" if inside else "person", "plan_hash": ctx.plan.plan_hash,
            "release": released, "hold": hold,
            "released": [fps[snap.static.index[k]].ref for k in released],
            "held": [fps[snap.static.index[k]].ref for k in hold],
        }  # fmt: skip
        if acted_as:
            out["acted_as"] = acted_as
        return out

    def hand_fixed_keys(self) -> frozenset[str]:
        """Component keys no agent or placer may move: open hand groups and done ``person_inside`` groups."""
        ctx = self._load(repair=False)
        if ctx is None:
            return frozenset()
        prog = ctx.doc.get("progress") if isinstance(ctx.doc.get("progress"), dict) else None
        fps = ctx.snap.static.footprints
        return frozenset(fps[r].key for r in hand.agent_fixed_rows(ctx.plan, prog))

    def hand_scope(self, cid: str) -> tuple[Plan, frozenset[str], dict[str, str], frozenset[str]]:
        """What a hand draft on root ``cid`` may touch: the plan, the member keys, the locked members (key to
        why: KiCad lock, intent lock, anchor) and the members the session holds."""
        ctx = self._load(repair=False)
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        if ctx.plan.cluster(cid) is None:
            raise AssemblyError("unknown_cluster", f"no cluster {cid}")
        snap = ctx.snap
        fps = snap.static.footprints
        rows = hand.group_rows(ctx.plan, cid)
        fixed = frozen_rows(snap.static, snap.placement, snap.intent)
        held = ctx.session_frozen if ctx.session_frozen is not None else snap.frozen
        return (
            ctx.plan,
            frozenset(fps[r].key for r in rows),
            {fps[r].key: fixed[r] for r in rows if r in fixed},
            frozenset(fps[r].key for r in rows if r in held),
        )

    def hand_view(
        self, cid: str | None = None, *, compact: bool = False, ids: bool = False
    ) -> dict[str, Any]:
        """Read model of hand placement. Without ``cid``: one row per cluster in plan pre-order (``eff``
        placement, hand ``root``, ``state`` of a root, parts ``on_board`` / ``total``, ``hard`` findings of
        the open groups). With ``cid``: the head (state, ``local`` lint, findings, counts) and the rows of its
        members then its nets; ``compact`` leaves the pad lists out (MCP). Reads only; deterministic."""
        ctx = self._load(repair=False)
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        snap, plan = ctx.snap, ctx.plan
        fps = snap.static.footprints
        prog = ctx.doc.get("progress") if isinstance(ctx.doc.get("progress"), dict) else {}
        hrec: Mapping[str, Any] = (prog or {}).get("hand") or {}
        roots = hand.hand_roots(plan)
        opens = list(hand.open_roots(plan))
        head: dict[str, Any] = {
            "kind": "hand", "plan_hash": plan.plan_hash, "state_hash": snap.state_hash,
        }  # fmt: skip
        on_board = self._centre_on_board(snap, range(len(fps)))
        if cid is None:
            order = hand.preorder(plan)
            hard_by_row: dict[int, int] = {}
            if opens:
                grows = sorted({r for o in opens for r in hand.group_rows(plan, o)})
                _key, _by, found = self._hand_findings(ctx, grows)
                ref_row = {fp.ref: i for i, fp in enumerate(fps)}
                for f in found:
                    for ref in f["refs"]:
                        if ref in ref_row:
                            hard_by_row[ref_row[ref]] = hard_by_row.get(ref_row[ref], 0) + 1
            rows: list[dict[str, Any]] = []
            for c in order:
                sub = hand.group_rows(plan, c.id)
                row: dict[str, Any] = {"id": c.id, "eff": plan.placement_of(c.id)}
                if c.placement is not None:
                    row["placement"] = c.placement
                if plan.ask_person_active(c.id):
                    row["ask_person"] = True
                root = hand.hand_root_of(plan, c.id)
                if root is not None:
                    row["root"] = root
                if c.id in roots:
                    row["state"] = str((hrec.get(c.id) or {}).get("state", "open"))
                row.update(on_board=sum(1 for r in sub if r in on_board), total=len(sub),
                           hard=sum(hard_by_row.get(r, 0) for r in sub))  # fmt: skip
                rows.append(row)
            head.update(open=opens[:HAND_OPEN_KEEP], waiting=bool(opens), rows=rows)
            if len(opens) > HAND_OPEN_KEEP:
                head["open_more"] = len(opens) - HAND_OPEN_KEEP
            return head
        c = plan.cluster(cid)
        if c is None:
            raise AssemblyError("unknown_cluster", f"no cluster {cid}")
        root = hand.hand_root_of(plan, cid)
        grows_t = hand.group_rows(plan, cid)
        inside = plan.placement_of(cid) == "person_inside" and c.status == "todo"
        key, by_rule, found = self._hand_findings(ctx, grows_t, inside=inside)
        held = ctx.session_frozen if ctx.session_frozen is not None else snap.frozen
        fixed = frozen_rows(snap.static, snap.placement, snap.intent)
        head.update(
            cluster=cid, root=root, placement=c.placement, eff=plan.placement_of(cid),
            state=str((hrec.get(cid) or {}).get("state", "open")) if cid in roots else None,
            status=c.status, region=c.region,
            local={"hard": int(key[0]), "soft": round(float(key[2]), 2),
                   "by_rule": {r: [v[0], v[1], round(float(v[2]), 2)] for r, v in sorted(by_rule.items())}},
            findings=found[:HAND_FINDINGS_KEEP],
            counts={"members": len(grows_t), "on_board": sum(1 for r in grows_t if r in on_board),
                    "held": sum(1 for r in grows_t if r in held),
                    "locked": sum(1 for r in grows_t if r in fixed)},
            open=opens[:HAND_OPEN_KEEP],
        )  # fmt: skip
        if len(found) > HAND_FINDINGS_KEEP:
            head["findings_more"] = len(found) - HAND_FINDINGS_KEEP
        owner = {r: g.id for g in hand.group_clusters(plan, cid) for r in g.rows}
        shapes = Shapes(snap.static)
        pl = snap.placement
        out_rows: list[dict[str, Any]] = []
        from copperlint.intent.assembly.graph import natural

        mine = sorted(grows_t, key=lambda r: (natural(fps[r].ref), fps[r].key))
        for r in mine:
            fp = fps[r]
            x, y, rot = _pose(pl, r)
            side = int(pl.side[r])
            box = shapes.both(r, x, y, rot, side)
            ox, oy = snap.static.origin
            m: dict[str, Any] = {
                "t": "m", "ref": fp.ref, "in": owner[r],
                "pose": [round(nm_to_mm(x + ox), 3), round(nm_to_mm(y + oy), 3), round(rot / 1000, 3)],
                "side": side,
                "box_mm": None if box is None else [round(nm_to_mm(v + o), 3) for v, o in
                                                   zip(box, (ox, oy, ox, oy), strict=True)],
            }  # fmt: skip
            if compact and not ids:
                m["sid"] = fp.key[-8:]
            else:
                m["key"] = fp.key
            val = (fp.field("Value") or "").strip()
            if val and val != "~":
                m["value"] = val
            if not compact and fp.package_class:
                m["pkg"] = fp.package_class
            if r in held:
                m["held"] = True
            if r in fixed:
                m["locked"] = True
            out_rows.append(m)
        rails = {n for n, k in ng_net_kinds(snap.static, snap.facts).items() if k in ("power", "ground")}
        mine_set = set(grows_t)
        by_net: dict[str, list[tuple[int, Any]]] = {}
        for r in mine:
            for p in fps[r].pads:
                if p.net is not None:
                    by_net.setdefault(p.net, []).append((r, p))
        outside: dict[str, list[tuple[str, str, int, int]]] = {}
        for r2, fp2 in enumerate(fps):
            if r2 in mine_set:
                continue
            for p in fp2.pads:
                if p.net in by_net and p.net not in rails:
                    pos = pad_center_on_board(p, *_pose(pl, r2), int(pl.side[r2]))
                    outside.setdefault(str(p.net), []).append((fp2.ref, p.number, pos[0], pos[1]))
        ext_keep = 3 if compact else 8
        for i, net in enumerate(sorted(by_net)):
            pads = by_net[net]
            n: dict[str, Any] = {"t": "n", "i": i, "net": net, "pads_in": len(pads)}
            if net in rails:
                n["rail"] = True
            else:
                cx = sum(pad_center_on_board(p, *_pose(pl, r), int(pl.side[r]))[0] for r, p in pads) // len(
                    pads
                )
                cy = sum(pad_center_on_board(p, *_pose(pl, r), int(pl.side[r]))[1] for r, p in pads) // len(
                    pads
                )
                near = sorted(
                    outside.get(net, ()), key=lambda t: ((t[2] - cx) ** 2 + (t[3] - cy) ** 2, t[0], t[1])
                )  # noqa: E501
                n["ext"] = [{"ref": a, "pad": b, "x_mm": round(nm_to_mm(x + snap.static.origin[0]), 3),
                             "y_mm": round(nm_to_mm(y + snap.static.origin[1]), 3)}
                            for a, b, x, y in near[:ext_keep]]  # fmt: skip
                if len(near) > ext_keep:
                    n["ext_more"] = len(near) - ext_keep
                if not compact:
                    n["inner"] = [[fps[r].ref, p.number,
                                   round(nm_to_mm(pad_center_on_board(p, *_pose(pl, r), int(pl.side[r]))[0] + snap.static.origin[0]), 3),  # noqa: E501
                                   round(nm_to_mm(pad_center_on_board(p, *_pose(pl, r), int(pl.side[r]))[1] + snap.static.origin[1]), 3)]  # noqa: E501
                                  for r, p in pads]  # fmt: skip
            out_rows.append(n)
        if not compact:  # window only: the pane draws these, an MCP page stays small
            net_i = {n: i for i, n in enumerate(sorted(by_net))}
            for m, r in zip(out_rows, mine, strict=False):
                fp = fps[r]
                court = fp.courtyard_mount[0].pts if fp.courtyard_mount else ()
                m["geom"] = {
                    "court_mm": [[round(nm_to_mm(int(a)), 3), round(nm_to_mm(int(b)), 3)] for a, b in court],
                    "pads": [
                        [p.number, round(nm_to_mm(p.at[0]), 3), round(nm_to_mm(p.at[1]), 3),
                         round(nm_to_mm(p.size[0]), 3), round(nm_to_mm(p.size[1]), 3),
                         round(p.angle / 1000, 3), net_i.get(p.net, -1) if p.net else -1]
                        for p in fp.pads
                    ],
                }  # fmt: skip
            head["findings"] = [{**f, "tier": "HARD"} for f in head["findings"]]
            ox, oy = snap.static.origin

            def box_mm(x0: int, y0: int, x1: int, y1: int) -> list[float]:
                return [
                    round(nm_to_mm(v + o), 3) for v, o in zip((x0, y0, x1, y1), (ox, oy, ox, oy), strict=True)
                ]

            reg = self._region_polygon(ctx, plan.region_of(cid))
            if reg is not None and len(reg.polygon.pts):
                pts = reg.polygon.pts
                head["region_box_mm"] = box_mm(
                    int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max())
                )
            body = ((prog or {}).get("bodies") or {}).get(cid)
            brows = [snap.static.index[k] for k in (body or {}).get("rel", ()) if k in snap.static.index]
            if brows:
                bx = body_box(shapes, {r: int(pl.side[r]) for r in brows}, {r: _pose(pl, r) for r in brows})
                head["slot_box_mm"] = box_mm(*bx)
        head["rows"] = out_rows
        return head

    def hand_applied(self, cid: str, login: str | None = None) -> dict[str, Any]:
        """A person's hand apply on root ``cid`` was committed: the group is ``started`` and ``applies`` goes
        up by one. Only the plan's progress record changes (no board change, no step id)."""
        ctx = self._load()
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        if cid not in hand.hand_roots(ctx.plan):
            raise AssemblyError("hand_scope", f"{cid} is not a group a person places")
        prog = self._prog(ctx.doc, ctx.plan)
        rec = dict(prog.setdefault("hand", {}).get(cid) or {})
        rec["state"] = "started"
        rec["applies"] = int(rec.get("applies", 0)) + 1
        rec["by"] = f"{self.backend.actor}/person"
        if login:
            rec["login"] = login
        prog["hand"][cid] = rec
        self._prep = None
        ctx = self._save(ctx)
        return {"state": "started", "applies": rec["applies"], "plan_hash": ctx.plan.plan_hash}

    # ------------------------------------------------------------------ auto

    def auto(
        self, max_steps: int, *, on_progress: Callable[[dict[str, Any]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """The default policy for up to ``max_steps`` steps. ``time_capped`` lists the steps it committed
        whose search the wall-clock safety stop cut (empty: the result depends only on the board, plan and
        seed)."""
        res = {
            "steps": 0,
            "committed": 0,
            "rolled_back": 0,
            "skipped": 0,
            "last_step_id": None,
            "stopped": "max_steps",
            "time_capped": [],
        }
        for _ in range(max_steps):
            if cancelled is not None and cancelled():
                res["stopped"] = "cancelled"
                break
            card = self.card()
            if card["status"] == "done":
                res["stopped"] = "done"
                break
            if card["status"] == "blocked":
                res["stopped"] = str(card.get("blocked"))
                break
            if card.get("needs_person"):
                res["stopped"] = "needs_person"
                break
            if cancelled is not None and cancelled():  # cancelled while the step was being prepared
                res["stopped"] = "cancelled"
                break
            view = self._prep.view if self._prep else {}
            dec = policy.decide({**view, "attempts": int(card["attempt"]) - 1})
            action = dec.action
            if action == "stop":
                res["stopped"] = "needs_person"
                break
            if (
                card["phase"] in ("anchor", "compact", "fill", "refine")
                and card["attempt"] > policy.MAX_ATTEMPTS
            ):
                action = "skip"
            try:
                out = self.answer(card["step_id"], action, index=dec.candidate, source="policy")
            except AssemblyHalted:
                res["stopped"] = "escalated"
                break
            res["steps"] += 1
            res["last_step_id"] = card["step_id"]
            if out["result"] == "committed":
                res["committed"] += 1
                if card.get("time_capped"):  # committed a result the safety stop cut: not reproducible
                    res["time_capped"].append(card["step_id"])
            elif out["result"] == "rolled_back":
                res["rolled_back"] += 1
            elif out["result"] == "skipped":
                res["skipped"] += 1
            if on_progress is not None:
                on_progress(
                    {"steps": res["steps"], "step_id": card["step_id"], "of": card["of"], "n": card["n"]}
                )
            if out["result"] == "pending":  # the run waits for the person as well
                res["stopped"] = "pending_commit"
                break
        else:
            if self.card()["status"] == "done":
                res["stopped"] = "done"
        return res

    # ------------------------------------------------------------------ reads

    def summary(self) -> dict[str, Any]:
        ctx = self._load()
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        prog = self._prog(ctx.doc, ctx.plan)
        nxt = self._next(ctx.plan, ctx.doc, ctx.snap)
        cur = None
        if nxt is not None:
            cur = self._step_id(prog, nxt[0], nxt[1].id if nxt[1] else None)[0]
        out = {
            "kind": "summary", "plan_hash": ctx.plan.plan_hash, "state_hash": ctx.snap.state_hash,
            "counts": self._counts(ctx.plan), "loose": len(self._fill_rows(ctx.plan, ctx.doc)),
            "current": cur, "last": [{k: e[k] for k in ("step_id", "answer", "result")} for e in prog["log"][-3:]],  # noqa: E501
            "review": ctx.plan.review, "warnings": sorted({w[0] for w in ctx.plan.warnings})[:5],
        }  # fmt: skip
        if self._ancestors_off_board(ctx):  # a warning, not an error: the run still goes on
            out["warnings"] = sorted({*out["warnings"], "hand_ancestor_off_board"})[:5]
        if ctx.plan.row_region:
            out["regions"] = self._region_summary(ctx)
        capped = [str(s) for s in prog.get("time_capped") or []]
        if capped:  # committed steps the wall-clock safety stop cut: the board is not reproducible
            out["time_capped"] = {"steps": len(capped), "last": capped[-5:]}
        added = [e for e in prog.get("new_hard") or [] if isinstance(e, list) and len(e) == 2]  # pyright: ignore[reportUnknownVariableType]
        if added:  # committed steps that added HARD findings the board did not have (while clearing more)
            out["new_hard"] = {
                "steps": len(added),  # pyright: ignore[reportUnknownArgumentType]
                "findings": sum(int(e[1]) for e in added),  # pyright: ignore[reportUnknownArgumentType]
                "last": [str(e[0]) for e in added[-5:]],  # pyright: ignore[reportUnknownArgumentType]
            }
        if ctx.plan.params.old_stage_cap:  # the plan's 30 s stage cap is the old default, not a choice
            out["notes"] = [OLD_STAGE_CAP_NOTE]
        roots = hand.hand_roots(ctx.plan)
        if roots:  # groups a person places
            opens = hand.open_roots(ctx.plan)
            out["hand"] = {
                "groups": len(roots),
                "open": list(opens[:HAND_OPEN_KEEP]),
                "done": len(roots) - len(opens),
            }
        copper = _copper_refs(ctx.snap)
        if copper:  # parts no step moves: their tracks or vias hold them (remove those first to free one)
            out["copper_held"] = {"parts": len(copper), "refs": copper[:10]}
        blocked = self._blocked(ctx)
        if blocked:
            out["blocked"] = blocked
        return out

    def _region_summary(self, ctx: _Ctx) -> dict[str, Any]:
        """How many parts the regions hold and those whose courtyard reaches out of theirs (worst first)."""
        snap = ctx.snap
        bad = self._outside(ctx, snap.placement)
        worst = sorted(bad, key=lambda r: (-bad[r], snap.static.footprints[r].ref))
        return {
            "parts": len(ctx.plan.row_region),
            "outside": len(bad),
            "worst": [
                {"ref": snap.static.footprints[r].ref, "region": ctx.plan.row_region[r],
                 "out_mm": round(nm_to_mm(bad[r]), 3)}
                for r in worst[:10]
            ],
        }  # fmt: skip

    def needs_person(self) -> bool:
        ctx = self._load(repair=False)
        if ctx is None:
            return False
        prog = self._prog(ctx.doc, ctx.plan)
        nxt = self._next(ctx.plan, ctx.doc, ctx.snap)
        if nxt is None:
            return False
        step_id, key, _n = self._step_id(prog, nxt[0], nxt[1].id if nxt[1] else None)
        prep = self._prep
        return _person_due(prog, key, prep.view if prep is not None and prep.step_id == step_id else {})

    def plan_rows(self, doc: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        ctx = self._load(repair=False)
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        plan = ctx.plan
        prog = (ctx.doc.get("progress") or {}) if isinstance(ctx.doc.get("progress"), dict) else {}
        att: Mapping[str, Any] = prog.get("attempts") or {}
        loc: Mapping[str, Any] = prog.get("local") or {}
        rows: list[dict[str, Any]] = []
        for c in plan.clusters:
            total = len(c.rows)
            stack = list(c.children)
            while stack:
                d = plan.cluster(stack.pop())
                if d is not None:
                    total += len(d.rows)
                    stack += list(d.children)
            sl = None if c.slack_nm is None else round(nm_to_mm(c.slack_nm), 3)
            seed_ref = next((m.ref for m in c.members if m.id == c.seed), None)
            rows.append({"id": c.id, "label": c.label[:40], "parent": c.parent, "kind": c.kind,
                         "domain": c.domain, "seed_ref": seed_ref, "own": len(c.rows), "total": total,
                         "order": c.order, "status": c.status, "slack_mm": sl, "region": c.region,
                         "local": loc.get(c.id),
                         "attempts": int(att.get(f"st:{c.id}", 0)) + int(att.get(f"fl:{c.id}", 0)),
                         })  # fmt: skip
            if c.placement is not None:  # written only when set: plans without it read as before
                rows[-1]["placement"] = c.placement
            if plan.ask_person_active(c.id):  # the value in effect and not ignored, written only when true
                rows[-1]["ask_person"] = True
        head = {
            "plan_path": self.backend.plan_path(), "plan_hash": plan.plan_hash, "state_hash": ctx.snap.state_hash,  # noqa: E501
            "counts": self._counts(plan), "review": plan.review, "changed": ctx.doc.get("changed"),
            "params": plan.params.to_doc(), "regions": [r["id"] for r in plan.regions],
            "warnings": [{"code": a, "detail": b[:80]} for a, b in plan.warnings[:10]],
        }  # fmt: skip
        return head, rows

    def cluster_view(self, cid: str) -> dict[str, Any]:
        ctx = self._load(repair=False)
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        c = ctx.plan.cluster(cid)
        if c is None:
            raise AssemblyError("unknown_cluster", f"no cluster {cid}")
        ms = dict(c.member_slack_nm)
        members = [
            {"ref": m.ref, "id": m.id, "tie": m.tie, "via": m.via,
             "slack_mm": None if (ms.get(m.id) is None) else round(nm_to_mm(ms.get(m.id) or 0), 3)}
            for m in c.members
        ]  # fmt: skip
        body = self._prog(ctx.doc, ctx.plan)["bodies"].get(cid)
        return {
            "kind": "cluster", "plan_hash": ctx.plan.plan_hash, "state_hash": ctx.snap.state_hash,
            "cluster": {"id": c.id, "label": c.label, "kind": c.kind, "domain": c.domain, "parent": c.parent,
                        "status": c.status, "order": c.order, "region": c.region, "note": c.note, "origin": c.origin,  # noqa: E501
                        **({"ask_person": True} if ctx.plan.ask_person_active(c.id) else {})},
            "members": members, "ties_lost": [], "body": body,
        }  # fmt: skip

    def proposal(self) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        snap = self.backend.snapshot()
        old = self.backend.read_plan()
        params = params_from_doc((old or {}).get("params"))
        draft = propose_plan(snap.static, snap.facts, snap.intent, params, outline_box(snap.placement.outline),  # noqa: E501
                             board_file=snap.board_file, at=self.backend.now())  # fmt: skip
        doc = model.normalize(draft.doc, snap.static)
        rows = []
        for c in doc["clusters"]:
            rows.append({"id": c["id"], "parent": c.get("parent"), "kind": c["kind"], "domain": c.get("domain"),  # noqa: E501
                         "seed_ref": (c.get("seed") or {}).get("ref"), "own": len(c["members"]),
                         "members": [m.get("ref", m["id"]) for m in c["members"]],
                         "member_ids": [m["id"] for m in c["members"]],
                         "order": c.get("order", 0), "status": "todo"})  # fmt: skip
        d = edits.diff(old, doc)
        head = {"kind": "proposal", "plan_hash": model.plan_hash(old) if old else None,
                "state_hash": snap.state_hash, "draft_hash": doc["plan_hash"], "loose": len(draft.loose)}  # fmt: skip  # noqa: E501
        return head, rows, d

    # ------------------------------------------------------------------ writing the plan

    def propose(
        self, *, start: str | None, replace: bool, ops: Sequence[Mapping[str, Any]], expected: str | None,
        dry_run: bool, override_person: bool = False, auto_seed: bool = False,
    ) -> dict[str, Any]:  # fmt: skip
        snap = self.backend.snapshot()
        old = self.backend.read_plan()
        before = None
        if old is not None:
            try:
                before = model.plan_hash(old)
            except PlanError as exc:
                raise AssemblyError(exc.code, f"{exc.path}: {exc.message}") from exc
        fresh = start in ("proposal", "empty")
        if fresh:
            if old is not None and not replace:
                raise AssemblyError("plan_exists", "a plan exists; pass replace with expected_plan_hash")
            if old is not None and expected is None:
                raise AssemblyError(
                    "stale_plan", "replace needs expected_plan_hash", details={"current_plan_hash": before}
                )
        if expected is not None and before is not None and expected != before:
            raise AssemblyError("stale_plan", "the plan changed", details={"current_plan_hash": before})
        if start == "proposal":
            params = plan_params(snap, old)
            draft = propose_plan(snap.static, snap.facts, snap.intent, params, outline_box(snap.placement.outline),  # noqa: E501
                                 board_file=snap.board_file, at=self.backend.now())  # fmt: skip
            base: dict[str, Any] = model.normalize(draft.doc, snap.static)
        elif start == "empty":
            empty = {
                "schema": model.SCHEMA,
                "board": {
                    "file": snap.board_file,
                    "static_hash": str(snap.facts.get("static_hash") or static_hash(snap.static)),
                },
                "intent_hash": intent_hash(snap.intent),
                "params": plan_params(snap, old).to_doc(),
                "clusters": [],
                "changed": {"by": self.backend.actor, "at": self.backend.now(), "tool": "propose_assembly"},
            }
            base = model.normalize(empty, snap.static)
        elif old is not None:
            base = model.normalize(old, snap.static)
        else:
            raise AssemblyError("no_plan", "there is no plan to edit; start with start: proposal")
        kept: dict[str, Any] = {}
        if fresh and old is not None:
            if override_person:
                gone = edits.person_ids(old)
                kept = {"overridden": gone} if gone else {}
            else:
                try:
                    base, kept = edits.keep_person(old, base, snap.static)
                except PlanError as exc:
                    raise AssemblyError(exc.code, f"{exc.path}: {exc.message}") from exc
        if fresh:
            edits.keep_ask_person(old, base)
        results: list[dict[str, Any]] = []
        doc = base
        if ops:
            try:
                actor = self.backend.actor
                doc, results = edits.apply_ops(
                    base, list(ops), snap.static, snap.intent, actor, at=self.backend.now(),
                    protect_person=edits.origin_of(actor) != "person" and not override_person,
                    auto_seed=auto_seed,
                )  # fmt: skip
            except PlanError as exc:
                raise AssemblyError(exc.code, f"{exc.path}: {exc.message}") from exc
            bad = next((r for r in results if not r["ok"]), None)
            if bad is not None:
                code = str(bad["error"]["code"])
                raise AssemblyError(code if code in _OP_CODES else "invalid_plan", str(bad["error"]["message"]),  # noqa: E501
                                    details={"results": results})  # fmt: skip
        if fresh and old is not None:
            doc.setdefault("progress", None)
            doc.pop("progress", None)
        elif old is not None and old.get("progress") is not None:
            doc["progress"] = old["progress"]
        after = doc["plan_hash"]
        written = False
        if not dry_run and (fresh or after != before or ops):
            self.backend.write_plan(doc)
            written = True
        if not dry_run:
            self._prep = None
        try:
            plan = model.load_plan(doc, snap.static, snap.intent, board_file=snap.board_file)
            warnings = [{"code": a, "detail": b[:80]} for a, b in plan.warnings[:10]]
            review = plan.review
        except PlanError:
            warnings, review = [], "none"
        return {
            "plan_path": self.backend.plan_path(), "plan_hash_before": before, "plan_hash_after": after,
            "written": written, "dry_run": dry_run,
            "results": [{k: v for k, v in r.items()} for r in results] or [],
            "diff": edits.diff(old, doc), "warnings": warnings, "review": review,
            **({"kept_person": kept} if kept else {}),
        }  # fmt: skip

    def set_review(self, state: str, by: str, human: bool) -> dict[str, Any]:
        if state == "reviewed" and not human:
            raise AssemblyError("forbidden_review", "only a person sets the review to reviewed")
        if state not in ("reviewed", "skipped"):
            raise AssemblyError("invalid_plan", "state must be reviewed or skipped")
        ctx = self._load(repair=False)
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        ctx.doc["review"] = {
            "state": state,
            "by": by,
            "at": self.backend.now(),
            "plan_hash": ctx.plan.plan_hash,
        }
        ctx = self._save(ctx)
        return {"review": ctx.plan.review, "plan_hash": ctx.plan.plan_hash}

    def shapes(self, focus: str | None = None) -> dict[str, Any]:
        """Polygons for the overlay and the window, board frame, mm: regions, edge bands, staged bodies."""
        ctx = self._load(repair=False)
        if ctx is None:
            raise AssemblyError("no_plan", "there is no assembly plan")
        snap = ctx.snap
        ox, oy = snap.static.origin
        out: list[dict[str, Any]] = []

        def mm(pts: Sequence[tuple[int, int]]) -> list[list[float]]:
            return [[round(nm_to_mm(x + ox), 3), round(nm_to_mm(y + oy), 3)] for x, y in pts]

        for r in ctx.plan.regions:
            if focus is not None and r["id"] != focus:
                continue
            reg = self._region_polygon(ctx, r["id"])
            if reg is not None:
                out.append(
                    {
                        "kind": "region",
                        "id": r["id"],
                        "points_mm": mm([(int(a), int(b)) for a, b in reg.polygon.pts]),
                        **({"domain": r["domain"]} if r.get("domain") else {}),
                        **({"edge_band": True} if "edge_band" in r else {}),
                    }
                )
        shapes = Shapes(snap.static)
        for cid, b in sorted(self._prog(ctx.doc, ctx.plan)["bodies"].items()):
            if focus is not None and cid != focus:
                continue
            rows = [snap.static.index[k] for k in b["rel"] if k in snap.static.index]
            if not rows:
                continue
            bx = body_box(
                shapes,
                {r: int(snap.placement.side[r]) for r in rows},
                {r: _pose(snap.placement, r) for r in rows},
            )
            out.append(
                {
                    "kind": "body",
                    "id": cid,
                    "points_mm": mm([(bx[0], bx[1]), (bx[2], bx[1]), (bx[2], bx[3]), (bx[0], bx[3])]),
                }
            )
        return {"plan_hash": ctx.plan.plan_hash, "shapes": out}


_OP_CODES: Final = frozenset(
    {
        "unknown_cluster",
        "unknown_component",
        "ambiguous_ref",
        "forbidden_review",
        "invalid_plan",
        "person_cluster",
        "person_only",
        "hand_group",
    }
)
