"""The rooms generator: keep-in entries that validate, do not overlap and are judged by CON-REGION."""

from __future__ import annotations

import json
from typing import Any

from soft_board_builder import MM, Part, build, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.merge import merge_proposal
from copperlint.pipeline import load_intent
from copperlint.rules.registry import REGISTRY
from copperlint.solver.patterns import base
from copperlint.solver.patterns.rooms import room_constraints

HUMAN = {"by": "human", "evidence": "test"}
INTENT: dict[str, Any] = {
    "schema": "copperlint/intent@0",
    "project": {"name": "test"},
    "groups": [{"id": "power", "status": "approved", "provenance": HUMAN, "components": ["U1", "C1"]}],
    "layout_patterns": [
        {
            "id": "plan",
            "kind": "rooms",
            "status": "approved",
            "provenance": HUMAN,
            "blocks": [{"id": "psu", "groups": ["power"]}, {"id": "io", "parts": ["J1", "R1"]}],
        }
    ],
}
STATIC, PLACEMENT, ROUTING = build(
    [
        Part("U1", half=(4 * MM, 4 * MM)),
        Part("C1"),
        Part("J1", half=(2 * MM, 6 * MM)),
        Part("R1"),
    ],
    outline_half=30 * MM,
)
ENTRY = INTENT["layout_patterns"][0]


def _span(c: dict[str, Any]) -> tuple[float, float]:
    xs = [p[0] for p in c["polygon_mm"]]
    return min(xs), max(xs)


def test_one_strip_per_block_shared_by_area() -> None:
    found, notes = room_constraints(STATIC, PLACEMENT, INTENT, ENTRY)
    assert notes == ()
    assert [c["id"] for c in found] == ["room-plan-psu", "room-plan-io"]
    assert [c["components"] for c in found] == [["U1", "C1"], ["J1", "R1"]]
    (a0, a1), (b0, b1) = _span(found[0]), _span(found[1])
    assert (a0, b1) == (-30.0, 30.0) and b0 - a1 == 1.0
    assert a1 - a0 > b1 - b0  # the larger block gets the wider strip
    assert (found, notes) == room_constraints(STATIC, PLACEMENT, INTENT, ENTRY)


def test_proposed_constraints_validate_and_are_checked_once_approved() -> None:
    found, _ = room_constraints(STATIC, PLACEMENT, INTENT, ENTRY)
    proposed = [{**c, "status": "proposed", "provenance": {"by": "ai", "source": "t"}} for c in found]
    merged = merge_proposal(INTENT, {"schema": "copperlint/intent@0", "constraints": proposed}, static=STATIC)
    assert merged.refused == []
    load_intent(merged.doc)

    approved = {"constraints": [{**c, "status": "approved", "provenance": HUMAN} for c in found]}
    left, right = (sum(_span(c)) / 2 for c in found)
    inside = PLACEMENT
    for row, x in enumerate((left, left, right, right)):
        inside = inside.with_pose(row, x=round(x * MM), y=(row % 2) * 15 * MM)
    rule = REGISTRY.get("CON-REGION")
    assert run(rule, STATIC, inside, intent=approved)[0] == []
    outside = inside.with_pose(2, x=round(left * MM))
    assert [v.refs for v in run(rule, STATIC, outside, intent=approved)[0]] == [("J1",)]


def test_the_generator_moves_nothing_and_lists_the_entries() -> None:
    proposal = base.generate(STATIC, PLACEMENT, INTENT, "plan", {})
    assert proposal.moves == () and proposal.skipped == ()
    listed = [json.loads(n) for n in proposal.notes if n.startswith("{")]
    assert listed == room_constraints(STATIC, PLACEMENT, INTENT, ENTRY)[0]


def test_unknown_group_and_a_board_too_small() -> None:
    entry = {**ENTRY, "blocks": [{"id": "x", "groups": ["nope"]}]}
    found, notes = room_constraints(STATIC, PLACEMENT, INTENT, entry)
    assert found == [] and "x: no approved group nope" in notes
    static, placement, _ = build(
        [Part("J1", half=(4 * MM, 4 * MM)), Part("R1", half=(4 * MM, 4 * MM))], 5 * MM
    )
    entry = {**ENTRY, "blocks": [{"id": "a", "parts": ["J1"]}, {"id": "b", "parts": ["R1"]}]}
    found, notes = room_constraints(static, placement, INTENT, entry)
    assert found == [] and notes
