"""LOOP-AREA on synthetic boards: exact areas, modes, fallbacks, deltas, invariances."""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from m2_support import (
    MM,
    BoardSpec,
    PadSpec,
    PartSpec,
    approved_loop,
    move,
    nm,
    placement_from,
    rect,
    run,
    trk,
)

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import PadKind, PadShape
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.builtin.loop_area import LoopArea
from copperlint.rules.registry import REGISTRY

RULE = LoopArea()
MM2 = MM * MM
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
PINS = ["C1.1", "U1.1", "U1.2", "C1.2"]
INTENT = approved_loop("HL", PINS)


def rect_spec(tracks: bool = False, width: float = 10.0, height: float = 5.0) -> BoardSpec:
    """C1.1 (0,0) -A- U1.1 (w,0); U1.2 (w,h) -B- C1.2 (0,h): a w x h loop."""
    return BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, height), "B")], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, height), "B")], at=(width, 0)),
        ],
        tracks=[trk(0, 0, width, 0, net="A"), trk(width, height, 0, height, net="B")] if tracks else [],
    )


def test_registered_and_not_applicable_without_hot_loops() -> None:
    assert REGISTRY.get("LOOP-AREA") is not None
    vs, ctx = run(RULE, rect_spec().build(), {}, {})
    assert vs == [] and ctx.not_applicable_reason is not None


@pytest.mark.parametrize("pins", [PINS, PINS[::-1], PINS[1:] + PINS[:1], PINS[2:] + PINS[:2]])
def test_rectangle_in_placement_mode_is_exactly_the_product_of_the_sides(pins: list[str]) -> None:
    (v,), _ = run(RULE, rect_spec().build(), {}, approved_loop("HL", pins))
    assert v.measured == 50 * MM2 and v.unit == "mm2" and v.limit is None
    assert v.discriminator == "HL|placement"


def test_cost_is_the_area_over_the_square_of_the_courtyard_length() -> None:
    board = rect_spec().build()
    (v,), _ = run(RULE, board, {}, INTENT)
    # synthetic parts have no courtyard: L0 falls back to pad boxes (the shared wirelength normaliser)
    l0 = courtyard_l0(board[0]) or MM
    assert v.cost == pytest.approx(50 * MM2 / (l0 * l0))


def test_figure_eight_cancels() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec(
                "U1", [PadSpec(str(i + 1), p, "N") for i, p in enumerate([(0, 0), (10, 5), (10, 0), (0, 5)])]
            )
        ]
    )
    vs, _ = run(RULE, spec.build(), {}, approved_loop("HL", ["U1.1", "U1.2", "U1.3", "U1.4"]))
    assert vs == []
    (v,), _ = run(RULE, spec.build(), {}, approved_loop("HL", ["U1.1", "U1.3", "U1.2", "U1.4"]))
    assert v.measured == 50 * MM2


def test_limit_from_the_parameter_and_from_the_entry() -> None:
    (v,), _ = run(RULE, rect_spec().build(), {}, INTENT, {"max_area_mm2": 40.0})
    assert v.limit == 40 * MM2
    (v,), _ = run(RULE, rect_spec().build(), {}, approved_loop("HL", PINS, max_area_mm2=30.0))
    assert v.limit == 30 * MM2
    assert "limit 30.0" in RULE.hint(v)


def test_routed_straight_tracks_equal_the_placement_estimate() -> None:
    board = rect_spec(tracks=True).build()
    (routed,), _ = run(RULE, board, {}, INTENT)
    (est,), _ = run(RULE, board, {}, INTENT, {"mode": "placement"})
    assert routed.discriminator == "HL|routed" and est.discriminator == "HL|placement"
    assert routed.measured == est.measured == 50 * MM2
    assert routed.extra["placement_mm2"] == pytest.approx(50.0)


def test_routed_detour_adds_area_and_the_hint_names_both() -> None:
    spec = rect_spec(tracks=True)
    spec.tracks[0] = trk(0, 0, 0, -3, net="A")
    spec.tracks.insert(1, trk(0, -3, 10, -3, net="A"))
    spec.tracks.insert(2, trk(10, -3, 10, 0, net="A"))
    (v,), _ = run(RULE, spec.build(), {}, INTENT)
    assert v.measured == 80 * MM2
    assert v.extra["placement_mm2"] == pytest.approx(50.0)
    assert v.extra["reroute_net"] == "A"
    hint = RULE.hint(v)
    assert "80.0 mm2" in hint and "placement estimate 50.0" in hint and "shortest copper" in hint
    assert RULE.fix_actions(v)[-1].tool == "reroute_hint"


