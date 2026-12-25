"""Python reference of the routing kernel: PathFinder negotiation, then a legal pass.

``route_grid_py`` takes C-contiguous numpy buffers and returns a stream of int64 (native byte order):

* header ``[1, iterations_run, expansions_used, overused_final, N]``;
* per net in input order ``[net, n_conn]``;
* per connection ``[to_pin, status, n, (layer, cell) * n, nearest_layer, nearest_cell]``.

``route_grid2_py`` takes 32 parameter words and the ``aux`` sections (WARM: the routes of an earlier round,
FORCE: nets the exact check refused, ZONES: where each net may not go, NET_YIELD: who gives way, REFS: what a
fast or medium net pays where its reference plane is missing or split or a layer change needs a return via;
see ``_parse_aux``) and returns format 2: the header ``[2, iterations_run, expansions_used, overused_final, N,
B, units_negotiate, units_legal, units_ripup, lns_steps, lns_accepts, lns_lateral, lns_refused, lns_end,
best_step, zone_relaxed, units_kept, 6, open, hard_count, hard_magnitude, soft, shape, tie, L, (term, net,
mult_q16) *
(L / 3), Y, net * Y]`` (the length words let later tasks append fields; ``units_kept`` is what the searches
that selective rip-up skipped spent when they last ran, 0 without zones; ``B`` is ``UNIT_WORDS``, the same
for every call of a kernel version, and grows only by words every call writes; no term is built yet, so
``L`` is 0; the yield block lists the nets that gave way in negotiation, ascending, and every call writes
its length word ``Y``), then the per-net part above unchanged.

With NET_YIELD (per net a factor in thousandths, 1000 when the section leaves it out; ``top`` the largest
factor of the call) a net's searches pay ``pres * factor // top`` for crowded cells (the yield-scaled cost:
the nets of the top factor pay ``pres`` as without the section, the others less), and a net whose factor is
below ``YIELD_KEEPS`` never gives way:

* negotiation under walls has a stop rule. Each walled net that may give way and has not counts the
  iterations in a row whose overuse its route holds on or next to (4-neighbour, same layer; every track layer
  for a via cell) a cell walled for it; any other iteration sets the count to 0. After ``YIELD_STALL``
  iterations without a smaller overused count, of the nets whose count is above ``YIELD_STALL`` the one with
  the largest factor gives way (on a tie the last in the order: the plan puts critical tiers and short nets
  first), its walls becoming prices for the rest of the call, and the stall count starts again. With no such
  net: when every
  overused cell lies on the centre line of a walled net that never gives way and no net that gave way
  holds one, negotiation stops (the legal pass settles the rest); otherwise it runs on, and stops once
  ``YIELD_STOP`` iterations at the capped present cost have gone by without a smaller overused count or a
  give-way (iterations before the cap do not count: a rising present cost may still shrink the overuse),
  unless a walled net that may give way and has not has a count in 1..``YIELD_STALL`` (it may give way in
  a few iterations);
* the rip-up rounds route the nets that never give way before the failed nets that may;
* the large-neighbourhood search serves the open net with the smaller factor first (plan order among equal
  factors), and among nets with equal shared cells rips the one with the larger factor first.

With ZONES a net is kept off the cells walled for it and pays the gap multiplier on the cells priced for it
(``maze``); a connection that cannot reach its target with the walls closed (``maze.Reach``), finds no path,
or ends on the per-search cap is searched once more with its walls as prices. The key's ``soft`` then holds
the reported zone cost per (net, zone): the inside cost (a body zone: the rule cost) on the routed moves
inside, the pad-tree cost while the net is open, the crossing cost on crossings outside the windows.
``zone_relaxed`` counts the routed connections of the output whose path enters a cell walled for its net
(0 without zones).
With REFS a net the section judges pays the search prices of ``maze.RefQ``; nothing is walled. The key's
``soft`` adds its reported cost: per run of its routed moves over gap cells the gap weight, plus F3 of the
length over them with no allowance and ``min_void`` as the denominator (the split cost of RET-PATH), plus per
judged via the cost of its cell (RET-VIA); the sum is capped at ``LIM``. A via landing on a layer without a
reference is priced, not counted: STACK-REF reports one cost per layer over every judged net.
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
units the first two stages spent, plus ``units_kept`` (what they would have spent had every net been searched
in every iteration; 0: no cap). With WARM stages 1 and 2 are skipped: the given routes are
stamped in order.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.solver.route.budget import I64_MAX, Budget
from copperlint.solver.route.grid import DIRS, NO_DIR
from copperlint.solver.route.key import LIM, Key, f3, f10, f13, f14, key_sum
from copperlint.solver.route.lns import Lns, LnsStats, run_lns
from copperlint.solver.route.maze import (
    BUDGET,
    REF_GAP,
    REF_LAYER,
    REF_VIA,
    ROUNDS_MAX,
    ROUTED,
    WINDOW_MAX,
    Found,
    Reach,
    RefCells,
    RefQ,
    Space,
    ZoneCells,
    ZoneQ,
    bit_boxes,
    search,
    window_maps,
)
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
    zone_relaxed: int = 0
    """Routed connections that enter a cell walled for their net; 0 when the call has no zones."""
    yielded: tuple[int, ...] = ()
    """Nets that gave way in negotiation (their walls were prices from then on), ascending."""
    units_kept: int = 0
    """Units the searches that selective rip-up skipped spent when they last ran (0 without zones)."""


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
_TAG_ZONES: Final = 4
_TAG_YIELD: Final = 5
_TAG_REFS: Final = 6
_TAG_CROSS: Final = 7
YIELD_MIN: Final = 250
YIELD_MAX: Final = 4000
"""Bounds of a net's yield factor in thousandths (aux tag 5)."""
YIELD_KEEPS: Final = 1000
"""A net whose factor is below this is last in the yield order: it never gives its wall away."""
YIELD_STALL: Final = 3
"""Heuristic: negotiation iterations without a smaller overused set before a walled net on it gives way."""
YIELD_STOP: Final = 2 * YIELD_STALL
"""Heuristic: negotiation iterations at the capped present cost without a smaller overused set or a give-way
after which negotiation stops, unless a walled net that may give way is still counting towards it (twice the
give-way stall; only iterations at the cap count, as before it a rising present cost may still shrink the
overuse)."""
_MAX_ZONES: Final = 16
_NEIGHBOURS: Final = ((1, 0), (-1, 0), (0, 1), (0, -1))
_MAX_FACTOR: Final = 1 << 24
_MAX_LAYERS: Final = 63
"""A pour layer is a bit of an int64 mask."""
_MAX_START: Final = 1 << 40
"""Largest start cost of an access row the kernel takes."""
PAIR_CAP: Final = 1 << 48
"""Largest cost of one (net, zone) pair in the key."""
NET_ZONE_CAP: Final = LIM
"""Largest zone part of one net's ``soft``: the key's sum over the nets stays inside int64 for any net count a
call can hold."""
UNIT_WORDS: Final = 11
"""Words of the unit / LNS block of format 2 at this kernel version."""
_Warm = list[list[tuple[int, int, tuple[int, ...]]]]


