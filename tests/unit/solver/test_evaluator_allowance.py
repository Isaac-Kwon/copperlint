"""The search counts allowed instances the way the lint does."""

from __future__ import annotations

from typing import Any

from hard_boards import MM, Part, build, move_of, pose_after, row

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.solver.evaluate import Evaluator, HardFindings

RULES = RuleSet("1.0.0", (REGISTRY.get("HARD-OVERLAP"),), load_catalog())
INTENT: dict[str, Any] = {
    "limits": [
        {
            "id": "A1",
            "rule": "HARD-OVERLAP",
            "param": "allow",
            "value": True,
            "on": {"pair": ["A", "B"]},
            "allowance": {"basis": "mechanical"},
            "note": "a shield can sits over this part",
            "provenance": {"by": "human"},
            "status": "approved",
            "approved_by": "Jane Doe",
        }
    ]
}


def test_an_allowed_overlap_is_not_counted_by_the_search() -> None:
    # A and B overlap (allowed), C is clear of both
    static, placement, routing = build(
        [
            Part("A", 2 * MM, 2 * MM, 0, 0),
            Part("B", 2 * MM, 2 * MM, MM, 0),
            Part("C", 2 * MM, 2 * MM, 10 * MM, 0),
        ]
    )
    ev = Evaluator(static, placement, routing, INTENT, {}, RULES)
    found = HardFindings(ev)
    assert ev.key()[:2] == (0, 0) and ev.hard_violations() == [] and len(found) == 0

    b, c = row(static, "B"), row(static, "C")
    moves = [
        (b, 5 * MM),  # the allowed pair comes apart
        (b, MM),  # and together again
        (c, 2 * MM),  # C onto B: not allowed
        (b, int(1.5 * MM)),  # B moves while it overlaps both
    ]
    now = placement
    for i, x in moves:
        move = move_of(now, i, x, 0)
        now = pose_after(now, move)
        want = lint_body(static, now, routing, INTENT, {}, RULES)["summary"]
        ev.apply(move)
        assert ev.hard_count == want["hard"] == len(found)
        assert ev.hard_mag == round(want["hard_magnitude"] * MM)
        ev.check_drift("allowance")
