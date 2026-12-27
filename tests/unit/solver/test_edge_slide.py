"""Edge anchors without a position: the part is clamped into the edge's span and slides along it."""

from __future__ import annotations

from typing import Any

import pytest
from place_boards import synth
from placer_helpers import FAB, RULESET, approved, full_lint, poses, run

from copperlint.core.model import BoardStatic, Placement
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import Constraints, build_constraints
from copperlint.solver.place.geom import Box, Shapes, boxes_overlap, outline_box
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.run import snap_sites


def _anchors(static: BoardStatic, **edges: str) -> dict[str, Any]:
    return {
        "anchors": [
            approved(id=f"EDGE_{ref}", component=ref, edge=edge) for ref, edge in sorted(edges.items())
        ]
    }


def _rows(static: BoardStatic, *kinds: str) -> list[int]:
    return [next(i for i, fp in enumerate(static.footprints) if fp.ref.startswith(k)) for k in kinds]


def _assert_on_edge(static: BoardStatic, pl: Placement, row: int, edge: str) -> None:
    box = Shapes(static).mount_box(row, int(pl.x[row]), int(pl.y[row]), int(pl.rot[row]), 0)
    assert box is not None
    ob = outline_box(pl.outline)
    k = "WNES".index(edge)
    assert box[k] == ob[k]
    along = 1 if edge in ("W", "E") else 0
    assert ob[along] <= box[along] and box[along + 2] <= ob[along + 2]


@pytest.mark.parametrize("edges", [("W", "E"), ("N", "S"), ("E", "E")])
def test_parts_starting_off_board_end_on_their_edge_inside_the_outline(edges: tuple[str, str]) -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    a, b = _rows(static, "U", "R")
    intent = _anchors(static, **{static.footprints[a].ref: edges[0], static.footprints[b].ref: edges[1]})
    res = run(static, pl, rt, facts, intent, mode="scratch", seed=1)
    assert res.key_after[0] == 0
    _assert_on_edge(static, res.placement, a, edges[0])
    _assert_on_edge(static, res.placement, b, edges[1])
    again = run(static, pl, rt, facts, intent, mode="scratch", seed=1)
    assert poses(again.placement) == poses(res.placement)


def test_moves_keep_a_sliding_part_on_its_edge_line() -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    (row,) = _rows(static, "U")
    intent = _anchors(static, **{static.footprints[row].ref: "W"})
    cons: Constraints = build_constraints(static, pl, rt, intent, facts, PlaceConfig())
    assert cons.movable(row)
    axis, value = cons.slide[row]
    assert axis == 0
    assert cons.rot_sets[row] == (0,)
    obj = Objective.create(static, pl, rt, intent, FAB, RULESET, facts, PlaceConfig())
    mv = Mover(obj, cons, Shapes(static)).translate(row, 3_000_000, 1_000_000)
    assert mv is not None
    assert (mv.x, mv.y) == ((value,), (cons.snap_y(int(pl.y[row]) + 1_000_000),))


@pytest.mark.parametrize("extra", [{"at_mm": [1.0, 5.0]}, {}])
def test_an_anchor_with_a_position_or_a_locked_part_stays_frozen(extra: dict[str, Any]) -> None:
    static, pl, rt, facts = synth(16, 3)
    (row,) = _rows(static, "U")
    entry = approved(id="A", component=static.footprints[row].ref, edge="W", **extra)
    if not extra:
        locked = pl.locked.copy()
        locked[row] = True
        pl = Placement(x=pl.x, y=pl.y, rot=pl.rot, side=pl.side, locked=locked, outline=pl.outline)
    cons = build_constraints(static, pl, rt, {"anchors": [entry]}, facts, PlaceConfig())
    assert cons.frozen(row) and row not in cons.slide


def _fired(body: dict[str, Any], rule: str, ref: str) -> list[dict[str, Any]]:
    return [v for v in body["violations"] if v["rule"] == rule and ref in v["refs"]]


@pytest.mark.parametrize("edge", ["N", "E", "S", "W"])
@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize("side", [0, 1])
def test_snapped_edge_and_position_anchor_satisfies_the_rule(edge: str, rot: int, side: int) -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    (row,) = _rows(static, "R")
    sides = pl.side.copy()
    sides[row] = side
    pl = Placement(x=pl.x, y=pl.y, rot=pl.rot, side=sides, locked=pl.locked, outline=pl.outline)
    ref = static.footprints[row].ref
    entry = approved(id="A", component=ref, edge=edge, at_mm=[6.0, 5.0], rot_deg=rot)
    intent = {"anchors": [entry]}
    sites, _ = snap_sites(static, pl, rt, intent, FAB, RULESET, facts, PlaceConfig())
    x, y, r = sites[row]
    assert (x if edge in ("N", "S") else y) == (6_000_000 if edge in ("N", "S") else 5_000_000)
    done = pl.with_pose(row, x=x, y=y, rot=r)
    assert _fired(full_lint(static, done, rt, facts, intent), "HARD-ANCHOR", ref) == []


