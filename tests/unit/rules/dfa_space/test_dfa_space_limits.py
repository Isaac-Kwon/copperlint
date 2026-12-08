"""DFA-SPACE reads its base gap per pair and per part, and names where each gap came from."""

from __future__ import annotations

from typing import Any

import pytest
from limits_support import source
from soft_board_builder import MM, Part, build, run

from copperlint.rules.builtin.dfa_space import DfaSpace

RULE = DfaSpace()
HALF = (MM // 2, MM // 2)
PROV = {"by": "human"}


def limit(value: float, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "DFA-SPACE", "param": "gap_mm", "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def scene(gap: int = 300_000) -> tuple[Any, Any]:
    static, pl, _ = build(
        [
            Part("A1", at=(0, 0), half=HALF),
            Part("B1", at=(MM + gap, 0), half=HALF),
            Part("C1", at=(20 * MM, 0), half=HALF),
        ]
    )
    return static, pl


def found(*limits: dict[str, Any], params: dict[str, Any] | None = None) -> list[Any]:
    static, pl = scene()
    return run(RULE, static, pl, intent={"limits": list(limits)}, params=params)[0]


ON = [{"pair": ["A1", "B1"]}, {"part": "A1"}, {"part": "B1"}]


@pytest.mark.parametrize("on", ON, ids=["pair", "part-a", "part-b"])
def test_a_wider_gap_adds_a_finding_and_names_its_entry(on: dict[str, Any]) -> None:
    assert found() == []
    (v,) = found(limit(0.5, on))
    assert v.limit == 500_000 and v.measured == 300_000
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "gap_mm")
    assert src["key"].split(":")[0] in {"pair", "part"}


@pytest.mark.parametrize("on", ON, ids=["pair", "part-a", "part-b"])
def test_a_narrower_gap_for_a_pair_removes_the_finding(on: dict[str, Any]) -> None:
    assert len(found(params={"gap_mm": 0.5})) == 1
    assert found(limit(0.1, on), params={"gap_mm": 0.5}) == []


def test_the_widest_requirement_wins_when_two_apply() -> None:
    two = [limit(0.4, {"part": "A1"}), limit(0.6, {"pair": ["A1", "B1"]}, "L2")]
    (v,) = found(*two)
    assert v.limit == 600_000 and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"
    assert v.limit_ref.key is not None and v.limit_ref.key.kind == "pair"


def test_another_part_changes_nothing_and_the_ruleset_layer_is_reported() -> None:
    assert found(limit(5.0, {"part": "C1"})) == []
    (v,) = found(params={"gap_mm": 0.5})
    assert source(v)["layer"] == "ruleset"
