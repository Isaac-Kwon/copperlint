"""TESTPOINT: side and spacing of the test points of a ``testpoints`` entry."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from perturb import Model, check_invariants
from soft_board_builder import MM, Part, build, check_deltas, move_of, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.pipeline import default_ruleset
from copperlint.rules.registry import REGISTRY

RULE = REGISTRY.get("TESTPOINT")
PITCH = 2_540_000


def _board(*at: tuple[int, int], sides: tuple[int, ...] = ()) -> Any:
    return build(
        [
            Part(f"TP{i + 1}", [("1", 0, 0, f"N{i}")], at=p, side=sides[i] if sides else 0)
            for i, p in enumerate(at)
        ]
    )


def _intent(n: int, status: str = "approved", **fields: Any) -> dict[str, Any]:
    entry = {"id": "tps", "kind": "testpoints", "status": status, "parts": [f"TP{i + 1}" for i in range(n)]}
    return {"layout_patterns": [{**entry, **fields}]}


ROW = ((0, 0), (PITCH, 0), (2 * PITCH, 0))


def test_a_row_at_the_pitch_has_no_finding() -> None:
    static, placement, _ = _board(*ROW)
    found, ctx = run(RULE, static, placement, intent=_intent(3))
    assert found == [] and ctx.not_applicable_reason is None and ctx.unknowns == []


def test_spacing_and_side() -> None:
    static, placement, _ = _board((0, 0), (MM, 0), (2 * PITCH, 0), sides=(0, 0, 1))
    found, _ = run(RULE, static, placement, intent=_intent(3))
    assert [(v.extra["check"], v.refs, v.measured) for v in found] == [
        ("side", ("TP1", "TP3"), 1),
        ("spacing", ("TP1", "TP2"), MM),
    ]
    assert RULE.fix_actions(found[0]) == []
    assert [a.tool for a in RULE.fix_actions(found[1])] == ["apply_pattern"]
    # against the entry's own side a finding names one part
    found, _ = run(RULE, static, placement, intent=_intent(3, side="top"))
    assert [v.refs for v in found if v.extra["check"] == "side"] == [("TP3",)]


def test_entry_pitch_and_per_entry_state() -> None:
    static, placement, _ = _board(*ROW)
    found, _ = run(RULE, static, placement, intent=_intent(3, pitch_mm=3.0))
    assert [v.refs for v in found] == [("TP1", "TP2"), ("TP2", "TP3")]
    found, ctx = run(RULE, static, placement, intent=_intent(3, status="proposed"))
    assert found == [] and ctx.not_applicable_reason
    found, ctx = run(RULE, static, placement, intent=_intent(4))
    assert found == [] and ctx.unknowns


def test_delta_equals_full_evaluation() -> None:
    static, placement, _ = _board((0, 0), (MM, 0), (2 * PITCH, 0))
    moves = [move_of(placement, 1, x=PITCH), move_of(placement, 2, x=MM // 2), move_of(placement, 0, side=1)]
    check_deltas(RULE, static, placement, moves, intent=_intent(3))


def test_declared_invariants() -> None:
    static, placement, routing = _board((0, 0), (MM, MM), (4 * MM, 0), sides=(0, 0, 1))
    model: Model = (replace(static, origin=(0, 0)), placement, routing)
    # symbol paths, which a reference rename does not change
    doc = _intent(3, parts=[fp.symbol_path for fp in static.footprints])
    assert check_invariants(model, default_ruleset(), RULE, intent_doc=doc) == []
