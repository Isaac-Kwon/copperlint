"""PAT-GRID, PAT-BLOCK and PAT-ORDER on the synthetic multi-channel board, with the recall matrix of the
array rules."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from pattern_board_builder import CHANNEL_ROLES, PITCH_MM, board_text, intent, tokens
from perturb import check_invariants
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

MM = 1_000_000
IDS = ("SYM-CHANNEL", "PAT-GRID", "PAT-BLOCK", "PAT-ORDER")
BOARD = parse_board(board_text())
TOKENS = tokens()
ROWS = {
    name: next(i for i, fp in enumerate(BOARD.static.footprints) if fp.symbol_path == path)
    for name, path in TOKENS.items()
}


def shift(p: Placement, names: list[str], dx: int = 0, dy: int = 0) -> Placement:
    for name in names:
        r = ROWS[name]
        p = p.with_pose(r, x=int(p.x[r]) + dx, y=int(p.y[r]) + dy)
    return p


def channel(k: int) -> list[str]:
    return [f"CH{k}/{role}" for role in CHANNEL_ROLES]


def run(rule_id: str, p: Placement, doc: dict[str, Any] | None = None) -> list[Violation]:
    ctx = RuleContext(rule_id, 1.0, {})
    return REGISTRY.get(rule_id).violations(
        BOARD.static, p, BOARD.routing, doc if doc is not None else intent(approved=True), ctx
    )


def fired(p: Placement) -> set[str]:
    return {rule_id for rule_id in IDS if run(rule_id, p)}


def swapped() -> Placement:
    step = int(3 * PITCH_MM * MM)
    return shift(shift(BOARD.placement, channel(3), dy=step), channel(6), dy=-step)


def test_the_ideal_board_is_clean() -> None:
    assert fired(BOARD.placement) == set()


@pytest.mark.parametrize(
    ("placement", "must", "must_not"),
    [
        (shift(BOARD.placement, ["CH3/C1"], dx=MM // 2), {"SYM-CHANNEL"}, {"PAT-GRID", "PAT-ORDER"}),
        (shift(BOARD.placement, channel(3), dx=300_000), {"PAT-GRID"}, {"SYM-CHANNEL", "PAT-BLOCK"}),
        (swapped(), {"PAT-ORDER"}, {"SYM-CHANNEL", "PAT-GRID", "PAT-BLOCK"}),
        (
            shift(BOARD.placement, ["CH3/C1"], dy=int(PITCH_MM * MM)),
            {"PAT-BLOCK", "SYM-CHANNEL"},
            {"PAT-GRID", "PAT-ORDER"},
        ),
        (shift(BOARD.placement, ["B/U", "B/RIN", "B/RFB", "B/CFB"], dy=300_000), {"PAT-GRID"}, {"PAT-ORDER"}),
    ],
)
def test_recall(placement: Placement, must: set[str], must_not: set[str]) -> None:
    got = fired(placement)
    assert must <= got and not must_not & got


def test_measures() -> None:
    [site] = run("PAT-GRID", shift(BOARD.placement, channel(3), dx=300_000))
    assert (site.measured, site.limit, site.unit, site.extra["channel"]) == (300_000, 50_000, "mm", "CH3")
    order = run("PAT-ORDER", swapped())
    assert [(v.extra["channel"], v.measured, v.unit) for v in order] == [
        ("CH3", 3, "count"),
        ("CH6", 3, "count"),
    ]
    blocks = run("PAT-BLOCK", shift(BOARD.placement, ["CH3/C1"], dy=int(PITCH_MM * MM)))
    assert any(v.discriminator.endswith("|overlap:CH4") and v.measured > 0 for v in blocks)
    assert len({v.discriminator for v in blocks}) == len(blocks)


def test_order_without_a_lattice_follows_the_rail() -> None:
    doc = intent(approved=True)
    adc = doc["layout_patterns"][0]
    del adc["lattice"]
    adc["order_from"] = {"rail": "jacks"}
    assert run("PAT-ORDER", BOARD.placement, doc) == []
    assert run("PAT-GRID", BOARD.placement, {"layout_patterns": [adc]}) == []
    found = run("PAT-ORDER", swapped(), doc)
    assert [v.extra["channel"] for v in found] == ["CH4", "CH6"]
    assert all(v.unit == "mm" and v.measured > 0 for v in found)


@pytest.mark.parametrize("rule_id", IDS[1:])
def test_proposed_entries_are_not_judged(rule_id: str) -> None:
    ctx = RuleContext(rule_id, 1.0, {})
    doc = intent(approved=False)
    assert REGISTRY.get(rule_id).violations(BOARD.static, BOARD.placement, BOARD.routing, doc, ctx) == []
    assert ctx.not_applicable_reason


@pytest.mark.parametrize("rule_id", IDS[1:])
def test_deltas_match_the_full_evaluation(rule_id: str) -> None:
    p = BOARD.placement
    a, b, c = ROWS["CH3/U"], ROWS["CH3/C1"], ROWS["B/U"]
    moves = [
        move_of(p, a, y=int(p.y[a]) + int(3 * PITCH_MM * MM)),
        move_of(p, b, y=int(p.y[b]) + int(PITCH_MM * MM)),
        move_of(p, c, x=int(p.x[c]) + MM, rot=0),
        move_of(p, ROWS["CH1/U"], x=int(p.x[ROWS["CH1/U"]]) + MM),
    ]
    check_deltas(REGISTRY.get(rule_id), BOARD.static, p, moves, intent=intent(approved=True), facts={})


@pytest.mark.parametrize("rule_id", IDS[1:])
def test_declared_invariants(rule_id: str) -> None:
    p = shift(swapped(), ["CH4/C1"], dy=int(PITCH_MM * MM))
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    model = (replace(BOARD.static, origin=(0, 0)), p, BOARD.routing)
    rule = REGISTRY.get(rule_id)
    doc = intent(approved=True)
    if "rotation90" in rule.invariants:  # type: ignore[attr-defined]
        # the mirror entry names a board axis, which a quarter turn of the board does not preserve
        doc["layout_patterns"] = [e for e in doc["layout_patterns"] if e["kind"] != "mirror"]
    else:
        # the mirror axis is a KiCad coordinate, which the reset origin shifts
        del doc["layout_patterns"][-1]["axis_mm"]
    assert check_invariants(model, ruleset, rule, intent_doc=doc) == []
