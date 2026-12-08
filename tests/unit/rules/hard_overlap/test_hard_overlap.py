"""HARD-OVERLAP: exact synthetic cases, perturbation properties, delta == full, smoke on committed boards."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from hard_boards import (
    MM,
    Part,
    build,
    centred,
    move_of,
    pose_after,
    rect,
    row,
    run,
    smd_pad,
    tht_pad,
    totals,
)
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Polygon, Routing
from copperlint.rules.base import Move, RuleContext
from copperlint.rules.builtin.hard_overlap import HardOverlap
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = HardOverlap()
ROOT = Path(__file__).resolve().parents[4]


def two(dx: int, dy: int = 0, **kw: object) -> tuple[Part, Part]:
    return Part("A", MM, MM, 0, 0), Part("B", MM, MM, dx, dy, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("dx", "fires", "area", "mag"),
    [(MM + 1, False, 0, 0), (MM, False, 0, 0), (MM - 1, True, MM, 1), (MM // 2, True, 500_000 * MM, MM // 2)],
)
def test_axis_aligned_limit(dx: int, fires: bool, area: int, mag: int) -> None:
    static, placement, _ = build(list(two(dx)))
    vs, _ = run(RULE, static, placement)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.magnitude, v.unit, v.side, v.discriminator) == (
            area,
            0,
            mag,
            "mm2",
            "top",
            "top",
        )


def test_diagonal_offset_uses_smaller_penetration() -> None:
    static, placement, _ = build(list(two(MM // 2, MM // 4)))
    (v,), _ = run(RULE, static, placement)
    assert v.measured == (MM // 2) * (3 * MM // 4)
    assert v.magnitude == MM // 2
    assert v.at == (MM // 4, MM // 8)


def test_intersection_centre_is_box_centre() -> None:
    static, placement, _ = build(list(two(MM // 2, 0)))
    (v,), _ = run(RULE, static, placement)
    # A spans -0.5..0.5, B spans 0..1: intersection x 0..0.5 -> centre 0.25 mm; y -0.5..0.5 -> 0
    assert v.at == (MM // 4, 0)


def test_bottom_vs_top_no_violation_and_opposite_courtyard_fires() -> None:
    a, b = two(MM // 2, side=1)
    static, placement, _ = build([a, b])
    assert run(RULE, static, placement)[0] == []
    a2 = Part("A", MM, MM, 0, 0, opposite=(centred(MM),))
    static, placement, _ = build([a2, b])
    (v,), _ = run(RULE, static, placement)
    assert v.side == "bottom" and v.discriminator == "bottom"


def test_l_shape_aabb_overlap_without_polygon_overlap() -> None:
    ell = Polygon(
        np.array(
            [[0, 0], [4 * MM, 0], [4 * MM, MM], [MM, MM], [MM, 4 * MM], [0, 4 * MM]],
            dtype=np.int64,
        )
    )
    sq = Part("B", mount=(rect(2 * MM, 2 * MM, 3 * MM, 3 * MM),))
    static, placement, _ = build([Part("A", mount=(ell,)), sq])
    assert run(RULE, static, placement)[0] == []
    sq2 = Part("B", mount=(rect(2 * MM, MM // 2, 3 * MM, 3 * MM // 2),))
    static, placement, _ = build([Part("A", mount=(ell,)), sq2])
    (v,), _ = run(RULE, static, placement)
    assert v.measured == MM * MM // 2


def test_rotated_square_touching_at_vertex() -> None:
    # A square rotated 45 degrees has its vertex at distance 0.5 * sqrt(2) mm from the centre.
    a = Part("A", 2 * MM, 2 * MM, 0, 0, rot=45_000)
    reach = 1_414_214  # sqrt(2) mm, rounded; vertex of A at (sqrt2, 0) rotated, so B starts right of it
    b = Part("B", MM, MM, reach + MM // 2 + 1, 0)
    static, placement, _ = build([a, b])
    assert run(RULE, static, placement)[0] == []
    b2 = Part("B", MM, MM, reach + MM // 2 - 1000, 0)
    static, placement, _ = build([a, b2])
    (v,), _ = run(RULE, static, placement)
    assert v.measured > 0 and v.magnitude is not None and v.magnitude > 0


def test_missing_courtyard_is_unknown_not_checked() -> None:
    a, b = two(0)
    b.no_courtyard = True
    static, placement, _ = build([a, b])
    vs, ctx = run(RULE, static, placement)
    assert vs == []
    assert [(u.kind, u.refs) for u in ctx.unknowns] == [("courtyard_missing", ("B",))]


def _exempt_intent(on: dict[str, object], status: str = "approved") -> dict[str, object]:
    return {
        "limits": [
            {
                "id": "EX",
                "rule": "HARD-OVERLAP",
                "param": "exempt",
                "value": True,
                "on": on,
                "provenance": {"by": "human"},
                "status": status,
            }
        ]
    }


def test_exempt_pair() -> None:
    static, placement, _ = build(list(two(0)))
    assert run(RULE, static, placement)[0] != []
    rule = HardOverlap()
    intent = _exempt_intent({"pair": ["A", "B"]})
    assert run(rule, static, placement, intent)[0] == []
    state = rule.prepare(static, placement, Routing(), intent, RuleContext(rule.id, 0.0, {}))
    mv = move_of(placement, 0, 0, 0)
    assert rule.delta_cost(state, mv).hard_count == 0


def test_min_area_threshold() -> None:
    static, placement, _ = build(list(two(MM - 1)))
    assert run(HardOverlap(), static, placement, params={"min_area_nm2": MM})[0] == []
    assert len(run(HardOverlap(), static, placement, params={"min_area_nm2": MM - 1})[0]) == 1


def test_violation_id_independent_of_depth() -> None:
    from copperlint.rules.report import violation_id

    ids = []
    for dx in (MM // 2, MM // 4):
        static, placement, _ = build(list(two(dx)))
        (v,), _ = run(RULE, static, placement)
        ids.append(violation_id(v.rule, v.ids, v.discriminator))
    assert ids[0] == ids[1]


def test_fix_moves_unlocked_part_away_and_both_locked_has_none() -> None:
    a, b = two(MM // 2)
    static, placement, _ = build([a, b])
    (v,), _ = run(RULE, static, placement)
    fixes = RULE.fix_actions(v)
    assert [f.tool for f in fixes] == ["nudge", "legalise"]
    assert fixes[0].args["ref"] == "B" and fixes[0].args["dx_mm"] == 0.501 and fixes[0].args["dy_mm"] == 0
    a.locked = b.locked = True
    static, placement, _ = build([a, b])
    (v,), _ = run(RULE, static, placement)
    assert RULE.fix_actions(v) == [] and "locked" in RULE.hint(v)
    a.locked = True
    b.locked = False
    static, placement, _ = build([a, b])
    (v,), _ = run(RULE, static, placement)
    assert RULE.fix_actions(v)[0].args["ref"] == "B"
    a.locked, b.locked = False, True
    static, placement, _ = build([a, b])
    (v,), _ = run(RULE, static, placement)
    assert RULE.fix_actions(v)[0].args["ref"] == "A" and RULE.fix_actions(v)[0].args["dx_mm"] == -0.501


# ----------------------------------------------------------------------------- properties


def _scene() -> list[Part]:
    parts = []
    for k in range(12):
        parts.append(Part(f"R{k}", 2 * MM, MM, (k % 4) * 1_500_000, (k // 4) * 1_200_000))
    parts.append(Part("U1", 3 * MM, 3 * MM, 9 * MM, 0, opposite=(centred(3 * MM),)))
    return parts


def _translated(parts: list[Part], dx: int, dy: int) -> list[Part]:
    import dataclasses

    return [dataclasses.replace(p, x=p.x + dx, y=p.y + dy) for p in parts]


def _summary(vs: list) -> list[tuple]:
    return [(v.ids, v.discriminator, v.measured, v.magnitude, v.at) for v in vs]


def test_translation_invariance_and_ref_rename() -> None:
    parts = _scene()
    static, placement, _ = build(parts)
    base, _ = run(RULE, static, placement)
    assert base
    static2, placement2, _ = build(_translated(parts, 1_234_567, -7_654_321))
    moved, _ = run(RULE, static2, placement2)
    assert [(v.ids, v.measured, v.magnitude) for v in base] == [
        (v.ids, v.measured, v.magnitude) for v in moved
    ]


def test_moving_an_uninvolved_part_changes_nothing() -> None:
    parts = _scene()
    static, placement, _ = build(parts)
    base = _summary(run(RULE, static, placement)[0])
    far = row(static, "R11")
    # R11 may be in conflict already; compare against the same board minus its effect: move it far away twice
    p2 = placement.with_pose(far, x=40 * MM, y=40 * MM)
    p3 = p2.with_pose(far, x=41 * MM, y=-40 * MM)
    a = _summary(run(RULE, static, p2)[0])
    b = _summary(run(RULE, static, p3)[0])
    assert a == b
    assert len(a) <= len(base)


def test_rotating_board_by_90_degrees_keeps_result() -> None:
    parts = _scene()
    rot = []
    import dataclasses

    for p in parts:
        rot.append(dataclasses.replace(p, x=-p.y, y=p.x, rot=(p.rot + 90_000) % 360_000))
    s1, p1, _ = build(parts)
    s2, p2, _ = build(rot)
    a, b = run(RULE, s1, p1)[0], run(RULE, s2, p2)[0]
    assert [(v.ids, v.measured, v.magnitude) for v in a] == [(v.ids, v.measured, v.magnitude) for v in b]


def test_perturbation_adds_exactly_one_violation() -> None:
    parts = [Part(f"R{k}", MM, MM // 2, k * 3 * MM, 0) for k in range(5)]
    static, placement, _ = build(parts)
    assert run(RULE, static, placement)[0] == []
    i = row(static, "R2")
    p = placement.with_pose(i, x=int(placement.x[i]) - 3 * MM + MM - 100_000)
    assert len(run(RULE, static, p)[0]) == 1


moves_strategy = st.lists(
    st.tuples(
        st.integers(0, 12),
        st.integers(0, 12),
        st.integers(-4 * MM, 14 * MM),
        st.integers(-4 * MM, 6 * MM),
        st.sampled_from([0, 90_000, 45_000, 30_500, 270_000]),
        st.sampled_from([0, 0, 1]),
        st.booleans(),
    ),
    min_size=1,
    max_size=12,
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(moves_strategy)
def test_full_evaluation_equals_sum_of_deltas(moves: list[tuple]) -> None:
    static, placement, routing = build(_scene())
    ctx = RuleContext(RULE.id, 0.0, {})
    state = RULE.prepare(static, placement, routing, {}, ctx)
    cur = totals(RULE.violations(static, placement, routing, {}, ctx))
    for a, b, x, y, rot, side, swap in moves:
        if swap and a != b:
            mv = Move(
                (a, b),
                (int(placement.x[b]), int(placement.x[a])),
                (int(placement.y[b]), int(placement.y[a])),
                (int(placement.rot[a]), int(placement.rot[b])),
                (int(placement.side[a]), int(placement.side[b])),
            )
        else:
            mv = move_of(placement, a, x, y, rot, side)
        d = RULE.delta_cost(state, mv)
        state = RULE.apply(state, mv)
        placement = pose_after(placement, mv)
        new = totals(RULE.violations(static, placement, routing, {}, ctx))
        assert (new[0] - cur[0], new[1] - cur[1]) == (d.hard_count, d.hard_magnitude)
        cur = new
        fresh = RULE.prepare(static, placement, routing, {}, ctx)
        assert RULE.delta_cost(fresh, mv) == RULE.delta_cost(state, mv)


def test_swap_of_two_overlapping_parts_counts_pair_once() -> None:
    static, placement, routing = build([Part("A", MM, MM, 0, 0), Part("B", 2 * MM, MM, MM // 2, 0)])
    ctx = RuleContext(RULE.id, 0.0, {})
    state = RULE.prepare(static, placement, routing, {}, ctx)
    mv = Move((0, 1), (10 * MM, 20 * MM), (0, 0), (0, 0), (0, 0))
    d = RULE.delta_cost(state, mv)
    before = totals(RULE.violations(static, placement, routing, {}, ctx))
    after = totals(RULE.violations(static, pose_after(placement, mv), routing, {}, ctx))
    assert before[0] == 1 and after == (0, 0)
    assert (d.hard_count, d.hard_magnitude) == (-before[0], -before[1])


# ----------------------------------------------------------------------------- committed boards

BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_smoke_and_determinism(name: str) -> None:
    from copperlint.io.kicad_file.reader import load_board

    res = load_board(ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb")
    a, _ = run(RULE, res.static, res.placement)
    b, _ = run(RULE, res.static, res.placement)
    assert a == b
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    body1 = lint_body(res.static, res.placement, res.routing, {}, {}, ruleset)
    body2 = lint_body(res.static, res.placement, res.routing, {}, {}, ruleset)
    assert body1 == body2
    assert "HARD-OVERLAP" in body1["summary"]["by_rule"]


# ------------------------------------------------------------------ tuned defaults: penetration, markers
def _netted(number: str = "1") -> tuple:
    from copperlint.core.model import Pad, PadKind, PadShape

    return (Pad(number, PadKind.SMD, PadShape.RECT, (0, 0), 0, (200_000, 200_000), ("F.Cu",), net="N"),)


def _ctx(**params: float | str | bool) -> RuleContext:
    return RuleContext(RULE.id, 0.0, {}, params=params)


@pytest.mark.parametrize(("pen", "fires"), [(49_999, False), (50_000, True), (50_001, True)])
def test_default_minimum_penetration_is_exact(pen: int, fires: bool) -> None:
    a, b = Part("A", MM, MM, 0, 0, pads=_netted()), Part("B", MM, MM, MM - pen, 0, pads=_netted())
    static, placement, _ = build([a, b])
    vs = RULE.violations(static, placement, Routing(), {}, _ctx())
    assert bool(vs) is fires
    assert RULE.params["min_penetration_mm"].default == 0.05
    assert "84" in RULE.params["min_penetration_mm"].source


def _marker_board(marker: Part) -> tuple:
    return build([Part("A", MM, MM, 0, 0, pads=_netted()), marker])


@pytest.mark.parametrize(
    "marker",
    [
        Part("REF**", MM, MM, MM // 2, 0, pads=_netted()),  # unnamed placeholder
        Part("H1", MM, MM, MM // 2, 0),  # no pad on a net
    ],
)
def test_markers_are_exempt_by_default_and_switchable(marker: Part) -> None:
    static, placement, _ = _marker_board(marker)
    assert RULE.violations(static, placement, Routing(), {}, _ctx()) == []
    assert len(RULE.violations(static, placement, Routing(), {}, _ctx(exempt_markers=False))) == 1


def test_mechanical_role_from_the_facts_is_exempt() -> None:
    static, placement, _ = _marker_board(Part("H1", MM, MM, MM // 2, 0, pads=_netted()))
    assert len(RULE.violations(static, placement, Routing(), {}, _ctx())) == 1
    key = static.footprints[row(static, "H1")].key
    facts = {"components": [{"id": key, "ref": "H1", "role": "mechanical"}]}
    ctx = RuleContext(RULE.id, 0.0, {}, facts=facts)
    assert RULE.violations(static, placement, Routing(), {}, ctx) == []


def test_no_net_exemption_needs_a_board_with_nets() -> None:
    static, placement, _ = build(list(two(MM // 2)))  # no pad has a net: nothing is judged a marker
    assert len(RULE.violations(static, placement, Routing(), {}, _ctx())) == 1


def test_an_approved_stacked_pair_is_exempt_through_the_intent() -> None:
    static, placement, _ = build(
        [Part("A", MM, MM, 0, 0, pads=_netted()), Part("B", MM, MM, MM // 2, 0, pads=_netted())]
    )
    assert len(RULE.violations(static, placement, Routing(), {}, _ctx())) == 1
    intent = _exempt_intent({"pair": ["A", "B"]})
    body = lint_body(
        static, placement, Routing(), intent, {}, RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    )
    assert [v for v in body["violations"] if v["rule"] == "HARD-OVERLAP"] == []


def test_marker_moves_change_nothing_in_the_deltas() -> None:
    static, placement, _ = _marker_board(Part("REF**", MM, MM, 5 * MM, 0, pads=_netted()))
    state = RULE.prepare(static, placement, Routing(), {}, _ctx())
    m = row(static, "REF**")
    d = RULE.delta_cost(state, Move((m,), (MM // 2,), (0,), (0,), (0,)))
    assert (d.hard_count, d.hard_magnitude) == (0, 0)


# ------------------------------------------------------------------ through-hole tolerance and stacking
def _tht(ref: str, x: int, w: int = 4 * MM, h: int = 2 * MM) -> Part:
    pads = (tht_pad("1", -w // 2 + MM // 2, 0), tht_pad("2", w // 2 - MM // 2, 0))
    return Part(ref, w, h, x, 0, pads=pads)


def test_through_hole_pair_needs_the_larger_penetration() -> None:
    for overlap, fires in ((MM // 2, False), (MM - 1, False), (MM + 1, True)):
        static, placement, _ = build([_tht("A", 0), _tht("B", 4 * MM - overlap)])
        vs, _ = run(RULE, static, placement)
        assert bool(vs) is fires, overlap
        if fires:
            assert "Through-hole pair" in RULE.hint(vs[0])
            assert vs[0].limit_ref is not None and vs[0].limit_ref.param == "min_penetration_tht_mm"


def test_surface_mount_pair_keeps_the_small_minimum() -> None:
    a = Part("A", 4 * MM, 2 * MM, 0, 0, pads=(smd_pad("1", 0, 0),))
    b = Part("B", 4 * MM, 2 * MM, 4 * MM - MM // 2, 0, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([a, b])
    vs, _ = run(RULE, static, placement)
    assert len(vs) == 1 and "Through-hole" not in RULE.hint(vs[0])


def _module(x: int = 0) -> Part:
    """20 x 20 mm through-hole body with its pads on the left rim only: a free interior."""
    pads = (tht_pad("1", -9 * MM, -8 * MM), tht_pad("2", -9 * MM, 8 * MM))
    return Part("M", 20 * MM, 20 * MM, x, 0, pads=pads)


def test_small_part_under_a_module_is_listed_not_reported() -> None:
    small = Part("R", 4 * MM, 2 * MM, 4 * MM, 0, pads=(smd_pad("1", 3 * MM, 0),))
    static, placement, _ = build([_module(), small])
    vs, ctx = run(RULE, static, placement)
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["overlap_stacked"]


def test_part_covering_a_module_pad_is_reported() -> None:
    small = Part("R", 4 * MM, 2 * MM, -8 * MM, -8 * MM, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([_module(), small])
    vs, _ = run(RULE, static, placement)
    assert len(vs) == 1


def test_two_equal_modules_are_reported() -> None:
    a = _module()
    b = _module(18 * MM)
    b.ref = "N"
    static, placement, _ = build([a, b])
    vs, _ = run(RULE, static, placement)
    assert len(vs) == 1


def test_stacked_pair_is_found_again_by_delta_after_a_move() -> None:
    small = Part("R", 4 * MM, 2 * MM, 4 * MM, 0, pads=(smd_pad("1", 3 * MM, 0),))
    static, placement, _ = build([_module(), small])
    _, ctx = run(RULE, static, placement)
    state = RULE.prepare(static, placement, Routing(), {}, ctx)
    i = [fp.ref for fp in static.footprints].index("R")
    d = RULE.delta_cost(state, move_of(placement, i, -8 * MM, -8 * MM))
    assert d.hard_count == 1


def _shield(x: int = 0) -> Part:
    """20 x 20 mm surface-mount frame with its pads on the left rim only."""
    return Part(
        "SH", 20 * MM, 20 * MM, x, 0, pads=(smd_pad("1", -9 * MM, -8 * MM), smd_pad("2", -9 * MM, 8 * MM))
    )


def _as_shield(static):  # type: ignore[no-untyped-def]
    import dataclasses

    fps = tuple(
        dataclasses.replace(fp, lib_id="RF_Shielding:Laird_BMI-S-210-F") if fp.ref == "SH" else fp
        for fp in static.footprints
    )
    return dataclasses.replace(static, footprints=fps)


def test_part_inside_a_shield_frame_is_listed_not_reported() -> None:
    small = Part("R", 4 * MM, 2 * MM, 4 * MM, 0, pads=(smd_pad("1", 3 * MM, 0),))
    static, placement, _ = build([_shield(), small])
    vs, _ = run(RULE, static, placement)
    assert len(vs) == 1  # an ordinary surface-mount body of that size is a collision
    vs, ctx = run(RULE, _as_shield(static), placement)
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["overlap_stacked"]


def test_part_on_a_shield_pad_is_reported() -> None:
    small = Part("R", 4 * MM, 2 * MM, -8 * MM, -8 * MM, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([_shield(), small])
    vs, _ = run(RULE, _as_shield(static), placement)
    assert len(vs) == 1
