"""Local wiring: join pad pairs inside placement groups with one straight or one L-shaped track.

Pure planning (no KiCad, network or file writing): board model in, a list of new tracks and a reason for
every pair that stays unwired out. Nothing is moved; only copper is added.

What is wired
-------------
* ``decap:<ic>`` groups: every pad of a capacitor that has a net is joined to the nearest pad of the IC on
  that net (the target pad of the decoupling fact first for the supply net).
* every other group (``xtal:<part>`` and approved intent groups): per net, the pads of the group's members
  that are not yet connected are joined, shortest pair first, like a minimum spanning tree.
* a pair whose pads already share copper (tracks, vias, pours) is left alone.

How a pair is wired
-------------------
Pad centre to pad centre on one copper layer both pads reach: a straight track, else an L (horizontal leg
first, then vertical leg first). The first candidate that is clear of everything on the board wins; layers
are tried in stack order. A candidate is clear when the track with its clearance does not touch

* copper of another net (pads, tracks, arcs, vias, filled pours) on that layer: clearance is the larger of
  the two nets' clearances, and for a pour at least the largest pour clearance of the board;
* a drilled hole (pad or via) other than the two pad holes it ends in: the hole clearance;
* a rule area that forbids tracks on the layer;
* the board outline: the copper to edge clearance, and both ends must lie inside the board.

Courtyards are not copper and are ignored. A safety margin (``WireRules.margin``) is added to every
clearance so the strict comparison survives pad polygons that are inscribed by about one micrometre.
Tracks placed earlier in the run are obstacles for later ones. Everything is integer nm; ties break by
id, so the result is deterministic and does not depend on dictionary order or on where the board sits.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

import numpy as np

from copperlint.copper import CopperModel, GridIndex, Ring
from copperlint.copper.kernels import (
    capsule_polygon_overlap,
    capsules_overlap,
    idist,
    seg_seg_d2n,
)
from copperlint.copper.values import PadRef
from copperlint.core.geometry import pad_abs_angle, rotate, to_board
from copperlint.core.model import BoardStatic, PadKind, Placement, Polygon, Routing, Track, Via
from copperlint.solver.evaluate import Pose
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.groups import derive

Pt = tuple[int, int]

DEFAULT_WIDTH_NM: Final = 200_000
DEFAULT_CLEARANCE_NM: Final = 200_000
DEFAULT_HOLE_CLEARANCE_NM: Final = 250_000
DEFAULT_EDGE_CLEARANCE_NM: Final = 500_000
DEFAULT_HOLE_TO_HOLE_NM: Final = 250_000
DEFAULT_MARGIN_NM: Final = 5_000

_UUID_NS: Final = uuid.UUID("5f2c1a52-8c64-4d0e-9d52-2b0c6f6d1a10")


@dataclass(frozen=True, slots=True)
class NetRule:
    width: int
    clearance: int
    source: str = "default"
    """Where the width came from: ``netclass``, ``board`` (modal width of the net's tracks) or ``default``."""


@dataclass(frozen=True, slots=True)
class WireRules:
    """Per-net width and clearance plus the board-wide limits. All nm."""

    default: NetRule = NetRule(DEFAULT_WIDTH_NM, DEFAULT_CLEARANCE_NM)
    nets: Mapping[str, NetRule] = field(default_factory=lambda: {})
    hole_clearance: int = DEFAULT_HOLE_CLEARANCE_NM
    edge_clearance: int = DEFAULT_EDGE_CLEARANCE_NM
    zone_clearance: int = 0
    """Largest local clearance of any pour on the board (applies between a pour and a new track)."""
    min_width: int = 0
    """Fab floor for track width; a class width below it is raised."""
    margin: int = DEFAULT_MARGIN_NM
    hole_to_hole: int = DEFAULT_HOLE_TO_HOLE_NM
    """Smallest web between two drilled holes (used for new vias only)."""

    def for_net(self, net: str | None) -> NetRule:
        if net is None:
            return self.default
        return self.nets.get(net, self.default)

    @property
    def max_clearance(self) -> int:
        return max(
            self.default.clearance,
            self.hole_clearance,
            self.edge_clearance,
            self.zone_clearance,
            *(r.clearance for r in self.nets.values()),
        )


# --------------------------------------------------------------------------- groups


@dataclass(frozen=True, slots=True)
class WireGroup:
    id: str
    kind: str  # "decap" | "xtal" | "intent"
    lead: int
    members: tuple[int, ...]
    targets: tuple[tuple[int, str | None], ...] = ()
    """``(satellite row, pad number of the lead it serves)``."""


def derive_wire_groups(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    facts: Mapping[str, Any],
    *,
    decap_limit_nm: int = 5_000_000,
) -> tuple[WireGroup, ...]:
    """The groups the placer works with (approved intent groups, decap groups, crystal groups), by id."""
    cfg = PlaceConfig()
    cons = build_constraints(static, placement, routing, intent, facts, cfg)
    poses: list[Pose] = [
        (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i]))
        for i in range(placement.n)
    ]
    # intent groups are taken as approved; the placer's arbitration between overlapping soft groups (a part
    # moves with one group only) does not apply to wiring, where a pad pair may serve several groups
    soft, _notes = derive(static, facts, replace(cons, groups=()), poses, decap_limit_nm)
    out = [WireGroup(g.id, "intent", g.lead, g.members) for g in cons.groups]
    out += [WireGroup(g.id, g.kind, g.lead, g.members, g.targets) for g in soft]
    return tuple(sorted(out, key=lambda g: g.id))


