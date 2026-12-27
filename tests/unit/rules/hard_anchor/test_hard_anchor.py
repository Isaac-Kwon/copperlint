"""HARD-ANCHOR: exact limit cases per check, origin handling, properties, delta == full, committed boards."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from hard_boards import MM, Part, build, move_of, pose_after, rect, run, totals
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Outline
from copperlint.rules.base import Move, RuleContext
from copperlint.rules.builtin.hard_anchor import HardAnchor
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = HardAnchor()
ROOT = Path(__file__).resolve().parents[4]
BOARD = Outline(rect(0, 0, 10 * MM, 10 * MM))
TOL = 50_000


def anchor(**kw: Any) -> dict[str, Any]:
    return {"anchors": [{"id": "E1", "component": "A", "status": "approved", **kw}]}


def by_check(vs: list) -> dict[str, Any]:
    return {v.discriminator.split("/")[1]: v for v in vs}


@pytest.mark.parametrize(("off", "mag"), [(TOL - 1, None), (TOL, None), (TOL + 1, 1)])
def test_position_limit(off: int, mag: int | None) -> None:
    static, placement, _ = build([Part("A", x=3 * MM + off, y=4 * MM)], BOARD)
    vs, _ = run(RULE, static, placement, anchor(at_mm=[3, 4]))
    if mag is None:
        assert vs == []
    else:
        (v,) = vs
        assert (v.magnitude, v.measured, v.limit, v.unit, v.discriminator, v.at) == (
            1,
            TOL + 1,
            TOL,
            "mm",
            "E1/pos",
            (3 * MM, 4 * MM),
        )


def test_position_is_in_file_frame_and_uses_origin() -> None:
    origin = (100 * MM, 50 * MM)
    static, placement, _ = build([Part("A", x=5 * MM, y=2 * MM)], BOARD, origin=origin)
    assert run(RULE, static, placement, anchor(at_mm=[105, 52]))[0] == []
    (v,), _ = run(RULE, static, placement, anchor(at_mm=[105, 53]))
    assert v.magnitude == MM - TOL
    (f,) = RULE.fix_actions(v)
    assert f.tool == "move_to" and (f.args["x_mm"], f.args["y_mm"]) == (105.0, 53.0)
    assert "(105, 53) mm" in RULE.hint(v)


@pytest.mark.parametrize("edge", ["N", "S", "E", "W"])
def test_edge_with_position_splits_the_two_coordinates(edge: str) -> None:
    half = MM // 2
    flush = {"N": (3 * MM, half), "S": (3 * MM, 10 * MM - half)}
    flush |= {"W": (half, 3 * MM), "E": (10 * MM - half, 3 * MM)}
    along_x = edge in ("N", "S")
    inward = 1 if edge in ("N", "W") else -1
    # the across value of the position is wrong on purpose: it is not used
    intent = anchor(edge=edge, at_mm=[3, 7] if along_x else [7, 3])
    x, y = flush[edge]

    def found(along: int, across: int) -> list:
        dx, dy = (along, inward * across) if along_x else (inward * across, along)
        static, placement, _ = build([Part("A", x=x + dx, y=y + dy)], BOARD)
        return run(RULE, static, placement, intent)[0]

    assert found(0, 0) == []
    (v,) = found(0, 300_000)
    assert (v.discriminator, v.magnitude) == ("E1/edge", 300_000 - TOL)
    (v,) = found(300_000, 0)
    assert (v.discriminator, v.magnitude, v.measured) == ("E1/pos", 300_000 - TOL, 300_000)
    (f,) = RULE.fix_actions(v)
    want = (3.0, y / MM) if along_x else (x / MM, 3.0)
    assert (f.args["x_mm"], f.args["y_mm"]) == want
    assert f"0.3 mm along the {edge} edge" in RULE.hint(v)
    assert f"({'x' if along_x else 'y'} 3 mm)" in RULE.hint(v)


def test_tolerance_from_entry() -> None:
    static, placement, _ = build([Part("A", x=3 * MM + 200_000, y=4 * MM)], BOARD)
    assert run(RULE, static, placement, anchor(at_mm=[3, 4], tolerance_mm=0.2))[0] == []
    assert len(run(RULE, static, placement, anchor(at_mm=[3, 4], tolerance_mm=0.19))[0]) == 1


@pytest.mark.parametrize("edge", ["N", "E", "S", "W"])
def test_edge_with_overhang_both_directions(edge: str) -> None:
    ov = 800_000

    def part(shift: int) -> Part:
        # 1 x 1 mm courtyard on the mid-line of the board, with its outer face ``shift`` beyond the target.
        out = {"N": (5 * MM, -ov - shift + MM // 2), "S": (5 * MM, 10 * MM + ov + shift - MM // 2)}
        out["W"] = (-ov - shift + MM // 2, 5 * MM)
        out["E"] = (10 * MM + ov + shift - MM // 2, 5 * MM)
        x, y = out[edge]
        return Part("A", x=x, y=y)

    intent = anchor(edge=edge, overhang_mm=0.8)
    for shift, mag in ((0, None), (TOL, None), (TOL + 1, 1), (-TOL, None), (-TOL - 1, 1)):
        static, placement, _ = build([part(shift)], BOARD)
        vs, _ = run(RULE, static, placement, intent)
        assert (vs[0].magnitude if vs else None) == mag, (edge, shift)
        if vs:
            assert vs[0].discriminator == "E1/edge"
    static, placement, _ = build([part(0)], BOARD)
    # The same part against a grown outline: the edge check must now fire.
    big = Outline(rect(-10 * MM, -10 * MM, 20 * MM, 20 * MM))
    static, placement, _ = build([part(0)], big)
    assert "edge" in by_check(run(RULE, static, placement, intent)[0])


@pytest.mark.parametrize("edge", ["N", "E", "S", "W"])
def test_inset_stops_the_courtyard_inside_the_edge(edge: str) -> None:
    inset = 500_000

    def part(shift: int) -> Part:
        near, far = inset + shift + MM // 2, 10 * MM - inset - shift - MM // 2
        x, y = {"N": (5 * MM, near), "S": (5 * MM, far), "W": (near, 5 * MM), "E": (far, 5 * MM)}[edge]
        return Part("A", x=x, y=y)

    intent = anchor(edge=edge, inset_mm=0.5)
    for shift, mag in ((0, None), (TOL, None), (TOL + 1, 1), (-TOL - 1, 1), (-inset, inset - TOL)):
        static, placement, _ = build([part(shift)], BOARD)
        vs, _ = run(RULE, static, placement, intent)
        assert (vs[0].magnitude if vs else None) == mag, (edge, shift)
    assert f"on the {edge} edge (0.5 mm inside it); off by 0.5 mm" in RULE.hint(vs[0])


def test_edge_fix_and_hint() -> None:
    static, placement, _ = build([Part("A", x=5 * MM, y=3 * MM)], BOARD)
    (v,), _ = run(RULE, static, placement, anchor(edge="N", overhang_mm=0))
    (f,) = RULE.fix_actions(v)
    assert (f.tool, f.args) == ("snap_to_edge", {"ref": "A", "side": "N"})
    assert "should sit on the N edge" in RULE.hint(v)
    assert v.at == (5 * MM, 0)


def test_rotation_checks() -> None:
    intent = anchor(rot_deg=90)
    static, placement, _ = build([Part("A", x=MM, y=MM, rot=90_000)], BOARD)
    assert run(RULE, static, placement, intent)[0] == []
    static, placement, _ = build([Part("A", x=MM, y=MM, rot=180_000)], BOARD)
    (v,), _ = run(RULE, static, placement, intent)
    assert v.measured == 90_000 and v.unit == "deg" and v.limit == 0
    assert (
        v.magnitude is not None and abs(v.magnitude - 1_000_000) <= 1
    )  # chord = R * sqrt(2) with R = half the 1 x 1 mm diagonal
    static, placement, _ = build([Part("A", x=MM, y=MM, rot=359_999)], BOARD)
    (v,), _ = run(RULE, static, placement, anchor(rot_deg=0))
    assert v.measured == 1
    (f,) = RULE.fix_actions(v)
    assert (f.tool, f.args["rot_deg"]) == ("rotate", 0.0)


def test_side_check() -> None:
    static, placement, _ = build([Part("A", x=MM, y=MM)], BOARD)
    (v,), _ = run(RULE, static, placement, anchor(side="bottom"))
    assert (v.measured, v.limit, v.unit, v.magnitude) == (1, 0, "count", 1_414_214)
    assert RULE.fix_actions(v)[0].tool == "flip" and "bottom side" in RULE.hint(v)
    assert run(RULE, static, placement, anchor(side="top"))[0] == []


def test_locked_part_is_reported_without_fix() -> None:
    static, placement, _ = build([Part("A", x=MM, y=MM, locked=True)], BOARD)
    (v,), _ = run(RULE, static, placement, anchor(side="bottom"))
    assert RULE.fix_actions(v) == [] and RULE.hint(v).endswith("(locked)")


def test_several_checks_are_separate_violations() -> None:
    static, placement, _ = build([Part("A", x=MM, y=MM, rot=90_000)], BOARD)
    vs, _ = run(RULE, static, placement, anchor(at_mm=[5, 5], rot_deg=0, side="bottom"))
    assert sorted(v.discriminator for v in vs) == ["E1/pos", "E1/rot", "E1/side"]


def test_proposed_and_unresolved_entries() -> None:
    static, placement, _ = build([Part("A", x=MM, y=MM)], BOARD)
    intent = anchor(at_mm=[5, 5])
    intent["anchors"][0]["status"] = "proposed"
    assert run(RULE, static, placement, intent)[0] == []
    intent = anchor(at_mm=[5, 5], component="NOPE")
    vs, ctx = run(RULE, static, placement, intent)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["other"]


def test_missing_courtyard_skips_edge_with_unknown() -> None:
    static, placement, _ = build([Part("A", x=MM, y=MM, no_courtyard=True)], BOARD)
    vs, ctx = run(RULE, static, placement, anchor(edge="N"))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["courtyard_missing"]


def test_part_at_its_anchor_does_not_fire_the_outline_rule() -> None:
    from copperlint.rules.builtin.hard_outline import HardOutline

    intent = anchor(edge="E", overhang_mm=0.8)
    static, placement, _ = build([Part("A", x=10 * MM + 800_000 - MM // 2, y=5 * MM)], BOARD)
    assert run(RULE, static, placement, intent)[0] == []
    assert run(HardOutline(), static, placement, intent)[0] == []


# ----------------------------------------------------------------------------- properties


def _parts() -> list[Part]:
    return [Part(f"P{k}", MM, MM, (1 + 2 * k) * MM % (9 * MM), (1 + k) * MM) for k in range(6)]


def _intent() -> dict[str, Any]:
    return {
        "anchors": [
            {"id": "A0", "component": "P0", "at_mm": [1, 1], "rot_deg": 0, "status": "approved"},
            {"id": "A1", "component": "P1", "edge": "N", "overhang_mm": 0.2, "status": "approved"},
            {"id": "A2", "component": "P2", "side": "bottom", "status": "approved"},
            {"id": "A2b", "component": "P2", "edge": "W", "status": "approved"},
        ]
    }


def _key(vs: list) -> list[tuple]:
    return [(v.ids, v.discriminator, v.measured, v.magnitude) for v in vs]


def test_translation_rename_and_unanchored_moves() -> None:
    parts = _parts()
    s, p, _ = build(parts, BOARD)
    base = run(RULE, s, p, _intent())[0]
    assert base
    dx, dy = 1_234_567, -7_654_321
    shifted = [dataclasses.replace(q, x=q.x + dx, y=q.y + dy) for q in parts]
    s1, p1, _ = build(shifted, Outline(rect(dx, dy, 10 * MM + dx, 10 * MM + dy)))
    moved_intent = _intent()
    moved_intent["anchors"][0]["at_mm"] = [1 + dx / MM, 1 + dy / MM]
    assert _key(run(RULE, s1, p1, moved_intent)[0]) == _key(base)
    i = next(k for k, fp in enumerate(s.footprints) if fp.ref == "P5")
    p2 = p.with_pose(i, x=int(p.x[i]) + 123_456)
    assert _key(run(RULE, s, p2, _intent())[0]) == _key(base)


moves_strategy = st.lists(
    st.tuples(
        st.integers(0, 5),
        st.integers(-2 * MM, 13 * MM),
        st.integers(-2 * MM, 12 * MM),
        st.sampled_from([0, 90_000, 45_000, 359_999]),
        st.sampled_from([0, 1]),
        st.integers(0, 5),
        st.booleans(),
    ),
    min_size=1,
    max_size=12,
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(moves_strategy)
def test_full_evaluation_equals_sum_of_deltas(moves: list[tuple]) -> None:
    static, placement, routing = build(_parts(), BOARD)
    intent = _intent()
    ctx = RuleContext(RULE.id, 0.0, {})
    state = RULE.prepare(static, placement, routing, intent, ctx)
    cur = totals(RULE.violations(static, placement, routing, intent, ctx))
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
        d = RULE.delta_cost(state, mv)
        state = RULE.apply(state, mv)
        placement = pose_after(placement, mv)
        new = totals(RULE.violations(static, placement, routing, intent, ctx))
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
    ref = res.static.footprints[0].ref
    ox, oy = res.static.origin
    x, y = int(res.placement.x[0]) + ox, int(res.placement.y[0]) + oy
    intent = {
        "anchors": [
            {
                "id": "E1",
                "component": ref,
                "at_mm": [x / MM + 1.0, y / MM],
                "edge": "N",
                "rot_deg": 0,
                "side": "bottom",
                "status": "approved",
            }
        ]
    }
    a, _ = run(RULE, res.static, res.placement, intent)
    b, _ = run(RULE, res.static, res.placement, intent)
    assert a == b and any(v.discriminator == "E1/pos" for v in a)
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    body = lint_body(res.static, res.placement, res.routing, intent, {}, ruleset)
    assert body == lint_body(res.static, res.placement, res.routing, intent, {}, ruleset)
    assert body["summary"]["by_rule"]["HARD-ANCHOR"]["count"] >= 1
