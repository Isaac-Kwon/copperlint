"""BANK-CROSS on the multi-channel test board: order and crossings, incremental cost and invariants."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from pattern_board_builder import board_text, intent, tokens
from perturb import Model, check_invariants
from soft_board_builder import check_deltas, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.rules.base import Move
from copperlint.rules.registry import REGISTRY

_read = parse_board(board_text())
STATIC, PLACEMENT, ROUTING = _read.static, _read.placement, _read.routing
RULE = REGISTRY.get("BANK-CROSS")
TOKENS = tokens()
INTENT = intent(approved=True)


def _row(name: str) -> int:
    return STATIC.index[TOKENS[name]]


def _swap(a: str, b: str) -> Move:
    ra, rb = _row(a), _row(b)
    p = PLACEMENT
    return Move(
        (ra, rb),
        (int(p.x[rb]), int(p.x[ra])),
        (int(p.y[rb]), int(p.y[ra])),
        (int(p.rot[rb]), int(p.rot[ra])),
        (int(p.side[rb]), int(p.side[ra])),
    )


def _moved(move: Move) -> Placement:
    out = PLACEMENT
    for k, r in enumerate(move.rows):
        out = out.with_pose(r, x=move.x[k], y=move.y[k], rot=move.rot[k])
    return out


def _bank(**fields: Any) -> dict[str, Any]:
    entry = next(e for e in INTENT["layout_patterns"] if e["id"] == "ctl_bank")
    return {"layout_patterns": [{**entry, **fields}]}


def test_ideal_placement_has_no_finding() -> None:
    found, ctx = run(RULE, STATIC, PLACEMENT, intent=INTENT)
    assert found == []
    assert ctx.not_applicable_reason is None and ctx.unknowns == []


def test_a_swap_crosses_and_inverts() -> None:
    found, _ = run(RULE, STATIC, _moved(_swap("RB2", "RB5")), intent=INTENT)
    checks = [v.extra["check"] for v in found]
    assert "cross" in checks and "order" in checks
    keys = [v.discriminator for v in found]
    assert len(set(keys)) == len(keys)
    again, _ = run(RULE, STATIC, _moved(_swap("RB2", "RB5")), intent=INTENT)
    assert [v.discriminator for v in again] == keys
    assert [a.tool for a in RULE.fix_actions(found[0])] == ["apply_pattern"]


def test_allowed_crossings_are_not_reported() -> None:
    moved = _moved(_swap("RB2", "RB5"))
    default, _ = run(RULE, STATIC, moved, intent=_bank())
    allowed, _ = run(RULE, STATIC, moved, intent=_bank(), params={"max_crossings": 100})
    assert any(v.extra["check"] == "cross" for v in default)
    assert [v.extra["check"] for v in allowed] == [
        v.extra["check"] for v in default if v.extra["check"] == "order"
    ]


def test_delta_equals_full_evaluation() -> None:
    p = PLACEMENT
    u0 = _row("U0")
    moves = [
        _swap("RB2", "RB5"),
        Move((_row("J9"),), (int(p.x[_row("J9")]),), (int(p.y[_row("J9")]) + 6_000_000,), (180_000,), (0,)),
        Move((u0,), (int(p.x[u0]),), (int(p.y[u0]),), (180_000,), (0,)),
        Move((_row("CH1/C1"),), (0,), (0,), (0,), (0,)),
    ]
    check_deltas(RULE, STATIC, PLACEMENT, moves, intent=INTENT)


def test_without_an_approved_entry_or_a_part() -> None:
    found, ctx = run(RULE, STATIC, PLACEMENT, intent=intent(approved=False))
    assert found == [] and ctx.not_applicable_reason
    parts = list(_bank()["layout_patterns"][0]["parts"])
    parts[3] = "NOPE1"
    _, ctx = run(RULE, STATIC, PLACEMENT, intent=_bank(parts=parts))
    assert ctx.not_applicable_reason is None and ctx.unknowns


def test_declared_invariants() -> None:
    # the harness compares positions about a zero origin
    model: Model = (replace(STATIC, origin=(0, 0)), _moved(_swap("RB2", "RB5")), ROUTING)
    assert check_invariants(model, default_ruleset(), RULE, intent_doc=INTENT) == []
