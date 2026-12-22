from __future__ import annotations

import numpy as np

from copperlint.solver.route import maze
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.negotiate import route_grid2_py
from copperlint.solver.route.obstacles import RuleClass, stencils


def lns_args(nx: int, ny: int, nl: int, nets: list[tuple[int, int]], *, units: int = 0) -> tuple[object, ...]:
    """Two-pin nets (cell, cell on layer 0) on a free grid, one rule class, negotiation off (iterations 0), so
    the legal pass leaves the crossings open for the search."""
    off, idx = stencils(
        Grid(0, 0, 205_000, nx, ny), [RuleClass(150_000, 150_000, 450_000, 300_000)], 5_000, 250_000
    )
    rows = [(0, c, 0) for pair in nets for c in pair]
    params = [
        maze.ORTH, maze.DIAG, maze.BEND45, maze.BEND90, maze.VIA_COST, maze.PRES0, maze.PRES_GROWTH,
        maze.HIST,
        0, maze.EXP_SEARCH, units, 0, maze.HIST_CAP, maze.PRES_CAP, 0, maze.pack_window(2, 3),
    ]  # fmt: skip
    return (
        nx, ny, nl, 1,
        np.zeros((1, nl, ny, nx), dtype=np.uint32),
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000] * nl, dtype=np.int64),
        off, idx, np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.arange(2 * len(nets) + 1, dtype=np.int64),
        np.arange(0, 2 * len(nets) + 1, 2, dtype=np.int64),
        np.array([(0, i + 1, 0, 0) for i in range(len(nets))], dtype=np.int64).reshape(-1, 4),
        np.arange(len(nets), dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
    )  # fmt: skip


def v2_params(
    base: object,
    *,
    lns: int = 1,
    seed: int = 0,
    k: int = 4,
    stall: int = 64,
    max_steps: int = 10_000,
    cap: int = 0,
) -> np.ndarray:  # type: ignore[type-arg]
    return np.array(
        [*base, 2, 600, 500, 800, lns, seed, k, stall, 65536, 15, max_steps, 0, 0, cap, 0, 0],  # type: ignore[misc]
        dtype=np.int64,
    )


def words(stream: bytearray | None) -> list[int]:
    assert stream is not None
    return np.frombuffer(stream, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]


def run(args: tuple[object, ...], params: np.ndarray, aux: list[int] | None = None) -> bytearray | None:  # type: ignore[type-arg]
    return route_grid2_py(*args[:-1], params, np.array(aux or [], dtype=np.int64))  # type: ignore[arg-type]


def key_at(w: list[int]) -> int:
    """Where the key of a format 2 stream starts (its first word counts the open connections): past the unit
    block and the key's length word."""
    return 6 + w[5] + 1


def nets_at(w: list[int]) -> int:
    """Where the per-net part of a format 2 stream starts: past the unit block, the key block, the term-state
    block and the yield block, each read by its length word."""
    at = 6 + w[5]
    at += 1 + w[at]  # the key block
    at += 1 + w[at]  # term states
    at += 1 + w[at]  # nets that gave way
    return at
