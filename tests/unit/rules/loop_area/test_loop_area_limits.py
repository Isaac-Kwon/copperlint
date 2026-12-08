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


# ---- loop kinds: a gate, bootstrap, snubber, DC-link or clamp loop has a limit of its own


def kinded(kind: str, **params: Any) -> dict[str, Any]:
    base = approved_loop("HL", PINS, **params)
    base["hot_loops"][0]["kind"] = kind
    return base


def test_kind_limit_applies_only_to_loops_of_that_kind() -> None:
    board = rect_spec().build()  # 50 mm2
    (v,), _ = run(RULE, board, {}, kinded("gate"), {"max_area_mm2_gate": 40.0})
    assert v.limit == 40 * MM2 and v.extra["kind"] == "gate"
    assert v.limit_ref is not None and v.limit_ref.param == "max_area_mm2_gate"
    (v,), _ = run(RULE, board, {}, kinded("main"), {"max_area_mm2_gate": 40.0})
    assert v.limit is None and v.extra["kind"] == "main"
    (v,), _ = run(RULE, board, {}, INTENT, {"max_area_mm2_gate": 40.0})
    assert v.limit is None  # a loop without a kind reads as main


def test_kind_limit_defaults_to_no_limit_and_falls_back_to_the_general_one() -> None:
    board = rect_spec().build()
    for kind in ("gate", "bootstrap", "snubber", "dclink", "clamp"):
        (v,), _ = run(RULE, board, {}, kinded(kind), {})
        assert v.limit is None
    (v,), _ = run(RULE, board, {}, kinded("snubber"), {"max_area_mm2": 30.0})
    assert v.limit == 30 * MM2  # no limit of its own: the board-wide one applies


def test_an_entry_limit_beats_the_kind_limit() -> None:
    board = rect_spec().build()
    (v,), _ = run(RULE, board, {}, kinded("gate", max_area_mm2=20.0), {"max_area_mm2_gate": 40.0})
    assert v.limit == 20 * MM2
    ref = v.limit_ref
    assert ref is not None and (ref.layer, ref.entry) == ("instance", "hot_loops/HL")


def test_the_hint_names_a_loop_of_another_kind() -> None:
    (v,), _ = run(RULE, rect_spec().build(), {}, kinded("bootstrap"), {})
    assert RULE.hint(v).startswith("bootstrap loop HL encloses")
    (v,), _ = run(RULE, rect_spec().build(), {}, INTENT, {})
    assert RULE.hint(v).startswith("Hot loop HL encloses")