# --------------------------------------------------------------------------- result types


@dataclass(frozen=True, slots=True)
class WirePair:
    group: str
    net: str
    a: str
    """``REF.pad`` of the first pad."""
    b: str
    status: str  # "routed" | "unrouted" | "connected"
    reason: str = ""
    layer: str = ""
    shape: str = ""  # "straight" | "L-h" | "L-v"
    length_nm: int = 0
    width_nm: int = 0
    tracks: tuple[Track, ...] = ()


@dataclass(frozen=True, slots=True)
class WiringPlan:
    pairs: tuple[WirePair, ...]
    tracks: tuple[Track, ...]
    unfilled_zones: int = 0
    """Zones the file does not call filled: their later fill is not checked here."""

    def count(self, status: str) -> int:
        return sum(1 for p in self.pairs if p.status == status)


# --------------------------------------------------------------------------- obstacle index


class _Item:
    __slots__ = ("a", "b", "exempt", "floor", "hole", "kind", "label", "net", "owner", "ring", "width")

    def __init__(
        self,
        kind: str,
        net: str | None,
        label: str,
        *,
        a: Pt = (0, 0),
        b: Pt = (0, 0),
        width: int = 0,
        ring: Ring | None = None,
        floor: int = 0,
        hole: bool = False,
        owner: PadRef | None = None,
        exempt: frozenset[str] = frozenset(),
    ) -> None:
        self.exempt = exempt
        """Mask openings only: nets with a pad inside the opening, which have to reach it."""
        self.kind = kind
        self.net = net
        self.label = label
        self.a = a
        self.b = b
        self.width = width
        self.ring = ring
        self.floor = floor
        self.hole = hole
        self.owner = owner


def _bbox_of(item: _Item) -> tuple[int, int, int, int]:
    if item.ring is not None:
        return item.ring.bbox
    r = item.width // 2 + 1
    return (
        min(item.a[0], item.b[0]) - r,
        min(item.a[1], item.b[1]) - r,
        max(item.a[0], item.b[0]) + r,
        max(item.a[1], item.b[1]) + r,
    )


