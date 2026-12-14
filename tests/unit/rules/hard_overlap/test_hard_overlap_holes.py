"""HARD-OVERLAP: a mounting hole's courtyard is an obstacle; markers stay exempt."""

from __future__ import annotations

import dataclasses

import pytest
from hard_boards import MM, Part, build, run, smd_pad

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import BoardStatic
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
