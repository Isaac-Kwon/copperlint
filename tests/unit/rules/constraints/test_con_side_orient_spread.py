"""CON-SIDE, CON-ORIENT and CON-SPREAD: exact cases, options, fix actions."""

from __future__ import annotations

from typing import Any

import pytest
from con_support import MM, Part, build, con, intent_of, move_of, placed, run, run_con
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.con_orient import ConOrient
from copperlint.rules.builtin.con_side import ConSide
from copperlint.rules.builtin.con_spread import ConSpread

SIDE, ORIENT, SPREAD = ConSide(), ConOrient(), ConSpread()


# --------------------------------------------------------------------------- side


def test_side_top_and_bottom() -> None:
    static, pl, _ = build([Part("A", side=0), Part("B", side=1)])
    top = run_con(SIDE, static, pl, con("CON-SIDE", components=["A", "B"], side="top"))
    assert [v.refs for v in top] == [("B",)]
    (v,) = top
    assert (v.measured, v.limit, v.unit, v.cost, v.side) == (1, 0, "count", 1.0, "bottom")
    assert v.limit_ref is not None and (v.limit_ref.entry, v.limit_ref.param) == ("constraints/C1", "side")
    bottom = run_con(SIDE, static, pl, con("CON-SIDE", components=["A", "B"], side="bottom"))
    assert [v.refs for v in bottom] == [("A",)]
    assert [f.tool for f in SIDE.fix_actions(v)] == ["flip"]
    assert dict(SIDE.fix_actions(v)[0].args) == {"ref": "B", "side": "top"}
    assert "top side" in SIDE.hint(v)


def test_same_side_as_follows_the_reference() -> None:
    static, pl, _ = build([Part("R", side=1), Part("A", side=0), Part("B", side=1)])
    entry = con("CON-SIDE", components=["A", "B", "R"], same_side_as="R")
    assert [v.refs for v in run_con(SIDE, static, pl, entry)] == [("A",)]
    moved = placed(pl, move_of(pl, 0, side=0))  # the reference goes to the top: B is wrong now
    assert [v.refs for v in run_con(SIDE, static, moved, entry)] == [("B",)]


def test_side_wildcard_skips_mechanical_and_unassembled_parts() -> None:
    static, pl, _ = build([Part("A", side=1), Part("H1", side=1), Part("D1", side=1, attrs=("dnp",))])
    comps = {fp.key: {"role": "mechanical"} for fp in static.footprints if fp.ref == "H1"}
    vs, _ = run(
        SIDE,
        static,
        pl,
        intent=intent_of(con("CON-SIDE", components=["*"], side="top")),
        facts=simple_facts(static, comps),
    )
    assert [v.refs for v in vs] == [("A",)]


def test_side_locked_part_has_no_fix() -> None:
    static, pl, _ = build([Part("A", side=1, locked=True)])
    (v,) = run_con(SIDE, static, pl, con("CON-SIDE", components=["A"], side="top"))
    assert SIDE.fix_actions(v) == []


# --------------------------------------------------------------------------- orient


def turned(rot: int, **kw: Any) -> Any:
    static, pl, _ = build([Part("A", at=(0, 0), rot=rot, **kw), Part("R", at=(5 * MM, 0), rot=90_000)])
    return static, pl


def test_orient_absolute_is_strict_at_the_tolerance_to_the_millidegree() -> None:
    entry = con("CON-ORIENT", components=["A"], allowed_rot_deg=[0, 180], tol_deg=2)
    for rot, fires in ((2_000 - 1, False), (2_000, False), (2_001, True)):
        static, pl = turned(rot)
        vs = run_con(ORIENT, static, pl, entry)
        assert bool(vs) is fires, rot
        if fires:
            (v,) = vs
            assert (v.measured, v.limit, v.unit) == (2_001, 2_000, "deg")
            assert v.cost == pytest.approx(2_001 / 90_000)
    # wraps around 360 degrees and takes the nearer of several allowed values
    static, pl = turned(359_000)
    assert (
        run_con(ORIENT, static, pl, con("CON-ORIENT", components=["A"], allowed_rot_deg=[0], tol_deg=1)) == []
    )
    static, pl = turned(179_999)
    (v,) = run_con(ORIENT, static, pl, con("CON-ORIENT", components=["A"], allowed_rot_deg=[0, 180]))
    assert v.measured == 1 and v.extra["to_rot_mdeg"] == 180_000
    assert dict(ORIENT.fix_actions(v)[0].args) == {"ref": "A", "rot_deg": 180.0}


def test_orient_cost_is_capped_at_two() -> None:
    static, pl = turned(180_000)
    (v,) = run_con(ORIENT, static, pl, con("CON-ORIENT", components=["A"], allowed_rot_deg=[0]))
    assert v.measured == 180_000 and v.cost == 2.0


