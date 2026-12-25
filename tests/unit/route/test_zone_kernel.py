"""The ``ZONES`` section of the routing kernel: parse, walls, prices, the
relaxed retry, the zone cost in the key, the relaxed count and the unit block. Each case runs on the Python
reference and, when it is built, on the native kernel, with the same expected words."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from copperlint import _native
from copperlint.solver.route import maze
from copperlint.solver.route.grid import DIRS
from copperlint.solver.route.maze import NO_PATH, ROUTED, Space, ZoneCells, ZoneQ
from copperlint.solver.route.negotiate import YIELD_STALL, YIELD_STOP, route_grid2_py
from copperlint.solver.route.obstacles import BLOCKED

PARAMS = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, 30, 2_000_000, 0, 0, 1_000_000, 1_000_000, 0, 0]
V2 = [2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
PART = [65536, 0, 0, 1_000_000, 0, 0]
"""Partition cost words: weight 1.0, nothing allowed inside, length scale 1 mm, no crossing rule."""

Kernel = Callable[..., Any]


def _native_call(*args: Any) -> Any:
    return _native.NATIVE.route_grid2(*args)


KERNELS: list[Any] = [pytest.param(route_grid2_py, id="python")]
if _native.NATIVE is not None:
    KERNELS.append(pytest.param(_native_call, id="native"))


def board(
    nx: int, ny: int, nl: int, nets: list[tuple[int, int]], params: list[int] | None = None
) -> list[Any]:
    """Two-pin nets on layer 0 of a free grid, one class; a track move covers its start and next cell (the
    kernel's own test board)."""
    off: list[int] = []
    idx = np.zeros((4, 1, 1, 9, 2), dtype=np.int64)
    for d, (dx, dy) in enumerate(DIRS):
        idx[0, 0, 0, d] = (len(off) // 2, 2)
        off += [0, 0, dx, dy]
    rows = [(0, c, 0) for pair in nets for c in pair]
    return [
        nx,
        ny,
        nl,
        1,
        np.zeros((1, nl, ny, nx), dtype=np.uint32),
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.arange(2 * len(nets) + 1, dtype=np.int64),
        np.arange(0, 2 * len(nets) + 1, 2, dtype=np.int64),
        np.array([(0, i + 1, 0, 0) for i in range(len(nets))], dtype=np.int64).reshape(-1, 4),
        np.arange(len(nets), dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array((params or PARAMS) + V2, dtype=np.int64),
    ]


def zone_section(
    mode: int,
    inside: list[tuple[int, int]],
    gate: list[tuple[int, int]],
    cost: list[int],
    nets: list[list[int]],
) -> list[int]:
    """One zone on layer 0: mode, interior and gate runs, cost words; per net four masks and a pad-tree
    cost."""
    body = [1, mode, 8000, 100_000, 1]
    for runs in (inside, gate, []):
        body.append(len(runs))
        for a, length in runs:
            body += [a, length]
    body += cost
    for row in nets:
        body += row
    return [4, len(body), *body]


def call(kernel: Kernel, args: list[Any], aux: list[int]) -> list[int] | None:
    out = kernel(*args, np.array(aux, dtype=np.int64))
    return None if out is None else np.frombuffer(out, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]


def key_of(w: list[int]) -> tuple[int, list[int], int]:
    """The unit block length, the key and the start of the per-net part (past the term and yield blocks)."""
    at = 6 + w[5]
    end = at + 7
    end += 1 + w[end]  # term states
    end += 1 + w[end]  # nets that gave way
    return w[5], w[at + 1 : at + 7], end


def yielded(w: list[int]) -> list[int]:
    """The nets that gave way (the yield block of the header)."""
    at = 6 + w[5] + 7
    at += 1 + w[at]
    return w[at + 1 : at + 1 + w[at]]


def conns(w: list[int]) -> list[tuple[int, list[int]]]:
    _, _, at = key_of(w)
    got: list[tuple[int, list[int]]] = []
    for _ in range(w[4]):
        count = w[at + 1]
        at += 2
        for _ in range(count):
            status, n = w[at + 1], w[at + 2]
            got.append((status, w[at + 3 : at + 3 + 2 * n][1::2]))
            at += 5 + 2 * n
    return got


ROW = [(14, 20)]
"""A net along row 2 of a 7 x 5 grid."""
COLUMN = [(y * 7 + 3, 1) for y in range(5)]
OPEN_COLUMN = COLUMN[:4]
"""Column 3 without its last row: the way round is row 4."""


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_zone_section_is_read_or_declined(kernel: Kernel) -> None:
    args = board(7, 5, 1, ROW)
    ok = zone_section(2, [(3, 1), (10, 1)], [], PART, [[1, 0, 0, 0, 0]])
    assert call(kernel, args, ok) is not None
    net = len(ok) - 5

    def bad(at: int, value: int) -> bool:
        aux = list(ok)
        aux[at] = value
        return call(kernel, args, aux) is None

    assert bad(2, 0), "no zone"
    assert bad(2, 17), "more than 16 zones"
    assert bad(3, 3), "mode"
    assert bad(5, 0), "pitch"
    assert bad(6, 2), "a layer the grid does not have"
    assert bad(10, 3), "runs overlap"
    assert bad(11, 0), "empty run"
    assert bad(10, 35), "run past the grid"
    assert bad(net, 2), "mask bit past the zones"
    assert bad(net + 2, 1), "walled and priced"
    assert bad(net + 4, -1), "pad tree cost"
    assert bad(net - 1, 2), "kind"
    assert call(kernel, args, [*ok, 0]) is None, "a word too many"
    assert call(kernel, args, ok[:-1]) is None, "a word short"
    assert call(kernel, args, [2, 1, 0, *ok]) is not None, "tags ascend: forced nets, then zones"
    assert call(kernel, args, [*ok, 2, 1, 0]) is None, "zones before the forced nets"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_wall_keeps_a_foreign_net_out_and_costs_nothing(kernel: Kernel) -> None:
    w = call(kernel, board(7, 5, 1, ROW), zone_section(2, OPEN_COLUMN, [], PART, [[1, 0, 0, 0, 0]]))
    assert w is not None
    block, key, _ = key_of(w)
    assert (block, w[15], key[3]) == (11, 0, 0)
    ((status, path),) = conns(w)
    assert status == ROUTED
    assert all(c % 7 != 3 or c // 7 == 4 for c in path), path


@pytest.mark.parametrize("kernel", KERNELS)
@pytest.mark.parametrize("mode", [1, 2])
def test_a_priced_zone_wider_than_the_window_is_gone_round(kernel: Kernel, mode: int) -> None:
    """A net along row 15 of 40 x 30 and a priced zone over columns 10..29 of rows 5..24, with a window margin
    of 2 cells: the first box (rows 13..17) holds no way round, so the search that paid the price searches
    again in a box that holds the zone and keeps the detour, which costs less. In cost mode the zone is a
    price for the net; in wall mode a price-only pair (the net's price mask)."""
    nx, ny = 40, 30
    params = list(PARAMS)
    params[15] = maze.pack_window(2, 0)
    args = board(nx, ny, 1, [(15 * nx + 2, 15 * nx + 37)], params)
    inside = [(y * nx + 10, 20) for y in range(5, 25)]

    def in_zone(c: int) -> bool:
        return 10 <= c % nx < 30 and 5 <= c // nx < 25

    plain = call(kernel, args, [])
    assert plain is not None and all(c // nx == 15 for c in conns(plain)[0][1]), "straight without the zone"
    masks = [1, 0, 0, 0, 0] if mode == 1 else [0, 0, 1, 0, 0]
    out = call(kernel, args, zone_section(mode, inside, [], PART, [masks]))
    assert out is not None
    status, path = conns(out)[0]
    assert status == ROUTED
    assert not any(in_zone(c) for c in path), path
    assert key_of(out)[1][3] == 0, "no reported cost"
    # the same zone with the price off: the straight route, as without the zone
    free = call(kernel, args, zone_section(mode, inside, [], PART, [[0, 0, 0, 0, 0]]))
    assert free is not None and conns(free) == conns(plain)


def refs_section(words: list[int], runs: list[tuple[int, int]], masks: list[int]) -> list[int]:
    """A ``REFS`` section on one layer: gap ``runs`` and no islands, no layer price, no judged pair, per net
    its bits. ``words``: gap weight, min void, gap mult, gap entry and the escape distance."""
    s = [6, 0, 100_000, *words, len(runs)]
    for a, length in runs:
        s += [a, length]
    s += [0, 0, 0, 8000, 0, *masks]
    s[1] = len(s) - 2
    return s


@pytest.mark.parametrize("kernel", KERNELS)
@pytest.mark.parametrize(("mult", "entry"), [(1 << 16, 0), (0, 1 << 20)], ids=["gap_mult", "gap_entry"])
def test_a_priced_gap_wider_than_the_window_is_gone_round(kernel: Kernel, mult: int, entry: int) -> None:
    """A net along row 15 of 40 x 30 and a priced reference gap over columns 10..29 of rows 5..24, with a
    window margin of 2 cells: the search that paid the gap price searches again in a box that holds the gap,
    priced by its length or by its entry alone, and takes the route a search of the whole board takes."""
    nx, ny = 40, 30
    gap = [(y * nx + 10, 20) for y in range(5, 25)]
    section = refs_section([65536, 100_000, mult, entry, 0], gap, [1])

    def routed(margin: int) -> list[int]:
        params = list(PARAMS)
        params[15] = maze.pack_window(margin, 0)
        out = call(kernel, board(nx, ny, 1, [(15 * nx + 2, 15 * nx + 37)], params), section)
        assert out is not None
        status, path = conns(out)[0]
        assert status == ROUTED
        return path

    path = routed(2)
    assert not any(10 <= c % nx < 30 and 5 <= c // nx < 25 for c in path), path
    assert path == routed(0), "the path of a whole-board search"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_closed_zone_is_crossed_by_the_relaxed_search_and_reported(kernel: Kernel) -> None:
    args = board(7, 5, 1, ROW)
    w = call(kernel, args, zone_section(2, COLUMN, [], PART, [[1, 0, 0, 0, 0]]))
    assert w is not None
    _, key, _ = key_of(w)
    assert w[15] == 1, "one relaxed connection"
    assert key[0] == 0, "no open connection"
    assert key[3] == 65536 + 65536 * 100_000 // 1_000_000, "one orthogonal move inside: x = one pitch"
    assert conns(w)[0][0] == ROUTED
    cost = call(kernel, args, zone_section(1, COLUMN, [], PART, [[1, 0, 0, 0, 0]]))
    assert cost is not None
    assert (cost[15], key_of(cost)[1][3]) == (0, key[3]), "cost mode reads the wall as a price"
    starved = board(7, 5, 1, ROW, [*PARAMS[:10], 1, *PARAMS[11:]])
    w = call(kernel, starved, zone_section(2, COLUMN, [], PART, [[1, 0, 0, 0, 777]]))
    assert w is not None
    assert key_of(w)[1][:4] == [1, 0, 0, 777], "an open net pays its pad-tree cost"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_gate_wall_waits_for_a_crossing_weight(kernel: Kernel) -> None:
    args = board(7, 5, 1, ROW)
    off = call(kernel, args, zone_section(2, COLUMN, COLUMN, PART, [[0, 1, 0, 0, 0]]))
    assert off is not None
    assert (off[15], key_of(off)[1][3]) == (0, 0)
    on = list(PART)
    on[1] = 65536
    w = call(kernel, args, zone_section(2, COLUMN, COLUMN, on, [[0, 1, 0, 0, 0]]))
    assert w is not None
    assert (w[15], key_of(w)[1][3]) == (1, 2 * 65536), "in and out: two crossings outside a window"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_body_zone_charges_past_its_allowance(kernel: Kernel) -> None:
    body = [65536, 0, 50_000, 1_000_000, 0, 1]
    w = call(kernel, board(7, 5, 1, ROW), zone_section(1, COLUMN, [], body, [[0, 0, 1, 0, 0]]))
    assert w is not None
    assert key_of(w)[1][3] == 65536 * (100_000 - 50_000) // 1_000_000


@pytest.mark.parametrize("kernel", KERNELS)
def test_the_unit_block_has_eleven_words_and_a_section_without_pairs_changes_nothing(kernel: Kernel) -> None:
    args = board(6, 5, 2, [(0, 16), (5, 23)])
    plain = call(kernel, args, [])
    zoned = call(kernel, args, zone_section(2, [(7, 3)], [], PART, [[0] * 5, [0] * 5]))
    assert plain is not None and zoned is not None
    assert (plain[5], plain[15], plain[16]) == (11, 0, 0), (
        "eleven words with or without zones, both 0 without"
    )
    assert zoned == plain


def column_section(mode: int, nx: int, ny: int, nl: int, rows: range) -> list[int]:
    """One zone, column ``nx // 2`` on every layer over ``rows``, walling (or pricing) the one net."""
    body = [1, mode, 8000, 100_000, (1 << nl) - 1, len(rows)]
    for y in rows:
        body += [y * nx + nx // 2, 1]
    body += [0, 0, *PART, 1, 0, 0, 0, 0]
    return [4, len(body), *body]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_closed_wall_is_relaxed_at_once_and_a_capped_walled_search_is_relaxed(kernel: Kernel) -> None:
    """No way round: the flood under the walls finds none, so the relaxed search runs alone (the units of
    cost mode). A way round the walled search cannot find within its per-search cap: relaxed too, after the
    cap. Either way the connection routes and is counted. The two share the cap: the walled search gets half
    of it and the relaxed one the rest, so a connection never spends more than the cap."""
    nx, ny = 200, 200
    net = [(ny // 2 * nx + 5, ny // 2 * nx + nx - 6)]
    args = board(nx, ny, 2, net)
    closed = call(kernel, args, column_section(2, nx, ny, 2, range(ny)))
    cost = call(kernel, args, column_section(1, nx, ny, 2, range(ny)))
    assert closed is not None and cost is not None
    assert (key_of(closed)[1][0], closed[15], conns(closed)[0][0]) == (0, 1, ROUTED)
    assert closed[2] == cost[2], "no walled search before the relaxed one"
    cap = 30_000
    capped = board(nx, ny, 1, net, [*PARAMS[:9], cap, *PARAMS[10:]])
    gap = call(kernel, capped, column_section(2, nx, ny, 1, range(1, ny)))
    priced = call(kernel, capped, column_section(1, nx, ny, 1, range(1, ny)))
    assert gap is not None and priced is not None
    assert (key_of(gap)[1][0], gap[15]) == (0, 1)
    assert gap[2] == cap // 2 + priced[2], "the walled search capped at half, then the relaxed one"
    tight = board(nx, ny, 1, net, [*PARAMS[:9], 20_000, *PARAMS[10:]])
    short = call(kernel, tight, column_section(2, nx, ny, 1, range(1, ny)))
    assert short is not None and priced[2] > 20_000 // 2
    assert (key_of(short)[1][0], short[2]) == (1, 20_000), "the relaxed search needs more than is left"


def _skip_board(cap: int) -> list[Any]:
    """40 x 30, one layer: net 0 along row 15, walled by column 20 but for row 0, and net 1 down column 24,
    which it must get past; ``cap`` is the per-search cap."""
    nx, ny = 40, 30
    nets = [(15 * nx + 2, 15 * nx + nx - 3), (24, (ny - 1) * nx + 24)]
    return board(nx, ny, 1, nets, [*PARAMS[:9], cap, *PARAMS[10:]])


def _skip_section(mode: int) -> list[int]:
    """Column 20 of the 40 x 30 board but its first row, walling (or pricing) net 0 only."""
    nx, ny = 40, 30
    body = [1, mode, 8000, 100_000, 1, ny - 1]
    for y in range(1, ny):
        body += [y * nx + nx // 2, 1]
    body += [0, 0, *PART, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    return [4, len(body), *body]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_walled_search_that_ended_on_its_cap_is_not_run_again_in_the_call(kernel: Kernel) -> None:
    """Net 0's way round its wall (through row 0) is longer than half the cap allows, so its first walled
    search ends on the cap and the relaxed one routes it through the wall. Negotiation then runs several
    iterations while the two nets settle their crossing; in those the walled search is skipped and the
    relaxed one runs with the whole cap, so the call spends half a cap more than the same call with the wall
    as a price (cost mode), whose searches are the relaxed ones, and routes the same."""
    cap = 5000
    args = _skip_board(cap)
    wall = call(kernel, args, _skip_section(2))
    cost = call(kernel, args, _skip_section(1))
    assert wall is not None and cost is not None
    assert wall[1] == cost[1] > 2, "several iterations"
    assert (wall[15], cost[15]) == (1, 0), "routed through its wall: relaxed"
    assert wall[2] == cost[2] + cap // 2, "one capped walled search in the whole call"
    assert conns(wall) == conns(cost)


def _kept_board(cap: int) -> list[Any]:
    """Net 0 of the skip board, and two nets on rows 26..28 that must share cell (34, 27): rows 26 and 28 are
    blocked but for column 34, net 1 runs along row 27 from column 30 to 38 and net 2 down column 34."""
    nx, ny = 40, 30
    nets = [(15 * nx + 2, 15 * nx + nx - 3), (27 * nx + 30, 27 * nx + 38), (26 * nx + 34, 28 * nx + 34)]
    args = board(nx, ny, 1, nets, [*PARAMS[:9], cap, *PARAMS[10:]])
    for x in range(nx):
        if x != 34:
            args[4][0, 0, 26, x] = BLOCKED
            args[4][0, 0, 28, x] = BLOCKED
    return args


def _kept_section(mode: int) -> list[int]:
    """The skip board's wall (or price) for net 0, nothing for nets 1 and 2."""
    section = _skip_section(mode)
    section += [0] * 5
    section[1] += 5
    return section


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_connection_whose_walled_search_is_skipped_still_counts_as_capped(kernel: Kernel) -> None:
    """Nets 1 and 2 hold their shared cell for several iterations and free no cell, so with the wall as a
    price selective rip-up keeps net 0's route after its first search. With the wall, net 0's walled search
    ends on its cap once and is skipped after that, and the relaxed result still counts as capped: net 0 is
    searched again in every iteration, so nothing is kept."""
    args = _kept_board(5000)
    wall = call(kernel, args, _kept_section(2))
    cost = call(kernel, args, _kept_section(1))
    assert wall is not None and cost is not None
    assert wall[1] == cost[1] > 2, "several iterations"
    assert (wall[15], cost[15]) == (1, 0)
    assert cost[16] > 0, "with the price, net 0 is kept"
    assert wall[16] == 0, "with the wall, no search is skipped by selective rip-up"


def _gap_board(cap: int, net1: tuple[int, int], lns: bool = False, steps: int = 10_000) -> list[Any]:
    """40 x 30, one layer, one negotiation iteration, the per-search cap ``cap``: net 0 along row 15 as on the
    skip board and net 1 down column 24 between ``net1``, routed first; with ``lns`` the large-neighbourhood
    search of at most ``steps`` steps replaces the rip-up rounds."""
    nx = 40
    params = [*PARAMS[:8], 1, cap, *PARAMS[10:]]
    args = board(nx, 30, 1, [(15 * nx + 2, 15 * nx + nx - 3), net1], params)
    args[13] = np.array([1, 0], dtype=np.int64)
    v2 = list(V2)
    v2[4], v2[10] = int(lns), steps
    args[15] = np.array(params + v2, dtype=np.int64)
    return args


def _gap_section(mode: int, rows: list[int]) -> list[int]:
    """Column 20 of the 40 x 30 board on ``rows``, walling (or pricing) net 0 only."""
    nx = 40
    body = [1, mode, 8000, 100_000, 1, len(rows)]
    for y in rows:
        body += [y * nx + nx // 2, 1]
    body += [0, 0, *PART, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    return [4, len(body), *body]


@pytest.mark.parametrize("kernel", KERNELS)
def test_the_legal_pass_runs_the_walled_search_of_a_connection_that_ended_on_its_cap(kernel: Kernel) -> None:
    """Net 1 runs down column 24 over rows 10..20 and is routed first. In the one negotiation iteration
    net 0's walled search (round the wall through row 0) ends on its cap and the relaxed one crosses net 1.
    The legal pass reroutes net 0 clear of net 1 and runs its walled search again, though it ended on its cap
    in negotiation: it ends on its cap again (half the cap), and the relaxed retry has the other half, less
    than the search with the wall as a price needs, so net 0 stays open."""
    cap = 6000
    args = _gap_board(cap, (10 * 40 + 24, 20 * 40 + 24))
    rows = list(range(1, 30))
    wall = call(kernel, args, _gap_section(2, rows))
    cost = call(kernel, args, _gap_section(1, rows))
    assert wall is not None and cost is not None
    assert [status for status, _ in conns(cost)] == [ROUTED, ROUTED]
    assert cap // 2 < cost[7] < cap, "the legal search with the wall as a price needs more than half the cap"
    assert wall[7] == cap, "legal pass: the walled search ended on half the cap, the relaxed one on the rest"
    assert conns(wall)[0][0] != ROUTED


_GAP_NET1 = (14 * 40 + 20, 16 * 40 + 20)
"""Net 1 from (20, 14) to (20, 16), through the one gap of net 0's wall (row 15 of column 20)."""
_GAP_ROWS = [*range(1, 15), *range(16, 30)]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_legal_search_that_ended_on_its_cap_does_not_skip_a_later_walled_search(kernel: Kernel) -> None:
    """Net 1 takes the gap in net 0's wall. Net 0 passes it too in negotiation (the walled search fits the
    cap) but not in the legal pass, where its walled search ends on its cap and the relaxed one, with the half
    left, finds no path: net 0 is open and the large-neighbourhood search serves it. That legal search does
    not make later searches skip the walled one: the first step's wished route (occupancy as a cost) runs it,
    it ends on the cap, and the relaxed retry spends the other half without a path, so the step spends what
    each later step spends (whose wished route skips the walled search and spends the whole cap in the
    relaxed one without a path). Skipping it in the first step would give the relaxed retry the whole cap and
    route the wished connection for less."""
    cap = 200
    one = call(kernel, _gap_board(cap, _GAP_NET1, True, 1), _gap_section(2, _GAP_ROWS))
    two = call(kernel, _gap_board(cap, _GAP_NET1, True, 2), _gap_section(2, _GAP_ROWS))
    assert one is not None and two is not None
    assert (one[7], one[9], two[9]) == (cap, 1, 2), "the legal pass ended on the cap; one and two LNS steps"
    assert conns(two)[0][0] != ROUTED
    assert two[8] == 2 * one[8], "every LNS step spends the same"


def test_python_and_native_agree_on_the_cases() -> None:
    if _native.NATIVE is None:
        pytest.skip("native kernel not built")
    args = board(7, 5, 1, ROW)
    for aux in (
        zone_section(2, COLUMN, [], PART, [[1, 0, 0, 0, 0]]),
        zone_section(1, OPEN_COLUMN, [], PART, [[1, 0, 0, 0, 0]]),
        zone_section(2, COLUMN, COLUMN, [65536, 65536, 0, 0, 1, 0], [[0, 1, 0, 0, 0]]),
    ):
        assert call(route_grid2_py, args, aux) == call(_native_call, args, aux)
    for cap in (3000, 5000, 8000):
        skip = _skip_board(cap)
        for mode in (1, 2):
            aux = _skip_section(mode)
            assert call(route_grid2_py, skip, aux) == call(_native_call, skip, aux)
    for mode in (1, 2):
        kept, aux = _kept_board(5000), _kept_section(mode)
        assert call(route_grid2_py, kept, aux) == call(_native_call, kept, aux)
    # with the large-neighbourhood search (the V2 LNS word set) and its random draws
    for cap, steps in ((200, 10_000), (160, 3), (240, 10_000)):
        for mode in (1, 2):
            args = _gap_board(cap, _GAP_NET1, True, steps)
            aux = _gap_section(mode, _GAP_ROWS)
            assert int(args[15][20]) == 1
            assert call(route_grid2_py, args, aux) == call(_native_call, args, aux)


# --------------------------------------------------------------------------- property: walls and retries

NX, NY = 9, 7
N = NX * NY


def _space(blk: list[int], nl: int = 1) -> Space:
    return Space(
        NX,
        NY,
        nl,
        blk,
        [0] * N,
        [0] * ((nl + 1) * N),
        [0] * ((nl + 1) * N),
        [1000] * nl,
        maze.PRES0,
        maze.ORTH,
        maze.DIAG,
        maze.BEND45,
        maze.BEND90,
        maze.VIA_COST,
        maze.EXP_SEARCH,
        0,
        2,
    )


@settings(deadline=None, max_examples=200, derandomize=True)
@given(
    st.lists(st.booleans(), min_size=N, max_size=N),
    st.lists(st.booleans(), min_size=N, max_size=N),
    st.integers(0, N - 1),
    st.integers(0, N - 1),
    st.integers(1, 2),
)
def test_a_wall_is_entered_only_by_the_relaxed_search_after_the_walled_one_failed(
    walls: list[bool], zone: list[bool], start: int, goal: int, layers: int
) -> None:
    """A path that moves into a walled cell (not an access of its own) comes only from the relaxed retry,
    and only when the walled search cannot route: the flood under the walls reaches no target (then the
    walled search finds no path either), or the walled search found none; otherwise the walled result
    stands."""
    blk = [BLOCKED if w and c not in (start, goal) else 0 for c, w in enumerate(walls)] * layers
    cells = ZoneCells([int(z) for z in zone], [0] * N, [0] * N, [1] * layers, 8000, 100_000)
    q = ZoneQ(cells, 1, 0, 0, 0, frozenset({start, goal}))
    sp = _space(blk, layers)
    reach = maze.Reach(sp, 0, 1, False, q).reaches({start: 0}, {goal: 0})
    found = maze.search(sp, 0, 1, {start: 0}, {goal: 0}, 0, set(), False, -1, q, reach)
    first = maze._windows(sp, 0, 1, {start: 0}, {goal: 0}, 0, set(), False, -1, q)  # pyright: ignore[reportPrivateUsage]
    entered = any(q.walled(s // N, s % N, s) for s in found.path[1:])
    assert not any(q.walled(s // N, s % N, s) for s in first.path[1:])
    assert reach or first.status == NO_PATH, "the flood misses no target the walled search reaches"
    if first.status != NO_PATH:
        assert found == first
    else:
        assert entered == (found.status == ROUTED)


@settings(deadline=None, max_examples=150, derandomize=True)
@given(
    st.lists(st.booleans(), min_size=N, max_size=N),
    st.lists(st.booleans(), min_size=N, max_size=N),
    st.lists(st.integers(0, N - 1), min_size=2, max_size=4, unique=True),
    st.integers(1, 2),
    st.sampled_from([1, 2]),
)
def test_a_wall_opens_no_connection_that_zones_off_routes(
    walls: list[bool], zone: list[bool], pins: list[int], layers: int, mode: int
) -> None:
    """One net of 2-4 pins on a random grid, units to spare: wherever zones off connects a pin, wall and cost
    mode connect it too (a wall turns into a price when it leaves no way round). This holds on this board
    because it has no via halo: with one, a via of an earlier path of the net can block a later via site, as
    with any cost term. Native gives the same bytes."""
    args = board(NX, NY, layers, [])
    blk = np.array(
        [BLOCKED if w and c not in pins else 0 for c, w in enumerate(walls)] * layers, dtype=np.uint32
    )
    args[4] = blk.reshape(1, layers, NY, NX)
    args[9] = np.array([(0, c, 0) for c in pins], dtype=np.int64).reshape(-1, 3)
    args[10] = np.arange(len(pins) + 1, dtype=np.int64)
    args[11] = np.array([0, len(pins)], dtype=np.int64)
    args[12] = np.array([(0, 1, 0, 0)], dtype=np.int64)
    args[13] = np.arange(1, dtype=np.int64)
    inside = [(c, 1) for c in range(N) if zone[c] and c not in pins]
    section = zone_section(mode, inside, [], PART, [[1, 0, 0, 0, 0]])
    section[6] = (1 << layers) - 1
    off = call(route_grid2_py, args, [])
    walled = call(route_grid2_py, args, section)
    assert off is not None and walled is not None
    for (s_off, _), (s_wall, _) in zip(conns(off), conns(walled), strict=True):
        assert s_wall == ROUTED or s_off != ROUTED
    if _native.NATIVE is not None:
        assert call(_native_call, args, section) == walled


def test_the_retry_takes_the_units_left() -> None:
    blk = [0] * N
    zin = [1 if c % NX == 4 else 0 for c in range(N)]
    q = ZoneQ(ZoneCells(zin, [0] * N, [0] * N, [1], 8000, 100_000), 1, 0, 0, 0, frozenset())
    start, goal = 3 * NX, 3 * NX + NX - 1
    free = maze.search(_space(blk), 0, 1, {start: 0}, {goal: 0}, 0, set(), False, -1, q)
    assert free.status == ROUTED and free.used > 0
    tight = maze.search(_space(blk), 0, 1, {start: 0}, {goal: 0}, 0, set(), False, free.used - 1, q)
    assert tight.status != ROUTED
    assert tight.used <= free.used - 1


def _at_cap(params: list[int] = PARAMS) -> int:
    """The first negotiation iteration whose present cost is at its cap (500 growing by half to 1,000,000:
    iteration 20)."""
    pres, it = params[5], 1
    while pres < params[13]:
        pres, it = min(pres * params[6] // 1000, params[13]), it + 1
    return it


AT_CAP = _at_cap()
STALL_STOP = AT_CAP + YIELD_STOP - 1
"""The iteration of the stall stop when nothing improves at the cap: the ``YIELD_STOP``-th at the cap."""


def yield_section(factors: list[int]) -> list[int]:
    """``NET_YIELD`` for nets 0, 1, ... with these factors (1000 left out)."""
    body = [v for net, f in enumerate(factors) if f != 1000 for v in (net, f)]
    return [5, len(body), *body]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_yield_section_is_read_or_declined(kernel: Kernel) -> None:
    args = board(7, 5, 1, [(14, 20), (0, 6)])
    assert call(kernel, args, [5, 0]) is not None, "an empty section"
    assert call(kernel, args, [5, 4, 0, 2000, 1, 500]) is not None
    for bad in (
        [5, 4, 1, 2000, 0, 500],
        [5, 4, 0, 2000, 0, 500],
        [5, 2, 2, 2000],
        [5, 2, -1, 2000],
        [5, 2, 0, 1000],
        [5, 2, 0, 249],
        [5, 2, 0, 4001],
        [5, 1, 0],
    ):
        assert call(kernel, args, bad) is None, bad
    zones = zone_section(2, [(3, 1)], [], PART, [[1, 0, 0, 0, 0], [0, 0, 0, 0, 0]])
    assert call(kernel, args, [*zones, 5, 2, 0, 2000]) is not None
    assert call(kernel, args, [5, 2, 0, 2000, *zones]) is None, "tags ascend"


@pytest.mark.parametrize("kernel", KERNELS)
def test_without_a_conflict_the_yield_section_changes_no_route(kernel: Kernel) -> None:
    args = board(7, 5, 1, [(14, 20), (0, 6)])
    plain = call(kernel, args, [])
    out = call(kernel, args, yield_section([2000, 500]))
    assert plain is not None and out is not None
    assert conns(out) == conns(plain)
    assert yielded(out) == [] and len(out) == len(plain)


CONTESTED = [(9, 17), (27, 35)]
"""Two nets on a 9 x 5 grid, along rows 1 and 3, pins on columns 0 and 8."""
CONTESTED_ZONE = [(1, 7), (10, 7), (28, 7), (37, 7)]
"""Rows 0, 1, 3 and 4 between columns 1 and 7: both nets walled there share row 2."""


def contested(factors: list[int] | None) -> list[int]:
    zone = zone_section(2, CONTESTED_ZONE, [], PART, [[1, 0, 0, 0, 0], [1, 0, 0, 0, 0]])
    return zone if factors is None else [*zone, *yield_section(factors)]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_stalled_negotiation_lets_the_first_net_in_the_yield_order_give_way(kernel: Kernel) -> None:
    args = board(9, 5, 1, CONTESTED)
    plain = call(kernel, args, contested(None))
    assert plain is not None
    assert yielded(plain) == [], "without NET_YIELD nobody gives way"
    assert plain[1] == 30 and plain[3] > 0, "the wall-made overuse runs to the iteration cap"
    for factors, who in (([2000, 500], 0), ([500, 2000], 1), ([2000, 1500], 0), ([1000, 1000], 1)):
        out = call(kernel, args, contested(factors))
        assert out is not None
        assert yielded(out) == [who], "the larger factor gives way, on a tie the last net in the order"
        assert out[1] < 30 and out[3] == 0, "negotiation ends before the cap with no cell overused"
        assert out[15] >= 1, "its path enters its wall and is counted relaxed"
        paths = [cells for _, cells in conns(out)]
        assert all(9 < c < 17 for c in paths[0][1:-1]) == (who == 0), (
            "net 0 runs along its walled row only when it gave way"
        )


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_net_last_in_the_yield_order_never_gives_way_and_negotiation_stops(kernel: Kernel) -> None:
    args = board(9, 5, 1, CONTESTED)
    out = call(kernel, args, contested([500, 500]))
    plain = call(kernel, args, contested(None))
    assert out is not None and plain is not None
    assert yielded(out) == []
    assert out[1] == 1 + YIELD_STALL, "stopped at the first stall"
    assert out[3] > 0, "the overuse is left to the legal stage"
    assert out[2] < plain[2], "fewer units than running to the cap"


def test_python_and_native_agree_on_the_yield_cases() -> None:
    if _native.NATIVE is None:
        pytest.skip("native kernel not built")
    for size, nets, aux in (
        ((9, 5), CONTESTED, contested(None)),
        ((9, 5), CONTESTED, contested([2000, 500])),
        ((9, 5), CONTESTED, contested([500, 2000])),
        ((9, 5), CONTESTED, contested([500, 500])),
        ((9, 5), CONTESTED, contested([1000, 1000])),
        ((9, 5), CONTESTED, contested([4000, 250])),
        ((11, 6), SLIDING, sliding(None)),
        ((11, 6), SLIDING, sliding([2000, 1000])),
        ((11, 6), SLIDING, sliding([500, 2000])),
        ((11, 6), SLIDING, sliding([1000, 1000])),
    ):
        args = board(*size, 1, nets)
        assert call(route_grid2_py, args, aux) == call(_native_call, args, aux)
    # the stop once the present cost is at its cap
    masks = [[1, 0, 0, 0, 0], [1, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 0, 0]]
    zone = zone_section(2, CONTESTED_ZONE, [], PART, masks)
    for factors in ([500, 500, 1000, 1000], [2000, 1000, 1000, 1000]):
        args = _crossing_below(3)
        aux = [*zone, *yield_section(factors)]
        assert call(route_grid2_py, args, aux) == call(_native_call, args, aux)
    # the stall stop waiting for a net that may still give way
    nx, ny, nets, blocked = LATE
    args = board(nx, ny, 1, nets)
    for c in blocked:
        args[4][0, 0, c // nx, c % nx] = BLOCKED
    late = zone_section(2, LATE_ZONE, [], PART, [[0, 0, 0, 0, 0], [1, 0, 0, 0, 0], [1, 0, 0, 0, 0]])
    for factors in ([1000, 2000, 1000], [1000, 1000, 2000], [1000, 500, 1000]):
        aux = [*late, *yield_section(factors)]
        assert call(route_grid2_py, args, aux) == call(_native_call, args, aux)


CROSSING = [(6, 11), (1, 31), (24, 29)]
"""Three nets on a 6 x 6 grid whose straight routes cross."""


@pytest.mark.parametrize("kernel", KERNELS)
def test_the_nets_of_the_largest_factor_pay_the_present_price_as_without_the_section(kernel: Kernel) -> None:
    """The yield-scaled cost divides by the call's largest factor: when every net has it, the routes are
    those of a call with no yield section; a smaller factor prices a net's crowded cells lower than that."""
    args = board(6, 6, 1, CROSSING)
    plain = call(kernel, args, [])
    assert plain is not None
    assert call(kernel, args, yield_section([2000, 2000, 2000])) == plain
    assert call(kernel, args, yield_section([4000, 4000, 4000])) == plain


def _crossing_below(rows: int) -> list[Any]:
    """The contested board (rows 0..4) with ``rows`` more rows under it: on row 6 net 2 runs from column 0 to
    8, net 3 from (4, 5) down to (4, 7), rows 5 and 7 blocked except those two pins, so nets 2 and 3 must
    share (4, 6) whatever the prices."""
    nets = [*CONTESTED, (54, 62), (49, 67)]
    args = board(9, 5 + rows, 1, nets)
    for x in range(9):
        if x != 4:
            args[4][0, 0, 5, x] = BLOCKED
            args[4][0, 0, 7, x] = BLOCKED
    return args


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_net_that_never_gives_way_does_not_stop_negotiation_while_other_overuse_is_left(
    kernel: Kernel,
) -> None:
    """Both walled nets of the contested rows never give way, and two unwalled nets cross below them: the
    overuse is not only the walls', so negotiation runs on past the first stall, until ``YIELD_STOP``
    iterations at the capped present cost without a smaller overused count (the iterations before the cap,
    with no smaller count either, do not count)."""
    args = _crossing_below(3)
    masks = [[1, 0, 0, 0, 0], [1, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 0, 0]]
    zone = zone_section(2, CONTESTED_ZONE, [], PART, masks)
    out = call(kernel, args, [*zone, *yield_section([500, 500, 1000, 1000])])
    assert out is not None
    assert yielded(out) == []
    assert AT_CAP > 1 + YIELD_STOP and STALL_STOP < 30
    assert out[1] == STALL_STOP, "no stop at the first stall; the stop after YIELD_STOP iterations at the cap"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_walled_net_whose_overuse_is_away_from_its_wall_does_not_give_way(kernel: Kernel) -> None:
    """Net 2 (factor 2000) is walled from a zone in a corner far from the one cell it must share with net 3:
    giving its wall away would not help, so it keeps it and negotiation runs on to the stall stop."""
    args = _crossing_below(3)
    masks = [[0, 0, 0, 0, 0], [0, 0, 0, 0, 0], [1, 0, 0, 0, 0], [0, 0, 0, 0, 0]]
    zone = zone_section(2, [(0, 1)], [], PART, masks)
    out = call(kernel, args, [*zone, *yield_section([1000, 1000, 2000, 1000])])
    assert out is not None
    assert yielded(out) == [], "the shared cell does not touch its wall"
    assert out[1] == STALL_STOP


@pytest.mark.parametrize("kernel", KERNELS)
def test_the_searches_selective_rip_up_skips_are_counted_in_the_unit_block(kernel: Kernel) -> None:
    """Nets 0 and 1 are routed clear of everything while nets 2 and 3 share a cell up to the iteration cap.
    With a zone in the call the first two keep their routes after their first search, and the units those
    skipped searches last spent are the eleventh word of the unit block; without zones every net is searched
    in every iteration and the word is 0. The routes are the same either way."""
    args = _crossing_below(3)
    masks = [[0, 0, 0, 0, 0], [0, 0, 0, 0, 0], [1, 0, 0, 0, 0], [0, 0, 0, 0, 0]]
    plain = call(kernel, args, [])
    out = call(kernel, args, zone_section(2, [(0, 1)], [], PART, masks))
    assert plain is not None and out is not None
    assert (plain[5], plain[16]) == (11, 0)
    assert out[1] == plain[1] == 30
    assert out[16] > 0, "units of the skipped searches"
    assert out[2] < plain[2], "the skipped searches spend nothing"
    assert conns(out) == conns(plain)


SLIDING = [(44, 54), (23, 63)]
"""An 11 x 6 grid: net 0 along row 4 from column 0 to 10, net 1 from (1, 2) to (8, 5), so every shortest path
of net 1 crosses row 4, at any of columns 1..8."""
SLIDING_ZONE = [(0, 44), (55, 11)]
"""Rows 0..3 and 5: walled for net 0, which can only run along row 4, next to its wall."""


def sliding(factors: list[int] | None) -> list[int]:
    zone = zone_section(2, SLIDING_ZONE, [], PART, [[1, 0, 0, 0, 0], [0, 0, 0, 0, 0]])
    return zone if factors is None else [*zone, *yield_section(factors)]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_walled_net_gives_way_when_its_overuse_stays_next_to_its_wall_on_moving_cells(
    kernel: Kernel,
) -> None:
    """History moves the crossing of net 1 along row 4 in every iteration (columns 7, 3, 6, 5 in the first
    four), so no cell stays overused, but net 0 holds the overuse next to its wall in each: it gives way at
    the first stall, routes round net 1's upper pin through its wall, and nothing is left overused."""
    args = board(11, 6, 1, SLIDING)
    plain = call(kernel, args, sliding(None))
    assert plain is not None and yielded(plain) == []
    assert plain[1] == 30, "with the walls closed the crossing runs to the cap"
    out = call(kernel, args, sliding([2000, 1000]))
    assert out is not None
    assert yielded(out) == [0]
    assert out[1] < 30 and out[3] == 0 and out[15] >= 1


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_net_that_never_gives_way_keeps_its_wall_on_moving_cells(kernel: Kernel) -> None:
    """The sliding crossing with net 0 last in the order: it never gives way, and every overused cell is on
    it, so negotiation stops at the first stall and the legal stage settles the crossing."""
    args = board(11, 6, 1, SLIDING)
    out = call(kernel, args, sliding([500, 2000]))
    assert out is not None
    assert yielded(out) == []
    assert out[1] == 1 + YIELD_STALL


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_walled_net_whose_route_holds_no_overused_cell_does_not_give_way(kernel: Kernel) -> None:
    """Net 0 (the largest factor) is walled off its row and routes clear of the cell nets 2 and 3 must share:
    it keeps its wall, the unwalled pair is not the walls' overuse, and negotiation runs on to the stall
    stop."""
    args = _crossing_below(3)
    masks = [[1, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 0, 0]]
    zone = zone_section(2, CONTESTED_ZONE, [], PART, masks)
    out = call(kernel, args, [*zone, *yield_section([2000, 1000, 1000, 1000])])
    assert out is not None
    assert yielded(out) == []
    assert out[1] == STALL_STOP


LATE = (10, 9, [(32, 87), (59, 25), (48, 0)], [3, 8, 14, 24, 26, 27, 34, 46, 47, 67, 74, 76, 86])
"""A 10 x 9 board found by a search over small boards: size, three nets and the blocked cells. With
``LATE_ZONE`` walling nets 1 and 2 (net 1 factor 2000, the others 1000), the two take turns holding the
overuse next to their walls, one iteration each, until net 2 holds it in a row from iteration 24."""
LATE_ZONE = [(27, 2), (37, 2), (47, 2)]


@pytest.mark.parametrize("kernel", KERNELS)
def test_the_stall_stop_waits_for_a_walled_net_that_may_still_give_way(kernel: Kernel) -> None:
    """The present cost reaches its cap at iteration 20 and the overused count does not go down after it, so
    the stall stop is due at iteration 25. Net 2 then has held the overuse next to its wall for two iterations
    in a row, so negotiation runs on: it gives way at iteration 27, when its count passes ``YIELD_STALL``, and
    nothing is left overused. Stopping at iteration 25 would leave the overuse to the legal pass."""
    nx, ny, nets, blocked = LATE
    args = board(nx, ny, 1, nets)
    for c in blocked:
        args[4][0, 0, c // nx, c % nx] = BLOCKED
    masks = [[0, 0, 0, 0, 0], [1, 0, 0, 0, 0], [1, 0, 0, 0, 0]]
    aux = [*zone_section(2, LATE_ZONE, [], PART, masks), *yield_section([1000, 2000, 1000])]
    out = call(kernel, args, aux)
    assert out is not None
    assert (AT_CAP, STALL_STOP) == (20, 25)
    assert yielded(out) == [2]
    assert (out[1], out[3]) == (28, 0), "the iteration after it gave way has no overused cell"


# --------------------------------------------------------------------------- the CROSS section (tag 7)

CROSSED = [65536, 65536, 0, 1_000_000, 0, 0]
"""Partition cost words with the crossing rule's weight 1.0 and no crossing allowed outside a window."""
SPLIT_ROW = [(15, 2), (18, 2)]
"""Row 2 of the 7 x 5 grid inside the zone except column 3 (and the two ends)."""


def row_only(nx: int = 7, ny: int = 5) -> list[Any]:
    """The 7 x 5 board with every row but row 2 blocked: the net along row 2 runs straight."""
    args = board(nx, ny, 1, ROW)
    for y in range(ny):
        if y != 2:
            args[4][0, 0, y, :] = BLOCKED
    return args


def cross_section(per_zone: list[tuple[int, list[tuple[int, int]]]]) -> list[int]:
    body: list[int] = []
    for fold, runs in per_zone:
        body += [fold, len(runs)]
        for a, length in runs:
            body += [a, length]
    return [7, len(body), *body]


def crossed(cross: list[int]) -> list[int]:
    """The straight row-2 net priced on the gate band of a zone holding row 2 but column 3, with ``cross``."""
    return [*zone_section(2, SPLIT_ROW, SPLIT_ROW, CROSSED, [[0, 0, 0, 1, 0]]), *cross]


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_cross_section_is_read_or_declined(kernel: Kernel) -> None:
    args = row_only()
    zones = zone_section(2, SPLIT_ROW, SPLIT_ROW, CROSSED, [[0, 0, 0, 1, 0]])
    assert call(kernel, args, [*zones, *cross_section([(0, [(17, 1)])])]) is not None
    assert call(kernel, args, cross_section([(0, [(17, 1)])])) is None, "no zones before it"
    assert call(kernel, args, [*cross_section([(0, [])]), *zones]) is None, "tags ascend"
    assert call(kernel, args, [*zones, *cross_section([(0, [(16, 1)])])]) is not None, "an interior cell"
    assert call(kernel, args, [*zones, *cross_section([(-1, [])])]) is None, "fold below 0"
    assert call(kernel, args, [*zones, *cross_section([(0, [(17, 1), (17, 1)])])]) is None, "runs overlap"
    assert call(kernel, args, [*zones, *cross_section([(0, [(17, 0)])])]) is None, "empty run"
    assert call(kernel, args, [*zones, *cross_section([(0, [(34, 2)])])]) is None, "run past the grid"
    assert call(kernel, args, [*zones, *cross_section([(0, []), (0, [])])]) is None, "a zone too many"
    assert call(kernel, args, [*zones, 7, 1, 0]) is None, "a word short"


@pytest.mark.parametrize("kernel", KERNELS)
def test_without_a_cross_section_every_move_across_the_outline_is_a_crossing(kernel: Kernel) -> None:
    plain = call(kernel, row_only(), crossed([]))
    assert plain is not None
    ((status, path),) = conns(plain)
    assert status == ROUTED and path == list(range(14, 21))
    assert key_of(plain)[1][3] == 4 * 65536, "out of x=0, in at 1, out at 3, in at 4, out at 6"
    zeros = call(kernel, row_only(), crossed(cross_section([(0, [])])))
    assert zeros == plain, "a section that folds nothing and has no outline cell changes nothing"


@pytest.mark.parametrize("kernel", KERNELS)
def test_cells_on_the_outline_join_the_runs_on_one_side(kernel: Kernel) -> None:
    w = call(kernel, row_only(), crossed(cross_section([(0, [(17, 1)])])))
    assert w is not None
    assert key_of(w)[1][3] == 2 * 65536, "column 3 lies on the outline: in and out once"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_run_shorter_than_the_fold_between_two_places_is_no_excursion(kernel: Kernel) -> None:
    # row 2 of a 9 x 5 grid: out at x = 0..1, in at 2..3, on the outline at 4, in at 5..6, out at 7..8; each
    # run is one orthogonal move of 100 um
    args = row_only(9)
    args[9][:, 1] = [18, 26]
    split = [(20, 2), (23, 2)]
    zones = zone_section(2, split, split, CROSSED, [[0, 0, 0, 1, 0]])
    short = call(kernel, args, [*zones, *cross_section([(100_001, [(22, 1)])])])
    long = call(kernel, args, [*zones, *cross_section([(100_000, [(22, 1)])])])
    assert short is not None and long is not None
    assert key_of(short)[1][3] == 0, "every run folds: the copper only touched the outline"
    assert key_of(long)[1][3] == 2 * 65536, "a run as long as the fold length is an excursion"


@pytest.mark.parametrize("kernel", KERNELS)
def test_an_interior_cell_may_read_as_on_the_outline(kernel: Kernel) -> None:
    # the 9 x 5 row above with columns 3 and 4 on the outline (column 3 is an interior cell): the two are one
    # place between a run inside (column 2) and a run inside (columns 5 and 6), so it is no crossing
    args = row_only(9)
    args[9][:, 1] = [18, 26]
    split = [(20, 2), (23, 2)]
    zones = zone_section(2, split, split, CROSSED, [[0, 0, 0, 1, 0]])
    w = call(kernel, args, [*zones, *cross_section([(0, [(21, 2)])])])
    assert w is not None
    assert key_of(w)[1][3] == 2 * 65536, "in at x = 2 and out at x = 7 only"


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_place_next_to_a_path_end_shorter_than_the_fold_is_not_counted(kernel: Kernel) -> None:
    """The path's first and last runs (x = 0 and x = 6, no move) are shorter than any fold: the rule may
    read that copper with a branch that leaves there, so the kernel leaves the two places out."""
    w = call(kernel, row_only(), crossed(cross_section([(1, [(17, 1)])])))
    assert w is not None
    assert key_of(w)[1][3] == 0


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_place_next_to_a_window_cell_is_not_counted(kernel: Kernel) -> None:
    body = [1, 2, 8000, 100_000, 1]
    for runs in (SPLIT_ROW, SPLIT_ROW, [(14, 1)]):
        body.append(len(runs))
        for a, length in runs:
            body += [a, length]
    body += [*CROSSED, 0, 0, 0, 1, 0]
    w = call(kernel, row_only(), [4, len(body), *body, *cross_section([(0, [(17, 1)])])])
    assert w is not None
    assert key_of(w)[1][3] == 65536, "the crossing at x=0..1 touches the window cell 14"


def test_python_and_native_agree_on_the_cross_cases() -> None:
    if _native.NATIVE is None:
        pytest.skip("native kernel not built")
    for cross in ([], cross_section([(0, [(17, 1)])]), cross_section([(100_001, [(17, 1)])])):
        want = call(route_grid2_py, row_only(), crossed(cross))
        assert want == call(_native_call, row_only(), crossed(cross))