class Obstacles:
    """Everything a new track or via must keep clear of, per copper layer."""

    def __init__(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        model: CopperModel,
        rules: WireRules,
    ) -> None:
        self.rules = rules
        self.model = model
        n_layers = len(model.layers)
        self.items: list[_Item] = []
        self.item_layers: list[tuple[int, ...]] = []
        self.via_keepouts: list[tuple[Ring, frozenset[int], str]] = []
        self.grids: list[GridIndex] = [GridIndex() for _ in range(n_layers)]
        self.areas: list[list[int]] = [[] for _ in range(n_layers)]
        self.keepouts: list[list[int]] = [[] for _ in range(n_layers)]
        self.holes = GridIndex()
        self.outline_rings: list[Ring] = [Ring(placement.outline.outer)]
        self.outline_rings += [Ring(h) for h in placement.outline.holes]
        self.margin_edges: list[tuple[Pt, Pt]] = []
        """Segments of ``Margin`` graphics: copper keeps the edge clearance from them."""
        self.max_floor = 0
        """Largest local pad clearance."""
        self._build(static, placement, routing)

    # -- building ------------------------------------------------------------------------------------
    def _add(self, item: _Item, layers: Sequence[int]) -> None:
        idx = len(self.items)
        self.items.append(item)
        self.item_layers.append(tuple(layers))
        box = _bbox_of(item)
        self.max_floor = max(self.max_floor, item.floor)
        if item.hole:
            self.holes.insert(idx, *box)
        for layer in layers:
            if item.ring is not None and item.kind in ("zone", "keepout"):
                (self.keepouts if item.kind == "keepout" else self.areas)[layer].append(idx)
            elif not item.hole:
                self.grids[layer].insert(idx, *box)

    def _build(self, static: BoardStatic, placement: Placement, routing: Routing) -> None:
        m = self.model
        local = {(c.footprint, c.pad): c.clearance for c in static.local_clearances}
        for i, fp in enumerate(static.footprints):
            for j, pad in enumerate(fp.pads):
                ref = PadRef(i, j)
                pc = m.pad(ref)
                label = f"pad {fp.ref}.{pad.number}"
                floor = local.get((fp.key, j), 0)
                if pad.kind is not PadKind.NPTH and not pc.layers:
                    self._add_opening(
                        static, label, pc.ring, self._mask_sides(pad.layers, int(placement.side[i])), i
                    )
                if pad.kind is not PadKind.NPTH and pc.layers:
                    self._add(_Item("pad", pad.net, label, ring=pc.ring, owner=ref, floor=floor), pc.layers)
                if pad.drill is not None:
                    dx, dy = pad.drill
                    a = b = pc.center
                    if dx != dy:
                        half = abs(dx - dy) // 2
                        ang = pad_abs_angle(pad.angle, int(placement.rot[i]), int(placement.side[i]))
                        if dx < dy:
                            ang = (ang + 90_000) % 360_000
                        ox, oy = rotate((half, 0), ang)
                        a = (pc.center[0] - ox, pc.center[1] - oy)
                        b = (pc.center[0] + ox, pc.center[1] + oy)
                    self._add(
                        _Item(
                            "pad_hole",
                            pad.net,
                            f"hole of {label[4:]}",
                            a=a,
                            b=b,
                            width=min(dx, dy),
                            hole=True,
                            owner=ref,
                            floor=floor,
                        ),
                        (),
                    )
        for k, t in enumerate(routing.tracks):
            li = m.layer_of(t.layer)
            if li is not None:
                self._add(
                    _Item("track", t.net, f"track {m.track_id(k)}", a=t.start, b=t.end, width=t.width), (li,)
                )
        for k, arc in enumerate(routing.arcs):
            li = m.layer_of(arc.layer)
            if li is None:
                continue
            pts = m.arc_points(k)
            for p, q in zip(pts, pts[1:], strict=False):
                self._add(_Item("track", arc.net, f"arc {m.arc_id(k)}", a=p, b=q, width=arc.width), (li,))
        for k, v in enumerate(routing.vias):
            span = m.via_span(v)
            self._add(_Item("via", v.net, f"via {m.via_id(k)}", a=v.at, b=v.at, width=v.size), span)
            self._add(
                _Item(
                    "via_hole", v.net, f"hole of via {m.via_id(k)}", a=v.at, b=v.at, width=v.drill, hole=True
                ),
                (),
            )
        for li in range(len(m.layers)):
            for isl in m.islands_on(li):
                self._add(
                    _Item(
                        "zone",
                        isl.net,
                        f"pour {isl.net or '(no net)'}",
                        ring=isl.ring,
                        floor=self.rules.zone_clearance,
                    ),
                    (li,),
                )
        self._build_art(static, placement)
        for area in static.rule_areas:
            covered: list[int] = []
            for li, name in enumerate(m.layers):
                if name in area.layers or (
                    ("*.Cu" in area.layers or "F&B.Cu" in area.layers) and name in ("F.Cu", "B.Cu")
                ):
                    covered.append(li)
            label = f"keepout {area.name or 'rule area'}"
            if "vias" in area.forbids:
                self.via_keepouts.append((Ring(area.polygon), frozenset(covered), label))
            if "tracks" in area.forbids:
                self._add(_Item("keepout", None, label, ring=Ring(area.polygon)), covered)

    def _mask_sides(self, layers: Sequence[str], side: int) -> tuple[int, ...]:
        """Copper layers under the mask layers named (top-side names, swapped for a bottom part)."""
        as_copper = tuple(n[:-5] + ".Cu" for n in layers if n.endswith(".Mask"))
        return self.model._map_pad_layers(as_copper, side)  # pyright: ignore[reportPrivateUsage]

    def _inside(
        self, static: BoardStatic, box: tuple[int, int, int, int], layers: Sequence[int], fp: int | None
    ) -> frozenset[str]:
        """Nets of the pads (of one footprint, or of the board) whose copper the opening's box touches."""
        rows = range(len(static.footprints)) if fp is None else (fp,)
        out: set[str] = set()
        for i in rows:
            for j, pad in enumerate(static.footprints[i].pads):
                pc = self.model.pad(PadRef(i, j))
                if pad.net is None or not set(pc.layers).intersection(layers):
                    continue
                if pc.ring.box_hits(*box):
                    out.add(pad.net)
        return frozenset(out)

    def _add_opening(
        self, static: BoardStatic, label: str, ring: Ring, layers: Sequence[int], fp: int | None
    ) -> None:
        """A solder mask opening without copper of its own: other copper under it is a mask bridge."""
        if layers:
            exempt = self._inside(static, ring.bbox, layers, fp)
            self._add(_Item("mask", None, f"mask opening of {label}", ring=ring, exempt=exempt), layers)

    def _build_art(self, static: BoardStatic, placement: Placement) -> None:
        """Copper graphics, custom pad primitives and ``Margin`` lines."""
        rows = static.index
        for art in static.copper_art:
            pts: list[Pt] = list(art.points)
            side, owner, label = 0, None, "copper graphic"
            if art.footprint is not None:
                row = rows.get(art.footprint)
                if row is None:
                    continue
                side = int(placement.side[row])
                moved = to_board(
                    np.array(pts, dtype=np.int64),
                    int(placement.x[row]),
                    int(placement.y[row]),
                    int(placement.rot[row]),
                    side,
                )
                pts = [(int(x), int(y)) for x, y in moved.tolist()]
                label = f"copper graphic of {static.footprints[row].ref}"
                if art.pad is not None:
                    owner = PadRef(row, art.pad)
                    label = f"pad {static.footprints[row].ref}.{static.footprints[row].pads[art.pad].number}"
            chain = [*pts, pts[0]] if art.filled else pts
            if "Margin" in art.layers:
                self.margin_edges += list(zip(chain, chain[1:], strict=False))
            layers = self.model._map_pad_layers(art.layers, side)  # pyright: ignore[reportPrivateUsage]
            # footprint art is stored as the top-side view, as pads are
            openings = self._mask_sides(art.layers, side)
            if openings and pts:
                row = None if art.footprint is None else rows[art.footprint]
                xs, ys = [x for x, _ in pts], [y for _, y in pts]
                exempt = self._inside(static, (min(xs), min(ys), max(xs), max(ys)), openings, row)
                name = f"mask opening of {label}"
                corners = [p for k, p in enumerate(pts) if p != pts[k - 1]]
                if art.filled and len(set(corners)) >= 3:
                    opening = Ring(Polygon(np.array(corners, dtype=np.int64)))
                    self._add(_Item("mask", None, name, ring=opening, exempt=exempt), openings)
                if art.width > 0 or not art.filled:
                    for a, b in zip(chain, chain[1:], strict=False):
                        stroke = max(art.width, 1)
                        self._add(_Item("mask", None, name, a=a, b=b, width=stroke, exempt=exempt), openings)
            if not layers:
                continue
            corners = [p for k, p in enumerate(pts) if p != pts[k - 1]]
            if art.filled and len(set(corners)) >= 3:
                ring = Ring(Polygon(np.array(corners, dtype=np.int64)))
                kind = "pad" if owner is not None else "graphic"
                self._add(_Item(kind, art.net, label, ring=ring, owner=owner), layers)
            if art.width > 0 or not art.filled:
                for a, b in zip(chain, chain[1:], strict=False):
                    self._add(_Item("track", art.net, label, a=a, b=b, width=max(art.width, 1)), layers)

    def mark(self) -> int:
        """A point to ``rollback`` to: the items added after it can be taken away again."""
        return len(self.items)

    def rollback(self, mark: int) -> None:
        """Removes the items added after ``mark`` (the board's own items and the earlier ones stay)."""
        for index in (*self.grids, self.holes):
            for key in list(index.cells):
                ids = index.cells[key]
                while ids and ids[-1] >= mark:
                    ids.pop()
                if not ids:
                    del index.cells[key]
        for lists in (self.areas, self.keepouts):
            for ids in lists:
                while ids and ids[-1] >= mark:
                    ids.pop()
        del self.items[mark:]
        del self.item_layers[mark:]

    def add_track(self, t: Track) -> None:
        li = self.model.layer_of(t.layer)
        if li is not None:
            self._add(_Item("track", t.net, "new track", a=t.start, b=t.end, width=t.width), (li,))

    def add_via(self, v: Via) -> None:
        """A via placed earlier in a run: its copper and its hole are obstacles for later items."""
        self._add(_Item("via", v.net, "new via", a=v.at, b=v.at, width=v.size), self.model.via_span(v))
        self._add(_Item("via_hole", v.net, "hole of new via", a=v.at, b=v.at, width=v.drill, hole=True), ())

    # -- queries -------------------------------------------------------------------------------------
    def _pair_clearance(self, item: _Item, own: NetRule) -> int:
        other = (
            self.rules.for_net(item.net).clearance if item.net is not None else self.rules.default.clearance
        )
        return max(own.clearance, other, item.floor)

    def blocker(
        self,
        layer: int,
        pts: Sequence[Pt],
        width: int,
        net: str,
        terminals: Collection[PadRef],
        *,
        own_net_holes: bool = False,
    ) -> str | None:
        """Description of the first obstacle the polyline touches on ``layer``, or None when it is clear.
        The holes of the ``terminals`` pads are exempt; ``own_net_holes`` exempts every hole of ``net``
        (hole clearance is between nets)."""
        for p, q in zip(pts, pts[1:], strict=False):
            why = self._segment_blocker(layer, p, q, width, net, terminals, own_net_holes=own_net_holes)
            if why is not None:
                return why
        return None

    def _segment_blocker(
        self,
        layer: int,
        a: Pt,
        b: Pt,
        width: int,
        net: str,
        terminals: Collection[PadRef],
        *,
        own_net_holes: bool = False,
        track_keepouts: bool = True,
    ) -> str | None:
        rules = self.rules
        own = rules.for_net(net)
        margin = rules.margin
        r = width // 2 + max(rules.max_clearance, self.max_floor) + margin + 1
        xlo, ylo = min(a[0], b[0]) - r, min(a[1], b[1]) - r
        xhi, yhi = max(a[0], b[0]) + r, max(a[1], b[1]) + r
        found: list[tuple[int, str]] = []
        for idx in self.grids[layer].query(xlo, ylo, xhi, yhi):
            it = self.items[idx]
            if it.net == net or net in it.exempt:
                continue
            c = margin if it.kind == "mask" else self._pair_clearance(it, own) + margin
            if it.ring is not None:
                if capsule_polygon_overlap(a, b, width + 2 * c, it.ring):
                    found.append((idx, f"{it.label} (net {it.net or 'none'}): clearance"))
            elif capsules_overlap(a, b, width + 2 * c, it.a, it.b, it.width):
                found.append((idx, f"{it.label} (net {it.net or 'none'}): clearance"))
        for idx in self.areas[layer]:
            it = self.items[idx]
            if it.net == net or it.ring is None or not it.ring.box_hits(xlo, ylo, xhi, yhi):
                continue
            c = self._pair_clearance(it, own) + margin
            if capsule_polygon_overlap(a, b, width + 2 * c, it.ring):
                found.append((idx, f"{it.label}: clearance (zone fill)"))
        for idx in self.keepouts[layer] if track_keepouts else ():
            it = self.items[idx]
            if it.ring is not None and capsule_polygon_overlap(a, b, width + 2 * margin, it.ring):
                found.append((idx, f"{it.label}: tracks forbidden"))
        for idx in self.holes.query(xlo, ylo, xhi, yhi):
            it = self.items[idx]
            if it.owner in terminals or (own_net_holes and it.net == net):
                continue
            hc = max(own.clearance, rules.hole_clearance, it.floor) + margin
            if capsules_overlap(a, b, width + 2 * hc, it.a, it.b, it.width):
                found.append((idx, f"{it.label}: hole clearance"))
        edge = self._edge_blocker(a, b, width)
        if edge is not None:
            found.append((len(self.items), edge))
        if not found:
            return None
        return min(found)[1]

    def via_blocker(
        self,
        at: Pt,
        size: int,
        drill: int,
        layers: Sequence[int],
        net: str,
        allow_in_pads: Collection[PadRef] = (),
    ) -> str | None:
        """Why a through via of ``net`` spanning ``layers`` cannot go at ``at``, or None.

        Copper and edge clearance as for a track of width ``size`` on every spanned layer, hole clearance
        to other nets, the hole to hole web to every drilled hole (own net included), rule areas that
        forbid vias, and no hole inside an SMD pad of any net unless the pad is in ``allow_in_pads``."""
        rules = self.rules
        for li in layers:
            why = self._segment_blocker(li, at, at, size, net, (), own_net_holes=True, track_keepouts=False)
            if why is not None:
                return why
        web = drill + 2 * rules.hole_to_hole
        r = web // 2 + 1
        for idx in self.holes.query(at[0] - r, at[1] - r, at[0] + r, at[1] + r):
            it = self.items[idx]
            if capsules_overlap(at, at, web, it.a, it.b, it.width):
                return f"{it.label}: hole to hole distance"
        for ring, covered, label in self.via_keepouts:
            if covered.intersection(layers) and capsule_polygon_overlap(
                at, at, size + 2 * rules.margin, ring
            ):
                return f"{label}: vias forbidden"
        r = size // 2 + rules.margin + 1
        for li in layers:
            for idx in self.grids[li].query(at[0] - r, at[1] - r, at[0] + r, at[1] + r):
                it = self.items[idx]
                if it.kind != "mask":
                    continue
                reach = size + 2 * rules.margin
                if (
                    capsule_polygon_overlap(at, at, reach, it.ring)
                    if it.ring is not None
                    else capsules_overlap(at, at, reach, it.a, it.b, it.width)
                ):
                    return f"{it.label}: via under a mask opening"
        r = drill // 2 + 1
        for li in layers:
            for idx in self.grids[li].query(at[0] - r, at[1] - r, at[0] + r, at[1] + r):
                it = self.items[idx]
                if it.kind != "pad" or it.ring is None or it.owner is None or it.owner in allow_in_pads:
                    continue
                if self.model.pad(it.owner).smd and capsule_polygon_overlap(at, at, drill, it.ring):
                    return f"{it.label}: via hole in an SMD pad"
        return None

    def _edge_blocker(self, a: Pt, b: Pt, width: int) -> str | None:
        rules = self.rules
        for p in (a, b):
            if self.outline_rings[0].contains(p) < 0 or any(
                h.contains(p) > 0 for h in self.outline_rings[1:]
            ):
                return "outside the board outline"
        reach = width // 2 + rules.edge_clearance + rules.margin
        d = width + 2 * reach - width  # = 2 * reach, used as capsule width below
        xlo, ylo = min(a[0], b[0]) - reach - 1, min(a[1], b[1]) - reach - 1
        xhi, yhi = max(a[0], b[0]) + reach + 1, max(a[1], b[1]) + reach + 1
        for ring in self.outline_rings:
            for ex0, ey0, ex1, ey1 in ring.edges_in_box(xlo, ylo, xhi, yhi):
                n, den = seg_seg_d2n(a, b, (ex0, ey0), (ex1, ey1))
                if 4 * n <= d * d * den:
                    return "board outline: copper to edge clearance"
        for p, q in self.margin_edges:
            n, den = seg_seg_d2n(a, b, p, q)
            if 4 * n <= d * d * den:
                return "margin line: copper to edge clearance"
        return None


