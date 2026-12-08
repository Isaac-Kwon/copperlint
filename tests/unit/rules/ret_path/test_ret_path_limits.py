"""RET-PATH reads its reference coverage per net and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_board_builder import rect, zone
from test_ret_path import CLOCK, board, lint

PROV = {"by": "human"}


def limit(value: float, net: str = "CLK", id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "RET-PATH", "param": "min_ref_coverage", "value": value,
        "on": {"net": net}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def slot_board() -> Any:
    # two islands of GND with a 0.2 mm slot across the track: about 99 % of the outline is covered
    return board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])


def go(*limits: dict[str, Any], params: dict[str, Any] | None = None) -> Any:
    return lint(slot_board(), {**CLOCK, "limits": list(limits)}, params)[0]


def test_an_instance_coverage_changes_the_verdict_and_is_reported() -> None:
    (v,) = go()
    assert v.extra["kind"] == "slot"
    assert go(limit(0.999)) == []  # the plane is no longer a reference for this net
    assert go(limit(0.999, net="OTHER"))  # another net's limit changes nothing
    (v,) = go(limit(0.9))
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "min_ref_coverage")


def test_the_strictest_coverage_wins() -> None:
    (v,) = go(limit(0.7, id_="L1"), limit(0.9, id_="L2"))
    assert source(v)["entry"] == "limits/L2"
    (v,) = go(limit(0.9, id_="L1"), limit(0.7, id_="L2"))
    assert source(v)["entry"] == "limits/L1"


def test_a_board_wide_value_is_reported_with_its_layer() -> None:
    (v,) = go(params={"min_ref_coverage": 0.6})
    assert source(v)["layer"] in {"board", "ruleset"}