@dataclass(frozen=True, slots=True)
class _ZoneCost:
    w: int
    w_cross: int
    minimum: int
    l0: int
    limit: int
    body: bool


@dataclass(frozen=True, slots=True)
class _NetZones:
    wall_in: int
    wall_gate: int
    price_in: int
    price_gate: int
    mst: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Zones:
    cells: ZoneCells
    zone: tuple[_ZoneCost, ...]
    nets: tuple[_NetZones, ...]
    zon: tuple[int, ...] = ()
    """Per cell the zones whose outline holds its centre (``CROSS``); empty without the section."""
    fold: tuple[int, ...] = ()
    """Per zone the fold length in nm (``CROSS``); empty without the section (nothing folds)."""


def _parse_zones(body: list[int], n: int, nl: int, n_nets: int) -> _Zones | None:
    """``[n_zones, mode, zone_mult, pitch_nm, per zone (layer_mask, n_in, (start, len) * n_in, n_gate, ...,
    n_win, ..., w, w_cross, min, l0, limit, kind), per net (wall_in, wall_gate, price_in, price_gate,
    mst * n_zones)]``. The crossing masks of a zone whose crossing weight is 0 are cleared; mode 1 (cost)
    reads every wall as a price. None: malformed."""
    at = 0

    def take(count: int) -> list[int] | None:
        nonlocal at
        if at + count > len(body):
            return None
        out = body[at : at + count]
        at += count
        return out

    head = take(4)
    if head is None:
        return None
    nz, mode, mult, pitch = head
    if not 1 <= nz <= _MAX_ZONES or mode not in (1, 2) or not 0 <= mult <= _MAX_FACTOR:
        return None
    if not 1 <= pitch <= 1 << 30:
        return None
    zin, zgate, zwin = [0] * n, [0] * n, [0] * n
    lmask = [0] * nl
    zone: list[_ZoneCost] = []
    for zi in range(nz):
        bit = 1 << zi
        got = take(1)
        if got is None or got[0] < 0 or got[0] >> nl:
            return None
        for li in range(nl):
            if got[0] >> li & 1:
                lmask[li] |= bit
        for cells in (zin, zgate, zwin):
            got = take(1)
            if got is None or got[0] < 0:
                return None
            end = 0
            for _ in range(got[0]):
                run = take(2)
                if run is None:
                    return None
                start, length = run
                if start < end or length < 1 or start + length > n:
                    return None
                for c in range(start, start + length):
                    cells[c] |= bit
                end = start + length
        w = take(6)
        if w is None or any(not 0 <= v <= LIM for v in w[:5]) or w[5] not in (0, 1):
            return None
        if w[5] == 1 and w[3] < 1:
            return None
        zone.append(_ZoneCost(w[0], w[1], w[2], w[3], w[4], w[5] == 1))
    full = (1 << nz) - 1
    gate_on = sum(1 << zi for zi, c in enumerate(zone) if c.w_cross)
    nets: list[_NetZones] = []
    for _ in range(n_nets):
        m = take(4 + nz)
        if m is None or any(not 0 <= v <= full for v in m[:4]) or m[0] & m[2] or m[1] & m[3]:
            return None
        if any(not 0 <= v <= LIM for v in m[4:]):
            return None
        wall_in, wall_gate, price_in, price_gate = m[0], m[1] & gate_on, m[2], m[3] & gate_on
        if mode == 1:
            wall_in, wall_gate, price_in, price_gate = 0, 0, price_in | wall_in, price_gate | wall_gate
        nets.append(_NetZones(wall_in, wall_gate, price_in, price_gate, tuple(m[4:])))
    if at != len(body):
        return None
    return _Zones(ZoneCells(zin, zgate, zwin, lmask, mult, pitch), tuple(zone), tuple(nets))


