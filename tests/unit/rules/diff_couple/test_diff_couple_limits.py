"""DIFF-COUPLE reads its skew and uncoupled-length limits per pair and names where each came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_path_support import run
from test_diff_couple import QUIET, RULE, board, checks, pair_intent

PROV = {"by": "human"}


def limit(param: str, value: float, on: dict[str, str], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "DIFF-COUPLE", "param": param, "value": value,
        "on": on, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def with_limits(*limits: dict[str, Any], **entry: Any) -> dict[str, Any]:
    return {**pair_intent(**entry), "limits": list(limits)}


def test_an_instance_skew_limit_changes_the_verdict_and_is_reported() -> None:
    b = board(n_end_dx=0.3).build()
    assert "skew" not in checks(run(RULE, b, intent=pair_intent(), params=QUIET)[0])
    intent = with_limits(limit("max_skew_mm", 0.1, {"group": "diff_pairs/D1"}))
    vs, _ = run(RULE, b, intent=intent, params=QUIET)
    v = checks(vs)["skew"]
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_skew_mm")


def test_the_strictest_of_net_and_group_limits_wins() -> None:
    b = board(n_end_dx=0.3).build()
    intent = with_limits(
        limit("max_skew_mm", 0.25, {"net": "USB_N"}, "L1"),
        limit("max_skew_mm", 0.1, {"group": "diff_pairs/D1"}, "L2"),
    )
    vs, _ = run(RULE, b, intent=intent, params=QUIET)
    v = checks(vs)["skew"]
    assert source(v)["entry"] == "limits/L2"
    intent = with_limits(
        limit("max_skew_mm", 0.25, {"net": "USB_N"}, "L1"),
        limit("max_skew_mm", 0.4, {"group": "diff_pairs/D1"}, "L2"),
    )
    v = checks(run(RULE, b, intent=intent, params=QUIET)[0])["skew"]
    assert source(v)["entry"] == "limits/L1"


def test_a_board_wide_value_is_reported_with_its_layer() -> None:
    b = board(n_end_dx=0.3).build()
    vs, _ = run(RULE, b, intent=pair_intent(), params={"max_skew_mm": 0.1, "max_uncoupled_mm": 50.0})
    v = checks(vs)["skew"]
    assert source(v)["layer"] != "instance"
