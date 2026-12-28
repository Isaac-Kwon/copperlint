"""Fanout: one dog-bone (a short stub and a through via) for every SMD pad of a plane net.

Pure planning (no KiCad, network or file writing), integer nm in the board-local frame. A pad of a plane net
that is not on its plane layer cannot join the plane by itself, so it gets a via that pierces the plane.
The via sits a little way out from the pad on the pad's own layer, joined to the pad by a stub.

Every candidate is judged by the exact check of ``Obstacles`` (``blocker`` for the stub, ``via_blocker`` for
the via); nothing here loosens it. Accepted stubs and vias are added to the ``Obstacles`` before the
caller rasterises, so signal nets route around them.

Order and candidates (all integer arithmetic, so the result does not depend on file order):

* pads in pin-key order (footprint key, pad number);
* directions: the pad axis pointing most outward from the part centroid (ties: the long axis), then
  the other axis pointing away, then
  the two remaining directions (the other axis toward the centroid, the long axis toward it). On a part
  with ``INWARD_PADS`` pads or more (there the long axis of an oblong pad counts as the outward one) the
  axis toward the centroid goes first and the outward one last: a via
  outside a pin row stands where the signals of its neighbours leave, one under the body does not;
* each direction at ``d = half extent of the pad + via radius + clearance + margin + k * pitch``,
  ``k = 0 .. K`` (heuristic ``K = 4``), while ``d <= max_nm``;
* a pad that may take a via in the pad (``via_in_pad``) tries its centre first and then the same list.

A via of a region net must lie inside its region and keep half the split gap plus its own radius from the
region edge. A pad without a legal candidate is reported in ``misses`` and keeps the kernel's pour drop.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from copperlint.copper import Ring
from copperlint.copper.kernels import pt_seg_d2n
from copperlint.copper.values import PadRef
from copperlint.core.geometry import pad_abs_angle, rotate
from copperlint.core.model import BoardStatic, Placement, Track, Via, ViaKind
from copperlint.solver.route.commit import NS_ROUTE
from copperlint.solver.wire import Obstacles

Pt = tuple[int, int]

MAX_NM: Final = 2_000_000
"""Default ``fanout_max_mm``: furthest a via may sit from its pad centre."""
INWARD_PADS: Final = 16
"""Heuristic: a part with this many pads gets its vias on the inner side of its pin rows where they fit."""
STEPS: Final = 5
"""Heuristic: distances ``k = 0 .. STEPS - 1`` per direction."""
DEFAULT_PITCH_NM: Final = 100_000
_UNIT: Final = 1 << 20
"""Fixed-point scale of the direction vectors."""

__all__ = ["FanoutMiss", "FanoutNet", "FanoutResult", "fanout"]


@dataclass(frozen=True, slots=True)
class FanoutNet:
    """One plane net: where its plane is and what its stubs and vias look like (nm)."""

    name: str
    plane_layer: int
    """Copper layer index of the plane that the net's vias must pierce (pads on it need no fanout)."""
    width: int
    via: int
    drill: int
    region: Ring | None = None
    region_id: str = ""
    region_inset: int = 0
    """Half the split gap: a via keeps ``region_inset + via / 2`` from the region edge."""
    exclude: tuple[Ring, ...] = ()
    """Regions of other nets on the same plane: a via keeps the same distance from them, outside."""


@dataclass(frozen=True, slots=True)
class FanoutMiss:
    pad: PadRef
    net: str
    reason: str


@dataclass(frozen=True, slots=True)
class FanoutResult:
    tracks: tuple[Track, ...]
    vias: tuple[Via, ...]
    misses: tuple[FanoutMiss, ...]
    pads: frozenset[PadRef]
    """Pads that got a via (also those with a via in the pad and no stub)."""
    via_of: Mapping[PadRef, str] = field(default_factory=lambda: {})
    """Pad -> uuid of its via."""


def _dot(a: Pt, b: Pt) -> int:
    return a[0] * b[0] + a[1] * b[1]


def _clear_of(at: Pt, ring: Ring, reach: int) -> bool:
    """No edge of ``ring`` within ``reach`` of ``at`` (exact, integer)."""
    box = (at[0] - reach - 1, at[1] - reach - 1, at[0] + reach + 1, at[1] + reach + 1)
    for x0, y0, x1, y1 in ring.edges_in_box(*box):
        n, d = pt_seg_d2n(at, (x0, y0), (x1, y1))
        if n <= reach * reach * d:
            return False
    return True


def _inside_region(at: Pt, net: FanoutNet) -> bool:
    reach = net.region_inset + net.via // 2
    ring = net.region
    if ring is not None and (ring.contains(at) <= 0 or not _clear_of(at, ring, reach)):
        return False
    return all(ring.contains(at) < 0 and _clear_of(at, ring, reach) for ring in net.exclude)


def _directions(long_axis: Pt, short_axis: Pt, away: Pt) -> list[Pt]:
    """Fixed-point unit vectors: long away, short away, short toward, long toward."""

    def sign(v: Pt) -> Pt:
        return v if _dot(v, away) >= 0 else (-v[0], -v[1])

    la, sa = sign(long_axis), sign(short_axis)
    return [la, sa, (-sa[0], -sa[1]), (-la[0], -la[1])]


