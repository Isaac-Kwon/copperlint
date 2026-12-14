"""Fixed-part rules and move constraints: frozen rows, macros, anchors, edge slides, grid, rotation sets,
side policy."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from copperlint.core.geometry import pad_box_on_board, point_in
from copperlint.core.model import BoardStatic, Pad, PadKind, Placement, Polygon, Routing, ViaKind
from copperlint.core.units import deg_to_mdeg, div_round, mm_to_nm
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin.hard_anchor import Anchor, edge_offset, parse_anchors
from copperlint.rules.builtin.hard_outline import off_board_rows
from copperlint.rules.tokens import resolve_token
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.fence import Fence, rect_of
from copperlint.solver.place.geom import Shapes, outline_box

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
    tether: Mapping[int, tuple[int, int, int]] = field(default_factory=lambda: {})
    """Row to ``(x, y, radius)``: the origin stays within the radius of the point (board-local nm)."""
    tether_start_d2: Mapping[int, int] = field(default_factory=lambda: {})
    """Rows whose start pose is already outside their tether, with the squared start distance."""
    bodies: tuple[IntentGroup, ...] = ()
    """Rigid bodies from the config (``IntentGroup`` with ``macro=True``), sorted by id."""
    fence: Mapping[int, Fence] = field(default_factory=lambda: {})
    """Row to the region its courtyard box stays in (``PlaceConfig.fences``)."""
    slide: Mapping[int, tuple[int, int]] = field(default_factory=lambda: {})
    """Rows that slide along a board edge (an edge anchor without a position), as ``(axis, value)``: the
    origin coordinate ``axis`` (0 = x, 1 = y) stays at ``value``; the rotation is fixed too (``rot_sets``)."""

    def tether_ok(self, row: int, x: int, y: int, rot: int | None = None) -> bool:
        """True when ``(x, y)`` is on the row's edge line (``slide``) and respects the row's tether
        (always true without one) and, at rotation ``rot``,
        its fence (without ``rot``: the origin must be in the fence). A row that starts outside its tether
        may go to any point no farther from the tether point than where it started; a fence holds for every
        new pose, wherever the row starts."""
        s = self.slide.get(row)
        if s is not None and (x, y)[s[0]] != s[1]:
            return False
        f = self.fence.get(row)
        if f is not None and not f.ok(x, y, rot):
            return False
        t = self.tether.get(row)
        if t is None:
            return True
        d2 = (x - t[0]) ** 2 + (y - t[1]) ** 2
        if d2 <= t[2] * t[2]:
            return True
        start = self.tether_start_d2.get(row)
        return start is not None and d2 <= start

    def fence_centre(self, row: int, x: int, y: int) -> tuple[int, int] | None:
        """Where a site search for ``row`` should start when its origin lies outside its fence: the centre
        of the fence's box; ``None`` when the row has no fence or its origin is in it."""
        f = self.fence.get(row)
        if f is None or point_in((x, y), f.poly) >= 0:
            return None
        return f.centre()

    def project(self, row: int, x: int, y: int) -> tuple[int, int]:
        """``(x, y)`` moved onto the row's edge line; unchanged for a row without one."""
        s = self.slide.get(row)
        if s is None:
            return x, y
        return (s[1], y) if s[0] == 0 else (x, s[1])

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


def on_edge(
    shapes: Shapes, a: Anchor, ob: tuple[int, int, int, int], x: int, y: int, rot: int, side: int
) -> tuple[int, int]:
    """``(x, y)`` moved across the anchor's edge so that the courtyard meets it with the anchor's overhang;
    unchanged without an edge or a mount-side courtyard."""
    assert a.row is not None
    box = None if a.edge is None else shapes.mount_box(a.row, x, y, rot, side)
    if box is None:
        return x, y
    d = edge_offset(a, box, ob)
    return (x, y + d) if a.edge in ("N", "S") else (x + d, y)


def _slides(
    static: BoardStatic, placement: Placement, anchors: Sequence[Anchor], why: Sequence[set[str]]
) -> dict[int, tuple[int, int, int]]:
    """Rows whose only anchor names an edge and no position, and that nothing but the anchor (or an edge tab)
    holds, as ``(axis, value, rotation)`` (see ``Constraints.slide``)."""
    if len(placement.outline.outer.pts) < 3:
        return {}
    shapes = Shapes(static)
    ob = outline_box(placement.outline)
    count: dict[int, int] = {}
    for a in anchors:
        assert a.row is not None
        count[a.row] = count.get(a.row, 0) + 1
    out: dict[int, tuple[int, int, int]] = {}
    for a in anchors:
        r = a.row
        assert r is not None
        if a.edge is None or a.at is not None or count[r] > 1 or why[r] - {"anchor", "edge_tab"}:
            continue
        rot = int(placement.rot[r]) if a.rot is None else a.rot
        side = int(placement.side[r])
        if shapes.mount_box(r, 0, 0, rot, side) is None:
            continue
        x, y = on_edge(shapes, a, ob, 0, 0, rot, side)
        out[r] = (0, x, rot) if a.edge in ("W", "E") else (1, y, rot)
    return out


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


