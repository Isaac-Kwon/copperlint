"""The native routing kernel gives the bytes of the Python reference on random grids: walls and owned cells,
via sites, 1-3 rule classes, 1-4 layers, trace and pour nets, occupancy, budgets and both modes."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

pytest.importorskip("copperlint_native")

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from lns_helpers import nets_at  # noqa: E402

from copperlint import _native  # noqa: E402
from copperlint.solver.route import maze  # noqa: E402
from copperlint.solver.route.grid import Grid  # noqa: E402
from copperlint.solver.route.negotiate import V2_DEFAULTS, route_grid2_py, route_grid_py  # noqa: E402
from copperlint.solver.route.obstacles import BLOCKED, RuleClass, stencils  # noqa: E402

pytestmark = pytest.mark.native

PITCH = 205_000


def _ints(stream: bytes | bytearray) -> list[int]:
    return np.frombuffer(stream, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]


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
        assert two[8 * nets_at(_ints(two)) :] == one[8 * 5 :]  # the header words
    unlimited = args[-1].copy()
    unlimited[10] = 0
    call_one = (*args[:-1], unlimited)
    one_u = route_grid_py(*call_one)  # pyright: ignore[reportCallIssue]
    call_u = (*args[:-1], np.array([*unlimited, *V2_DEFAULTS], dtype=np.int64), np.zeros(0, dtype=np.int64))
    two_u = route_grid2_py(*call_u)  # pyright: ignore[reportCallIssue]
    assert one_u is not None and two_u is not None
    assert two_u[8 * nets_at(_ints(two_u)) :] == one_u[8 * 5 :]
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
    at += 1 + w[at]  # past the yield block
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
def zones_aux(draw: st.DrawFn, nx: int, ny: int, nl: int, n_nets: int, cross: bool = False) -> list[int]:
    """A random ``ZONES`` section: 1-3 zones of random cells on random layers, gate bands and windows,
    partition and body cost words, crossing weight on or off, cost or wall mode, and per net one relation per
    zone (none, walled or priced inside, walled or priced on the gate) with a pad-tree cost. With ``cross``
    a ``CROSS`` section follows: per zone a fold length and random outline cells (interior cells among
    them)."""
    from copperlint.solver.route.zones import to_runs

    n = nx * ny
    rng = np.random.default_rng(draw(st.integers(0, 2**32 - 1)))
    nz = draw(st.integers(1, 3))
    body = [nz, draw(st.sampled_from([1, 2, 2])), draw(st.sampled_from([0, 500, 8000])), PITCH]
    outline: list[int] = []
    for _ in range(nz):
        body.append(draw(st.integers(1, (1 << nl) - 1)))
        inside = rng.random(n) < draw(st.sampled_from([0.2, 0.5, 0.9]))
        if cross:
            on = (~inside | (rng.random(n) < 0.2)) & (rng.random(n) < draw(st.sampled_from([0.0, 0.2, 0.5])))
            on_runs = to_runs(on.reshape(ny, nx))
            outline += [draw(st.sampled_from([0, 0, 1, PITCH, 3 * PITCH, 40 * PITCH])), len(on_runs)]
            for start, length in on_runs:
                outline += [start, length]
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
            65536 if cross else draw(st.sampled_from([0, 0, 65536])),
            draw(st.sampled_from([0, 100_000, 500_000])),
            l0,
            draw(st.integers(0, 2)),
            kind,
        ]
    for _ in range(n_nets):
        masks = [0, 0, 0, 0]
        for zi in range(nz):
            which = draw(st.sampled_from([1, 3, 3, 3, 0, 2] if cross else [-1, -1, 0, 0, 1, 2, 3]))
            if which >= 0:
                masks[which] |= 1 << zi
        body += masks + [draw(st.sampled_from([0, 0, 1000, 70_000])) for _ in range(nz)]
    return [4, len(body), *body] + ([7, len(outline), *outline] if cross else [])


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
    assert words[5] == 11
    assert sum(words[6:9]) == words[2]
    assert words[15] >= 0


@st.composite
def kernel_input_crossings(draw: st.DrawFn) -> tuple[Any, ...]:
    """A v2 input (LNS off or on) with random ``ZONES`` and ``CROSS`` sections."""
    args = draw(st.one_of(kernel_input2(), kernel_input_lns()))
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    aux = draw(zones_aux(nx, ny, nl, n_nets, cross=True))
    return (*args[:-1], np.array(aux, dtype=np.int64))


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input_crossings())
def test_v2_crossings_native_equals_python(args: tuple[Any, ...]) -> None:
    """The crossing count with outline cells and fold lengths (``CROSS``), in the key at every compare
    point: byte-equal, LNS off and on, cost and wall mode, also from a warm start with a forced net."""
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    warm: tuple[Any, ...] = (*args[:-1], np.array(warm_and_force(want, args[-1].tolist()), dtype=np.int64))
    again = route_grid2_py(*warm)  # type: ignore[arg-type]
    assert _native.NATIVE.route_grid2(*warm) == again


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


@st.composite
def yield_aux(draw: st.DrawFn, n_nets: int) -> list[int]:
    """A random ``NET_YIELD`` section: per net a factor of the kernel's range or none (1000)."""
    body: list[int] = []
    for net in range(n_nets):
        factor = draw(st.sampled_from([1000, 1000, 250, 500, 999, 1500, 2000, 4000]))
        if factor != 1000:
            body += [net, factor]
    return [5, len(body), *body]


