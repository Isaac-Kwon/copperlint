"""HARD-OVERLAP and the stand-in courtyard of a part with pads and no courtyard."""

from __future__ import annotations

import dataclasses

from hard_boards import MM, Part, build, run, smd_pad, tht_pad

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Pad, PadKind, PadShape, Routing
from copperlint.rules.builtin._courtyard import is_stand_in, stand_in_courtyard
from copperlint.rules.builtin.hard_overlap import HardOverlap

RULE = HardOverlap()
PARAMS = {"min_penetration_mm": 0.05}


def netted(p: Pad) -> Pad:
    return dataclasses.replace(p, net="N")


def bare(ref: str, x: int, pad: Pad | None = None) -> Part:
    """No courtyard; one 0.4 mm pad (or ``pad``) at the origin."""
    return Part(ref, x=x, no_courtyard=True, pads=(netted(pad or smd_pad("1", 0, 0)),))


def real(ref: str, x: int, pad: Pad | None = None) -> Part:
    """1 x 1 mm courtyard."""
    return Part(ref, MM, MM, x, 0, pads=(netted(pad or smd_pad("1", 0, 0)),))


def hard(parts: list[Part], **params: float) -> list[tuple[str, ...]]:
    static, placement, _ = build(parts)
    vs, _ = run(RULE, static, placement, params={**PARAMS, **params})
    return [v.refs for v in vs]


def test_stand_in_is_pure_sorted_and_empty_for_the_other_cases() -> None:
    static, _, _ = build(
        [
            Part("A", no_courtyard=True, pads=(smd_pad("2", MM, 0), smd_pad("1", -MM, 0))),
            Part("B", MM, MM, pads=(smd_pad("1", 0, 0),)),
            Part("C", no_courtyard=True),
        ]
    )
    a, b, c = (next(f for f in static.footprints if f.ref == r) for r in "ABC")
    one = stand_in_courtyard(a)
    assert [p.pts[:, 0].min() for p in one] == [-MM - 200_000, MM - 200_000]
    assert all(p.pts.dtype.kind == "i" for p in one)
    assert [p.pts.tolist() for p in one] == [p.pts.tolist() for p in stand_in_courtyard(a)]
    assert stand_in_courtyard(b) == () and stand_in_courtyard(c) == ()
    assert is_stand_in(a) and not is_stand_in(b) and not is_stand_in(c)


def test_two_stand_ins_use_the_plain_threshold() -> None:
    assert hard([bare("A", 0), bare("B", 300_000)]) == [("A", "B")]  # pads 0.1 mm deep
    assert hard([bare("A", 0), bare("B", 360_000)]) == []  # 0.04 mm deep


def test_stand_in_against_a_courtyard_needs_the_stand_in_threshold() -> None:
    assert hard([bare("A", 0), real("B", 500_000)]) == []  # 0.2 mm into the courtyard
    assert hard([bare("A", 0), real("B", 400_000)]) == [("A", "B")]  # 0.3 mm
    assert hard([bare("A", 0), real("B", 400_000)], min_penetration_stand_in_mm=0.35) == []


def test_through_hole_allowance_does_not_apply_to_a_stand_in() -> None:
    a = bare("A", 0, tht_pad("1", 0, 0))
    b = real("B", 300_000, tht_pad("1", 0, 0))
    assert hard([a, b], min_penetration_stand_in_mm=0.0) == [("A", "B")]  # 0.6 mm, default 1.0 allowance off
    c = real("C", 0, tht_pad("1", 0, 0))
    d = real("D", 600_000, tht_pad("1", 0, 0))
    assert hard([c, d]) == []  # two courtyards: still allowed up to 1.0 mm


def test_no_pads_stays_unknown_and_stand_ins_are_listed() -> None:
    static, placement, _ = build([bare("A", 0), Part("B", x=0, no_courtyard=True)])
    vs, ctx = run(RULE, static, placement, params=PARAMS)
    assert vs == []
    assert sorted((u.refs, "stand in" in u.detail) for u in ctx.unknowns) == [(("A",), True), (("B",), False)]
    assert RULE.instance_counts(static, placement, Routing(), {}, ctx, vs)[0] == 1


def test_courtyard_less_mounting_hole_is_an_obstacle() -> None:
    hole = Part(
        "MH1",
        no_courtyard=True,
        pads=(Pad("1", PadKind.NPTH, PadShape.CIRCLE, (0, 0), 0, (MM, MM), ("*.Cu",)),),
    )
    static, placement, _ = build([hole, real("B", 600_000)])
    fps = tuple(
        dataclasses.replace(f, lib_id="MountingHole:MountingHole_3mm") if f.ref == "MH1" else f
        for f in static.footprints
    )
    static = dataclasses.replace(static, footprints=fps)
    vs, _ = run(RULE, static, placement, params={**PARAMS, "min_penetration_stand_in_mm": 0.0})
    assert [sorted(v.refs) for v in vs] == [["B", "MH1"]]


def test_report_is_repeatable() -> None:
    parts = [bare("A", 0), bare("B", 300_000), real("C", 400_000)]
    runs = []
    for _ in range(2):
        static, placement, _ = build(parts)
        vs, ctx = run(RULE, static, placement, params=PARAMS)
        runs.append(
            ([(v.ids, v.measured, v.magnitude) for v in vs], [(u.kind, u.detail) for u in ctx.unknowns])
        )
    assert runs[0] == runs[1]
