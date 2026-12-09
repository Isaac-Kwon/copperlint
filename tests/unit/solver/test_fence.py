"""Fences: the region a part's courtyard stays in during a placer run (a search restriction like a tether)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
from hard_boards import MM
from place_boards import synth
from placer_helpers import run

from copperlint.core.model import Polygon
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.fence import FenceSpec, box_in, box_outside, rect_of
from copperlint.solver.place.geom import Shapes, outline_box


def _pts(x0: int, y0: int, x1: int, y1: int) -> tuple[tuple[int, int], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def test_rect_of_and_exact_containment_in_any_polygon() -> None:
    assert rect_of(_pts(0, 0, 10, 5)) == (0, 0, 10, 5)
    assert rect_of(((0, 0), (10, 0), (10, 5))) is None
    assert rect_of(((0, 0), (10, 0), (0, 5), (10, 5))) is None  # a bow tie: a diagonal edge
    ell_poly = Polygon(np.array([(0, 0), (20, 0), (20, 10), (10, 10), (10, 20), (0, 20)], dtype=np.int64))
    assert box_in((1, 1, 9, 19), None, ell_poly)
    assert not box_in((1, 1, 15, 15), None, ell_poly)  # the corners are in, the notch is not
    assert box_outside((1, 1, 15, 15), None, ell_poly) > 0
    assert box_outside((-3, 0, 5, 5), (0, 0, 10, 10), ell_poly) == 3


def _fenced(static: object, rows: list[int], pts: tuple[tuple[int, int], ...]) -> FenceSpec:
    fps = static.footprints  # type: ignore[attr-defined]
    return FenceSpec("r", pts, tuple(fps[r].key for r in rows))


def _inside(static: object, pl: object, row: int, box: tuple[int, int, int, int]) -> bool:
    shapes = Shapes(static)  # type: ignore[arg-type]
    b = shapes.both(row, int(pl.x[row]), int(pl.y[row]), int(pl.rot[row]), int(pl.side[row]))  # type: ignore[attr-defined]
    assert b is not None
    return box_in(b, box, None)  # type: ignore[arg-type]


def test_tether_ok_checks_the_courtyard_at_the_rotation() -> None:
    static, pl, rt, facts = synth(10, 2)
    region = _pts(0, 0, 10 * MM, 10 * MM)
    cons = build_constraints(static, pl, rt, {}, facts, PlaceConfig(fences=(_fenced(static, [3], region),)))
    w = 1_600_000 // 2  # the resistor's courtyard is 1.6 x 0.9 mm about its origin
    assert cons.tether_ok(3, 5 * MM, 5 * MM, 0)
    assert not cons.tether_ok(3, 10 * MM - w + 1, 5 * MM, 0)  # the courtyard pokes out
    assert cons.tether_ok(3, 10 * MM - 450_000, 5 * MM, 90_000)  # turned, it fits
    assert cons.tether_ok(3, 10 * MM, 5 * MM) and not cons.tether_ok(3, 10 * MM + 1, 5 * MM)  # origin only
    assert cons.tether_ok(4, 99 * MM, 99 * MM, 0)  # no fence
    assert cons.fence_centre(3, 50 * MM, 50 * MM) == (5 * MM, 5 * MM)
    assert cons.fence_centre(3, 5 * MM, 5 * MM) is None


@pytest.mark.parametrize("mode", ["improve", "scratch"])
def test_a_run_keeps_fenced_parts_in_their_region(mode: str) -> None:
    """Fenced parts end with their courtyard inside the fence: improve mode never moves them out, scratch
    mode (parts off the board, as in the fill) puts them in; the other parts go anywhere."""
    static, pl, rt, facts = synth(24, 7, off_board=mode == "scratch")
    ob = outline_box(pl.outline)
    box = (ob[0], ob[1], ob[0] + (ob[2] - ob[0]) // 2, ob[1] + (ob[3] - ob[1]) // 2)
    rows = [r for r, fp in enumerate(static.footprints) if fp.ref.startswith(("C", "U"))][:6]
    if mode == "improve":  # start them inside: improve mode only ever moves them within
        xs, ys = pl.x.copy(), pl.y.copy()
        for k, r in enumerate(rows):
            xs[r], ys[r] = box[0] + 3 * MM + (k % 3) * 4 * MM, box[1] + 3 * MM + (k // 3) * 4 * MM
        pl = replace(pl, x=xs, y=ys)
    fence = _fenced(static, rows, _pts(*box))
    res = run(static, pl, rt, facts, mode=mode, seed=3, fences=(fence,))
    for r in rows:
        assert _inside(static, res.placement, r, box), static.footprints[r].ref
    assert PlaceConfig(fences=(fence,)).config_hash() != PlaceConfig().config_hash()
    assert "fences" not in PlaceConfig().as_dict()


def test_an_edge_part_counts_only_with_what_lies_on_the_board() -> None:
    """An edge tab hangs over the outline on purpose: its fence judges the part of its box on the board."""
    static, pl, rt, facts = synth(10, 2)
    ob = outline_box(pl.outline)
    r = 3
    tab = ((0, 0), (1, 0), (1, 1))
    fps = list(static.footprints)
    fps[r] = replace(fps[r], edge_tab=tab)
    static_t = replace(static, footprints=tuple(fps))
    region = _pts(ob[0], ob[3] - 5 * MM, ob[0] + 10 * MM, ob[3])  # the bottom-left corner
    cfg = PlaceConfig(fences=(_fenced(static_t, [r], region),))
    edge = build_constraints(static_t, pl, rt, {}, facts, cfg).fence[r]
    plain = build_constraints(static, pl, rt, {}, facts, cfg).fence[r]
    x, y = ob[0] + 5 * MM, ob[3]  # half the courtyard below the board edge
    assert edge.ok(x, y, 0) and not plain.ok(x, y, 0)
    assert not edge.ok(ob[0] + 20 * MM, y, 0)  # on the edge, but outside the region


@pytest.mark.parametrize("mode", ["improve", "scratch"])
def test_a_part_that_starts_outside_its_fence_is_moved_in(mode: str) -> None:
    """No HARD rule sees a part outside its region, so the legaliser takes such a part as due by itself and
    moves it to a free site inside (searched from the fence's centre); the start is never kept as the best
    result while a part is still outside."""
    static, pl, rt, facts = synth(24, 7)
    ob = outline_box(pl.outline)
    box = (ob[0], ob[1], ob[0] + (ob[2] - ob[0]) // 2, ob[1] + (ob[3] - ob[1]) // 2)
    rows = [r for r in range(len(static.footprints)) if not _inside(static, pl, r, box)][:4]
    assert len(rows) == 4
    res = run(static, pl, rt, facts, mode=mode, seed=3, fences=(_fenced(static, rows, _pts(*box)),))
    for r in rows:
        assert _inside(static, res.placement, r, box), static.footprints[r].ref
    for r in rows:  # one at a time too: a part in no HARD finding at all moves in as well
        one = run(static, pl, rt, facts, mode=mode, seed=3, fences=(_fenced(static, [r], _pts(*box)),))
        assert _inside(static, one.placement, r, box), static.footprints[r].ref


def test_a_stray_with_no_hard_finding_is_legalised_into_its_fence() -> None:
    """On a board with no HARD finding the legalise stage still runs for a part outside its fence."""
    static, pl, rt, facts = synth(24, 7)
    settled = run(static, pl, rt, facts, mode="improve", seed=3)
    assert settled.key_after[0] == 0
    pl0 = settled.placement
    ob = outline_box(pl0.outline)
    box = (ob[0], ob[1], ob[0] + (ob[2] - ob[0]) // 2, ob[1] + (ob[3] - ob[1]) // 2)
    r = next(r for r in range(len(static.footprints)) if not _inside(static, pl0, r, box))
    fence = _fenced(static, [r], _pts(*box))
    res = run(static, pl0, rt, facts, mode="improve", seed=3, fences=(fence,))
    assert _inside(static, res.placement, r, box)
    assert res.key_after[0] == 0
    cons, out = res.constraints, res.placement
    assert all(f.ok(int(out.x[q]), int(out.y[q]), int(out.rot[q])) for q, f in cons.fence.items())
    legal = next(st for st in res.stages if st.name == "legalise")
    assert legal.status == "ran"


def test_the_bounding_box_prefilter_gives_the_exact_answer() -> None:
    """``box_in`` with the polygon's box and outline passed in answers as the plain exact test, for boxes
    inside, across the notch and far outside an L-shaped region."""
    from copperlint.core.model import Outline
    from copperlint.solver.place.fence import poly_box

    ell = Polygon(np.array([(0, 0), (20, 0), (20, 10), (10, 10), (10, 20), (0, 20)], dtype=np.int64) * MM)
    bound, outline = poly_box(ell), Outline(ell)
    assert bound == (0, 0, 20 * MM, 20 * MM)
    seen = set()
    for x in range(-6, 26, 2):
        for y in range(-6, 26, 2):
            for w in (1, 3, 7):
                b = (x * MM, y * MM, (x + w) * MM, (y + w // 2) * MM)
                plain = box_in(b, None, ell)
                assert box_in(b, None, ell, bound=bound, outline=outline) == plain, b
                seen.add(plain)
    assert seen == {True, False}


def test_a_far_stray_is_searched_from_its_fence() -> None:
    """A part in the far corner from its small fence, with a site search too short to cross the board: the
    search starts at the fence's centre (not at the part), so it still finds a site inside."""
    static, pl, rt, facts = synth(24, 7)
    settled = run(static, pl, rt, facts, mode="improve", seed=3).placement
    ob = outline_box(settled.outline)
    box = (ob[0], ob[1], ob[0] + 5 * MM, ob[1] + 5 * MM)
    r = max(range(len(static.footprints)), key=lambda q: (int(settled.x[q]) + int(settled.y[q]), -q))
    assert not _inside(static, settled, r, box)
    fence = _fenced(static, [r], _pts(*box))
    res = run(static, settled, rt, facts, mode="improve", seed=3, fences=(fence,), legalise_max_candidates=20)
    assert _inside(static, res.placement, r, box), static.footprints[r].ref