@st.composite
def kernel_input_yield(draw: st.DrawFn) -> tuple[tuple[Any, ...], list[int]]:
    """A zones input with a ``NET_YIELD`` section (also returned), sometimes with iterations enough to
    stall."""
    args = draw(kernel_input_zones())
    params = args[-2].copy()
    params[8] = draw(st.sampled_from([int(params[8]), 12, 30]))
    section = draw(yield_aux(args[12].shape[0]))
    return (*args[:-2], params, np.array([*args[-1].tolist(), *section], dtype=np.int64)), section


def gave_way(stream: bytes | bytearray) -> list[int]:
    """The yield block of a format 2 stream: the nets that gave way."""
    w = np.frombuffer(stream, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]
    at = 6 + w[5] + 7
    at += 1 + w[at]
    return w[at + 1 : at + 1 + w[at]]


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input_yield())
def test_v2_yield_native_equals_python(case: tuple[tuple[Any, ...], list[int]]) -> None:
    """Per-net present prices, the stall rule (a net gives way or negotiation stops), the LNS blame order
    and the yield block: byte-equal, LNS off and on, cost and wall mode."""
    args, section = case
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    gave = gave_way(want)
    assert gave == sorted(set(gave))
    factor = dict(zip(section[2::2], section[3::2], strict=True))
    assert all(factor.get(net, 1000) >= 1000 for net in gave), "a factor below 1000 never gives way"


@settings(deadline=None, max_examples=100, derandomize=True)
@given(kernel_input_yield())
def test_v2_yield_with_warm_and_force_native_equals_python(case: tuple[tuple[Any, ...], list[int]]) -> None:
    """A warm start (no negotiation, so nobody gives way) with zones and yields: byte-equal."""
    args, _ = case
    first = route_grid2_py(*args)
    assert first is not None
    warm: tuple[Any, ...] = (*args[:-1], np.array(warm_and_force(first, args[-1].tolist()), dtype=np.int64))
    want = route_grid2_py(*warm)  # type: ignore[arg-type]
    if want is None:
        assert _native.NATIVE.route_grid2(*warm) is None
        return
    assert _native.NATIVE.route_grid2(*warm) == want
    assert gave_way(want) == []


