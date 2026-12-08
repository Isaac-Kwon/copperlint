"""CURRENT-WIDTH reads the temperature rise and the net current per net and names where each came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_support import run
from test_current_width import RULE, coarse, facts_of, rail_board, req

PROV = {"by": "human"}
ROLES = {"J1": "connector", "L1": "inductor", "C1": "passive"}


def limit(param: str, value: float, net: str = "P", id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "CURRENT-WIDTH", "param": param, "value": value,
        "on": {"net": net}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], rail: int, intent: dict[str, Any] | None = None) -> Any:
    static, pl, routing = rail_board(rail, 50_000).build()
    it = {**(intent if intent is not None else coarse()), "limits": list(limits)}
    return run(RULE, (static, pl, routing), intent=it, facts=facts_of(static, ROLES))[0]


def test_an_instance_rise_changes_the_verdict_and_is_reported() -> None:
    rail = req(3.0)
    assert go(rail=rail) == []
    (v,) = go(limit("delta_t_c", 5.0), rail=rail)
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "delta_t_c")
    assert v.limit == req(3.0, dt=5.0)
    assert go(limit("delta_t_c", 5.0, net="OTHER"), rail=rail) == []


def test_the_strictest_rise_wins() -> None:
    rail = req(3.0)
    (v,) = go(limit("delta_t_c", 8.0, id_="L1"), limit("delta_t_c", 5.0, id_="L2"), rail=rail)
    assert source(v)["entry"] == "limits/L2" and v.limit == req(3.0, dt=5.0)


def test_an_instance_current_replaces_the_class_current_and_is_named() -> None:
    rail = req(3.0)
    assert go(rail=rail) == []
    (v,) = go(limit("max_current_a", 4.0), rail=rail)
    src = source(v)
    assert (src["layer"], src["param"]) == ("instance", "max_current_a")
    assert src["entry"] == "limits/L1" and v.limit == req(4.0)


def test_the_higher_current_is_stricter_and_the_class_field_is_an_entry() -> None:
    rail = req(3.0)
    (v,) = go(limit("max_current_a", 5.0, id_="L1"), limit("max_current_a", 4.0, id_="L2"), rail=rail)
    assert source(v)["entry"] == "limits/L1" and v.limit == req(5.0)  # the higher current is the stricter
    # the class's own field competes with the limits entries: 4 A is the higher current and wins over 3 A
    (v,) = go(limit("max_current_a", 2.0), rail=rail, intent=coarse(4.0))
    assert v.limit == req(4.0) and source(v)["entry"] == "net_classes/nc"
