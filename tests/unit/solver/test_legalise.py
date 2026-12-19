"""The spiral legaliser on hand-made boards."""

from __future__ import annotations

import numpy as np
import pytest
from hard_boards import MM, Part, build, rect, row, smd_pad
from placer_helpers import FAB, RULESET

from copperlint.core.model import BoardStatic, Outline, Placement, Polygon, Routing, RuleArea
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place import legalise as legalise_mod
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.legalise import LegaliseResult, _no_site_reason, legalise, ring_points
from copperlint.solver.place.objective import Objective


def run_legalise(
    static: BoardStatic, pl: Placement, rt: Routing, **cfg: object
) -> tuple[Objective, LegaliseResult]:
    config = PlaceConfig(**{"nearest_site": True, **cfg})  # type: ignore[arg-type]
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, {}, config)
    cons = build_constraints(static, pl, rt, {}, {}, config)
    rec = Recorder(static, config)
    rec.attach(obj)
    rec.begin("legalise", obj)
    res = legalise(obj, cons, Shapes(static), rec)
    return obj, res


def test_ring_order_starts_north_west_and_runs_clockwise() -> None:
    assert list(ring_points(0)) == [(0, 0)]
    ring = list(ring_points(1))
    assert ring[0] == (-1, -1) and ring[1] == (0, -1) and ring[2] == (1, -1)
    assert ring[3] == (1, 0) and ring[5] == (0, 1) and ring[7] == (-1, 0)
    assert len(ring) == 8 and len(set(ring)) == 8


def test_overlapping_square_goes_to_the_nearest_free_grid_point() -> None:
    # A is locked at the origin. B (1 mm square) sits 0.2 mm to its right. The ring spacing is a quarter of
    # the side rounded up to the 0.1 mm grid: 0.3 mm. Free (touching is fine) needs |x| >= 1 or |y| >= 1;
    # the first free point in ring order is ring 3, east column, top row: (0.2 + 0.9, -0.9) = (1.1, -0.9).
    # The finer spacings then look only at rings closer than that site: the 0.1 mm lattice has (1.0, -0.8),
    # nearer by 0.1 mm, and that wins.
    static, pl, rt = build([Part("A", MM, MM, 0, 0, locked=True), Part("B", MM, MM, 200_000, 0)])
    obj, res = run_legalise(static, pl, rt)
    b = row(static, "B")
    assert obj.pose(b)[:2] == (1_000_000, -800_000)
    assert obj.key()[:2] == (0, 0)
    assert obj.pose(row(static, "A"))[:2] == (0, 0)
    assert res.moved == [b] and not res.unplaceable


def test_part_outside_the_edge_moves_inside() -> None:
    outline = Outline(rect(0, 0, 20 * MM, 20 * MM))
    static, pl, rt = build(
        [
            Part("A", MM, MM, 10 * MM, 10 * MM),
            Part("B", MM, MM, 100_000, 5 * MM, pads=(smd_pad("1", -300_000, 0),)),
        ],
        outline,
    )
    # B's pad sticks out 0.3 mm over the left edge (a courtyard overhang alone is only soft)
    obj, res = run_legalise(static, pl, rt)
    assert obj.key()[:2] == (0, 0)
    # the legaliser asks only for what the outline rule asks (pads inside); the courtyard overhang that a
    # turn leaves is the soft rule's business
    assert res.moved == [row(static, "B")]


def test_keepout_is_respected() -> None:
    outline = Outline(rect(0, 0, 20 * MM, 20 * MM))
    area = RuleArea("ko", ("F.Cu",), rect(8 * MM, 8 * MM, 14 * MM, 14 * MM), ("footprints",))
    static, pl, rt = build([Part("A", MM, MM, 9 * MM, 9 * MM)], outline, [area])
    obj, res = run_legalise(static, pl, rt)
    assert obj.key()[:2] == (0, 0) and res.moved == [0]
    x, y, _, _ = obj.pose(0)
    inside = 8 * MM < x + MM // 2 and x - MM // 2 < 14 * MM and 8 * MM < y + MM // 2 and y - MM // 2 < 14 * MM
    assert not inside


