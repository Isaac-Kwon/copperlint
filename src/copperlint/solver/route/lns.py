"""Large-neighbourhood search on the open nets of the routing kernel (spec: router v2 section 6.2).

The Python reference of ``Router::lns`` in the native kernel; both give the same routes, counts and random
draws. After the legal pass a net with an open connection (or one the exact check refused) is blamed in turn.
The net, the nets whose halo covers a cell of its wished route, and one random net are ripped and rerouted
legally; the result is kept when the key does not get worse, the best routes seen are put back at the end.

Random draws happen in two places only, in this order: the extra net of the ripped set (``below(m)`` over the
nets not yet in it, in plan order; no draw when none is left) and the accept test of a step whose key is not
lower but equal on the open count (``below(1024)``).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np
from numpy.typing import NDArray

from copperlint.solver.rng import Rng
from copperlint.solver.route.budget import Stage
from copperlint.solver.route.key import Key, gain, key_sum
from copperlint.solver.route.maze import ROUTED, Found

__all__ = ["END_NAMES", "Lns", "LnsStats", "blame_order", "rip_order", "run_lns"]

Ints = NDArray[np.int64]
DEBUG_KEY_CHECK = False
"""Tests set this: after every step the cached per-net keys are compared with a full recompute."""
END_NAMES: Final = ("", "stall", "units", "empty", "max_steps")
"""Names of the ``lns_end`` codes 0..4 of the kernel output (0: not run)."""


@dataclass(frozen=True, slots=True)
class Lns:
    """The LNS words of the kernel parameters (indices 20..26 less the on switch)."""

    seed: int
    k: int
    stall: int
    t0: int
    cool: int
    max_steps: int
    hist_add: int
    hist_cap: int


@dataclass(slots=True)
class LnsStats:
    steps: int = 0
    accepts: int = 0
    lateral: int = 0
    refused: int = 0
    end: int = 0
    best_step: int = 0


def blame_order(
    order: Sequence[int], is_open: Callable[[int], bool], yields: Sequence[int] | None
) -> list[int]:
    """The open nets the search takes as its target in turn, in plan order; with yield factors the one with
    the smaller factor first (stable: plan order among equal factors), so an open net that never gives way
    is served before every net that may."""
    blame = [net for net in order if is_open(net)]
    if yields is not None:
        blame.sort(key=lambda net: yields[net])
    return blame


def rip_order(
    conflicts: Sequence[tuple[int, int, int]], yields: Sequence[int] | None
) -> list[tuple[int, int, int]]:
    """``(shared cells, plan position, net)`` of the nets in the target's way, in the order they are ripped:
    the most shared cells first, then (with yield factors) the larger factor, then plan order."""
    return sorted(conflicts, key=lambda c: (-c[0], -(yields[c[2]] if yields is not None else 0), c[1]))


def run_lns(
    p: Lns,
    stage: Stage,
    order: Sequence[int],
    force: Sequence[int],
    results: list[list[tuple[int, Found]]],
    prints: list[tuple[Ints, Ints] | None],
    occ: NDArray[np.uint16],
    hist: list[int],
    route_net: Callable[[int, bool], list[tuple[int, Found]]],
    footprint: Callable[[int, list[tuple[int, Found]]], tuple[Ints, Ints]],
    net_key: Callable[[int, list[tuple[int, Found]]], Key],
    yields: Sequence[int] | None = None,
) -> LnsStats:
    """Runs the search; ``results`` ends as the best routes seen. ``occ`` holds the stamps of ``prints`` and
    is kept so. ``net_key(net, conns)`` is the key of one net. ``yields``: per net its yield factor (the
    ``NET_YIELD`` section): see :func:`blame_order` and :func:`rip_order`."""
    stats = LnsStats()
    rng = Rng(p.seed)
    pos = {net: at for at, net in enumerate(order)}
    forced = sorted(force, key=lambda net: pos[net])
    # a forced net counts as open until it is rerouted: its connections (at least 1) go into ``open``
    tainted = set(force)

    def taint(net: int, conns: list[tuple[int, Found]]) -> int:
        return max(len(conns), 1) if net in tainted else 0

    def tainted_key(net: int, conns: list[tuple[int, Found]]) -> Key:
        k = net_key(net, conns)
        return k._replace(open=k.open + taint(net, conns))

    # the per-net keys (all six fields), a forced net's taint in its ``open``
    keys = [tainted_key(net, c) for net, c in enumerate(results)]
    cur = key_sum(keys)
    best_key = cur
    best = list(results)
    temp, cursor, stall = p.t0, 0, 0

    def is_open(net: int) -> bool:
        return any(f.status != ROUTED for _pin, f in results[net])

    def stamp_of(net: int) -> Ints:
        mine = prints[net]
        assert mine is not None
        return mine[1]

    while True:
        if stats.steps >= p.max_steps:
            stats.end = 4
            break
        if stage.exhausted():
            stats.end = 2
            break
        blame = blame_order(order, is_open, yields)
        blame += [net for net in forced if net in tainted and not is_open(net)]
        if not blame:
            stats.end = 3
            break
        target = blame[cursor % len(blame)]
        cursor += 1
        stats.steps += 1

        # the conflict set: nets whose halo covers a cell the open connections of the target wish to use
        open_at = [at for at, (_pin, f) in enumerate(results[target]) if f.status != ROUTED]
        conflicts: list[tuple[int, int, int]] = []
        if open_at:
            mine = stamp_of(target)
            occ[mine] -= 1
            wished = route_net(target, False)
            occ[mine] += 1
            used = footprint(target, [wished[at] for at in open_at])[0]
            for net in order:
                if net == target:
                    continue
                shared = int(np.isin(stamp_of(net), used, assume_unique=True).sum())  # pyright: ignore[reportUnknownMemberType]
                if shared:
                    conflicts.append((shared, pos[net], net))
            conflicts = rip_order(conflicts, yields)
        ripped = [target, *(c[2] for c in conflicts[: p.k - 1])]
        rest = [net for net in order if net not in ripped]
        if rest:
            ripped.append(rest[rng.below(len(rest))])
        # history on the nearest paths of the target's open connections
        near = {s for _pin, f in results[target] if f.status != ROUTED for s in f.near_path}
        for s in sorted(near):
            hist[s] = min(hist[s] + p.hist_add, p.hist_cap)

        # rip; the target is rerouted first, the rest in plan order
        ripped[1:] = sorted(ripped[1:], key=lambda net: pos[net])
        old: list[tuple[int, list[tuple[int, Found]], tuple[Ints, Ints]]] = []
        for net in ripped:
            print_ = prints[net]
            assert print_ is not None
            occ[print_[1]] -= 1
            old.append((net, results[net], print_))
        for net in ripped:
            results[net] = route_net(net, True)
            fresh = footprint(net, results[net])
            occ[fresh[1]] += 1
            prints[net] = fresh
        fresh_keys = [net_key(net, results[net]) for net in ripped]
        nxt = _shift(cur, [keys[net] for net in ripped], fresh_keys)
        if nxt < cur:
            accepted = True
        elif nxt[:3] == cur[:3]:
            accepted = (nxt.soft - cur.soft) * 1024 < temp * rng.below(1024)
        else:
            accepted = False
        if accepted:
            if nxt[:4] == cur[:4]:
                stats.lateral += 1
            else:
                stats.accepts += 1
            for net, k in zip(ripped, fresh_keys, strict=True):
                keys[net] = k
                tainted.discard(net)
            better = gain(nxt, best_key)
            if nxt < best_key:
                best = list(results)
                best_key = nxt
                stats.best_step = stats.steps
            stall = 0 if better else stall + 1
            cur = nxt
        else:
            stats.refused += 1
            for net in ripped:
                fresh_print = prints[net]
                assert fresh_print is not None
                occ[fresh_print[1]] -= 1
            for net, conns, print_ in old:
                occ[print_[1]] += 1
                results[net] = conns
                prints[net] = print_
            stall += 1
        if DEBUG_KEY_CHECK:
            assert key_sum(tainted_key(net, c) for net, c in enumerate(results)) == cur
        temp = temp * p.cool // 16
        if stall >= p.stall:
            stats.end = 1
            break
    results[:] = best
    return stats


def _shift(cur: Key, old: list[Key], new: list[Key]) -> Key:
    """``cur`` with the per-net keys ``old`` replaced by ``new``, field by field."""
    delta = [sum(b[i] - a[i] for a, b in zip(old, new, strict=True)) for i in range(len(Key._fields))]
    return Key(**{name: v + d for name, v, d in zip(Key._fields, cur, delta, strict=True)})