def _legal(
    obs: Obstacles,
    net: FanoutNet,
    ref: PadRef,
    layer: int,
    pad_at: Pt,
    at: Pt,
    stub_w: int,
    span: tuple[int, ...],
    allow: frozenset[PadRef],
) -> bool:
    """Region, stub and via all pass; a via on the pad centre needs no stub."""
    if not _inside_region(at, net):
        return False
    if at != pad_at and obs.blocker(layer, (pad_at, at), stub_w, net.name, (ref,), own_net_holes=True):
        return False
    return obs.via_blocker(at, net.via, net.drill, span, net.name, allow) is None


def fanout(
    static: BoardStatic,
    placement: Placement,
    obs: Obstacles,
    nets: Sequence[FanoutNet],
    *,
    via_in_pad: Collection[PadRef] = (),
    max_nm: int = MAX_NM,
    pitch: int = DEFAULT_PITCH_NM,
    origin: Pt,
) -> FanoutResult:
    """Give each SMD pad of the ``nets`` that is off its plane layer one stub and one through via.

    Accepted items are added to ``obs``. ``via_in_pad`` is the set of pads a via may sit in (a part that
    requires it, an exposed pad under the thermal exemption, a person's approval; P5 builds it as
    ``_allow_in_pads`` does). Geometry is board-local; ``origin`` (required) only feeds
    the item ids (they come from board coordinates), as in ``Session.tracks_of``."""
    model = obs.model
    by_net = {n.name: n for n in nets}
    if len(by_net) != len(nets):
        raise ValueError("a net may appear once in the fanout nets")
    copper = model.layers
    work: list[tuple[str, str, int, int]] = []
    for row, fp in enumerate(static.footprints):
        for j, pad in enumerate(fp.pads):
            if pad.net in by_net:
                work.append((fp.key, pad.number, row, j))
    work.sort()
    tracks: list[Track] = []
    vias: list[Via] = []
    misses: list[FanoutMiss] = []
    done: set[PadRef] = set()
    via_of: dict[PadRef, str] = {}
    centroid: dict[int, Pt] = {}
    ox, oy = origin
    for _key, _number, row, j in work:
        fp = static.footprints[row]
        pad = fp.pads[j]
        assert pad.net is not None
        net = by_net[pad.net]
        ref = PadRef(row, j)
        pc = model.pad(ref)
        if not pc.smd or net.plane_layer in pc.layers or not pc.layers:
            continue
        if row not in centroid:
            cs = [model.pad(PadRef(row, k)).center for k in range(len(fp.pads))]
            centroid[row] = (sum(c[0] for c in cs) // len(cs), sum(c[1] for c in cs) // len(cs))
        c = pc.center
        away = (c[0] - centroid[row][0], c[1] - centroid[row][1])
        ang = pad_abs_angle(pad.angle, int(placement.rot[row]), int(placement.side[row]))
        ax, ay = rotate((_UNIT, 0), ang), rotate((0, _UNIT), ang)
        long_axis, short_axis = (ax, ay) if pad.size[0] >= pad.size[1] else (ay, ax)
        inward = len(fp.pads) >= INWARD_PADS
        pin = (
            inward and pad.size[0] != pad.size[1]
        )  # an oblong pin points out of its row, also at the row's end
        if not pin and abs(_dot(short_axis, away)) > abs(_dot(long_axis, away)):
            long_axis, short_axis = short_axis, long_axis  # the axis that points outward goes first
        dirs = _directions(long_axis, short_axis, away)
        if inward:
            dirs = [dirs[3], dirs[1], dirs[2], dirs[0]]  # leave the space outside the row to signals
        layer = pc.layers[0]
        clearance = obs.rules.for_net(net.name).clearance + obs.rules.margin
        stub_w = min(net.width, min(pad.size))
        spans = (copper[0], copper[-1])
        span = model.via_span(Via(c, net.via, net.drill, spans, ViaKind.THROUGH, net.name))
        allow = frozenset({ref}) if ref in via_in_pad else frozenset[PadRef]()
        found: Pt | None = None

        if ref in via_in_pad and _legal(obs, net, ref, layer, c, c, stub_w, span, allow):
            found = c
        for u in () if found else dirs:
            reach = max(_dot(p, u) for p in pc.ring.pts) - _dot(c, u)
            half = -(-reach // _UNIT)
            base = half + net.via // 2 + clearance
            for k in range(STEPS):
                d = base + k * pitch
                if d > max_nm:
                    break
                at = (c[0] + (u[0] * d + _UNIT // 2) // _UNIT, c[1] + (u[1] * d + _UNIT // 2) // _UNIT)
                if _legal(obs, net, ref, layer, c, at, stub_w, span, allow):
                    found = at
                    break
            if found is not None:
                break
        if found is None:
            why = f"no fanout inside region {net.region_id}" if net.region is not None else "no fanout via"
            misses.append(FanoutMiss(ref, net.name, why))
            continue
        if found != c:
            a, b = sorted((c, found))
            lname = copper[layer]
            key = f"track|{net.name}|{lname}|{a[0] + ox},{a[1] + oy}|{b[0] + ox},{b[1] + oy}|{stub_w}"
            t = Track(a, b, stub_w, lname, net.name, str(uuid.uuid5(NS_ROUTE, key)))
            tracks.append(t)
            obs.add_track(t)
        vkey = f"via|{net.name}|{found[0] + ox},{found[1] + oy}|{net.via}|{net.drill}"
        v = Via(found, net.via, net.drill, spans, ViaKind.THROUGH, net.name, str(uuid.uuid5(NS_ROUTE, vkey)))
        vias.append(v)
        via_of[ref] = v.uuid or ""
        obs.add_via(v)
        done.add(ref)
    return FanoutResult(tuple(tracks), tuple(vias), tuple(misses), frozenset(done), via_of)
