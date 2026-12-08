"""Per-instance limits on ESD-FIRST: distance to the protection part and the order tolerance."""

from __future__ import annotations

from typing import Any

import pytest
from limits_support import source
from m2_support import MM, run
from test_esd_first import ANCHOR, RULE, line

PROV = {"by": "human"}


def limit(param: str, value: float, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "ESD-FIRST", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def intent(*limits: dict[str, Any]) -> dict[str, Any]:
    return {**ANCHOR, "limits": list(limits)}


def kind(vs: list[Any], name: str) -> list[Any]:
    return [v for v in vs if v.discriminator.endswith(f"|{name}")]


ON = [{"pin": "J1.1"}, {"part": "J1"}, {"net": "N"}, {"pair": ["J1", "D1"]}]


@pytest.mark.parametrize("on", ON, ids=["pin", "part", "net", "pair"])
def test_a_distance_limit_changes_the_verdict_and_names_its_entry(on: dict[str, Any]) -> None:
    spec, facts = line(2.9, t_at=3.0)
    assert kind(run(RULE, spec.build(), facts, intent())[0], "distance") == []
    (v,) = kind(run(RULE, spec.build(), facts, intent(limit("max_dist_mm", 2.0, on)))[0], "distance")
    assert v.limit == 2 * MM
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_dist_mm")
    loose = intent(limit("max_dist_mm", 20.0, on))
    assert kind(run(RULE, spec.build(), facts, loose, {"max_dist_mm": 2.0})[0], "distance") == []


def test_the_strictest_distance_wins() -> None:
    spec, facts = line(2.9, t_at=3.0)
    two = intent(limit("max_dist_mm", 5.0, {"part": "J1"}), limit("max_dist_mm", 2.0, {"net": "N"}, "L2"))
    (v,) = kind(run(RULE, spec.build(), facts, two)[0], "distance")
    assert v.limit == 2 * MM and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"
    only_loose = intent(limit("max_dist_mm", 5.0, {"part": "J1"}))
    assert kind(run(RULE, spec.build(), facts, only_loose)[0], "distance") == []


def test_the_order_tolerance_is_an_instance_value_too() -> None:
    spec, facts = line(2.9, t_at=3.0)
    assert kind(run(RULE, spec.build(), facts, intent())[0], "order") == []
    (v,) = kind(
        run(RULE, spec.build(), facts, intent(limit("order_tol_mm", 0.05, {"pin": "J1.1"})))[0], "order"
    )
    assert v.limit == 50_000
    assert source(v)["param"] == "order_tol_mm"
    assert v.limit_ref is not None and v.limit_ref.layer == "instance"


def test_a_value_for_another_connector_changes_nothing() -> None:
    spec, facts = line(2.9, t_at=3.0)
    vs, _ = run(RULE, spec.build(), facts, intent(limit("max_dist_mm", 0.1, {"part": "R1"})))
    assert kind(vs, "distance") == []


def test_the_default_layer_is_reported() -> None:
    spec, facts = line(2.9, t_at=3.0)
    (v,) = kind(run(RULE, spec.build(), facts, intent(), {"max_dist_mm": 2.0})[0], "distance")
    assert source(v)["layer"] == "ruleset"
