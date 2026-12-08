"""NOISE-IR reads its drop budget per net and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from test_noise_ir import klass, lint, one_track

PROV = {"by": "human"}


def limit(value: float, net: str = "VOUT", id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "NOISE-IR", "param": "max_ir_drop_mv", "value": value,
        "on": {"net": net}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], budget: float | None = 60.0) -> Any:
    # 1 A over 100 mm x 1 mm x 35 um drops 49.26 mV
    entry = klass(max_current_a=1) if budget is None else klass(max_ir_drop_mv=budget, max_current_a=1)
    return lint(one_track(), {**entry, "limits": list(limits)})[0]


def test_an_instance_budget_changes_the_verdict_and_is_reported() -> None:
    assert go() == []
    (v,) = go(limit(40.0))
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_ir_drop_mv")
    assert go(limit(40.0, net="OTHER")) == []


def test_an_instance_budget_alone_makes_the_rule_applicable() -> None:
    (v,) = go(limit(40.0), budget=None)
    assert source(v)["entry"] == "limits/L1"


def test_the_strictest_budget_wins_and_the_class_field_is_an_entry() -> None:
    (v,) = go(limit(45.0, id_="L1"), limit(40.0, id_="L2"))
    assert source(v)["entry"] == "limits/L2"
    (v,) = go(limit(55.0), budget=40.0)
    assert source(v)["entry"] == "net_classes/ir1"
