"""Static obstacles rasterised onto the grid (``blk``, ``via_ok``) and the halo stencils.

A cell value is 0 (free), ``n + 1`` (blocked for every net except net index ``n``) or ``BLOCKED``.
The raster decides with the predicates of the exact check (``capsule_polygon_overlap``,
``capsules_overlap``) applied to a disc at the cell centre: floating point only sorts out cells that are
clearly inside or outside, and every cell within 2 nm of a limit is decided by the integer predicate.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.copper import Ring
from copperlint.copper.kernels import pt_seg_d2n
from copperlint.copper.values import PadRef
from copperlint.solver.route.grid import DIRS, NO_DIR, Grid, Pt
from copperlint.solver.wire import Obstacles

BLOCKED: Final = 0xFFFF_FFFF
_BAND: Final = 2.0

Cells = NDArray[np.uint32]
Mask = NDArray[np.bool_]
Window = tuple[int, int, int, int]
"""``(j0, j1, i0, i1)``, half-open."""


@dataclass(frozen=True, slots=True)
class RuleClass:
    """Trace width, clearance and via of one group of nets (nm)."""

    width: int
    clearance: int
    via: int
    drill: int


def _window(g: Grid, xlo: int, ylo: int, xhi: int, yhi: int) -> Window:
    i0, i1 = g.span(xlo, xhi, g.x0, g.nx)
    j0, j1 = g.span(ylo, yhi, g.y0, g.ny)
    return j0, j1, i0, i1


def _axes(g: Grid, w: Window) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    xs = (g.x0 + g.p * np.arange(w[2], w[3], dtype=np.int64)).astype(np.float64)
    ys = (g.y0 + g.p * np.arange(w[0], w[1], dtype=np.int64)).astype(np.float64)
    return xs[None, :], ys[:, None]


def segment_mask(g: Grid, w: Window, a: Pt, b: Pt, width: int) -> Mask:
    """Cells of ``w`` whose centre is within ``width / 2`` of the segment ``ab`` (touching counts)."""
    xs, ys = _axes(g, w)
    dx, dy = float(b[0] - a[0]), float(b[1] - a[1])
    dd = dx * dx + dy * dy
    wx, wy = xs - a[0], ys - a[1]
    t = np.clip((wx * dx + wy * dy) / dd, 0.0, 1.0) if dd else np.zeros((ys.size, xs.size))  # pyright: ignore[reportUnknownMemberType]
    dist = np.sqrt((wx - t * dx) ** 2 + (wy - t * dy) ** 2)
    half = width / 2.0
    mask: Mask = dist <= half - _BAND
    edge = (dist <= half + _BAND) & ~mask
    for j, i in np.argwhere(edge).tolist():  # pyright: ignore[reportUnknownMemberType]
        p = (g.x0 + (w[2] + i) * g.p, g.y0 + (w[0] + j) * g.p)
        n, d = pt_seg_d2n(p, a, b)
        mask[j, i] = 4 * n <= width * width * d
    return mask


def inside_mask(g: Grid, w: Window, ring: Ring) -> Mask:
    """Even-odd inside test; cells on or next to the boundary are left to the edge test."""
    xs, ys = _axes(g, w)
    out = np.zeros((ys.size, xs.size), dtype=np.bool_)
    for k in range(ring.n):
        ax, ay = ring.pts[k]
        bx, by = ring.pts[(k + 1) % ring.n]
        if ay == by:
            continue
        cross = (ay > ys) != (by > ys)
        xat = ax + (ys - ay) * ((bx - ax) / (by - ay))
        out ^= cross & (xs < xat)
    return out


def disc_vs_segment(g: Grid, a: Pt, b: Pt, width: int) -> tuple[Window, Mask]:
    r = width // 2 + 1
    w = _window(g, min(a[0], b[0]) - r, min(a[1], b[1]) - r, max(a[0], b[0]) + r, max(a[1], b[1]) + r)
    return w, segment_mask(g, w, a, b, width)


def disc_vs_ring(g: Grid, ring: Ring, width: int) -> tuple[Window, Mask]:
    """Cells where a disc of diameter ``width`` shares copper with the ring's region."""
    r = width // 2 + 1
    bx0, by0, bx1, by1 = ring.bbox
    w = _window(g, bx0 - r, by0 - r, bx1 + r, by1 + r)
    mask = inside_mask(g, w, ring)
    for k in range(ring.n):
        a, b = ring.pts[k], ring.pts[(k + 1) % ring.n]
        sub = _window(g, min(a[0], b[0]) - r, min(a[1], b[1]) - r, max(a[0], b[0]) + r, max(a[1], b[1]) + r)
        j0, j1 = max(sub[0], w[0]), min(sub[1], w[1])
        i0, i1 = max(sub[2], w[2]), min(sub[3], w[3])
        if j0 < j1 and i0 < i1:
            edge = segment_mask(g, (j0, j1, i0, i1), a, b, width)
            mask[j0 - w[0] : j1 - w[0], i0 - w[2] : i1 - w[2]] |= edge
    return w, mask


