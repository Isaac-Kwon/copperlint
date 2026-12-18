"""A part moved wholly off the board never pays: HARD rises, or, when allowed, HPWL still prices it."""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
from hard_boards import MM, Part, build, move_of, pose_after, row, smd_pad
from soft_board_builder import run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Outline, Polygon
from copperlint.rules.builtin.hpwl import Hpwl
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.solver.evaluate import Evaluator

RULES = RuleSet(
    "1.0.0",
    tuple(REGISTRY.get(i) for i in ("HARD-OUTLINE", "HPWL", "PLACE-SPREAD")),
    load_catalog(),
)
# an L: the square 0..40 mm without its upper right quarter
L_BOARD = Outline(
    Polygon(
        np.array(
            [(0, 0), (40 * MM, 0), (40 * MM, 20 * MM), (20 * MM, 20 * MM), (20 * MM, 40 * MM), (0, 40 * MM)],
            dtype=np.int64,
        )
    )
)
ALLOW: dict[str, Any] = {
    "limits": [
        {
            "id": "A1",
            "rule": "HARD-OUTLINE",
            "param": "allow",
            "value": True,
            "on": {"part": "D1"},
            "allowance": {"basis": "mechanical"},
            "note": "the lens hangs over the notch",
            "provenance": {"by": "human", "approved_by": "Jane Doe"},
            "status": "approved",
        }
    ]
}


def _part(ref: str, x: int, y: int) -> Part:
    return Part(ref, MM, MM, x, y, pads=(dataclasses.replace(smd_pad("1", 0, 0), net="A"),))


def _scene() -> Any:
    return build(
        [
            _part("D1", 10 * MM, 30 * MM),
            _part("R1", 35 * MM, 5 * MM),
            _part("R2", 30 * MM, 5 * MM),
            _part("R3", 5 * MM, 5 * MM),
        ],
        L_BOARD,
    )


def test_leaving_the_board_raises_the_hard_count() -> None:
    static, pl, rt = _scene()
    ev = Evaluator(static, pl, rt, {}, {}, RULES)
    before = ev.key()
    ev.apply(move_of(pl, row(static, "D1"), 30 * MM, 30 * MM))
    assert ev.key()[0] == before[0] + 1


def test_an_allowed_part_in_the_notch_keeps_paying_for_its_wire() -> None:
    static, pl, rt = _scene()
    d1 = row(static, "D1")
    move = move_of(pl, d1, 30 * MM, 30 * MM)
    ev = Evaluator(static, pl, rt, ALLOW, {}, RULES)
    before = ev.key()
    assert before[0] == 0
    ev.apply(move)
    assert ev.key()[0] == 0  # allowed: HARD does not move
    fresh = Evaluator(static, pose_after(pl, move), rt, ALLOW, {}, RULES)
    assert ev.key() == fresh.key()
    (v,), _ = run(Hpwl(), static, pose_after(pl, move), rt, intent=ALLOW)
    assert "off_board" not in v.extra
    # the three-pad net box of D1 (30, 30), R1 (35, 5), R3 (5, 5) is 30 + 25
    assert v.measured == 55 * MM
