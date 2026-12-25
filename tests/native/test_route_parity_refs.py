"""The native routing kernel gives the bytes of the Python reference with a ``REFS`` section (tag 6): gap
cells, layer prices, judged layer pairs and their via field, alone and with zones, yield factors, the
large-neighbourhood search, a warm start and a forced net; a malformed section is refused by both."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

pytest.importorskip("copperlint_native")

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from test_route_parity import (  # noqa: E402
    PITCH,
    kernel_input2,
    kernel_input_lns,
    walled_tree_case,
    warm_and_force,
    yield_aux,
    zones_aux,
)

from copperlint import _native  # noqa: E402
from copperlint.solver.route.negotiate import route_grid2_py  # noqa: E402
from copperlint.solver.route.refs import _id_runs  # noqa: E402
from copperlint.solver.route.zones import to_runs  # noqa: E402

pytestmark = pytest.mark.native

MAX_FACTOR = 1 << 24


def refs_body(
    rng: np.random.Generator,
    nx: int,
    ny: int,
    nl: int,
    n_nets: int,
    *,
    gap_share: float,
    pair_share: float,
    words: tuple[int, int, int, int, int, int],
    escape: int = 0,
    islands: int = 3,
) -> list[int]:
    """A ``REFS`` payload: ``words`` are ``(gap_w, min_void, gap_mult, gap_entry, layer price, via_unit)``,
    ``escape`` the escape distance, ``islands`` how many island ids the cells off the gap draw from (0: none);
    every net gets random bits among those the section allows."""
    n = nx * ny
    gap_w, min_void, gap_mult, gap_entry, layer_price, via_unit = words
    gap = rng.random(nl * n) < gap_share
    runs = to_runs(gap)
    entry = [layer_price if rng.random() < 0.5 else 0 for _ in range(nl)]
    vpair = [0] * nl
    for a in range(nl):
        for b in range(a + 1, nl):
            if rng.random() < pair_share:
                vpair[a] |= 1 << b
                vpair[b] |= 1 << a
    judged = any(vpair)
    field = rng.choice([0, 0, 65536, 98_304, 300_000], size=n).tolist() if judged else []
    body = [PITCH, gap_w, min_void, gap_mult, gap_entry, escape, len(runs)]
    for start, length in runs:
        body += [start, length]
    ids = rng.integers(1, islands + 1, size=nl * n) if islands else np.zeros(nl * n, dtype=np.int64)
    labels = np.where(gap, 0, ids).astype(np.int64)
    isles = _id_runs(labels)
    body.append(len(isles))
    for start, length, ident in isles:
        body += [start, length, ident]
    body += entry + vpair + [via_unit, n if judged else 0, *field]
    allowed = (1 if runs else 0) | (2 if any(entry) else 0) | (4 if judged else 0)
    body += [allowed if rng.random() < 0.6 else int(rng.integers(0, 8)) & allowed for _ in range(n_nets)]
    return body


@st.composite
def refs_aux(draw: st.DrawFn, nx: int, ny: int, nl: int, n_nets: int) -> list[int]:
    """A random ``REFS`` section of the kernel's ranges."""
    rng = np.random.default_rng(draw(st.integers(0, 2**32 - 1)))
    words = (
        draw(st.sampled_from([0, 65536, 131_072])),
        draw(st.sampled_from([1, 1_500_000])),
        draw(st.sampled_from([0, 500, 8000, MAX_FACTOR])),
        draw(st.sampled_from([0, 8000, MAX_FACTOR])),
        draw(st.sampled_from([0, 8000])),
        draw(st.sampled_from([0, 8000, MAX_FACTOR])),
    )
    body = refs_body(
        rng,
        nx,
        ny,
        nl,
        n_nets,
        gap_share=draw(st.sampled_from([0.0, 0.1, 0.5, 0.9])),
        pair_share=draw(st.sampled_from([0.0, 0.5, 1.0])),
        words=words,
        escape=draw(st.sampled_from([0, 0, PITCH, 3 * PITCH])),
        islands=draw(st.sampled_from([0, 1, 2, 5])),
    )
    return [6, len(body), *body]


