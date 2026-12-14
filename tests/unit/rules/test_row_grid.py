"""ROW-ALIGN and GRID-SNAP on the multi-channel test board, and the row and tidy generators."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np
from pattern_board_builder import board_text, tokens
from pattern_board_builder import intent as board_intent
from perturb import Model, check_invariants
from soft_board_builder import check_deltas, move_of, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.rules.registry import REGISTRY
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base

_read = parse_board(board_text(placement="reference"))
STATIC, PLACEMENT, ROUTING = _read.static, _read.placement, _read.routing
TOKENS = tokens()
ROW, GRID = REGISTRY.get("ROW-ALIGN"), REGISTRY.get("GRID-SNAP")
RB = [STATIC.index[TOKENS[f"RB{k}"]] for k in range(1, 9)]


def _intent(kind: str, status: str = "approved", **fields: Any) -> dict[str, Any]:
    entry = {
        "id": kind,
        "kind": kind,
        "status": status,
        "provenance": {"by": "human", "source": "test"},
        "parts": [TOKENS[f"RB{k}"] for k in range(1, 9)],
        **fields,
    }
    return {**board_intent(approved=True), "layout_patterns": [entry]}


ROW_INTENT = _intent("row", axis="y")
TIDY_INTENT = _intent("tidy", grid_mm=0.5, rotation="same")


def _at(placement: Placement, row: int, dx: int = 0, dy: int = 0, turn: int = 0) -> Placement:
    return placement.with_pose(
        row,
        x=int(placement.x[row]) + dx,
        y=int(placement.y[row]) + dy,
        rot=(int(placement.rot[row]) + turn) % 360_000,
    )


def _apply(placement: Placement, proposal: base.Proposal) -> Placement:
    x, y, rot = np.array(placement.x), np.array(placement.y), np.array(placement.rot)
    for row, mx, my, mrot in proposal.moves:
        x[row], y[row], rot[row] = mx, my, mrot
    return replace(placement, x=x, y=y, rot=rot)


def _evaluator(placement: Placement, intent: dict[str, Any]) -> Evaluator:
    return Evaluator(STATIC, placement, ROUTING, load_intent(intent), load_fab(None), default_ruleset(), {})


def _generate(
    placement: Placement, intent: dict[str, Any], frozen: dict[int, str] | None = None
) -> base.Proposal:
    entry = intent["layout_patterns"][0]["id"]
    proposal = base.generate(STATIC, placement, intent, entry, frozen or {})
    return base.screen(_evaluator(placement, intent), proposal)


def _scattered() -> Placement:
    return _at(_at(PLACEMENT, RB[2], dx=630_000, dy=270_000), RB[4], turn=90_000)


def test_row_names_the_moved_part() -> None:
    found, ctx = run(ROW, STATIC, PLACEMENT, intent=ROW_INTENT)
    assert found == [] and ctx.unknowns == []
    found, _ = run(ROW, STATIC, _scattered(), intent=ROW_INTENT)
    assert [(v.ids[1], v.extra["check"]) for v in found] == [
        (STATIC.footprints[RB[2]].key, "offset"),
        (STATIC.footprints[RB[2]].key, "pitch"),
        (STATIC.footprints[RB[4]].key, "rotation"),
    ]
    assert [v.measured for v in found] == [630_000, 270_000, 90_000]
    assert [a.tool for a in ROW.fix_actions(found[0])] == ["apply_pattern"]


def test_row_given_pitch_and_rotation() -> None:
    step = int(PLACEMENT.y[RB[1]]) - int(PLACEMENT.y[RB[0]])
    given = _intent("row", axis="y", pitch_mm=abs(step) / 1e6, rotation_deg=90)
    found, _ = run(ROW, STATIC, PLACEMENT, intent=given)
    assert {v.extra["check"] for v in found} == {"rotation"}
    assert len(found) == 8 and len(found[0].ids) == 1
    done = _apply(PLACEMENT, _generate(PLACEMENT, given))
    assert run(ROW, STATIC, done, intent=given)[0] == []


def test_grid_snap_distance_and_rotation() -> None:
    done = _apply(PLACEMENT, _generate(PLACEMENT, TIDY_INTENT))
    assert run(GRID, STATIC, done, intent=TIDY_INTENT)[0] == []
    off = _at(_at(done, RB[0], dx=120_000, dy=160_000), RB[3], turn=180_000)
    found, _ = run(GRID, STATIC, off, intent=TIDY_INTENT)
    assert [(v.ids[-1], v.extra["check"], v.measured) for v in found] == [
        (STATIC.footprints[RB[0]].key, "snap", 200_000),
        (STATIC.footprints[RB[3]].key, "rotation", 180_000),
    ]
    assert len(found[0].ids) == 1
    assert run(GRID, STATIC, off, intent=TIDY_INTENT, params={"snap_tol_mm": 0.3})[0][0].extra["check"] == (
        "rotation"
    )


def test_apply_clears_the_rules_and_locked_parts_stay() -> None:
    start = _scattered()
    for rule, intent in ((ROW, ROW_INTENT), (GRID, TIDY_INTENT)):
        proposal = _generate(start, intent)
        assert proposal == _generate(start, intent) and proposal.skipped == ()
        done = _apply(start, proposal)
        assert run(rule, STATIC, done, intent=intent)[0] == []
        assert _evaluator(done, intent).score().hard_count <= _evaluator(start, intent).score().hard_count
        assert _generate(done, intent).moves == ()
        locked = _generate(start, intent, {RB[2]: "intent_lock"})
        assert [(s.row, s.reason) for s in locked.skipped] == [(RB[2], "locked")]
        found = run(rule, STATIC, _apply(start, locked), intent=intent)[0]
        assert {v.ids[-1] for v in found} <= {STATIC.footprints[RB[2]].key}


def test_delta_equals_full_evaluation() -> None:
    moves = [
        move_of(PLACEMENT, RB[0], x=int(PLACEMENT.x[RB[0]]) + 300_000),
        move_of(PLACEMENT, RB[7], y=int(PLACEMENT.y[RB[7]]) + 700_000),
        move_of(PLACEMENT, RB[3], rot=180_000),
    ]
    check_deltas(ROW, STATIC, PLACEMENT, moves, intent=ROW_INTENT)
    check_deltas(GRID, STATIC, PLACEMENT, moves, intent=TIDY_INTENT)


def test_without_an_approved_entry_or_a_part() -> None:
    for rule, kind in ((ROW, "row"), (GRID, "tidy")):
        fields = {"axis": "y"} if kind == "row" else {}
        found, ctx = run(rule, STATIC, PLACEMENT, intent=_intent(kind, "proposed", **fields))
        assert found == [] and ctx.not_applicable_reason
        parts = [TOKENS["RB1"], "NOPE1", TOKENS["RB3"]]
        _, ctx = run(rule, STATIC, PLACEMENT, intent=_intent(kind, parts=parts, **fields))
        assert ctx.not_applicable_reason is None and ctx.unknowns


def test_declared_invariants() -> None:
    model: Model = (replace(STATIC, origin=(0, 0)), _scattered(), ROUTING)
    for rule, intent in ((ROW, ROW_INTENT), (GRID, TIDY_INTENT)):
        assert check_invariants(model, default_ruleset(), rule, intent_doc=intent) == []
