"""EDGE-EXIT: a pin whose only way out runs along the board edge, in a strip too narrow for a track.

The outer row of a fine-pitch header has neighbours on both sides that no track fits between, so its pins
leave along the strip between the row and the board edge. When the part sits too close to the edge, that
strip closes and no router can connect the pins, however empty the rest of the board is.

Two obstacles (pads of the part on other nets, board edges) leave *room* for a track centre between them:
their gap minus the track width and the clearance to each. Going through the gaps from the tightest up, the
gaps that are closed so far form chains; the pin is shut in once a chain and the board edge separate it from
the open board. The room of the gap that closes the last way out is the pin's room; it is compared with
``min_room_mm``. The best copper layer of the pin counts. A pin that the part's own pads shut in without the
edge (a ball of an array) is not reported: the package is built for a via there.

Not seen: other parts in the way, several pins that share one strip, and a via of a surface-mount pin inside
the closed strip. Pins on plane nets are left out, they connect by a via or directly to the plane.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from copperlint.core.geometry import pad_copper_on_board
from copperlint.core.model import BoardStatic, Footprint, PadKind, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._intent import approved, resolve_token
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.builtin._pad_copper import Pt, Rounded, rounded_pad
from copperlint.rules.builtin._return_common import plane_nets
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "min_room_mm": Param(
        0.2,
        "mm",
        "(heuristic) room for the track centre in the pin's last way out; a strip with 0.17 mm of room was "
        "missed on every routed test board at a 0.205 mm routing grid, while the 0.24 mm between the 1.7 mm "
        "pads of a 2.54 mm header is ordinary",
        minimum=0.001,
        keys=frozenset({"part"}),
        stricter="higher",
    ),
    "track_mm": Param(0.2, "mm", "KiCad's default track width", minimum=0.0),
    "clearance_mm": Param(0.2, "mm", "KiCad's default net class clearance", minimum=0.0),
    "edge_clearance_mm": Param(0.5, "mm", "KiCad's default copper to board edge clearance", minimum=0.0),
}
FAR_MM = 1.5
"""How far from the part and from every edge the open board is taken to begin."""

# --------------------------------------------------------------------------- geometry, doubled nm


def _cross(a: Pt, b: Pt, p: Pt) -> int:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _cuts(a: Pt, b: Pt, c: Pt, d: Pt) -> bool:
    """Do the segments ``ab`` and ``cd`` cross? A point on the other's line counts to its left, so a path
    of segments through a point of ``cd`` crosses it once or not at all, never by half."""
    return (_cross(c, d, a) >= 0) != (_cross(c, d, b) >= 0) and (_cross(a, b, c) >= 0) != (
        _cross(a, b, d) >= 0
    )


def _middle(core: Sequence[Pt]) -> Pt:
    n = len(core)
    return div_round(sum(p[0] for p in core), n), div_round(sum(p[1] for p in core), n)


def _edges(core: Sequence[Pt]) -> list[tuple[Pt, Pt]]:
    n = len(core)
    if n < 3:
        return [(core[0], core[-1])]
    return [(core[k], core[(k + 1) % n]) for k in range(n)]


def _inside(p: Pt, core: Sequence[Pt]) -> bool:
    if len(core) < 3:
        return False
    signs = [_cross(a, b, p) for a, b in _edges(core)]
    return min(signs) >= 0 or max(signs) <= 0


def _nearest(a: Sequence[Pt], b: Sequence[Pt]) -> tuple[int, Pt, Pt]:
    """Distance of two convex cores and the points where it is reached (0 and a shared point if they meet)."""
    for p in a:
        if _inside(p, b):
            return 0, p, p
    for p in b:
        if _inside(p, a):
            return 0, p, p
    ea, eb = _edges(a), _edges(b)
    for s, t in ea:
        for u, v in eb:
            if s != t and u != v and _cuts(s, t, u, v):
                den = _cross(u, v, s) - _cross(u, v, t)
                num = _cross(u, v, s) if den > 0 else -_cross(u, v, s)
                den = abs(den)
                q = (s[0] + div_round((t[0] - s[0]) * num, den), s[1] + div_round((t[1] - s[1]) * num, den))
                return 0, q, q
    best: tuple[int, Pt, Pt] | None = None
    for pts, edges, swap in ((a, eb, False), (b, ea, True)):
        for p in pts:
            for s, t in edges:
                dx, dy = t[0] - s[0], t[1] - s[1]
                dd = dx * dx + dy * dy
                u = max(0, min(dd, (p[0] - s[0]) * dx + (p[1] - s[1]) * dy))
                q = (s[0] + div_round(u * dx, dd), s[1] + div_round(u * dy, dd)) if dd else s
                d2 = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
                if best is None or d2 < best[0]:
                    best = (d2, q, p) if swap else (d2, p, q)
    assert best is not None
    return math.isqrt(best[0]), best[1], best[2]


# --------------------------------------------------------------------------- the part


@dataclass(frozen=True, slots=True)
class _Part:
    """What does not depend on the pose: copper pads, the pins to judge, and the tight pad pairs."""

    pads: tuple[int, ...]
    """Pads with copper or a hole, by index."""
    layers: Mapping[int, frozenset[str]]
    pins: tuple[int, ...]
    tight: tuple[tuple[int, int, int], ...]
    """``(room, pad, pad)`` of the pairs with less room than the limit, by room (nm)."""
    reach: int
    """No pad copper lies farther than this from the origin, at any rotation (nm)."""
    turns: dict[tuple[int, int], _Turn] = field(default_factory=lambda: {}, compare=False, repr=False)
    """What depends on rotation and side only, kept between poses."""


@dataclass(frozen=True, slots=True)
class _Turn:
    """The pads around the footprint origin at one rotation and side (doubled nm)."""

    cores: Mapping[int, Rounded]
    boxes: Mapping[int, tuple[int, int, int, int]]
    gaps: tuple[tuple[Pt, Pt], ...]
    """Where each tight pair is closest. ``_nearest`` works on differences: the points move with the part."""
    clear: dict[tuple[int, str], tuple[int, ...]]
    """``(pin, layer)`` -> the tight pairs that count as a wall for that pin, filled when asked for."""


TURNS_KEPT = 64


@dataclass(frozen=True, slots=True)
class _Limits:
    room: int
    pads: int
    """Gap between two pads that leaves room 0."""
    wall: int
    """Gap between a pad and the board edge that leaves room 0."""
    ref: Limit


def _hull(points: Sequence[Pt]) -> tuple[Pt, ...]:
    pts = sorted(set(points))
    if len(pts) < 3:
        return tuple(pts)
    out: list[Pt] = []
    for seq in (pts, pts[::-1]):
        chain: list[Pt] = []
        for p in seq:
            while len(chain) > 1 and _cross(chain[-2], chain[-1], p) <= 0:
                chain.pop()
            chain.append(p)
        out += chain[:-1]
    return tuple(out)


def _core(fp: Footprint, k: int, rot: int, side: int) -> Rounded:
    """The pad around the footprint origin; a custom pad is its convex hull."""
    pad = fp.pads[k]
    found = rounded_pad(pad, rot, side)
    if found is not None:
        return found
    pieces = pad_copper_on_board(pad, 0, 0, rot, side)
    return Rounded(_hull([(2 * int(x), 2 * int(y)) for q in pieces for x, y in q.pts.tolist()]), 0, ())


def _pad_layers(fp: Footprint, k: int, inner: bool) -> frozenset[str]:
    pad = fp.pads[k]
    if pad.kind in (PadKind.THT, PadKind.NPTH):
        return frozenset({"F", "B", "I"} if inner else {"F", "B"})
    names = [n for n in pad.layers if n.endswith(".Cu")]
    if any(n.startswith("*") for n in names):
        return frozenset({"F", "B"})
    return frozenset(n[0] for n in names if n in ("F.Cu", "B.Cu"))


def _part(fp: Footprint, lim: _Limits, planes: frozenset[str], shared: frozenset[str], inner: bool) -> _Part:
    layers = {k: s for k in range(len(fp.pads)) if (s := _pad_layers(fp, k, inner))}
    pads = tuple(layers)
    pins = tuple(
        k
        for k in pads
        if fp.pads[k].kind != PadKind.NPTH
        and (net := fp.pads[k].net) is not None
        and net in shared
        and net not in planes
    )
    if not pins:
        return _Part((), {}, (), (), 0)
    cores = {k: _core(fp, k, 0, 1) for k in pads}
    reach = {k: _box(c, 2 * (lim.pads + lim.room)) for k, c in cores.items()}
    boxes = {k: _box(c, 0) for k, c in cores.items()}
    tight: list[tuple[int, int, int]] = []
    for n, i in enumerate(pads):
        ri = reach[i]
        for j in pads[n + 1 :]:
            bj = boxes[j]
            if ri[0] > bj[2] or bj[0] > ri[2] or ri[1] > bj[3] or bj[1] > ri[3]:
                continue
            a, b = cores[i], cores[j]
            room = (_nearest(a.core, b.core)[0] - a.r2 - b.r2) // 2 - lim.pads
            if room < lim.room:
                tight.append((room, i, j))
    reach_nm = (
        max(math.isqrt(px * px + py * py) + 1 + c.r2 for c in cores.values() for px, py in c.core) // 2 + 2
    )
    return _Part(pads, layers, pins, tuple(sorted(tight)), reach_nm)


def _box(c: Rounded, grow: int) -> tuple[int, int, int, int]:
    g = c.r2 + grow
    xs, ys = [p[0] for p in c.core], [p[1] for p in c.core]
    return min(xs) - g, min(ys) - g, max(xs) + g, max(ys) + g


# --------------------------------------------------------------------------- one pose


@dataclass(frozen=True, slots=True)
class _Link:
    room: int
    a: int
    b: int
    """Pad index, or ``-1 - ring`` for a ring of the outline."""
    path: tuple[Pt, ...]
    """From inside ``a`` to inside ``b``; its middle piece spans the gap."""
    gap: tuple[Pt, Pt]


def _shuts(links: Sequence[_Link], pin: Pt, far: Pt) -> int | None:
    """Room of the link that first closes a ring between ``pin`` and ``far``; None when they stay joined.

    Each node keeps the parity of crossings of the line ``pin``-``far`` on the way to its root; a link that
    joins two nodes of one tree with the other parity closes a ring that has the pin on one side only."""
    root: dict[int, tuple[int, int]] = {}

    def find(n: int) -> tuple[int, int]:
        par = 0
        while n in root:
            n, p = root[n]
            par ^= p
        return n, par

    for ln in links:
        cut = sum(_cuts(p, q, pin, far) for p, q in zip(ln.path, ln.path[1:], strict=False)) & 1
        (ra, pa), (rb, pb) = find(ln.a), find(ln.b)
        if ra != rb:
            root[ra] = (rb, pa ^ pb ^ cut)
        elif pa ^ pb ^ cut:
            return ln.room
    return None


def _turn(fp: Footprint, part: _Part, rot: int, side: int) -> _Turn:
    found = part.turns.get((rot, side))
    if found is None:
        cores = {k: _core(fp, k, rot, side) for k in part.pads}
        gaps = tuple(_nearest(cores[i].core, cores[j].core)[1:] for _, i, j in part.tight)
        found = _Turn(cores, {k: _box(c, 0) for k, c in cores.items()}, gaps, {})
        if len(part.turns) >= TURNS_KEPT:
            part.turns.clear()
        part.turns[(rot, side)] = found
    return found


def _wall_for(fp: Footprint, part: _Part, pin: int, layer: str, pads: tuple[int, ...]) -> bool:
    """Do ``pads`` block a track of ``pin``'s net on ``layer``?"""
    net = fp.pads[pin].net
    return all(fp.pads[n].net != net and layer in part.layers[n] for n in pads)