@pytest.mark.parametrize("edge", ["N", "E", "S", "W"])
@pytest.mark.parametrize("at", [{"at_mm": [6.0, 5.0]}, {}])
def test_a_placed_part_stops_its_inset_inside_the_edge(edge: str, at: dict[str, Any]) -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    (row,) = _rows(static, "R")
    ref = static.footprints[row].ref
    intent = {"anchors": [approved(id="A", component=ref, edge=edge, inset_mm=0.5, **at)]}
    res = run(static, pl, rt, facts, intent, mode="scratch", seed=1)
    assert _fired(full_lint(static, res.placement, rt, facts, intent), "HARD-ANCHOR", ref) == []
    end = res.placement
    box = Shapes(static).mount_box(row, int(end.x[row]), int(end.y[row]), int(end.rot[row]), 0)
    assert box is not None
    k = "WNES".index(edge)
    inside = (box[k] - outline_box(end.outline)[k]) * (1 if k < 2 else -1)
    assert abs(inside - 500_000) <= 50_000  # the anchor tolerance


def test_one_run_places_an_edge_and_position_anchor_from_off_the_board() -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    (row,) = _rows(static, "U")
    ref = static.footprints[row].ref
    intent = {"anchors": [approved(id="A", component=ref, edge="N", at_mm=[10.0, 9.0])]}
    res = run(static, pl, rt, facts, intent, mode="scratch", seed=1)
    body = full_lint(static, res.placement, rt, facts, intent)
    assert _fired(body, "HARD-ANCHOR", ref) == [] and _fired(body, "HARD-OUTLINE", ref) == []
    assert int(res.placement.x[row]) == 10_000_000
    _assert_on_edge(static, res.placement, row, "N")


def test_the_anchor_step_spreads_parts_that_share_an_edge() -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    rows = _rows(static, "U", "R", "C")
    x, y = pl.x.copy(), pl.y.copy()
    ob = outline_box(pl.outline)
    for r in rows:  # all in front of the same point of the edge
        x[r], y[r] = ob[2] + 5_000_000, (ob[1] + ob[3]) // 2
    pl = Placement(x=x, y=y, rot=pl.rot, side=pl.side, locked=pl.locked, outline=pl.outline)
    intent = _anchors(static, **{static.footprints[r].ref: "E" for r in rows})
    sites, notes = snap_sites(static, pl, rt, intent, FAB, RULESET, facts, PlaceConfig())
    assert notes == []
    shapes = Shapes(static)
    boxes: list[Box] = []
    for r in rows:
        done = pl.with_pose(r, x=sites[r][0], y=sites[r][1], rot=sites[r][2])
        _assert_on_edge(static, done, r, "E")
        b = shapes.both(r, *sites[r], 0)
        assert b is not None
        boxes.append(b)
    assert not any(boxes_overlap(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1 :])
    again = snap_sites(static, pl, rt, intent, FAB, RULESET, facts, PlaceConfig())
    assert again == (sites, notes)


def test_the_anchor_step_moves_an_edge_part_off_a_locked_one() -> None:
    static, pl, rt, facts = synth(16, 3, off_board=True)
    a, b = _rows(static, "U", "R")
    ob = outline_box(pl.outline)
    x, y, locked = pl.x.copy(), pl.y.copy(), pl.locked.copy()
    x[a], y[a] = ob[0] + 2_000_000, (ob[1] + ob[3]) // 2
    x[b], y[b] = ob[0] - 5_000_000, y[a]
    locked[a] = True
    pl = Placement(x=x, y=y, rot=pl.rot, side=pl.side, locked=locked, outline=pl.outline)
    intent = _anchors(static, **{static.footprints[b].ref: "W"})
    sites, notes = snap_sites(static, pl, rt, intent, FAB, RULESET, facts, PlaceConfig())
    assert notes == [] and a not in sites
    shapes = Shapes(static)
    fixed = shapes.both(a, int(x[a]), int(y[a]), int(pl.rot[a]), 0)
    moved = shapes.both(b, *sites[b], 0)
    assert fixed is not None and moved is not None and not boxes_overlap(fixed, moved)
