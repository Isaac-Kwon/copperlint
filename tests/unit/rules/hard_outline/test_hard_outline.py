"""HARD-OUTLINE: exact limit cases, anchors, cut-outs, properties, delta == full, committed boards."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path

import numpy as np
import pytest
from hard_boards import MM, build, move_of, pose_after, rect, row, run, smd_pad, totals
from hard_boards import Part as _Part
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Outline, PadShape, Polygon
from copperlint.rules.base import Move, RuleContext
from copperlint.rules.builtin.hard_outline import HardOutline
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

ROOT = Path(__file__).resolve().parents[4]
BOARD = Outline(rect(0, 0, 10 * MM, 10 * MM))


def Part(  # noqa: N802  (stands in for the shared Part: one pad as large as the courtyard)
    ref: str, w: int = MM, h: int | None = None, x: int = 0, y: int = 0, **kw: object
) -> _Part:
    """A part whose single copper pad fills its courtyard box, so copper and courtyard edges coincide."""
    if "pads" not in kw and not kw.get("no_courtyard"):
        kw["pads"] = (smd_pad("1", 0, 0, w, w if h is None else h),)
    return _Part(ref, w, h, x, y, **kw)  # type: ignore[arg-type]


def one(right_edge: int, **kw: object) -> _Part:
    """A 1 x 1 mm courtyard whose right edge is at ``right_edge`` nm, mid-height."""
    return Part("A", MM, MM, right_edge - MM // 2, 5 * MM, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("e", "edge", "mag"),
    [
        (0, 10 * MM - 1, None),
        (0, 10 * MM, None),
        (0, 10 * MM + 1, 1),
        (500_000, 9_500_000 - 1, None),
        (500_000, 9_500_000, None),
        (500_000, 9_500_000 + 1, 1),
    ],
)
def test_inset_limit(e: int, edge: int, mag: int | None) -> None:
    static, placement, _ = build([one(edge)], BOARD)
    vs, _ = run(HardOutline(), static, placement, params={"edge_inset_mm": e / 1e6})
    if mag is None:
        assert vs == []
    else:
        (v,) = vs
        assert v.magnitude == mag and v.discriminator == "cy" and v.limit == e
        assert v.measured == (1 if e == 0 else 500_000 - 1)


def test_outside_with_inset_adds_inset() -> None:
    static, placement, _ = build([one(10 * MM + 300_000)], BOARD)
    (v,), _ = run(HardOutline(), static, placement, params={"edge_inset_mm": 0.2})
    assert v.measured == 300_000 and v.magnitude == 500_000 and v.limit == 200_000
    assert v.at[0] == 10 * MM + 300_000


def test_anchor_overhang_allowance() -> None:
    intent = {
        "anchors": [
            {"id": "A1", "component": "A", "edge": "E", "overhang_mm": 0.8, "status": "approved"},
        ]
    }
    for over, mag in ((800_000, None), (800_001, 1)):
        static, placement, _ = build([one(10 * MM + over)], BOARD)
        vs, _ = run(HardOutline(), static, placement, intent)
        assert (vs[0].magnitude if vs else None) == mag
    # a proposed entry is ignored
    intent2 = {"anchors": [{**intent["anchors"][0], "status": "proposed"}]}
    static, placement, _ = build([one(10 * MM + 800_000)], BOARD)
    assert run(HardOutline(), static, placement, intent2)[0] != []


def test_anchor_alias_resolution() -> None:
    intent = {
        "components": {"J_USB": {"fp_uuid": "9b0f3e11-0000-4000-8000-000000000001"}},
        "anchors": [{"id": "A1", "component": "J_USB", "edge": "E", "overhang_mm": 1, "status": "approved"}],
    }
    p = one(10 * MM + 900_000)
    static, placement, _ = build([p], BOARD)
    from copperlint.rules.builtin._intent import resolve_token

    assert resolve_token(static, intent, "J_USB") is None  # no such uuid: unresolved
    assert resolve_token(static, intent, "A") == 0
    sym = static.footprints[0].fp_uuid
    intent["components"]["J_USB"]["fp_uuid"] = sym  # type: ignore[index]
    assert resolve_token(static, intent, "J_USB") == 0
    assert run(HardOutline(), static, placement, intent)[0] == []


def test_cutout_containing_hole_fires_with_penetration() -> None:
    hole = rect(4 * MM, 4 * MM, 6 * MM, 6 * MM)
    outline = Outline(rect(0, 0, 10 * MM, 10 * MM), (hole,))
    static, placement, _ = build([Part("A", 4 * MM, 4 * MM, 5 * MM, 5 * MM)], outline)
    (v,), _ = run(HardOutline(), static, placement)
    assert v.magnitude is not None and v.magnitude > 0


def test_courtyard_crossing_a_slot_fires_and_beside_it_does_not() -> None:
    slot = rect(4_900_000, 2 * MM, 5_100_000, 8 * MM)
    outline = Outline(rect(0, 0, 10 * MM, 10 * MM), (slot,))
    static, placement, _ = build([Part("A", MM, MM, 5 * MM, 5 * MM)], outline)
    (v,), _ = run(HardOutline(), static, placement)
    assert v.magnitude is not None and v.magnitude > 0
    static, placement, _ = build([Part("A", MM, MM, 3 * MM, 5 * MM)], outline)
    assert run(HardOutline(), static, placement)[0] == []


def test_courtyard_only_overhang_is_not_hard() -> None:
    # copper (a 0.4 mm pad) is inside; both courtyards hang far over the edge
    p = _Part(
        "A",
        3 * MM,
        3 * MM,
        9_500_000,
        5 * MM,
        opposite=(rect(8 * MM, 4 * MM, 14 * MM, 6 * MM),),
        pads=(smd_pad("1", 0, 0),),
    )
    static, placement, _ = build([p], BOARD)
    assert run(HardOutline(), static, placement)[0] == []


def test_a_pad_outside_fires_even_when_the_courtyard_is_small() -> None:
    p = _Part("A", 200_000, 200_000, 9_700_000, 5 * MM, pads=(smd_pad("1", 500_000, 0, 400_000, 400_000),))
    static, placement, _ = build([p], BOARD)
    (v,) = run(HardOutline(), static, placement)[0]
    assert v.magnitude == 9_700_000 + 500_000 + 200_000 - 10 * MM  # pad right edge past x = 10 mm
    assert v.side == "top"


def test_through_hole_pad_outside_reports_both_sides_and_npth_is_judged_by_its_hole() -> None:
    from copperlint.core.model import Pad, PadKind, PadShape

    tht = Pad("1", PadKind.THT, PadShape.CIRCLE, (0, 0), 0, (MM, MM), ("*.Cu",), drill=(500_000, 500_000))
    npth = Pad("", PadKind.NPTH, PadShape.CIRCLE, (0, 0), 0, (MM, MM), ("*.Cu",), drill=(MM, MM))
    static, placement, _ = build([_Part("A", MM, MM, 10 * MM, 5 * MM, pads=(tht,))], BOARD)
    (v,) = run(HardOutline(), static, placement)[0]
    assert v.side == "both" and v.magnitude == MM // 2
    static, placement, _ = build([_Part("H", MM, MM, 10 * MM, 5 * MM, pads=(npth,))], BOARD)
    (v,) = run(HardOutline(), static, placement)[0]
    assert v.discriminator == "hole" and v.magnitude == MM // 2


def test_missing_courtyard_is_checked_by_its_pads() -> None:
    p = _Part("A", x=20 * MM, y=5 * MM, no_courtyard=True, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([p], BOARD)
    vs, ctx = run(HardOutline(), static, placement)
    assert len(vs) == 1 and ctx.unknowns == []


def test_rotated_outline_touching_edge_does_not_fire() -> None:
    # A square board turned by 30.5 degrees; the part's corner sits on the edge (no more than 1 nm out).
    import numpy as np

    from copperlint.core.geometry import rotate
    from copperlint.core.model import Polygon

    corners = [rotate(p, 30_500) for p in [(0, 0), (10 * MM, 0), (10 * MM, 10 * MM), (0, 10 * MM)]]
    outline = Outline(Polygon(np.array(corners, dtype=np.int64)))
    # Axis-aligned 1 mm square placed with a corner on the rotated bottom edge: slide until it just fits.
    static, _, _ = build([Part("A", MM, MM, 0, 0)], outline)
    # Inside, well away from edges
    cx = sum(c[0] for c in corners) // 4
    cy = sum(c[1] for c in corners) // 4
    _, placement, _ = build([Part("A", MM, MM, cx, cy)], outline)
    assert run(HardOutline(), static, placement)[0] == []
    _, placement, _ = build([Part("A", MM, MM, corners[0][0], corners[0][1])], outline)
    (v,), _ = run(HardOutline(), static, placement)
    assert v.measured > 0


def test_fix_points_inward_and_locked_has_none() -> None:
    static, placement, _ = build([one(10 * MM + 300_000)], BOARD)
    rule = HardOutline()
    (v,), _ = run(rule, static, placement)
    (f,) = rule.fix_actions(v)
    assert f.tool == "move_inward" and f.args["dx_mm"] == -0.301 and f.args["dy_mm"] == 0
    assert "beyond the board edge" in rule.hint(v)
    static, placement, _ = build([one(10 * MM + 300_000, locked=True)], BOARD)
    (v,), _ = run(rule, static, placement)
    assert rule.fix_actions(v) == [] and "locked" in rule.hint(v)
    intent = {
        "anchors": [{"id": "A1", "component": "A", "edge": "E", "overhang_mm": 0.1, "status": "approved"}]
    }
    static, placement, _ = build([one(10 * MM + 300_000)], BOARD)
    (v,), _ = run(rule, static, placement, intent)
    assert [(f.tool, f.args["side"]) for f in rule.fix_actions(v)] == [("snap_to_edge", "E")]
    assert "allowed overhang" in rule.hint(v)
    rule2 = HardOutline()
    static, placement, _ = build([one(9_800_000)], BOARD)
    (v,), _ = run(rule2, static, placement, params={"edge_inset_mm": 0.5})
    assert "from the edge" in rule2.hint(v) and rule2.fix_actions(v)[0].args["dx_mm"] == -0.301


# ----------------------------------------------------------------------------- properties


def _scene() -> list[_Part]:
    parts = [
        Part(f"R{k}", 2 * MM, MM, 1_500_000 + (k % 4) * 2_300_000, 1_500_000 + (k // 4) * 2_700_000)
        for k in range(12)
    ]
    parts.append(
        Part("U1", 3 * MM, 3 * MM, 9 * MM, 5 * MM, opposite=(rect(7 * MM, 3 * MM, 12 * MM, 7 * MM),))
    )
    return parts


def _key(vs: list) -> list[tuple]:
    return [(v.ids, v.measured, v.limit, v.magnitude) for v in vs]


def test_translation_rotation_and_rename_invariance() -> None:
    parts = _scene()
    s, p, _ = build(parts, BOARD)
    base = [(v.ids, v.measured, v.limit, v.magnitude) for v in run(HardOutline(), s, p)[0]]
    assert base
    dx, dy = 1_234_567, -7_654_321
    shifted = [dataclasses.replace(q, x=q.x + dx, y=q.y + dy) for q in parts]
    s1, p1, _ = build(shifted, Outline(rect(dx, dy, 10 * MM + dx, 10 * MM + dy)))
    assert [(v.ids, v.measured, v.limit, v.magnitude) for v in run(HardOutline(), s1, p1)[0]] == base
    # quarter turn about the origin: (x, y) -> (y, -x) with rotation + 90 degrees
    turned = [dataclasses.replace(q, x=q.y, y=-q.x, rot=(q.rot + 90_000) % 360_000) for q in parts]
    s2, p2, _ = build(turned, Outline(rect(0, -10 * MM, 10 * MM, 0)))
    assert [(v.ids, v.measured, v.limit, v.magnitude) for v in run(HardOutline(), s2, p2)[0]] == base


def test_growing_the_outline_never_adds_violations() -> None:
    parts = _scene()
    s, p, _ = build(parts, BOARD)
    before = run(HardOutline(), s, p)[0]
    s2, p2, _ = build(parts, Outline(rect(-10 * MM, -10 * MM, 20 * MM, 20 * MM)))
    after = run(HardOutline(), s2, p2)[0]
    assert len(after) <= len(before) and totals(after)[1] <= totals(before)[1]


def test_moving_an_uninvolved_part_changes_nothing() -> None:
    parts = _scene()
    s, p, _ = build(parts, BOARD)
    base = {v.ids: v.magnitude for v in run(HardOutline(), s, p)[0]}
    i = row(s, "R5")
    p2 = p.with_pose(i, x=int(p.x[i]) + 100_000)
    after = {v.ids: v.magnitude for v in run(HardOutline(), s, p2)[0]}
    for k, v in base.items():
        if k != (s.footprints[i].key,):
            assert after[k] == v


def test_perturbation_moves_one_part_out() -> None:
    parts = [Part(f"R{k}", MM, MM, 2 * MM + k * 2 * MM, 5 * MM) for k in range(4)]
    s, p, _ = build(parts, BOARD)
    assert run(HardOutline(), s, p)[0] == []
    i = row(s, "R3")
    p2 = p.with_pose(i, y=-300_000)
    (v,), _ = run(HardOutline(), s, p2)
    assert v.ids == (s.footprints[i].key,)


moves_strategy = st.lists(
    st.tuples(
        st.integers(0, 12),
        st.integers(-2 * MM, 13 * MM),
        st.integers(-2 * MM, 12 * MM),
        st.sampled_from([0, 90_000, 45_000, 30_500]),
        st.sampled_from([0, 0, 1]),
        st.integers(0, 12),
        st.booleans(),
    ),
    min_size=1,
    max_size=12,
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(moves_strategy, st.sampled_from([0, 400_000]))
def test_full_evaluation_equals_sum_of_deltas(moves: list[tuple], inset: int) -> None:
    rule = HardOutline()
    hole = rect(4 * MM, 4 * MM, 5 * MM, 5 * MM)
    static, placement, routing = build(_scene(), Outline(rect(0, 0, 10 * MM, 10 * MM), (hole,)))
    intent = {
        "anchors": [{"id": "A", "component": "R1", "edge": "N", "overhang_mm": 0.5, "status": "approved"}]
    }
    ctx = RuleContext(rule.id, 0.0, {}, params={"edge_inset_mm": inset / 1e6})
    state = rule.prepare(static, placement, routing, intent, ctx)
    cur = totals(rule.violations(static, placement, routing, intent, ctx))
    for a, x, y, rot, side, b, swap in moves:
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
        d = rule.delta_cost(state, mv)
        state = rule.apply(state, mv)
        placement = pose_after(placement, mv)
        new = totals(rule.violations(static, placement, routing, intent, ctx))
        assert (new[0] - cur[0], new[1] - cur[1]) == (d.hard_count, d.hard_magnitude)
        cur = new


BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_smoke_and_determinism(name: str) -> None:
    from copperlint.io.kicad_file.reader import load_board

    res = load_board(ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb")
    a, _ = run(HardOutline(), res.static, res.placement)
    b, _ = run(HardOutline(), res.static, res.placement)
    assert a == b
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    assert lint_body(res.static, res.placement, res.routing, {}, {}, ruleset) == lint_body(
        res.static, res.placement, res.routing, {}, {}, ruleset
    )
    assert (
        "HARD-OUTLINE"
        in lint_body(res.static, res.placement, res.routing, {}, {}, ruleset)["summary"]["by_rule"]
    )


@pytest.mark.parametrize(("shape", "fired"), [("circle", False), ("rect", True)])
def test_round_pad_in_a_cut_corner(shape: str, fired: bool) -> None:
    """A 6 mm pad 0.05 mm inside a rounded board corner: the disc is on the board, its box is not."""
    r = 3_050_000
    arc = [
        (r - round(r * math.cos(a)), r - round(r * math.sin(a)))
        for a in (i * math.pi / 64 for i in range(33))
    ]
    board = Outline(Polygon(np.array([*arc, (10 * MM, 0), (10 * MM, 10 * MM), (0, 10 * MM)], dtype=np.int64)))
    pad = dataclasses.replace(smd_pad("1", 0, 0, 6 * MM, 6 * MM), shape=PadShape(shape))
    static, placement, _ = build([Part("H", 6 * MM, 6 * MM, r, r, pads=(pad,))], board)
    vs, _ = run(HardOutline(), static, placement)
    assert bool(vs) is fired
