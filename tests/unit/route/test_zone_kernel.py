"""The ``ZONES`` section of the routing kernel (spec: zone routing section 8): parse, walls, prices, the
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
from copperlint.solver.route.negotiate import route_grid2_py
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
    at = 6 + w[5]
    return w[5], w[at + 1 : at + 7], at + 8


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
    assert (block, w[15], key[3]) == (10, 0, 0)
    ((status, path),) = conns(w)
    assert status == ROUTED
    assert all(c % 7 != 3 or c // 7 == 4 for c in path), path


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
def test_no_zone_section_keeps_the_bytes_and_one_without_pairs_only_the_unit_block(kernel: Kernel) -> None:
    args = board(6, 5, 2, [(0, 16), (5, 23)])
    plain = call(kernel, args, [])
    zoned = call(kernel, args, zone_section(2, [(7, 3)], [], PART, [[0] * 5, [0] * 5]))
    assert plain is not None and zoned is not None
    assert plain[5] == 9
    assert zoned[:5] == plain[:5] and zoned[6:15] == plain[6:15]
    assert (zoned[5], zoned[15]) == (10, 0)
    assert zoned[16:] == plain[15:]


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
def test_a_wall_is_entered_only_by_the_relaxed_search_after_no_path(
    walls: list[bool], zone: list[bool], start: int, goal: int, layers: int
) -> None:
    """A path that moves into a walled cell (not an access of its own) comes only from the relaxed retry,
    and only after the walled search found no path on the whole board; otherwise the walled result stands."""
    blk = [BLOCKED if w and c not in (start, goal) else 0 for c, w in enumerate(walls)] * layers
    cells = ZoneCells([int(z) for z in zone], [0] * N, [0] * N, [1] * layers, 8000, 100_000)
    q = ZoneQ(cells, 1, 0, 0, 0, frozenset({start, goal}))
    sp = _space(blk, layers)
    found = maze.search(sp, 0, 1, {start: 0}, {goal: 0}, 0, set(), False, -1, q)
    first = maze._windows(sp, 0, 1, {start: 0}, {goal: 0}, 0, set(), False, -1, q)  # pyright: ignore[reportPrivateUsage]
    entered = any(q.walled(s // N, s % N, s) for s in found.path[1:])
    assert not any(q.walled(s // N, s % N, s) for s in first.path[1:])
    if first.status != NO_PATH:
        assert found == first
    else:
        assert entered == (found.status == ROUTED)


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
