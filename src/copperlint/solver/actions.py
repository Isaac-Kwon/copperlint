"""Agent / UI actions resolved into moves on a working placement (pure).

An action is ``{tool, args}`` in the report's fix vocabulary. ``resolve_actions`` turns a list of them into
one sequence of ``Move``s on an ``Evaluator`` (later actions see earlier ones) and reports, per action, the
rows it moved, whether a legalise ran or failed, and errors. Nothing here talks to KiCad; the caller turns
the final poses into bridge transforms.

Frames: action arguments are mm / degrees in KiCad board coordinates; inside, board-local nm / mdeg
(KiCad coordinate minus ``static.origin``). Components are named by ``id`` (symbol path or ``fp:<uuid>``,
exact) or ``ref`` (must be unique); ``id`` wins when both are given and it matches.

Never moved: footprints locked in KiCad, footprints named by approved intent locks or anchors (``locked``)
and footprints held by the session (``held``). Side changes are refused (``flip_unsupported``).

``apply_pattern`` expands one ``layout_patterns`` entry into one ``Move`` through its generator
(``solver.patterns``): frozen parts are skipped, not errors, and the parts it moves are never legalised one
by one (that would break the copies). An entry that is not approved is taken by a preview only.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import point_locator, point_to_board, to_board
from copperlint.core.model import BoardStatic, Placement, Point
from copperlint.core.units import FULL_TURN_MDEG, KERNEL_LIMIT_NM, deg_to_mdeg, div_round, mm_to_nm
from copperlint.rules.base import Move
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin.dfa_space import FAB_VALUE as DFA_FAB_VALUE
from copperlint.rules.builtin.dfa_space import PARAMS as DFA_PARAMS
from copperlint.rules.tokens import resolve_token
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.legalise import clears, search_site

__all__ = [
    "MOVE_TOOLS",
    "Action",
    "ActionError",
    "ActionResult",
    "Resolution",
    "RowMove",
    "frozen_rows",
    "legalise_offsets",
    "resolve_actions",
    "resolve_component",
]

GRID_NM: Final = 100_000
"""Legalise search step (0.1 mm)."""
DEFAULT_RADIUS_NM: Final = 5_000_000
MIN_RADIUS_NM: Final = 100_000
MAX_RADIUS_NM: Final = 20_000_000
MAX_LEGALISE_EVALS: Final = 12_000
"""Exact HARD checks one legalise may spend before it gives up (``legalise_failed``); 5 mm of rings."""
MAX_LEGALISE_WORK: Final = 200_000
"""Estimated polygon work one legalise may spend: per exact check, the moved footprint's courtyard vertex
count times that of every footprint whose courtyard box it touches (exact overlap cost grows with these
products, about 1-4 us per unit). Deterministic, unlike a time limit."""
SWEEP_LEGALISE_EVALS: Final = 6_000
"""Exact HARD checks of the rotation sweep a legalise falls back to when no site works as it is turned."""
ADJACENT_LEGALISE_EVALS: Final = 4_000
"""Budgets per ``place_adjacent`` candidate."""
ADJACENT_LEGALISE_WORK: Final = 60_000
ADJACENT_TOTAL_EVALS: Final = 3_000
"""Exact HARD checks all searches of one ``place_adjacent`` may spend together (about half a second)."""
EDGES: Final = ("N", "E", "S", "W")

MOVE_TOOLS: Final = frozenset(
    {
        "move_to",
        "nudge",
        "move_inward",
        "move_out",
        "rotate",
        "place_adjacent",
        "swap",
        "snap_to_edge",
        "legalise",
    }
)
LATER_TOOLS: Final = frozenset({"resize_outline", "adjust_region", "run_placer"})
ALL_TOOLS: Final = MOVE_TOOLS | LATER_TOOLS | {"lock", "flip", "pack_and_lock_group", "apply_pattern"}
MAX_GROUP_MEMBERS: Final = 40
MAX_PATTERN_MOVES: Final = 2_000
"""Parts one ``apply_pattern`` may move (heuristic)."""

Pose = tuple[int, int, int]
"""(x, y, rot) board-local nm / mdeg."""
Box = tuple[int, int, int, int]


class ActionError(Exception):
    """An action that cannot run. ``code`` is a stable service error code."""

    def __init__(self, code: str, message: str, refs: Sequence[str] = (), ids: Sequence[str] = ()) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.refs = tuple(refs)
        self.ids = tuple(ids)


@dataclass(frozen=True, slots=True)
class Action:
    tool: str
    args: Mapping[str, Any] = field(default_factory=lambda: {})

    @staticmethod
    def of(obj: Mapping[str, Any]) -> Action:
        return Action(str(obj.get("tool", "")), dict(obj.get("args") or {}))


@dataclass(frozen=True, slots=True)
class RowMove:
    row: int
    before: Pose
    after: Pose


@dataclass(frozen=True, slots=True)
class ActionResult:
    index: int
    tool: str
    moves: tuple[RowMove, ...] = ()
    locks: tuple[int, ...] = ()
    legalised: bool = False
    legalise_failed: bool = False
    error: ActionError | None = None
    row: int | None = None
    """The part a legalise / place_adjacent action worked on."""
    pattern: Mapping[str, Any] | None = None
    """``apply_pattern``: ``{entry, moved, skipped: [{ref, reason}], notes}``."""


@dataclass(frozen=True, slots=True)
class Resolution:
    results: tuple[ActionResult, ...]
    start: Placement
    evaluator: Evaluator
    """At the final placement."""
    auto_legalised: tuple[int, ...] = ()
    auto_legalise_failed: tuple[int, ...] = ()

    def legalise_failed_rows(self) -> tuple[int, ...]:
        """Rows whose legalise failed and that no later automatic legalise repaired, ascending."""
        rows = {r.row for r in self.results if r.legalise_failed and r.row is not None}
        rows |= set(self.auto_legalise_failed)
        return tuple(sorted(rows - set(self.auto_legalised)))

    @property
    def final(self) -> Placement:
        return self.evaluator.placement

    @property
    def ok(self) -> bool:
        return all(r.error is None for r in self.results)

    @property
    def refused(self) -> ActionError | None:
        """First locked / held / flip / hand-group refusal (what an apply would refuse now)."""
        for r in self.results:
            if r.error is not None and r.error.code in ("locked", "held", "flip_unsupported", "hand_group"):
                return r.error
        return None

    def moved_rows(self) -> tuple[int, ...]:
        s, f = self.start, self.final
        return tuple(
            i
            for i in range(s.n)
            if (int(s.x[i]), int(s.y[i]), int(s.rot[i])) != (int(f.x[i]), int(f.y[i]), int(f.rot[i]))
        )

    def locks(self) -> tuple[int, ...]:
        return tuple(sorted({row for r in self.results if r.error is None for row in r.locks}))


# --------------------------------------------------------------------------- components and constraints


def resolve_component(static: BoardStatic, args: Mapping[str, Any], *, prefix: str = "") -> int:
    """Row named by ``<prefix>id`` (exact key or ``fp:<uuid>``) or ``<prefix>ref`` (unique)."""
    cid = args.get(f"{prefix}id")
    ref = args.get(f"{prefix}ref")
    if cid is not None:
        if not isinstance(cid, str):
            raise ActionError("invalid_arguments", f"{prefix}id must be a string")
        row = static.index.get(cid)
        if row is None and cid.startswith("fp:"):
            rows = [i for i, fp in enumerate(static.footprints) if f"fp:{fp.fp_uuid}" == cid]
            row = rows[0] if len(rows) == 1 else None
        if row is not None:
            return row
        if ref is None:
            raise ActionError("unknown_component", f"no component with id {cid!r}", ids=(cid,))
    if ref is None:
        raise ActionError("invalid_arguments", f"{prefix}ref or {prefix}id is required")
    if not isinstance(ref, str):
        raise ActionError("invalid_arguments", f"{prefix}ref must be a string")
    rows = [i for i, fp in enumerate(static.footprints) if fp.ref == ref]
    if not rows:
        raise ActionError("unknown_component", f"no component with reference {ref!r}", refs=(ref,))
    if len(rows) > 1:
        raise ActionError(
            "ambiguous_ref",
            f"{len(rows)} footprints share reference {ref!r}; name one by id",
            refs=(ref,),
            ids=tuple(static.footprints[i].key for i in rows),
        )
    return rows[0]


def frozen_rows(static: BoardStatic, placement: Placement, intent: Mapping[str, Any]) -> dict[int, str]:
    """Rows never moved and why: ``kicad_lock``, ``intent_lock`` or ``anchor``."""
    out: dict[int, str] = {}
    for i in range(placement.n):
        if bool(placement.locked[i]):
            out[i] = "kicad_lock"
    for entry in approved(intent, "locks"):
        tokens: list[Any] = list(entry.get("components") or [])
        for token in tokens:
            row = resolve_token(static, intent, str(token))
            if row is not None:
                out.setdefault(row, "intent_lock")
    for entry in approved(intent, "anchors"):
        row = resolve_token(static, intent, str(entry.get("component", "")))
        if row is not None:
            out.setdefault(row, "anchor")
    return out


def _anchor_overhang(static: BoardStatic, intent: Mapping[str, Any], row: int) -> int:
    for entry in approved(intent, "anchors"):
        if resolve_token(static, intent, str(entry.get("component", ""))) == row:
            ov = entry.get("overhang_mm")
            if isinstance(ov, int | float) and not isinstance(ov, bool):
                return mm_to_nm(ov)
    return 0


def dfa_base_gap(ev: Evaluator, fab: Mapping[str, Any]) -> int:
    """The DFA base gap the lint uses: the rule's gap parameter or the fab spacing, whichever is larger."""
    ctx = ev.context("DFA-SPACE")
    raw_gap = ctx.param("gap_mm", DFA_PARAMS) if ctx is not None else DFA_PARAMS["gap_mm"].default
    gap = mm_to_nm(float(raw_gap))
    values = fab.get("values")
    if isinstance(values, Mapping):
        raw = values.get(DFA_FAB_VALUE)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(raw, Mapping):
            for level in ("preferred", "hard_min"):
                v = raw.get(level)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                if isinstance(v, int | float) and not isinstance(v, bool):
                    gap = max(gap, mm_to_nm(v))
                    break
    return gap