_SIDE_SWAP = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}

CopperItem = tuple[str | int | None, ...]
"""A track, arc or via by what it is: ``("track", x0, y0, x1, y1, layer, net)``, ``("arc", x0, y0, xm, ym,
x1, y1, layer, net)`` or ``("via", x, y, layer0, layer1, net)`` (nm). Two items are the same copper exactly
when these are equal."""


def _pad_copper_layers(pad: Pad, side: int) -> frozenset[str] | None:
    """Copper layers of a pad on the board; ``None`` for a pad on every copper layer (plated through-hole,
    ``*.Cu``). A bottom part's ``F.Cu`` pad is on ``B.Cu``."""
    if pad.kind is PadKind.THT or "*.Cu" in pad.layers:
        return None
    names = (n for n in pad.layers if n.endswith(".Cu"))
    return frozenset(_SIDE_SWAP.get(n, n) if side == 1 else n for n in names)


def _via_span(layers: tuple[str, str], copper: Sequence[str]) -> frozenset[str] | None:
    """The copper layers a via joins (start to end in stack order); ``None`` (every layer) when a layer is not
    in the stack-up."""
    try:
        a, b = copper.index(layers[0]), copper.index(layers[1])
    except ValueError:
        return None
    return frozenset(copper[min(a, b) : max(a, b) + 1])


def copper_contacts(
    static: BoardStatic, placement: Placement, routing: Routing
) -> dict[int, frozenset[CopperItem]]:
    """Per row, the copper that holds it (rows with none are left out): each track or arc with an end point,
    and each via with its centre, inside one of the row's pad boxes, on the pad's own net (copper or pad
    without a net never holds; an NPTH pad never holds) and on a layer of the pad (a plated through-hole pad
    and a ``*.Cu`` pad span every layer, a via the layers from its start to its end layer). Zones never hold.
    Stray or other-net copper under a pad does not hold the part, so a part placed over it stays movable."""
    copper = static.stackup.copper_layers
    by_net: dict[str, list[tuple[int, int, frozenset[str] | None, CopperItem]]] = {}
    for t in routing.tracks:
        if t.net is not None:
            item: CopperItem = ("track", *t.start, *t.end, t.layer, t.net)
            lay = frozenset((t.layer,))
            by_net.setdefault(t.net, []).extend(((*t.start, lay, item), (*t.end, lay, item)))
    for a in routing.arcs:
        if a.net is not None:
            item = ("arc", *a.start, *a.mid, *a.end, a.layer, a.net)
            lay = frozenset((a.layer,))
            by_net.setdefault(a.net, []).extend(((*a.start, lay, item), (*a.end, lay, item)))
    for v in routing.vias:
        if v.net is not None:
            span = None if v.kind is ViaKind.THROUGH else _via_span(v.layers, copper)
            by_net.setdefault(v.net, []).append((*v.at, span, ("via", *v.at, *v.layers, v.net)))
    if not by_net:
        return {}
    arrs = {
        net: (np.array([(x, y) for x, y, _, _ in pts], dtype=np.int64), [(sp, it) for _, _, sp, it in pts])
        for net, pts in by_net.items()
    }
    found: dict[int, frozenset[CopperItem]] = {}
    for i, fp in enumerate(static.footprints):
        x, y = int(placement.x[i]), int(placement.y[i])
        rot, side = int(placement.rot[i]), int(placement.side[i])
        items: set[CopperItem] = set()
        for pad in fp.pads:
            if pad.net is None or pad.kind is PadKind.NPTH or pad.net not in arrs:
                continue
            arr, meta = arrs[pad.net]
            on = _pad_copper_layers(pad, side)
            box = pad_box_on_board(pad, x, y, rot, side)
            lo, hi = box.pts.min(axis=0), box.pts.max(axis=0)
            inside = (arr[:, 0] >= lo[0]) & (arr[:, 0] <= hi[0]) & (arr[:, 1] >= lo[1]) & (arr[:, 1] <= hi[1])
            for k in np.flatnonzero(inside).tolist():  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                span, item = meta[k]
                if on is not None and span is not None and not (on & span):
                    continue
                if item not in items and point_in((int(arr[k, 0]), int(arr[k, 1])), box) >= 0:
                    items.add(item)
        if items:
            found[i] = frozenset(items)
    return found


def copper_attached(static: BoardStatic, placement: Placement, routing: Routing) -> set[int]:
    """Rows their copper holds (``copper_contacts``)."""
    return set(copper_contacts(static, placement, routing))


