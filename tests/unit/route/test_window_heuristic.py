"""The window terms of the search heuristic, on the Python reference: they change no path cost (the search
with them finds a path as cheap as the search with the box distance alone), the heuristic stays consistent
over every move of the walled search, and the guards: a zone layer with a multiplier below 1, the search box
of a connection that need not cross, and the mark of a relaxed retry that the cap set off."""

from __future__ import annotations

import random
from collections import deque
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from copperlint.solver.route import maze
from copperlint.solver.route.grid import DIRS, NO_DIR
from copperlint.solver.route.maze import BUDGET, ROUTED, Reach, Space, ZoneCells, ZoneQ
from copperlint.solver.route.obstacles import BLOCKED

OWNER, OTHER = 5, 7


def path_cost(sp: Space, path: Any, sources: dict[int, int], targets: dict[int, int], zone: ZoneQ) -> int:
    """The cost the search gives ``path`` (class 0): steps, bends, vias, history, crowding, zone prices."""
    n, nl = sp.nx * sp.ny, sp.nl
    g = sources[path[0]]
    d = NO_DIR
    for a, b in zip(path, path[1:], strict=False):
        (la, ca), (lb, cb) = divmod(a, n), divmod(b, n)
        if la != lb:
            crowd = sp.occ[nl * n + ca]
            g += sp.via * (1000 + sp.hist[nl * n + ca]) * (1000 + sp.pres * crowd) // 10**6
            g += zone.price(lb, cb, sp.orth)
            d = NO_DIR
            continue
        nd = DIRS.index((cb % sp.nx - ca % sp.nx, cb // sp.nx - ca // sp.nx))
        bend = 0
        if d != NO_DIR:
            turn = min((nd - d) % 8, 8 - (nd - d) % 8)
            bend = (0, sp.bend45, sp.bend90)[turn]
        step = sp.diag if nd & 1 else sp.orth
        g += (step + bend) * sp.layer_mult[la] * (1000 + sp.hist[b]) * (1000 + sp.pres * sp.occ[b]) // 10**9
        g += zone.price(la, cb, step)
        d = nd
    return g + targets[path[-1]]


def case(seed: int) -> tuple[Space, ZoneQ, dict[int, int], dict[int, int]]:
    """One net on a 4..9 x 4..8 board of 1-3 layers: 1-2 zones (rectangles, now and then random cells) with
    a gate band inside, outside, on both sides or at random, opened at a few cells; obstacles and foreign
    cells, layers off a zone mostly closed, history and crowding, layer multipliers 0.5, 1 and 3."""
    rng = random.Random(seed)
    nx, ny = rng.randint(4, 9), rng.randint(4, 8)
    nl = rng.choice([1, 1, 2, 2, 3])
    n = nx * ny
    nz = rng.choice([1, 1, 1, 2])
    lmask, zin, zgate = [0] * nl, [0] * n, [0] * n
    blk = np.zeros((1, nl, n), dtype=np.uint32)
    for li in range(nl):
        p_free = rng.choice([0.7, 0.85, 0.95, 1.0])
        for c in range(n):
            if rng.random() > p_free:
                blk[0, li, c] = rng.choice([BLOCKED, OTHER, OWNER])

    def ring(mask: list[bool], want: bool) -> list[bool]:
        out = [False] * n
        for c in range(n):
            y, x = divmod(c, nx)
            out[c] = mask[c] == want and any(
                0 <= x + dx < nx and 0 <= y + dy < ny and mask[(y + dy) * nx + x + dx] != want
                for dx, dy in DIRS
            )
        return out

    for zi in range(nz):
        bit = 1 << zi
        layers = [li for li in range(nl) if rng.random() < 0.75] or [0]
        if rng.random() < 0.5:
            layers = list(range(nl))
        for li in layers:
            lmask[li] |= bit
        inside = [False] * n
        for _ in range(rng.choice([1, 1, 2])):
            ax, bx = sorted((rng.randint(0, nx - 1), rng.randint(0, nx - 1)))
            ay, by = sorted((rng.randint(0, ny - 1), rng.randint(0, ny - 1)))
            for y in range(ay, by + 1):
                for x in range(ax, bx + 1):
                    inside[y * nx + x] = True
        if rng.random() < 0.15:
            inside = [rng.random() < 0.5 for _ in range(n)]
        mode = rng.choice(["inner", "inner", "inner", "outer", "random", "both"])
        if mode == "random":
            gate = [rng.random() < 0.3 for _ in range(n)]
        else:
            a = ring(inside, True) if mode != "outer" else [False] * n
            b = ring(inside, False) if mode != "inner" else [False] * n
            gate = [a[c] or b[c] for c in range(n)]
        band = [c for c in range(n) if gate[c]]
        rng.shuffle(band)
        for c in band[: rng.choice([1, 1, 2, 3, 5])]:
            gate[c] = False
            if rng.random() < 0.5:  # a wider window
                y, x = divmod(c, nx)
                for dx, dy in DIRS:
                    if 0 <= x + dx < nx and 0 <= y + dy < ny and rng.random() < 0.5:
                        gate[(y + dy) * nx + x + dx] = False
        for c in range(n):
            zin[c] |= bit * inside[c]
            zgate[c] |= bit * gate[c]
    for li in range(nl):
        if any(not lmask[li] >> zi & 1 for zi in range(nz)) and rng.random() < 0.75:
            blk[0, li, :] = rng.choice([BLOCKED, BLOCKED, OTHER])
    full = (1 << nz) - 1
    wall_gate = rng.randint(1, full)
    wall_in = rng.choice([0, 0, 0, rng.randint(0, full)])
    price_in = rng.randint(0, full) & ~wall_in
    price_gate = rng.randint(0, full) & ~wall_gate
    hist, occ = [0] * ((nl + 1) * n), [0] * ((nl + 1) * n)
    if rng.random() < 0.5:
        for i in range(len(hist)):
            if rng.random() < 0.2:
                hist[i] = rng.choice([200, 400, 5000])
            if rng.random() < 0.1:
                occ[i] = rng.choice([1, 2])
    via_ok = [0 if rng.random() < 0.85 else BLOCKED for _ in range(n)]
    states = nl * n
    sources = {rng.randrange(states): rng.choice([0, 0, 300]) for _ in range(rng.choice([1, 1, 2, 4]))}
    targets = {rng.randrange(states): rng.choice([0, 0, 500]) for _ in range(rng.choice([1, 1, 2, 3]))}
    exempt = set(targets) | set(list(sources)[: rng.randint(0, len(sources))])
    exempt |= {rng.randrange(states) for _ in range(rng.choice([0, 0, 1, 3]))}
    mult = [rng.choice([1000, 1000, 1000, 3000, 500]) for _ in range(nl)]
    orth, diag = rng.choice([(1000, 1414), (1000, 1414), (1000, 1000), (1000, 2000), (3, 4), (1, 2)])
    sp = Space(
        nx,
        ny,
        nl,
        blk.reshape(-1).tolist(),
        via_ok,
        occ,
        hist,
        mult,
        rng.choice([0, 500]),
        orth,
        diag,
        rng.choice([0, 200]),
        rng.choice([0, 1000]),
        rng.choice([0, 1, 8000]),
        10**9,
        0,
        0,
    )
    cells = ZoneCells(zin, zgate, [0] * n, lmask, rng.choice([0, 8000]), 100_000)
    cells = maze.window_maps(
        cells, nz, [(0, wall_gate)], blk.reshape(1, nl, ny, nx), 1, nx, ny, orth, diag, mult
    )
    return sp, ZoneQ(cells, wall_in, wall_gate, price_in, price_gate, frozenset(exempt)), sources, targets


def terms_of(sp: Space, zq: ZoneQ, sources: dict[int, int], targets: dict[int, int]) -> Any:
    return maze._window_terms(zq, 0, OWNER, sources, targets, sp.nx * sp.ny, sp.nl)


def test_the_window_terms_change_no_path_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    """600 boards: where a search takes window terms, it ends as the search without them (box distance only)
    and its path costs the same, so the terms never overestimate on a way the search can take."""
    real = maze._window_terms
    with_terms = routed = 0
    for seed in range(600):
        sp, zq, sources, targets = case(seed)
        if not terms_of(sp, zq, sources, targets):
            continue
        with_terms += 1
        box = (0, sp.nx - 1, 0, sp.ny - 1)
        got = maze._search(sp, 0, OWNER, sources, targets, 0, set(), False, -1, box, zq, None)
        monkeypatch.setattr(maze, "_window_terms", lambda *a, **k: [])
        plain = maze._search(sp, 0, OWNER, sources, targets, 0, set(), False, -1, box, zq, None)
        monkeypatch.setattr(maze, "_window_terms", real)
        assert got.status == plain.status, seed
        if got.status == ROUTED:
            routed += 1
            costs = [path_cost(sp, f.path, sources, targets, zq) for f in (got, plain)]
            assert costs[0] == costs[1], (seed, costs)
            assert got.used <= plain.used or costs[0] == costs[1]
    assert with_terms >= 60 and routed >= 30, (with_terms, routed)


def test_the_heuristic_with_window_terms_is_consistent() -> None:
    """Over every move the walled search can make from its sources (``Reach``), the heuristic (the box
    distance and the window terms) drops by at most the least cost of the move."""
    checked = above_box = 0
    for seed in range(400):
        sp, zq, sources, targets = case(seed)
        wins = terms_of(sp, zq, sources, targets)
        if not wins:
            continue
        nx, n = sp.nx, sp.nx * sp.ny
        cells = [t % n for t in targets]
        x0, x1 = min(c % nx for c in cells), max(c % nx for c in cells)
        y0, y1 = min(c // nx for c in cells), max(c // nx for c in cells)
        zin = zq.cells.zin

        def box(
            c: int, nx: int = nx, x0: int = x0, x1: int = x1, y0: int = y0, y1: int = y1, sp: Space = sp
        ) -> int:
            y, x = divmod(c, nx)
            dx = max(x0 - x, x - x1, 0)
            dy = max(y0 - y, y - y1, 0)
            return sp.orth * (max(dx, dy) - min(dx, dy)) + sp.diag * min(dx, dy)

        def h(s: int, n: int = n, wins: Any = wins, zin: Any = zin) -> int:
            c = s % n
            out = box(c)
            for bit, inside, e, near, far in wins:
                if bool(zin[c] & bit) != inside:
                    if far[c] != maze.UNREACHED:
                        out = max(out, far[c] + e)
                elif near[c] < e:
                    out = max(out, e - near[c])
            return out

        flood = Reach(sp, 0, OWNER, False, zq)
        seen = set(sources)
        queue = deque(sources)
        while queue:
            s = queue.popleft()
            for s2 in flood._moves(s):
                if s // n != s2 // n:
                    cost = sp.via
                else:
                    diagonal = s % n % nx != s2 % n % nx and s % n // nx != s2 % n // nx
                    cost = (sp.diag if diagonal else sp.orth) * sp.layer_mult[s // n] // 1000
                assert h(s) <= cost + h(s2), (seed, divmod(s, n), divmod(s2, n))
                checked += 1
                above_box += h(s) > box(s % n)
                if s2 not in seen:
                    seen.add(s2)
                    queue.append(s2)
    assert checked > 2000 and above_box > 200, (checked, above_box)


NX, NY = 30, 10
N = NX * NY


def side_board(mult: int = 1000, window: int = 2) -> tuple[Space, ZoneQ]:
    """One layer of 30 x 10: the zone holds columns 0..9, its gate band is column 9 but row 0 (the one
    portal, at the top), and the net is walled on the band."""
    zin = [int(c % NX <= 9) for c in range(N)]
    zgate = [int(c % NX == 9 and c // NX != 0) for c in range(N)]
    sp = Space(
        NX,
        NY,
        1,
        [0] * N,
        [0] * N,
        [0] * (2 * N),
        [0] * (2 * N),
        [mult],
        0,
        1000,
        1414,
        0,
        0,
        8000,
        10**9,
        0,
        window,
    )
    cells = ZoneCells(zin, zgate, [0] * N, [1], 8000, 100_000)
    cells = maze.window_maps(
        cells, 1, [(0, 1)], np.zeros((1, 1, NY, NX), dtype=np.uint32), 1, NX, NY, 1000, 1414, [mult]
    )
    return sp, ZoneQ(cells, 0, 1, 0, 0, frozenset())


def at(x: int, y: int) -> int:
    return y * NX + x


def test_the_portals_join_the_search_box_only_when_the_connection_must_cross() -> None:
    sp, zq = side_board()
    assert zq.cells.portal == ((at(9, 0),),)
    args: tuple[Any, ...] = (0, set(), False, -1, zq)
    crossing = maze._windows(sp, 0, OWNER, {at(14, 8): 0}, {at(5, 8): 0}, *args)
    assert crossing.status == ROUTED and crossing.bounds == (3, 16, 0, 9), "the box holds the portal's row"
    assert at(9, 0) in crossing.path
    same = maze._windows(sp, 0, OWNER, {at(7, 8): 0}, {at(2, 8): 0}, *args)
    assert same.status == ROUTED and same.bounds == (0, 9, 6, 9), "both inside: the box of the pins"
    # a tree with a source on each side reaches the target without a crossing: no portal in the box
    either = maze._windows(sp, 0, OWNER, {at(14, 8): 0, at(7, 8): 0}, {at(2, 8): 0}, *args)
    assert either.status == ROUTED and either.bounds == (0, 16, 6, 9)
    assert maze._forced_zones(zq, 0, OWNER, {at(14, 8): 0, at(7, 8): 0}, {at(2, 8): 0}, N, 1) == [0]


def test_a_zone_layer_with_a_multiplier_below_one_gets_no_window_map() -> None:
    """A move on such a layer costs less than its step, so the terms could overestimate: no map, no term."""
    sp, zq = side_board(mult=500)
    assert not any(zq.cells.portal) and not terms_of(sp, zq, {at(14, 8): 0}, {at(5, 8): 0})
    found = maze._windows(sp, 0, OWNER, {at(14, 8): 0}, {at(5, 8): 0}, 0, set(), False, -1, zq)
    assert found.status == ROUTED and at(9, 0) in found.path, "the wall still sends it through the opening"
    sp, zq = side_board(mult=3000)
    assert zq.cells.portal == ((at(9, 0),),) and terms_of(sp, zq, {at(14, 8): 0}, {at(5, 8): 0})


def test_a_relaxed_retry_set_off_by_the_cap_is_marked() -> None:
    sp, zq = side_board(window=0)
    sources, targets = {at(14, 8): 0}, {at(5, 8): 0}
    free = maze.search(sp, 0, OWNER, sources, targets, 0, set(), False, -1, zq)
    assert free.status == ROUTED and not free.capped and at(9, 0) in free.path
    tight = replace(
        sp, exp_search=2 * free.used - 2
    )  # the walled search may take one unit less than it needs
    capped = maze.search(tight, 0, OWNER, sources, targets, 0, set(), False, -1, zq)
    assert capped.capped and capped.status in (ROUTED, BUDGET)
    assert capped.status != ROUTED or at(9, 8) in capped.path, "the retry goes through the wall"
    # a wall with no opening: the retry follows a search that found no path, not one the cap ended
    closed = ZoneQ(replace(zq.cells, zgate=[int(c % NX == 9) for c in range(N)]), 0, 1, 0, 0, frozenset())
    through = maze.search(sp, 0, OWNER, sources, targets, 0, set(), False, -1, closed)
    assert through.status == ROUTED and not through.capped
