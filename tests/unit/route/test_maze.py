"""A*: the cost equals a plain Dijkstra over the same moves on small grids; the tie break is fixed."""

from __future__ import annotations

import heapq

from hypothesis import given, settings
from hypothesis import strategies as st

from copperlint.solver.route import maze
from copperlint.solver.route.grid import DIRS, NO_DIR

NX, NY, NL = 6, 5, 2
N = NX * NY
B = maze.BEND45, maze.BEND90


def space(blk: list[int]) -> maze.Space:
    return maze.Space(
        NX, NY, NL, blk, [0] * N, [0] * ((NL + 1) * N), [0] * ((NL + 1) * N), [1000] * NL, maze.PRES0,
        maze.ORTH, maze.DIAG, *B, maze.VIA_COST, maze.EXP_SEARCH, 0,
    )  # fmt: skip


def moves(blk: list[int], s: int, d: int) -> list[tuple[int, int, int]]:
    """``(state, direction, cost)`` of every legal move."""
    layer, c = divmod(s, N)
    y, x = divmod(c, NX)
    out = [(s2 * N + c, NO_DIR, maze.VIA_COST) for s2 in range(NL) if s2 != layer]
    if blk[s]:
        return out
    for nd, (dx, dy) in enumerate(DIRS):
        turn = 0 if d == NO_DIR else min((nd - d) % 8, (d - nd) % 8)
        ax, ay = x + dx, y + dy
        if turn > 2 or not (0 <= ax < NX and 0 <= ay < NY):
            continue
        need = [ay * NX + ax] + ([y * NX + ax, ay * NX + x] if nd & 1 else [])
        if any(blk[layer * N + i] for i in need):
            continue
        cost = (maze.DIAG if nd & 1 else maze.ORTH) + (0, *B)[turn]
        out.append((layer * N + ay * NX + ax, nd, cost))
    return out


def dijkstra(blk: list[int], start: int, goal: int) -> int | None:
    seen: dict[tuple[int, int], int] = {(start, NO_DIR): 0}
    queue = [(0, start, NO_DIR)]
    while queue:
        g, s, d = heapq.heappop(queue)
        if s == goal:
            return g
        if g > seen[(s, d)]:
            continue
        for s2, d2, cost in moves(blk, s, d):
            if g + cost < seen.get((s2, d2), 1 << 62):
                seen[(s2, d2)] = g + cost
                heapq.heappush(queue, (g + cost, s2, d2))
    return None


def path_cost(blk: list[int], path: tuple[int, ...]) -> int:
    total, d = 0, NO_DIR
    for a, b in zip(path, path[1:], strict=False):
        found = {s2: (d2, cost) for s2, d2, cost in moves(blk, a, d)}
        d, cost = found[b]
        total += cost
    return total


@settings(max_examples=200, deadline=None)
@given(
    st.sets(st.integers(0, NL * N - 1), max_size=25),
    st.integers(0, NL * N - 1),
    st.integers(0, NL * N - 1),
)
def test_cost_equals_dijkstra(walls: set[int], start: int, goal: int) -> None:
    blk = [maze_value(i, walls - {start, goal}) for i in range(NL * N)]
    found = maze.search(space(blk), 0, 1, {start: 0}, {goal: 0}, 0, set(), False, -1)
    want = dijkstra(blk, start, goal)
    if want is None:
        assert found.status == maze.NO_PATH
    else:
        assert found.status == maze.ROUTED and found.path[0] == start and found.path[-1] == goal
        assert path_cost(blk, found.path) == want


def maze_value(i: int, walls: set[int]) -> int:
    return 0xFFFF_FFFF if i in walls else 0


def test_tie_break_is_fixed() -> None:
    """Two shortest paths from (0, 0) to (4, 2): the queue key picks the same one every time."""
    found = maze.search(space([0] * (NL * N)), 0, 1, {0: 0}, {2 * NX + 4: 0}, 0, set(), False, -1)
    assert found.path == GOLDEN


def test_budget_returns_the_nearest_state() -> None:
    found = maze.search(space([0] * (NL * N)), 0, 1, {0: 0}, {N - 1: 0}, 0, set(), False, 2)
    assert found.status == maze.BUDGET and found.used == 2 and found.nearest >= 0


GOLDEN: tuple[int, ...] = (0, 7, 14, 15, 16)


def test_window_doubles_until_the_detour_fits() -> None:
    blk = [0] * (NL * N)
    for layer in range(NL):
        for y in range(1, NY):
            blk[layer * N + y * NX + 3] = 1  # a wall with its only gap on row 0
    start, goal = 2 * NX, 2 * NX + 5
    whole = maze.search(space(blk), 0, 2, {start: 0}, {goal: 0}, 0, set(), False, -1)
    narrow = space(blk)
    narrow.window = 1  # rows 1..3 only: no path, so the margin doubles to the whole board
    got = maze.search(narrow, 0, 2, {start: 0}, {goal: 0}, 0, set(), False, -1)
    assert whole.status == got.status == maze.ROUTED
    assert got.path == whole.path
    assert got.used > whole.used  # the failed window counts too
    # a budget spent by the failed window is not given back
    low = maze.search(narrow, 0, 2, {start: 0}, {goal: 0}, 0, set(), False, whole.used)
    assert low.status == maze.BUDGET


def test_open_connection_names_its_nearest_path() -> None:
    blk = [0] * (NL * N)
    for layer in range(NL):
        for y in range(NY):
            blk[layer * N + y * NX + 3] = 1
    found = maze.search(space(blk), 0, 2, {2 * NX: 0}, {2 * NX + 5: 0}, 0, set(), False, -1)
    assert found.status == maze.NO_PATH
    assert found.near_path[0] == 2 * NX and found.near_path[-1] == found.nearest