def _rot_sets(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    groups: Sequence[IntentGroup],
    pinned: Collection[int] = (),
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
        if i in pinned:
            out.append((int(placement.rot[i]),))
            continue
        if i in allowed:
            out.append(allowed[i])
            continue
        base = int(placement.rot[i]) % step
        out.append(tuple(base + k * step for k in range(360_000 // step)))
    return tuple(out)


def mechanical_rows(static: BoardStatic, facts: Mapping[str, Any]) -> set[int]:
    """Rows the placer keeps in place unless ``move_mechanical``: a ``mechanical`` role in the facts, a
    board-only footprint, or one with no pads and no courtyard."""
    roles = {str(c["id"]): str(c.get("role", "")) for c in facts.get("components", ())}
    return {
        i
        for i, fp in enumerate(static.footprints)
        if roles.get(fp.key) == "mechanical"
        or "board_only" in fp.attributes
        or (not fp.pads and not fp.courtyard_mount and not fp.courtyard_opposite)
    }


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
    if config.scope is not None:
        in_scope = set(config.scope)
        for i, fp in enumerate(static.footprints):
            if fp.key not in in_scope:
                why[i].add("out_of_scope")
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
    if not config.move_mechanical:
        fixed = mechanical_rows(static, facts)
        if config.mode == "scratch":  # nobody put a part that is off the board there on purpose
            fixed -= off_board_rows(static, placement, fixed)
        for i in fixed:
            why[i].add("mechanical")
    if not config.move_routed and (routing.tracks or routing.arcs or routing.vias):
        for i in copper_attached(static, placement, routing):
            why[i].add("routed_copper")
    groups = intent_groups(static, intent)
    bodies = body_groups(static, config)
    body_rows = {r for b in bodies for r in b.members}
    macros = [*bodies, *(g for g in groups if g.macro and not body_rows.intersection(g.members))]
    macro_of: dict[int, str] = {}
    for g in macros:
        for r in g.members:
            macro_of.setdefault(r, g.id)
    slides = {r: s for r, s in _slides(static, placement, anchors, why).items() if r not in macro_of}
    for r in slides:
        why[r].clear()  # held across its edge only (``slide``)
    for g in macros:
        if any(why[r] for r in g.members):
            for r in g.members:
                why[r].add("macro")
    tether: dict[int, tuple[int, int, int]] = {}
    start_d2: dict[int, int] = {}
    for key, tx, ty, radius in sorted(config.tethers):
        r = static.index.get(key)
        if r is None:
            continue
        tether[r] = (tx, ty, radius)
        d2 = (int(placement.x[r]) - tx) ** 2 + (int(placement.y[r]) - ty) ** 2
        if d2 > radius * radius:
            start_d2[r] = d2
    pinned = {r for r, t in tether.items() if t[2] == 0}
    grid, origin = grid_of(static, intent)
    fence = _fences(static, placement, config, anchors)
    rot_sets = list(_rot_sets(static, placement, intent, groups, pinned))
    for r, s in slides.items():
        rot_sets[r] = (s[2],)
    return Constraints(
        n,
        tuple(tuple(sorted(w)) for w in why),
        grid,
        origin,
        tuple(rot_sets),
        config.allow_side,
        anchors,
        groups,
        macro_of,
        tether,
        start_d2,
        bodies,
        fence,
        {r: (s[0], s[1]) for r, s in slides.items()},
    )


def _fences(
    static: BoardStatic, placement: Placement, config: PlaceConfig, anchors: Sequence[Anchor]
) -> dict[int, Fence]:
    """The config's fences per row (the first by id for a row in several). An edge part (an edge tab or an
    anchor on an edge) is judged on what of it lies on the outline's box."""
    if not config.fences:
        return {}
    shapes = Shapes(static)
    edge_rows = {i for i, fp in enumerate(static.footprints) if fp.edge_tab is not None}
    edge_rows |= {a.row for a in anchors if a.row is not None and a.edge is not None}
    ob = outline_box(placement.outline) if len(placement.outline.outer.pts) >= 3 else None
    out: dict[int, Fence] = {}
    for spec in sorted(config.fences, key=lambda f: f.id):
        poly = Polygon(np.array(spec.points, dtype=np.int64))
        rect = rect_of(spec.points)
        for key in spec.members:
            r = static.index.get(key)
            if r is None or r in out:
                continue
            clip = ob if r in edge_rows else None
            out[r] = Fence(spec.id, poly, rect, clip, shapes, r, int(placement.side[r]))
    return out


def body_groups(static: BoardStatic, config: PlaceConfig) -> tuple[IntentGroup, ...]:
    """The config's bodies resolved to rows (keys that do not resolve are dropped; fewer than two members
    drops the body; a row belongs to the first body, by id, that names it). Sorted by id."""
    out: list[IntentGroup] = []
    taken: set[int] = set()
    for b in sorted(config.bodies, key=lambda b: b.id):
        rows = sorted({r for k in b.members if (r := static.index.get(k)) is not None and r not in taken})
        if len(rows) < 2:
            continue
        lead = static.index.get(b.lead)
        if lead not in rows:
            lead = rows[0]
        assert lead is not None
        taken.update(rows)
        out.append(IntentGroup(b.id, tuple(rows), lead, True, None))
    return tuple(out)
