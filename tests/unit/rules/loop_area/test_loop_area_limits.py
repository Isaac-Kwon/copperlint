"""LOOP-AREA reads its limit and mode through the limit API, per hot loop."""

from __future__ import annotations

from typing import Any

from m2_support import MM, approved_loop, run
from test_loop_area import INTENT, PINS, rect_spec

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.loop_area import LoopArea

RULE = LoopArea()
MM2 = MM * MM


def with_limit(
    param: str, value: Any, base: dict[str, Any] = INTENT, group: str = "hot_loops/HL"
) -> dict[str, Any]:
    entry = {
        "id": f"L_{param}", "rule": "LOOP-AREA", "param": param, "value": value, "on": {"group": group},
        "provenance": {"by": "human"}, "status": "approved",
    }  # fmt: skip
    return {**base, "limits": [entry]}


def test_a_limits_entry_sets_the_area_limit_of_one_loop() -> None:
    (v,), _ = run(RULE, rect_spec().build(), {}, with_limit("max_area_mm2", 25.0))
    assert v.limit == 25 * MM2
    ref = v.limit_ref
    assert ref is not None and (ref.layer, ref.entry) == ("instance", "limits/L_max_area_mm2")
    assert ref.key is not None and ref.key.text() == "group:hot_loops/HL"
    assert ref.cited is False


def test_a_limits_entry_selects_the_mode() -> None:
    board = rect_spec(tracks=True).build()
    (auto,), _ = run(RULE, board, {}, INTENT)
    (placement,), _ = run(RULE, board, {}, with_limit("mode", "placement"))
    assert auto.discriminator == "HL|routed" and placement.discriminator == "HL|placement"


def test_the_hot_loop_params_are_reported_as_instance_values() -> None:
    (v,), _ = run(RULE, rect_spec().build(), {}, approved_loop("HL", PINS, max_area_mm2=30.0))
    ref = v.limit_ref
    assert v.limit == 30 * MM2
    assert ref is not None and (ref.layer, ref.entry) == ("instance", "hot_loops/HL")


def test_a_loop_without_a_limit_has_no_limit_source() -> None:
    (v,), _ = run(RULE, rect_spec().build(), {}, INTENT)
    assert v.limit is None and v.limit_ref is None


def test_a_value_for_another_loop_changes_nothing() -> None:
    intent = with_limit("max_area_mm2", 25.0, group="hot_loops/OTHER")
    (v,), ctx = run(RULE, rect_spec().build(), {}, intent)
    assert v.limit is None