def _parse_cross(body: list[int], n: int, zones: _Zones | None) -> _Zones | None:
    """``[per zone of the ZONES section (fold_nm, n_on, (start, len) * n_on)]``: per zone the length below
    which a run between two places on the outline folds, and the cells the count reads as on its outline
    (a cell of the interior among them counts as on the outline, not inside). Needs the ZONES section. None:
    malformed."""
    if zones is None:
        return None
    zon = [0] * n
    fold: list[int] = []
    at = 0
    for zi in range(len(zones.zone)):
        if at + 2 > len(body):
            return None
        f, count = body[at], body[at + 1]
        at += 2
        if not 0 <= f <= LIM or count < 0 or at + 2 * count > len(body):
            return None
        end = 0
        for _ in range(count):
            start, length = body[at], body[at + 1]
            at += 2
            if start < end or length < 1 or start + length > n:
                return None
            for c in range(start, start + length):
                zon[c] |= 1 << zi
            end = start + length
        fold.append(f)
    if at != len(body):
        return None
    return replace(zones, zon=tuple(zon), fold=tuple(fold))


def _bits(m: int) -> list[int]:
    return [zi for zi in range(_MAX_ZONES) if m >> zi & 1]


def _parse_yields(body: list[int], n_nets: int) -> list[int] | None:
    """``[(net, yield_permille) ...]``, nets strictly ascending, factors in ``YIELD_MIN..YIELD_MAX`` and not
    1000 (a net left out has 1000). None: malformed."""
    if len(body) % 2:
        return None
    out = [1000] * n_nets
    last = -1
    for net, v in zip(body[::2], body[1::2], strict=True):
        if net <= last or net >= n_nets or not YIELD_MIN <= v <= YIELD_MAX or v == 1000:
            return None
        out[net] = v
        last = net
    return out


@dataclass(frozen=True, slots=True)
class _Refs:
    cells: RefCells
    nets: tuple[int, ...]


def _parse_refs(body: list[int], n: int, nl: int, n_nets: int) -> _Refs | None:
    """``[pitch_nm, gap_w, min_void_nm, gap_mult, gap_entry, escape_nm, n_runs, (start, len) * n_runs,
    n_islands, (start, len, id) * n_islands, entry * nl, vpair * nl, via_unit, n_field, field * n_field,
    mask * n_nets]``. Runs cover the flat state index ``layer * n + cell``, ascending, disjoint, ``len >= 1``,
    island ids ``1..2^31``; ``vpair`` is symmetric without a layer's own bit;
    ``n_field`` is ``n`` exactly when some pair is judged, else 0; a net's gap bit needs a gap cell, its layer
    bit a priced layer, its via bit the field. None: malformed."""
    at = 0

    def take(count: int) -> list[int] | None:
        nonlocal at
        if count < 0 or at + count > len(body):
            return None
        out = body[at : at + count]
        at += count
        return out

    head = take(7)
    if head is None:
        return None
    pitch, gap_w, min_void, gap_mult, gap_entry, escape, runs = head
    if not 1 <= pitch <= 1 << 30 or not 0 <= gap_w <= LIM or not 1 <= min_void <= LIM:
        return None
    if not 0 <= gap_mult <= _MAX_FACTOR or not 0 <= gap_entry <= _MAX_FACTOR or not 0 <= escape <= LIM:
        return None
    if runs < 0:
        return None
    gap = bytearray(nl * n)
    end = 0
    for _ in range(runs):
        run = take(2)
        if run is None:
            return None
        start, length = run
        if start < end or length < 1 or start + length > nl * n:
            return None
        gap[start : start + length] = b"\x01" * length
        end = start + length
    count = take(1)
    if count is None or count[0] < 0:
        return None
    island = [0] * (nl * n)
    end = 0
    for _ in range(count[0]):
        row = take(3)
        if row is None:
            return None
        start, length, ident = row
        if start < end or length < 1 or start + length > nl * n or not 1 <= ident <= 1 << 31:
            return None
        island[start : start + length] = [ident] * length
        end = start + length
    entry = take(nl)
    vpair = take(nl)
    if entry is None or vpair is None or any(not 0 <= v <= _MAX_FACTOR for v in entry):
        return None
    if any(v < 0 or v >> nl or v >> li & 1 for li, v in enumerate(vpair)):
        return None
    if any((vpair[a] >> b & 1) != (vpair[b] >> a & 1) for a in range(nl) for b in range(nl)):
        return None
    tail = take(2)
    if tail is None:
        return None
    via_unit, n_field = tail
    judged = any(vpair)
    if not 0 <= via_unit <= _MAX_FACTOR or n_field != (n if judged else 0):
        return None
    field = take(n_field)
    if field is None or any(not 0 <= v <= LIM for v in field):
        return None
    masks = take(n_nets)
    if masks is None or at != len(body):
        return None
    for m in masks:
        if not 0 <= m <= 7:
            return None
        if (m & REF_GAP and not runs) or (m & REF_LAYER and not any(entry)) or (m & REF_VIA and not judged):
            return None
    cells = RefCells(
        n, pitch, gap_w, min_void, gap_mult, gap_entry, escape, bytes(gap), tuple(island), tuple(entry),
        tuple(vpair), via_unit, tuple(field),
    )  # fmt: skip
    return _Refs(cells, tuple(masks))