# --------------------------------------------------------------------------- geometry helpers


def _rel_box(static: BoardStatic, row: int, rot: int, side: int) -> Box:
    """Bounding box of the row's mount-side courtyard (else its pads, else its origin) for a footprint at
    the origin with ``rot`` / ``side``. A placed box is this box translated by the pose (exact)."""
    fp = static.footprints[row]
    pts: list[np.ndarray[Any, Any]] = [to_board(p.pts, 0, 0, rot, side) for p in fp.courtyard_mount]
    if not pts and fp.pads:
        corners: list[tuple[int, int]] = []
        for pad in fp.pads:
            hw, hh = pad.size[0] // 2, pad.size[1] // 2
            corners += [
                point_to_board((pad.at[0] + sx * hw, pad.at[1] + sy * hh), 0, 0, rot, side)
                for sx in (-1, 1)
                for sy in (-1, 1)
            ]
        pts = [np.array(corners, dtype=np.int64)]
    if not pts:
        return (0, 0, 0, 0)
    allp = np.concatenate(pts)  # pyright: ignore[reportUnknownMemberType]
    return (int(allp[:, 0].min()), int(allp[:, 1].min()), int(allp[:, 0].max()), int(allp[:, 1].max()))


def _rel_extremes(static: BoardStatic, row: int, rot: int, side: int) -> tuple[Box, tuple[Point, ...]] | None:
    """Bounding box of both courtyards (mount and opposite side) of a footprint at the origin, and the
    courtyard vertices realising its four sides. None without any courtyard."""
    fp = static.footprints[row]
    polys = (*fp.courtyard_mount, *fp.courtyard_opposite)
    if not polys:
        return None
    allp = np.concatenate([to_board(p.pts, 0, 0, rot, side) for p in polys])  # pyright: ignore[reportUnknownMemberType]
    picks = {
        int(allp[:, 0].argmin()),
        int(allp[:, 0].argmax()),
        int(allp[:, 1].argmin()),
        int(allp[:, 1].argmax()),
    }
    verts = tuple((int(allp[i, 0]), int(allp[i, 1])) for i in sorted(picks))
    box = (int(allp[:, 0].min()), int(allp[:, 1].min()), int(allp[:, 0].max()), int(allp[:, 1].max()))
    return box, verts


