"""The raster equals the exact predicates on random shapes; stencil symmetry; via sites."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from routed_board_builder import BoardSpec, P, PadSpec, PartSpec, nm, rect, via

from copperlint.copper import CopperModel, PadRef, Ring
from copperlint.copper.kernels import capsule_polygon_overlap, capsules_overlap
from copperlint.core.model import Polygon
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.obstacles import (
    TT,
    TV,
    VT,
    VV,
    RuleClass,
    disc_vs_ring,
    disc_vs_segment,
    stencils,
)
from copperlint.solver.wire import Obstacles, WireRules

GRID = Grid(0, 0, 100_000, 24, 24)
point = st.tuples(st.integers(-200_000, 2_500_000), st.integers(-200_000, 2_500_000))
width = st.integers(1, 900_000)


def _cells(hit: tuple[tuple[int, int, int, int], object]) -> set[tuple[int, int]]:
    (j0, _j1, i0, _i1), mask = hit
    return {(i0 + int(i), j0 + int(j)) for j, i in zip(*mask.nonzero(), strict=True)}  # type: ignore[attr-defined]


def _all() -> list[tuple[int, int]]:
    return [(i, j) for j in range(GRID.ny) for i in range(GRID.nx)]


@settings(max_examples=60, deadline=None)
@given(point, point, width, width)
def test_segment_raster_is_the_exact_predicate(
    a: tuple[int, int], b: tuple[int, int], disc: int, track: int
) -> None:
    got = _cells(disc_vs_segment(GRID, a, b, disc + track))
    want = set()
    for i, j in _all():
        c = GRID.center(GRID.cell(i, j))
        if capsules_overlap(c, c, disc, a, b, track):
            want.add((i, j))
    assert got == want


@settings(max_examples=60, deadline=None)
@given(st.lists(point, min_size=3, max_size=3, unique=True), width)
def test_ring_raster_is_the_exact_predicate(pts: list[tuple[int, int]], disc: int) -> None:
    (ax, ay), (bx, by), (cx, cy) = pts
    if (bx - ax) * (cy - ay) == (by - ay) * (cx - ax):
        return
    ring = Ring(Polygon(pts))  # type: ignore[arg-type]
    got = _cells(disc_vs_ring(GRID, ring, disc))
    want = set()
    for i, j in _all():
        c = GRID.center(GRID.cell(i, j))
        if capsule_polygon_overlap(c, c, disc, ring):
            want.add((i, j))
    assert got == want


def test_stencils_are_symmetric_in_the_classes() -> None:
    classes = (RuleClass(200_000, 200_000, 600_000, 300_000), RuleClass(500_000, 300_000, 800_000, 400_000))
    off, idx = stencils(Grid(0, 0, 205_000, 1, 1), classes, 5_000, 250_000)

    def cells(family: int, a: int, b: int, d: int) -> set[tuple[int, int]]:
        start, count = idx[family, a, b, d].tolist()
        return {(int(x), int(y)) for x, y in off[start : start + count]}

    for d in range(8):
        assert cells(TT, 0, 1, d) == cells(TT, 1, 0, d)
        assert cells(TT, 0, 0, d) < cells(TT, 1, 1, d)
        assert cells(TV, 0, 1, d)
    assert cells(VV, 0, 1, 8) == cells(VV, 1, 0, 8)
    assert cells(VT, 0, 0, 8)


def test_via_blocker() -> None:
    spec = BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (0, 0), "A", size=(1.0, 1.0))], at=(5, 5))],
        vias=[via(10, 10, net="A")],
        outline=rect(0, 0, 20, 20),
    )
    static, pl, rt = spec.build()
    obs = Obstacles(static, pl, rt, CopperModel(static, pl, rt), WireRules())

    def why(x: float, y: float, net: str = "A", allow: tuple[PadRef, ...] = ()) -> str | None:
        return obs.via_blocker(P(x, y), nm(0.6), nm(0.3), (0, 1), net, allow)

    assert why(15, 15) is None
    assert "SMD pad" in str(why(5, 5))
    assert why(5, 5, allow=(PadRef(0, 0),)) is None
    assert "clearance" in str(why(5.8, 5, net="B"))
    assert "hole to hole" in str(why(10.4, 10))  # own net: the holes still need their web
    assert why(10.6, 10) is None
    assert "outline" in str(why(0.5, 10))