def _parse_aux(
    aux: Ints, nx: int, n: int, nl: int, net_ptr: list[int], net_meta: list[list[int]]
) -> tuple[_Warm | None, list[int], _Zones | None, list[int] | None, _Refs | None] | None:
    """The sections ``[tag, len, payload]`` of ``aux`` (tags strictly ascending, none unknown).

    WARM: per net ``[net, n_conn, per conn: pin, status, n, (layer, cell) * n]``, the routes of an earlier
    round (every step a unit move on one layer or a via on one cell). FORCE: ascending net indices. ZONES:
    see ``_parse_zones``. NET_YIELD: see ``_parse_yields``. REFS: see ``_parse_refs``. CROSS: see
    ``_parse_cross`` (after ZONES). None: malformed."""
    data: list[int] = aux.tolist()
    n_nets = len(net_meta)
    warm: _Warm | None = None
    force: list[int] = []
    zones: _Zones | None = None
    yields: list[int] | None = None
    refs: _Refs | None = None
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
        elif tag == _TAG_ZONES:
            zones = _parse_zones(body, n, nl, n_nets)
            if zones is None:
                return None
            z = zones.cells
            boxes = bit_boxes([a | b for a, b in zip(z.zin, z.zgate, strict=True)], nx, len(zones.zone))
            zones = replace(zones, cells=replace(z, box=boxes))
        elif tag == _TAG_YIELD:
            yields = _parse_yields(body, n_nets)
            if yields is None:
                return None
        elif tag == _TAG_REFS:
            refs = _parse_refs(body, n, nl, n_nets)
            if refs is None:
                return None
            r = refs.cells
            cover = [any(r.gap[li * n + c] for li in range(nl)) for c in range(n)]
            refs = replace(refs, cells=replace(r, gap_box=bit_boxes([int(v) for v in cover], nx, 1)[0]))
        elif tag == _TAG_CROSS:
            zones = _parse_cross(body, n, zones)
            if zones is None:
                return None
        else:
            return None
        at = end
    return warm, force, zones, yields, refs


