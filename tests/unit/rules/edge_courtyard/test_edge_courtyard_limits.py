"""EDGE-COURTYARD reads its minimum overhang per part and honours a per-part exemption."""

from __future__ import annotations

from typing import Any

from hard_boards import build
from limits_support import source
from test_edge_courtyard import BOARD, MIN, hang

from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.edge_courtyard import EdgeCourtyard

RULE = EdgeCourtyard()
PROV = {"by": "human"}


def entry(param: str, value: object, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "EDGE-COURTYARD", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def check(over: int, *limits: dict[str, Any]) -> list[Any]:
    static, placement, routing = build([hang(over)], BOARD)
    ctx = RuleContext(RULE.id, 3.0, {}, facts={})
    return RULE.violations(static, placement, routing, {"limits": list(limits)}, ctx)


def test_a_looser_minimum_for_one_part_removes_the_finding() -> None:
    assert len(check(MIN + 50_000)) == 1
    assert check(MIN + 50_000, entry("min_overhang_mm", 0.5, {"part": "A"})) == []


def test_a_tighter_minimum_adds_a_finding_and_names_its_entry() -> None:
    assert check(MIN - 50_000) == []
    (v,) = check(MIN - 50_000, entry("min_overhang_mm", 0.05, {"part": "A"}))
    assert v.limit == 50_000
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "min_overhang_mm")


def test_the_strictest_minimum_wins() -> None:
    both = [entry("min_overhang_mm", 0.5, {"part": "A"}), entry("min_overhang_mm", 0.05, {"part": "A"}, "L2")]
    (v,) = check(MIN - 50_000, *both)
    assert v.limit == 50_000 and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"


def test_a_part_can_be_exempt() -> None:
    assert len(check(MIN + 50_000)) == 1
    assert check(MIN + 50_000, entry("exempt", True, {"part": "A"})) == []
