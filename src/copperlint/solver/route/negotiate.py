"""Python reference of the routing kernel: PathFinder negotiation, then a legal pass.

``route_grid_py`` takes C-contiguous numpy buffers and returns a stream of int64 (native byte order):

* header ``[1, iterations_run, expansions_used, overused_final, N]``;
* per net in input order ``[net, n_conn]``;
* per connection ``[to_pin, status, n, (layer, cell) * n, nearest_layer, nearest_cell]``.

A trace net (``net_meta`` pour mask 0) connects its pins in the given order, each to the tree of the ones
connected so far. A pour net drops each listed pin to a pour layer through a via. After a connection the
net keeps its next vias clear of the ones it has (other than on the same cell). ``params[14]`` is the
longest drop in ``ORTH`` / ``DIAG`` units.
"""

from __future__ import annotations

from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.solver.route.grid import DIRS, NO_DIR
from copperlint.solver.route.maze import ROUTED, Found, Space, search
from copperlint.solver.route.obstacles import TT, TV, VT, VV

_MAX_CLASSES: Final = 16
Ints = NDArray[np.int64]
_Conn = tuple[int, Found]


def route_grid_py(
    nx: int,
    ny: int,
    nl: int,
    nk: int,
    blk: NDArray[np.uint32],
    via_ok: NDArray[np.uint32],
    layer_mult: Ints,
    stencil_off: NDArray[np.int32],
    stencil_idx: Ints,
    access: Ints,
    pin_ptr: Ints,
    net_ptr: Ints,
    net_meta: Ints,
    order: Ints,
    occ_init: NDArray[np.uint16],
    params: Ints,
) -> bytearray | None:
    """See the module docstring. None when the shapes or indices are not supported."""
    n = nx * ny
    n_nets = net_meta.shape[0]
    n_pins = pin_ptr.shape[0] - 1
    if (
        nk < 1
        or nk > _MAX_CLASSES
        or n * nl >= 2**31
        or blk.shape != (nk, nl, ny, nx)
        or via_ok.shape != (nk, ny, nx)
        or occ_init.shape != (2, nk, nl + 1, ny, nx)
        or layer_mult.shape != (nl,)
        or stencil_idx.shape != (4, nk, nk, 9, 2)
        or net_ptr.shape != (n_nets + 1,)
        or order.shape != (n_nets,)
        or params.shape != (16,)
    ):
        return None
    if n_nets and (
        int(net_ptr[-1]) > n_pins
        or int(order.min()) < 0
        or int(order.max()) >= n_nets
        or int(net_meta[:, 0].min()) < 0
        or int(net_meta[:, 0].max()) >= nk
    ):
        return None
    if access.shape[0] and (
        int(access[:, 0].min()) < 0
        or int(access[:, 0].max()) >= nl
        or int(access[:, 1].min()) < 0
        or int(access[:, 1].max()) >= n
    ):
        return None

    orth, diag, bend45, bend90, via, pres0, growth, hist_add = (int(v) for v in params[:8])
    iterations, exp_search, exp_total, mode, hist_cap, pres_cap, drop_limit = (int(v) for v in params[8:15])
    per_class = (nl + 1) * n
    # occ_init[0] holds the pre-stamped cells of the layers and the vias
    occ = occ_init[0].copy().reshape(-1)
    hist = [0] * per_class
    space = Space(
        nx,
        ny,
        nl,
        memoryview(np.ascontiguousarray(blk).reshape(-1)),
        memoryview(np.ascontiguousarray(via_ok).reshape(-1)),
        memoryview(occ),
        hist,
        [int(v) for v in layer_mult],
        pres0,
        orth,
        diag,
        bend45,
        bend90,
        via,
        exp_search,
        drop_limit,
    )
    rows: list[list[int]] = access.tolist()
    ptr: list[int] = pin_ptr.tolist()
    nptr: list[int] = net_ptr.tolist()
    meta: list[list[int]] = net_meta.tolist()
    ordered: list[int] = order.tolist()
    sidx: list[Any] = stencil_idx.tolist()
    off = stencil_off.astype(np.int64)
    used_total = 0

    def pin_access(p: int) -> dict[int, int]:
        out: dict[int, int] = {}
        for layer, cell, g0 in rows[ptr[p] : ptr[p + 1]]:
            s = layer * n + cell
            out[s] = min(g0, out.get(s, g0))
        return out

    def offsets(family: int, a: int, b: int, d: int) -> Ints:
        start, count = sidx[family][a][b][d]
        return off[start : start + count]

    def route_net(net: int, legal: bool) -> list[_Conn]:
        nonlocal used_total
        k, owner, pour = meta[net][0], meta[net][1], meta[net][2]
        pins = range(nptr[net], nptr[net + 1])
        halo = [(int(dx), int(dy)) for dx, dy in offsets(VV, k, k, NO_DIR) if dx or dy]
        via_block: set[int] = set()
        tree: dict[int, int] = {}
        out: list[_Conn] = []
        if not pour and len(pins):
            tree = pin_access(pins[0])
        for p in pins if pour else pins[1:]:
            goal = pin_access(p)
            budget = max(exp_total - used_total, 0) if exp_total else -1
            sources, targets = (goal, {}) if pour else (tree, goal)
            found = search(space, k, owner, sources, targets, pour, via_block, legal, budget)
            used_total += found.used
            out.append((p, found))
            if found.status != ROUTED:
                continue
            path = found.path
            for a, b in zip(path, path[1:], strict=False):
                if a // n != b // n:
                    y, x = divmod(a % n, nx)
                    via_block.update(
                        (y + dy) * nx + x + dx for dx, dy in halo if 0 <= x + dx < nx and 0 <= y + dy < ny
                    )
            if not pour:
                for s in path:
                    tree[s] = 0
                for s, g0 in goal.items():
                    tree[s] = min(g0, tree.get(s, g0))
        return out

    def footprint(net: int, conns: list[_Conn]) -> tuple[Ints, Ints]:
        """(cells the net's centre lines and vias use, cells its halo covers), as ``occ`` indices."""
        k = meta[net][0]
        used: set[int] = set()
        moves: dict[tuple[int, int], set[int]] = {}
        vias: set[int] = set()
        for _pin, found in conns:
            path = found.path
            for s in path:
                used.add((k * (nl + 1) + s // n) * n + s % n)
            for a, b in zip(path, path[1:], strict=False):
                la, ca = divmod(a, n)
                lb, cb = divmod(b, n)
                if la != lb:
                    vias.add(ca)
                    used.add((k * (nl + 1) + nl) * n + ca)
                else:
                    d = DIRS.index((cb % nx - ca % nx, cb // nx - ca // nx))
                    moves.setdefault((la, d), set()).add(ca)
        parts: list[Ints] = []

        def cover(cells: set[int], cls: int, layer: int, at: Ints) -> None:
            if not cells or not at.shape[0]:
                return
            arr = np.fromiter(sorted(cells), dtype=np.int64)
            xs = (arr % nx)[:, None] + at[:, 0][None, :]
            ys = (arr // nx)[:, None] + at[:, 1][None, :]
            keep = (xs >= 0) & (xs < nx) & (ys >= 0) & (ys < ny)
            parts.append((cls * (nl + 1) + layer) * n + ys[keep] * nx + xs[keep])

        for other in range(nk):
            for (layer, d), cells in sorted(moves.items()):
                cover(cells, other, layer, offsets(TT, k, other, d))
                cover(cells, other, nl, offsets(TV, k, other, d))
            for layer in range(nl):
                cover(vias, other, layer, offsets(VT, k, other, NO_DIR))
            cover(vias, other, nl, offsets(VV, k, other, NO_DIR))
        stamp = np.unique(np.concatenate(parts)) if parts else np.zeros(0, dtype=np.int64)  # pyright: ignore[reportUnknownMemberType]
        return np.fromiter(sorted(used), dtype=np.int64), stamp

    results: list[list[_Conn]] = [[] for _ in range(n_nets)]
    prints: list[tuple[Ints, Ints] | None] = [None] * n_nets
    iterations_run = 0
    overused = 0
    if mode == 0:
        for it in range(1, iterations + 1):
            iterations_run = it
            for net in ordered:
                old = prints[net]
                if old is not None:
                    occ[old[1]] -= 1
                results[net] = route_net(net, False)
                fresh = footprint(net, results[net])
                prints[net] = fresh
                occ[fresh[1]] += 1
            over: set[int] = set()
            for net in ordered:
                mine = prints[net]
                assert mine is not None
                cells, stamp = mine
                others = occ[cells].astype(np.int64) - np.isin(cells, stamp, assume_unique=True)  # pyright: ignore[reportUnknownMemberType]
                over.update((cells[others > 0] % per_class).tolist())
            overused = len(over)
            if not over:
                break
            for c in over:
                hist[c] = min(hist[c] + hist_add, hist_cap)
            space.pres = min(space.pres * growth // 1000, pres_cap)

    kept = occ_init[0].copy().reshape(-1)
    space.occ = memoryview(kept)
    for net in ordered:
        mine = prints[net]
        if mine is None or bool(kept[mine[0]].any()):
            results[net] = route_net(net, True)
            mine = footprint(net, results[net])
        kept[mine[1]] += 1

    out: list[int] = [1, iterations_run, used_total, overused, n_nets]
    for net in range(n_nets):
        out += [net, len(results[net])]
        for pin, found in results[net]:
            out += [pin, found.status, len(found.path)]
            for s in found.path:
                out += divmod(s, n)
            out += divmod(found.nearest, n) if found.nearest >= 0 else (-1, -1)
    return bytearray(np.array(out, dtype=np.int64).tobytes())
