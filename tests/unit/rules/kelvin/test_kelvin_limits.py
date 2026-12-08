"""KELVIN reads its shared-length limit per shunt, net or group and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_path_support import facts_of, nm, run
from test_kelvin import PINS, ROLES, RULE, finish, shunt_spec

PROV = {"by": "human"}


def limit(value: float, on: dict[str, str], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "KELVIN", "param": "max_shared_mm", "value": value,
        "on": on, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], tee: float = 0.3, params: dict[str, Any] | None = None) -> Any:
    b = finish(shunt_spec(tee), pintypes=PINS)
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent={"limits": list(limits)}, params=params)[0]


def test_an_instance_limit_changes_the_verdict_and_is_reported() -> None:
    assert go(tee=0.3) != []  # 0.3 mm shared is over the 0.2 mm default
    assert go(limit(0.5, {"net": "VIN"})) == []  # an instance value replaces the default
    assert go(tee=0.15) == []
    (v,) = go(limit(0.1, {"net": "VIN"}), tee=0.15)
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_shared_mm")
    assert v.limit == nm(0.1)


def test_a_limit_on_another_net_changes_nothing() -> None:
    assert go(limit(0.1, {"net": "VOUT"}), tee=0.15) == []


def test_the_strictest_of_net_and_part_limits_wins() -> None:
    (v,) = go(limit(0.12, {"net": "VIN"}, "L1"), limit(0.1, {"part": "R1"}, "L2"), tee=0.15)
    assert v.limit == nm(0.1) and source(v)["entry"] == "limits/L2"
    (v,) = go(limit(0.12, {"net": "VIN"}, "L1"), limit(0.14, {"part": "R1"}, "L2"), tee=0.15)
    assert v.limit == nm(0.12) and source(v)["entry"] == "limits/L1"
