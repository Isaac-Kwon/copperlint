"""The ring-at-once push enumeration lists exactly the poses (estimate, order, pose) of the one-pose-at-a-time
reference, on synthetic boards whose parts are piled up, parked off the board, locked or tethered."""

from __future__ import annotations

import random

import pytest
from place_boards import synth
from placer_helpers import FAB, RULESET

from copperlint.core.model import Placement
from copperlint.rules.base import Move
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.geom import Shapes, outline_box
from copperlint.solver.place.legalise import (
    Occupancy,
    _push_candidates,  # pyright: ignore[reportPrivateUsage]
    _push_candidates_slow,  # pyright: ignore[reportPrivateUsage]
    _steps,  # pyright: ignore[reportPrivateUsage]
)
from copperlint.solver.place.objective import Objective


@pytest.mark.parametrize(("n", "seed", "off"), [(30, 3, True), (40, 5, False), (60, 9, False)])
def test_push_candidates_equal_the_reference(n: int, seed: int, off: bool) -> None:
    static, pl, rt, facts = synth(n, seed, off_board=off)
    rng = random.Random(seed)
    locked = pl.locked.copy()
    for r in rng.sample(range(n), n // 6):
        locked[r] = True
    pl = Placement(pl.x, pl.y, pl.rot, pl.side, locked, pl.outline)
    ob = outline_box(pl.outline)
    key = static.footprints[1].key
    tether = ((key, (ob[0] + ob[2]) // 2, (ob[1] + ob[3]) // 2, 8_000_000),)
    config = PlaceConfig(mode="scratch", tethers=tether)
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, facts, config)
    cons = build_constraints(static, pl, rt, {}, facts, config)
    shapes = Shapes(static)
    # pile most movable parts onto a few spots near the middle of the board
    spots = [(rng.randint(ob[0], ob[2]), rng.randint(ob[1], ob[3])) for _ in range(3)]
    for r in range(n):
        if cons.movable(r) and rng.random() < 0.8:
            x, y = rng.choice(spots)
            _, _, rot, side = obj.pose(r)
            obj.apply(Move((r,), (cons.snap_x(x),), (cons.snap_y(y),), (rot,), (side,)))
    occ = Occupancy(shapes, obj)
    seen = 0
    for r in range(n):
        x0, y0, rot0, side = obj.pose(r)
        rel = [b for b in shapes.rel(r, rot0, side) if b is not None]
        min_side = min((min(b[2] - b[0], b[3] - b[1]) for b in rel), default=cons.grid * 4)
        coarse = max(cons.grid, -(-(min_side // 4) // cons.grid) * cons.grid)
        assert _steps(cons, coarse)
        rots = [rot0, *[q for q in cons.rot_sets[r] if q != rot0]]
        for sites in (1, 6):
            fast = _push_candidates(obj, cons, shapes, occ, r, rots, ob, coarse, sites)
            slow = _push_candidates_slow(obj, cons, shapes, occ, r, rots, ob, coarse, sites)
            assert fast == slow, r
            seen += len(fast)
    assert seen > 0
