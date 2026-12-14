"""A* on the grid for one connection (the Python reference of the kernel), and the kernel dispatch.

State ``(layer, cell, direction)``; costs are integers. The queue key is ``(f, h, state, direction)``. A
target state also queues a virtual sink (``state + number of states``, cost plus the target's ``g0``); the
search ends when the first sink pops, or, for a pour drop, when a state reached through a via on a pour
layer pops. A state relaxes only on a strictly smaller cost.
"""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint import _native
from copperlint.solver.route.grid import DIRS, NO_DIR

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

ROUTED, NO_PATH, BUDGET = 0, 1, 2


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


@dataclass(frozen=True, slots=True)
class Found:
    status: int
    path: tuple[int, ...]
    """States (``l*nx*ny + cell``) from a source to the target; empty unless routed."""
    nearest: int
    """State closest to the target when not routed, else -1."""
    used: int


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
) -> Found:
    """One connection of class ``k``. ``sources`` and ``targets``: state -> ``g0``. ``pour_mask`` != 0: a
    drop to a pour layer (``targets`` is ignored). ``via_block``: cells this net may not put a via on.
    ``budget``: expansions left, or a negative number for no limit beyond ``exp_search``."""
    nx, ny, nl = sp.nx, sp.ny, sp.nl
    n = nx * ny
    states = nl * n
    blk, via_ok, occ, hist, mult = sp.blk, sp.via_ok, sp.occ, sp.hist, sp.layer_mult
    pres, orth, diag = sp.pres, sp.orth, sp.diag
    drop = pour_mask != 0
    limit = sp.exp_search if budget < 0 else min(sp.exp_search, budget)
    blk_k = k * nl * n
    occ_k = k * (nl + 1) * n
    via_k = k * n
    x0 = x1 = y0 = y1 = 0
    if targets and not drop:
        cells = [s % n for s in targets]
        x0, x1 = min(c % nx for c in cells), max(c % nx for c in cells)
        y0, y1 = min(c // nx for c in cells), max(c // nx for c in cells)

    def h_of(s: int) -> int:
        if drop:
            return 0 if pour_mask >> (s // n) & 1 else sp.via
        y, x = divmod(s % n, nx)
        dx = x0 - x if x < x0 else (x - x1 if x > x1 else 0)
        dy = y0 - y if y < y0 else (y - y1 if y > y1 else 0)
        lo, hi = (dx, dy) if dx < dy else (dy, dx)
        return orth * (hi - lo) + diag * lo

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

    used = 0
    near, near_h = -1, -1
    while queue:
        _f, h, s, d, g = heapq.heappop(queue)
        if s >= states:
            return Found(ROUTED, path_to((s - states) * 9 + d), -1, used)
        key = s * 9 + d
        if g > best[key]:
            continue
        if used >= limit:
            return Found(BUDGET, (), near, used)
        used += 1
        if near < 0 or h < near_h:
            near, near_h = s, h
        layer, c = divmod(s, n)
        if drop:
            if d == NO_DIR and key in parent and pour_mask >> layer & 1:
                return Found(ROUTED, path_to(key), -1, used)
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
                if ax < 0 or ax >= nx or ay < 0 or ay >= ny:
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
                crowd = occ[occ_k + layer * n + c2]
                if legal and crowd:
                    continue
                s2 = layer * n + c2
                key2 = s2 * 9 + nd
                run = 0
                if drop:
                    run = length[key] + step
                    if run > sp.drop_limit:
                        continue
                g2 = g + (step + bend) * mult[layer] * (1000 + hist[s2]) * (1000 + pres * crowd) // 10**9
                old = best.get(key2)
                if old is None or g2 < old:
                    best[key2] = g2
                    parent[key2] = key
                    length[key2] = run
                    h2 = h_of(s2)
                    heapq.heappush(queue, (g2 + h2, h2, s2, nd, g2))
        v = via_ok[via_k + c]
        if nl > 1 and (v == 0 or v == owner) and c not in via_block:
            crowd = occ[occ_k + nl * n + c]
            if not (legal and crowd):
                g2 = g + sp.via * (1000 + hist[nl * n + c]) * (1000 + pres * crowd) // 10**6
                for l2 in range(nl):
                    if l2 == layer:
                        continue
                    s2 = l2 * n + c
                    key2 = s2 * 9 + NO_DIR
                    old = best.get(key2)
                    if old is None or g2 < old:
                        best[key2] = g2
                        parent[key2] = key
                        length[key2] = length.get(key, 0)
                        h2 = h_of(s2)
                        heapq.heappush(queue, (g2 + h2, h2, s2, NO_DIR, g2))
    return Found(NO_PATH, (), near, used)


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
            return out

    return route_grid_py(*args)
