"""Python reference of the routing kernel: PathFinder negotiation, then a legal pass.

``route_grid_py`` takes C-contiguous numpy buffers and returns a stream of int64 (native byte order):

* header ``[1, iterations_run, expansions_used, overused_final, N]``;
* per net in input order ``[net, n_conn]``;
* per connection ``[to_pin, status, n, (layer, cell) * n, nearest_layer, nearest_cell]``.

``route_grid2_py`` takes 32 parameter words and the ``aux`` sections (none are built yet: it must be empty)
and
returns format 2: the header ``[2, iterations_run, expansions_used, overused_final, N, 9, units_negotiate,
units_legal, units_ripup, lns_steps, lns_accepts, lns_lateral, lns_refused, lns_end, best_step, 5, open,
hard_count, hard_magnitude, soft, tie]`` (the two length words let later tasks append fields),
then the per-net
part above unchanged. ``route_grid_py`` is the v1 entry: the same search with the budget as one pool.

The units (expansions) of ``params[10]`` (0 is unlimited) are split into stages (``budget.py``): negotiate,
legal,
and rip-up rounds, each a share of what the stage before left. A stage that has nothing left makes every later
search of it return BUDGET at once.

A trace net (``net_meta`` pour mask 0) connects its pins in the given order, each to the tree of the ones
connected so far. A pour net drops each listed pin to a pour layer through a via. After a connection the
net keeps its next vias clear of the ones it has (other than on the same cell). ``params[14]`` is the
longest drop in ``ORTH`` / ``DIAG`` units. ``params[15]`` packs the search window margin in cells (low 32
bits, see ``maze.search``) and the number of rip-up rounds (bits 32 and up): after the legal pass of mode 0,
each round raises ``hist`` along the ``nearest`` path of every open connection, puts the nets that have one
first in the order and redoes the legal pass (a net keeps its route when nothing earlier is on it); the
result with the fewest open connections is the output; the rounds end at the first one that does not
reduce them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.solver.route.budget import Budget
from copperlint.solver.route.grid import DIRS, NO_DIR
from copperlint.solver.route.key import Key
from copperlint.solver.route.maze import BUDGET, ROUNDS_MAX, ROUTED, WINDOW_MAX, Found, Space, search
from copperlint.solver.route.obstacles import TT, TV, VT, VV

_MAX_CLASSES: Final = 16
_MAX_FACTOR: Final = 1 << 24
V2_DEFAULTS: Final = (2, 1000, 1000, 1000, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0)
"""Words 16..31 of a v1 call: shares of 1000 keep the single pool of the v1 entry."""
Ints = NDArray[np.int64]
_Conn = tuple[int, Found]


@dataclass(slots=True)
class _Outcome:
    iterations_run: int
    used_total: int
    overused: int
    units: tuple[int, int, int]
    """Units spent by the negotiate, legal and rip-up stages; they add up to ``used_total``."""
    key: Key
    results: list[list[_Conn]]
    n: int


def _v2_ok(p: list[int]) -> bool:
    """The extra words of a v2 call (16..31). LNS and terms are not built: only 0 is taken."""
    return (
        p[0] == 2
        and all(0 <= v <= 1000 for v in p[1:4])
        and p[4] == 0
        and 1 <= p[6] <= 64
        and 1 <= p[7] <= 1_000_000
        and 0 <= p[8] <= 1 << 40
        and 0 <= p[9] <= 16
        and 1 <= p[10] <= 10_000_000
        and p[11] == 0
        and 0 <= p[12] <= _MAX_FACTOR
        and not any(p[13:])
    )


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
    """See the module docstring (format 1). None when the shapes or indices are not supported."""
    if params.shape != (16,):
        return None
    full = np.concatenate([params, np.array(V2_DEFAULTS, dtype=np.int64)])  # pyright: ignore[reportUnknownMemberType]
    out = _route(
        nx, ny, nl, nk, blk, via_ok, layer_mult, stencil_off, stencil_idx, access, pin_ptr, net_ptr, net_meta,
        order, occ_init, full,
    )  # fmt: skip
    return None if out is None else _encode(out, False)


def route_grid2_py(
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
    aux: Ints,
) -> bytearray | None:
    """See the module docstring (format 2). None when the shapes, indices or numbers are not supported."""
    if params.shape != (32,) or aux.shape != (0,) or not _v2_ok([int(v) for v in params[16:]]):
        return None
    out = _route(
        nx, ny, nl, nk, blk, via_ok, layer_mult, stencil_off, stencil_idx, access, pin_ptr, net_ptr, net_meta,
        order, occ_init, params, True,
    )  # fmt: skip
    return None if out is None else _encode(out, True)


def _encode(o: _Outcome, v2: bool) -> bytearray:
    n_nets = len(o.results)
    if v2:
        out = [
            2,
            o.iterations_run,
            o.used_total,
            o.overused,
            n_nets,
            9,
            *o.units,
            0,
            0,
            0,
            0,
            0,
            0,
            5,
            *o.key,
        ]
    else:
        out = [1, o.iterations_run, o.used_total, o.overused, n_nets]
    for net, conns in enumerate(o.results):
        out += [net, len(conns)]
        for pin, found in conns:
            out += [pin, found.status, len(found.path)]
            for s in found.path:
                out += divmod(s, o.n)
            out += divmod(found.nearest, o.n) if found.nearest >= 0 else (-1, -1)
    return bytearray(np.array(out, dtype=np.int64).tobytes())


def _route(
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
    stop_negotiate: bool = False,
) -> _Outcome | None:
    """The search; ``params`` has the 32 words (the extra ones already checked)."""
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
        or params.shape != (32,)
        or not 0 <= int(params[15]) < 1 << 32 + 7
        or int(params[15]) >> 32 > ROUNDS_MAX
        or int(params[15]) & 0xFFFFFFFF > WINDOW_MAX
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
    window, rounds = int(params[15]) & 0xFFFFFFFF, int(params[15]) >> 32
    share_negotiate, share_legal, share_ripup = (int(v) for v in params[17:20])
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
        window,
    )
    rows: list[list[int]] = access.tolist()
    ptr: list[int] = pin_ptr.tolist()
    nptr: list[int] = net_ptr.tolist()
    meta: list[list[int]] = net_meta.tolist()
    ordered: list[int] = order.tolist()
    sidx: list[Any] = stencil_idx.tolist()
    off = stencil_off.astype(np.int64)
    used_total = 0
    budget = Budget(max(exp_total, 0) if exp_total else -1)
    stage = budget.split(share_negotiate)

    def pin_access(p: int) -> dict[int, int]:
        out: dict[int, int] = {}
        for layer, cell, g0 in rows[ptr[p] : ptr[p + 1]]:
            s = layer * n + cell
            out[s] = min(g0, out.get(s, g0))
        return out

    def offsets(family: int, a: int, b: int, d: int) -> Ints:
        start, count = sidx[family][a][b][d]
        return off[start : start + count]

    def next_stage(permille: int) -> None:
        nonlocal stage
        budget.give_back(stage)
        stage = budget.split(permille)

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
            sources, targets = (goal, {}) if pour else (tree, goal)
            found = search(space, k, owner, sources, targets, pour, via_block, legal, stage.left())
            used_total += found.used
            stage.spend(found.used)  # a search never uses more than the stage has left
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
            stopped = False
            for net in ordered:
                if stop_negotiate and stage.exhausted():
                    stopped = True
                    break
                old = prints[net]
                if old is not None:
                    occ[old[1]] -= 1
                before = results[net]
                results[net] = route_net(net, False)
                if (
                    stop_negotiate
                    and stage.exhausted()
                    and any(found.status == BUDGET for _pin, found in results[net])
                ):
                    # the share ran out inside this net: it keeps its last complete route, or none
                    results[net] = before
                    if old is not None:
                        occ[old[1]] += 1
                    stopped = True
                    break
                fresh = footprint(net, results[net])
                prints[net] = fresh
                occ[fresh[1]] += 1
            over: set[int] = set()
            for net in ordered:
                mine = prints[net]
                if mine is None:
                    continue
                cells, stamp = mine
                others = occ[cells].astype(np.int64) - np.isin(cells, stamp, assume_unique=True)  # pyright: ignore[reportUnknownMemberType]
                over.update((cells[others > 0] % per_class).tolist())
            overused = len(over)
            if stopped:
                break
            if not over:
                break
            for c in over:
                hist[c] = min(hist[c] + hist_add, hist_cap)
            space.pres = min(space.pres * growth // 1000, pres_cap)
    units_negotiate = stage.used

    def legal_pass(order_now: list[int], again: set[int]) -> None:
        """A net not in ``again`` keeps its route when no net before it has a cell of it."""
        kept = occ_init[0].copy().reshape(-1)
        space.occ = memoryview(kept)
        for net in order_now:
            mine = prints[net]
            if net in again or mine is None or bool(kept[mine[0]].any()):
                results[net] = route_net(net, True)
                mine = footprint(net, results[net])
                prints[net] = mine
            kept[mine[1]] += 1

    def open_of(net: int) -> bool:
        return any(found.status != ROUTED for _pin, found in results[net])

    order_now = ordered
    next_stage(share_legal)
    legal_pass(order_now, set())
    units_legal = stage.used
    next_stage(share_ripup)
    open_count = sum(found.status != ROUTED for net in range(n_nets) for _pin, found in results[net])
    best = (open_count, list(results))
    if mode == 0:
        for _round in range(rounds):
            if not best[0] or stage.exhausted():
                break
            failed = [net for net in order_now if open_of(net)]
            for net in failed:
                cells = {s for _pin, found in results[net] if found.status != ROUTED for s in found.near_path}
                for s in cells:
                    hist[s] = min(hist[s] + hist_add, hist_cap)
            failed_set = set(failed)
            order_now = failed + [net for net in order_now if net not in failed_set]
            legal_pass(order_now, failed_set)
            open_count = sum(found.status != ROUTED for net in range(n_nets) for _pin, found in results[net])
            if open_count >= best[0]:
                break  # a round that gains nothing ends the rounds: later ones cost as much
            best = (open_count, list(results))
        results = best[1]

    return _Outcome(
        iterations_run,
        used_total,
        overused,
        (units_negotiate, units_legal, stage.used),
        _key_of(results, nx, n, orth, diag, via),
        results,
        n,
    )


def _key_of(results: list[list[_Conn]], nx: int, n: int, orth: int, diag: int, via: int) -> Key:
    """The routing key of the final routes: open connections, no HARD or soft terms yet, and the tie-break of
    the base step costs along every routed path."""
    opened = tie = 0
    for conns in results:
        for _pin, found in conns:
            if found.status != ROUTED:
                opened += 1
                continue
            for a, b in zip(found.path, found.path[1:], strict=False):
                if a // n != b // n:
                    tie += via
                else:
                    dx, dy = (b % n) % nx - (a % n) % nx, (b % n) // nx - (a % n) // nx
                    tie += orth if dx == 0 or dy == 0 else diag
    return Key(opened, 0, 0, 0, tie)
