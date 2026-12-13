"""SYM-CHANNEL on the synthetic multi-channel board."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from pattern_board_builder import board_text, intent, tokens
from perturb import check_invariants
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Side
from copperlint.io.kicad_file.reader import ReadResult, parse_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.sym_channel import SymChannel
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

MM = 1_000_000
RULE = SymChannel()
TOKENS = tokens()


def read(placement: str = "ideal") -> ReadResult:
    return parse_board(board_text(placement=placement))  # type: ignore[arg-type]


def row(board: ReadResult, name: str) -> int:
    return next(i for i, fp in enumerate(board.static.footprints) if fp.symbol_path == TOKENS[name])


def moved(board: ReadResult, name: str, dx: int = 0, dy: int = 0, **pose: int) -> Any:
    r = row(board, name)
    p = board.placement
    return p.with_pose(r, x=int(p.x[r]) + dx, y=int(p.y[r]) + dy, **pose)  # type: ignore[arg-type]


def run(
    board: ReadResult, placement: Any = None, doc: dict[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    ctx = RuleContext(RULE.id, 1.0, {})
    found = RULE.violations(
        board.static,
        placement if placement is not None else board.placement,
        board.routing,
        doc if doc is not None else intent(approved=True),
        ctx,
    )
    return found, ctx


def named(board: ReadResult, found: list[Violation]) -> list[tuple[str, str, int]]:
    by_key = {fp.key: i for i, fp in enumerate(board.static.footprints)}
    names = {row(board, n): n for n in TOKENS}
    return [(names[by_key[v.ids[0]]], str(v.extra["check"]), v.measured) for v in found]


def test_registered_and_clean_on_the_ideal_board() -> None:
    assert REGISTRY.get("SYM-CHANNEL").default_priority == "P3"
    board = read()
    found, ctx = run(board)
    assert found == [] and ctx.not_applicable_reason is None
    # 7 array channels of 4 members and the mirrored leg of 4, three checks each
    assert RULE.instance_counts(*_args(board), ctx, found) == (3 * (7 * 4 + 4), 0)


def _args(board: ReadResult) -> tuple[Any, Any, Any, Any]:
    return board.static, board.placement, board.routing, intent(approved=True)


@pytest.mark.parametrize(("dx", "fires"), [(100_000, False), (100_001, True), (500_000, True)])
def test_pose_limit_is_strict(dx: int, fires: bool) -> None:
    board = read()
    found, _ = run(board, moved(board, "CH3/C1", dx=dx))
    assert named(board, found) == ([("CH3/C1", "pose", dx)] if fires else [])


def test_rotation_side_and_mirror_findings() -> None:
    board = read()
    found, _ = run(board, moved(board, "CH3/R", rot=90_000))
    assert named(board, found) == [("CH3/R", "rotation", 90_000)]
    found, _ = run(board, moved(board, "CH3/R", rot=90_000, side=Side.BOTTOM))
    assert named(board, found) == [("CH3/R", "side", 1)]
    found, _ = run(board, moved(board, "B/RIN", dy=300_000))
    assert named(board, found) == [("B/RIN", "pose", 300_000)]
    # the lead of a mirrored copy carries the mirrored rotation
    found, _ = run(board, moved(board, "B/U", rot=0))
    assert ("B/U", "rotation", 180_000) in named(board, found)


def test_an_entry_limit_and_the_not_applicable_and_unknown_cases() -> None:
    board = read()
    shifted = moved(board, "CH3/C1", dx=500_000)
    doc = intent(approved=True)
    doc["limits"] = [
        {
            "id": "loose",
            "rule": "SYM-CHANNEL",
            "param": "max_pose_mm",
            "value": 1.0,
            "on": {"group": "layout_patterns/adc"},
            "status": "approved",
            "provenance": {"by": "human", "evidence": "test"},
        }
    ]
    assert run(board, shifted, doc)[0] == []
    found, ctx = run(board, shifted, intent(approved=False))
    assert found == [] and ctx.not_applicable_reason
    doc = intent(approved=True)
    doc["layout_patterns"][0]["channels"][2]["parts"][1] = "/nowhere"
    found, ctx = run(board, None, doc)
    assert found == [] and len(ctx.unknowns) == 1 and "/nowhere" in str(ctx.unknowns[0])


def test_deltas_match_the_full_evaluation() -> None:
    board = read()
    p = board.placement
    u1, c, r = row(board, "CH1/U"), row(board, "CH3/C1"), row(board, "B/RIN")
    moves = [
        move_of(p, c, x=int(p.x[c]) + MM),
        move_of(p, u1, y=int(p.y[u1]) + MM),
        move_of(p, r, rot=90_000),
        move_of(p, c, side=1),
    ]
    check_deltas(RULE, board.static, p, moves, intent=intent(approved=True), facts={})


def test_declared_invariants() -> None:
    board = read()
    p = moved(board, "CH3/C1", dx=500_000)
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    # origin (0, 0) so that the harness maps report positions; the mirror entry names a board axis, so a
    # quarter turn does not preserve it
    model = (replace(board.static, origin=(0, 0)), p, board.routing)
    doc = intent(approved=True)
    doc["layout_patterns"] = [e for e in doc["layout_patterns"] if e["kind"] == "array"]
    assert check_invariants(model, ruleset, RULE, intent_doc=doc) == []


def test_fix_actions_offer_apply_pattern_where_the_generator_can_act() -> None:
    board = read()

    def offered(placement: Any, doc: dict[str, Any] | None = None) -> list[tuple[str, dict[str, Any]]]:
        (v,) = run(board, placement, doc)[0]
        return [(a.tool, dict(a.args)) for a in RULE.fix_actions(v)]

    ref = board.static.footprints[row(board, "CH3/C1")].ref
    apply = [("apply_pattern", {"entry": "adc", "channels": ["CH3"]})]
    assert offered(moved(board, "CH3/C1", dx=500_000)) == apply
    assert offered(moved(board, "CH3/R", rot=90_000)) == apply
    # the generator does not flip a part, and cannot run on an array without a lattice
    assert offered(moved(board, "CH3/C1", side=Side.BOTTOM)) == [("flip", {"ref": ref})]
    doc = intent(approved=True)
    del doc["layout_patterns"][0]["lattice"]
    assert offered(moved(board, "CH3/C1", dx=500_000), doc) == [("nudge", {"ref": ref})]
