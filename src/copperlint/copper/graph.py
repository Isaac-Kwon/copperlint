"""Per-net copper graph: construction and path queries.

Nodes sit on one copper layer at a point: a pad centre, a track or arc vertex, a via barrel (one node per
layer of its span), or a junction where one piece of copper touches another. Items spanning layers (vias,
through-hole pads) have a node per layer joined by vertical edges of weight ``|z_a - z_b|``.

Pads and zone islands are *areas*: every attachment point of an area reaches every other one by a straight
traversal (weight = straight distance, rounded to the nearest nm). Tracks, arcs and vias are edges.
Same-net copper that overlaps is connected (touching counts), like KiCad connectivity.

Node ids are strings built from file identity (uuid, else index) and never from coordinates, so the id
order does not change when the board is translated. Shortest-path ties are broken by node id.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import NDArray

from copperlint.copper.arcs import polyline_length
from copperlint.copper.kernels import (
    GridIndex,
    Pt,
    Ring,
    capsule_polygon_overlap,
    capsules_overlap,
    closest_points,
    foot_on_segment,
    idist,
    isqrt_round,
    pt_seg_d2n,
    rings_touch,
    seg_seg_d2n,
)
from copperlint.copper.values import (
    INF_WIDTH,
    Area,
    Branch,
    CopperPath,
    Edge,
    IslandRef,
    MissingLink,
    NetComponent,
    PadCopper,
    PadRef,
    PathPoint,
    Step,
    ViaStub,
    WidestPath,
)
from copperlint.core.units import Nm

if TYPE_CHECKING:
    from copperlint.copper.model import CopperModel

_INF = 1 << 62
_BIG_AREA = 24


class _Seg:
    """One straight piece of a track or flattened arc."""

    __slots__ = ("a", "b", "item", "kind", "layer", "nodes", "sid", "w")

    def __init__(self, sid: int, a: Pt, b: Pt, w: int, layer: int, item: str, kind: str, na: int, nb: int):
        self.sid = sid
        self.a = a
        self.b = b
        self.w = w
        self.layer = layer
        self.item = item
        self.kind = kind
        self.nodes: list[int] = [na] if na == nb else [na, nb]

    def bbox(self) -> tuple[int, int, int, int]:
        r = self.w // 2 + 1
        return (
            min(self.a[0], self.b[0]) - r,
            min(self.a[1], self.b[1]) - r,
            max(self.a[0], self.b[0]) + r,
            max(self.a[1], self.b[1]) + r,
        )


class _AreaB:
    __slots__ = ("id", "kind", "layer", "members", "ring")

    def __init__(self, id_: str, kind: str, layer: int, ring: Ring) -> None:
        self.id = id_
        self.kind = kind
        self.layer = layer
        self.ring = ring
        self.members: dict[int, str] = {}


class NetGraph:
    """The copper of one net. Built once by ``CopperModel.net``; queries are cached."""

    def __init__(self, model: CopperModel, net: str) -> None:
        self.model = model
        self.net = net
        self.nid: list[str] = []
        self.nlayer: list[int] = []
        self.nx: list[int] = []
        self.ny: list[int] = []
        self.edges: list[Edge] = []
        self.adj: list[list[tuple[int, int, int]]] = []
        self.areas: list[Area] = []
        self.node_areas: list[list[int]] = []
        self.pads: tuple[PadRef, ...] = tuple(model.net_pads(net))
        self.pad_nodes: dict[PadRef, tuple[int, ...]] = {}
        self.node_pad: dict[int, PadRef] = {}
        self.islands: list[IslandRef] = []
        self.track_length: Nm = 0
        self.length_by_layer: dict[int, Nm] = {}
        self.via_ids: list[str] = []
        self.unrouted_items: int = 0
        self._at: dict[tuple[int, int, int], int] = {}
        self._area_b: list[_AreaB] = []
        self._contacts: set[tuple[int, int]] = set()
        self._seg_count = 0
        self._area_xy: dict[int, tuple[NDArray[np.int64], NDArray[np.int64]]] = {}
        self._cache: dict[object, object] = {}
        self._comp: list[int] | None = None
        self._build()

    # ------------------------------------------------------------------ construction helpers

    def _new_node(self, id_: str, layer: int, p: Pt) -> int:
        i = len(self.nid)
        self.nid.append(id_)
        self.nlayer.append(layer)
        self.nx.append(p[0])
        self.ny.append(p[1])
        self.adj.append([])
        self._at[(layer, p[0], p[1])] = i
        return i

    def _node(self, id_: str, layer: int, p: Pt) -> int:
        i = self._at.get((layer, p[0], p[1]))
        return i if i is not None else self._new_node(id_, layer, p)

    def _edge(self, a: int, b: int, length: Nm, kind: str, layer: int, width: Nm, item: str) -> None:
        if a == b:
            return
        e = len(self.edges)
        self.edges.append(Edge(a, b, length, kind, layer, width, item))
        self.adj[a].append((b, length, e))
        self.adj[b].append((a, length, e))

    def _contact(self, a: int, b: int, pa: Pt, pb: Pt) -> None:
        if a == b:
            return
        key = (a, b) if a < b else (b, a)
        if key in self._contacts:
            return
        self._contacts.add(key)
        self._edge(a, b, idist(pa, pb), "contact", self.nlayer[a], 0, "")

    def _area(self, id_: str, kind: str, layer: int, ring: Ring) -> int:
        self._area_b.append(_AreaB(id_, kind, layer, ring))
        return len(self._area_b) - 1

    def _attach(self, area: int, node: int, mode: str = "") -> None:
        mem = self._area_b[area].members
        if node not in mem:
            mem[node] = mode

    def _seg_node(self, seg: _Seg, p: Pt) -> int:
        i = self._at.get((seg.layer, p[0], p[1]))
        if i is None:
            i = self._new_node(f"T:{seg.item}:{seg.sid}.{len(seg.nodes)}", seg.layer, p)
        if i not in seg.nodes:
            seg.nodes.append(i)
        return i

    # ------------------------------------------------------------------ build

    def _build(self) -> None:
        m = self.model
        net = self.net
        segs: list[_Seg] = []
        vias_by_layer: dict[int, list[tuple[int, Pt, int, str]]] = {}
        pads_by_layer: dict[int, list[tuple[PadCopper, int, int]]] = {}
        islands_by_layer: dict[int, list[tuple[IslandRef, int]]] = {}

        # pads
        for ref in self.pads:
            pc = m.pad(ref)
            nodes: list[int] = []
            prev = -1
            for layer in pc.layers:
                n = self._node(f"{pc.id}@{layer}", layer, pc.center)
                nodes.append(n)
                self.node_pad.setdefault(n, ref)
                ai = self._area(f"{pc.id}@{layer}", "pad", layer, pc.ring)
                self._attach(ai, n)
                pads_by_layer.setdefault(layer, []).append((pc, ai, n))
                if prev >= 0:
                    dz = abs(m.z[layer] - m.z[self.nlayer[prev]])
                    self._edge(prev, n, dz, "barrel", -1, 0, pc.id)
                prev = n
            self.pad_nodes[ref] = tuple(nodes)

        # vias
        for vi in m.net_vias(net):
            via = m.routing.vias[vi]
            vid = m.via_id(vi)
            self.via_ids.append(vid)
            span = m.via_span(via)
            if not span:
                self.unrouted_items += 1
                continue
            prev = -1
            for layer in span:
                n = self._node(f"V:{vid}@{layer}", layer, via.at)
                vias_by_layer.setdefault(layer, []).append((n, via.at, via.size, vid))
                if prev >= 0:
                    dz = abs(m.z[layer] - m.z[self.nlayer[prev]])
                    self._edge(prev, n, dz, "via", -1, 0, vid)
                prev = n

        # tracks and arcs
        for ti in m.net_tracks(net):
            t = m.routing.tracks[ti]
            layer = m.layer_of(t.layer)
            if layer is None:
                self.unrouted_items += 1
                continue
            tid = m.track_id(ti)
            na = self._node(f"T:{tid}:0", layer, t.start)
            nb = self._node(f"T:{tid}:1", layer, t.end)
            segs.append(_Seg(self._seg_count, t.start, t.end, t.width, layer, tid, "track", na, nb))
            self._seg_count += 1
            ln = idist(t.start, t.end)
            self.track_length += ln
            self.length_by_layer[layer] = self.length_by_layer.get(layer, 0) + ln
        for ai_ in m.net_arcs(net):
            arc = m.routing.arcs[ai_]
            layer = m.layer_of(arc.layer)
            if layer is None:
                self.unrouted_items += 1
                continue
            aid = m.arc_id(ai_)
            pts = m.arc_points(ai_)
            ns = [self._node(f"T:{aid}:{k}", layer, p) for k, p in enumerate(pts)]
            for k in range(len(pts) - 1):
                segs.append(
                    _Seg(self._seg_count, pts[k], pts[k + 1], arc.width, layer, aid, "arc", ns[k], ns[k + 1])
                )
                self._seg_count += 1
            ln = polyline_length(pts)
            self.track_length += ln
            self.length_by_layer[layer] = self.length_by_layer.get(layer, 0) + ln

        # islands
        for isl in m.net_islands(net):
            self.islands.append(isl)
            ai = self._area(isl.id, "island", isl.layer, isl.ring)
            islands_by_layer.setdefault(isl.layer, []).append((isl, ai))

        seg_by_layer: dict[int, list[_Seg]] = {}
        for s in segs:
            seg_by_layer.setdefault(s.layer, []).append(s)
        for layer in sorted(
            set(seg_by_layer) | set(vias_by_layer) | set(pads_by_layer) | set(islands_by_layer)
        ):
            self._contacts_on_layer(
                seg_by_layer.get(layer, []),
                vias_by_layer.get(layer, []),
                pads_by_layer.get(layer, []),
                islands_by_layer.get(layer, []),
            )

        for s in segs:
            if len(s.nodes) < 2:
                continue
            ax, ay = s.a
            dx, dy = s.b[0] - ax, s.b[1] - ay
            order = sorted(set(s.nodes), key=lambda n: ((self.nx[n] - ax) * dx + (self.ny[n] - ay) * dy, n))
            for u, v in zip(order, order[1:], strict=False):
                self._edge(
                    u,
                    v,
                    idist((self.nx[u], self.ny[u]), (self.nx[v], self.ny[v])),
                    s.kind,
                    s.layer,
                    s.w,
                    s.item,
                )

        self.node_areas = [[] for _ in self.nid]
        for ab in self._area_b:
            members = tuple(ab.members)
            idx = len(self.areas)
            self.areas.append(
                Area(
                    ab.id,
                    ab.kind,
                    ab.layer,
                    members,
                    tuple(ab.members[n] for n in members) if ab.kind == "island" else (),
                )
            )
            if len(members) > 1:
                for n in members:
                    self.node_areas[n].append(idx)
        self._area_b = []

    def _contacts_on_layer(
        self,
        segs: list[_Seg],
        vias: list[tuple[int, Pt, int, str]],
        pads: list[tuple[PadCopper, int, int]],
        islands: list[tuple[IslandRef, int]],
    ) -> None:
        seg_grid = GridIndex()
        for i, s in enumerate(segs):
            seg_grid.insert(i, *s.bbox())
        via_grid = GridIndex()
        for i, (_, c, size, _) in enumerate(vias):
            r = size // 2 + 1
            via_grid.insert(i, c[0] - r, c[1] - r, c[0] + r, c[1] + r)
        pad_grid = GridIndex()
        for i, (pc, _, _) in enumerate(pads):
            pad_grid.insert(i, *pc.ring.bbox)

        # track - track
        for i, s in enumerate(segs):
            for j in seg_grid.query(*s.bbox()):
                if j <= i:
                    continue
                t = segs[j]
                if t.item == s.item or not capsules_overlap(s.a, s.b, s.w, t.a, t.b, t.w):
                    continue
                self._seg_contact(s, t)

        # via - track, via - via
        for i, (nv, c, size, _) in enumerate(vias):
            r = size // 2 + 1
            for j in seg_grid.query(c[0] - r, c[1] - r, c[0] + r, c[1] + r):
                s = segs[j]
                n, d = seg_seg_d2n(c, c, s.a, s.b)
                if 4 * n <= (size + s.w) ** 2 * d:
                    f = foot_on_segment(c, s.a, s.b)
                    self._contact(nv, self._seg_node(s, f), c, f)
            for j in via_grid.query(c[0] - r, c[1] - r, c[0] + r, c[1] + r):
                if j <= i:
                    continue
                n2, c2, size2, _ = vias[j]
                dx, dy = c[0] - c2[0], c[1] - c2[1]
                if 4 * (dx * dx + dy * dy) <= (size + size2) ** 2:
                    self._contact(nv, n2, c, c2)

        # pad - track, pad - via, pad - pad
        for i, (pc, ai, npad) in enumerate(pads):
            ring = pc.ring
            x0, y0, x1, y1 = ring.bbox
            # an end point inside the pad attaches there; a piece that only crosses or grazes the pad
            # attaches at the foot of the pad centre, unless its own track or arc already attached
            attached: set[str] = set()
            crossing: list[_Seg] = []
            for j in seg_grid.query(x0, y0, x1, y1):
                s = segs[j]
                if not capsule_polygon_overlap(s.a, s.b, s.w, ring):
                    continue
                inside = [p for p in (s.a, s.b) if ring.contains(p) >= 0]
                if inside:
                    attached.add(s.item)
                    for p in inside:
                        self._attach(ai, self._seg_node(s, p))
                else:
                    crossing.append(s)
            for s in crossing:
                if s.item not in attached:
                    self._attach(ai, self._seg_node(s, foot_on_segment(pc.center, s.a, s.b)))
            for j in via_grid.query(x0, y0, x1, y1):
                nv, c, size, _ = vias[j]
                if ring.contains(c) >= 0 or capsule_polygon_overlap(c, c, size, ring):
                    self._attach(ai, nv)
            for j in pad_grid.query(x0, y0, x1, y1):
                if j <= i:
                    continue
                pc2, _, n2 = pads[j]
                if n2 != npad and rings_touch(pc2.ring, ring):
                    self._contact(npad, n2, pc.center, pc2.center)

        # islands
        for isl, ai in islands:
            ring = isl.ring
            x0, y0, x1, y1 = ring.bbox
            attached = set()
            crossing = []
            for j in seg_grid.query(x0, y0, x1, y1):
                s = segs[j]
                if not capsule_polygon_overlap(s.a, s.b, s.w, ring):
                    continue
                inside = [p for p in (s.a, s.b) if ring.contains(p) >= 0]
                if inside:
                    attached.add(s.item)
                    for p in inside:
                        self._attach(ai, self._seg_node(s, p), "track")
                else:
                    crossing.append(s)
            for s in crossing:
                if s.item not in attached:
                    self._attach(ai, self._seg_node(s, self._nearest_on_seg(s, ring)), "track")
            for j in via_grid.query(x0, y0, x1, y1):
                nv, c, size, _ = vias[j]
                if ring.contains(c) >= 0 or capsule_polygon_overlap(c, c, size, ring):
                    self._attach(ai, nv, "via")
            for j in pad_grid.query(x0, y0, x1, y1):
                pc, _, npad = pads[j]
                mode = pc.zone_connect if pc.zone_connect != "inherit" else isl.connect_pads
                if mode == "none" or (mode == "tht_only" and pc.smd):
                    continue
                if rings_touch(pc.ring, ring):
                    self._attach(ai, npad, "thermal" if mode == "thermal" else "solid")

    def _seg_contact(self, s: _Seg, t: _Seg) -> None:
        """Join two overlapping pieces. Every end point lying in the other piece's copper joins at its foot
        on that piece (so collinear overlaps and T junctions get a node at each end of the contact); two
        pieces that only cross, or touch by their round ends, join at their closest pair."""
        hit = False
        for a, b in ((s, t), (t, s)):
            for e in (a.a, a.b):
                n, d = pt_seg_d2n(e, b.a, b.b)
                if 4 * n <= b.w * b.w * d:
                    f = foot_on_segment(e, b.a, b.b)
                    self._contact(self._seg_node(a, e), self._seg_node(b, f), e, f)
                    hit = True
        if not hit:
            pa, pb = closest_points(s.a, s.b, t.a, t.b)
            self._contact(self._seg_node(s, pa), self._seg_node(t, pb), pa, pb)

    @staticmethod
    def _nearest_on_seg(s: _Seg, ring: Ring) -> Pt:
        """Point of the segment closest to the ring boundary (used when no end point lies in the ring)."""
        r = s.w // 2 + 1
        best: tuple[int, Pt] | None = None
        for ex0, ey0, ex1, ey1 in ring.edges_in_box(
            min(s.a[0], s.b[0]) - r, min(s.a[1], s.b[1]) - r, max(s.a[0], s.b[0]) + r, max(s.a[1], s.b[1]) + r
        ):
            pa, pb = closest_points(s.a, s.b, (ex0, ey0), (ex1, ey1))
            d = (pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2
            if best is None or d < best[0]:
                best = (d, pa)
        return best[1] if best else s.a

    # ------------------------------------------------------------------ basic queries

    @property
    def node_count(self) -> int:
        return len(self.nid)

    def point(self, node: int) -> Pt:
        return (self.nx[node], self.ny[node])

    def nodes_of(self, pad: PadRef | Iterable[PadRef]) -> list[int]:
        refs = [pad] if isinstance(pad, PadRef) else list(pad)
        out: list[int] = []
        for r in refs:
            out.extend(self.pad_nodes.get(r, ()))
        return sorted(set(out))

    def total_length(self) -> Nm:
        """Sum of the track and arc lengths of the net (chord lengths for arcs)."""
        return self.track_length

    def components(self) -> list[NetComponent]:
        """Connected pieces of copper, pad-bearing ones first (by smallest pad), then the floating rest
        (by smallest node id)."""
        key = "components"
        hit = self._cache.get(key)
        if hit is not None:
            return hit  # type: ignore[return-value]
        comp = self._labels()
        groups: dict[int, list[int]] = {}
        for n, c in enumerate(comp):
            groups.setdefault(c, []).append(n)
        pads_of: dict[int, list[PadRef]] = {}
        for ref in self.pads:
            ns = self.pad_nodes.get(ref)
            if ns:
                pads_of.setdefault(comp[ns[0]], []).append(ref)
        island_comps = {comp[a.members[0]] for a in self.areas if a.kind == "island" and a.members}
        rows: list[tuple[tuple[int, object], int]] = []
        for c, ns in groups.items():
            pads = sorted(pads_of.get(c, []))
            rows.append(((0, tuple(pads[0])) if pads else (1, min(self.nid[n] for n in ns)), c))
        rows.sort(key=lambda r: (r[0][0], r[0][1]))
        track_len: dict[int, int] = {}
        via_ids: dict[int, set[str]] = {}
        for e in self.edges:
            c = comp[e.a]
            if e.kind in ("track", "arc"):
                track_len[c] = track_len.get(c, 0) + e.length
            elif e.kind == "via":
                via_ids.setdefault(c, set()).add(e.item)
        out: list[NetComponent] = []
        for i, (_, c) in enumerate(rows):
            ns = groups[c]
            out.append(
                NetComponent(
                    index=i,
                    pads=tuple(sorted(pads_of.get(c, []))),
                    node_count=len(ns),
                    track_length=track_len.get(c, 0),
                    via_count=len(via_ids.get(c, ())),
                    layers=tuple(sorted({self.nlayer[n] for n in ns})),
                    has_island=c in island_comps,
                )
            )
        self._cache[key] = out
        return out

    def _labels(self) -> list[int]:
        if self._comp is not None:
            return self._comp
        parent = list(range(len(self.nid)))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb

        for e in self.edges:
            union(e.a, e.b)
        for a in self.areas:
            for n in a.members[1:]:
                union(a.members[0], n)
        self._comp = [find(i) for i in range(len(self.nid))]
        return self._comp

    def pad_components(self) -> list[tuple[PadRef, ...]]:
        """Groups of pads joined by copper, each sorted, ordered by their smallest pad. Pads of the net
        without copper layers are not listed."""
        return [c.pads for c in self.components() if c.pads]

    def is_fully_routed(self) -> bool:
        """All pads of the net are in one component (a net with fewer than two pads counts as routed)."""
        return len(self.pad_components()) <= 1

    def routing_state(self) -> str:
        """``no_pads``, ``single_pad``, ``fully_connected``, ``partly_connected`` or ``unrouted`` (no two
        pads share copper)."""
        n = len(self.pads)
        if n == 0:
            return "no_pads"
        if n == 1:
            return "single_pad"
        groups = self.pad_components()
        if len(groups) <= 1:
            return "fully_connected"
        return "partly_connected" if any(len(g) > 1 for g in groups) else "unrouted"

    def connected(self, a: PadRef, b: PadRef) -> bool:
        comp = self._labels()
        na, nb = self.pad_nodes.get(a), self.pad_nodes.get(b)
        return bool(na and nb and comp[na[0]] == comp[nb[0]])

    def missing_links(self) -> list[MissingLink]:
        """Closest pad pair joining each component to the rest (a minimum spanning tree over the components
        by straight distance, like a ratsnest): ``components - 1`` links."""
        groups = self.pad_components()
        if len(groups) < 2:
            return []
        centers = {r: self.model.pad(r).center for g in groups for r in g}

        def d2(a: PadRef, b: PadRef) -> int:
            pa, pb = centers[a], centers[b]
            return (pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2

        joined = [0]
        rest = list(range(1, len(groups)))
        out: list[MissingLink] = []
        while rest:
            best: tuple[int, PadRef, PadRef, int] | None = None
            for gi in rest:
                for ga in joined:
                    for a in groups[ga]:
                        for b in groups[gi]:
                            d = d2(a, b)
                            cand = (d, a, b, gi)
                            if best is None or cand < best:
                                best = cand
            assert best is not None
            out.append(MissingLink(best[1], best[2], isqrt_round(best[0])))
            joined.append(best[3])
            rest.remove(best[3])
        return out

    # ------------------------------------------------------------------ search

    def _width(self, e: int) -> int:
        ed = self.edges[e]
        return ed.width if ed.kind in ("track", "arc") else INF_WIDTH

    def _area_arrays(self, a: int) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
        hit = self._area_xy.get(a)
        if hit is None:
            mem = self.areas[a].members
            hit = (
                np.array([self.nx[n] for n in mem], dtype=np.int64),
                np.array([self.ny[n] for n in mem], dtype=np.int64),
            )
            self._area_xy[a] = hit
        return hit

    def _search(
        self,
        sources: Sequence[int],
        targets: set[int] | None,
        min_width: int = 0,
    ) -> tuple[list[int], list[tuple[int, int]], int]:
        """Dijkstra from the source nodes. Returns ``(dist, pred, reached)``; ``pred[v] = (u, step)`` where
        ``step >= 0`` is an edge index and ``step < 0`` is the area ``-step - 1`` traversed straight.
        Stops at the first target popped (``reached``, -1 if none)."""
        n = len(self.nid)
        dist = [_INF] * n
        pred: list[tuple[int, int]] = [(-1, 0)] * n
        done = bytearray(n)
        heap: list[tuple[int, str, int]] = []
        for s in sources:
            dist[s] = 0
            heap.append((0, self.nid[s], s))
        heapq.heapify(heap)
        nid = self.nid
        nx, ny = self.nx, self.ny
        edges = self.edges
        reached = -1
        while heap:
            d, _, u = heapq.heappop(heap)
            if done[u]:
                continue
            done[u] = 1
            if targets is not None and u in targets:
                reached = u
                break
            for v, w, e in self.adj[u]:
                if done[v]:
                    continue
                if min_width:
                    ed = edges[e]
                    if ed.kind in ("track", "arc") and ed.width < min_width:
                        continue
                nd = d + w
                if nd < dist[v]:
                    dist[v] = nd
                    pred[v] = (u, e)
                    heapq.heappush(heap, (nd, nid[v], v))
                elif nd == dist[v] and nid[u] < nid[pred[v][0]]:
                    pred[v] = (u, e)
            ux, uy = nx[u], ny[u]
            for a in self.node_areas[u]:
                mem = self.areas[a].members
                if len(mem) > _BIG_AREA:
                    xs, ys = self._area_arrays(a)
                    dx, dy = xs - ux, ys - uy
                    d2 = dx * dx + dy * dy
                    k = np.sqrt(d2.astype(np.float64)).astype(np.int64)
                    k = np.where(k * k > d2, k - 1, k)
                    k = np.where((k + 1) * (k + 1) <= d2, k + 1, k)
                    k = k + (d2 > k * k + k)
                    cand = (d + k).tolist()
                else:
                    cand = [d + isqrt_round((nx[v] - ux) ** 2 + (ny[v] - uy) ** 2) for v in mem]
                for v, nd in zip(mem, cand, strict=True):
                    if v == u or done[v]:
                        continue
                    if nd < dist[v]:
                        dist[v] = nd
                        pred[v] = (u, -a - 1)
                        heapq.heappush(heap, (nd, nid[v], v))
                    elif nd == dist[v] and nid[u] < nid[pred[v][0]]:
                        pred[v] = (u, -a - 1)
        return dist, pred, reached

    def _bottleneck(self, sources: Sequence[int], targets: set[int]) -> tuple[int, bool]:
        """Maximin track width from the sources to the nearest-by-width target: ``(width, reached)``."""
        n = len(self.nid)
        best = [-1] * n
        done = bytearray(n)
        heap: list[tuple[int, str, int]] = []
        for s in sources:
            best[s] = INF_WIDTH
            heap.append((-INF_WIDTH, self.nid[s], s))
        heapq.heapify(heap)
        while heap:
            nb, _, u = heapq.heappop(heap)
            b = -nb
            if done[u]:
                continue
            done[u] = 1
            if u in targets:
                return b, True
            for v, _w, e in self.adj[u]:
                if done[v]:
                    continue
                w = min(b, self._width(e))
                if w > best[v]:
                    best[v] = w
                    heapq.heappush(heap, (-w, self.nid[v], v))
            for a in self.node_areas[u]:
                for v in self.areas[a].members:
                    if not done[v] and b > best[v]:
                        best[v] = b
                        heapq.heappush(heap, (-b, self.nid[v], v))
        return 0, False

    def _make_path(
        self, pred: list[tuple[int, int]], dst_node: int, sources: set[int]
    ) -> tuple[list[int], list[Step]]:
        nodes = [dst_node]
        steps: list[Step] = []
        v = dst_node
        while v not in sources:
            u, st = pred[v]
            if st >= 0:
                ed = self.edges[st]
                steps.append(Step(u, v, ed.length, ed.kind, ed.layer, ed.width, ed.item))
            else:
                ar = self.areas[-st - 1]
                ln = idist(self.point(u), self.point(v))
                steps.append(Step(u, v, ln, "zone" if ar.kind == "island" else "pad", ar.layer, 0, ar.id))
            nodes.append(u)
            v = u
        nodes.reverse()
        steps.reverse()
        return nodes, steps

    def _finish(self, nodes: list[int], steps: list[Step], src: PadRef, dst: PadRef) -> CopperPath:
        m = self.model
        points = tuple(PathPoint(self.nx[n], self.ny[n], self.nlayer[n], m.z[self.nlayer[n]]) for n in nodes)
        layers: list[int] = []
        for n in nodes:
            if not layers or layers[-1] != self.nlayer[n]:
                layers.append(self.nlayer[n])
        vias = 0
        prev_via = ""
        zones = 0
        widths: list[int] = []
        for s in steps:
            if s.kind == "via":
                if s.item != prev_via:
                    vias += 1
                prev_via = s.item
                continue
            prev_via = ""
            if s.kind == "zone":
                zones += 1
            elif s.kind in ("track", "arc"):
                widths.append(s.width)
        return CopperPath(
            net=self.net,
            src=src,
            dst=dst,
            nodes=tuple(nodes),
            node_ids=tuple(self.nid[n] for n in nodes),
            steps=tuple(steps),
            points=points,
            length=sum(s.length for s in steps),
            layers=tuple(layers),
            via_count=vias,
            zone_traversals=zones,
            min_width=min(widths) if widths else None,
        )

    def _pad_set(self, p: PadRef | Iterable[PadRef]) -> list[PadRef]:
        return [p] if isinstance(p, PadRef) else sorted(p)

    def _owner(self, node: int, refs: list[PadRef]) -> PadRef:
        for r in refs:
            if node in self.pad_nodes.get(r, ()):
                return r
        return refs[0]

    def shortest_path(
        self, src: PadRef | Iterable[PadRef], dst: PadRef | Iterable[PadRef]
    ) -> CopperPath | None:
        """Shortest copper path between two pads (or pad sets: the closest pair), by summed weight, ties by
        node id. ``None`` when the pads share no copper. Cached."""
        srefs, drefs = self._pad_set(src), self._pad_set(dst)
        key = ("sp", tuple(srefs), tuple(drefs))
        if key in self._cache:
            return self._cache[key]  # type: ignore[return-value]
        sn = self.nodes_of(srefs)
        tn = set(self.nodes_of(drefs))
        out: CopperPath | None = None
        if sn and tn:
            _, pred, reached = self._search(sn, tn)
            if reached >= 0:
                nodes, steps = self._make_path(pred, reached, set(sn))
                out = self._finish(nodes, steps, self._owner(nodes[0], srefs), self._owner(reached, drefs))
        self._cache[key] = out
        return out

    def paths_from(self, src: PadRef | Iterable[PadRef], dsts: Sequence[PadRef]) -> list[CopperPath | None]:
        """The shortest copper path from ``src`` to each pad of ``dsts`` (``None`` where one shares no copper
        with it), from one full search: the shortest-path tree of ``src``. Each path equals what
        ``shortest_path`` returns up to ties between equally short routes. Cached."""
        srefs = self._pad_set(src)
        key = ("tree", tuple(srefs), tuple(dsts))
        hit = self._cache.get(key)
        if hit is not None:
            return hit  # type: ignore[return-value]
        sn = self.nodes_of(srefs)
        out: list[CopperPath | None] = []
        if sn:
            dist, pred, _ = self._search(sn, None)
            sset = set(sn)
            for d in dsts:
                cand = [v for v in self.nodes_of(d) if dist[v] < _INF]
                if not cand:
                    out.append(None)
                    continue
                v = min(cand, key=lambda x: (dist[x], self.nid[x]))
                nodes, steps = self._make_path(pred, v, sset)
                out.append(self._finish(nodes, steps, self._owner(nodes[0], srefs), d))
        else:
            out = [None] * len(dsts)
        self._cache[key] = out
        return out

    def distances_from(self, src: PadRef | Iterable[PadRef]) -> dict[int, int]:
        """Shortest distance from the pad (set) to every reachable node (full search, cached)."""
        srefs = self._pad_set(src)
        key = ("dist", tuple(srefs))
        hit = self._cache.get(key)
        if hit is None:
            sn = self.nodes_of(srefs)
            dist, _, _ = self._search(sn, None) if sn else ([], [], -1)
            hit = {i: d for i, d in enumerate(dist) if d < _INF}
            self._cache[key] = hit
        return hit  # type: ignore[return-value]

    def pad_distance(self, src: PadRef | Iterable[PadRef], dst: PadRef | Iterable[PadRef]) -> Nm | None:
        p = self.shortest_path(src, dst)
        return None if p is None else p.length

    def widest_path(
        self, src: PadRef | Iterable[PadRef], dst: PadRef | Iterable[PadRef]
    ) -> WidestPath | None:
        """Path maximising the narrowest track or arc on it (vias, pads and islands are unlimited); among
        those, the shortest. ``bottleneck`` is that narrowest width, ``None`` if the path has no track."""
        srefs, drefs = self._pad_set(src), self._pad_set(dst)
        key = ("wp", tuple(srefs), tuple(drefs))
        if key in self._cache:
            return self._cache[key]  # type: ignore[return-value]
        sn = self.nodes_of(srefs)
        tn = set(self.nodes_of(drefs))
        out: WidestPath | None = None
        if sn and tn:
            b, ok = self._bottleneck(sn, tn)
            if ok:
                floor = 0 if b >= INF_WIDTH else b
                _, pred, reached = self._search(sn, tn, min_width=floor)
                if reached >= 0:
                    nodes, steps = self._make_path(pred, reached, set(sn))
                    path = self._finish(
                        nodes, steps, self._owner(nodes[0], srefs), self._owner(reached, drefs)
                    )
                    out = WidestPath(path, None if b >= INF_WIDTH else b)
        self._cache[key] = out
        return out

    # ------------------------------------------------------------------ stubs and branches

    def via_stubs(self, path: CopperPath) -> list[ViaStub]:
        """Unused barrel of every via the path goes through: the longer of the part of the barrel below the
        deepest used layer and the part above the shallowest used layer."""
        m = self.model
        out: list[ViaStub] = []
        i = 0
        steps = path.steps
        while i < len(steps):
            s = steps[i]
            if s.kind != "via":
                i += 1
                continue
            j = i
            while j + 1 < len(steps) and steps[j + 1].kind == "via" and steps[j + 1].item == s.item:
                j += 1
            la, lb = self.nlayer[steps[i].a], self.nlayer[steps[j].b]
            via = m.via_by_id(s.item)
            if via is not None:
                ends = sorted(
                    i2 for i2 in (m.layer_of(via.layers[0]), m.layer_of(via.layers[1])) if i2 is not None
                )
                if len(ends) == 2:
                    za, zb = m.z[la], m.z[lb]
                    lo, hi = min(za, zb), max(za, zb)
                    stub = max(m.z[ends[1]] - hi, lo - m.z[ends[0]], 0)
                    out.append(ViaStub(s.item, (la, lb), stub))
            i = j + 1
        return out

    def branches(self, path: CopperPath) -> list[Branch]:
        """Copper hanging off the path. The trunk is the path's nodes plus every member of a pad or island
        area that holds a path node (so a pad passed through carries no stub of its own). Each connected
        remainder is one branch: a stub (one attachment) or a ``loop`` (several)."""
        trunk: set[int] = set(path.nodes)
        for n in list(path.nodes):
            for a in self.node_areas[n]:
                trunk.update(self.areas[a].members)
        seen: set[int] = set()
        out: list[Branch] = []
        for start in range(len(self.nid)):
            if start in trunk or start in seen:
                continue
            comp: list[int] = []
            stack = [start]
            seen.add(start)
            attach: set[int] = set()
            while stack:
                u = stack.pop()
                comp.append(u)
                for v, _w, _e in self.adj[u]:
                    if v in trunk:
                        attach.add(v)
                    elif v not in seen:
                        seen.add(v)
                        stack.append(v)
                for a in self.node_areas[u]:
                    for v in self.areas[a].members:
                        if v in trunk:
                            attach.add(v)
                        elif v not in seen:
                            seen.add(v)
                            stack.append(v)
            if not attach:
                continue  # floating copper, not a branch of this path
            out.append(self._branch(sorted(comp), sorted(attach), trunk))
        out.sort(key=lambda b: (self.nid[b.attach[0]], b.nodes[0]))
        return out

    def _branch(self, comp: list[int], attach: list[int], trunk: set[int]) -> Branch:
        cset = set(comp)
        # distances from the attachment inside the subtree (one source: the first attachment)
        first = attach[0]
        dist: dict[int, int] = {}
        heap: list[tuple[int, str, int]] = [(0, self.nid[first], first)]
        done: set[int] = set()
        while heap:
            d, _, u = heapq.heappop(heap)
            if u in done:
                continue
            done.add(u)
            dist[u] = d
            nbrs: list[tuple[int, int]] = [(v, w) for v, w, _ in self.adj[u]]
            ux, uy = self.nx[u], self.ny[u]
            for a in self.node_areas[u]:
                nbrs.extend(
                    (v, isqrt_round((self.nx[v] - ux) ** 2 + (self.ny[v] - uy) ** 2))
                    for v in self.areas[a].members
                    if v != u
                )
            for v, w in nbrs:
                if v in cset and v not in done:
                    heapq.heappush(heap, (d + w, self.nid[v], v))
        reach = [n for n in comp if n in dist]
        far = max(reach, key=lambda n: (dist[n], self.nid[n])) if reach else comp[0]
        tl = 0
        for e in self.edges:
            if e.kind in ("track", "arc") and (e.a in cset or e.b in cset):
                tl += e.length
        if len(attach) > 1:
            kind = "loop"
        elif far in self.node_pad:
            kind = "branch"
        else:
            kind = "dead_end"
        return Branch(
            attach=tuple(attach),
            kind=kind,
            length=dist.get(far, 0),
            end_node=far,
            end_pad=self.node_pad.get(far),
            nodes=tuple(comp),
            track_length=tl,
        )

    def __repr__(self) -> str:
        return (
            f"NetGraph({self.net!r}, nodes={len(self.nid)}, edges={len(self.edges)}, areas={len(self.areas)})"
        )