def test_a_full_board_reports_unplaceable_instead_of_raising() -> None:
    outline = Outline(rect(0, 0, 2 * MM, 1 * MM))
    static, pl, rt = build(
        [Part("A", 2 * MM, MM, MM, MM // 2, locked=True), Part("B", 2 * MM, MM, MM + 100_000, MM // 2)],
        outline,
    )
    obj, res = run_legalise(static, pl, rt, legalise_max_candidates=50)
    assert [r for r, _ in res.unplaceable] == [row(static, "B")]
    assert obj.key()[0] > 0
    # a board with no free area says so, instead of blaming the candidate limit
    assert "fits nowhere" in res.unplaceable[0][1] and "2.0 x 1.0 mm courtyard" in res.unplaceable[0][1]


def test_a_fine_ring_spacing_still_reaches_the_free_far_side_of_a_large_board() -> None:
    # A 120 x 20 mm board with a locked 4 mm square and B (1 mm square) overlapping it, and a small candidate
    # limit: the search enumerates every ring up to the board's reach, so B still ends in a legal place.
    outline = Outline(rect(0, 0, 120 * MM, 20 * MM))
    static, pl, rt = build(
        [Part("A", 4 * MM, 4 * MM, 60 * MM, 10 * MM, locked=True), Part("B", MM, MM, 61 * MM, 10 * MM)],
        outline,
    )
    obj, res = run_legalise(static, pl, rt, legalise_max_candidates=150)
    assert obj.key()[:2] == (0, 0) and not res.unplaceable


def test_repeat_run_gives_the_same_bytes() -> None:
    parts = [Part(f"P{i}", MM, MM, 3 * MM + (i % 3) * 200_000, 3 * MM + (i // 3) * 200_000) for i in range(6)]
    outline = Outline(rect(0, 0, 30 * MM, 30 * MM))
    static, pl, rt = build(parts, outline)
    a, _ = run_legalise(static, pl, rt)
    b, _ = run_legalise(static, pl, rt)
    assert a.snapshot() == b.snapshot() and a.key()[:2] == (0, 0)


def _inset(pts: np.ndarray, d: int) -> np.ndarray:
    lo_x, lo_y, hi_x, hi_y = pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max()
    return np.array(
        [[lo_x + d if p[0] == lo_x else hi_x - d, lo_y + d if p[1] == lo_y else hi_y - d] for p in pts],
        dtype=np.int64,
    )


def test_readjust_after_shrinking_the_outline_only_moves_parts_in_violation() -> None:
    from place_boards import synth
    from placer_helpers import full_lint, run

    static, pl0, rt, facts = synth(12, 4)
    legal = run(static, pl0, rt, facts, seed=1).placement
    assert full_lint(static, legal, rt, facts)["summary"]["hard"] == 0
    shrunk = Outline(Polygon(_inset(legal.outline.outer.pts, 4 * MM)))
    tight = Placement(
        x=legal.x, y=legal.y, rot=legal.rot, side=legal.side, locked=legal.locked, outline=shrunk
    )
    body = full_lint(static, tight, rt, facts)
    violating = {static.index[i] for v in body["violations"] if v["tier"] == "HARD" for i in v["ids"]}
    assert violating
    obj, lres = run_legalise(static, tight, rt)
    assert set(lres.moved) <= violating
    res = run(static, tight, rt, facts, mode="readjust", seed=1)
    assert res.key_after[:2] == (0, 0)
    assert next(s for s in res.stages if s.name == "legalise").status == "ran"


def test_a_part_with_no_free_site_pushes_a_movable_neighbour_aside() -> None:
    # Board 10 x 3 mm. W (4 x 3) sits in the middle and leaves two gaps of 3 mm: X (4 x 3) has no free site.
    # X's right pad sticks out of the right edge (the pads are symmetric, so turning X does not help).
    # Putting X at the right end overlaps W; W then has a free site at the left end, so the
    # compound move clears the board.
    outline = Outline(rect(0, 0, 10 * MM, 3 * MM))
    static, pl, rt = build(
        [
            Part("W", 4 * MM, 3 * MM, 5 * MM, 3 * MM // 2),
            Part(
                "X",
                4 * MM,
                3 * MM,
                9 * MM,
                3 * MM // 2,
                pads=(smd_pad("1", 1_800_000, 0), smd_pad("2", -1_800_000, 0)),
            ),
        ],
        outline,
    )
    obj, res = run_legalise(static, pl, rt)
    assert obj.key()[:2] == (0, 0) and not res.unplaceable
    assert set(res.moved) == {row(static, "W"), row(static, "X")}


def test_a_big_module_may_overhang_the_board_when_its_pads_are_inside() -> None:
    # The outline rule judges pads; a 12 mm courtyard on a 10 mm board is only a soft finding. A strict
    # courtyard-inside filter would call the part unplaceable.
    outline = Outline(rect(0, 0, 10 * MM, 10 * MM))
    pads = (smd_pad("1", -4 * MM, 0), smd_pad("2", 4 * MM, 0))
    static, pl, rt = build(
        [
            Part("BIG", 12 * MM, 4 * MM, 5 * MM, 5 * MM, pads=pads),
            Part("S", MM, MM, 5 * MM, 5 * MM),
        ],
        outline,
    )
    obj, res = run_legalise(static, pl, rt)
    assert obj.key()[:2] == (0, 0) and not res.unplaceable


def test_overlap_the_rule_lets_through_does_not_block_a_site() -> None:
    # Two through-hole parts may overlap by less than the library margin; the box filter must agree.
    from hard_boards import tht_pad

    from copperlint.solver.place.legalise import Occupancy

    outline = Outline(rect(0, 0, 20 * MM, 20 * MM))
    pads = (tht_pad("1", 0, 0),)
    static, pl, rt = build(
        [
            Part("A", 4 * MM, 4 * MM, 5 * MM, 5 * MM, pads=pads, locked=True),
            Part("B", 4 * MM, 4 * MM, 8_500_000, 5 * MM, pads=pads),
        ],
        outline,
    )
    config = PlaceConfig()
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, {}, config)
    occ = Occupancy(Shapes(static), obj)
    b = row(static, "B")
    shapes = Shapes(static)
    # 0.5 mm overlap (< 1 mm margin): free; 1.5 mm overlap: not free
    assert occ.free(b, shapes.placed(b, 8_500_000, 5 * MM, 0, 0))
    assert not occ.free(b, shapes.placed(b, 7_500_000, 5 * MM, 0, 0))


def test_reserved_big_part_keeps_its_site_and_the_small_parts_make_room() -> None:
    # 20 mm board; B is 12 mm square and starts off the board; S1 and S2 sit where B would fit, F is locked.
    from copperlint.solver.place.geom import outline_box
    from copperlint.solver.place.legalise import reserve_sites

    outline = Outline(rect(0, 0, 20 * MM, 20 * MM))
    static, pl, rt = build(
        [
            Part("B", 12 * MM, 12 * MM, 26 * MM, 10 * MM),
            Part("S1", 2 * MM, 2 * MM, 9 * MM, 10 * MM),
            Part("S2", 2 * MM, 2 * MM, 12 * MM, 9 * MM),
            Part("F", 2 * MM, 2 * MM, 3 * MM, 3 * MM, locked=True),
        ],
        outline,
    )
    config = PlaceConfig()
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, {}, config)
    cons = build_constraints(static, pl, rt, {}, {}, config)
    rec = Recorder(static, config)
    rec.attach(obj)
    rec.begin("legalise", obj)
    shapes = Shapes(static)
    area = {row(static, r): a for r, a in (("B", 144), ("S1", 4), ("S2", 4), ("F", 4))}
    held = reserve_sites(obj, cons, shapes, rec, {r: a * MM * MM for r, a in area.items()})
    b = row(static, "B")
    assert held == [b]
    x, y, rot, side = obj.pose(b)
    box = shapes.placed(b, x, y, rot, side)[0]
    ob = outline_box(pl.outline)
    assert box is not None and box[0] >= ob[0] and box[2] <= ob[2] and box[1] >= ob[1] and box[3] <= ob[3]
    pose_b = obj.pose(b)
    res = legalise(obj, cons, shapes, rec, hold=held)
    assert obj.pose(b) == pose_b and not res.unplaceable
    assert obj.key()[:2] == (0, 0)


def test_a_part_that_fits_nowhere_ends_within_the_enumeration_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    # A shrunken cap still ends the search on a board with no free area, with the no-free-site reason
    monkeypatch.setattr(legalise_mod, "FULL_COVER_ENUM_LIMIT", 1_000)
    outline = Outline(rect(0, 0, 60 * MM, 20 * MM))
    static, pl, rt = build(
        [Part("A", 60 * MM, 20 * MM, 30 * MM, 10 * MM, locked=True), Part("B", MM, MM, 30 * MM, 10 * MM)],
        outline,
    )
    _obj, res = run_legalise(static, pl, rt, legalise_max_candidates=50)
    assert [r for r, _ in res.unplaceable] == [row(static, "B")]


def test_reason_prefers_the_candidate_limit_over_failed_checks() -> None:
    box = (-1_000_000, -1_000_000, 1_000_000, 1_000_000)
    cmin = (None, box)
    oline = (0, 0, 10_000_000, 10_000_000)
    assert "candidate limit" in _no_site_reason(cmin, oline, 50, True)
    assert "none lowered" in _no_site_reason(cmin, oline, 50, False)
    assert "fits nowhere" in _no_site_reason(cmin, oline, 0, False)


def _gap_board() -> tuple[BoardStatic, Placement, Routing]:
    # 80 x 10 mm board. Locked L fills x 0..28.3 and locked R x 32.5..40 (full height): the gap between them
    # is 4.2 mm wide, so a 4 mm part fits only with its centre at x 30.3 .. 30.5 on the 0.1 mm grid. The
    # coarse 1 mm ring lattice from B's start (29, 5) steps over that window; the 0.5 mm one does not. The
    # area right of R (x 40..80) is free and wide.
    outline = Outline(rect(0, 0, 80 * MM, 10 * MM))
    return build(
        [
            Part("L", 28_300_000, 10 * MM, 14_150_000, 5 * MM, locked=True),
            Part("R", 7_500_000, 10 * MM, 36_250_000, 5 * MM, locked=True),
            Part("B", 4 * MM, 4 * MM, 29 * MM, 5 * MM),
        ],
        outline,
    )


def test_a_narrow_gap_beside_the_row_beats_a_far_free_area() -> None:
    static, pl, rt = _gap_board()
    obj, res = run_legalise(static, pl, rt)
    x = obj.pose(row(static, "B"))[0]
    assert obj.key()[:2] == (0, 0) and not res.unplaceable
    assert 30_300_000 <= x <= 30_500_000


def test_only_a_far_area_free_is_still_found() -> None:
    outline = Outline(rect(0, 0, 80 * MM, 10 * MM))
    static, pl, rt = build(
        [
            Part("L", 40 * MM, 10 * MM, 20 * MM, 5 * MM, locked=True),
            Part("B", 4 * MM, 4 * MM, 19 * MM, 5 * MM),
        ],
        outline,
    )
    obj, res = run_legalise(static, pl, rt)
    assert obj.key()[:2] == (0, 0) and not res.unplaceable
    assert obj.pose(row(static, "B"))[0] >= 42 * MM


def test_enumeration_per_call_stays_within_base_plus_full_cover_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []
    real = legalise_mod.search_site

    def spy(*a: object, **kw: object) -> object:
        seen.append(int(kw["max_enum"]))  # type: ignore[call-overload]
        return real(*a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(legalise_mod, "search_site", spy)
    static, pl, rt = _gap_board()
    run_legalise(static, pl, rt)
    base = PlaceConfig().legalise_max_candidates * 40
    assert seen and sum(m - base for m in seen) <= legalise_mod.FULL_COVER_ENUM_LIMIT


def test_two_runs_of_the_gap_board_give_the_same_poses() -> None:
    a = run_legalise(*_gap_board())[0]
    b = run_legalise(*_gap_board())[0]
    assert [a.pose(i) for i in range(3)] == [b.pose(i) for i in range(3)]


def test_without_the_nearest_site_flag_the_first_find_stands() -> None:
    static, pl, rt = _gap_board()
    obj, _ = run_legalise(static, pl, rt, nearest_site=False)
    # the coarse lattice found the far free area; the finer spacings are not asked for a nearer site
    assert obj.pose(row(static, "B"))[0] >= 40 * MM
