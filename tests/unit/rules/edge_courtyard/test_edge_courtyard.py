"""EDGE-COURTYARD: exact limit, exemptions, split from HARD-OUTLINE, properties, delta == full, boards."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path
from typing import Any

import pytest
from hard_boards import MM, build, move_of, pose_after, rect, row, smd_pad
from hard_boards import Part as _Part
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Outline, Routing
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.edge_courtyard import EdgeCourtyard
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = EdgeCourtyard()
ROOT = Path(__file__).resolve().parents[4]
BOARD = Outline(rect(0, 0, 10 * MM, 10 * MM))
MIN = 150_000


def hang(over: int, **kw: Any) -> _Part:
    """A 2 mm courtyard whose right edge is ``over`` nm beyond the board edge, with one small pad inside."""
    return _Part("A", 2 * MM, 2 * MM, 10 * MM + over - MM, 5 * MM, pads=(smd_pad("1", -700_000, 0),), **kw)


def lint(
    parts: list[_Part], facts: Any = None, intent: Any = None, **params: Any
) -> tuple[list[Any], RuleContext]:
    static, placement, routing = build(parts, BOARD)
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts or {}, params=params)
    return RULE.violations(static, placement, routing, intent or {}, ctx), ctx


@pytest.mark.parametrize(("over", "fires"), [(MIN - 1, False), (MIN, True), (MIN + 1, True)])
def test_default_minimum_is_exact(over: int, fires: bool) -> None:
    vs, _ = lint([hang(over)])
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.side) == (over, MIN, "mm", "top")
        assert v.cost == pytest.approx(over / MM)
    assert RULE.params["min_overhang_mm"].default == 0.15
    assert "15 public boards" in RULE.params["min_overhang_mm"].source


def test_copper_outside_is_left_to_the_hard_rule() -> None:
    p = _Part("A", 2 * MM, 2 * MM, 10 * MM, 5 * MM, pads=(smd_pad("1", 500_000, 0, MM, MM),))
    assert lint([p])[0] == []


def test_only_small_discrete_roles_are_checked_and_anchored_parts_are_exempt() -> None:
    p = hang(MM)
    static, _, _ = build([p], BOARD)
    key = static.footprints[0].key
    for role in ("connector", "mechanical", "ic", "other", "unknown"):
        facts = {"components": [{"id": key, "ref": "A", "role": role}]}
        assert lint([p], facts=facts)[0] == [], role
    for role in ("passive", "inductor", "diode", "transistor", "crystal"):
        facts = {"components": [{"id": key, "ref": "A", "role": role}]}
        assert len(lint([p], facts=facts)[0]) == 1, role
    assert len(lint([p])[0]) == 1  # a part the facts do not list is looked at
    facts = {"components": [{"id": key, "ref": "A", "role": "connector"}]}
    assert len(lint([p], facts=facts, check_roles="connector")[0]) == 1
    intent = {
        "anchors": [{"id": "A1", "component": "A", "edge": "E", "overhang_mm": 0, "status": "approved"}]
    }
    assert lint([p], intent=intent)[0] == []


def test_a_courtyard_over_a_cut_out_is_not_an_overhang() -> None:
    hole = rect(4 * MM, 4 * MM, 6 * MM, 6 * MM)
    static, placement, routing = build(
        [_Part("A", 4 * MM, 4 * MM, 5 * MM, 5 * MM, pads=(smd_pad("1", -MM, 0),))],
        Outline(rect(0, 0, 10 * MM, 10 * MM), (hole,)),
    )
    ctx = RuleContext(RULE.id, 3.0, {})
    assert RULE.violations(static, placement, routing, {}, ctx) == []


def test_courtyard_on_the_opposite_side_counts() -> None:
    p = _Part(
        "A",
        MM,
        MM,
        5 * MM,
        5 * MM,
        opposite=(rect(-MM, -MM, 6 * MM, MM),),
        pads=(smd_pad("1", 0, 0),),
    )
    (v,), _ = lint([p])
    assert v.measured == MM and v.side == "both"


def test_translation_and_rename_change_nothing() -> None:
    base = lint([hang(400_000), _Part("B", MM, MM, 5 * MM, 5 * MM, pads=(smd_pad("1", 0, 0),))])[0]
    dx, dy = 1_234_567, -7_654_321
    parts = [
        dataclasses.replace(q, x=q.x + dx, y=q.y + dy)
        for q in (hang(400_000), _Part("B", MM, MM, 5 * MM, 5 * MM, pads=(smd_pad("1", 0, 0),)))
    ]
    static, placement, routing = build(parts, Outline(rect(dx, dy, 10 * MM + dx, 10 * MM + dy)))
    ctx = RuleContext(RULE.id, 3.0, {})
    moved = RULE.violations(static, placement, routing, {}, ctx)
    assert [(v.ids, v.measured, v.cost) for v in moved] == [(v.ids, v.measured, v.cost) for v in base]


def test_an_uninvolved_part_moving_changes_nothing() -> None:
    parts = [hang(400_000), _Part("B", MM, MM, 3 * MM, 5 * MM, pads=(smd_pad("1", 0, 0),))]
    static, placement, routing = build(parts, BOARD)
    ctx = RuleContext(RULE.id, 3.0, {})
    state = RULE.prepare(static, placement, routing, {}, ctx)
    b = row(static, "B")
    assert RULE.delta_cost(state, move_of(placement, b, 4 * MM, 4 * MM)).soft == 0.0


def test_fix_and_hint() -> None:
    (v,), _ = lint([hang(400_000)])
    assert "0.4 mm over the board edge" in RULE.hint(v)
    assert [f.tool for f in RULE.fix_actions(v)] == ["legalise"]
    (v,), _ = lint([hang(400_000, locked=True)])
    assert RULE.fix_actions(v) == [] and "locked" in RULE.hint(v)


def _scene() -> list[_Part]:
    parts = [
        _Part(f"R{k}", 2 * MM, MM, 1_500_000 + (k % 4) * 2_300_000, 1_500_000 + (k // 4) * 2_700_000)
        for k in range(12)
    ]
    parts.append(
        _Part("U1", 3 * MM, 3 * MM, 9 * MM, 5 * MM, opposite=(rect(7 * MM, 3 * MM, 12 * MM, 7 * MM),))
    )
    return [dataclasses.replace(p, pads=(smd_pad("1", 0, 0, 200_000, 200_000),)) for p in parts]


moves_strategy = st.lists(
    st.tuples(
        st.integers(0, 12),
        st.integers(-2 * MM, 13 * MM),
        st.integers(-2 * MM, 12 * MM),
        st.sampled_from([0, 90_000, 45_000, 30_500]),
        st.sampled_from([0, 0, 1]),
    ),
    min_size=1,
    max_size=12,
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(moves_strategy)
def test_full_evaluation_equals_sum_of_deltas(moves: list[tuple[int, int, int, int, int]]) -> None:
    static, placement, routing = build(
        _scene(), Outline(rect(0, 0, 10 * MM, 10 * MM), (rect(4 * MM, 4 * MM, 5 * MM, 5 * MM),))
    )
    ctx = RuleContext(RULE.id, 3.0, {})
    state = RULE.prepare(static, placement, routing, {}, ctx)
    cost = math.fsum(v.cost or 0.0 for v in RULE.violations(static, placement, routing, {}, ctx))
    for a, x, y, rot, side in moves:
        mv = move_of(placement, a, x, y, rot, side)
        d = RULE.delta_cost(state, mv)
        state = RULE.apply(state, mv)
        placement = pose_after(placement, mv)
        new = math.fsum(v.cost or 0.0 for v in RULE.violations(static, placement, routing, {}, ctx))
        assert 3.0 * (new - cost) == pytest.approx(d.soft, abs=1e-9)
        cost = new


BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_smoke_and_determinism(name: str) -> None:
    from copperlint.io.kicad_file.reader import load_board

    res = load_board(ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb")
    ctx = RuleContext(RULE.id, 3.0, {})
    a = RULE.violations(res.static, res.placement, Routing(), {}, ctx)
    b = RULE.violations(res.static, res.placement, Routing(), {}, RuleContext(RULE.id, 3.0, {}))
    assert a == b
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    body = lint_body(res.static, res.placement, res.routing, {}, {}, ruleset)
    assert "EDGE-COURTYARD" in body["summary"]["by_rule"]
