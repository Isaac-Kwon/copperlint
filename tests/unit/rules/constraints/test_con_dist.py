"""CON-DIST: exact cases at the limit, every measure, pins, fix actions."""

from __future__ import annotations

import pytest
from con_support import MM, Part, build, con, intent_of, move_of, placed, run, run_con, with_function

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.con_dist import ConDist
from copperlint.rules.registry import REGISTRY

RULE = ConDist()
T = 1_600_000  # board thickness of the builder


def pair(dx: int, dy: int = 0, side_b: int = 0):
    return build(
        [
            Part("A", [("1", 0, 0, "N1"), ("2", 0, 400_000, "N2")], at=(0, 0)),
            Part("B", [("1", 0, 0, "N1"), ("2", 0, 400_000, "N2")], at=(dx, dy), side=side_b),
        ]
    )[:2]


def test_registered_soft_p2() -> None:
    rule = REGISTRY.get("CON-DIST")
    assert rule.tier == "SOFT" and rule.default_priority is not None and rule.default_priority.value == "P2"


@pytest.mark.parametrize(
    ("measure", "offset"),
    [
        ("pad_centre", 0),  # pad centres sit on the origins
        ("origin", 0),
        ("pad_gap", -300_000),  # pad boxes are 0.3 mm wide
        ("courtyard_gap", -MM),  # courtyards are 1 mm wide
    ],
)
def test_max_is_strict_for_every_measure(measure: str, offset: int) -> None:
    limit = 5 * MM
    for extra, fires in ((-1, False), (0, False), (1, True)):
        static, pl = pair(limit - offset + extra)
        vs = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", max_mm=5, measure=measure))
        assert bool(vs) is fires, (measure, extra)
        if fires:
            (v,) = vs
            assert (v.measured, v.limit, v.unit, v.discriminator) == (limit + 1, limit, "mm", "C1")
            assert v.limit_ref is not None
            assert (v.limit_ref.entry, v.limit_ref.layer, v.limit_ref.param) == (
                "constraints/C1",
                "instance",
                "max_mm",
            )
            assert v.cost == pytest.approx(1 / limit)


@pytest.mark.parametrize(("measure", "offset"), [("pad_centre", 0), ("pad_gap", -300_000)])
def test_min_is_strict(measure: str, offset: int) -> None:
    limit = 2 * MM
    for extra, fires in ((1, False), (0, False), (-1, True)):
        static, pl = pair(limit - offset + extra)
        vs = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", min_mm=2, measure=measure))
        assert bool(vs) is fires
        if fires:
            (v,) = vs
            assert (v.measured, v.limit) == (limit - 1, limit)
            assert v.limit_ref is not None and v.limit_ref.param == "min_mm"
            assert v.cost == pytest.approx(1 / limit)


def test_courtyard_gap_is_zero_when_overlapping_and_min_fires() -> None:
    static, pl = pair(MM // 2)
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", min_mm=0.5, measure="courtyard_gap"))
    assert v.measured == 0 and v.cost == pytest.approx(1.0)


def test_pad_centre_goes_through_the_board_across_sides() -> None:
    # 1.2 mm apart and 1.6 mm of board: 2.0 mm exactly
    for dx, fires in ((1_200_000 - 1, False), (1_200_000, False), (1_200_000 + 1, True)):
        static, pl = pair(dx, side_b=1)
        vs = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", max_mm=2))
        assert bool(vs) is fires
        if fires:
            assert vs[0].measured == 2 * MM + 1 and vs[0].side == "both"


def test_pin_ends_use_only_those_pads() -> None:
    static, pl = pair(10 * MM)
    # A.2 is 0.4 mm below A.1: the pair A.2 - B.1 is slightly longer than A.1 - B.1
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A.2", b="B.1", max_mm=10))
    assert v.measured == 10_007_997  # sqrt(10^2 + 0.4^2) mm, rounded to the nm
    assert v.pins == ("A.2", "B.1") and v.extra["pin_a"] == "2"
    # the whole part: the nearest pads (A.1 - B.1) decide
    assert run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", max_mm=10)) == []


def test_pin_function_names_every_pad_with_it() -> None:
    static, pl = pair(10 * MM)
    static = with_function(static, "A", "1", "VIN")
    static = with_function(static, "A", "2", "VIN")
    vs = run_con(RULE, static, pl, con("CON-DIST", a="A.VIN", b="B.2", max_mm=9.9))
    assert len(vs) == 1 and vs[0].pins[1] == "B.2"
    assert vs[0].measured == 10 * MM  # A.2 - B.2 are level


def test_fix_actions_and_hint() -> None:
    static, pl = pair(12 * MM)
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B.2", max_mm=5))
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "place_adjacent"
    assert dict(fix.args) == {"ref": "A", "target_ref": "B", "target_pin": "2"}
    assert "B.2" in RULE.hint(v) and "constraints/C1" in RULE.hint(v)
    static, pl = pair(MM)
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", min_mm=3))
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "nudge" and fix.args["ref"] == "A"
    assert fix.args["dx_mm"] == pytest.approx(-2.0) and fix.args["dy_mm"] == pytest.approx(0.0)


def test_a_locked_part_is_not_asked_to_move() -> None:
    static, pl, _ = build(
        [
            Part("A", [("1", 0, 0, "N1")], at=(0, 0), locked=True),
            Part("B", [("1", 0, 0, "N1")], at=(12 * MM, 0)),
        ]
    )
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", max_mm=5))
    (fix,) = RULE.fix_actions(v)
    assert dict(fix.args) == {"ref": "B", "target_ref": "A", "target_pin": "1"} or fix.args["ref"] == "B"
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", max_mm=5, measure="origin"))
    assert RULE.fix_actions(v)[0].args["ref"] == "B"
    static, pl, _ = build(
        [Part("A", [("1", 0, 0, "N1")], at=(0, 0), locked=True), Part("B", [("1", 0, 0, "N1")], at=(MM, 0))]
    )
    (v,) = run_con(RULE, static, pl, con("CON-DIST", a="A", b="B", min_mm=3))
    assert RULE.fix_actions(v) == []


def test_unusable_entries_are_unknowns_and_the_rest_is_judged() -> None:
    static, pl = pair(12 * MM)
    entries = [
        con("CON-DIST", "OK", a="A", b="B", max_mm=5),
        con("CON-DIST", "NOPE", a="A", b="Q9", max_mm=5),
        con("CON-DIST", "SAME", a="A", b="A.1", max_mm=5),
        con("CON-DIST", "FLIP", a="A", b="B", max_mm=5, min_mm=6),
        con("CON-DIST", "PIN", a="A.9", b="B", max_mm=5),
        con("CON-DIST", "BAD", a="A", b="B", max_mm=-1),
    ]
    vs, ctx = run(RULE, static, pl, intent=intent_of(*entries))
    assert [v.discriminator for v in vs] == ["OK"]
    assert sorted(u.kind for u in ctx.unknowns) == ["CON-DIST:entry"] * 5
    assert not ctx.not_applicable_reason


def test_moving_a_part_changes_the_result() -> None:
    static, pl = pair(4 * MM)
    entry = con("CON-DIST", a="A", b="B", max_mm=5)
    assert run_con(RULE, static, pl, entry) == []
    far = placed(pl, move_of(pl, 1, x=9 * MM))
    assert len(run_con(RULE, static, far, entry)) == 1