@st.composite
def kernel_input_refs(draw: st.DrawFn) -> tuple[Any, ...]:
    """A v2 input (LNS off or on) with a ``REFS`` section, with or without zones and yield factors."""
    args = draw(st.one_of(kernel_input2(), kernel_input_lns()))
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    aux: list[int] = []
    if draw(st.booleans()):
        aux += draw(zones_aux(nx, ny, nl, n_nets))
        if draw(st.booleans()):
            aux += draw(yield_aux(n_nets))
    aux += draw(refs_aux(nx, ny, nl, n_nets))
    return (*args[:-1], np.array(aux, dtype=np.int64))


@settings(deadline=None, max_examples=200, derandomize=True)
@given(kernel_input_refs())
def test_v2_refs_native_equals_python(args: tuple[Any, ...]) -> None:
    """Gap, layer and via prices in the search and the reference cost in the key: byte-equal, LNS off and
    on, with and without zones."""
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    words = np.frombuffer(want, dtype=np.int64)
    assert sum(words[6:9]) == words[2]


@settings(deadline=None, max_examples=200, derandomize=True)
@given(st.integers(0, 2**32 - 1), st.booleans(), st.sampled_from([0.1, 0.4]))
def test_v2_refs_on_walled_trees_native_equals_python(seed: int, yields: bool, share: float) -> None:
    """Multi-pin nets on several layers in a walled zone, with strong gap, layer and via prices on top:
    the stage-1 flood, the relaxed retry and the reference cost in the key are byte-equal."""
    args = walled_tree_case(seed, yields)
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    rng = np.random.default_rng(seed)
    words = (65536, 205_000, 8000, 8000, 8000, 8000)
    body = refs_body(rng, nx, ny, nl, n_nets, gap_share=share, pair_share=1.0, words=words)
    priced = (*args[:-1], np.array([*args[-1].tolist(), 6, len(body), *body], dtype=np.int64))
    want = route_grid2_py(*priced)  # type: ignore[arg-type]
    assert want is not None
    assert _native.NATIVE.route_grid2(*priced) == want


@settings(deadline=None, max_examples=100, derandomize=True)
@given(kernel_input_refs())
def test_v2_refs_with_warm_and_force_native_equals_python(args: tuple[Any, ...]) -> None:
    """A warm start from a first run's routes with the first net forced, the same sections after: equal."""
    first = route_grid2_py(*args)
    assert first is not None
    warm_aux = warm_and_force(first) + args[-1].tolist()
    warm: tuple[Any, ...] = (*args[:-1], np.array(warm_aux, dtype=np.int64))
    want = route_grid2_py(*warm)  # type: ignore[arg-type]
    if want is None:
        assert _native.NATIVE.route_grid2(*warm) is None
        return
    assert _native.NATIVE.route_grid2(*warm) == want


@settings(deadline=None, max_examples=60, derandomize=True)
@given(kernel_input2(), st.integers(0, 2**32 - 1))
def test_zero_priced_refs_change_nothing(args: tuple[Any, ...], seed: int) -> None:
    """A section whose prices and weight are all 0 gives the bytes of the call without it."""
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    rng = np.random.default_rng(seed)
    body = refs_body(rng, nx, ny, nl, n_nets, gap_share=0.5, pair_share=0.0, words=(0, 1, 0, 0, 0, 0))
    plain = route_grid2_py(*args)
    priced = (*args[:-1], np.array([6, len(body), *body], dtype=np.int64))
    assert route_grid2_py(*priced) == plain  # type: ignore[arg-type]
    assert _native.NATIVE.route_grid2(*priced) == plain