_Obstacles = Obstacles  # the pour planner still imports this name


# --------------------------------------------------------------------------- routing one pair


def _candidates(a: Pt, b: Pt) -> list[tuple[str, tuple[Pt, ...]]]:
    out: list[tuple[str, tuple[Pt, ...]]] = [("straight", (a, b))]
    if a[0] != b[0] and a[1] != b[1]:
        out.append(("L-h", (a, (b[0], a[1]), b)))
        out.append(("L-v", (a, (a[0], b[1]), b)))
    return out


def _poly_len(pts: Sequence[Pt]) -> int:
    return sum(idist(p, q) for p, q in zip(pts, pts[1:], strict=False))


def _track_uuid(net: str, layer: str, a: Pt, b: Pt, width: int) -> str:
    return str(uuid.uuid5(_UUID_NS, f"{net}|{layer}|{a[0]},{a[1]}|{b[0]},{b[1]}|{width}"))


class _Union:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def plan_wiring(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    groups: Sequence[WireGroup],
    rules: WireRules,
) -> WiringPlan:
    """Wire the pad pairs of ``groups`` (already sorted by id). See the module docstring."""
    model = CopperModel(static, placement, routing)
    obs = Obstacles(static, placement, routing, model, rules)
    unions: dict[str, _Union] = {}
    comp_of: dict[str, dict[PadRef, int]] = {}

    def components(net: str) -> dict[PadRef, int]:
        got = comp_of.get(net)
        if got is None:
            got = {}
            for k, pads in enumerate(model.net(net).pad_components()):
                for p in pads:
                    got[p] = k
            comp_of[net] = got
        return got

    def union_of(net: str) -> _Union:
        u = unions.get(net)
        if u is None:
            u = unions[net] = _Union()
        return u

    def comp(net: str, ref: PadRef) -> Any:
        c = components(net).get(ref)
        return ("c", c) if c is not None else ("p", ref.fp, ref.pad)

    def name(ref: PadRef) -> str:
        fp = static.footprints[ref.fp]
        return f"{fp.ref}.{fp.pads[ref.pad].number}"

    out_pairs: list[WirePair] = []
    all_tracks: list[Track] = []

    def center(ref: PadRef) -> Pt:
        return model.pad(ref).center

    def try_pair(gid: str, net: str, a: PadRef, b: PadRef) -> WirePair:
        ca, cb = center(a), center(b)
        la, lb = model.pad(a).layers, model.pad(b).layers
        common = sorted(set(la) & set(lb))
        an, bn = name(a), name(b)
        if not common:
            return WirePair(gid, net, an, bn, "unrouted", "pads share no copper layer (needs a via)")
        rule = rules.for_net(net)
        width = max(rule.width, rules.min_width)
        cap = min(*static.footprints[a.fp].pads[a.pad].size, *static.footprints[b.fp].pads[b.pad].size)
        if width > cap:
            width = max(cap, rules.min_width)
        first_reason = ""
        tried = 0
        for li in common:
            lname = model.layers[li]
            for shape, pts in _candidates(ca, cb):
                tried += 1
                why = obs.blocker(li, pts, width, net, (a, b))
                if why is None:
                    tracks = tuple(
                        Track(p, q, width, lname, net, _track_uuid(net, lname, p, q, width))
                        for p, q in zip(pts, pts[1:], strict=False)
                    )
                    return WirePair(
                        gid,
                        net,
                        an,
                        bn,
                        status="routed",
                        layer=lname,
                        shape=shape,
                        length_nm=_poly_len(pts),
                        width_nm=width,
                        tracks=tracks,
                    )
                if not first_reason:
                    first_reason = f"{lname} {shape}: {why}"
        return WirePair(
            gid,
            net,
            an,
            bn,
            status="unrouted",
            reason=f"{first_reason} ({tried} candidate routes blocked)",
            width_nm=width,
        )

    for g in sorted(groups, key=lambda g: g.id):
        explicit = g.kind == "decap"
        for net, cands in _group_candidates(static, model, g):
            u = union_of(net)
            if not explicit:
                roots = {u.find(comp(net, p)) for ab in cands for p in ab}
                if len(roots) == 1:
                    a, b = cands[0]
                    out_pairs.append(
                        WirePair(g.id, net, name(a), name(b), "connected", "pads already share copper")
                    )
                    continue
            failed: list[tuple[PadRef, PadRef, WirePair]] = []
            for a, b in cands:
                if u.find(comp(net, a)) == u.find(comp(net, b)):
                    if explicit:
                        out_pairs.append(
                            WirePair(g.id, net, name(a), name(b), "connected", "pads already share copper")
                        )
                    continue
                res = try_pair(g.id, net, a, b)
                if res.status == "routed":
                    u.union(comp(net, a), comp(net, b))
                    out_pairs.append(res)
                    all_tracks.extend(res.tracks)
                    for t in res.tracks:
                        obs.add_track(t)
                else:
                    failed.append((a, b, res))
            reported: set[tuple[Any, Any]] = set()
            for a, b, res in failed:
                ra, rb = u.find(comp(net, a)), u.find(comp(net, b))
                if ra == rb:
                    continue
                k = (min(ra, rb), max(ra, rb)) if explicit is False else (name(a), name(b))
                if k in reported:
                    continue
                reported.add(k)
                out_pairs.append(res)
    return WiringPlan(tuple(out_pairs), tuple(all_tracks), len(model.unfilled_zones))