def _pose(p: Placement, row: int) -> Pose:
    return (int(p.x[row]), int(p.y[row]), int(p.rot[row]))


def _move(p: Placement, rows: Sequence[int], poses: Sequence[Pose]) -> Move:
    pairs = sorted(zip(rows, poses, strict=True))
    return Move(
        rows=tuple(r for r, _ in pairs),
        x=tuple(q[0] for _, q in pairs),
        y=tuple(q[1] for _, q in pairs),
        rot=tuple(q[2] % FULL_TURN_MDEG for _, q in pairs),
        side=tuple(int(p.side[r]) for r, _ in pairs),
    )


def _check_bounds(pose: Pose, what: str) -> None:
    if not (-KERNEL_LIMIT_NM < pose[0] < KERNEL_LIMIT_NM and -KERNEL_LIMIT_NM < pose[1] < KERNEL_LIMIT_NM):
        raise ActionError("invalid_arguments", f"{what}: target position is outside the supported area")


def legalise_offsets(k: int, step: int = GRID_NM) -> list[tuple[int, int]]:
    """Grid offsets with Chebyshev distance ``k`` (in steps), counter-clockwise on screen (y down) from +x."""
    if k == 0:
        return [(0, 0)]
    pts: list[tuple[int, int]] = []
    pts += [(k, -j) for j in range(0, k + 1)]  # right edge, going up
    pts += [(i, -k) for i in range(k - 1, -k - 1, -1)]  # top edge, going left
    pts += [(-k, j) for j in range(-k + 1, k + 1)]  # left edge, going down
    pts += [(i, k) for i in range(-k + 1, k + 1)]  # bottom edge, going right
    pts += [(k, j) for j in range(k - 1, 0, -1)]  # right edge back up to the start
    return [(dx * step, dy * step) for dx, dy in pts]


# --------------------------------------------------------------------------- argument readers


def _num(args: Mapping[str, Any], name: str, path: str, *, required: bool = True) -> float | None:
    v = args.get(name)
    if v is None:
        if required:
            raise ActionError("invalid_arguments", f"{path}.{name} is required")
        return None
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise ActionError("invalid_arguments", f"{path}.{name} must be a number")
    return v


def _edge(args: Mapping[str, Any], path: str, *, required: bool) -> str | None:
    v = args.get("side")
    if v is None:
        if required:
            raise ActionError("invalid_arguments", f"{path}.side is required")
        return None
    if v not in EDGES:
        raise ActionError("invalid_arguments", f"{path}.side must be one of N, E, S, W")
    return str(v)


# --------------------------------------------------------------------------- the resolver


