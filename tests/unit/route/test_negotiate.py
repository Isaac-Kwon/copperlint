"""Two nets that cross resolve: both are routed and no cell stays over-used."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
from lns_helpers import nets_at
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect

from copperlint import _native
from copperlint.solver.route import maze, route_board
from copperlint.solver.route.budget import SHARES
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.negotiate import V2_DEFAULTS, route_grid2_py, route_grid_py
from copperlint.solver.route.obstacles import RuleClass, stencils
from copperlint.solver.wire import WireRules


def test_two_crossing_nets_resolve() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "A")], at=(2, 5)),
            PartSpec("R2", [PadSpec("1", (0, 0), "A")], at=(8, 5)),
            PartSpec("R3", [PadSpec("1", (0, 0), "B")], at=(5, 2)),
            PartSpec("R4", [PadSpec("1", (0, 0), "B")], at=(5, 8)),
        ],
        outline=rect(0, 0, 10, 10),
    )
    static, pl, rt = spec.build()
    res = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert [n.status for n in res.nets] == ["routed", "routed"]
    assert res.overused_final == 0


def test_route_is_repeatable_with_the_search_window_and_ripup() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec(f"R{i}", [PadSpec("1", (0, 0), name)], at=at)
            for i, (name, at) in enumerate(
                [("A", (1, 1)), ("A", (9, 9)), ("B", (1, 9)), ("B", (9, 1)), ("C", (5, 1)), ("C", (5, 9))]
            )
        ],
        outline=rect(0, 0, 10, 10),
    )
    static, pl, rt = spec.build()
    one = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    two = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert one == two
    assert all(n.status == "routed" for n in one.nets)


def _kernel_args(budget: int) -> tuple[object, ...]:
    """Two nets on a free 8 x 6 grid with two layers, one rule class."""
    nx, ny, nl = 8, 6, 2
    off, idx = stencils(
        Grid(0, 0, 205_000, nx, ny), [RuleClass(150_000, 150_000, 450_000, 300_000)], 5_000, 250_000
    )
    rows = np.array([(0, 0, 0), (0, 3 * nx + 5, 0), (0, 7, 0), (0, 5 * nx, 0)], dtype=np.int64)
    params = [
        maze.ORTH, maze.DIAG, maze.BEND45, maze.BEND90, maze.VIA_COST, maze.PRES0, maze.PRES_GROWTH,
        maze.HIST,
        4, maze.EXP_SEARCH, budget, 0, maze.HIST_CAP, maze.PRES_CAP, 0, maze.pack_window(2, 1),
    ]  # fmt: skip
    return (
        nx, ny, nl, 1,
        np.zeros((1, nl, ny, nx), dtype=np.uint32),
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000, 1000], dtype=np.int64),
        off, idx, rows,
        np.array([0, 1, 2, 3, 4], dtype=np.int64),
        np.array([0, 2, 4], dtype=np.int64),
        np.array([(0, 1, 0, 0), (0, 2, 0, 0)], dtype=np.int64),
        np.array([0, 1], dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
    )  # fmt: skip


def _words(stream: bytearray | None) -> list[int]:
    assert stream is not None
    return np.frombuffer(stream, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]


def test_format_two_wraps_the_format_one_nets() -> None:
    """Unlimited units: the v2 stream is the v1 stream behind a 26-word header whose units add up."""
    args = _kernel_args(0)
    one = _words(route_grid_py(*args))  # type: ignore[arg-type]
    v2_params = np.array([*args[-1], 2, 600, 500, 800, *V2_DEFAULTS[4:]], dtype=np.int64)  # type: ignore[misc]
    two = _words(route_grid2_py(*args[:-1], v2_params, np.zeros(0, dtype=np.int64)))  # type: ignore[arg-type]
    # no zones: nothing relaxed, no search skipped
    assert (two[0], two[5], two[15], two[16], two[17]) == (2, 11, 0, 0, 6)
    assert sum(two[6:9]) == two[2] == one[2]
    assert two[nets_at(two) :] == one[5:]
    assert two[18] == 0 and two[23] > 0  # no open connection, some tie-break cost
    assert nets_at(two) == 26  # no term state, no net gave way
    assert two[19:23] == [0, 0, 0, 0] and two[24] == two[25] == 0  # no HARD, soft or shape terms


def test_stage_units_never_exceed_the_budget() -> None:
    args = _kernel_args(60)
    v2_params = np.array([*args[-1], 2, 600, 500, 800, *V2_DEFAULTS[4:]], dtype=np.int64)  # type: ignore[misc]
    two = _words(route_grid2_py(*args[:-1], v2_params, np.zeros(0, dtype=np.int64)))  # type: ignore[arg-type]
    assert sum(two[6:9]) == two[2] <= 60
    assert two[6] <= 36  # 600 permille of 60


def test_v2_declines_unsupported_words() -> None:
    args = _kernel_args(0)
    good = [*args[-1], 2, 600, 500, 800, *V2_DEFAULTS[4:]]  # type: ignore[misc]
    none = np.zeros(0, dtype=np.int64)
    assert route_grid2_py(*args[:-1], np.array(good, dtype=np.int64), none) is not None  # type: ignore[arg-type]
    for at, value in ((16, 1), (17, 1001), (20, 2), (27, 1), (28, 1), (29, -1), (29, 10_001), (31, 1)):
        bad = list(good)
        bad[at] = value
        assert route_grid2_py(*args[:-1], np.array(bad, dtype=np.int64), none) is None  # type: ignore[arg-type]
    withaux = np.array([1, 0], dtype=np.int64)
    assert route_grid2_py(*args[:-1], np.array(good, dtype=np.int64), withaux) is None  # type: ignore[arg-type,call-arg]


def test_the_reference_declines_what_the_native_kernel_declines() -> None:
    """A repeated net in the order, cost words, layer multipliers and start costs out of range, pointers
    that run backwards and a stencil span past its offsets (also one whose two words overflow int64): the
    Python reference declines each, as the native kernel does (a negative via cost would keep its search
    from settling)."""
    kernels: list[Callable[..., Any]] = [route_grid_py]
    if _native.NATIVE is not None:
        kernels.append(_native.NATIVE.route_grid)
    args: list[Any] = list(_kernel_args(0))
    for kernel in kernels:
        assert kernel(*args) is not None
    params = args[-1]
    assert isinstance(params, np.ndarray)
    cases: list[tuple[int, Any]] = [(13, np.array([1, 1], dtype=np.int64))]
    for at, value in ((4, -1), (0, (1 << 24) + 1), (7, -5), (12, -1)):
        bad = params.copy()
        bad[at] = value
        cases.append((15, bad))
    cases.append((6, np.array([1000, -1], dtype=np.int64)))
    rows = np.array(args[9], dtype=np.int64)
    rows[1, 2] = (1 << 40) + 1
    cases.append((9, rows))
    cases.append((10, np.array([0, 2, 1, 3, 4], dtype=np.int64)))
    idx = np.array(args[8], dtype=np.int64)
    idx[0, 0, 0, 0] = (len(np.asarray(args[7])), 1)
    cases.append((8, idx))
    # two span words whose int64 sum wraps round to a negative number
    wrap = np.array(args[8], dtype=np.int64)
    wrap[0, 0, 0, 0] = (1 << 62, 1 << 62)
    cases.append((8, wrap))
    for at, value in cases:
        call = list(args)
        call[at] = value
        for kernel in kernels:
            assert kernel(*call) is None, (kernel, at)


def test_session_units_add_up() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "A")], at=(2, 5)),
            PartSpec("R2", [PadSpec("1", (0, 0), "A")], at=(8, 5)),
        ],
        outline=rect(0, 0, 10, 10),
    )
    static, pl, rt = spec.build()
    res = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert set(res.units) == set(SHARES)
    assert sum(res.units.values()) == res.expansions_used
    assert res.key.open == 0


def test_v2_stops_negotiating_when_its_share_is_spent() -> None:
    """A spent negotiate share ends the stage; each net enters the legal pass with a whole route or none."""
    args = _kernel_args(60)
    v2_params = np.array([*args[-1], 2, 100, 1000, 800, *V2_DEFAULTS[4:]], dtype=np.int64)  # type: ignore[misc]
    two = _words(route_grid2_py(*args[:-1], v2_params, np.zeros(0, dtype=np.int64)))  # type: ignore[arg-type,call-arg]
    assert two[6] <= 6  # 100 permille of 60
    assert sum(two[6:9]) == two[2]


def test_route_options_validate_the_shares() -> None:
    import pytest

    from copperlint.solver.route.plan import RouteOptions

    with pytest.raises(ValueError, match="share"):
        RouteOptions(shares={"negotiate": 1001})
    with pytest.raises(ValueError, match="share"):
        RouteOptions(shares={"nope": 5})
    assert RouteOptions(shares={"legal": 0}).shares == {"legal": 0}


def test_a_ripup_round_keeps_the_nets_that_never_give_way_ahead_of_failed_ones_that_may() -> None:
    """Failed nets first, then the rest, each in the old order; with yield factors every net below 1000 comes
    before every net at or above it."""
    from copperlint.solver.route.negotiate import ripup_order

    order = [3, 0, 2, 1, 4]
    assert ripup_order(order, {2, 4}, None) == [2, 4, 3, 0, 1]
    yields = [500, 2000, 1500, 500, 2000]
    assert ripup_order(order, {2, 4}, yields) == [3, 0, 2, 4, 1]
    assert ripup_order(order, {0, 4}, yields) == [0, 3, 4, 2, 1]
