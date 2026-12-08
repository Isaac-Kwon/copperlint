"""STUB reads its branch limit per net and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_path_support import run
from test_stub import RULE, clk

PROV = {"by": "human"}


def limit(value: float, net: str = "CLK", id_: str = "L1", param: str = "max_branch_mm") -> dict[str, Any]:
    return {
        "id": id_, "rule": "STUB", "param": param, "value": value,
        "on": {"net": net}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def test_a_net_limit_changes_the_verdict_and_is_reported() -> None:
    b = clk([(10, 0, 10, 1.5)]).build()
    assert run(RULE, b)[0] == []
    (v,), _ = run(RULE, b, intent={"limits": [limit(1.0)]})
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_branch_mm")


def test_a_limit_on_another_net_changes_nothing() -> None:
    b = clk([(10, 0, 10, 1.5)]).build()
    assert run(RULE, b, intent={"limits": [limit(1.0, net="OTHER")]})[0] == []


def test_the_strictest_net_limit_wins() -> None:
    b = clk([(10, 0, 10, 1.5)]).build()
    (v,), _ = run(RULE, b, intent={"limits": [limit(1.2, id_="L1"), limit(1.0, id_="L2")]})
    assert v.limit == 1_000_000 and source(v)["entry"] == "limits/L2"
    (v,), _ = run(RULE, b, intent={"limits": [limit(1.2, id_="L1"), limit(4.0, id_="L2")]})
    assert v.limit == 1_200_000 and source(v)["entry"] == "limits/L1"
