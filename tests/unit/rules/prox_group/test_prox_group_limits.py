"""PROX-GROUP reads its spread ratio per group and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from soft_board_builder import MM, run
from test_prox_group import RULE, group, two

PROV = {"by": "human"}


def limit(value: float, on: dict[str, str], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "PROX-GROUP", "param": "max_spread_ratio", "value": value,
        "on": on, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], dx: int = 6 * MM + 1, **entry: Any) -> Any:
    static, pl = two(dx)
    intent = {**group(["U1", "C1"], **entry), "limits": list(limits)}
    return run(RULE, static, pl, intent=intent, params={"max_spread_ratio": 2.0})[0]


def test_an_instance_limit_changes_the_verdict_and_is_reported() -> None:
    assert len(go()) == 1  # just over the board-wide 2.0
    assert go(limit(3.0, {"group": "groups/G1"})) == []
    (v,) = go(limit(1.1, {"group": "groups/G1"}), dx=3 * MM)
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_spread_ratio")


def test_the_strictest_instance_limit_wins() -> None:
    (v,) = go(limit(1.1, {"group": "groups/G1"}, "L1"), limit(1.05, {"group": "groups/G1"}, "L2"), dx=3 * MM)
    assert source(v)["entry"] == "limits/L2"


def test_a_board_wide_value_is_reported_with_its_layer() -> None:
    (v,) = go()
    assert source(v)["layer"] in {"board", "ruleset"}