@settings(deadline=None, max_examples=60, derandomize=True)
@given(kernel_input2(), st.integers(0, 2**32 - 1), st.integers(0, 12))
def test_malformed_refs_are_refused_by_both(args: tuple[Any, ...], seed: int, how: int) -> None:
    """Out-of-range words, a bad gap or island run, an island id of 0, an asymmetric pair, a wrong field
    length, a bit the section cannot serve, a short or long section: both kernels return None."""
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    n = nx * ny
    rng = np.random.default_rng(seed)
    body = refs_body(
        rng, nx, ny, nl, n_nets, gap_share=0.3, pair_share=1.0, words=(65536, 1, 8000, 8000, 0, 8000)
    )
    runs = body[6]
    at_isl = 7 + 2 * runs
    at_entry = at_isl + 1 + 3 * body[at_isl]
    if how == 0:
        body[0] = 0  # pitch
    elif how == 1:
        body[2] = 0  # min_void
    elif how == 2:
        body[3] = MAX_FACTOR + 1
    elif how == 3:
        body[at_entry] = -1  # a layer price
    elif how == 4:
        if nl < 2:
            body[at_entry + nl] = 1  # a layer's own bit
        else:
            body[at_entry + nl] ^= 1 << 1  # layer 0 loses or gains its pair with layer 1, layer 1 keeps it
    elif how == 5:
        body[at_entry + 2 * nl + 1] = n + 1 if nl >= 2 else 1  # field length
    elif how == 6:
        body[-1] = 2 if n_nets else 8  # the layer bit with no layer price (or a stray word)
        if not n_nets:
            body.append(0)
    elif how == 7:
        body = body[:-1] if n_nets else body[:4]
    elif how == 8:
        body.append(0)
    elif how == 9:
        if runs:
            body[7] = nl * n  # a run past the states
        else:
            body[0] = (1 << 30) + 1
    elif how == 10:
        body[5] = -1  # escape
    elif how == 11:
        if body[at_isl]:
            body[at_isl + 3] = 0  # an island id of 0
        else:
            body[at_isl] = 1  # a count with no rows
    else:
        if body[at_isl] >= 2:
            body[at_isl + 4] = body[at_isl + 1]  # the second island run starts inside the first
        else:
            body[at_isl] = -1
    args2 = (*args[:-1], np.array([6, len(body), *body], dtype=np.int64))
    assert route_grid2_py(*args2) is None  # type: ignore[arg-type]
    assert _native.NATIVE.route_grid2(*args2) is None