def _encode(o: _Outcome, v2: bool) -> bytearray:
    n_nets = len(o.results)
    if v2:
        out = [
            2,
            o.iterations_run,
            o.used_total,
            o.overused,
            n_nets,
            UNIT_WORDS,
            *o.units,
            o.lns.steps,
            o.lns.accepts,
            o.lns.lateral,
            o.lns.refused,
            o.lns.end,
            o.lns.best_step,
            o.zone_relaxed,
            o.units_kept,
            6,
            *o.key,
            0,  # the term-state block: no term is built yet
            len(o.yielded),  # the yield block: the nets that gave way
            *o.yielded,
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


def _ascending(v: list[int], top: int) -> bool:
    """``v`` is not empty, ascending, and within ``0..=top`` (a pointer array)."""
    return bool(v) and v[0] >= 0 and v[-1] <= top and all(a <= b for a, b in zip(v, v[1:], strict=False))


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
    """The search; ``params`` has the 32 words (the extra ones already checked). None for what the native
    kernel declines (its ``valid`` and ``params``): shapes, indices, an order that is not a permutation, and
    cost words, layer multipliers and start costs out of range (the search would not settle on a negative
    cost)."""
    n = nx * ny
    n_nets = net_meta.shape[0]
    n_pins = pin_ptr.shape[0] - 1
    if (
        nk < 1
        or nk > _MAX_CLASSES
        or not 1 <= nl <= _MAX_LAYERS
        or n < 1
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
        or n_pins < 0
    ):
        return None
    factors = [int(params[i]) for i in (0, 1, 2, 3, 4, 5, 6, 7, 12, 13)] + [int(v) for v in layer_mult]
    if any(not 0 <= v <= _MAX_FACTOR for v in factors):
        return None
    if not _ascending(pin_ptr.tolist(), access.shape[0]) or not _ascending(net_ptr.tolist(), n_pins):
        return None
    if n_nets and (
        int(order.min()) < 0
        or int(order.max()) >= n_nets
        or len(set(order.tolist())) != n_nets
        or int(net_meta[:, 0].min()) < 0
        or int(net_meta[:, 0].max()) >= nk
    ):
        return None
    if access.shape[0] and (
        int(access[:, 0].min()) < 0
        or int(access[:, 0].max()) >= nl
        or int(access[:, 1].min()) < 0
        or int(access[:, 1].max()) >= n
        or int(access[:, 2].min()) < 0
        or int(access[:, 2].max()) > _MAX_START
    ):
        return None
    spans = stencil_idx.reshape(-1, 2)
    # summed in Python ints: a numpy int64 sum would wrap round and pass
    if spans.shape[0] and (
        int(spans.min()) < 0 or max(a + b for a, b in spans.tolist()) > stencil_off.shape[0]
    ):
        return None

    parsed = _parse_aux(aux, nx, n, nl, net_ptr.tolist(), net_meta.tolist())
    if parsed is None:
        return None
    warm, force, zones, yields, refs = parsed

    orth, diag, bend45, bend90, via, pres0, growth, hist_add = (int(v) for v in params[:8])
    if zones is not None:
        walled = [(int(net_meta[i, 0]), nzs.wall_gate) for i, nzs in enumerate(zones.nets)]
        mults = [int(v) for v in layer_mult]
        cells = window_maps(zones.cells, len(zones.zone), walled, blk, nk, nx, ny, orth, diag, mults)
        zones = replace(zones, cells=cells)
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

    # per net with a wall: its own access states, which its walls never close
    queries: list[ZoneQ | None] = [None] * n_nets
    if zones is not None:
        for net, nzs in enumerate(zones.nets):
            own: frozenset[int] = frozenset()
            if nzs.wall_in | nzs.wall_gate:
                lo, hi = ptr[nptr[net]], ptr[nptr[net + 1]]
                own = frozenset(layer * n + cell for layer, cell, _g0 in rows[lo:hi])
            queries[net] = ZoneQ(zones.cells, nzs.wall_in, nzs.wall_gate, nzs.price_in, nzs.price_gate, own)

    ref_q: list[RefQ | None] = [None] * n_nets
    if refs is not None:
        ref_q = [RefQ(refs.cells, m) if m else None for m in refs.nets]

    def offsets(family: int, a: int, b: int, d: int) -> Ints:
        start, count = sidx[family][a][b][d]
        return off[start : start + count]

    def next_stage(permille: int) -> None:
        nonlocal stage
        budget.give_back(stage)
        stage = budget.split(permille)

    lifted: set[int] = set()
    """Nets that gave way in negotiation: their walls are prices for the rest of the call."""
    capped_at: set[int] = set()
    """Pins whose connection's walled search with occupancy as a cost (negotiation, the LNS's wished routes)
    ended on its cap in this call: their later searches go straight to the relaxed retry."""
    top = max(yields, default=1000) if yields is not None else 1000

    def route_net(net: int, legal: bool) -> list[_Conn]:
        pres = space.pres
        if yields is not None:
            space.pres = pres * yields[net] // top  # the net's own present-cost factor
        try:
            return _route_net(net, legal)
        finally:
            space.pres = pres

    def _route_net(net: int, legal: bool) -> list[_Conn]:
        nonlocal used_total
        k, owner, pour = meta[net][0], meta[net][1], meta[net][2]
        pins = range(nptr[net], nptr[net + 1])
        halo = [(int(dx), int(dy)) for dx, dy in offsets(VV, k, k, NO_DIR) if dx or dy]
        via_block: set[int] = set()
        tree: dict[int, int] = {}
        out: list[_Conn] = []
        if not pour and len(pins):
            tree = pin_access(pins[0])
        zq = queries[net]
        if zq is not None and net in lifted:
            zq = zq.relaxed()
        # a trace net with walls: one flood under them tells each connection whether a target is reachable
        flood = Reach(space, k, owner, legal, zq) if zq is not None and zq.has_walls() and not pour else None
        for p in pins if pour else pins[1:]:
            goal = pin_access(p)
            sources, targets = (goal, {}) if pour else (tree, goal)
            reach = flood is None or not sources or not targets or flood.reaches(sources, targets)
            # a connection whose walled search ended on its cap earlier in the call skips it (heuristic:
            # history and the present cost only rise over the iterations, so it would most likely end there
            # again)
            skip = not legal and flood is not None and p in capped_at
            found = search(
                space,
                k,
                owner,
                sources,
                targets,
                pour,
                via_block,
                legal,
                stage.left(),
                zq,
                reach and not skip,
                ref_q[net],
            )
            if skip and reach:
                found = replace(found, capped=True)
            if not legal and found.capped:
                capped_at.add(p)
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

    def touches(net: int, c: int) -> bool:
        """The cell ``c`` (layer * n + cell, the via plane for a via) or a 4-neighbour on its layer (every
        track layer for a via) is walled for ``net``."""
        zq = queries[net]
        assert zq is not None
        layer, cell = divmod(c, n)
        y0, x0 = divmod(cell, nx)
        near = [cell] + [
            (y0 + dy) * nx + x0 + dx for dx, dy in _NEIGHBOURS if 0 <= x0 + dx < nx and 0 <= y0 + dy < ny
        ]
        return any(
            zq.walled(li, c2, li * n + c2) for li in (range(nl) if layer == nl else (layer,)) for c2 in near
        )

    # per net, the iterations in a row whose overuse its route holds on or next to its wall (walled nets that
    # may give way and have not; 0 for every other net)
    near_wall = [0] * n_nets

    def count_near_wall(over: set[int], y: list[int]) -> None:
        assert zones is not None
        for net in range(n_nets):
            nzs = zones.nets[net]
            mine = prints[net]
            if not nzs.wall_in | nzs.wall_gate or mine is None or net in lifted or y[net] < YIELD_KEEPS:
                near_wall[net] = 0
                continue
            held = (c for c in (int(v) % per_class for v in mine[0]) if c in over)
            near_wall[net] = near_wall[net] + 1 if any(touches(net, c) for c in held) else 0

    def give_way(over: set[int], y: list[int]) -> bool | None:
        """See the module docstring (the stop rule): True, a net gave way; False, negotiation stops; None,
        it runs on (until the stall stop: ``YIELD_STOP`` iterations at the capped present cost)."""
        if zones is None:
            return None
        moving = False
        covered: set[int] = set()
        pick = -1
        for net in ordered:
            nzs = zones.nets[net]
            mine = prints[net]
            if not nzs.wall_in | nzs.wall_gate or mine is None:
                continue
            held = [c for c in (int(v) % per_class for v in mine[0]) if c in over]
            if not held:
                continue
            if net in lifted:
                moving = True
                continue
            if y[net] < YIELD_KEEPS:
                covered.update(held)
                continue
            if (pick < 0 or y[net] >= y[pick]) and near_wall[net] > YIELD_STALL:
                pick = net
        if pick >= 0:
            lifted.add(pick)
            return True
        return False if not moving and len(covered) == len(over) else None

    iterations_run = 0
    overused = 0
    units_kept = 0
    """What the searches selective rip-up skipped spent when they last ran: the LNS cap counts them, so the
    cap is the one a full rip-up would give."""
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
        # with NET_YIELD: the smallest overused count so far, the iterations since it (or since the last
        # give-way), and those of them run at the capped present cost
        least, stall, at_cap = -1, 0, 0
        # with ZONES, selective rip-up (``keeps``): per net the search count at its last search (0: none yet)
        # and whether it had given way then; per search that freed cells, its count and their box
        selective = zones is not None
        searches = 0
        searched_at = [0] * n_nets
        lifted_at = [False] * n_nets
        freed: list[tuple[int, tuple[int, int, int, int]]] = []

        def keeps(net: int) -> bool:
            """The net keeps its route without a search (the kernel's ``Router::keeps``): searched before,
            every connection routed and none by a relaxed retry that a walled search's cap set off (that net
            is searched again), not given way since, no cell of its centre lines under another net's halo
            now, and no later search freed a cell inside the union of its connections' search boxes."""
            mine = prints[net]
            if mine is None or not searched_at[net] or (net in lifted) != lifted_at[net]:
                return False
            if any(found.status != ROUTED or found.capped for _pin, found in results[net]):
                return False
            boxes = [found.bounds for _pin, found in results[net]]
            if boxes:
                a = (
                    min(b[0] for b in boxes),
                    max(b[1] for b in boxes),
                    min(b[2] for b in boxes),
                    max(b[3] for b in boxes),
                )
                for when, b in reversed(freed):
                    if when <= searched_at[net]:
                        break
                    if b[0] <= a[1] and a[0] <= b[1] and b[2] <= a[3] and a[2] <= b[3]:
                        return False
            cells, stamp = mine
            others = occ[cells].astype(np.int64) - np.isin(cells, stamp, assume_unique=True)  # pyright: ignore[reportUnknownMemberType]
            return not bool((others > 0).any())

        for it in range(1, iterations + 1):
            iterations_run = it
            stopped = False
            for net in ordered:
                if stop_negotiate and stage.exhausted():
                    stopped = True
                    break
                if selective and keeps(net):
                    units_kept += sum(found.used for _pin, found in results[net])
                    continue
                old = prints[net]
                if old is not None:
                    occ[old[1]] -= 1
                before = results[net]
                searches += 1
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
                if selective:
                    if old is not None:
                        gone = np.setdiff1d(old[1], fresh[1], assume_unique=True) % n  # pyright: ignore[reportUnknownMemberType]
                        if gone.size:
                            gx, gy = gone % nx, gone // nx
                            box = (int(gx.min()), int(gx.max()), int(gy.min()), int(gy.max()))
                            freed.append((searches, box))
                    searched_at[net], lifted_at[net] = searches, net in lifted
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
            if yields is not None and zones is not None:
                if least < 0 or overused < least:
                    least, stall, at_cap = overused, 0, 0
                else:
                    stall += 1
                    if space.pres >= pres_cap:
                        at_cap += 1
                count_near_wall(over, yields)
                if stall >= YIELD_STALL:
                    gave = give_way(over, yields)
                    if gave is True:
                        least, stall, at_cap = overused, 0, 0
                    elif gave is False:
                        break
                    # the stall stop: not while a walled net that may give way is counting towards it
                    # (``count_near_wall`` counts only those)
                    elif at_cap >= YIELD_STOP and not any(0 < k <= YIELD_STALL for k in near_wall):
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

    def net_key(net: int, conns: list[_Conn]) -> Key:
        return _net_key(conns, nx, n, orth, diag, via, zones, net, refs)

    def open_of(net: int) -> bool:
        return any(found.status != ROUTED for _pin, found in results[net])

    order_now = ordered
    next_stage(share_legal)
    if warm is None:
        legal_pass(order_now, set())
    units_legal = stage.used
    next_stage(share_ripup)
    # an unlimited run still bounds the LNS: params[29] / 1000 of what stages 1 and 2 spent, the searches that
    # selective rip-up skipped counted as if they had run
    base = min(units_negotiate + units_kept + units_legal, I64_MAX)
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
            yields,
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
            order_now = ripup_order(order_now, failed_set, yields)
            legal_pass(order_now, failed_set)
            open_count = sum(found.status != ROUTED for net in range(n_nets) for _pin, found in results[net])
            if open_count >= best[0]:
                break  # a round that gains nothing ends the rounds: later ones cost as much
            best = (open_count, list(results))
        results = best[1]

    relaxed = 0
    if zones is not None:
        for net, conns in enumerate(results):
            zq = queries[net]
            if zq is None or not zq.has_walls():
                continue
            for _pin, found in conns:
                if found.status == ROUTED and any(zq.walled(s // n, s % n, s) for s in found.path[1:]):
                    relaxed += 1
    return _Outcome(
        iterations_run,
        used_total,
        overused,
        (units_negotiate, units_legal, stage.used),
        key_sum(net_key(net, conns) for net, conns in enumerate(results)),
        results,
        n,
        lns,
        relaxed,
        tuple(sorted(lifted)),
        min(units_kept, I64_MAX),
    )


def ripup_order(order: Sequence[int], failed: Collection[int], yields: Sequence[int] | None) -> list[int]:
    """The order of a rip-up round: the failed nets first, the rest after them, each in the old order; with
    yield factors the nets that never give way (below ``YIELD_KEEPS``) come before every net that may."""
    return sorted(
        order, key=lambda net: (yields is not None and yields[net] >= YIELD_KEEPS, net not in failed)
    )


def _net_key(
    conns: list[_Conn],
    nx: int,
    n: int,
    orth: int,
    diag: int,
    via: int,
    zones: _Zones | None = None,
    net: int = 0,
    refs: _Refs | None = None,
) -> Key:
    """The key of one net: its open connections, the reported zone and reference cost in ``soft``
    (``_zone_soft``, ``_ref_soft``) and the tie-break (its base step costs); no HARD or shape terms yet."""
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
    soft = 0 if zones is None else _zone_soft(zones, net, conns, nx, n, orth, diag)
    if refs is not None:
        soft += _ref_soft(refs, net, conns, nx, n, orth, diag)
    return Key(open=opened, soft=soft, tie=tie)


def _ref_soft(refs: _Refs, net: int, conns: list[_Conn], nx: int, n: int, orth: int, diag: int) -> int:
    """The reference part of a net's ``soft``: RET-PATH's cost of each run of a routed path over gap
    cells, plus per judged via the cost of its cell (RET-VIA); capped at ``LIM``. A run ends at the path's
    ends and at its vias. A run between two cells of one island, or one that reaches an end, is a void:
    ``w * len / min_void`` from ``min_void`` on, else 0; between two islands a split or slot:
    ``w + w * len / min_void``. ``len`` counts the gap steps whose cell lies beyond ``escape`` of the path's
    ends and vias; a run with none costs 0."""
    m = refs.nets[net]
    if not m:
        return 0
    r = refs.cells

    def close(steps: int, void: bool) -> int:
        if steps == 0:
            return 0
        length = f10([steps], r.pitch)
        if length is None:
            return LIM
        part = f3(r.gap_w, length, 0, r.min_void)
        part = LIM if part is None else part
        if void:
            return part if length >= r.min_void else 0
        return r.gap_w + part

    total = 0
    gap_on = bool(m & REF_GAP)
    e2 = r.escape * r.escape
    for _pin, found in conns:
        path = found.path
        if not path:
            continue
        stops = [path[0] % n, path[-1] % n]
        stops += [a % n for a, b in zip(path, path[1:], strict=False) if a // n != b // n]

        def near(c: int) -> bool:
            return any(
                ((c % nx - t % nx) * r.pitch) ** 2 + ((c // nx - t // nx) * r.pitch) ** 2 <= e2
                for t in stops  # noqa: B023
            )

        run: list[int] | None = [0, 0] if gap_on and r.gap[path[0]] else None  # island before, counted steps
        for a, b in zip(path, path[1:], strict=False):
            if a // n != b // n:
                if run is not None:
                    total += close(run[1], True)
                    run = None
                if gap_on and r.gap[b]:
                    run = [0, 0]
                if m & REF_VIA and r.vpair[a // n] >> (b // n) & 1:
                    total += r.field[a % n]
            elif gap_on and r.gap[b]:
                ca, cb = a % n, b % n
                step = diag if ca % nx != cb % nx and ca // nx != cb // nx else orth
                if run is None:
                    run = [r.island[a], 0]
                if not near(cb):
                    run[1] += step
            elif run is not None:
                before, after = run[0], r.island[b]
                total += close(run[1], before == 0 or after == 0 or before == after)
                run = None
        if run is not None:
            total += close(run[1], True)
    return min(total, LIM)


def _crossings(
    zones: _Zones, zi: int, paths: Sequence[Sequence[int]], nx: int, n: int, orth: int, diag: int
) -> int:
    """The crossing count of one net's routed ``paths`` on zone ``zi``: the places where its copper
    crosses the zone's outline outside its windows, as the crossing rule reads copper (all paths as one).

    Each cell is on the outline (``CROSS``), inside (the zone's interior) or outside. A *run* is the net's
    copper on one side that hangs together: states (layer and cell) joined by its track moves between two
    cells of that side and by its vias. A *place* is where runs meet: the cells on the outline joined by its
    moves between two such cells (whatever the layer: the rule drops the layer), or one move from an inside
    cell to an outside cell (the same two cells on another layer are the same place). A run touches a place
    once per move that leads into it. A run shorter than the zone's fold length (its moves between the pairs
    of cells it joins, each pair once, in nm) is no excursion: with two touches or more its places are one,
    and it marks none (a short run with one touch is a path end, which may go on as a pad stub the rule
    reads with it). Every other run marks the places it touches with its side. A place is counted when it is
    marked from both sides and no cell of it, of a run folded into it, or at the other end of a move into it
    lies in the zone's uncounted cells, no short run that touches it shares a cell with another short run
    (two layers of one cell without a via: the rule reads the two as one run when both have a track end
    there), and the net does not cross the outline on both diagonals of one block of cells there (the two may
    meet it at one point). Moves on a layer without the zone are left out.

    Never above the rule's count on the same copper: a run here is part of one run of the rule, at most as
    long and with at least as many touches, so what the rule folds is folded here or not counted; a run that
    marks here marks in the rule; and two places the count joins are joined by the rule or lie on one run
    that marks both there, so a place counted here holds a place the rule marks from both sides."""
    z = zones.cells
    bit = 1 << zi
    fold = zones.fold[zi] if zones.fold else 0
    zon = zones.zon

    def cls(c: int) -> int:
        if zon and zon[c] & bit:
            return 0
        return 1 if z.zin[c] & bit else -1

    parent: dict[int, int] = {}
    """Union-find over the elements: a cell on the outline ``c``, a state off it ``n + s``, and from
    ``base`` on the moves from an inside to an outside cell."""

    def find(k: int) -> int:
        root = parent.setdefault(k, k)
        while root != parent[root]:
            root = parent[root]
        while parent[k] != root:
            parent[k], k = root, parent[k]
        return root

    def join(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    def node(s: int) -> int:
        c = s % n
        return c if cls(c) == 0 else n + s

    states = len(z.lmask) * n
    base = n + states
    moves: set[tuple[int, int]] = set()
    for path in paths:
        for a, b in zip(path, path[1:], strict=False):
            if not z.lmask[a // n] & bit or not z.lmask[b // n] & bit:
                continue
            if a // n != b // n:
                join(node(a), node(b))  # a via: one cell, one side
            else:
                moves.add((a, b) if a < b else (b, a))
    steps: set[tuple[int, int, int]] = set()
    """(a state of the run, cell, cell) per move inside a run; the run's root replaces the state below."""
    touch: list[tuple[int, int]] = []
    """(a state of the run, place) per move from a run into a place."""
    wins: dict[int, int] = {}
    """Per element, whether a cell that counts for it is an uncounted cell (joined below)."""

    def win(k: int, c: int) -> None:
        find(k)
        if z.zwin[c] & bit:
            wins[k] = 1

    blocks: dict[int, int] = {}
    """Per block of four cells (its lowest cell), the first place of a diagonal move across the outline."""

    for a, b in sorted(moves):
        ca, cb = a % n, b % n
        ka, kb = cls(ca), cls(cb)
        if ka == kb:
            join(node(a), node(b))
            if ka:
                steps.add((n + a, min(ca, cb), max(ca, cb)))
        elif ka == 0 or kb == 0:
            run, place = (n + b, ca) if ka == 0 else (n + a, cb)
            touch.append((run, place))
            win(place, ca)
            win(place, cb)
            find(run)
        else:
            place = base + min(ca, cb) * n + max(ca, cb)
            touch += [(n + a, place), (n + b, place)]
            win(place, ca)
            win(place, cb)
            find(n + a)
            find(n + b)
            if ca % nx != cb % nx and ca // nx != cb // nx:
                # the two diagonals of one block of cells may cross the outline at one point (the block's
                # centre), which the rule reads as one place: a net that crosses on both is not counted there
                block = min(ca % nx, cb % nx) + nx * min(ca // nx, cb // nx)
                other = blocks.setdefault(block, place)
                if other != place:
                    wins[other] = wins[place] = 1
    for k in list(parent):
        if k < base:
            win(k, k if k < n else (k - n) % n)
    length: dict[int, int] = {}
    for run, ca, cb in sorted({(find(run), ca, cb) for run, ca, cb in steps}):
        length[run] = length.get(run, 0) + (diag if ca % nx != cb % nx and ca // nx != cb // nx else orth)
    won: dict[int, int] = {}
    for k, v in sorted(wins.items()):
        won[find(k)] = v
    places: dict[int, list[int]] = {}
    for run, place in touch:
        places.setdefault(find(run), []).append(place)

    def short(run: int) -> bool:
        x = f10([length.get(run, 0)], z.pitch)
        return x is not None and x < fold

    # two short runs over one cell (on two layers, no via): the rule reads them as one run when both have a
    # track end there, which the count does not know, so the places they touch are not counted
    over: dict[int, int] = {}
    for k in sorted(parent):
        if n <= k < base and find(k) in places and short(find(k)):
            other = over.setdefault((k - n) % n, find(k))
            if other != find(k):
                for run in (other, find(k)):
                    wins[places[run][0]] = 1
                    for place in places[run][1:]:
                        wins[place] = 1
    marks: list[tuple[int, int]] = []
    for run, held in sorted(places.items()):
        if short(run):
            if len(held) > 1:
                for place in held[1:]:
                    join(held[0], place)
                if won.get(run):
                    wins[held[0]] = 1
            continue
        side = 1 if cls((run - n) % n) > 0 else 2
        marks += [(place, side) for place in held]
    seen: dict[int, int] = {}
    for place, side in marks:
        root = find(place)
        seen[root] = seen.get(root, 0) | side
    closed = {find(k) for k, v in wins.items() if v and (k < n or k >= base)}
    return sum(1 for root, m in seen.items() if m == 3 and root not in closed)


def _zone_soft(zones: _Zones, net: int, conns: list[_Conn], nx: int, n: int, orth: int, diag: int) -> int:
    """The zone part of a net's ``soft``: per zone the net is foreign to, the inside cost (a body zone: the
    rule cost) on its routed moves into the zone's interior, or its pad-tree cost while a connection is open;
    per zone it crosses, the crossing cost on the places where its routed paths, read as one copper, cross the
    outline outside the windows (nothing while open). Each pair is capped at ``PAIR_CAP``, the net's sum at
    ``NET_ZONE_CAP``."""
    m = zones.nets[net]
    foreign, crossing = m.wall_in | m.price_in, m.wall_gate | m.price_gate
    if not foreign | crossing:
        return 0
    if any(found.status != ROUTED for _pin, found in conns):
        return min(sum(m.mst[zi] for zi in _bits(foreign)), NET_ZONE_CAP)
    z = zones.cells
    inside = [0] * _MAX_ZONES
    cross = [0] * _MAX_ZONES
    for _pin, found in conns:
        for a, b in zip(found.path, found.path[1:], strict=False):
            if a // n != b // n:
                continue
            lm, ca, cb = z.lmask[a // n], a % n, b % n
            step = diag if ca % nx != cb % nx and ca // nx != cb // nx else orth
            for zi in _bits(z.zin[cb] & foreign & lm):
                inside[zi] += step
    for zi in _bits(crossing):
        cross[zi] = _crossings(zones, zi, [found.path for _pin, found in conns], nx, n, orth, diag)
    soft = 0
    for zi in _bits(foreign):
        c = zones.zone[zi]
        x = f10([inside[zi]], z.pitch)
        cost = None
        if x is not None:
            cost = f3(c.w, x, c.minimum, c.l0) if c.body else f13(c.w, x, c.minimum, c.l0)
        soft += min(PAIR_CAP if cost is None else cost, PAIR_CAP)
    for zi in _bits(crossing):
        c = zones.zone[zi]
        cost = f14(c.w_cross, cross[zi], c.limit)
        soft += min(PAIR_CAP if cost is None else cost, PAIR_CAP)
    return min(soft, NET_ZONE_CAP)
