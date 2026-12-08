"""AREA names where its ratio and box limits came from (board-wide only: no instance keys)."""

from __future__ import annotations

from dataclasses import replace

from limits_support import source
from soft_board_builder import MM, run
from test_area import RULE, board, intent, strip


def test_the_ratio_is_reported_with_its_layer() -> None:
    static, pl = board(4 * MM, 4 * MM)
    pl = replace(pl, outline=strip(64 * MM + 1))
    (v,), _ = run(RULE, static, pl, params={"max_area_ratio": 2.0})
    src = source(v)
    assert src["param"] == "max_area_ratio" and src["layer"] in {"board", "ruleset"}
    (v,), _ = run(RULE, static, pl, params={"max_area_ratio": 1.0})
    assert source(v)["param"] == "max_area_ratio" and (v.limit or 0) < 64 * MM * MM


def test_the_default_ratio_is_reported_as_the_default() -> None:
    static, pl = board(10 * MM, 10 * MM)
    (v,), _ = run(RULE, static, pl)
    assert source(v)["layer"] == "default"


def test_an_extent_limit_from_the_intent_box_names_the_board_layer() -> None:
    static, pl = board(10 * MM, 5 * MM)
    vs, _ = run(RULE, static, pl, intent=intent(max_width_mm=10.0, fixed_outline=True))
    assert vs
    assert all(source(v)["layer"] in {"board", "default", "ruleset"} for v in vs)
    assert any(source(v)["param"] == "max_width_mm" and source(v)["layer"] == "board" for v in vs)
