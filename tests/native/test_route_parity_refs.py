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
) -> list[int]:
    """A ``REFS`` payload: ``words`` are ``(gap_w, min_void, gap_mult, gap_entry, layer price, via_unit)``;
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
    body = [PITCH, gap_w, min_void, gap_mult, gap_entry, len(runs)]
    for start, length in runs:
        body += [start, length]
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
@given(kernel_input2(), st.integers(0, 2**32 - 1), st.integers(0, 9))
def test_malformed_refs_are_refused_by_both(args: tuple[Any, ...], seed: int, how: int) -> None:
    """Out-of-range words, a bad run, an asymmetric pair, a wrong field length, a bit the section cannot
    serve, a short or long section: both kernels return None."""
    nx, ny, nl, n_nets = args[0], args[1], args[2], args[12].shape[0]
    n = nx * ny
    rng = np.random.default_rng(seed)
    body = refs_body(
        rng, nx, ny, nl, n_nets, gap_share=0.3, pair_share=1.0, words=(65536, 1, 8000, 8000, 0, 8000)
    )
    runs = body[5]
    at_entry = 6 + 2 * runs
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
    else:
        if runs:
            body[6] = nl * n  # a run past the states
        else:
            body[0] = (1 << 30) + 1
    args2 = (*args[:-1], np.array([6, len(body), *body], dtype=np.int64))
    assert route_grid2_py(*args2) is None  # type: ignore[arg-type]
    assert _native.NATIVE.route_grid2(*args2) is None
