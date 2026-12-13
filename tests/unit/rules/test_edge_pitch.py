"""EDGE-PITCH on the multi-channel test board: pitch, line and rotation of the connector rail."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from pattern_board_builder import board_text, intent, tokens
from perturb import Model, check_invariants
from soft_board_builder import check_deltas, move_of, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.rules.registry import REGISTRY

_read = parse_board(board_text())
STATIC, PLACEMENT, ROUTING = _read.static, _read.placement, _read.routing
RULE = REGISTRY.get("EDGE-PITCH")
TOKENS = tokens()
INTENT = intent(approved=True)


def _row(name: str) -> int:
    return STATIC.index[TOKENS[name]]


J1, J4 = _row("J1"), _row("J4")


def _y(row: int) -> int:
    return int(PLACEMENT.y[row])


def test_ideal_placement_has_no_finding() -> None:
    found, ctx = run(RULE, STATIC, PLACEMENT, intent=INTENT)
    assert found == []
    assert ctx.not_applicable_reason is None and ctx.unknowns == []


def test_pitch_align_and_rotation_name_only_the_moved_part() -> None:
    moved = PLACEMENT.with_pose(J4, x=int(PLACEMENT.x[J4]) + 200_000, y=_y(J4) + 500_000, rot=90_000)
    found, _ = run(RULE, STATIC, moved, intent=INTENT)
    assert [v.extra["check"] for v in found] == ["align", "pitch", "rotation"]
    assert {v.ids[1] for v in found} == {STATIC.footprints[J4].key}
    assert [v.measured for v in found] == [200_000, 500_000, 90_000]
    assert [a.tool for a in RULE.fix_actions(found[0])] == ["apply_pattern"]


def test_limits_of_one_entry() -> None:
    moved = PLACEMENT.with_pose(J4, y=_y(J4) + 500_000)
    found, _ = run(RULE, STATIC, moved, intent=INTENT, params={"pitch_tol_mm": 1.0})
    assert found == []


def test_delta_equals_full_evaluation() -> None:
    moves = [
        move_of(PLACEMENT, J4, y=_y(J4) + 500_000),
        move_of(PLACEMENT, J1, x=int(PLACEMENT.x[J1]) + 300_000),
        move_of(PLACEMENT, _row("J8"), rot=180_000),
        move_of(PLACEMENT, _row("U0"), y=0),
    ]
    check_deltas(RULE, STATIC, PLACEMENT, moves, intent=INTENT)


def test_without_an_approved_entry_or_a_part() -> None:
    found, ctx = run(RULE, STATIC, PLACEMENT, intent=intent(approved=False))
    assert found == [] and ctx.not_applicable_reason
    entry: dict[str, Any] = next(e for e in INTENT["layout_patterns"] if e["id"] == "jacks")
    parts = ["NOPE1", *entry["parts"][1:]]
    found, ctx = run(RULE, STATIC, PLACEMENT, intent={"layout_patterns": [{**entry, "parts": parts}]})
    assert found == [] and ctx.not_applicable_reason is None and ctx.unknowns


def test_declared_invariants() -> None:
    model: Model = (replace(STATIC, origin=(0, 0)), PLACEMENT.with_pose(J4, y=_y(J4) + 500_000), ROUTING)
    assert check_invariants(model, default_ruleset(), RULE, intent_doc=INTENT) == []
