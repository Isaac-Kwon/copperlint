"""HARD findings split by owner: movable part involved, or only locked / anchored parts."""

from __future__ import annotations

from hard_boards import MM, Part, build, row
from placer_helpers import FAB, RULESET

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.engine import lint
from copperlint.solver.place import PlaceConfig, place
from copperlint.solver.place.classify import split_hard, split_violations
from copperlint.solver.place.constraints import build_constraints


def _board() -> tuple[BoardStatic, Placement, Routing]:
    # A and B are locked and overlap each other (nobody can fix that); C overlaps A and may move.
    return build(
        [
            Part("A", 2 * MM, 2 * MM, 0, 0, locked=True),
            Part("B", 2 * MM, 2 * MM, 500_000, 0, locked=True),
            Part("C", 2 * MM, 2 * MM, -500_000, 500_000),
        ]
    )


def test_overlap_of_two_locked_parts_is_not_the_placers() -> None:
    static, pl, rt = _board()
    body = lint(static, pl, rt, {}, FAB, RULESET)["body"]
    cons = build_constraints(static, pl, rt, {}, {}, PlaceConfig())
    sp = split_hard(static, cons, body)
    assert sorted(tuple(sorted(r)) for _, _, r in sp.fixed_only) == [("A", "B")]
    assert sorted(tuple(sorted(r)) for _, _, r in sp.movable) == [("A", "C"), ("B", "C")]
    assert not sp.legal and sp.counts() == {"hard_movable": 2, "hard_fixed_only": 1, "hard_unattributed": 0}


def test_placement_clears_the_movable_findings_and_keeps_the_fixed_only_one() -> None:
    static, pl, rt = _board()
    res = place(static, pl, rt, {}, FAB, RULESET, {}, PlaceConfig(max_candidates=4000, polish_max_passes=2))
    body = lint(static, res.placement, rt, {}, FAB, RULESET)["body"]
    sp = split_hard(static, res.constraints, body)
    assert sp.legal
    assert [tuple(sorted(r)) for _, _, r in sp.fixed_only] == [("A", "B")]
    assert body["summary"]["hard"] == 1
    c = row(static, "C")
    assert res.moved == (c,)


def test_a_finding_without_a_footprint_is_unattributed() -> None:
    static, pl, rt = _board()
    cons = build_constraints(static, pl, rt, {}, {}, PlaceConfig())
    sp = split_violations(static, cons, [("X:1", "HARD-OUTLINE", ["not-a-key"], ["?"])])
    assert sp.legal and len(sp.unattributed) == 1 and not sp.fixed_only