def _rooms(
    fp: Footprint, part: _Part, lim: _Limits, idx: OutlineIndex, x: int, y: int, rot: int, side: int
) -> dict[int, int]:
    """Room (nm) of every pin the board edge shuts in below the limit, by pad index."""
    need = lim.wall + lim.room
    if not part.pins or not idx.near_edges((x, y, x, y), part.reach + need):
        return {}
    turn = _turn(fp, part, rot, side)
    cores, local = turn.cores, turn.boxes.values()
    x0, y0 = min(b[0] for b in local) // 2 + x, min(b[1] for b in local) // 2 + y
    x1, y1 = -(-max(b[2] for b in local) // 2) + x, -(-max(b[3] for b in local) // 2) + y
    if not idx.near_edges((x0, y0, x1, y1), need):
        return {}
    at = {
        k: Rounded(tuple((px + 2 * x, py + 2 * y) for px, py in c.core), c.r2, ()) for k, c in cores.items()
    }
    mid = {k: _middle(c.core) for k, c in at.items()}
    walls: list[tuple[int, Pt, Pt]] = []
    for r, ring in enumerate(idx.rings):
        prev = ring[-1]
        for v in ring:
            if (
                max(prev[0], v[0]) >= x0 - need
                and min(prev[0], v[0]) <= x1 + need
                and max(prev[1], v[1]) >= y0 - need
                and min(prev[1], v[1]) <= y1 + need
            ):
                walls.append((-1 - r, (2 * prev[0], 2 * prev[1]), (2 * v[0], 2 * v[1])))
            prev = v
    edge_links: list[_Link] = []
    for k, c in at.items():
        b, g = turn.boxes[k], 2 * need
        bx0, by0, bx1, by1 = b[0] + 2 * x - g, b[1] + 2 * y - g, b[2] + 2 * x + g, b[3] + 2 * y + g
        for node, s, t in walls:
            if (
                (s[0] < bx0 and t[0] < bx0)
                or (s[0] > bx1 and t[0] > bx1)
                or (s[1] < by0 and t[1] < by0)
                or (s[1] > by1 and t[1] > by1)
            ):
                continue  # farther than the limit
            d, p, q = _nearest(c.core, (s, t))
            room = (d - c.r2) // 2 - lim.wall
            if room < lim.room:
                edge_links.append(_Link(room, k, node, (mid[k], p, q), (p, q)))
    if not edge_links:
        return {}
    far = mm_to_nm(FAR_MM)
    outline = _all_edges(idx)
    pad_links: list[_Link] | None = None
    out: dict[int, int] = {}
    for k in part.pins:
        me = at[k]
        by_edge: dict[str, list[_Link]] = {}
        for layer in sorted(part.layers[k]):
            by_edge[layer] = [
                ln
                for ln in edge_links
                if _wall_for(fp, part, k, layer, (ln.a,)) and _nearest(ln.gap, me.core)[0] > me.r2
            ]
            if not by_edge[layer]:
                break
        if not all(by_edge.values()):
            continue  # on that layer only the pads could shut the pin in, not the board edge
        px, py = mid[k]
        spots: list[Pt] = []
        for q in ((x0 - far, py // 2), (x1 + far, py // 2), (px // 2, y0 - far), (px // 2, y1 + far)):
            if idx.near_edges((*q, *q), far) or not idx.inside_region(q):
                continue
            spot = (2 * q[0], 2 * q[1])
            u0, u1 = min(mid[k][0], spot[0]), max(mid[k][0], spot[0])
            v0, v1 = min(mid[k][1], spot[1]), max(mid[k][1], spot[1])
            if not any(
                _cuts(mid[k], spot, s, t)
                for _, s, t in outline
                if not (
                    (s[0] < u0 and t[0] < u0)
                    or (s[0] > u1 and t[0] > u1)
                    or (s[1] < v0 and t[1] < v0)
                    or (s[1] > v1 and t[1] > v1)
                )
            ):
                spots.append(spot)
        if not spots:
            continue
        if pad_links is None:
            pad_links = [
                _Link(room, i, j, (mid[i], p, q, mid[j]), (p, q))
                for (room, i, j), gap in zip(part.tight, turn.gaps, strict=True)
                for p, q in [[(v[0] + 2 * x, v[1] + 2 * y) for v in gap]]
            ]
        best: int | None = None
        for layer, by_wall in by_edge.items():
            clear = turn.clear.get((k, layer))
            if clear is None:
                own = cores[k]
                clear = turn.clear[(k, layer)] = tuple(
                    n
                    for n, (_, i, j) in enumerate(part.tight)
                    if _wall_for(fp, part, k, layer, (i, j)) and _nearest(turn.gaps[n], own.core)[0] > own.r2
                )
            pads = [pad_links[n] for n in clear]
            both = sorted([*pads, *by_wall], key=lambda ln: (ln.room, ln.a, ln.b, ln.path))
            shut = [_shuts(both, mid[k], s) for s in spots]
            closed = [r for r in shut if r is not None]
            if len(closed) < len(spots) or any(_shuts(pads, mid[k], s) is not None for s in spots):
                best = None
                break
            best = max(closed) if best is None else max(best, *closed)
        if best is not None:
            out[k] = best
    return out


def _all_edges(idx: OutlineIndex) -> list[tuple[int, Pt, Pt]]:
    return [
        (-1 - r, (2 * a[0], 2 * a[1]), (2 * b[0], 2 * b[1]))
        for r, ring in enumerate(idx.rings)
        for a, b in zip(ring, [*ring[1:], ring[0]], strict=True)
    ]


# --------------------------------------------------------------------------- the rule


@dataclass(frozen=True)
class _State(RuleState):
    static: BoardStatic
    idx: OutlineIndex
    parts: tuple[_Part, ...]
    lims: tuple[_Limits, ...]
    rooms: tuple[Mapping[int, int], ...]
    weight: float


def _cost(rooms: Mapping[int, int], lim: _Limits) -> int:
    """Missing room of all pins (nm)."""
    return sum(lim.room - r for r in rooms.values())


class EdgeExit:
    id = "EDGE-EXIT"
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, PARAMS)
        track, clear, edge = (
            mm_to_nm(float(ctx.param(n, PARAMS))) for n in ("track_mm", "clearance_mm", "edge_clearance_mm")
        )
        refs = tuple(ctx.limit_for("min_room_mm", PARAMS, (part_key(fp),)) for fp in static.footprints)
        lims = tuple(
            _Limits(mm_to_nm(float(r.value)), track + 2 * clear, track + clear + edge, r) for r in refs
        )
        planes = plane_nets(ctx, static)
        count: dict[str, int] = {}
        for fp in static.footprints:
            for pad in fp.pads:
                if pad.net is not None:
                    count[pad.net] = count.get(pad.net, 0) + 1
        shared = frozenset(n for n, c in count.items() if c > 1)
        inner = len(static.stackup.copper_layers) > 2
        idx = OutlineIndex(placement.outline)
        parts = tuple(
            _Part((), {}, (), (), 0) if fp.edge_tab is not None else _part(fp, lim, planes, shared, inner)
            for fp, lim in zip(static.footprints, lims, strict=True)
        )
        poses = zip(
            placement.x.tolist(),
            placement.y.tolist(),
            placement.rot.tolist(),
            placement.side.tolist(),
            strict=True,
        )
        rooms = tuple(
            _rooms(fp, part, lim, idx, *pose)
            for fp, part, lim, pose in zip(static.footprints, parts, lims, poses, strict=True)
        )
        return _State(static, idx, parts, lims, rooms, ctx.weight)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        on_edge: dict[int, str] = {}
        for e in approved(intent, "anchors"):
            r = resolve_token(static, intent, str(e.get("component", ""))) if e.get("edge") else None
            if r is not None:
                on_edge.setdefault(r, str(e.get("id", "")))
        out: list[Violation] = []
        for i, fp in enumerate(static.footprints):
            lim = st.lims[i]
            seen: dict[str, int] = {}
            for k, room in st.rooms[i].items():
                pad = fp.pads[k]
                n = seen[pad.number] = seen.get(pad.number, 0) + 1
                name = f"{fp.ref}.{pad.number}"
                out.append(
                    Violation(
                        self.id,
                        (fp.key,),
                        (fp.ref,),
                        f"pin{pad.number}" + (f"#{n}" if n > 1 else ""),
                        room,
                        lim.room,
                        "mm",
                        (int(placement.x[i]), int(placement.y[i])),
                        cost=(lim.room - room) / lim.room,
                        nets=(str(pad.net),),
                        pins=(name,),
                        extra={
                            "pin": name,
                            "locked": bool(placement.locked[i]),
                            "anchor": on_edge.get(i),
                        },
                        limit_ref=lim.ref,
                    )
                )
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the pins that need a track, on every part without an edge tab."""
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        return sum(len(p.pins) for p in st.parts), len(violations)

    def _new(self, st: _State, move: Move) -> list[Mapping[int, int]]:
        return [
            _rooms(st.static.footprints[r], st.parts[r], st.lims[r], st.idx, x, y, rot, sd)
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        ]

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        soft = 0.0
        for r, new in zip(move.rows, self._new(state, move), strict=True):
            d = _cost(new, state.lims[r]) - _cost(state.rooms[r], state.lims[r])
            if d:
                soft += d / state.lims[r].room
        return Delta(0, 0, state.weight * soft)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        rooms = list(state.rooms)
        for r, new in zip(move.rows, self._new(state, move), strict=True):
            rooms[r] = new
        return _State(state.static, state.idx, state.parts, state.lims, tuple(rooms), state.weight)

    def hint(self, v: Violation) -> str:
        limit = v.limit or 0
        text = (
            f"{v.extra['pin']} ({v.nets[0]}) can only leave between {v.refs[0]}'s pads and the board edge: "
            f"{nm_to_mm(v.measured):g} mm of room for the track centre, {nm_to_mm(limit):g} mm wanted. "
            f"Move {v.refs[0]} at least {nm_to_mm(limit - v.measured):g} mm away from the edge."
        )
        if v.extra.get("anchor"):
            text += f" Its anchor {v.extra['anchor']} holds it there: give the anchor an `inset_mm`."
        return text + (" (locked)" if v.extra.get("locked") else "")

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(EdgeExit())
