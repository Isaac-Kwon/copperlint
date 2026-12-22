"""Python reference of the routing kernel: PathFinder negotiation, then a legal pass.

``route_grid_py`` takes C-contiguous numpy buffers and returns a stream of int64 (native byte order):

* header ``[1, iterations_run, expansions_used, overused_final, N]``;
* per net in input order ``[net, n_conn]``;
* per connection ``[to_pin, status, n, (layer, cell) * n, nearest_layer, nearest_cell]``.

``route_grid2_py`` takes 32 parameter words and the ``aux`` sections (WARM: the routes of an earlier round,
FORCE: nets the exact check refused; see ``_parse_aux``) and returns format 2: the header ``[2,
iterations_run, expansions_used, overused_final, N, 9, units_negotiate, units_legal, units_ripup, lns_steps,
lns_accepts, lns_lateral, lns_refused, lns_end, best_step, 6, open, hard_count, hard_magnitude, soft, shape,
tie, L, (term, net, mult_q16) * (L / 3)]`` (the length words let later tasks append fields; no term is built
yet, so ``L`` is 0), then the per-net part above unchanged.
``route_grid_py`` is the v1 entry: the same search with the budget as one pool.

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
reduce them. With ``params[20] == 1`` the rounds are replaced by the large-neighbourhood search of ``lns.py``
(seeded by ``params[21]``). On an unlimited run ``params[29]`` caps that stage at that many thousandths of the
units the first two stages spent (0: no cap). With WARM stages 1 and 2 are skipped: the given routes are
stamped in order.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.solver.route.budget import I64_MAX, Budget
from copperlint.solver.route.grid import DIRS, NO_DIR
from copperlint.solver.route.key import Key, key_sum
from copperlint.solver.route.lns import Lns, LnsStats, run_lns
from copperlint.solver.route.maze import BUDGET, ROUNDS_MAX, ROUTED, WINDOW_MAX, Found, Space, search
from copperlint.solver.route.obstacles import TT, TV, VT, VV

_MAX_CLASSES: Final = 16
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
    lns: LnsStats


def _v2_ok(p: list[int]) -> bool:
    """The extra words of a v2 call (16..31). Terms and violation history are not built: only 0 is taken."""
    return (
        p[0] == 2
        and all(0 <= v <= 1000 for v in p[1:4])
        and p[4] in (0, 1)
        and 1 <= p[6] <= 64
        and 1 <= p[7] <= 1_000_000
        and 0 <= p[8] <= 1 << 40
        and 0 <= p[9] <= 16
        and 1 <= p[10] <= 10_000_000
        and p[11] == 0
        and p[12] == 0
        and 0 <= p[13] <= 10_000
        and not any(p[14:])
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
        order, occ_init, full, np.zeros(0, dtype=np.int64),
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
    if params.shape != (32,) or aux.ndim != 1 or not _v2_ok([int(v) for v in params[16:]]):
        return None
    out = _route(
        nx, ny, nl, nk, blk, via_ok, layer_mult, stencil_off, stencil_idx, access, pin_ptr, net_ptr, net_meta,
        order, occ_init, params, aux, True,
    )  # fmt: skip
    return None if out is None else _encode(out, True)


_TAG_WARM: Final = 1
_TAG_FORCE: Final = 2
_Warm = list[list[tuple[int, int, tuple[int, ...]]]]


def _parse_aux(
    aux: Ints, nx: int, n: int, nl: int, net_ptr: list[int], net_meta: list[list[int]]
) -> tuple[_Warm | None, list[int]] | None:
    """The sections ``[tag, len, payload]`` of ``aux`` (tags strictly ascending, none unknown).

    WARM: per net ``[net, n_conn, per conn: pin, status, n, (layer, cell) * n]``, the routes of an earlier
    round (every step a unit move on one layer or a via on one cell). FORCE: ascending net indices.
    None: malformed."""
    data: list[int] = aux.tolist()
    n_nets = len(net_meta)
    warm: _Warm | None = None
    force: list[int] = []
    at, last = 0, 0
    while at < len(data):
        if at + 2 > len(data):
            return None
        tag, length = data[at], data[at + 1]
        end = at + 2 + length
        if length < 0 or end > len(data) or tag <= last:
            return None
        last = tag
        body = data[at + 2 : end]
        if tag == _TAG_WARM:
            warm = []
            w = 0
            for net in range(n_nets):
                pins = range(net_ptr[net], net_ptr[net + 1])
                if net_meta[net][2] == 0 and len(pins):
                    pins = pins[1:]
                if w + 2 > len(body) or body[w] != net or body[w + 1] != len(pins):
                    return None
                w += 2
                conns: list[tuple[int, int, tuple[int, ...]]] = []
                for pin in pins:
                    if w + 3 > len(body):
                        return None
                    p, status, count = body[w : w + 3]
                    cells = body[w + 3 : w + 3 + 2 * count]
                    w += 3 + 2 * count
                    if count < 0 or len(cells) != 2 * count or p != pin or not 0 <= status <= 2:
                        return None
                    if (status == ROUTED) != (count > 0):
                        return None
                    path = tuple(
                        layer * n + cell for layer, cell in zip(cells[::2], cells[1::2], strict=True)
                    )
                    if any(
                        not 0 <= layer < nl or not 0 <= cell < n
                        for layer, cell in zip(cells[::2], cells[1::2], strict=True)
                    ):
                        return None
                    for a, b in zip(path, path[1:], strict=False):
                        if a // n != b // n:
                            ok = a % n == b % n
                        else:
                            ok = (b % n % nx - a % n % nx, b % n // nx - a % n // nx) in DIRS
                        if not ok:
                            return None
                    conns.append((pin, status, path))
                warm.append(conns)
            if w != len(body):
                return None
        elif tag == _TAG_FORCE:
            if any(not 0 <= v < n_nets for v in body) or any(
                a >= b for a, b in zip(body, body[1:], strict=False)
            ):
                return None
            force = body
        else:
            return None
        at = end
    return warm, force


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
            o.lns.steps,
            o.lns.accepts,
            o.lns.lateral,
            o.lns.refused,
            o.lns.end,
            o.lns.best_step,
            6,
            *o.key,
            0,  # the term-state block: no term is built yet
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
    aux: Ints,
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

    warm_force = _parse_aux(aux, nx, n, nl, net_ptr.tolist(), net_meta.tolist())
    if warm_force is None:
        return None
    warm, force = warm_force

    orth, diag, bend45, bend90, via, pres0, growth, hist_add = (int(v) for v in params[:8])
    iterations, exp_search, exp_total, mode, hist_cap, pres_cap, drop_limit = (int(v) for v in params[8:15])
    window, rounds = int(params[15]) & 0xFFFFFFFF, int(params[15]) >> 32
    lns_on = int(params[20]) == 1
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
    if warm is not None:
        # the routes of an earlier round: stamped in order, stages 1 and 2 skipped
        for net, wconns in enumerate(warm):
            results[net] = [(pin, Found(status, path, -1, 0)) for pin, status, path in wconns]
            prints[net] = footprint(net, results[net])
        kept = occ_init[0].copy().reshape(-1)
        for net in ordered:
            mine = prints[net]
            assert mine is not None
            kept[mine[1]] += 1
        space.occ = memoryview(kept)
    elif mode == 0:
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

    def net_key(conns: list[_Conn]) -> Key:
        return _net_key(conns, nx, n, orth, diag, via)

    def open_of(net: int) -> bool:
        return any(found.status != ROUTED for _pin, found in results[net])

    order_now = ordered
    next_stage(share_legal)
    if warm is None:
        legal_pass(order_now, set())
    units_legal = stage.used
    next_stage(share_ripup)
    # an unlimited run still bounds the LNS: params[29] / 1000 of what stages 1 and 2 spent
    base = units_negotiate + units_legal
    if mode == 0 and lns_on and warm is None and int(params[29]) > 0 and base > 0 and stage.cap < 0:
        stage.cap = min(base * int(params[29]) // 1000, I64_MAX)
    open_count = sum(found.status != ROUTED for net in range(n_nets) for _pin, found in results[net])
    best = (open_count, list(results))
    lns = LnsStats()
    if mode == 0 and lns_on:
        lns = run_lns(
            Lns(
                seed=int(params[21]),
                k=int(params[22]),
                stall=int(params[23]),
                t0=int(params[24]),
                cool=int(params[25]),
                max_steps=int(params[26]),
                hist_add=hist_add,
                hist_cap=hist_cap,
            ),
            stage,
            ordered,
            force,
            results,
            prints,
            np.frombuffer(space.occ, dtype=np.uint16),  # pyright: ignore[reportUnknownMemberType]
            hist,
            route_net,
            footprint,
            net_key,
        )
    elif mode == 0:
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
        lns,
    )


def _net_key(conns: list[_Conn], nx: int, n: int, orth: int, diag: int, via: int) -> Key:
    """The key of one net: its open connections and the tie-break (its base step costs); no HARD, soft or
    shape terms yet."""
    opened = tie = 0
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
    return Key(open=opened, tie=tie)


def _key_of(results: list[list[_Conn]], nx: int, n: int, orth: int, diag: int, via: int) -> Key:
    """The routing key of the final routes: the sum of the per-net keys."""
    return key_sum(_net_key(conns, nx, n, orth, diag, via) for conns in results)
