"""TIMING-LEN reads its length and skew limits per matched group and names where each came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_path_support import run
from test_timing_len import RULE, board, group

PROV = {"by": "human"}


def limit(param: str, value: float, id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "TIMING-LEN", "param": param, "value": value,
        "on": {"group": "matched_groups/G1"}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def with_limits(*limits: dict[str, Any], **entry: Any) -> dict[str, Any]:
    return {**group(["A", "B"], **entry), "limits": list(limits)}


def test_a_tighter_length_adds_a_finding_and_a_looser_one_cannot_remove_the_groups_own() -> None:
    b = board(extra_b=1.0).build()  # B is 21 mm
    assert run(RULE, b, intent=with_limits(max_length_mm=22.0))[0] == []
    (v,), _ = run(RULE, b, intent=with_limits(limit("max_length_mm", 20.5), max_length_mm=22.0))
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_length_mm")
    # both are instance values on the group: the strictest of them applies
    (v,), _ = run(RULE, b, intent=with_limits(limit("max_length_mm", 25.0), max_length_mm=20.0))
    assert v.limit == 20_000_000 and source(v)["entry"] == "matched_groups/G1"


def test_the_strictest_length_wins_and_the_groups_own_field_is_named() -> None:
    b = board(extra_b=1.0).build()
    (v,), _ = run(RULE, b, intent=with_limits(limit("max_length_mm", 20.5), max_length_mm=20.2))
    assert source(v)["entry"] == "matched_groups/G1"
    (v,), _ = run(RULE, b, intent=with_limits(limit("max_length_mm", 20.1), max_length_mm=20.2))
    assert source(v)["entry"] == "limits/L1"


def test_a_group_without_a_limit_of_its_own_takes_one_from_a_limits_entry() -> None:
    b = board(extra_b=1.0).build()
    assert run(RULE, b, intent=with_limits())[1].not_applicable_reason is not None
    (v,), _ = run(RULE, b, intent=with_limits(limit("max_skew_mm", 0.5)))
    assert v.discriminator == "group:G1|skew" and source(v)["param"] == "max_skew_mm"
    assert run(RULE, b, intent=with_limits(limit("max_skew_mm", 2.0)))[0] == []
