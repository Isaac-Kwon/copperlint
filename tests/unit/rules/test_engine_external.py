"""External (imported) violations: sorted, counted in by_rule and scored like native ones."""

from __future__ import annotations

from typing import Any

import pytest
from sample_rules import make_board
from test_engine import FAB, INTENT, ruleset

from copperlint.rules.engine import lint_body
from copperlint.rules.report import DuplicateViolationId


def _row(rule: str, tier: str, suffix: str, mag: float = 0.0, **kw: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": f"{rule}:{suffix * 12}",
        "rule": rule,
        "tier": tier,
        "refs": [],
        "ids": [],
        "measured": 0.0,
        "limit": None,
        "unit": "none",
        "hint": "imported",
        "fix": [],
    }
    if tier == "HARD":
        row["magnitude_mm"] = mag
    else:
        row["priority"] = "P2"
        row["cost"] = kw.get("cost", 0.0)
    return row


def _body(external: list[dict[str, Any]]) -> dict[str, Any]:
    static, placement, routing = make_board(8)
    return lint_body(static, placement, routing, INTENT, FAB, ruleset(), external=external)


def test_external_counts_in_summary_and_by_rule() -> None:
    plain = _body([])
    body = _body([_row("DRC-clearance", "HARD", "a", 0.25), _row("DRC-clearance", "HARD", "b", 0.5)])
    s = body["summary"]
    assert s["hard"] == plain["summary"]["hard"] + 2
    assert s["hard_magnitude"] == round(plain["summary"]["hard_magnitude"] + 0.75, 6)
    assert s["by_rule"]["DRC-clearance"] == {"count": 2, "magnitude": 0.75}
    assert body["page"]["total"] == len(plain["violations"]) + 2


def test_external_soft_cost_and_order() -> None:
    body = _body([_row("DRC-silk_overlap", "SOFT", "c", cost=0.5), _row("DRC-clearance", "HARD", "a", 0.1)])
    assert body["summary"]["by_rule"]["DRC-silk_overlap"] == {"count": 1, "cost": 0.5}
    assert body["summary"]["soft_cost"] >= 0.5
    tiers = [v["tier"] for v in body["violations"]]
    assert tiers == sorted(tiers, key=lambda t: t != "HARD")


def test_external_input_order_does_not_matter() -> None:
    rows = [_row("DRC-clearance", "HARD", c, 0.1 * i) for i, c in enumerate("abc")]
    assert _body(rows) == _body(list(reversed(rows)))


def test_duplicate_external_id_is_rejected() -> None:
    row = _row("DRC-clearance", "HARD", "a", 0.1)
    with pytest.raises(DuplicateViolationId):
        _body([row, dict(row)])


def test_external_may_not_reuse_native_rule_id() -> None:
    with pytest.raises(ValueError):
        _body([_row("TEST-MINDIST", "HARD", "a", 0.1)])


def test_at_mm_is_kicad_frame_for_native_and_imported() -> None:
    """A native violation at board-local (a, b) and a DRC one at the same place share ``at_mm``."""
    import dataclasses

    static, placement, routing = make_board(8)
    origin = (100_000_000, 50_000_000)
    static = dataclasses.replace(static, origin=origin)
    plain = lint_body(static, placement, routing, INTENT, FAB, ruleset())
    native = next(v for v in plain["violations"] if v["rule"] == "TEST-MINDIST")
    ox, oy = origin[0] / 1e6, origin[1] / 1e6
    zero = lint_body(dataclasses.replace(static, origin=(0, 0)), placement, routing, INTENT, FAB, ruleset())
    local = next(v for v in zero["violations"] if v["id"] == native["id"])["at_mm"]
    assert native["at_mm"] == [local[0] + ox, local[1] + oy]
    drc = _row("DRC-clearance", "HARD", "a", 0.1)
    drc["at_mm"] = list(native["at_mm"])
    body = lint_body(static, placement, routing, INTENT, FAB, ruleset(), external=[drc])
    found = {v["id"]: v["at_mm"] for v in body["violations"]}
    assert found[drc["id"]] == found[native["id"]]