def _group_candidates(
    static: BoardStatic, model: CopperModel, g: WireGroup
) -> list[tuple[str, list[tuple[PadRef, PadRef]]]]:
    """Per net (sorted by name), the candidate pad pairs of one group, shortest first."""

    def pads_of(row: int) -> list[PadRef]:
        return [PadRef(row, j) for j in range(len(static.footprints[row].pads))]

    def d2(a: PadRef, b: PadRef) -> int:
        pa, pb = model.pad(a).center, model.pad(b).center
        return (pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2

    def net_of(ref: PadRef) -> str | None:
        return model.pad_net(ref)

    def key(a: PadRef, b: PadRef) -> tuple[int, int, int, int, int]:
        return (d2(a, b), a.fp, a.pad, b.fp, b.pad)

    result: dict[str, list[tuple[PadRef, PadRef]]] = {}
    if g.kind == "decap":
        for cap, ic_pad in g.targets:
            lead_pads = pads_of(g.lead)
            target_nets = {
                net_of(p)
                for p in lead_pads
                if ic_pad is not None and static.footprints[g.lead].pads[p.pad].number == ic_pad
            }
            for cp in pads_of(cap):
                net = net_of(cp)
                if net is None:
                    continue
                pool = [
                    p
                    for p in lead_pads
                    if net_of(p) == net
                    and (net not in target_nets or static.footprints[g.lead].pads[p.pad].number == ic_pad)
                ] or [p for p in lead_pads if net_of(p) == net]
                if not pool:
                    continue
                best = min(pool, key=lambda p: key(cp, p))
                result.setdefault(net, []).append((cp, best))
    else:
        by_net: dict[str, list[PadRef]] = {}
        for row in g.members:
            for p in pads_of(row):
                n = net_of(p)
                if n is not None:
                    by_net.setdefault(n, []).append(p)
        for net, pads in by_net.items():
            pairs = [(a, b) for k, a in enumerate(pads) for b in pads[k + 1 :] if a.fp != b.fp]
            pairs.sort(key=lambda ab: key(*ab))
            if pairs:
                result[net] = pairs
    return [(n, result[n]) for n in sorted(result)]
