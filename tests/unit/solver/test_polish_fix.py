"""The polish fix pass searches a site only for a part a HARD finding names."""

from __future__ import annotations

import pytest
from hard_boards import MM, Part, build, row
from placer_helpers import FAB, RULESET

from copperlint.solver.place import PlaceConfig
from copperlint.solver.place import polish as polish_mod
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.polish import Polisher


def test_a_soft_finding_never_sends_its_part_to_the_hard_site_search(monkeypatch: pytest.MonkeyPatch) -> None:
    # B overlaps A, both locked (a HARD-OVERLAP that stays); S sits alone on the bottom (SIDE, a SOFT
    # finding whose fixes include "legalise"). The site search takes only a site that lowers HARD, and no
    # move of S can: S is never searched (it was, pricing every free site, while any HARD finding was left).
    parts = [
        Part("A", 2 * MM, 2 * MM, 0, 0, locked=True),
        Part("B", 2 * MM, 2 * MM, MM, 0, locked=True),
        *(Part(f"T{i}", MM, MM, -30 * MM + 4 * MM * i, 30 * MM) for i in range(4)),
        Part("S", MM, MM, 30 * MM, -30 * MM, side=1),
    ]
    static, pl, rt = build(parts)
    config = PlaceConfig()
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, {}, config)
    assert [v.refs for v in obj.rule_violations("SIDE")] == [("S",)]
    cons = build_constraints(static, pl, rt, {}, {}, config)
    shapes = Shapes(static)
    rec = Recorder(static, config)
    rec.attach(obj)
    rec.begin("polish", obj)
    searched: list[str] = []
    real = polish_mod.legalise_row

    def spy(*args, **kw):  # type: ignore[no-untyped-def]
        searched.append(static.footprints[args[5]].ref)
        return real(*args, **kw)

    monkeypatch.setattr(polish_mod, "legalise_row", spy)
    Polisher(obj, cons, shapes, Mover(obj, cons, shapes), (), rec).fix_pass()
    assert searched == []
    assert obj.key()[0] == 1
    assert obj.pose(row(static, "S"))[:2] == (30 * MM, -30 * MM)