class _Ctx:
    def __init__(
        self,
        ev: Evaluator,
        held: Collection[str],
        intent: Mapping[str, Any],
        fab: Mapping[str, Any],
        start: Placement,
        agent_held: Collection[str] = (),
        preview: bool = False,
        fixed: Collection[str] = (),
    ) -> None:
        self.preview = preview
        self.fixed = frozenset(fixed)
        self.ev = ev
        self.static = ev.static
        self.held = frozenset(held)
        self.agent_held = frozenset(agent_held)
        self.intent = intent
        self.fab = fab
        self.origin = ev.static.origin
        self.frozen = frozen_rows(ev.static, start, intent)
        self._hard_rows: dict[str, dict[int, int]] | None = None
        self._extremes: dict[tuple[int, int, int], tuple[Box, tuple[Point, ...]] | None] = {}
        self._boxes: tuple[Placement, NDArray[np.int64], NDArray[np.int64]] | None = None
        self.last_search_evals = 0
        self._outline_cache: tuple[Box | None] | None = None
        self._locators: tuple[Callable[[Point], int], tuple[Callable[[Point], int], ...]] | None = None
        self._limits: dict[int, list[frozenset[int]] | None] = {}
        self._admissible: dict[tuple[int, int, int, int], bool] = {}

    def _extreme(self, row: int, rot: int, side: int) -> tuple[Box, tuple[Point, ...]] | None:
        key = (row, rot, side)
        if key not in self._extremes:
            self._extremes[key] = _rel_extremes(self.static, row, rot, side)
        return self._extremes[key]

    def _orient_limits(self, row: int) -> list[frozenset[int]] | None:
        """Absolute rotation sets approved intent allows ``row`` (all must hold); None when intent ties it to
        another part's rotation."""
        if row in self._limits:
            return self._limits[row]
        absolute: list[frozenset[int]] | None = []
        for section, kind in (("groups", None), ("constraints", "CON-ORIENT")):
            for e in approved(self.intent, section):
                if kind is not None and e.get("kind") != kind:
                    continue
                toks: Any = e.get("components")
                names: list[Any] = toks if isinstance(toks, list) else []  # pyright: ignore[reportUnknownVariableType]
                if not any(
                    isinstance(t, str) and resolve_token(self.static, self.intent, t) == row for t in names
                ):
                    continue
                if e.get("relative_to") is not None or e.get("delta_deg") is not None:
                    absolute = None
                    break
                raw: Any = e.get("allowed_rot_deg")
                if isinstance(raw, list) and raw:
                    assert absolute is not None
                    absolute.append(
                        frozenset(
                            deg_to_mdeg(a) % FULL_TURN_MDEG
                            for a in raw  # pyright: ignore[reportUnknownVariableType]
                            if isinstance(a, int | float) and not isinstance(a, bool)
                        )
                    )
            if absolute is None:
                break
        self._limits[row] = absolute
        return absolute

    def rotations(self, row: int) -> tuple[int, ...]:
        """Rotations (mdeg) a legalise of ``row`` may use: the current one first, then the quarter turns
        (+90, +180, +270) approved orientation intent allows. Intent that ties the part to another part's
        rotation leaves only the current rotation."""
        rot = int(self.ev.placement.rot[row])
        limits = self._orient_limits(row)
        if limits is None:
            return (rot,)
        out = [rot]
        for k in (1, 2, 3):
            cand = (rot + k * 90_000) % FULL_TURN_MDEG
            if all(cand in lim for lim in limits):
                out.append(cand)
        return tuple(out)

    def _vertices(self, row: int) -> int:
        fp = self.static.footprints[row]
        return sum(len(poly.pts) for poly in (*fp.courtyard_mount, *fp.courtyard_opposite))

    def work(self, row: int, cand: Pose) -> int:
        """Work estimate of the exact HARD checks of ``row`` at ``cand`` (see ``MAX_LEGALISE_WORK``)."""
        p = self.ev.placement
        if self._boxes is None or self._boxes[0] is not p:
            boxes = np.zeros((p.n, 4), dtype=np.int64)
            verts = np.zeros(p.n, dtype=np.int64)
            for i in range(p.n):
                ext = self._extreme(i, int(p.rot[i]), int(p.side[i]))
                if ext is None:
                    boxes[i] = (1, 1, -1, -1)  # empty: touches nothing
                    continue
                b = ext[0]
                boxes[i] = (b[0] + int(p.x[i]), b[1] + int(p.y[i]), b[2] + int(p.x[i]), b[3] + int(p.y[i]))
                verts[i] = self._vertices(i)
            self._boxes = (p, boxes, verts)
        _p, boxes, verts = self._boxes
        own = self._vertices(row)
        units = 1
        ext = self._extreme(row, cand[2], int(p.side[row]))
        if ext is None or own == 0:
            return units
        b = ext[0]
        x0, y0, x1, y1 = b[0] + cand[0], b[1] + cand[1], b[2] + cand[0], b[3] + cand[1]
        touch = (boxes[:, 0] <= x1) & (boxes[:, 2] >= x0) & (boxes[:, 1] <= y1) & (boxes[:, 3] >= y0)
        touch[row] = False
        return units + own * int(verts[touch].sum())

    def ref(self, row: int) -> str:
        return self.static.footprints[row].ref

    def movable(self, row: int) -> None:
        fp = self.static.footprints[row]
        if fp.key in self.fixed:
            raise ActionError(
                "hand_group",
                f"{fp.ref} is in a group a person places: a person places it in the Hand placement tab",
                refs=(fp.ref,),
                ids=(fp.key,),
            )
        if row in self.frozen:
            why = {"kicad_lock": "locked in KiCad", "intent_lock": "locked by intent", "anchor": "an anchor"}
            raise ActionError("locked", f"{fp.ref} is {why[self.frozen[row]]}", refs=(fp.ref,), ids=(fp.key,))
        if fp.key in self.held:
            why = (
                "was locked by a lock action in this session"
                if fp.key in self.agent_held
                else "was moved by the user and is held"
            )
            raise ActionError("held", f"{fp.ref} {why}", refs=(fp.ref,), ids=(fp.key,))

    def hard_by_rule(self) -> dict[str, dict[int, int]]:
        if self._hard_rows is None:
            self._hard_rows = self.ev.hard_rows_by_rule()
        return self._hard_rows

    def involved(self, row: int) -> dict[str, int]:
        """HARD rule id -> number of that rule's violations ``row`` takes part in now."""
        return {rid: rows[row] for rid, rows in self.hard_by_rule().items() if rows.get(row, 0)}

    def apply(self, rows: Sequence[int], poses: Sequence[Pose]) -> tuple[RowMove, ...]:
        p = self.ev.placement
        before = [_pose(p, r) for r in rows]
        for q, r in zip(poses, rows, strict=True):
            _check_bounds(q, self.ref(r))
        self.ev.apply(_move(p, rows, poses))
        self._hard_rows = None
        after = [_pose(self.ev.placement, r) for r in rows]
        return tuple(RowMove(r, b, a) for r, b, a in sorted(zip(rows, before, after, strict=True)) if b != a)

    # ---------------------------------------------------------------- legalise

    def _outline_box(self) -> Box | None:
        """Bounding box of the outline when the board has an outline rule (computed once: the outline and
        the rule set do not change while actions resolve)."""
        if self._outline_cache is None:
            box: Box | None = None
            if "HARD-OUTLINE" in self.ev.rule_ids:
                outer = self.ev.placement.outline.outer.pts
                box = (
                    int(outer[:, 0].min()),
                    int(outer[:, 1].min()),
                    int(outer[:, 0].max()),
                    int(outer[:, 1].max()),
                )
            self._outline_cache = (box,)
        return self._outline_cache[0]

    def admissible(self, row: int, cand: Pose) -> bool:
        """Cheap pre-check of a site: inside the supported area and, when the board has an outline rule,
        every courtyard vertex inside the outline region (the outline rule's exact geometry is the
        slowest HARD check). Memoised per (row, side, pose): the outline does not change while actions
        resolve and neighbouring searches revisit the same grid points."""
        side = int(self.ev.placement.side[row])
        key = (row, cand[0], cand[1], cand[2] * 2 + side)
        hit = self._admissible.get(key)
        if hit is None:
            hit = self._admissible[key] = self._admissible_now(row, cand)
        return hit

    def _admissible_now(self, row: int, cand: Pose) -> bool:
        p = self.ev.placement
        if not (
            -KERNEL_LIMIT_NM < cand[0] < KERNEL_LIMIT_NM and -KERNEL_LIMIT_NM < cand[1] < KERNEL_LIMIT_NM
        ):
            return False
        # A part with an edge tab hangs over the edge by design: the exact HARD rules judge it.
        box = self._outline_box() if self.static.footprints[row].edge_tab is None else None
        if box is not None:
            ext = self._extreme(row, cand[2], int(p.side[row]))
            if ext is not None:
                rel, verts = ext
                if not (
                    box[0] <= rel[0] + cand[0] and rel[2] + cand[0] <= box[2]
                    and box[1] <= rel[1] + cand[1] and rel[3] + cand[1] <= box[3]
                ):  # fmt: skip
                    return False  # a courtyard outside the outline's bounding box is outside the outline
                if self._locators is None:
                    outline = p.outline
                    self._locators = (
                        point_locator(outline.outer),
                        tuple(point_locator(h) for h in outline.holes),
                    )
                inside, holes = self._locators
                for vx, vy in verts:  # a courtyard vertex outside the outline region: outside the outline
                    q = (vx + cand[0], vy + cand[1])
                    if inside(q) < 0 or any(h(q) > 0 for h in holes):
                        return False
        return True

    def feasible(self, row: int, cand: Pose, involved: Mapping[str, int]) -> bool:
        """True when ``row`` at ``cand`` takes part in no HARD violation."""
        if not self.admissible(row, cand):
            return False
        mv = _move(self.ev.placement, (row,), (cand,))
        return clears(self.ev, self.ev.hard_rule_ids(), mv, involved)

    def search(
        self,
        row: int,
        centre: Pose,
        radius: int,
        budget: int = MAX_LEGALISE_EVALS,
        work_budget: int = MAX_LEGALISE_WORK,
        rots: Sequence[int] | None = None,
    ) -> Pose | None:
        """Nearest ring around ``centre`` holding a pose where ``row`` takes part in no HARD violation (the
        evaluator is at the state with ``row`` at its current pose). Lowest score key inside the ring wins;
        ties by ring order. ``None`` when no ring up to ``radius`` has one or a budget of exact checks runs
        out. The shared site search does the work (``solver.legalise``)."""
        site = search_site(
            self.ev,
            row,
            centre=(centre[0], centre[1]),
            rots=tuple(rots) if rots is not None else (centre[2],),
            spacing=GRID_NM,
            rings=radius // GRID_NM,
            ring=lambda k: legalise_offsets(k, 1),
            prefilter=lambda x, y, rot: self.admissible(row, (x, y, rot)),
            charge=lambda x, y, rot: self.work(row, (x, y, rot)),
            max_checks=budget,
            work_budget=work_budget,
            clear=self.involved(row),
        )
        self.last_search_evals = site.checks
        return site.pose

    def legalise(self, row: int, radius: int) -> tuple[tuple[RowMove, ...], bool, bool]:
        """(moves, legalised, failed) for a legalise of ``row`` from its current pose."""
        if not self.involved(row):
            return (), False, False
        here = _pose(self.ev.placement, row)
        found = self.search(row, here, radius)
        if found is None:
            # No legal site at this rotation: try the other allowed ones, nearest ring first; the lowest
            # score key inside a ring wins, ties go to the earlier turn.
            turns = self.rotations(row)[1:]
            if turns:
                found = self.search(row, here, radius, SWEEP_LEGALISE_EVALS, MAX_LEGALISE_WORK, turns)
        if found is None:
            return (), False, True
        return self.apply((row,), (found,)), True, False

    # ---------------------------------------------------------------- tools

    def run(self, index: int, action: Action, path: str) -> ActionResult:
        tool, args = action.tool, action.args
        if tool == "flip":
            row = resolve_component(self.static, args)
            raise ActionError(
                "flip_unsupported", "side changes are not available; flip it in KiCad", refs=(self.ref(row),)
            )
        if tool == "pack_and_lock_group":
            return self.pack_group(index, args, path)
        if tool == "apply_pattern":
            return self.apply_pattern(index, args, path)
        if tool in LATER_TOOLS:
            raise ActionError("not_implemented", f"{tool} is not available yet")
        if tool not in ALL_TOOLS:
            raise ActionError("invalid_arguments", f"{path}.tool {tool!r} is not an action")
        row = resolve_component(self.static, args)
        if tool == "lock":
            return ActionResult(index, tool, locks=(row,))
        self.movable(row)
        p = self.ev.placement
        x, y, rot = _pose(p, row)
        ox, oy = self.origin
        if tool == "move_to":
            nx = mm_to_nm(_num(args, "x_mm", path) or 0) - ox
            ny = mm_to_nm(_num(args, "y_mm", path) or 0) - oy
            r = _num(args, "rot_deg", path, required=False)
            nrot = deg_to_mdeg(r) if r is not None else rot
            return ActionResult(index, tool, self.apply((row,), ((nx, ny, nrot),)))
        if tool in ("nudge", "move_inward", "move_out"):
            dx = mm_to_nm(_num(args, "dx_mm", path) or 0)
            dy = mm_to_nm(_num(args, "dy_mm", path) or 0)
            return ActionResult(index, tool, self.apply((row,), ((x + dx, y + dy, rot),)))
        if tool == "rotate":
            nrot = deg_to_mdeg(_num(args, "rot_deg", path) or 0)
            return ActionResult(index, tool, self.apply((row,), ((x, y, nrot),)))
        if tool == "swap":
            other = resolve_component(self.static, args, prefix="target_")
            if other == row:
                raise ActionError("invalid_arguments", f"{path}: cannot swap a part with itself")
            self.movable(other)
            tx, ty, trot = _pose(p, other)
            return ActionResult(index, tool, self.apply((row, other), ((tx, ty, rot), (x, y, trot))))
        if tool == "snap_to_edge":
            edge = _edge(args, path, required=True)
            return ActionResult(index, tool, self.apply((row,), (self.snap(row, edge or "N"),)))
        if tool == "legalise":
            r = _num(args, "max_radius_mm", path, required=False)
            radius = DEFAULT_RADIUS_NM if r is None else mm_to_nm(r)
            if not MIN_RADIUS_NM <= radius <= MAX_RADIUS_NM:
                raise ActionError("invalid_arguments", f"{path}.max_radius_mm must be 0.1..20")
            moves, done, failed = self.legalise(row, radius)
            return ActionResult(index, tool, moves, legalised=done, legalise_failed=failed, row=row)
        if tool == "place_adjacent":
            return self.place_adjacent(index, row, args, path)
        raise ActionError("invalid_arguments", f"{path}.tool {tool!r} is not an action")  # pragma: no cover

    def named(self, token: Any, path: str) -> int:
        """Row named by a component id (symbol path or ``fp:<uuid>``) or a reference."""
        if not isinstance(token, str) or not token:
            raise ActionError("invalid_arguments", f"{path} must be a non-empty string")
        if token in self.static.index or token.startswith("fp:"):
            try:
                return resolve_component(self.static, {"id": token})
            except ActionError:
                pass
        return resolve_component(self.static, {"ref": token})

    def tie_pad(self, lead: int, row: int) -> str | None:
        """Pad of ``lead`` the facts tie ``row`` to as a decoupling capacitor, if any."""
        lead_key, key = self.static.footprints[lead].key, self.static.footprints[row].key
        for d in self.ev.facts.get("decap_candidates", ()):
            if d.get("component", {}).get("id") != key:
                continue
            for pin in d.get("pins", ()):
                if pin.get("id") == lead_key and pin.get("pad"):
                    pad = str(pin["pad"])
                    if any(p.number == pad for p in self.static.footprints[lead].pads):
                        return pad
        return None

    def pack_group(self, index: int, args: Mapping[str, Any], path: str) -> ActionResult:
        """``pack_and_lock_group``: in place, put each member next to the lead (the pad the facts tie it
        to, else the lead's courtyard), one ``place_adjacent`` search each; ``lock`` also locks them."""
        members_raw = args.get("members")
        if not isinstance(members_raw, list) or not 1 <= len(members_raw) <= MAX_GROUP_MEMBERS:  # pyright: ignore[reportUnknownArgumentType]
            raise ActionError("invalid_arguments", f"{path}.members must list 1..{MAX_GROUP_MEMBERS} parts")
        lock = args.get("lock", False)
        if not isinstance(lock, bool):
            raise ActionError("invalid_arguments", f"{path}.lock must be a boolean")
        lead = self.named(args.get("who"), f"{path}.who")
        rows: list[int] = []
        for m in members_raw:  # pyright: ignore[reportUnknownVariableType]
            r = self.named(m, f"{path}.members")
            if r != lead and r not in rows:
                rows.append(r)
        for r in rows:
            self.movable(r)
        moves: list[RowMove] = []
        failed = False
        done = False
        lead_key = self.static.footprints[lead].key
        for r in rows:
            sub: dict[str, Any] = {"target_id": lead_key}
            pad = self.tie_pad(lead, r)
            if pad is not None:
                sub["target_pin"] = pad
            res = self.place_adjacent(index, r, sub, path)
            moves += res.moves
            failed = failed or res.legalise_failed
            done = done or res.legalised
        locks = tuple(sorted({lead, *rows})) if lock else ()
        return ActionResult(
            index,
            "pack_and_lock_group",
            tuple(moves),
            locks,
            legalised=done,
            legalise_failed=failed,
            row=lead,
        )

    def apply_pattern(self, index: int, args: Mapping[str, Any], path: str) -> ActionResult:
        """``apply_pattern``: the generator's targets, screened against HARD, applied as one move."""
        # Imported here: the package imports every generator, and a generator may use this module.
        from copperlint.solver.patterns import base

        entry = args.get("entry")
        if not isinstance(entry, str) or not entry:
            raise ActionError("invalid_arguments", f"{path}.entry must name a layout_patterns entry")
        channels = args.get("channels", [])
        if not isinstance(channels, list) or not all(isinstance(c, str) for c in channels):  # pyright: ignore[reportUnknownVariableType]
            raise ActionError("invalid_arguments", f"{path}.channels must be a list of channel ids")
        conflict = args.get("conflict", "skip")
        if conflict not in ("skip", "move"):
            raise ActionError("invalid_arguments", f"{path}.conflict must be skip or move")
        p = self.ev.placement
        frozen = dict(self.frozen)
        for row, fp in enumerate(self.static.footprints):
            if fp.key in self.held or fp.key in self.fixed:
                frozen.setdefault(row, "held")
        try:
            base.require_applicable(self.static, self.intent, entry, preview=self.preview)
            opts = base.GenOptions(tuple(channels), conflict)  # pyright: ignore[reportUnknownArgumentType]
            found = base.generate(self.static, p, self.intent, entry, frozen, opts)
            found = base.screen(self.ev, found, conflict)
        except base.PatternError as exc:
            raise ActionError(exc.code, exc.message) from exc
        if len(found.moves) > MAX_PATTERN_MOVES:
            raise ActionError(
                "pattern_too_large",
                f"{entry} would move {len(found.moves)} parts; at most {MAX_PATTERN_MOVES} "
                "(name fewer channels)",
            )
        moves: tuple[RowMove, ...] = ()
        if found.moves:
            rows = [m[0] for m in found.moves]
            moves = self.apply(rows, [(m[1], m[2], m[3]) for m in found.moves])
        block = {
            "entry": entry,
            "moved": len(moves),
            "skipped": [{"ref": s.ref, "reason": s.reason} for s in found.skipped],
            "notes": list(found.notes),
        }
        return ActionResult(index, "apply_pattern", moves, pattern=block)

    def snap(self, row: int, edge: str) -> Pose:
        p = self.ev.placement
        x, y, rot = _pose(p, row)
        bx0, by0, bx1, by1 = _rel_box(self.static, row, rot, int(p.side[row]))
        outer = p.outline.outer.pts
        ex0, ey0 = int(outer[:, 0].min()), int(outer[:, 1].min())
        ex1, ey1 = int(outer[:, 0].max()), int(outer[:, 1].max())
        ov = _anchor_overhang(self.static, self.intent, row)
        if edge == "N":
            return (x, ey0 - ov - by0, rot)
        if edge == "S":
            return (x, ey1 + ov - by1, rot)
        if edge == "W":
            return (ex0 - ov - bx0, y, rot)
        return (ex1 + ov - bx1, y, rot)

    def place_adjacent(self, index: int, row: int, args: Mapping[str, Any], path: str) -> ActionResult:
        target = resolve_component(self.static, args, prefix="target_")
        if target == row:
            raise ActionError("invalid_arguments", f"{path}: a part cannot be placed next to itself")
        p = self.ev.placement
        tfp = self.static.footprints[target]
        tx, ty, trot = _pose(p, target)
        tside = int(p.side[target])
        r0 = _rel_box(self.static, target, trot, tside)
        t0, t1, t2, t3 = r0[0] + tx, r0[1] + ty, r0[2] + tx, r0[3] + ty
        pin = args.get("target_pin")
        if pin is not None:
            pads = [pad for pad in tfp.pads if pad.number == str(pin)]
            if not pads:
                raise ActionError("invalid_arguments", f"{path}.target_pin: {tfp.ref} has no pin {pin!r}")
            cx, cy = point_to_board(pads[0].at, tx, ty, trot, tside)
        else:
            cx, cy = div_round(t0 + t2, 2), div_round(t1 + t3, 2)
        edges = (_edge(args, path, required=False),)
        if edges[0] is None:
            edges = EDGES
        gap = dfa_base_gap(self.ev, self.fab)
        side = int(p.side[row])
        involved = self.involved(row)
        now = self.ev.score()
        sites: list[tuple[int, Pose, bool]] = []
        for crot in self.rotations(row):
            b0, b1, b2, b3 = _rel_box(self.static, row, crot, side)
            for edge in edges:
                if edge == "E":
                    cand = (t2 + gap - b0, cy - div_round(b1 + b3, 2), crot)
                elif edge == "W":
                    cand = (t0 - gap - b2, cy - div_round(b1 + b3, 2), crot)
                elif edge == "N":
                    cand = (cx - div_round(b0 + b2, 2), t1 - gap - b3, crot)
                else:
                    cand = (cx - div_round(b0 + b2, 2), t3 + gap - b1, crot)
                _check_bounds(cand, self.ref(row))
                sites.append((len(sites), cand, self.feasible(row, cand, involved)))
        # A site that is free as it stands beats a displaced one, so the (costly) legalise search only runs
        # when no site is free. Searches share one eval budget.
        some_free = any(free for _o, _c, free in sites)
        pool = [(o, c, False, False) for o, c, free in sites if free] if some_free else []
        if not some_free:
            left = ADJACENT_TOTAL_EVALS
            for order, cand, _free in sites:
                found = None
                if left > 0:
                    found = self.search(
                        row,
                        cand,
                        DEFAULT_RADIUS_NM,
                        min(ADJACENT_LEGALISE_EVALS, left),
                        ADJACENT_LEGALISE_WORK,
                    )
                    left -= self.last_search_evals
                pool.append((order, cand if found is None else found, found is not None, found is None))
        best: tuple[tuple[int, int, float], int, Pose, bool, bool] | None = None
        for order, final, done, failed in pool:
            d = self.ev.delta(_move(p, (row,), (final,)))
            key = (
                now.hard_count + d.hard_count,
                now.hard_magnitude + d.hard_magnitude,
                now.soft + d.soft,
            )
            if best is None or key < best[0]:
                best = (key, order, final, done, failed)
        assert best is not None
        _key, _order, final, done, failed = best
        return ActionResult(
            index,
            "place_adjacent",
            self.apply((row,), (final,)),
            legalised=done,
            legalise_failed=failed,
            row=row,
        )


