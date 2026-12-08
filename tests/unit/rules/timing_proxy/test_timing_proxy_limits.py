"""TIMING-PROXY and TIMING-PROXY-MAX read their limits per matched group and name where each came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from prox_support import MM, run
from test_timing_proxy import HARD, SOFT, group, two_nets

PROV = {"by": "human"}


def limit(rule: str, param: str, value: float, id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": rule, "param": param, "value": value, "on": {"group": "matched_groups/G1"},
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def intent(*limits: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {**group(["N1", "N2"], **extra), "limits": list(limits)}


def test_a_looser_skew_removes_the_finding() -> None:
    b = two_nets(10 * MM, 12 * MM)
    assert len(run(SOFT, b, intent=intent())) == 1  # 2 mm over the 5 % of the median
    assert run(SOFT, b, intent=intent(limit("TIMING-PROXY", "max_skew_mm", 3.0))) == []


def test_a_tighter_skew_adds_one_and_names_its_entry() -> None:
    b = two_nets(10 * MM, 12 * MM)
    assert run(SOFT, b, intent=intent(max_skew_mm=2.5)) == []
    (v,) = run(SOFT, b, intent=intent(limit("TIMING-PROXY", "max_skew_mm", 1.0), max_skew_mm=2.5))
    assert v.limit == MM
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_skew_mm")
    assert src["key"] == "group:matched_groups/G1"


def test_the_groups_own_field_is_an_instance_value_and_the_strictest_wins() -> None:
    b = two_nets(10 * MM, 12 * MM)
    (v,) = run(SOFT, b, intent=intent(max_skew_mm=1.5))
    assert v.limit == 1_500_000 and source(v)["entry"] == "matched_groups/G1"
    two = intent(limit("TIMING-PROXY", "max_skew_mm", 1.8), max_skew_mm=1.5)
    (v,) = run(SOFT, b, intent=two)
    assert v.limit == 1_500_000 and source(v)["entry"] == "matched_groups/G1"
    (v,) = run(SOFT, b, intent=intent(limit("TIMING-PROXY", "max_skew_mm", 1.2), max_skew_mm=1.5))
    assert v.limit == 1_200_000 and source(v)["entry"] == "limits/L1"


def test_the_median_share_is_reported_when_the_group_states_no_limit() -> None:
    (v,) = run(SOFT, two_nets(10 * MM, 12 * MM), intent=intent())
    assert source(v)["param"] == "skew_fraction"


def test_the_maximum_length_is_per_group_for_the_hard_rule() -> None:
    b = two_nets(10 * MM, 12 * MM)
    assert run(HARD, b, intent=intent()) == []
    (v,) = run(HARD, b, intent=intent(limit("TIMING-PROXY-MAX", "max_length_mm", 11.0)))
    assert v.limit == 11 * MM and v.nets == ("N2",)
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_length_mm")
    (v,) = run(HARD, b, intent=intent(max_length_mm=11.5))
    assert source(v)["entry"] == "matched_groups/G1"
    both = intent(limit("TIMING-PROXY-MAX", "max_length_mm", 13.0), max_length_mm=11.5)
    (v,) = run(HARD, b, intent=both)
    assert v.limit == int(11.5 * MM)  # the strictest of the two