def test_orient_relative_to_another_part() -> None:
    entry = con("CON-ORIENT", components=["A"], relative_to="R", delta_deg=[0, 90])
    static, pl = turned(90_000)  # same as R: fine
    assert run_con(ORIENT, static, pl, entry) == []
    static, pl = turned(0)  # R is at 90: delta 90 + R = 180 or 90 + 0... the part is at 0, delta -90 -> mod
    (v,) = run_con(ORIENT, static, pl, con("CON-ORIENT", components=["A"], relative_to="R", delta_deg=[0]))
    assert v.measured == 90_000 and v.extra["relative_to"] == "R"
    # turning the reference changes the verdict of its dependent parts
    static, pl = turned(0)
    assert (
        run_con(
            ORIENT,
            static,
            placed(pl, move_of(pl, 1, rot=0)),
            con("CON-ORIENT", components=["A"], relative_to="R", delta_deg=[0]),
        )
        == []
    )


def test_orient_entries_that_cannot_be_used() -> None:
    static, pl = turned(0)
    entries = [
        con("CON-ORIENT", "NO_LIST", components=["A"], allowed_rot_deg=[]),
        con("CON-ORIENT", "NO_REF", components=["A"], delta_deg=[0]),
        con("CON-ORIENT", "TOL", components=["A"], allowed_rot_deg=[90], tol_deg=-1),
        con("CON-ORIENT", "TEXT", components=["A"], allowed_rot_deg=["north"]),
        con("CON-ORIENT", "OK", components=["A"], allowed_rot_deg=[90]),
    ]
    vs, ctx = run(ORIENT, static, pl, intent=intent_of(*entries))
    assert [v.discriminator.split("/")[0] for v in vs] == ["OK"]
    assert len(ctx.unknowns) == 4


# --------------------------------------------------------------------------- spread


def row(xs: list[int], **kw: Any) -> Any:
    parts = [Part(f"P{i}", at=(x, 0), **kw) for i, x in enumerate(xs)]
    return build(parts)[:2]


def test_spread_is_strict_at_the_extent() -> None:
    # 1 mm courtyards; centres 0 and d: the box is d + 1 mm wide
    for extra, fires in ((-1, False), (0, False), (1, True)):
        static, pl = row([0, 9 * MM + extra])
        vs = run_con(SPREAD, static, pl, con("CON-SPREAD", components=["P0", "P1"], max_extent_mm=10))
        assert bool(vs) is fires
        if fires:
            (v,) = vs
            assert (v.measured, v.limit, v.unit, v.discriminator) == (10 * MM + 1, 10 * MM, "mm", "C1")
            assert v.cost == pytest.approx(1 / (10 * MM))
            assert v.refs == ("P0", "P1")


def test_spread_uses_the_larger_side_ignores_sides_and_pad_fallback() -> None:
    static, pl, _ = build([Part("P0", at=(0, 0)), Part("P1", at=(3 * MM, 20 * MM), side=1)])
    (v,) = run_con(SPREAD, static, pl, con("CON-SPREAD", components=["P0", "P1"], max_extent_mm=15))
    assert v.measured == 21 * MM  # height decides; the mirrored part is counted by its courtyard
    assert v.side == "both"
    static, pl, _ = build(
        [
            Part("P0", [("1", 0, 0, None)], half=None),
            Part("P1", [("1", 0, 0, None)], at=(10 * MM, 0), half=None),
        ]
    )
    (v,) = run_con(SPREAD, static, pl, con("CON-SPREAD", components=["P0", "P1"], max_extent_mm=5))
    assert v.measured == 10 * MM + 300_000  # pad boxes are 0.3 mm wide


def test_spread_fix_and_hint() -> None:
    static, pl = row([0, 3 * MM, 20 * MM])
    (v,) = run_con(SPREAD, static, pl, con("CON-SPREAD", components=["P0", "P1", "P2"], max_extent_mm=10))
    assert v.extra["farthest"] == "P2" and v.extra["first"] == "P0"
    assert dict(SPREAD.fix_actions(v)[0].args) == {"ref": "P2", "target_ref": "P0"}
    assert "P2" in SPREAD.hint(v)
    static, pl, _ = build([Part("P0", at=(0, 0)), Part("P1", at=(20 * MM, 0), locked=True)])
    (v,) = run_con(SPREAD, static, pl, con("CON-SPREAD", components=["P0", "P1"], max_extent_mm=10))
    assert SPREAD.fix_actions(v) == []


def test_spread_needs_two_resolved_parts_and_no_wildcard() -> None:
    static, pl = row([0, 20 * MM])
    entries = [
        con("CON-SPREAD", "ONE", components=["P0", "NOPE"], max_extent_mm=1),
        con("CON-SPREAD", "STAR", components=["*"], max_extent_mm=1),
        con("CON-SPREAD", "ZERO", components=["P0", "P1"], max_extent_mm=0),
    ]
    vs, ctx = run(SPREAD, static, pl, intent=intent_of(*entries))
    assert [v.discriminator for v in vs] == ["ZERO"]  # a zero extent is measured against 1 mm
    assert vs[0].cost == pytest.approx(21.0)
    assert len([u for u in ctx.unknowns if u.kind == "CON-SPREAD:entry"]) == 2