def merge(target: Cells, hit: tuple[Window, Mask], value: int) -> None:
    """Block the cells of ``hit`` in the 2-D ``target`` for ``value`` (two different owners block all)."""
    (j0, j1, i0, i1), mask = hit
    cur = target[j0:j1, i0:i1]
    new = np.where((cur == 0) | (cur == value), np.uint32(value), np.uint32(BLOCKED))  # pyright: ignore[reportUnknownMemberType]
    cur[...] = np.where(mask, new, cur)  # pyright: ignore[reportUnknownMemberType]


def stamp(target: Cells, hit: tuple[Window, Mask], value: int) -> None:
    """Reserve the free cells of ``hit`` in the 2-D ``target`` for net value ``value``; cells already
    blocked or reserved are left as they are."""
    (j0, j1, i0, i1), mask = hit
    cur = target[j0:j1, i0:i1]
    cur[...] = np.where(mask & (cur == 0), np.uint32(value), cur)  # pyright: ignore[reportUnknownMemberType]


@dataclass(slots=True)
class Raster:
    """``blk[k, l, j, i]`` and ``via_ok[k, j, i]`` for the classes and grid layers."""

    grid: Grid
    classes: tuple[RuleClass, ...]
    layers: tuple[int, ...]
    """Board copper layer index of each grid layer."""
    owners: Mapping[str, int]
    """Net name -> cell value (index + 1) of the nets being routed."""
    blk: Cells
    via_ok: Cells
    margin: int = 0

    def add(self, obs: Obstacles, items: Iterable[int]) -> None:
        """Rasterise obstacle items (indices into ``obs.items``)."""
        g, rules = self.grid, obs.rules
        margin = rules.margin
        slack = -(-g.p // 2)
        for idx in items:
            it = obs.items[idx]
            value = self.owners.get(it.net, BLOCKED) if it.net is not None else BLOCKED
            on = obs.item_layers[idx]
            here = [li for li, b in enumerate(self.layers) if b in on]
            other = rules.for_net(it.net).clearance if it.net is not None else rules.default.clearance
            for k, cls in enumerate(self.classes):
                if it.hole:
                    hc = max(cls.clearance, rules.hole_clearance, it.floor) + margin
                    hit = disc_vs_segment(g, it.a, it.b, cls.width + 2 * (hc + slack) + it.width)
                    for li in range(len(self.layers)):
                        merge(self.blk[k, li], hit, value)
                    near = disc_vs_segment(g, it.a, it.b, cls.via + 2 * hc + it.width)
                    merge(self.via_ok[k], near, value)
                    web = cls.drill + 2 * rules.hole_to_hole + it.width
                    merge(self.via_ok[k], disc_vs_segment(g, it.a, it.b, web), BLOCKED)
                    continue
                if it.kind == "mask":
                    self._add_mask(k, cls, it, here, bool(on))
                    continue
                if it.kind == "keepout":
                    assert it.ring is not None
                    if here:
                        hit = disc_vs_ring(g, it.ring, cls.width + 2 * (margin + slack))
                        for li in here:
                            merge(self.blk[k, li], hit, BLOCKED)
                    continue
                c = max(cls.clearance, other, it.floor) + margin
                if it.ring is not None:
                    if here:
                        hit = disc_vs_ring(g, it.ring, cls.width + 2 * (c + slack))
                        for li in here:
                            merge(self.blk[k, li], hit, value)
                    if on:  # a through via meets every copper layer
                        merge(self.via_ok[k], disc_vs_ring(g, it.ring, cls.via + 2 * c), value)
                else:
                    if here:
                        hit = disc_vs_segment(g, it.a, it.b, cls.width + 2 * (c + slack) + it.width)
                        for li in here:
                            merge(self.blk[k, li], hit, value)
                    if on:
                        near = disc_vs_segment(g, it.a, it.b, cls.via + 2 * c + it.width)
                        merge(self.via_ok[k], near, value)

    def _add_mask(self, k: int, cls: RuleClass, it: Any, here: Sequence[int], on: bool) -> None:
        """A mask opening: closed to vias and to the tracks of every net without a pad inside it."""
        g = self.grid
        margin, slack = self.margin, -(-g.p // 2)

        def shape(width: int) -> tuple[Window, Mask]:
            if it.ring is not None:
                return disc_vs_ring(g, it.ring, width)
            return disc_vs_segment(g, it.a, it.b, width + it.width)

        if on:
            merge(self.via_ok[k], shape(cls.via + 2 * margin), BLOCKED)
        if not here:
            return
        owners = [self.owners[n] for n in it.exempt if n in self.owners]
        window, mask = shape(cls.width + 2 * (margin + slack))
        if len(it.exempt) == 1:
            value = owners[0] if owners else BLOCKED
        elif it.exempt:
            return  # several nets must get in: the exact check keeps the others out
        else:
            value = BLOCKED
        for li in here:
            merge(self.blk[k, li], (window, mask), value)


def rasterise(
    obs: Obstacles,
    grid: Grid,
    classes: Sequence[RuleClass],
    layers: Sequence[int],
    owners: Mapping[str, int],
    allow_in_pads: Collection[PadRef],
) -> Raster:
    """Every static obstacle: copper, holes, pours, rule areas, the outline and SMD pads (for vias)."""
    nk, nl = len(classes), len(layers)
    blk = np.zeros((nk, nl, grid.ny, grid.nx), dtype=np.uint32)
    via_ok = np.zeros((nk, grid.ny, grid.nx), dtype=np.uint32)
    ras = Raster(grid, tuple(classes), tuple(layers), owners, blk, via_ok, obs.rules.margin)
    ras.add(obs, range(len(obs.items)))
    rules = obs.rules
    margin, slack = rules.margin, -(-grid.p // 2)
    everywhere: Window = (0, grid.ny, 0, grid.nx)
    outside = ~inside_mask(grid, everywhere, obs.outline_rings[0])
    for hole in obs.outline_rings[1:]:
        outside |= inside_mask(grid, everywhere, hole)
    edge = rules.edge_clearance + margin
    for k, cls in enumerate(classes):
        for li in range(nl):
            merge(blk[k, li], (everywhere, outside), BLOCKED)
        merge(via_ok[k], (everywhere, outside), BLOCKED)
        edges = [(r.pts[e], r.pts[(e + 1) % r.n]) for r in obs.outline_rings for e in range(r.n)]
        for a, b in edges + obs.margin_edges:
            hit = disc_vs_segment(grid, a, b, cls.width + 2 * (edge + slack))
            for li in range(nl):
                merge(blk[k, li], hit, BLOCKED)
            merge(via_ok[k], disc_vs_segment(grid, a, b, cls.via + 2 * edge), BLOCKED)
        for ring, covered, _label in obs.via_keepouts:
            if covered:
                merge(via_ok[k], disc_vs_ring(grid, ring, cls.via + 2 * margin), BLOCKED)
        for it in obs.items:  # pad outlines and custom pad primitives
            ref = it.owner
            if it.kind != "pad" or it.ring is None or ref is None or ref in allow_in_pads:
                continue
            if obs.model.pad(ref).smd:
                merge(via_ok[k], disc_vs_ring(grid, it.ring, cls.drill), BLOCKED)
    return ras


# --------------------------------------------------------------------------- stencils

TT, TV, VT, VV = 0, 1, 2, 3
"""Families: track move on tracks, track move on via sites, via on tracks, via on via sites."""


def stencil(grid: Grid, end: Pt, width: int) -> list[Pt]:
    """Cell offsets whose centre is within ``width / 2`` of the segment from cell (0, 0) to cell ``end``."""
    p = grid.p
    reach = width // 2 // p + 1
    b = (end[0] * p, end[1] * p)
    out: list[Pt] = []
    for dy in range(min(end[1], 0) - reach, max(end[1], 0) + reach + 1):
        for dx in range(min(end[0], 0) - reach, max(end[0], 0) + reach + 1):
            n, d = pt_seg_d2n((dx * p, dy * p), (0, 0), b)
            if 4 * n <= width * width * d:
                out.append((dx, dy))
    return out


def stencils(
    grid: Grid, classes: Sequence[RuleClass], margin: int, hole_to_hole: int
) -> tuple[NDArray[np.int32], NDArray[np.int64]]:
    """``(stencil_off[m, 2], stencil_idx[4, nk, nk, 9, 2])`` of the kernel."""
    nk = len(classes)
    off: list[Pt] = []
    idx = np.zeros((4, nk, nk, 9, 2), dtype=np.int64)

    def put(family: int, a: int, b: int, d: int, cells: list[Pt]) -> None:
        idx[family, a, b, d] = (len(off), len(cells))
        off.extend(cells)

    for a, ca in enumerate(classes):
        for b, cb in enumerate(classes):
            c = max(ca.clearance, cb.clearance) + margin
            for d, step in enumerate(DIRS):
                put(TT, a, b, d, stencil(grid, step, ca.width + 2 * c + cb.width))
                put(TV, a, b, d, stencil(grid, step, cb.via + 2 * c + ca.width))
            put(VT, a, b, NO_DIR, stencil(grid, (0, 0), ca.via + 2 * c + cb.width))
            web = ca.drill + 2 * hole_to_hole + cb.drill
            put(VV, a, b, NO_DIR, stencil(grid, (0, 0), max(ca.via + 2 * c + cb.via, web)))
    return np.array(off, dtype=np.int32).reshape(-1, 2), idx