def line_case(nl: int, pins: tuple[tuple[int, int], tuple[int, int]], aux: list[int]) -> tuple[Any, ...]:
    """One two-pin net on a free 7 x 5 grid of ``nl`` layers, pins as ``(layer, cell)``, with ``aux``."""
    from copperlint.solver.route.grid import DIRS

    nx, ny = 7, 5
    off: list[int] = []
    idx = np.zeros((4, 1, 1, 9, 2), dtype=np.int64)
    for d, (dx, dy) in enumerate(DIRS):
        idx[0, 0, 0, d] = (len(off) // 2, 2)
        off += [0, 0, dx, dy]
    params = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, 6, 2_000_000, 0, 0]
    params += [1_000_000, 1_000_000, 0, 0, 2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
    return (
        nx, ny, nl, 1,
        np.zeros((1, nl, ny, nx), dtype=np.uint32),
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array([(pins[0][0], pins[0][1], 0), (pins[1][0], pins[1][1], 0)], dtype=np.int64),
        np.array([0, 1, 2], dtype=np.int64),
        np.array([0, 2], dtype=np.int64),
        np.array([(0, 1, 0, 0)], dtype=np.int64),
        np.arange(1, dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )  # fmt: skip


def soft_and_path(stream: bytes | bytearray) -> tuple[int, list[tuple[int, int]]]:
    """The key's soft word and the one connection's path as ``(layer, cell)``."""
    w = np.frombuffer(stream, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]
    end = 6 + w[5]
    soft = w[end + 1 + 3]
    at = end + 1 + w[end]
    at += 1 + w[at]
    at += 1 + w[at]
    k = w[at + 2 + 2]
    path = [(w[at + 5 + 2 * j], w[at + 6 + 2 * j]) for j in range(k)]
    return soft, path


def both(args: tuple[Any, ...]) -> bytes | bytearray:
    want = route_grid2_py(*args)
    assert want is not None
    assert _native.NATIVE.route_grid2(*args) == want
    return want


@pytest.mark.parametrize("field", [98_304, 131_072])
def test_a_judged_change_is_not_stepped_through_a_middle_track_layer(field: int) -> None:
    """Three track layers, only the 0 / 2 change judged: two free hops 0 -> 1 -> 2 on one cell (which the
    board would hold as one 0 / 2 via) are not a way round: a second via on a cell only goes back. Two vias on
    two cells are: the lint judges each by its own layers."""
    n, nl = 35, 3
    body = [PITCH, 0, 1, 0, 0, 0, 0, 0, *([0] * nl), 0b100, 0, 0b001, 8000, n, *([field] * n), 4]
    soft, path = soft_and_path(both(line_case(nl, ((0, 15), (2, 19)), [6, len(body), *body])))
    hops = [(a, b) for a, b in zip(path, path[1:], strict=False) if a[0] != b[0]]
    for a, b, c in zip(path, path[1:], path[2:], strict=False):
        if a[1] == b[1] == c[1] and a[0] != b[0] != c[0]:
            assert c[0] == a[0], path
    judged = sum(1 for a, b in hops if {a[0], b[0]} == {0, 2})
    assert soft == judged * field


@pytest.mark.parametrize(
    ("min_void", "isles", "want"),
    [
        # a 5-step run (1.025 mm at the 205 um pitch) between two cells of one island: a void under 1.5 mm, 0
        (1_500_000, [(0, 15, 1), (20, 15, 1)], 0),
        # the same void from 0.5 mm on: w * len / min_void
        (500_000, [(0, 15, 1), (20, 15, 1)], 65536 * 1_025_000 // 500_000),
        # between two islands: a split, w + w * len / min_void
        (1_500_000, [(0, 15, 1), (20, 15, 2)], 65536 + 65536 * 1_025_000 // 1_500_000),
        # no island under either end: a void again
        (1_500_000, [], 0),
    ],
)
def test_gap_soft_follows_the_kind_of_run(
    min_void: int, isles: list[tuple[int, int, int]], want: int
) -> None:
    """Row 2 of a one-layer 7 x 5 grid, gap on columns 1..5, the route straight along it: the soft is
    RET-PATH's cost of that run by its kind, and a short void costs nothing."""
    body = [PITCH, 65536, min_void, 0, 0, 0, 1, 15, 5, len(isles)]
    for start, length, ident in isles:
        body += [start, length, ident]
    body += [0, 0, 8000, 0, 1]
    soft, path = soft_and_path(both(line_case(1, ((0, 14), (0, 20)), [6, len(body), *body])))
    assert [c for _, c in path] == list(range(14, 21))
    assert soft == want


def test_gap_steps_near_the_path_ends_are_not_counted() -> None:
    """With an escape distance of two pitches the two gap steps next to each end are dropped: one step of the
    split is left."""
    isles = [(0, 15, 1), (20, 15, 2)]
    body = [PITCH, 65536, 1_500_000, 0, 0, 2 * PITCH, 1, 15, 5, len(isles)]
    for start, length, ident in isles:
        body += [start, length, ident]
    body += [0, 0, 8000, 0, 1]
    soft, _ = soft_and_path(both(line_case(1, ((0, 14), (0, 20)), [6, len(body), *body])))
    assert soft == 65536 + 65536 * PITCH // 1_500_000
