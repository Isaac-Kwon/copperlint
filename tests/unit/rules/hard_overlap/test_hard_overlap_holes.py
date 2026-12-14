"""HARD-OVERLAP: a mounting hole's courtyard is an obstacle; markers stay exempt."""

from __future__ import annotations

import dataclasses

import pytest
from hard_boards import MM, Part, build, row, run, smd_pad

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import BoardStatic, Pad, PadKind, PadShape
from copperlint.rules.builtin.hard_overlap import HardOverlap

NETTED = dataclasses.replace(smd_pad("1", 0, 0), net="N")


def _as_holes(static: BoardStatic, *refs: str) -> BoardStatic:
    fps = tuple(
        dataclasses.replace(fp, lib_id="Custom:Mounting_Hole_2.2mm") if fp.ref in refs else fp
        for fp in static.footprints
    )
    return dataclasses.replace(static, footprints=fps)


@pytest.mark.parametrize("ref", ["H1", "REF**"])
def test_a_part_inside_a_hole_courtyard_fires(ref: str) -> None:
    static, placement, _ = build([Part(ref, 4 * MM), Part("R1", MM, x=2_300_000, pads=(NETTED,))])
    (v,) = run(HardOverlap(), _as_holes(static, ref), placement)[0]
    assert v.magnitude == 200_000


@pytest.mark.parametrize("ref", ["FID1", "REF**", "G1"])
def test_markers_stay_exempt(ref: str) -> None:
    static, placement, _ = build([Part(ref, 4 * MM), Part("R1", MM, pads=(NETTED,))])
    assert run(HardOverlap(), static, placement)[0] == []


def test_stacked_holes_are_listed_not_reported() -> None:
    static, placement, _ = build([Part("H1", 4 * MM), Part("H2", 4 * MM)])
    vs, ctx = run(HardOverlap(), _as_holes(static, "H1", "H2"), placement)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["overlap_hole_stack"]


def test_the_fix_moves_the_part_not_the_hole_and_names_it_by_id() -> None:
    static, placement, _ = build([Part("REF**", 4 * MM), Part("R1", MM, x=2_300_000, pads=(NETTED,))])
    static = _as_holes(static, "REF**")
    rule = HardOverlap()
    (v,) = run(rule, static, placement)[0]
    part = static.footprints[row(static, "R1")].key
    nudge, legalise = rule.fix_actions(v)
    assert nudge.args["id"] == part and legalise.args == {"id": part}
    assert nudge.args["dx_mm"] > 0


def test_a_courtyard_away_from_its_hole_is_listed_not_checked() -> None:
    drill = Pad("", PadKind.NPTH, PadShape.CIRCLE, (20 * MM, 0), 0, (MM, MM), ("*.Cu",), drill=(MM, MM))
    static, placement, _ = build([Part("H1", 4 * MM, pads=(drill,)), Part("R1", MM, pads=(NETTED,))])
    vs, ctx = run(HardOverlap(), _as_holes(static, "H1"), placement)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["courtyard_detached"]
