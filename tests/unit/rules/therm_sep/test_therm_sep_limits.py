"""THERM-SEP reads its minimum distance per pair or part and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from soft_board_builder import MM, run
from test_therm_sep import RULE, board, pair

PROV = {"by": "human"}


def limit(value: float, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "THERM-SEP", "param": "min_distance_mm", "value": value,
        "on": on, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], gap_mm: float = 5.0, own: float | None = 4.0) -> Any:
    static, pl = board(int(2 * MM + gap_mm * MM))
    intent = {**pair(limit=own), "limits": list(limits)}
    return run(RULE, static, pl, intent=intent)[0]


def test_an_instance_limit_changes_the_verdict_and_is_reported() -> None:
    assert go() == []
    (v,) = go(limit(6.0, {"pair": ["U1", "Y1"]}))
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "min_distance_mm")
    assert v.limit == 6 * MM


def test_the_strictest_of_pair_and_part_limits_wins() -> None:
    (v,) = go(limit(6.0, {"pair": ["U1", "Y1"]}, "L1"), limit(8.0, {"part": "Y1"}, "L2"))
    assert v.limit == 8 * MM and source(v)["entry"] == "limits/L2"
    (v,) = go(limit(6.0, {"pair": ["U1", "Y1"]}, "L1"), limit(5.5, {"part": "Y1"}, "L2"))
    assert v.limit == 6 * MM and source(v)["entry"] == "limits/L1"


def test_the_pairs_own_field_competes_with_the_limits_entries() -> None:
    (v,) = go(limit(6.0, {"part": "Y1"}), own=7.0)
    assert v.limit == 7 * MM and source(v)["entry"] == "thermal_pairs/T1"
