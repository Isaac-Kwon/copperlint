"""A* on the grid for one connection (the Python reference of the kernel), and the kernel dispatch.

State ``(layer, cell, direction)``; costs are integers. The queue key is ``(f, h, state, direction)``. A
target state also queues a virtual sink (``state + number of states``, cost plus the target's ``g0``); the
search ends when the first sink pops, or, for a pour drop, when a state reached through a via on a pour
layer pops. A state relaxes only on a strictly smaller cost.

With zones (``ZoneQ``) a move into a cell walled for the net is not taken (its own access states excepted),
and a move into a cell priced for it costs the gap multiplier more per zone. A connection that cannot reach
its target with the walls closed (``Reach``), finds no path with them, or ends on the per-search cap is
searched once more on the whole board with its walls as prices (the relaxed retry).

With a ``REFS`` section (``RefQ``) a net it judges pays more for a track move into a gap of its layer's
reference plane (the gap multiplier, plus a start price where a run over gap cells begins), for a via landing
on a layer without a reference, and for a via between two layers whose change needs a return via far from one.
These are prices only: nothing is walled.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

import numpy as np

from copperlint import _native
from copperlint.solver.route.grid import DIRS, NO_DIR
from copperlint.solver.route.key import f12

ORTH: Final = 1000
DIAG: Final = 1414
BEND45: Final = 200
BEND90: Final = 1000
VIA_COST: Final = 8000
PRES0: Final = 500
PRES_GROWTH: Final = 1500
HIST: Final = 200
ITERATIONS: Final = 30
EXP_SEARCH: Final = 2_000_000
HIST_CAP: Final = 1_000_000
PRES_CAP: Final = 1_000_000
POUR_LAYER_MULT: Final = 3000
DROP_LIMIT_NM: Final = 2_000_000
"""Heuristic: a pour drop is at most this much track."""

WINDOW_NM: Final = 2_000_000
"""Heuristic: a connection first searches its bounding box grown by this much; it doubles on failure."""
RIPUP_ROUNDS: Final = 3
"""Heuristic: rip-up rounds after the legal pass."""
WINDOW_MAX: Final = 1 << 24
ROUNDS_MAX: Final = 100

ROUTED, NO_PATH, BUDGET = 0, 1, 2
NATIVE_CALLS: Final = [0]
"""Kernel calls the native module answered: a record for the result envelope, not part of the routing."""


def pack_window(window_cells: int, rounds: int) -> int:
    """``params[15]``: search window margin in cells (low 32 bits, 0 = whole board) and rip-up rounds."""
    return window_cells | rounds << 32


@dataclass(slots=True)
class Space:
    """Everything one search reads. ``blk``, ``via_ok`` and ``occ`` are flat views:
    ``blk[(k*nl + l)*n + c]``, ``via_ok[k*n + c]``, ``occ[(k*(nl+1) + l)*n + c]`` (layer ``nl`` = vias);
    ``hist[l*n + c]`` likewise."""

    nx: int
    ny: int
    nl: int
    blk: Any
    via_ok: Any
    occ: Any
    hist: list[int]
    layer_mult: Sequence[int]
    pres: int
    orth: int
    diag: int
    bend45: int
    bend90: int
    via: int
    exp_search: int
    drop_limit: int
    """Longest pour drop in ``orth`` / ``diag`` units."""
    window: int = 0
    """Margin in cells of the first search window; 0 searches the whole board."""


@dataclass(frozen=True, slots=True)
class ZoneCells:
    """The cells of the kernel's ``ZONES`` section: per cell the zone bits of the interiors, gate bands and
    windows, per layer the zones on it, the gap multiplier and the grid pitch (nm); and the window maps of
    ``window_maps`` (empty until it ran)."""

    zin: list[int]
    zgate: list[int]
    zwin: list[int]
    lmask: list[int]
    mult: int
    pitch: int
    portal: tuple[tuple[int, ...], ...] = ()
    """Per zone its portal cells, ascending (empty: no window map)."""
    dist: tuple[tuple[tuple[Sequence[int], ...], ...], ...] = ()
    """Per zone and class ``(inside, outside)``: per cell the distance from the nearest portal cell over the
    interior cells outside the gate band, and over the cells outside the interior (empty: no window map)."""
    closed: tuple[int, ...] = ()
    """Per class and layer (``k * nl + l``) the one value every cell of the layer holds when it is not 0, else
    -1 (the layer is open)."""
    box: tuple[Bounds | None, ...] = ()
    """Per zone the cells ``(x0, x1, y0, y1)`` of its interior and gate band, ends included (None: neither);
    empty when not given (``zone_boxes`` then reads them off the cells)."""


Bounds = tuple[int, int, int, int]
"""Cells ``(x0, x1, y0, y1)`` of the grid, ends included."""


def bit_boxes(masks: Sequence[int], nx: int, count: int) -> tuple[Bounds | None, ...]:
    """Per bit ``b < count`` the box of the cells whose mask (``masks``, in cell order) holds it (the kernel's
    ``bit_boxes``); None for a bit no cell holds."""
    out: list[Bounds | None] = [None] * count
    for c, m in enumerate(masks):
        if not m:
            continue
        y, x = divmod(c, nx)
        for b in range(count):
            if m >> b & 1:
                out[b] = _join(out[b], (x, x, y, y))
    return tuple(out)


def zone_boxes(cells: ZoneCells, nx: int) -> tuple[Bounds | None, ...]:
    """``cells.box``, or the boxes of the interiors and gate bands when it was not given."""
    if cells.box:
        return cells.box
    masks = [a | b for a, b in zip(cells.zin, cells.zgate, strict=True)]
    return bit_boxes(masks, nx, max(masks, default=0).bit_length())


def _join(a: Bounds | None, b: Bounds) -> Bounds:
    """The smallest box that holds ``a`` (when there is one) and ``b``."""
    if a is None:
        return b
    return (min(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), max(a[3], b[3]))


def _grow(b: Bounds, margin: int, nx: int, ny: int) -> Bounds:
    """``b`` grown by ``margin`` cells on each side, clipped to the ``nx`` x ``ny`` grid."""
    x0, x1, y0, y1 = b
    return (max(x0 - margin, 0), min(x1 + margin, nx - 1), max(y0 - margin, 0), min(y1 + margin, ny - 1))


UNREACHED: Final = (1 << 63) - 1
"""A cell of a window map that no path from a portal reaches (the kernel's ``i64::MAX``)."""


def window_maps(
    cells: ZoneCells,
    nz: int,
    walled: Sequence[tuple[int, int]],
    blk: Any,
    nk: int,
    nx: int,
    ny: int,
    orth: int,
    diag: int,
    layer_mult: Sequence[int],
) -> ZoneCells:
    """The window maps of the kernel's ``window_maps``. ``walled``: per net ``(class, wall_gate mask)``. Per
    zone some net is walled on at its gate: its portal cells (interior cells with an 8-neighbour in the grid
    outside the interior, not in the gate band); per such zone and class of a net walled on it, the distance
    from the portals over the interior cells outside the gate band and over the cells outside the interior
    (``portal_distance``), through the cells some layer of the class does not close to every net (``BLOCKED``
    of ``obstacles``, ``0xFFFF_FFFF``); per class and layer whether the layer is closed (``blk`` of shape
    ``(nk, nl, ny, nx)``). Only when ``orth <= diag <= 2 * orth``, the zone has a portal, and no layer of the
    zone has a multiplier below 1000 (``layer_mult``): the terms need every move to cost at least its step."""
    if not 0 <= orth <= diag <= 2 * orth:
        return cells
    n = nx * ny
    grid = np.asarray(blk).reshape(nk, -1, n)
    portal: list[tuple[int, ...]] = [()] * nz
    dist: list[tuple[tuple[Sequence[int], ...], ...]] = [()] * nz
    zin, zgate = cells.zin, cells.zgate
    free: dict[int, list[bool]] = {}
    mask = 0
    for _k, m in walled:
        mask |= m
    for zi in range(nz):
        bit = 1 << zi
        if not mask >> zi & 1:
            continue
        if any(cells.lmask[li] & bit and m < 1000 for li, m in enumerate(layer_mult)):
            continue
        found: list[int] = []
        for c in range(n):
            if not zin[c] & bit or zgate[c] & bit:
                continue
            y, x = divmod(c, nx)
            if any(
                0 <= x + dx < nx and 0 <= y + dy < ny and not zin[(y + dy) * nx + x + dx] & bit
                for dx, dy in DIRS
            ):
                found.append(c)
        if not found:
            continue
        maps: list[tuple[Sequence[int], ...]] = [()] * nk
        for k, m in walled:
            if not m & bit or maps[k]:
                continue
            if k not in free:
                free[k] = (grid[k] != 0xFFFF_FFFF).any(axis=0).tolist()
            ok = free[k]
            inner = [ok[c] and bool(zin[c] & bit) and not zgate[c] & bit for c in range(n)]
            outer = [ok[c] and not zin[c] & bit for c in range(n)]
            maps[k] = (
                portal_distance(nx, ny, found, orth, diag, inner),
                portal_distance(nx, ny, found, orth, diag, outer),
            )
        portal[zi] = tuple(found)
        dist[zi] = tuple(maps)
    if not any(portal):
        return cells
    flat = grid.reshape(-1, n)
    closed = tuple(int(row[0]) if int(row[0]) != 0 and bool((row == row[0]).all()) else -1 for row in flat)
    return replace(cells, portal=tuple(portal), dist=tuple(dist), closed=closed)


def portal_distance(
    nx: int, ny: int, sources: Sequence[int], orth: int, diag: int, region: Sequence[bool]
) -> list[int]:
    """Per cell the distance in ``orth`` / ``diag`` steps (8-neighbour moves between cells of ``region``, no
    other obstacle) from the nearest cell of ``sources`` (Dijkstra, the kernel's ``portal_distance``):
    ``UNREACHED`` for a cell no such path reaches and for every cell outside the region (sources are 0)."""
    d = [UNREACHED] * (nx * ny)
    heap: list[tuple[int, int]] = []
    for c in sources:
        d[c] = 0
        heap.append((0, c))
    heapq.heapify(heap)
    while heap:
        g, c = heapq.heappop(heap)
        if g > d[c]:
            continue
        y, x = divmod(c, nx)
        for dx, dy in DIRS:
            ax, ay = x + dx, y + dy
            if not (0 <= ax < nx and 0 <= ay < ny):
                continue
            c2 = ay * nx + ax
            if not region[c2]:
                continue
            g2 = g + (diag if dx and dy else orth)
            if g2 < d[c2]:
                d[c2] = g2
                heapq.heappush(heap, (g2, c2))
    return d


@dataclass(frozen=True, slots=True)
class ZoneQ:
    """One net's zones for a search: its masks (bit ``z`` = zone ``z``) and its own access states, which are
    never walled for it."""

    cells: ZoneCells
    wall_in: int
    wall_gate: int
    price_in: int
    price_gate: int
    exempt: frozenset[int]

    def walled(self, layer: int, c: int, s: int) -> bool:
        z = self.cells
        hit = ((z.zin[c] & self.wall_in) | (z.zgate[c] & self.wall_gate)) & z.lmask[layer]
        return bool(hit) and s not in self.exempt

    def price(self, layer: int, c: int, step: int) -> int:
        """The gap multiplier summed over the zones that price the cell for the net."""
        hit = self.hit(layer, c)
        return hit.bit_count() * f12(step, self.cells.mult) if hit else 0

    def hit(self, layer: int, c: int) -> int:
        """The zones that price the cell ``c`` on ``layer`` for the net (bit mask)."""
        z = self.cells
        return ((z.zin[c] & self.price_in) | (z.zgate[c] & self.price_gate)) & z.lmask[layer]

    def has_walls(self) -> bool:
        return bool(self.wall_in | self.wall_gate)

    def relaxed(self) -> ZoneQ:
        """The walls turned into prices."""
        return replace(
            self,
            price_in=self.price_in | self.wall_in,
            price_gate=self.price_gate | self.wall_gate,
            wall_in=0,
            wall_gate=0,
        )


@dataclass(frozen=True, slots=True)
class RefCells:
    """The kernel's ``REFS`` section: per state (``layer * n + cell``) whether it lies over a gap of the
    layer's reference plane, the gap prices and weight, per layer the price of a via landing on it, per layer
    the layers a via to which is judged (bit mask), and per cell the weighted cost (Q16) of a judged via.
    ``island``: per state the id of the reference island under it (0: none); ``escape``: RET-PATH's allowance
    in nm."""

    n: int
    pitch: int
    gap_w: int
    min_void: int
    gap_mult: int
    gap_entry: int
    escape: int
    gap: bytes
    island: tuple[int, ...]
    entry: tuple[int, ...]
    vpair: tuple[int, ...]
    via_unit: int
    field: tuple[int, ...]
    gap_box: Bounds | None = None
    """The cells ``(x0, x1, y0, y1)`` of the gap states of every layer (None: no gap)."""


REF_GAP: Final = 1
REF_LAYER: Final = 2
REF_VIA: Final = 4
"""Per-net bits of the ``REFS`` section: judged over gaps of its reference plane, on layers without one, at
layer changes that need a return via."""


@dataclass(frozen=True, slots=True)
class RefQ:
    """One net's view of the ``REFS`` section (``m``: its bits)."""

    cells: RefCells
    m: int

    def track(self, layer: int, c: int, c2: int, step: int) -> int:
        """The price of a track move on ``layer`` from ``c`` to ``c2``: the gap multiplier over a gap cell,
        plus the run's start price when ``c`` is not over one."""
        r = self.cells
        if not self.m & REF_GAP or not r.gap[layer * r.n + c2]:
            return 0
        return f12(step, r.gap_mult) + (0 if r.gap[layer * r.n + c] else r.gap_entry)

    def via(self, layer: int, l2: int, c: int) -> int:
        """The price of a via at cell ``c`` from ``layer`` to ``l2``."""
        r = self.cells
        price = 0
        if self.m & REF_LAYER:
            price += r.entry[l2]
        if self.m & REF_GAP and r.gap[l2 * r.n + c]:
            price += r.gap_entry
        if self.m & REF_VIA and r.vpair[layer] >> l2 & 1:
            price += r.field[c] * r.via_unit // 65536
        return price


@dataclass(frozen=True, slots=True)
class Found:
    status: int
    path: tuple[int, ...]
    """States (``l*nx*ny + cell``) from a source to the target; empty unless routed."""
    nearest: int
    """State closest to the target when not routed, else -1."""
    used: int
    near_path: tuple[int, ...] = ()
    """States from a source to ``nearest`` when not routed, else empty."""
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    """The cells ``(x0, x1, y0, y1)`` the search that gave this result was kept in."""
    capped: bool = False
    """The result is the relaxed retry's, run because a walled search of the connection ended on its cap
    (this one, or an earlier one of the call, after which the walled search is skipped), not because the
    walls leave no path."""
    cost: int = 0
    """The search cost of ``path`` (its ``g`` at the target, the target's own cost included); 0 unless
    routed."""


def search(
    sp: Space,
    k: int,
    owner: int,
    sources: Mapping[int, int],
    targets: Mapping[int, int],
    pour_mask: int,
    via_block: set[int],
    legal: bool,
    budget: int,
    zone: ZoneQ | None = None,
    reach: bool = True,
    refs: RefQ | None = None,
) -> Found:
    """One connection of class ``k``. ``sources`` and ``targets``: state -> ``g0``. ``pour_mask`` != 0: a
    drop to a pour layer (``targets`` is ignored). ``via_block``: cells this net may not put a via on.
    ``budget``: expansions left, or a negative number for no limit beyond ``exp_search``. A trace
    connection first searches the box of its sources and targets grown by ``sp.window`` cells; when that finds
    no path the margin doubles, up to the board; when the path it finds paid a zone or gap price, one more
    search in a box that holds the priced regions (``_wider``) keeps the cheaper path. Expansions add up over
    the tries. ``zone``: the net's zones.
    A net with walls takes one more search on the whole board with its walls as prices, with the units left,
    when ``reach`` is false (``Reach`` found no target with the walls closed, or an earlier walled search of
    the connection in the call ended on its cap: the walled search is skipped),
    when the walled search finds no path, or when it ends on its cap while the stage has units left. The
    walled search (all its windows) may take half of ``exp_search`` and the relaxed retry what is left of it,
    so one connection never takes more than ``exp_search``. ``refs``: what the net pays over gaps of its
    reference plane and at its layer changes."""
    if zone is None or not zone.has_walls():
        return _windows(sp, k, owner, sources, targets, pour_mask, via_block, legal, budget, zone, refs)
    cap = sp.exp_search
    used = 0
    capped = False
    if reach:
        found = _windows(
            sp, k, owner, sources, targets, pour_mask, via_block, legal, budget, zone, refs, max(cap, 0) // 2
        )
        capped = found.status == BUDGET and (budget < 0 or found.used < budget)  # the cap, not the stage
        if found.status != NO_PATH and not capped:
            return found
        used = found.used
    left = budget if budget < 0 else max(budget - used, 0)
    full = (0, sp.nx - 1, 0, sp.ny - 1)
    relaxed = zone.relaxed()
    again = _search(
        sp, k, owner, sources, targets, pour_mask, via_block, legal, left, full, relaxed, refs, cap - used
    )
    return replace(again, used=again.used + used, capped=capped)


class Reach:
    """Which targets a net with walls can reach with them closed: a flood from the connection's sources over
    the search's own move tests, without directions, costs, the window and the via block, so it reaches at
    least what the walled search can; a target it misses has no wall-free path. One flood serves the
    connections of one net in turn (each one's sources hold the ones before)."""

    def __init__(self, sp: Space, k: int, owner: int, legal: bool, zone: ZoneQ) -> None:
        self.sp, self.k, self.owner, self.legal, self.zone = sp, k, owner, legal, zone
        self.seen: set[int] = set()
        self.queue: deque[int] = deque()

    def reaches(self, sources: Mapping[int, int], targets: Mapping[int, int]) -> bool:
        """Adds ``sources`` to the flood, then floods until a state of ``targets`` is reached (True) or
        nothing is left (False)."""
        seen, queue = self.seen, self.queue
        for s in sorted(sources):
            if s not in seen:
                seen.add(s)
                queue.append(s)
        if any(t in seen for t in targets):
            return True
        while queue:
            hit = False
            for s2 in self._moves(queue.popleft()):
                if s2 not in seen:
                    seen.add(s2)
                    queue.append(s2)
                    hit = hit or s2 in targets
            if hit:
                return True
        return False

    def _moves(self, s: int) -> list[int]:
        sp, owner, zone = self.sp, self.owner, self.zone
        nx, ny, nl = sp.nx, sp.ny, sp.nl
        n = nx * ny
        blk, occ = sp.blk, sp.occ
        blk_k, occ_k = self.k * nl * n, self.k * (nl + 1) * n
        layer, c = divmod(s, n)
        y, x = divmod(c, nx)
        out: list[int] = []

        def free(v: int) -> bool:
            return v == 0 or v == owner

        if free(blk[blk_k + s]):
            base = blk_k + layer * n
            for dx, dy in DIRS:
                ax, ay = x + dx, y + dy
                if not (0 <= ax < nx and 0 <= ay < ny) or not free(blk[base + ay * nx + ax]):
                    continue
                if dx and dy and not (free(blk[base + y * nx + ax]) and free(blk[base + ay * nx + x])):
                    continue
                c2 = ay * nx + ax
                s2 = layer * n + c2
                if zone.walled(layer, c2, s2) or (self.legal and occ[occ_k + s2]):
                    continue
                out.append(s2)
        if nl > 1 and free(sp.via_ok[self.k * n + c]) and not (self.legal and occ[occ_k + nl * n + c]):
            out += [l2 * n + c for l2 in range(nl) if l2 != layer and not zone.walled(l2, c, l2 * n + c)]
        return out


def _windows(
    sp: Space,
    k: int,
    owner: int,
    sources: Mapping[int, int],
    targets: Mapping[int, int],
    pour_mask: int,
    via_block: set[int],
    legal: bool,
    budget: int,
    zone: ZoneQ | None,
    refs: RefQ | None = None,
    shared: int | None = None,
) -> Found:
    """``search`` without the relaxed retry. ``shared``: a cap the windows take together (default: each
    window ``exp_search`` of its own)."""
    nx, ny = sp.nx, sp.ny
    n = nx * ny
    full = (0, nx - 1, 0, ny - 1)
    if sp.window <= 0 or pour_mask != 0 or not targets or not sources:
        return _search(
            sp, k, owner, sources, targets, pour_mask, via_block, legal, budget, full, zone, refs, shared
        )
    cells = [s % n for s in (*sources, *targets)]
    if zone is not None:
        # a connection that has to cross at a portal (no source on the targets' side of the zone) searches
        # windows that hold the zone's portals; one that need not cross keeps its own box
        zin = zone.cells.zin
        first = next(iter(targets)) % n
        for zi in _forced_zones(zone, k, owner, sources, targets, n, sp.nl):
            side = zin[first] >> zi & 1
            if all(zin[s % n] >> zi & 1 != side for s in sources):
                cells += zone.cells.portal[zi]
    bx0, bx1 = min(c % nx for c in cells), max(c % nx for c in cells)
    by0, by1 = min(c // nx for c in cells), max(c // nx for c in cells)
    margin = sp.window
    used = 0
    while True:
        bounds = _grow((bx0, bx1, by0, by1), margin, nx, ny)
        left = budget if budget < 0 else max(budget - used, 0)
        cap = None if shared is None else shared - used
        found = _search(
            sp, k, owner, sources, targets, pour_mask, via_block, legal, left, bounds, zone, refs, cap
        )
        used += found.used
        if found.status != NO_PATH or bounds == full:
            # a path that paid a zone or gap price had no way round inside the window: search once more in a
            # box that holds the priced regions and keep the cheaper path
            wide = _wider(sp, zone, refs, found.path, bounds, margin) if found.status == ROUTED else None
            if wide is not None:
                left = budget if budget < 0 else max(budget - used, 0)
                cap = None if shared is None else shared - used
                again = _search(
                    sp, k, owner, sources, targets, pour_mask, via_block, legal, left, wide, zone, refs, cap
                )
                used += again.used
                if again.status == ROUTED and again.cost < found.cost:
                    found = again
                # the result depends on the cells of both boxes (selective rip-up reads them)
                found = replace(found, bounds=wide)
            return replace(found, used=used)
        margin = min(margin * 2, 1 << 30)


def _wider(
    sp: Space,
    zone: ZoneQ | None,
    refs: RefQ | None,
    path: Sequence[int],
    bounds: Bounds,
    margin: int,
) -> Bounds | None:
    """The box of the second search of a routed ``path`` found inside ``bounds`` (the kernel's ``wider``):
    ``bounds`` joined with the box of every zone whose price the path paid and, when it paid a gap price, the
    box of the gap cells, each grown by ``margin``. None when the path paid no such price or the box adds no
    cell. A layer price or a via field price alone has no region to go round, so it widens nothing."""
    if zone is None and refs is None:
        return None
    nx, ny = sp.nx, sp.ny
    n = nx * ny
    zones, gap = 0, False
    for a, b in zip(path, path[1:], strict=False):
        la, ca = divmod(a, n)
        lb, cb = divmod(b, n)
        if la == lb:
            step = sp.diag if ca % nx != cb % nx and ca // nx != cb // nx else sp.orth
            if zone is not None and zone.price(la, cb, step) > 0:
                zones |= zone.hit(la, cb)
            if refs is not None and refs.track(la, ca, cb, step) > 0:
                gap = True
        else:
            if zone is not None and zone.price(lb, ca, sp.orth) > 0:
                zones |= zone.hit(lb, ca)
            if refs is not None:
                r = refs.cells
                if refs.m & REF_GAP and r.gap[lb * r.n + ca] and r.gap_entry > 0:
                    gap = True
    wide = bounds
    if zone is not None and zones:
        boxes = zone_boxes(zone.cells, nx)
        for zi, box in enumerate(boxes):
            if zones >> zi & 1 and box is not None:
                wide = _join(wide, _grow(box, margin, nx, ny))
    if refs is not None and gap and refs.cells.gap_box is not None:
        wide = _join(wide, _grow(refs.cells.gap_box, margin, nx, ny))
    return None if wide == bounds else wide


def _forced_zones(
    zone: ZoneQ, k: int, owner: int, sources: Mapping[int, int], targets: Mapping[int, int], n: int, nl: int
) -> list[int]:
    """The zones whose gate wall sends one search through a portal (the kernel's ``forced_zones``): the net
    is walled on the zone's gate band, the zone has a window map, every grid layer off the zone is closed to
    the net, all targets lie on one side, and no source, target or own access state lies on a gate cell.
    Ascending."""
    z = zone.cells
    out: list[int] = []
    for zi in range(len(z.dist)):
        bit = 1 << zi
        if not zone.wall_gate & bit or not z.dist[zi] or not z.dist[zi][k] or owner == 0xFFFF_FFFF:
            continue
        if any(not z.lmask[li] & bit and z.closed[k * nl + li] in (-1, owner) for li in range(nl)):
            continue
        if len({bool(z.zin[t % n] & bit) for t in targets}) != 1:
            continue
        if any(z.zgate[s % n] & bit for s in (*targets, *sources, *zone.exempt)):
            continue
        out.append(zi)
    return out


def _window_terms(
    zone: ZoneQ,
    k: int,
    owner: int,
    sources: Mapping[int, int],
    targets: Mapping[int, int],
    n: int,
    nl: int,
) -> list[tuple[int, bool, int, Sequence[int], Sequence[int]]]:
    """``(bit, targets inside, e, near, far)`` per zone of ``_forced_zones`` (the kernel's ``window_terms``):
    ``near`` is the window map of the targets' side, ``far`` the other one, ``e`` the least ``near`` of a
    target. A path crosses the outline only at portals, so it costs at least ``far + e`` from the other side
    and ``e - near`` from the targets' side; with moves that cost at least their step the maximum with the
    box distance is admissible and consistent. A zone with no target reached from its portals gives none."""
    z = zone.cells
    out: list[tuple[int, bool, int, Sequence[int], Sequence[int]]] = []
    first = next(iter(targets))
    for zi in _forced_zones(zone, k, owner, sources, targets, n, nl):
        bit = 1 << zi
        inside = bool(z.zin[first % n] & bit)
        near, far = z.dist[zi][k] if inside else z.dist[zi][k][::-1]
        e = min(near[t % n] for t in targets)
        if e != UNREACHED:
            out.append((bit, inside, e, near, far))
    return out


def _search(
    sp: Space,
    k: int,
    owner: int,
    sources: Mapping[int, int],
    targets: Mapping[int, int],
    pour_mask: int,
    via_block: set[int],
    legal: bool,
    budget: int,
    bounds: tuple[int, int, int, int],
    zone: ZoneQ | None = None,
    refs: RefQ | None = None,
    cap: int | None = None,
) -> Found:
    """``search`` inside the cells ``bounds = (x0, x1, y0, y1)``, ends included, at most ``cap`` expansions
    (default ``exp_search``)."""
    wx0, wx1, wy0, wy1 = bounds
    nx, ny, nl = sp.nx, sp.ny, sp.nl
    n = nx * ny
    states = nl * n
    blk, via_ok, occ, hist, mult = sp.blk, sp.via_ok, sp.occ, sp.hist, sp.layer_mult
    pres, orth, diag = sp.pres, sp.orth, sp.diag
    drop = pour_mask != 0
    cap = sp.exp_search if cap is None else cap
    limit = cap if budget < 0 else min(cap, budget)
    blk_k = k * nl * n
    occ_k = k * (nl + 1) * n
    via_k = k * n
    x0 = x1 = y0 = y1 = 0
    if targets and not drop:
        cells = [s % n for s in targets]
        x0, x1 = min(c % nx for c in cells), max(c % nx for c in cells)
        y0, y1 = min(c // nx for c in cells), max(c // nx for c in cells)

    def to_box(c: int) -> int:
        y, x = divmod(c, nx)
        dx = x0 - x if x < x0 else (x - x1 if x > x1 else 0)
        dy = y0 - y if y < y0 else (y - y1 if y > y1 else 0)
        lo, hi = (dx, dy) if dx < dy else (dy, dx)
        return orth * (hi - lo) + diag * lo

    wins = []
    if not drop and targets and zone is not None:
        wins = _window_terms(zone, k, owner, sources, targets, n, nl)
    zin = zone.cells.zin if zone is not None else []

    def h_of(s: int) -> int:
        if drop:
            return 0 if pour_mask >> (s // n) & 1 else sp.via
        c = s % n
        h = to_box(c)
        for bit, inside, e, near, far in wins:
            if bool(zin[c] & bit) != inside:
                if far[c] != UNREACHED:
                    h = max(h, far[c] + e)
            elif near[c] < e:
                h = max(h, e - near[c])
        return h

    best: dict[int, int] = {}
    parent: dict[int, int] = {}
    length: dict[int, int] = {}
    queue: list[tuple[int, int, int, int, int]] = []
    for s, g in sources.items():
        key = s * 9 + NO_DIR
        best[key] = g
        length[key] = 0
        h = h_of(s)
        queue.append((g + h, h, s, NO_DIR, g))
    heapq.heapify(queue)

    def path_to(key: int) -> tuple[int, ...]:
        out = [key // 9]
        while key in parent:
            key = parent[key]
            out.append(key // 9)
        return tuple(reversed(out))

    def near_path(key: int) -> tuple[int, ...]:
        return path_to(key) if key >= 0 else ()

    used = 0
    near, near_h, near_key = -1, -1, -1
    while queue:
        _f, h, s, d, g = heapq.heappop(queue)
        if s >= states:
            return Found(ROUTED, path_to((s - states) * 9 + d), -1, used, (), bounds, cost=_f)
        key = s * 9 + d
        if g > best[key]:
            continue
        if used >= limit:
            return Found(BUDGET, (), near, used, near_path(near_key), bounds)
        used += 1
        hb = to_box(s % n) if wins else h  # the state nearest the target box (the window terms aside)
        if near < 0 or hb < near_h:
            near, near_h, near_key = s, hb, key
        layer, c = divmod(s, n)
        if drop:
            if d == NO_DIR and key in parent and pour_mask >> layer & 1:
                return Found(ROUTED, path_to(key), -1, used, (), bounds, cost=g)
        elif s in targets:
            heapq.heappush(queue, (g + targets[s], 0, s + states, d, g))
        y, x = divmod(c, nx)
        here = blk[blk_k + s]
        if here == 0 or here == owner:
            base = blk_k + layer * n
            for nd in range(8):
                bend = 0
                if d != NO_DIR:
                    turn = (nd - d) % 8
                    if turn > 4:
                        turn = 8 - turn
                    if turn > 2:
                        continue
                    if turn:
                        bend = sp.bend45 if turn == 1 else sp.bend90
                dx, dy = DIRS[nd]
                ax, ay = x + dx, y + dy
                if ax < wx0 or ax > wx1 or ay < wy0 or ay > wy1:
                    continue
                c2 = ay * nx + ax
                v = blk[base + c2]
                if v != 0 and v != owner:
                    continue
                step = orth
                if nd & 1:  # no corner cutting: both side cells of the 2x2 block
                    v = blk[base + y * nx + ax]
                    if v != 0 and v != owner:
                        continue
                    v = blk[base + ay * nx + x]
                    if v != 0 and v != owner:
                        continue
                    step = diag
                s2 = layer * n + c2
                price = 0
                if zone is not None:
                    if zone.walled(layer, c2, s2):
                        continue
                    price = zone.price(layer, c2, step)
                if refs is not None:
                    price += refs.track(layer, c, c2, step)
                crowd = occ[occ_k + layer * n + c2]
                if legal and crowd:
                    continue
                key2 = s2 * 9 + nd
                run = 0
                if drop:
                    run = length[key] + step
                    if run > sp.drop_limit:
                        continue
                g2 = g + (step + bend) * mult[layer] * (1000 + hist[s2]) * (1000 + pres * crowd) // 10**9
                g2 += price
                old = best.get(key2)
                if old is None or g2 < old:
                    best[key2] = g2
                    parent[key2] = key
                    length[key2] = run
                    h2 = h_of(s2)
                    heapq.heappush(queue, (g2 + h2, h2, s2, nd, g2))
        v = via_ok[via_k + c]
        # a state a via reached takes a second via on the same cell only back to the layer it came from: a
        # chain through a middle layer would be priced by its hops, not by its ends (the direct move to the
        # far layer is open and never dearer, so this changes no route without the reference prices)
        back = parent[key] // 9 // n if d == NO_DIR and key in parent else -1
        if nl > 1 and (v == 0 or v == owner) and c not in via_block:
            crowd = occ[occ_k + nl * n + c]
            if not (legal and crowd):
                g2 = g + sp.via * (1000 + hist[nl * n + c]) * (1000 + pres * crowd) // 10**6
                for l2 in range(nl):
                    if l2 == layer or back not in (-1, l2):
                        continue
                    s2 = l2 * n + c
                    g3 = g2
                    if zone is not None:
                        if zone.walled(l2, c, s2):
                            continue
                        g3 = g2 + zone.price(l2, c, orth)
                    if refs is not None:
                        g3 += refs.via(layer, l2, c)
                    key2 = s2 * 9 + NO_DIR
                    old = best.get(key2)
                    if old is None or g3 < old:
                        best[key2] = g3
                        parent[key2] = key
                        length[key2] = length.get(key, 0)
                        h2 = h_of(s2)
                        heapq.heappush(queue, (g3 + h2, h2, s2, NO_DIR, g3))
    return Found(NO_PATH, (), near, used, near_path(near_key), bounds)


def route_grid(*args: Any) -> bytearray | None:
    """The kernel call (arguments of ``negotiate.route_grid_py``): the native kernel when it is built and
    takes the input, else the Python reference. Both give the same bytes."""
    from copperlint.solver.route.negotiate import route_grid_py

    if _native.NATIVE is not None:
        try:
            out: bytearray | None = _native.NATIVE.route_grid(*args)
        except _native.BAD_ARGUMENT:
            out = None
        if out is not None:
            NATIVE_CALLS[0] += 1
            return out

    return route_grid_py(*args)


def route_grid2(*args: Any) -> bytearray | None:
    """The v2 kernel call (arguments of ``negotiate.route_grid2_py``: ``route_grid``'s with 32
    parameter words, then ``aux``): the native kernel when it is built and takes the input, else the
    Python reference. Both give the same bytes (format 2). None: the input is not supported."""
    from copperlint.solver.route.negotiate import route_grid2_py

    if _native.NATIVE is not None:
        try:
            out: bytearray | None = _native.NATIVE.route_grid2(*args)
        except _native.BAD_ARGUMENT:
            out = None
        if out is not None:
            NATIVE_CALLS[0] += 1
            return out

    return route_grid2_py(*args)
