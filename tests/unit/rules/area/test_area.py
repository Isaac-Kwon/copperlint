from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from perturb import translate
from soft_board_builder import MM, Part, build, check_deltas, move_of, rect, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Outline, Placement, Polygon, Routing
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.builtin.area import Area
from copperlint.rules.registry import REGISTRY

RULE = Area()
ROOT = Path(__file__).resolve().parents[4]
PARTS_MM2 = 2 * 4 * 4  # two 4 x 4 mm courtyards


def board(half_x: int, half_y: int, holes: tuple[Polygon, ...] = ()) -> tuple[Any, Placement]:
    static, pl, _ = build(
        [Part("R1", at=(0, 0), half=(2 * MM, 2 * MM)), Part("R2", at=(6 * MM, 0), half=(2 * MM, 2 * MM))]
    )
    return static, replace(pl, outline=Outline(rect(half_x, half_y), holes))


def intent(**board_keys: Any) -> dict[str, Any]:
    return {"board": board_keys}


def test_registered() -> None:
    assert REGISTRY.get("AREA").tier == "SOFT"


def strip(width: int, height: int = MM) -> Outline:
    return Outline(Polygon(np.array([[0, 0], [width, 0], [width, height], [0, height]], dtype=np.int64)))


@pytest.mark.parametrize(("delta", "fires"), [(-1, False), (0, False), (1, True)])
def test_area_limit_is_strict(delta: int, fires: bool) -> None:
    # alpha 2.0 against 32 mm2 of parts: limit 64 mm2, a 64 x 1 mm strip is exactly at the limit
    static, pl = board(4 * MM, 4 * MM)
    vs, _ = run(RULE, static, replace(pl, outline=strip(64 * MM + delta)), params={"max_area_ratio": 2.0})
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.discriminator, v.ids) == (
            (64 * MM + 1) * MM, 64 * MM * MM, "mm2", "area", ()
        )  # fmt: skip
        assert v.cost == pytest.approx(MM / (64 * MM * MM))


def test_holes_subtract_from_the_outline() -> None:
    static, pl = board(10 * MM, 10 * MM)  # 400 mm2 against 32 mm2 of parts
    assert len(run(RULE, static, pl)[0]) == 1
    holed = replace(pl, outline=Outline(rect(10 * MM, 10 * MM), (rect(9 * MM, 9 * MM),)))  # 76 mm2 left
    (v,) = run(RULE, static, holed)[0]
    assert v.measured == 76 * MM * MM and v.limit == round(1.9 * 32 * MM * MM)
    assert run(RULE, static, holed, params={"max_area_ratio": 2.4})[0] == []


@pytest.mark.parametrize(("extra", "fires"), [(-1, False), (0, False), (1, True)])
def test_extents_against_the_intent_box(extra: int, fires: bool) -> None:
    static, pl = board(10 * MM, 5 * MM)
    it = intent(max_width_mm=20.0, fixed_outline=True)
    vs, _ = run(RULE, static, replace(pl, outline=strip(20 * MM + extra, 10 * MM)), intent=it)
    assert [v.discriminator for v in vs] == (["width"] if fires else [])
    if fires:
        assert (vs[0].measured, vs[0].limit, vs[0].unit) == (20 * MM + 1, 20 * MM, "mm")


def test_fixed_outline_skips_the_relative_check() -> None:
    static, pl = board(10 * MM, 10 * MM)
    vs, ctx = run(RULE, static, pl, intent=intent(fixed_outline=True))
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, _ = run(RULE, static, pl, intent=intent(fixed_outline=True, max_height_mm=5.0))
    assert [v.discriminator for v in vs] == ["height"]
    assert [v.discriminator for v in run(RULE, static, pl, intent=intent(max_height_mm=5.0))[0]] == [
        "area",
        "height",
    ]


def test_no_parts_is_not_applicable_and_unknown() -> None:
    static, pl, _ = build([])
    vs, ctx = run(RULE, static, pl)
    assert vs == [] and ctx.not_applicable_reason is not None
    assert [u.kind for u in ctx.unknowns] == ["courtyard_missing"]


def test_hint_fix_and_counts() -> None:
    static, pl = board(10 * MM, 10 * MM)
    vs, ctx = run(RULE, static, pl, intent=intent(max_width_mm=5.0))
    assert [v.discriminator for v in vs] == ["area", "width"]
    assert "mm2" in RULE.hint(vs[0]) and "width" in RULE.hint(vs[1])
    assert [RULE.fix_actions(v)[0].tool for v in vs] == ["resize_outline"] * 2
    assert RULE.instance_counts(static, pl, Routing(), intent(max_width_mm=5.0), ctx, vs) == (2, 2)


def test_translation_and_a_moved_part_change_nothing() -> None:
    static, pl = board(10 * MM, 10 * MM)
    base = [(v.discriminator, v.measured, v.limit) for v in run(RULE, static, pl)[0]]
    s2, p2, _ = translate((static, pl, Routing()))
    assert [(v.discriminator, v.measured, v.limit) for v in run(RULE, s2, p2)[0]] == base


MOVE = st.tuples(
    st.integers(0, 1), st.integers(-9, 9), st.integers(-9, 9), st.sampled_from([0, 90_000]), st.integers(0, 1)
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl = board(10 * MM, 10 * MM)
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent(max_width_mm=5.0))


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    first, _ = run(RULE, res.static, res.placement, res.routing)
    again, _ = run(RULE, res.static, res.placement, res.routing)
    assert first == again
    assert PARTS_MM2 == 32