def walled_tree_case(seed: int, yields: bool) -> tuple[Any, ...]:
    """1-3 nets of 2-4 pins on a 7 x 5 grid of 1-3 layers (blocked cells per layer, blocked via sites, a pin
    on one or two layers, sometimes a via halo), one walled zone on some layers: the stage-1 flood of a net
    often starts from a tree that holds a walled state. With ``yields`` a random ``NET_YIELD`` section."""
    import random

    from copperlint.solver.route.grid import DIRS

    rng = random.Random(seed)
    nx, ny = 7, 5
    n = nx * ny
    nl = rng.randint(1, 3)
    sizes = [rng.randint(2, 4) for _ in range(rng.randint(1, 3))]
    cells = rng.sample(range(n), sum(sizes))
    density = rng.choice([0.1, 0.25, 0.4])
    blk = [BLOCKED if rng.random() < density and c % n not in cells else 0 for c in range(nl * n)]
    via_p = rng.choice([0.0, 0.3, 0.7])
    via = [BLOCKED if rng.random() < via_p else 0 for _ in range(n)]
    off: list[int] = []
    idx = np.zeros((4, 1, 1, 9, 2), dtype=np.int64)
    for d, (dx, dy) in enumerate(DIRS):
        idx[0, 0, 0, d] = (len(off) // 2, 2)
        off += [0, 0, dx, dy]
    if rng.random() < 0.5:
        halo = [v for dx in (-1, 0, 1) for dy in (-1, 0, 1) for v in (dx, dy)]
        idx[3, 0, 0, 8] = (len(off) // 2, 9)
        off += halo
    rows: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    at = 0
    for size in sizes:
        for c in cells[at : at + size]:
            for layer in sorted(rng.sample(range(nl), rng.randint(1, min(2, nl)))):
                rows.append((layer, c, 0))
            pin_ptr.append(len(rows))
        at += size
        net_ptr.append(net_ptr[-1] + size)
    n_nets = len(sizes)
    density = rng.choice([0.2, 0.4, 0.6])
    inside = [c for c in range(n) if rng.random() < density]
    runs: list[int] = []
    for c in inside:
        if runs and runs[-2] + runs[-1] == c:
            runs[-1] += 1
        else:
            runs += [c, 1]
    body = [1, 2, 8000, PITCH, rng.randint(1, (1 << nl) - 1), len(runs) // 2, *runs, 0, 0]
    body += [65536, 0, 0, 1_000_000, 0, 0]
    for _ in range(n_nets):
        body += [rng.choice([1, 1, 0]), 0, 0, 0, 0]
    aux = [4, len(body), *body]
    if yields:
        ys = [v for net in range(n_nets) for v in (net, rng.choice([250, 500, 1500, 2000, 4000]))]
        aux += [5, len(ys), *ys]
    params = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, rng.choice([6, 30]), 2_000_000, 0, 0]
    params += [1_000_000, 1_000_000, 0, 0, 2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
    return (
        nx,
        ny,
        nl,
        1,
        np.array(blk, dtype=np.uint32).reshape(1, nl, ny, nx),
        np.array(via, dtype=np.uint32).reshape(1, ny, nx),
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array([(0, i + 1, 0, 0) for i in range(n_nets)], dtype=np.int64).reshape(-1, 4),
        np.arange(n_nets, dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )


@settings(deadline=None, max_examples=200, derandomize=True)
@given(st.integers(0, 2**32 - 1), st.booleans())
def test_v2_walled_trees_native_equals_python(seed: int, yields: bool) -> None:
    """Several nets of several pins on several layers in one walled zone, with and without yields: the
    stage-1 flood from a tree with walled states, the relaxed retry and the stall rule are byte-equal."""
    args = walled_tree_case(seed, yields)
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want


def crossing_case(seed: int, cross: bool = True) -> tuple[Any, ...]:
    """1-3 nets of 2-3 pins on a 9 x 7 grid of 1-2 layers (some blocked cells) and a rectangular zone: its
    interior a rectangle, its gate band the interior's border cells, a window over a few border cells, and
    (with ``cross``) a ``CROSS`` section that puts the cells around the rectangle on its outline and folds
    runs below 0 to 5 pitches. Each net is priced or walled on the gate band (crossing weight 1.0), so routes
    cross the outline in and out, along it and in its window."""
    import random

    from copperlint.solver.route.grid import DIRS

    rng = random.Random(seed)
    nx, ny = 9, 7
    n = nx * ny
    nl = rng.randint(1, 2)
    x0, x1 = rng.randint(1, 3), rng.randint(5, 7)
    y0, y1 = rng.randint(1, 2), rng.randint(4, 5)
    inside = [y * nx + x for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
    gate = [c for c in inside if c % nx in (x0, x1) or c // nx in (y0, y1)]
    ring = [
        y * nx + x
        for y in range(y0 - 1, y1 + 2)
        for x in range(x0 - 1, x1 + 2)
        if 0 <= x < nx and 0 <= y < ny and not (x0 <= x <= x1 and y0 <= y <= y1)
    ]
    window = rng.sample(gate, rng.randint(0, 3))
    window += [c for c in ring if any(abs(c % nx - w % nx) + abs(c // nx - w // nx) == 1 for w in window)]
    sizes = [rng.randint(2, 3) for _ in range(rng.randint(1, 3))]
    cells = rng.sample(range(n), sum(sizes))
    blk = [BLOCKED if rng.random() < 0.1 and c % n not in cells else 0 for c in range(nl * n)]
    off: list[int] = []
    idx = np.zeros((4, 1, 1, 9, 2), dtype=np.int64)
    for d, (dx, dy) in enumerate(DIRS):
        idx[0, 0, 0, d] = (len(off) // 2, 2)
        off += [0, 0, dx, dy]
    rows: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    at = 0
    for size in sizes:
        for c in cells[at : at + size]:
            rows.append((rng.randrange(nl), c, 0))
            pin_ptr.append(len(rows))
        at += size
        net_ptr.append(net_ptr[-1] + size)
    n_nets = len(sizes)

    def runs_of(cs: list[int]) -> list[int]:
        out: list[int] = []
        for c in sorted(set(cs)):
            if out and out[-2] + out[-1] == c:
                out[-1] += 1
            else:
                out += [c, 1]
        return [len(out) // 2, *out]

    body = [1, rng.choice([1, 2, 2]), rng.choice([0, 500, 8000]), PITCH, (1 << nl) - 1]
    body += [*runs_of(inside), *runs_of(gate), *runs_of(window), 0, 65536, 0, 1_000_000, 0, 0]
    for _ in range(n_nets):
        body += [*rng.choice([(0, 0, 0, 1), (0, 0, 0, 1), (0, 1, 0, 0), (0, 0, 0, 0)]), 0]
    aux = [4, len(body), *body]
    if cross:
        on = runs_of(ring)
        fold = rng.choice([0, 1, PITCH, 2 * PITCH, 5 * PITCH])
        aux += [7, 1 + len(on), fold, *on]
    params = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, rng.choice([6, 30]), 2_000_000, 0, 0]
    params += [1_000_000, 1_000_000, 0, 0, 2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
    return (
        nx,
        ny,
        nl,
        1,
        np.array(blk, dtype=np.uint32).reshape(1, nl, ny, nx),
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array([(0, i + 1, 0, 0) for i in range(n_nets)], dtype=np.int64).reshape(-1, 4),
        np.arange(n_nets, dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )


def test_v2_crossings_of_a_rectangle_native_equals_python() -> None:
    """300 rectangle zones with outline cells and fold lengths: byte-equal; the ``CROSS`` section changes
    the key (the crossing count) in some of them, so the cases reach the count."""
    changed = 0
    for seed in range(300):
        args = crossing_case(seed)
        want = route_grid2_py(*args)
        assert want is not None
        assert _native.NATIVE.route_grid2(*args) == want, seed
        changed += want != route_grid2_py(*crossing_case(seed, cross=False))
    assert changed >= 10, changed


def contested_case(seed: int) -> tuple[tuple[Any, ...], list[int] | None, list[int]]:
    """2-4 two-pin nets from the left to the right edge of a 9..13 x 4..7 grid of 1-2 layers and 1-2 rule
    classes, a zone over every row but one or two (between the outer columns), most nets walled from it, so
    the walled nets contest the free rows; sometimes blocked cells and via sites, a via halo, a permuted
    order, random yield factors, 6 / 12 / 30 iterations, a bounded budget, LNS on. Returns the call, the
    factors (None without a yield section) and the wall bits."""
    import random

    from copperlint.solver.route.grid import DIRS

    rng = random.Random(seed)
    nx, ny = rng.randint(9, 13), rng.randint(4, 7)
    n = nx * ny
    nl = rng.randint(1, 2)
    nk = rng.choice([1, 1, 2])
    m = rng.randint(2, min(4, ny))
    off: list[int] = []
    idx = np.zeros((4, nk, nk, 9, 2), dtype=np.int64)
    halo = rng.random() < 0.3
    for a in range(nk):
        for b in range(nk):
            for d, (dx, dy) in enumerate(DIRS):
                idx[0, a, b, d] = (len(off) // 2, 2)
                off += [0, 0, dx, dy]
            if halo:
                idx[3, a, b, 8] = (len(off) // 2, 9)
                off += [v for dx in (-1, 0, 1) for dy in (-1, 0, 1) for v in (dx, dy)]
    left, right = rng.sample(range(ny), m), rng.sample(range(ny), m)
    rows: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    pins: set[int] = set()
    for k in range(m):
        for c in (left[k] * nx, right[k] * nx + nx - 1):
            pins.add(c)
            for layer in sorted(rng.sample(range(nl), rng.randint(1, nl))):
                rows.append((layer, c, 0))
            pin_ptr.append(len(rows))
        net_ptr.append(net_ptr[-1] + 2)
    dens = rng.choice([0.0, 0.0, 0.05])
    blk = np.zeros((nk, nl, ny, nx), dtype=np.uint32)
    for layer in range(nl):
        for c in range(n):
            if c not in pins and rng.random() < dens:
                blk[:, layer, c // nx, c % nx] = BLOCKED
    via = np.zeros((nk, ny, nx), dtype=np.uint32)
    for c in range(n):
        if rng.random() < rng.choice([0.0, 0.3]):
            via[:, c // nx, c % nx] = BLOCKED
    free = set(rng.sample(range(ny), rng.randint(1, 2)))
    runs: list[int] = []
    for y in range(ny):
        if y not in free:
            runs += [y * nx + 1, nx - 2]
    lmask = (1 << nl) - 1 if rng.random() < 0.7 else rng.randint(1, (1 << nl) - 1)
    body = [1, 2, rng.choice([8000, 500]), PITCH, lmask, len(runs) // 2, *runs, 0, 0]
    body += [65536, 0, 0, 1_000_000, 0, 0]
    walls = [1 if rng.random() < 0.8 else 0 for _ in range(m)]
    for k in range(m):
        body += [walls[k], 0, 0, 0, 0]
    aux = [4, len(body), *body]
    ys = [rng.choice([250, 500, 999, 1000, 1500, 2000, 2000, 4000]) for _ in range(m)]
    with_y = rng.random() < 0.9
    if with_y:
        yb = [v for k in range(m) if ys[k] != 1000 for v in (k, ys[k])]
        aux += [5, len(yb), *yb]
    its = rng.choice([6, 12, 30])
    window = maze.pack_window(rng.choice([0, 2]), rng.choice([0, 1, 3]))
    params = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, its, 2_000_000, rng.choice([0, 0, 0, 3000, 30000])]
    params += [0, rng.choice([1_000_000, 300]), rng.choice([1_000_000, 600]), 0, window]
    params += [2, 600, 500, 800, rng.choice([0, 0, 1]), rng.randint(-5, 5), 4, 8, 65536, 15, 40, 0, 0]
    params += [rng.choice([0, 1000]), 0, 0]
    order = list(range(m))
    rng.shuffle(order)
    meta = [(rng.randrange(nk), k + 1, 0, 0) for k in range(m)]
    args = (
        nx,
        ny,
        nl,
        nk,
        blk,
        via,
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array(meta, dtype=np.int64).reshape(-1, 4),
        np.array(order, dtype=np.int64),
        np.zeros((2, nk, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )
    return args, ys if with_y else None, walls


@settings(deadline=None, max_examples=300, derandomize=True)
@given(st.integers(0, 2**32 - 1))
def test_v2_contested_rows_native_equals_python(seed: int) -> None:
    """Walled nets contesting the rows a zone leaves free (the stop rule's cases: nets giving way, several in
    one call, ties, early stops, bounded budgets, LNS after a give-way): byte-equal, and only a walled net
    whose factor is at least 1000 gives way."""
    args, ys, walls = contested_case(seed)
    want = route_grid2_py(*args)
    got = _native.NATIVE.route_grid2(*args)
    assert (want is None) == (got is None)
    if want is None:
        return
    assert got == want
    gave = gave_way(want)
    assert all(ys is not None and ys[g] >= 1000 and walls[g] for g in gave)


def window_case(seed: int, lns: bool) -> tuple[Any, ...]:
    """1-4 nets on a 6..14 x 6..12 grid of 1-3 layers and 1-2 rule classes, 1-2 rectangular zones in wall
    mode: the gate band is the rectangle's border, opened at 0-3 cells (a random gate now and then); a zone
    is on every layer or on some, and a layer off a zone is mostly closed; layer multipliers 0.5, 1 and 3;
    with a ``CROSS`` section in most cases; nets mostly walled on the gates. So a good share of the walled
    searches take the window terms of the heuristic, and the guards that drop a zone are met too."""
    import random

    from copperlint.solver.route.grid import DIRS
    from copperlint.solver.route.zones import to_runs

    rng = random.Random(seed)
    nx, ny = rng.randint(6, 14), rng.randint(6, 12)
    nl = rng.choice([1, 2, 2, 3])
    nk = rng.choice([1, 1, 2])
    n = nx * ny
    n_nets = rng.randint(1, 4)
    blk = np.zeros((nk, nl, ny, nx), dtype=np.uint32)
    for k in range(nk):
        for li in range(nl):
            density = rng.choice([0.0, 0.05, 0.15])
            mask = np.array([rng.random() < density for _ in range(n)]).reshape(ny, nx)
            blk[k, li][mask] = BLOCKED
    nz = rng.choice([1, 1, 2])
    layer_masks: list[int] = []
    zbody: list[int] = []
    cross: list[int] = []

    def runs_of(mask: list[bool]) -> list[tuple[int, int]]:
        return list(to_runs(np.array(mask, dtype=np.bool_).reshape(ny, nx)))

    for _ in range(nz):
        layers = rng.choice([(1 << nl) - 1, (1 << nl) - 1, 1, rng.randint(1, (1 << nl) - 1)])
        layer_masks.append(layers)
        ax, bx = sorted((rng.randint(0, nx - 1), rng.randint(0, nx - 1)))
        ay, by = sorted((rng.randint(0, ny - 1), rng.randint(0, ny - 1)))
        inside = [ax <= c % nx <= bx and ay <= c // nx <= by for c in range(n)]
        gate = [False] * n
        for c in range(n):
            if inside[c]:
                y, x = divmod(c, nx)
                gate[c] = any(
                    0 <= x + dx < nx and 0 <= y + dy < ny and not inside[(y + dy) * nx + x + dx]
                    for dx, dy in DIRS
                )
        band = [c for c in range(n) if gate[c]]
        rng.shuffle(band)
        win = [False] * n
        for c in band[: rng.choice([0, 1, 1, 2, 3])]:
            gate[c] = False
            win[c] = True
            if rng.random() < 0.5 and c + 1 < n and gate[c + 1]:
                gate[c + 1] = False
                win[c + 1] = True
        if rng.random() < 0.1:
            gate = [rng.random() < 0.25 for _ in range(n)]
        ring = [
            rng.random() < 0.12
            and any(inside[c] != inside[d] for d in (c - 1, c + 1, c - nx, c + nx) if 0 <= d < n)
            for c in range(n)
        ]
        on_runs = runs_of(ring)
        cross += [rng.choice([0, 0, 150_000, 250_000, 1_000_000]), len(on_runs)]
        for start, length in on_runs:
            cross += [start, length]
        zbody.append(layers)
        for mask in (inside, gate, win):
            runs = runs_of(mask)
            zbody.append(len(runs))
            for start, length in runs:
                zbody += [start, length]
        zbody += [rng.choice([0, 65536]), rng.choice([65536, 65536, 0]), 0, 1_000_000, 0, 0]
    for li in range(nl):
        if any(not layers >> li & 1 for layers in layer_masks) and rng.random() < 0.8:
            blk[:, li] = BLOCKED
    access: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    meta: list[tuple[int, int, int, int]] = []
    for net in range(n_nets):
        k = rng.randrange(nk)
        for _ in range(rng.randint(2, 4)):
            for _ in range(rng.choice([1, 1, 2])):
                li, c = rng.randrange(nl), rng.randrange(n)
                access.append((li, c, rng.choice([0, 0, 700])))
                if rng.random() < 0.7:
                    blk[k, li, c // nx, c % nx] = net + 1 if rng.random() < 0.5 else 0
            pin_ptr.append(len(access))
        net_ptr.append(len(pin_ptr) - 1)
        meta.append((k, net + 1, 0, 0))
    off: list[int] = []
    idx = np.zeros((4, nk, nk, 9, 2), dtype=np.int64)
    for a in range(nk):
        for b in range(nk):
            for d, (dx, dy) in enumerate(DIRS):
                idx[0, a, b, d] = (len(off) // 2, 2)
                off += [0, 0, dx, dy]
    full = (1 << nz) - 1
    nets_body: list[int] = []
    for _ in range(n_nets):
        wall_gate = rng.choice([full, full, rng.randint(0, full)])
        wall_in = rng.choice([0, 0, 0, rng.randint(0, full)])
        price_in = rng.randint(0, full) & ~wall_in if rng.random() < 0.3 else 0
        price_gate = rng.randint(0, full) & ~wall_gate if rng.random() < 0.3 else 0
        nets_body += [wall_in, wall_gate, price_in, price_gate, *([0] * nz)]
    body = [nz, 2, rng.choice([0, 8000]), 100_000, *zbody, *nets_body]
    aux = [4, len(body), *body]
    if rng.random() < 0.7:
        aux += [7, len(cross), *cross]
    orth, diag = rng.choice([(1000, 1414), (1000, 1414), (1000, 1000), (1000, 2000), (1000, 2500), (3, 4)])
    window = rng.choice([0, 0, 1, 2, 4])
    params = [orth, diag, rng.choice([0, 200]), rng.choice([0, 1000]), rng.choice([8000, 1500, 0]), 500, 1500]
    params += [200, rng.choice([3, 8]), rng.choice([2_000_000, 2_000_000, 60, 300])]
    params += [rng.choice([0, 0, 5000, 40_000]) if lns else 0, 0, 1_000_000, 1_000_000, 0]
    params += [window | rng.choice([0, 1]) << 32]
    params += [2, 600, 500, 800, 1, rng.randrange(1000)] if lns else [2, 600, 500, 800, 0, 0]
    params += [4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
    via_ok = [0 if rng.random() < 0.9 else BLOCKED for _ in range(nk * n)]
    return (
        nx,
        ny,
        nl,
        nk,
        blk,
        np.array(via_ok, dtype=np.uint32).reshape(nk, ny, nx),
        np.array([rng.choice([1000, 1000, 1000, 3000, 500]) for _ in range(nl)], dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(access, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array(meta, dtype=np.int64).reshape(-1, 4),
        np.array(rng.sample(range(n_nets), n_nets), dtype=np.int64),
        np.zeros((2, nk, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )


@pytest.mark.parametrize(("lns", "cases"), [(False, 400), (True, 150)])
def test_v2_window_heuristic_native_equals_python(
    monkeypatch: pytest.MonkeyPatch, lns: bool, cases: int
) -> None:
    """Gate-walled nets whose searches take the window terms of the heuristic (zones on all layers or with
    the other layers closed, one or two rule classes, LNS off and on): byte-equal, and at least a tenth of
    the cases take a term in some search."""
    taken = [0]
    real = maze._window_terms

    def counted(*a: Any, **k: Any) -> Any:
        out = real(*a, **k)
        taken[0] += bool(out)
        return out

    monkeypatch.setattr(maze, "_window_terms", counted)
    with_terms = 0
    for seed in range(cases):
        args = window_case(seed + (100_000 if lns else 0), lns)
        before = taken[0]
        want = route_grid2_py(*args)
        got = _native.NATIVE.route_grid2(*args)
        assert (want is None) == (got is None), seed
        assert want is None or got == want, seed
        with_terms += taken[0] > before
    assert with_terms * 10 >= cases, with_terms
