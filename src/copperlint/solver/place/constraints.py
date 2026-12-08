"""Fixed-part rules and move constraints: frozen rows, macros, anchors, grid, rotation sets, side policy."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.core.geometry import pad_box_on_board, point_in
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import deg_to_mdeg, div_round, mm_to_nm
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin.hard_anchor import Anchor, parse_anchors
from copperlint.rules.tokens import resolve_token
from copperlint.solver.place.config import PlaceConfig

DEFAULT_GRID_MM = 0.1
DEFAULT_ROT_STEP_DEG = 90


@dataclass(frozen=True, slots=True)
class IntentGroup:
    """An approved intent group with its members resolved to rows (ascending)."""

    id: str
    members: tuple[int, ...]
    lead: int
    macro: bool
    allowed_rot: tuple[int, ...] | None


@dataclass(frozen=True, slots=True)
class Constraints:
    """Everything that limits what a run may do to each row."""

    n: int
    reasons: tuple[tuple[str, ...], ...]
    """Per row, sorted frozen reasons; empty when the row may move."""
    grid: int
    grid_origin: tuple[int, int]
    """Board-local grid origin (nm)."""
    rot_sets: tuple[tuple[int, ...], ...]
    allow_side: bool
    anchors: tuple[Anchor, ...]
    groups: tuple[IntentGroup, ...]
    macro_of: Mapping[int, str]
    """Row to the id of the macro it belongs to."""

    def frozen(self, row: int) -> bool:
        return bool(self.reasons[row])

    @property
    def frozen_rows(self) -> tuple[int, ...]:
        return tuple(i for i, r in enumerate(self.reasons) if r)

    def movable(self, row: int) -> bool:
        """May move on its own (not frozen, not a macro member)."""
        return not self.reasons[row] and row not in self.macro_of

    def snap_x(self, v: int) -> int:
        o = self.grid_origin[0]
        return o + div_round(v - o, self.grid) * self.grid

    def snap_y(self, v: int) -> int:
        o = self.grid_origin[1]
        return o + div_round(v - o, self.grid) * self.grid

    def on_grid(self, x: int, y: int) -> bool:
        return (x - self.grid_origin[0]) % self.grid == 0 and (y - self.grid_origin[1]) % self.grid == 0

    def ceil_x(self, v: int) -> int:
        o = self.grid_origin[0]
        return o + -((o - v) // self.grid) * self.grid

    def floor_x(self, v: int) -> int:
        o = self.grid_origin[0]
        return o + ((v - o) // self.grid) * self.grid

    def ceil_y(self, v: int) -> int:
        o = self.grid_origin[1]
        return o + -((o - v) // self.grid) * self.grid

    def floor_y(self, v: int) -> int:
        o = self.grid_origin[1]
        return o + ((v - o) // self.grid) * self.grid


def _board_section(intent: Mapping[str, Any]) -> Mapping[str, Any]:
    b = intent.get("board")
    return b if isinstance(b, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]


def grid_of(static: BoardStatic, intent: Mapping[str, Any]) -> tuple[int, tuple[int, int]]:
    """Grid pitch (nm) and board-local grid origin."""
    board = _board_section(intent)
    pitch = board.get("placement_grid_mm", DEFAULT_GRID_MM)
    g = mm_to_nm(pitch if isinstance(pitch, (int, float)) and pitch > 0 else DEFAULT_GRID_MM)
    raw = board.get("grid_origin_mm")
    ox, oy = static.origin
    if isinstance(raw, (list, tuple)) and len(raw) == 2:  # pyright: ignore[reportUnknownArgumentType]
        gx, gy = mm_to_nm(raw[0]), mm_to_nm(raw[1])  # pyright: ignore[reportUnknownArgumentType]
    elif static.grid_origin is not None:
        gx, gy = static.grid_origin
    else:
        gx, gy = 0, 0
    return max(1, g), (gx - ox, gy - oy)


def intent_groups(static: BoardStatic, intent: Mapping[str, Any]) -> tuple[IntentGroup, ...]:
    """Approved groups, sorted by id. Members that do not resolve are dropped; a group needs >= 1 member."""
    out: list[IntentGroup] = []
    for e in approved(intent, "groups"):
        rows: list[int] = []
        toks: list[Any] = list(e.get("components") or [])
        for tok in toks:
            r = resolve_token(static, intent, str(tok))
            if r is not None and r not in rows:
                rows.append(r)
        if not rows:
            continue
        rows.sort()
        lead_tok = e.get("lead")
        lead = resolve_token(static, intent, str(lead_tok)) if lead_tok is not None else None
        if lead is None or lead not in rows:
            lead = max(rows, key=lambda r: (_area(static, r), -r))
        rot_raw: Any = e.get("allowed_rot_deg")
        allowed = tuple(sorted({deg_to_mdeg(a) for a in list(rot_raw)})) if rot_raw else None
        out.append(IntentGroup(str(e.get("id", "")), tuple(rows), lead, bool(e.get("macro")), allowed))
    return tuple(sorted(out, key=lambda g: g.id))


def _area(static: BoardStatic, row: int) -> int:
    best = 0
    for poly in static.footprints[row].courtyard_mount:
        xs, ys = poly.pts[:, 0], poly.pts[:, 1]
        best += int(xs.max() - xs.min()) * int(ys.max() - ys.min())
    return best


def _copper_attached(static: BoardStatic, placement: Placement, routing: Routing) -> set[int]:
    """Rows with a track / arc end point or via centre inside one of their pad boxes."""
    pts: list[tuple[int, int]] = []
    for t in routing.tracks:
        pts += [t.start, t.end]
    for a in routing.arcs:
        pts += [a.start, a.end]
    pts += [v.at for v in routing.vias]
    if not pts:
        return set()
    arr = np.array(pts, dtype=np.int64)
    found: set[int] = set()
    for i, fp in enumerate(static.footprints):
        x, y = int(placement.x[i]), int(placement.y[i])
        rot, side = int(placement.rot[i]), int(placement.side[i])
        for pad in fp.pads:
            box = pad_box_on_board(pad, x, y, rot, side)
            lo, hi = box.pts.min(axis=0), box.pts.max(axis=0)
            inside = (arr[:, 0] >= lo[0]) & (arr[:, 0] <= hi[0]) & (arr[:, 1] >= lo[1]) & (arr[:, 1] <= hi[1])
            for k in np.flatnonzero(inside).tolist():  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                if point_in((int(arr[k, 0]), int(arr[k, 1])), box) >= 0:
                    found.add(i)
                    break
            if i in found:
                break
    return found


def _rot_sets(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], groups: Sequence[IntentGroup]
) -> tuple[tuple[int, ...], ...]:
    step_deg = _board_section(intent).get("rotation_step_deg", DEFAULT_ROT_STEP_DEG)
    step = (45 if step_deg == 45 else 90) * 1000
    allowed: dict[int, tuple[int, ...]] = {}
    for g in groups:
        if g.allowed_rot is not None:
            for r in g.members:
                allowed.setdefault(r, g.allowed_rot)
    out: list[tuple[int, ...]] = []
    for i in range(len(static.footprints)):
        if i in allowed:
            out.append(allowed[i])
            continue
        base = int(placement.rot[i]) % step
        out.append(tuple(base + k * step for k in range(360_000 // step)))
    return tuple(out)


def build_constraints(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    facts: Mapping[str, Any],
    config: PlaceConfig,
) -> Constraints:
    """Frozen reasons per row (spec order: lock, intent lock, held, anchor, edge tab, mechanical, routed
    copper) and macro propagation (one frozen member freezes the macro)."""
    n = len(static.footprints)
    why: list[set[str]] = [set() for _ in range(n)]
    for i in range(n):
        if bool(placement.locked[i]):
            why[i].add("locked")
    for e in approved(intent, "locks"):
        lock_toks: list[Any] = list(e.get("components") or [])
        for tok in lock_toks:
            r = resolve_token(static, intent, str(tok))
            if r is not None:
                why[r].add("intent_lock")
    held = set(config.held)
    for i, fp in enumerate(static.footprints):
        if held and ({fp.key, fp.fp_uuid, fp.ref} & held):
            why[i].add("held")
    anchors = tuple(a for a in parse_anchors(static, intent) if a.row is not None)
    for a in anchors:
        assert a.row is not None
        why[a.row].add("anchor")
    for i, fp in enumerate(static.footprints):
        if fp.edge_tab is not None:
            why[i].add("edge_tab")  # stage 0 puts it on the edge; the later stages test sites it hangs over
    roles = {str(c["id"]): str(c.get("role", "")) for c in facts.get("components", ())}
    if not config.move_mechanical:
        for i, fp in enumerate(static.footprints):
            if (
                roles.get(fp.key) == "mechanical"
                or "board_only" in fp.attributes
                or (not fp.pads and not fp.courtyard_mount and not fp.courtyard_opposite)
            ):
                why[i].add("mechanical")
    if not config.move_routed and (routing.tracks or routing.arcs or routing.vias):
        for i in _copper_attached(static, placement, routing):
            why[i].add("routed_copper")
    groups = intent_groups(static, intent)
    macro_of: dict[int, str] = {}
    for g in groups:
        if g.macro:
            for r in g.members:
                macro_of.setdefault(r, g.id)
    for g in groups:
        if g.macro and any(why[r] for r in g.members):
            for r in g.members:
                why[r].add("macro")
    grid, origin = grid_of(static, intent)
    return Constraints(
        n,
        tuple(tuple(sorted(w)) for w in why),
        grid,
        origin,
        _rot_sets(static, placement, intent, groups),
        config.allow_side,
        anchors,
        groups,
        macro_of,
    )
