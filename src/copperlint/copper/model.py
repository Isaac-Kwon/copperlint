"""The copper model: indexes of a routed board plus lazily built per-net graphs.

``CopperModel(static, placement, routing)`` is cheap to create (it indexes items by net and layer and
computes layer heights). Pad polygons and net graphs are built on first use and cached; ``build_all`` builds
every net. The model never changes the board and never refills a zone.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Sequence
from fractions import Fraction

from copperlint.copper.arcs import flatten_arc
from copperlint.copper.graph import NetGraph
from copperlint.copper.kernels import (
    Capsule,
    Pt,
    Ring,
    Shape,
    area_vector_3d,
    polyline_covered_length,
    segment_polygon_intervals,
    vector_area_magnitude,
)
from copperlint.copper.values import (
    CoverInterval,
    IslandRef,
    LoopHop,
    LoopResult,
    PadCopper,
    PadRef,
    RefProfile,
)
from copperlint.core.geometry import pad_box_on_board, pad_polygon_on_board
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing, Via
from copperlint.core.units import Nm, div_round

DEFAULT_COPPER_NM = 35_000
"""Copper thickness used when the stack-up gives none (1 oz)."""
DEFAULT_BOARD_THICKNESS_NM = 1_600_000

_SWAP = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}


class CopperModel:
    """Copper connectivity of one board state. See the module docstring of ``copperlint.copper``."""

    def __init__(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        *,
        plane_nets: Iterable[str] | None = None,
    ) -> None:
        self.static = static
        self.placement = placement
        self.routing = routing
        self.layers: tuple[str, ...] = static.stackup.copper_layers
        self.layer_index: dict[str, int] = {n: i for i, n in enumerate(self.layers)}
        self.z, self.z_default, self.copper_thickness, self.copper_thickness_default = self._layer_heights()
        self.plane_nets: frozenset[str] = frozenset(
            plane_nets if plane_nets is not None else (n.name for n in static.nets if n.plane_net)
        )
        self._graphs: dict[str, NetGraph] = {}
        self._pad_cache: dict[PadRef, PadCopper] = {}
        self._arc_cache: dict[int, list[Pt]] = {}
        self._fp_by_key = {fp.key: i for i, fp in enumerate(static.footprints)}

        # pads by net (only pads with copper on a stack-up layer)
        self._pad_layers: dict[PadRef, tuple[int, ...]] = {}
        self._net_pads: dict[str, list[PadRef]] = {}
        for i, fp in enumerate(static.footprints):
            side = int(placement.side[i])
            for j, pad in enumerate(fp.pads):
                layers = self._map_pad_layers(pad.layers, side)
                if not layers or pad.kind is PadKind.NPTH:
                    continue
                ref = PadRef(i, j)
                self._pad_layers[ref] = layers
                if pad.net is not None:
                    self._net_pads.setdefault(pad.net, []).append(ref)

        self._tracks: dict[str, list[int]] = {}
        self._arcs: dict[str, list[int]] = {}
        self._vias: dict[str, list[int]] = {}
        for k, t in enumerate(routing.tracks):
            if t.net is not None:
                self._tracks.setdefault(t.net, []).append(k)
        for k, a in enumerate(routing.arcs):
            if a.net is not None:
                self._arcs.setdefault(a.net, []).append(k)
        for k, v in enumerate(routing.vias):
            if v.net is not None:
                self._vias.setdefault(v.net, []).append(k)

        # zone islands (teardrop zones are track copper of their pad, never a plane)
        self._islands: list[IslandRef] = []
        self._islands_by_layer: dict[int, list[IslandRef]] = {}
        self._islands_by_net: dict[str, list[IslandRef]] = {}
        self.teardrop_zones: tuple[int, ...] = tuple(k for k, z in enumerate(routing.zones) if z.teardrop)
        self._teardrop_rings: dict[tuple[str, int], list[Ring]] = {}
        for k in self.teardrop_zones:
            z = routing.zones[k]
            for fpoly in z.filled:
                li = self.layer_index.get(fpoly.layer)
                if z.net is not None and li is not None:
                    self._teardrop_rings.setdefault((z.net, li), []).append(Ring(fpoly.polygon))
        unfilled: list[int] = []
        for zi, z in enumerate(routing.zones):
            if z.teardrop:
                continue
            if not z.filled:
                if not z.is_filled:
                    unfilled.append(zi)  # a zone the file calls filled but that holds no copper has none
                continue
            for ri, fpoly in enumerate(z.filled):
                layer = self.layer_index.get(fpoly.layer)
                if layer is None:
                    continue
                ring = Ring(fpoly.polygon)
                isl = IslandRef(
                    id=f"Z:{zi}:{fpoly.layer}:{ri}",
                    zone=zi,
                    ring_index=ri,
                    layer=layer,
                    net=z.net,
                    polygon=fpoly.polygon,
                    ring=ring,
                    hatched=z.hatched,
                    connect_pads=z.connect_pads,
                    area2=abs(ring.area2()),
                )
                self._islands.append(isl)
                self._islands_by_layer.setdefault(layer, []).append(isl)
                if z.net is not None:
                    self._islands_by_net.setdefault(z.net, []).append(isl)
        self.unfilled_zones: tuple[int, ...] = tuple(unfilled)
        """Zones with an outline that the file does not call filled (never refilled by copperlint: their plane
        is unknown). A zone marked filled that holds no polygons is no copper, not unknown."""
        self._outline_area2: int | None = None

    # ------------------------------------------------------------------ layers

    def _layer_heights(self) -> tuple[tuple[Nm, ...], bool, tuple[Nm, ...], bool]:
        """z of each copper layer (mid-plane, top = 0), whether it is the equal-spacing default, the copper
        thickness used per layer and whether any thickness was defaulted."""
        st = self.static.stackup
        n = len(self.layers)
        if n == 0:
            return (), True, (), True
        copper_default = False
        thick: list[Nm] = []
        for layer in st.layers:
            if layer.kind == "copper":
                if layer.thickness is None:
                    copper_default = True
                thick.append(layer.thickness if layer.thickness is not None else DEFAULT_COPPER_NM)
        if not st.from_file or len(thick) != n:
            thick = [DEFAULT_COPPER_NM] * n
            copper_default = True
            total = st.board_thickness or DEFAULT_BOARD_THICKNESS_NM
            z = tuple(div_round(i * total, n - 1) if n > 1 else 0 for i in range(n))
            return z, True, tuple(thick), copper_default
        ok = True
        cursor2 = 0
        mids2: list[int] = []
        seen = 0
        for layer in st.layers:
            if layer.kind == "copper":
                t = thick[seen]
                seen += 1
                mids2.append(2 * cursor2 + t)
                cursor2 += t
            elif seen > 0 and seen < n and layer.kind in ("core", "prepreg"):
                if layer.thickness is None:
                    ok = False
                else:
                    cursor2 += layer.thickness
        # cursor2 above counts full thicknesses, mids2 was written as 2*cursor + t = twice the mid-plane
        if not ok:
            total = st.board_thickness or DEFAULT_BOARD_THICKNESS_NM
            z = tuple(div_round(i * total, n - 1) if n > 1 else 0 for i in range(n))
            return z, True, tuple(thick), copper_default
        z = tuple(div_round(m - mids2[0], 2) for m in mids2)
        return z, False, tuple(thick), copper_default

    def layer_of(self, name: str) -> int | None:
        return self.layer_index.get(name)

    def adjacent_layers(self, layer: int) -> tuple[int, ...]:
        """Copper layers next to ``layer`` in stack order: one for an outer layer, two for an inner one."""
        return tuple(i for i in (layer - 1, layer + 1) if 0 <= i < len(self.layers))

    def _map_pad_layers(self, names: Sequence[str], side: int) -> tuple[int, ...]:
        out: set[int] = set()
        for name in names:
            if name == "*.Cu":
                out.update(range(len(self.layers)))
            elif name.endswith(".Cu"):
                if side == 1:
                    name = _SWAP.get(name, name)
                i = self.layer_index.get(name)
                if i is not None:
                    out.add(i)
        return tuple(sorted(out))

    def via_span(self, via: Via) -> tuple[int, ...]:
        a, b = self.layer_index.get(via.layers[0]), self.layer_index.get(via.layers[1])
        if a is None or b is None:
            return ()
        lo, hi = min(a, b), max(a, b)
        return tuple(range(lo, hi + 1))

    # ------------------------------------------------------------------ ids and items

    def track_id(self, i: int) -> str:
        return self.routing.tracks[i].uuid or f"track#{i}"

    def arc_id(self, i: int) -> str:
        return self.routing.arcs[i].uuid or f"arc#{i}"

    def via_id(self, i: int) -> str:
        return self.routing.vias[i].uuid or f"via#{i}"

    def via_by_id(self, vid: str) -> Via | None:
        if not hasattr(self, "_via_index"):
            self._via_index: dict[str, Via] = {self.via_id(i): v for i, v in enumerate(self.routing.vias)}
        return self._via_index.get(vid)

    def arc_points(self, i: int) -> list[Pt]:
        pts = self._arc_cache.get(i)
        if pts is None:
            a = self.routing.arcs[i]
            pts = flatten_arc(a.start, a.mid, a.end)
            self._arc_cache[i] = pts
        return pts

    def net_pads(self, net: str) -> list[PadRef]:
        return self._net_pads.get(net, [])

    def net_tracks(self, net: str) -> list[int]:
        return self._tracks.get(net, [])

    def net_arcs(self, net: str) -> list[int]:
        return self._arcs.get(net, [])

    def net_vias(self, net: str) -> list[int]:
        return self._vias.get(net, [])

    def net_islands(self, net: str) -> list[IslandRef]:
        return self._islands_by_net.get(net, [])

    @property
    def net_names(self) -> list[str]:
        """Nets that have a pad or any copper, sorted by name."""
        names = set(self._net_pads) | set(self._tracks) | set(self._arcs) | set(self._vias)
        names |= set(self._islands_by_net)
        return sorted(names)

    # ------------------------------------------------------------------ pads

    def pad(self, ref: PadRef) -> PadCopper:
        """Copper of one pad on the board. Layers: ``*.Cu`` is every copper layer, a bottom part's ``F.Cu``
        pad lands on ``B.Cu``. Shapes are the polygons of ``core.geometry.pad_polygon_on_board``."""
        hit = self._pad_cache.get(ref)
        if hit is not None:
            return hit
        fp = self.static.footprints[ref.fp]
        pad = fp.pads[ref.pad]
        x, y = int(self.placement.x[ref.fp]), int(self.placement.y[ref.fp])
        rot, side = int(self.placement.rot[ref.fp]), int(self.placement.side[ref.fp])
        poly = pad_polygon_on_board(pad, x, y, rot, side)
        from copperlint.core.geometry import pad_center_on_board

        pc = PadCopper(
            ref=ref,
            id=f"P:{fp.key}:{ref.pad}",
            net=pad.net,
            kind=pad.kind,
            center=pad_center_on_board(pad, x, y, rot, side),
            layers=self._pad_layers.get(ref) or self._map_pad_layers(pad.layers, side),
            polygon=poly,
            ring=Ring(poly),
            zone_connect=pad.zone_connect,
            smd=pad.kind in (PadKind.SMD, PadKind.CONNECT),
        )
        self._pad_cache[ref] = pc
        return pc

    def find_pads(self, footprint: str, number: str) -> list[PadRef]:
        """Pads numbered ``number`` of the footprint with this key (symbol path or ``fp:<uuid>``) or, failing
        that, this reference designator."""
        idx = self._fp_by_key.get(footprint)
        rows = (
            [idx]
            if idx is not None
            else [i for i, f in enumerate(self.static.footprints) if f.ref == footprint]
        )
        return [
            PadRef(i, j)
            for i in rows
            for j, p in enumerate(self.static.footprints[i].pads)
            if p.number == number
        ]

    def pad_net(self, ref: PadRef) -> str | None:
        return self.static.footprints[ref.fp].pads[ref.pad].net

    def pad_z(self, ref: PadRef) -> Nm:
        """z of the pad's copper (its first layer, top-most for through-hole pads)."""
        layers = self._pad_layers.get(ref)
        return self.z[layers[0]] if layers else 0

    # ------------------------------------------------------------------ graphs

    def net(self, name: str) -> NetGraph:
        """The copper graph of a net (built on first use)."""
        g = self._graphs.get(name)
        if g is None:
            g = NetGraph(self, name)
            self._graphs[name] = g
        return g

    def build_all(self) -> int:
        """Build every net's graph; returns the number of nets."""
        names = self.net_names
        for n in names:
            self.net(n)
        return len(names)

    def routing_summary(self) -> dict[str, list[str]]:
        """Net names by routing state: ``fully_connected``, ``partly_connected``, ``unrouted``,
        ``single_pad``, ``no_pads``."""
        out: dict[str, list[str]] = {
            "fully_connected": [],
            "partly_connected": [],
            "unrouted": [],
            "single_pad": [],
            "no_pads": [],
        }
        for n in self.net_names:
            out[self.net(n).routing_state()].append(n)
        return out

    # ------------------------------------------------------------------ shapes of same-net copper

    def copper_shapes(
        self, net: str, layer: int, bbox: tuple[int, int, int, int] | None = None
    ) -> list[Shape]:
        """Tracks, arcs (as chords), vias, zone islands and teardrop fills of the net on the layer,
        optionally only those whose box meets ``bbox``. Pads are not included."""
        out: list[Shape] = []

        def near(xlo: int, ylo: int, xhi: int, yhi: int) -> bool:
            return bbox is None or not (xhi < bbox[0] or xlo > bbox[2] or yhi < bbox[1] or ylo > bbox[3])

        for ti in self.net_tracks(net):
            t = self.routing.tracks[ti]
            if self.layer_of(t.layer) != layer:
                continue
            r = t.width // 2 + 1
            if near(
                min(t.start[0], t.end[0]) - r,
                min(t.start[1], t.end[1]) - r,
                max(t.start[0], t.end[0]) + r,
                max(t.start[1], t.end[1]) + r,
            ):
                out.append(Capsule(t.start, t.end, t.width))
        for ai in self.net_arcs(net):
            a = self.routing.arcs[ai]
            if self.layer_of(a.layer) != layer:
                continue
            pts = self.arc_points(ai)
            r = a.width // 2 + 1
            for p, q in zip(pts, pts[1:], strict=False):
                if near(min(p[0], q[0]) - r, min(p[1], q[1]) - r, max(p[0], q[0]) + r, max(p[1], q[1]) + r):
                    out.append(Capsule(p, q, a.width))
        for vi in self.net_vias(net):
            v = self.routing.vias[vi]
            if layer in self.via_span(v):
                r = v.size // 2 + 1
                if near(v.at[0] - r, v.at[1] - r, v.at[0] + r, v.at[1] + r):
                    out.append(Capsule(v.at, v.at, v.size))
        for isl in self.net_islands(net):
            if isl.layer == layer and (bbox is None or isl.ring.box_hits(*bbox)):
                out.append(isl.ring)
        for ring in self._teardrop_rings.get((net, layer), ()):
            if bbox is None or ring.box_hits(*bbox):
                out.append(ring)
        return out

    def contact_ring(self, ref: PadRef, delta: Nm) -> list[Pt]:
        """Corners of the pad's bounding rectangle in its own rotated frame, grown by ``delta`` on every
        side, as a closed ring (4 points)."""
        fp = self.static.footprints[ref.fp]
        pad = fp.pads[ref.pad]
        grown = dataclasses.replace(pad, size=(pad.size[0] + 2 * delta, pad.size[1] + 2 * delta))
        poly = pad_box_on_board(
            grown,
            int(self.placement.x[ref.fp]),
            int(self.placement.y[ref.fp]),
            int(self.placement.rot[ref.fp]),
            int(self.placement.side[ref.fp]),
        )
        return [(int(a), int(b)) for a, b in poly.pts.tolist()]

    def contact_width(self, ref: PadRef, delta: Nm, layer: int | None = None) -> Nm:
        """Length of the ring around the pad (grown by ``delta``) that lies in same-net copper: tracks, arcs,
        vias and zone islands on the pad's layer, not the pad itself. Solid pours cover most of the ring,
        thermal reliefs only their spokes, a perpendicular trace its width."""
        pc = self.pad(ref)
        if pc.net is None or not pc.layers:
            return 0
        lay = pc.layers[0] if layer is None else layer
        ring = self.contact_ring(ref, delta)
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        shapes = self.copper_shapes(pc.net, lay, (min(xs), min(ys), max(xs), max(ys)))
        return polyline_covered_length(ring, shapes, closed=True)

    # ------------------------------------------------------------------ planes

    def outline_area2(self) -> int:
        """Doubled area of the board outline minus its cut-outs, in nm2."""
        if self._outline_area2 is None:
            ol = self.placement.outline
            total = abs(Ring(ol.outer).area2())
            for h in ol.holes:
                total -= abs(Ring(h).area2())
            self._outline_area2 = max(total, 0)
        return self._outline_area2

    def islands_on(self, layer: int) -> list[IslandRef]:
        """Every filled zone piece on the layer, in zone then file order (teardrop zones excluded)."""
        return self._islands_by_layer.get(layer, [])

    def plane_islands(self, layer: int, nets: Iterable[str] | None = None) -> list[IslandRef]:
        """Islands on the layer that belong to plane nets (default: the model's ``plane_nets``)."""
        ok = self.plane_nets if nets is None else frozenset(nets)
        return [i for i in self.islands_on(layer) if i.net in ok]

    def plane_coverage(self, layer: int, nets: Iterable[str] | None = None) -> Fraction:
        """Area of plane copper on the layer over the outline area, at most 1. A gating number only."""
        out = self.outline_area2()
        if out == 0:
            return Fraction(0)
        total = sum(i.area2 for i in self.plane_islands(layer, nets))
        return min(Fraction(total, out), Fraction(1))

    def ref_unknown(self, layer: int, nets: Iterable[str] | None = None) -> bool:
        """The layer's plane cannot be judged: a plane net's zone on it is hatched or has no fill."""
        ok = self.plane_nets if nets is None else frozenset(nets)
        name = self.layers[layer]
        for zi, z in enumerate(self.routing.zones):
            if z.teardrop or z.net not in ok or name not in z.layers:
                continue
            if z.hatched or zi in self.unfilled_zones:
                return True
        return False

    def reference_profile(
        self,
        a: Pt,
        b: Pt,
        layer: int,
        *,
        nets: Iterable[str] | None = None,
        min_coverage: Fraction = Fraction(1, 2),
    ) -> RefProfile:
        """Plane cover under the segment ``ab`` (board-local points on ``layer``).

        Candidates are the adjacent copper layers; one qualifies when its plane coverage is at least
        ``min_coverage`` and its fill is known. A point is covered when any qualifying layer has plane
        copper (any plane net; each cover interval names its island) under it."""
        cands = self.adjacent_layers(layer)
        qualifying: list[int] = []
        unknown: list[int] = []
        for c in cands:
            if self.ref_unknown(c, nets):
                unknown.append(c)
            elif self.plane_coverage(c, nets) >= min_coverage:
                qualifying.append(c)
        covers: list[CoverInterval] = []
        for c in qualifying:
            for isl in self.plane_islands(c, nets):
                for t0, t1 in segment_polygon_intervals(a, b, isl.ring):
                    covers.append(CoverInterval(c, isl.id, isl.net, t0, t1))
        spans = sorted((cv.t0, cv.t1) for cv in covers)
        merged: list[tuple[Fraction, Fraction]] = []
        for t0, t1 in spans:
            if merged and t0 <= merged[-1][1]:
                if t1 > merged[-1][1]:
                    merged[-1] = (merged[-1][0], t1)
            else:
                merged.append((t0, t1))
        gaps: list[tuple[Fraction, Fraction]] = []
        cur = Fraction(0)
        for t0, t1 in merged:
            if t0 > cur:
                gaps.append((cur, t0))
            cur = max(cur, t1)
        if cur < 1:
            gaps.append((cur, Fraction(1)))
        if not qualifying:
            gaps = []
            merged = []
        return RefProfile(
            layer=layer,
            candidates=cands,
            qualifying=tuple(qualifying),
            unknown=tuple(unknown),
            covers=tuple(sorted(covers, key=lambda c: (c.t0, c.t1, c.layer, c.island))),
            covered=tuple(merged),
            uncovered=tuple(gaps) if qualifying else (),
        )

    # ------------------------------------------------------------------ loops

    def pad_point(self, ref: PadRef) -> tuple[int, int, int]:
        c = self.pad(ref).center
        return (c[0], c[1], self.pad_z(ref))

    def loop_polygon(
        self,
        terminals: Sequence[PadRef | Sequence[PadRef]],
        *,
        copper: bool = True,
    ) -> LoopResult:
        """Closed 3-D loop through the terminals in order (the last closes back to the first).

        A terminal is one pad or several pads of one footprint (a pin token with several pads); several pads
        give their centroid (integer mean, half to even) where a straight hop meets them. A copper hop
        contributes every point of its path (so the loop climbs a via or a through-hole barrel where the
        path does); a straight hop contributes both of its terminal points. Per hop:
        the terminals share a footprint -> a straight segment (current through the part); same net and
        ``copper`` -> the shortest copper path (its points include via z-steps and straight island
        crossings); anything else -> ``unconnected`` (a straight segment is drawn and the loop is not
        ``complete``). With ``copper=False`` every hop is straight (placement estimate)."""
        terms: list[list[PadRef]] = [[t] if isinstance(t, PadRef) else sorted(t) for t in terminals]
        n = len(terms)
        pts3: list[tuple[int, int, int]] = []
        hops: list[LoopHop] = []

        def centroid(ts: list[PadRef]) -> tuple[int, int, int]:
            ps = [self.pad_point(r) for r in ts]
            k = len(ps)
            return (
                div_round(sum(p[0] for p in ps), k),
                div_round(sum(p[1] for p in ps), k),
                div_round(sum(p[2] for p in ps), k),
            )

        def add(p: tuple[int, int, int]) -> None:
            if not pts3 or pts3[-1] != p:
                pts3.append(p)

        complete = True
        for k in range(n):
            ta, tb = terms[k], terms[(k + 1) % n]
            nets_a = {self.pad_net(r) for r in ta}
            nets_b = {self.pad_net(r) for r in tb}
            same_part = bool({r.fp for r in ta} & {r.fp for r in tb})
            net = next(iter(nets_a)) if len(nets_a) == 1 and nets_a == nets_b else None
            pa, pb = centroid(ta), centroid(tb)
            nxt = (k + 1) % n
            if same_part:
                add(pa)
                add(pb)
                hops.append(LoopHop("part", k, nxt, None, 0))
            elif copper and net is not None:
                path = self.net(net).shortest_path(ta, tb)
                if path is None:
                    add(pa)
                    add(pb)
                    hops.append(LoopHop("unconnected", k, nxt, net, 0))
                    complete = False
                else:
                    for p in path.points:
                        add((p.x, p.y, p.z))
                    hops.append(LoopHop("copper", k, nxt, net, path.length))
            elif not copper and net is not None:
                add(pa)
                add(pb)
                hops.append(LoopHop("straight", k, nxt, net, 0))
            else:
                add(pa)
                add(pb)
                hops.append(LoopHop("unconnected", k, nxt, None, 0))
                complete = False
        while len(pts3) > 1 and pts3[-1] == pts3[0]:
            pts3.pop()
        vec = area_vector_3d(pts3) if len(pts3) >= 3 else (0, 0, 0)
        area = vector_area_magnitude(pts3) if len(pts3) >= 3 else 0
        return LoopResult(
            points=tuple(pts3),
            hops=tuple(hops),
            complete=complete,
            area_vector2=vec,
            area2=area if complete else 0,
        )