def test_vertical_loop_counts_the_layer_gap() -> None:
    def tht(n: str, at: tuple[float, float]) -> PadSpec:
        return PadSpec(n, at, "G", kind=PadKind.THT, shape=PadShape.CIRCLE, size=(1.0, 1.0), drill=0.4)

    spec = BoardSpec(
        parts=[
            PartSpec("X1", [PadSpec("1", (0, 0), "A"), tht("2", (0, 0))]),
            PartSpec("X2", [PadSpec("1", (10, 0), "A"), tht("2", (10, 0))]),
        ],
        tracks=[trk(0, 0, 10, 0, net="A"), trk(0, 0, 10, 0, net="G", layer="In1.Cu")],
        copper=FOUR,
        core_mm=0.2,
        copper_mm=0.0,
    )
    (v,), _ = run(RULE, spec.build(), {}, approved_loop("HL", ["X1.1", "X2.1", "X2.2", "X1.2"]))
    assert v.discriminator == "HL|routed"
    assert v.measured == nm(10) * nm(0.2)  # 2.000 mm2
    vs, _ = run(
        RULE,
        spec.build(),
        {},
        approved_loop("HL", ["X1.1", "X2.1", "X2.2", "X1.2"]),
        {"include_vertical": False},
    )
    assert vs == []  # the xy projection is a line


def test_unrouted_hop_falls_back_to_placement_and_is_listed() -> None:
    spec = rect_spec(tracks=True)
    spec.tracks.pop(0)  # net A has no copper any more
    (v,), ctx = run(RULE, spec.build(), {}, INTENT)
    assert v.discriminator == "HL|placement" and v.measured == 50 * MM2
    assert [u.kind for u in ctx.unknowns if u.kind.startswith("LOOP-AREA")] == ["LOOP-AREA:unrouted"]
    vs, ctx = run(RULE, spec.build(), {}, INTENT, {"mode": "routed"})
    assert vs == []


def test_a_board_without_copper_is_not_called_unrouted() -> None:
    _, ctx = run(RULE, rect_spec().build(), {}, INTENT)
    assert not any(u.kind == "LOOP-AREA:unrouted" for u in ctx.unknowns)


def test_pins_that_share_neither_part_nor_net_are_an_intent_error() -> None:
    vs, ctx = run(RULE, rect_spec().build(), {}, approved_loop("HL", ["C1.1", "U1.2", "U1.1", "C1.2"]))
    assert vs == []
    assert any(u.kind == "LOOP-AREA:hop_not_connected" for u in ctx.unknowns)


def test_unresolved_pin_and_proposed_entry() -> None:
    vs, ctx = run(RULE, rect_spec().build(), {}, approved_loop("HL", ["C1.1", "U1.1", "NOPE.1"]))
    assert vs == [] and any("not found" in u.detail for u in ctx.unknowns)
    proposed = approved_loop("HL", PINS)
    proposed["hot_loops"][0]["status"] = "proposed"
    vs, ctx = run(RULE, rect_spec().build(), {}, proposed)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_pin_with_several_pads_is_their_centroid() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, 5), "B")], at=(0, 0)),
            PartSpec(
                "U1",
                [PadSpec("1", (0, 0), "A"), PadSpec("1", (0, 2), "A"), PadSpec("3", (0, 5), "B")],
                at=(10, 0),
            ),
        ]
    )
    (v,), _ = run(RULE, spec.build(), {}, approved_loop("HL", ["C1.1", "U1.1", "U1.3", "C1.2"]))
    assert v.measured == 45 * MM2  # trapezoid (0,0) (10,1) (10,5) (0,5)


def test_hint_far_corner_and_fixes() -> None:
    spec = rect_spec()
    spec.parts[0].at = (-5.0, 0.0)  # C1 moves 5 mm to the left of the loop
    (v,), _ = run(RULE, spec.build(), {}, INTENT)
    assert v.extra["far_ref"] == "C1"
    assert v.extra["anchor_ref"] == "U1"
    fixes = RULE.fix_actions(v)
    assert fixes[0].tool == "place_adjacent" and fixes[0].args["ref"] == "C1"
    assert (
        fixes[1].tool == "pack_and_lock_group"
        and fixes[1].args["who"] == "U1"
        and "C1" in str(fixes[1].args["members"])
    )
    assert "C1 pin" in RULE.hint(v)