def resolve_actions(
    ev: Evaluator,
    actions: Sequence[Action | Mapping[str, Any]],
    *,
    held: Collection[str] = (),
    auto_legalise: bool = True,
    agent_held: Collection[str] = (),
    preview: bool = False,
    fixed: Collection[str] = (),
) -> Resolution:
    """Resolve ``actions`` in order on ``ev`` (which is advanced to the final placement).

    ``held``: component keys held by the session; ``agent_held`` (a subset) are those a lock action of an
    agent holds, which only changes the message. An action that fails is skipped (its error recorded) and
    the following actions still run, so a preview lists every problem; an apply refuses the whole list when
    any action failed. ``preview``: nothing will be written, so ``apply_pattern`` also takes an entry that
    is not approved. ``fixed``: keys an action may not move (``hand_group``: a person places them)."""
    start = ev.placement
    ctx = _Ctx(ev, held, ev.intent, ev.fab, start, agent_held, preview, fixed)
    results: list[ActionResult] = []
    for i, raw in enumerate(actions):
        action = raw if isinstance(raw, Action) else Action.of(raw)
        path = f"actions[{i}].args"
        try:
            results.append(ctx.run(i, action, path))
        except ActionError as exc:
            results.append(ActionResult(i, action.tool, error=exc))
    done: list[int] = []
    failed: list[int] = []
    if auto_legalise:
        kept = ("pack_and_lock_group", "apply_pattern")  # placed as a set
        packed = {m.row for r in results if r.tool in kept for m in r.moves}
        moved = {m.row for r in results for m in r.moves} - packed
        for row in sorted(moved, key=lambda r: (ctx.ref(r), r)):
            if not ctx.involved(row):
                continue
            _moves, ok, bad = ctx.legalise(row, DEFAULT_RADIUS_NM)
            if ok:
                done.append(row)
            if bad:
                failed.append(row)
    return Resolution(tuple(results), start, ev, tuple(done), tuple(failed))
