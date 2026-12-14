"""Edge anchors without a position: the part is clamped into the edge's span and slides along it."""

from __future__ import annotations

from typing import Any

import pytest
from place_boards import synth
from placer_helpers import FAB, RULESET, approved, full_lint, poses, run

from copperlint.core.model import BoardStatic, Placement
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import Constraints, build_constraints
from copperlint.solver.place.geom import Shapes, outline_box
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
