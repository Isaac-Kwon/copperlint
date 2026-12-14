"""HARD-OUTLINE for footprints without copper: drill holes, else the mount-side courtyard."""

from __future__ import annotations

from hard_boards import MM, Part, build, rect, run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Outline, Pad, PadKind, PadShape
from copperlint.rules.builtin.hard_outline import HardOutline

BOARD = Outline(rect(0, 0, 10 * MM, 10 * MM))
DRILL = Pad("", PadKind.NPTH, PadShape.CIRCLE, (0, 0), 0, (2 * MM, 2 * MM), ("*.Cu",), drill=(2 * MM, 2 * MM))


def test_drill_crossing_the_edge_fires_by_its_depth() -> None:
    static, placement, _ = build([Part("H1", 4 * MM, x=9_500_000, y=5 * MM, pads=(DRILL,))], BOARD)
    rule = HardOutline()
    (v,) = run(rule, static, placement)[0]
    assert (v.discriminator, v.magnitude, v.side) == ("hole", MM // 2, "both")
    assert rule.hint(v) == "H1 hole extends 0.5 mm beyond the board edge."
    assert rule.instance_counts(static, placement, None, {}, None, [v]) == (1, 1)  # type: ignore[arg-type]


def test_courtyard_only_overhang_of_a_hole_is_silent() -> None:
    static, placement, _ = build([Part("H1", 4 * MM, x=9 * MM, y=5 * MM, pads=(DRILL,))], BOARD)
    assert run(HardOutline(), static, placement)[0] == []


def test_a_part_with_neither_pad_nor_hole_is_judged_by_its_courtyard() -> None:
    static, placement, _ = build([Part("G1", MM, x=20 * MM, y=5 * MM)], BOARD)
    (v,) = run(HardOutline(), static, placement)[0]
    assert v.discriminator == "body"


def test_a_part_with_nothing_is_not_checked() -> None:
    static, placement, _ = build([Part("G1", x=20 * MM, y=5 * MM, no_courtyard=True)], BOARD)
    rule = HardOutline()
    assert run(rule, static, placement)[0] == []
    assert rule.instance_counts(static, placement, None, {}, None, []) == (0, 0)  # type: ignore[arg-type]