def test_instance_counts() -> None:
    board = rect_spec().build()
    vs, ctx = run(RULE, board, {}, INTENT)
    assert RULE.instance_counts(*board, INTENT, ctx, vs) == (1, 1)


# ------------------------------------------------------------------ invariances


def test_translation_and_uninvolved_part_change_nothing() -> None:
    base = rect_spec()
    base.parts.append(PartSpec("R9", [PadSpec("1", (0, 0), "Z"), PadSpec("2", (1, 0), "Y")], at=(40, 40)))
    (v0,), _ = run(RULE, base.build(), {}, INTENT)
    moved = rect_spec()
    moved.parts.append(PartSpec("R9", [PadSpec("1", (0, 0), "Z"), PadSpec("2", (1, 0), "Y")], at=(40, 40)))
    for p in moved.parts:
        p.at = (p.at[0] + 1.234567, p.at[1] - 7.654321)
    (v1,), _ = run(RULE, moved.build(), {}, INTENT)
    assert (v0.measured, v0.cost) == (v1.measured, v1.cost)
    base.parts[-1].at = (-30.0, 12.0)
    (v2,), _ = run(RULE, base.build(), {}, INTENT)
    assert (v0.measured, v0.cost) == (v2.measured, v2.cost)


def test_moving_the_input_cap_away_grows_the_estimate() -> None:
    near, _ = run(RULE, rect_spec().build(), {}, INTENT)
    far = rect_spec()
    far.parts[0].at = (-5.0, 0.0)
    (v,), _ = run(RULE, far.build(), {}, INTENT)
    assert v.measured > near[0].measured
    assert v.measured == 75 * MM2  # trapezoid (-5,0) (10,0) (10,5) (-5,5)


def test_routed_loops_are_frozen_in_delta_cost() -> None:
    board = rect_spec(tracks=True).build()
    ctx = RuleContext(RULE.id, 9.0, {}, copper=None)
    state = RULE.prepare(*board, INTENT, ctx)
    assert RULE.delta_cost(state, move(board[0], "C1", -5.0, 0.0)).soft == 0.0


@given(
    st.lists(
        st.tuples(st.sampled_from(["C1", "U1", "C2"]), st.integers(-20, 20), st.integers(-20, 20)),
        min_size=1,
        max_size=8,
    )
)
def test_full_evaluation_equals_the_sum_of_deltas(steps: list[tuple[str, int, int]]) -> None:
    spec = rect_spec()
    spec.parts.append(PartSpec("C2", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, 5), "B")], at=(3, 3)))
    static, placement, routing = spec.build()
    intent: dict[str, Any] = {**approved_loop("HL", PINS), **{}}
    intent["hot_loops"].append({**approved_loop("H2", ["C2.1", "U1.1", "U1.2", "C2.2"])["hot_loops"][0]})
    ctx = RuleContext(RULE.id, 9.0, {}, copper=None)
    state = RULE.prepare(static, placement, routing, intent, ctx)

    def total(pl: Any) -> float:
        vs = RULE.violations(static, pl, routing, intent, RuleContext(RULE.id, 9.0, {}))
        return math.fsum(9.0 * (v.cost or 0.0) for v in vs)

    xs, ys = [int(v) for v in placement.x], [int(v) for v in placement.y]
    before = total(placement)
    summed = 0.0
    for ref, dx, dy in steps:
        row = next(i for i, f in enumerate(static.footprints) if f.ref == ref)
        mv = move(static, ref, (xs[row] + dx * MM // 2) / MM, (ys[row] + dy * MM // 2) / MM)
        summed += RULE.delta_cost(state, mv).soft
        state = RULE.apply(state, mv)
        xs[row], ys[row] = mv.x[0], mv.y[0]
    after = total(placement_from(placement, xs, ys))
    assert after - before == pytest.approx(summed, rel=1e-9, abs=1e-9)


def test_outline_is_irrelevant() -> None:
    a = rect_spec()
    b = rect_spec()
    b.outline = rect(-50, -50, 300, 300)
    (v0,), _ = run(RULE, a.build(), {}, INTENT)
    (v1,), _ = run(RULE, b.build(), {}, INTENT)
    assert (v0.measured, v0.cost) == (v1.measured, v1.cost)
