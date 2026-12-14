"""The native box filter of the placer's site search decides exactly as the Python one, and a whole placer
run (legalise, polish) and a whole lint report come out the same with and without the native module."""

from __future__ import annotations

import time
from typing import Any

import numpy as np
import pytest

pytest.importorskip("copperlint_native")

from golden_slices import FIXED_TIME, committed_boards  # noqa: E402
from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from native_support import both, python_only  # noqa: E402  # pyright: ignore[reportMissingImports]
from place_boards import synth  # noqa: E402  # pyright: ignore[reportMissingImports]

from copperlint.io.component_loader import ComponentKnowledge  # noqa: E402
from copperlint.pipeline import NO_FAB, default_ruleset, lint_board  # noqa: E402
from copperlint.rules.report import body_bytes  # noqa: E402
from copperlint.solver.place import PlaceConfig, place  # noqa: E402
from copperlint.solver.place.geom import Shapes  # noqa: E402
from copperlint.solver.place.legalise import (  # noqa: E402
    Occupancy,
    Tolerance,
    _native_ring_mask,  # pyright: ignore[reportPrivateUsage]
    _on_board,  # pyright: ignore[reportPrivateUsage]
)

pytestmark = pytest.mark.native

FAR = 1 << 40


def _box(draw: Any, ext: int) -> tuple[int, int, int, int]:
    x0, y0 = draw(st.integers(-ext, ext)), draw(st.integers(-ext, ext))
    return (x0, y0, x0 + draw(st.integers(1, ext)), y0 + draw(st.integers(1, ext)))


@st.composite
def scenario(draw: st.DrawFn) -> tuple[Occupancy, Shapes, int, int, list[int], tuple[int, int, int, int]]:
    n = draw(st.integers(2, 40))
    ext = draw(st.sampled_from([5, 100, 5_000_000]))
    boxes = np.empty((2, 4, n), dtype=np.int64)
    boxes[:, 0:2, :] = FAR
    boxes[:, 2:4, :] = -FAR
    for s in (0, 1):
        for k in range(n):
            if draw(st.integers(0, 3)):  # most rows have a box on this side
                boxes[s, :, k] = _box(draw, ext)
    flags = st.lists(st.booleans(), min_size=n, max_size=n)
    tole = Tolerance(
        marker=np.array(draw(st.lists(st.booleans(), min_size=n, max_size=n)), dtype=np.bool_),
        canopy=np.array(draw(flags), dtype=np.bool_),
        tht=np.array(draw(flags), dtype=np.bool_),
        area=np.array([draw(st.integers(1, ext * ext)) for _ in range(n)], dtype=np.int64),
        ratio=0.5,
        tol=draw(st.sampled_from([0, 1, ext // 10 + 1])),
        tol_tht=draw(st.sampled_from([0, 3, ext // 3 + 1])),
        hole=np.array(draw(flags), dtype=np.bool_),
    )
    occ = Occupancy.__new__(Occupancy)
    occ.boxes = boxes
    occ.tole = tole
    occ._row_filter = {}  # pyright: ignore[reportPrivateUsage]
    row = draw(st.integers(0, n - 1))
    side = draw(st.integers(0, 1))
    rots = draw(
        st.lists(st.sampled_from([0, 90_000, 180_000, 270_000, 45_000]), min_size=1, max_size=4, unique=True)
    )
    shapes = Shapes.__new__(Shapes)
    shapes._rel = {}  # pyright: ignore[reportPrivateUsage]
    shapes._pads = {}  # pyright: ignore[reportPrivateUsage]
    for r in rots:
        has = [draw(st.booleans()), draw(st.booleans())]
        shapes._rel[(row, r, side)] = (  # pyright: ignore[reportPrivateUsage]
            _box(draw, ext) if has[0] else None,
            _box(draw, ext) if has[1] else None,
        )
        shapes._pads[(row, r, side)] = _box(draw, ext) if draw(st.booleans()) else None  # pyright: ignore[reportPrivateUsage]
    oline = (-ext, -ext, ext, ext) if draw(st.booleans()) else _box(draw, ext)
    return occ, shapes, row, side, rots, oline


@settings(deadline=None)
@given(sc=scenario(), strict=st.booleans(), data=st.data())
def test_ring_mask_equals_the_python_decision(
    sc: tuple[Occupancy, Shapes, int, int, list[int], tuple[int, int, int, int]],
    strict: bool,
    data: st.DataObject,
) -> None:
    occ, shapes, row, side, rots, oline = sc
    ext = max(abs(v) for v in oline) + 5
    pts = [
        (data.draw(st.integers(-ext, ext)), data.draw(st.integers(-ext, ext)))
        for _ in range(data.draw(st.integers(0, 30)))
    ]
    mask_fn = _native_ring_mask(occ, shapes, row, side, rots, oline, strict)
    assert mask_fn is not None
    got = mask_fn(pts)
    assert got is not None and len(got) == len(pts) * len(rots)
    with python_only():
        for p, (x, y) in enumerate(pts):
            for r, rot in enumerate(rots):
                want = _on_board(shapes, row, x, y, rot, side, oline, strict) and occ.free(
                    row, shapes.placed(row, x, y, rot, side)
                )
                assert bool(got[p * len(rots) + r]) == want, (x, y, rot)


@settings(deadline=None, max_examples=5)
@given(sc=scenario())
def test_ring_mask_is_none_without_the_module(
    sc: tuple[Occupancy, Shapes, int, int, list[int], tuple[int, int, int, int]],
) -> None:
    occ, shapes, row, side, rots, oline = sc
    with python_only():
        assert _native_ring_mask(occ, shapes, row, side, rots, oline, True) is None


def _placer_run(n: int, seed: int, budget: int, off_board: bool) -> tuple[Any, ...]:
    static, placement, routing, facts = synth(n, seed, off_board=off_board)
    cfg = PlaceConfig(max_candidates=budget, drift_check="off", polish_max_passes=2)
    res = place(static, placement, routing, {}, NO_FAB, default_ruleset(), facts, cfg, clock=time.monotonic)
    pl = res.placement
    poses = (pl.x.tobytes(), pl.y.tobytes(), pl.rot.tobytes(), pl.side.tobytes())
    return (
        res.key_before,
        res.key_after,
        res.recorder.total_candidates,
        poses,
        [r.candidates for r in res.recorder.records],
    )


@pytest.mark.parametrize(("n", "seed", "off"), [(30, 3, True), (45, 7, False)])
def test_a_placer_run_is_the_same_with_and_without_native(n: int, seed: int, off: bool) -> None:
    fast, slow = both(lambda: _placer_run(n, seed, 1500, off))
    assert fast == slow


@pytest.mark.parametrize("name", sorted(committed_boards()))
def test_a_lint_report_body_is_the_same_with_and_without_native(name: str) -> None:
    board = committed_boards()[name]

    def body() -> bytes:
        knowledge = ComponentKnowledge(read_heights=False)
        report = lint_board(board, generated_at=FIXED_TIME, knowledge=knowledge).report
        return body_bytes(report["body"])

    fast, slow = both(body)
    assert fast and fast == slow
