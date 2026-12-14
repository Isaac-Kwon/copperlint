"""The test point generator: applying it clears TESTPOINT and keeps legal points where they are."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np
from soft_board_builder import MM, Part, build, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Placement
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.rules.registry import REGISTRY
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base

INTENT: dict[str, Any] = {
    "schema": "copperlint/intent@0",
    "project": {"name": "test"},
    "layout_patterns": [
        {
            "id": "tps",
            "kind": "testpoints",
            "status": "approved",
            "provenance": {"by": "human", "evidence": "test"},
            "parts": ["TP1", "TP2", "TP3", "TP4"],
        }
    ],
}
# TP2 crowds TP1, TP4 is parked off the board, U1 takes the room to the right
STATIC, PLACEMENT, ROUTING = build(
    [
        Part("TP1", [("1", 0, 0, "A")], at=(0, 0)),
        Part("TP2", [("1", 0, 0, "B")], at=(MM, 0)),
        Part("TP3", [("1", 0, 0, "C")], at=(0, 10 * MM)),
        Part("TP4", [("1", 0, 0, "D")], at=(60 * MM, 0)),
        Part("U1", [("1", 0, 0, "E")], at=(4 * MM, 0), half=(2 * MM, 2 * MM)),
    ],
    outline_half=30 * MM,
)


def _apply(proposal: base.Proposal) -> Placement:
    x, y = np.array(PLACEMENT.x), np.array(PLACEMENT.y)
    for row, mx, my, _ in proposal.moves:
        x[row], y[row] = mx, my
    return replace(PLACEMENT, x=x, y=y)


def _evaluator() -> Evaluator:
    return Evaluator(STATIC, PLACEMENT, ROUTING, load_intent(INTENT), load_fab(None), default_ruleset(), {})


def test_apply_clears_the_rule_and_keeps_legal_points() -> None:
    proposal = base.screen(_evaluator(), base.generate(STATIC, PLACEMENT, INTENT, "tps", {}))
    assert proposal.skipped == ()
    assert sorted(m[0] for m in proposal.moves) == [1, 3]
    done = _apply(proposal)
    assert run(REGISTRY.get("TESTPOINT"), STATIC, done, intent=INTENT)[0] == []
    assert base.generate(STATIC, done, INTENT, "tps", {}).moves == ()


def test_a_locked_crowding_part_stays() -> None:
    proposal = base.generate(STATIC, PLACEMENT, INTENT, "tps", {1: "intent_lock"})
    assert [(s.ref, s.reason) for s in proposal.skipped] == [("TP2", "locked")]
    assert [m[0] for m in proposal.moves] == [3]


def test_reference_off_the_board() -> None:
    start = PLACEMENT.with_pose(0, x=80 * MM)
    proposal = base.generate(STATIC, start, INTENT, "tps", {})
    assert proposal.moves == () and [s.reason for s in proposal.skipped] == ["reference_unplaced"]
