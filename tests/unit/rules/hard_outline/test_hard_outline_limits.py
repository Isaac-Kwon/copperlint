"""HARD-OUTLINE reads its edge inset per part and names where it came from."""

from __future__ import annotations

from typing import Any

import pytest
from hard_boards import MM, build, run
from limits_support import source
from test_hard_outline import BOARD, Part, one

from copperlint.rules.builtin.hard_outline import HardOutline

RULE = HardOutline()
PROV = {"by": "human"}


def limit(value: float, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "HARD-OUTLINE", "param": "edge_inset_mm", "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def test_an_inset_for_one_part_adds_a_violation_and_names_its_entry() -> None:
    static, placement, _ = build([one(10 * MM - 100_000)], BOARD)
    assert run(RULE, static, placement)[0] == []
    (v,), _ = run(RULE, static, placement, {"limits": [limit(0.5, {"part": "A"})]})
    assert v.limit == 500_000 and v.measured == 100_000
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "edge_inset_mm")
    assert src["key"].startswith("part:")


def test_an_instance_value_can_loosen_the_board_wide_inset() -> None:
    static, placement, _ = build([one(10 * MM - 100_000), Part("B", MM, MM, 2 * MM, 2 * MM)], BOARD)
    vs, _ = run(RULE, static, placement, params={"edge_inset_mm": 0.5})
    assert len(vs) == 1 and source(vs[0])["layer"] == "ruleset"
    loose = {"limits": [limit(0.0, {"part": "A"})]}
    assert run(RULE, static, placement, loose, params={"edge_inset_mm": 0.5})[0] == []


def test_the_strictest_of_two_statements_on_a_part_wins() -> None:
    static, placement, _ = build([one(10 * MM - 100_000)], BOARD)
    two = {"limits": [limit(0.05, {"part": "A"}), limit(0.5, {"part": "A"}, "L2")]}
    (v,), _ = run(RULE, static, placement, two)
    assert v.limit == 500_000 and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"


@pytest.mark.parametrize("on", [{"part": "B"}, {"net": "N"}])
def test_values_for_other_parts_change_nothing(on: dict[str, Any]) -> None:
    static, placement, _ = build([one(10 * MM - 100_000), Part("B", MM, MM, 2 * MM, 2 * MM)], BOARD)
    assert run(RULE, static, placement, {"limits": [limit(0.5, on)]})[0] == []
