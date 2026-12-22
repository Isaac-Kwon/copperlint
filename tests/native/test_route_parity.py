"""The native routing kernel gives the bytes of the Python reference on random grids: walls and owned cells,
via sites, 1-3 rule classes, 1-4 layers, trace and pour nets, occupancy, budgets and both modes."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

pytest.importorskip("copperlint_native")

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from copperlint import _native  # noqa: E402
from copperlint.solver.route import maze  # noqa: E402
from copperlint.solver.route.grid import Grid  # noqa: E402
from copperlint.solver.route.negotiate import V2_DEFAULTS, route_grid2_py, route_grid_py  # noqa: E402
from copperlint.solver.route.obstacles import BLOCKED, RuleClass, stencils  # noqa: E402

pytestmark = pytest.mark.native

PITCH = 205_000


@st.composite
def kernel_input(draw: st.DrawFn) -> tuple[Any, ...]:
    nx, ny = draw(st.integers(1, 14)), draw(st.integers(1, 12))
    nl, nk = draw(st.integers(1, 4)), draw(st.integers(1, 3))
    n = nx * ny
    n_nets = draw(st.integers(0, 6))
    rng = np.random.default_rng(draw(st.integers(0, 2**32 - 1)))
    density = draw(st.sampled_from([0.0, 0.1, 0.25, 0.5]))

    def walls(shape: tuple[int, ...]) -> Any:
        values = rng.integers(1, n_nets + 2, size=shape).astype(np.uint32)
        values[rng.random(shape) < 0.5] = BLOCKED
        values[rng.random(shape) >= density] = 0
        return values

    sizes = st.sampled_from([150_000, 200_000, 500_000])
    classes = [
        RuleClass(draw(sizes), draw(sizes), draw(st.sampled_from([450_000, 800_000])), 300_000)
        for _ in range(nk)
    ]
    off, idx = stencils(Grid(0, 0, PITCH, nx, ny), classes, 5_000, 250_000)

    rows: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    meta: list[tuple[int, int, int, int]] = []
    for net in range(n_nets):
        for _ in range(draw(st.integers(0, 4))):
            for _ in range(draw(st.integers(0, 3))):
                g0 = draw(st.sampled_from([0, 0, 700, 2500]))
                rows.append((draw(st.integers(0, nl - 1)), draw(st.integers(0, n - 1)), g0))
            pin_ptr.append(len(rows))
        net_ptr.append(len(pin_ptr) - 1)
        pour = draw(st.sampled_from([0, 0, 0, 1 << (nl - 1), 1]))
        meta.append((draw(st.integers(0, nk - 1)), net + 1, pour, 0))
    occ = np.zeros((2, nk, nl + 1, ny, nx), dtype=np.uint16)
    occ[0][rng.random(occ[0].shape) < draw(st.sampled_from([0.0, 0.0, 0.1]))] = 1
    params = [
        maze.ORTH,
        maze.DIAG,
        maze.BEND45,
        maze.BEND90,
        draw(st.sampled_from([0, maze.VIA_COST])),
        maze.PRES0,
        maze.PRES_GROWTH,
        maze.HIST,
        draw(st.integers(0, 6)),
        draw(st.sampled_from([3, 50, maze.EXP_SEARCH])),
        draw(st.sampled_from([0, 0, 1, 40, 500])),
        draw(st.sampled_from([0, 0, 1])),
        draw(st.sampled_from([300, maze.HIST_CAP])),
        draw(st.sampled_from([600, maze.PRES_CAP])),
        draw(st.sampled_from([0, 3000, 10_000])),
        maze.pack_window(draw(st.sampled_from([0, 0, 1, 2, 5])), draw(st.sampled_from([0, 1, 3]))),
    ]
    return (
        nx,
        ny,
        nl,
        nk,
        walls((nk, nl, ny, nx)),
        walls((nk, ny, nx)),
        np.array([draw(st.sampled_from([1000, 3000])) for _ in range(nl)], dtype=np.int64),
        off,
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array(meta, dtype=np.int64).reshape(-1, 4),
        np.array(draw(st.permutations(range(n_nets))), dtype=np.int64),
        occ,
        np.array(params, dtype=np.int64),
    )


@settings(deadline=None)
@given(kernel_input())
def test_native_bytes_equal_the_reference(args: tuple[Any, ...]) -> None:
    want = route_grid_py(*args)
    assert want is not None
    got = _native.NATIVE.route_grid(*args)
    assert got == want
    assert maze.route_grid(*args) == want


@st.composite
def kernel_input2(draw: st.DrawFn) -> tuple[Any, ...]:
    """A v1 input with the 32 words of a v2 call: random shares and a bounded or unlimited budget, LNS off."""
    args = draw(kernel_input())
    shares = [draw(st.sampled_from([0, 1, 300, 500, 600, 800, 1000])) for _ in range(3)]
    params = np.array([*args[-1], 2, *shares, *V2_DEFAULTS[4:]], dtype=np.int64)
    return (*args[:-1], params, np.zeros(0, dtype=np.int64))


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input2())
def test_v2_two_hundred_grids(args: tuple[Any, ...]) -> None:
    """Format 2 bytes: native == Python reference (shares, units per stage, key, per-net part)."""
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    assert maze.route_grid2(*args) == want
    words = np.frombuffer(want, dtype=np.int64)
    assert sum(words[6:9]) == words[2]


@settings(deadline=None, max_examples=100, derandomize=True)
@given(kernel_input())
def test_v2_with_full_shares_is_v1(args: tuple[Any, ...]) -> None:
    """Shares of 1000 and no aux: the v2 per-net part is the v1 stream on an unlimited budget, and on a
    bounded one while the negotiate stage has units left. Once that stage is spent the v2 entry stops
    negotiating and the v1 entry runs on, as it always did, so the two may differ."""
    one = route_grid_py(*args)
    assert one is not None
    v2_params = np.array([*args[-1], *V2_DEFAULTS], dtype=np.int64)
    call = (*args[:-1], v2_params, np.zeros(0, dtype=np.int64))
    two = route_grid2_py(*call)  # pyright: ignore[reportCallIssue]
    assert two is not None
    budget = int(args[-1][10])
    if budget == 0 or np.frombuffer(two, dtype=np.int64)[6] < budget:  # word 6: negotiate units
        assert two[8 * 24 :] == one[8 * 5 :]  # 24 header words
    unlimited = args[-1].copy()
    unlimited[10] = 0
    call_one = (*args[:-1], unlimited)
    one_u = route_grid_py(*call_one)  # pyright: ignore[reportCallIssue]
    call_u = (*args[:-1], np.array([*unlimited, *V2_DEFAULTS], dtype=np.int64), np.zeros(0, dtype=np.int64))
    two_u = route_grid2_py(*call_u)  # pyright: ignore[reportCallIssue]
    assert one_u is not None and two_u is not None
    assert two_u[8 * 24 :] == one_u[8 * 5 :]
    assert _native.NATIVE.route_grid(*args) == one


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input())
def test_two_hundred_grids(args: tuple[Any, ...]) -> None:
    """The acceptance count of the search window and rip-up change: 200 grids whatever the profile."""
    assert _native.NATIVE.route_grid(*args) == route_grid_py(*args)


def test_window_and_ripup_change_something() -> None:
    """The new parameters are not dead: some grid gives other bytes with them than without."""
    differs = 0

    @settings(deadline=None, max_examples=200, derandomize=True, database=None)
    @given(kernel_input())
    def probe(args: tuple[Any, ...]) -> None:
        nonlocal differs
        plain = [*args[:-1], args[-1].copy()]
        plain[-1][15] = 0
        differs += route_grid_py(*plain) != route_grid_py(*args)

    probe()
    assert differs > 0


@st.composite
def kernel_input_lns(draw: st.DrawFn) -> tuple[Any, ...]:
    """A v2 input with the large-neighbourhood search on: random seed (negative too), set size, stall, start
    temperature, cooling and step cap, mode 0, the full shares."""
    args = draw(kernel_input())
    base = np.array(args[-1], dtype=np.int64)
    base[11] = 0
    seed = draw(st.integers(-(2**63), 2**63 - 1))
    extra = [
        draw(st.integers(1, 6)),
        draw(st.sampled_from([1, 3, 64])),
        draw(st.sampled_from([0, 1000, 65536])),
        draw(st.sampled_from([0, 8, 15, 16])),
        draw(st.sampled_from([1, 7, 10_000])),
    ]
    cap = draw(st.sampled_from([0, 1, 1000]))  # word 29: the LNS cap of an unlimited run, thousandths
    params = np.array([*base, 2, 600, 500, 800, 1, seed, *extra, 0, 0, cap, 0, 0], dtype=np.int64)
    return (*args[:-1], params, np.zeros(0, dtype=np.int64))


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input_lns())
def test_v2_with_lns_native_equals_python(args: tuple[Any, ...]) -> None:
    """Same routes, counters and draws: the header words, key and per-net part are byte-equal."""
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    words = np.frombuffer(want, dtype=np.int64)
    assert sum(words[6:9]) == words[2]
    assert words[9] == words[10] + words[11] + words[12]


@settings(deadline=None, max_examples=100, derandomize=True)
@given(kernel_input_lns())
def test_v2_warm_and_force_native_equals_python(args: tuple[Any, ...]) -> None:
    """A warm start from the routes of a first run, with the first net forced, gives the same bytes."""
    first = route_grid2_py(*args)
    assert first is not None
    warm: tuple[Any, ...] = (*args[:-1], np.array(warm_and_force(first), dtype=np.int64))
    want = route_grid2_py(*warm)  # type: ignore[arg-type]
    if want is None:
        assert _native.NATIVE.route_grid2(*warm) is None
        return
    assert _native.NATIVE.route_grid2(*warm) == want


def warm_and_force(first: bytes | bytearray, zones: list[int] | None = None) -> list[int]:
    """The ``aux`` of a warm start from the routes of ``first`` (a format 2 stream), the first net forced,
    then ``zones`` (a ``ZONES`` section) when given: the sections every exact-check round sends."""
    w = np.frombuffer(first, dtype=np.int64).tolist()
    body: list[int] = []
    at = 6 + w[5] + 1 + w[6 + w[5]]  # past the unit block and the key block
    at += 1 + w[at]  # past the term-state block
    for net in range(w[4]):
        n_conn = w[at + 1]
        body += [net, n_conn]
        at += 2
        for _ in range(n_conn):
            count = w[at + 2]
            body += w[at : at + 3 + 2 * count]
            at += 5 + 2 * count
    return [1, len(body), *body] + ([2, 1, 0] if w[4] else []) + (zones or [])


@st.composite
def zones_aux(draw: st.DrawFn, nx: int, ny: int, nl: int, n_nets: int) -> list[int]:
    """A random ``ZONES`` section: 1-3 zones of random cells on random layers, gate bands and windows,
    partition and body cost words, crossing weight on or off, cost or wall mode, and per net one relation per
    zone (none, walled or priced inside, walled or priced on the gate) with a pad-tree cost."""
    from copperlint.solver.route.zones import to_runs

    n = nx * ny
    rng = np.random.default_rng(draw(st.integers(0, 2**32 - 1)))
    nz = draw(st.integers(1, 3))
    body = [nz, draw(st.sampled_from([1, 2, 2])), draw(st.sampled_from([0, 500, 8000])), PITCH]
    for _ in range(nz):
        body.append(draw(st.integers(1, (1 << nl) - 1)))
        inside = rng.random(n) < draw(st.sampled_from([0.2, 0.5, 0.9]))
        gate = inside & (rng.random(n) < 0.5)
        window = rng.random(n) < 0.2
        for mask in (inside, gate, window):
            runs = to_runs(mask.reshape(ny, nx))
            body.append(len(runs))
            for start, length in runs:
                body += [start, length]
        kind = draw(st.sampled_from([0, 0, 1]))
        l0 = draw(st.sampled_from([0, 1_000_000, 35_000_000])) if kind == 0 else 1_000_000
        body += [
            draw(st.sampled_from([0, 65536, 589_824])),
            draw(st.sampled_from([0, 0, 65536])),
            draw(st.sampled_from([0, 100_000, 500_000])),
            l0,
            draw(st.integers(0, 2)),
            kind,
        ]
    for _ in range(n_nets):
        masks = [0, 0, 0, 0]
        for zi in range(nz):
            which = draw(st.sampled_from([-1, -1, 0, 0, 1, 2, 3]))
            if which >= 0:
                masks[which] |= 1 << zi
        body += masks + [draw(st.sampled_from([0, 0, 1000, 70_000])) for _ in range(nz)]
    return [4, len(body), *body]


@st.composite
def kernel_input_zones(draw: st.DrawFn) -> tuple[Any, ...]:
    """A v2 input (LNS off or on) with a random ``ZONES`` section."""
    args = draw(st.one_of(kernel_input2(), kernel_input_lns()))
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    aux = draw(zones_aux(nx, ny, nl, n_nets))
    return (*args[:-1], np.array(aux, dtype=np.int64))


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input_zones())
def test_v2_zones_native_equals_python(args: tuple[Any, ...]) -> None:
    """Walls, prices, the relaxed retry, the zone cost in the key and the relaxed count: byte-equal, LNS off
    and on, cost and wall mode."""
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    words = np.frombuffer(want, dtype=np.int64)
    assert words[5] == 10
    assert sum(words[6:9]) == words[2]
    assert words[15] >= 0


@settings(deadline=None, max_examples=150, derandomize=True)
@given(kernel_input_zones())
def test_v2_zones_with_warm_and_force_native_equals_python(args: tuple[Any, ...]) -> None:
    """Zones with a warm start and a forced net (every exact-check round sends the three): byte-equal; the
    warm routes are counted relaxed as the kernel's own."""
    first = route_grid2_py(*args)
    assert first is not None
    warm: tuple[Any, ...] = (*args[:-1], np.array(warm_and_force(first, args[-1].tolist()), dtype=np.int64))
    want = route_grid2_py(*warm)  # type: ignore[arg-type]
    if want is None:
        assert _native.NATIVE.route_grid2(*warm) is None
        return
    assert _native.NATIVE.route_grid2(*warm) == want
