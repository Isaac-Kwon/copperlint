"""Scratch placement of mounting holes: off-board holes move to corners, holes on the board stay."""

from __future__ import annotations

import dataclasses

from hard_boards import MM, Part, build, rect, row
from placer_helpers import FAB, RULESET

from copperlint.core.model import Outline, Pad, PadKind, PadShape
from copperlint.solver.place import PlaceConfig, place
from copperlint.solver.place.constraints import build_constraints

BOARD = Outline(rect(0, 0, 30 * MM, 20 * MM))
DRILL = Pad("", PadKind.NPTH, PadShape.CIRCLE, (0, 0), 0, (2 * MM, 2 * MM), ("*.Cu",), drill=(2 * MM, 2 * MM))


def _scene(*poses: tuple[int, int]):  # type: ignore[no-untyped-def]
    parts = [Part(f"H{k + 1}", 4 * MM, x=x, y=y, pads=(DRILL,)) for k, (x, y) in enumerate(poses)]
    static, placement, routing = build(parts, BOARD)
    fps = tuple(dataclasses.replace(fp, lib_id="Test:MountingHole_2mm") for fp in static.footprints)
    static = dataclasses.replace(static, footprints=fps)
    facts = {"components": [{"id": fp.key, "ref": fp.ref, "role": "mechanical"} for fp in fps]}
    return static, placement, routing, facts


def test_scratch_frees_only_off_board_holes() -> None:
    static, pl, rt, facts = _scene((5 * MM, 5 * MM), (60 * MM, 5 * MM))
    cons = build_constraints(static, pl, rt, {}, facts, PlaceConfig(mode="scratch"))
    assert cons.reasons[row(static, "H1")] == ("mechanical",)
    assert cons.reasons[row(static, "H2")] == ()
    keep = build_constraints(static, pl, rt, {}, facts, PlaceConfig(mode="readjust"))
    assert keep.reasons[row(static, "H2")] == ("mechanical",)


def test_one_scratch_run_puts_off_board_holes_in_corners() -> None:
    static, pl, rt, facts = _scene(*((60 * MM + k * 5 * MM, 40 * MM) for k in range(4)))
    res = place(static, pl, rt, {}, FAB, RULESET, facts, PlaceConfig(mode="scratch"))
    out = res.placement
    got = {(int(out.x[i]), int(out.y[i])) for i in range(out.n)}
    assert got == {(2 * MM, 2 * MM), (28 * MM, 2 * MM), (28 * MM, 18 * MM), (2 * MM, 18 * MM)}
    assert res.key_after[0] == 0
