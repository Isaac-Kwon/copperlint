"""Generator of a ``flow``: each stage ``gap_mm`` beyond the box of the stage before it along the direction.

The first stage does not move. A stage moves as one, along the direction only, so its lateral position and the
poses of its parts about each other stay. Frozen parts stay where they are and still take part in the box the
next stage starts from.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import mm_to_nm
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin.chain_hop import AXES
from copperlint.rules.builtin.flow import flow_stages
from copperlint.solver.patterns import base

DEFAULT_GAP_MM: Final = 1.0
"""(heuristic) gap between the boxes of two stages when the entry gives none."""


def _union(boxes: Sequence[pat.Box]) -> pat.Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _span(box: pat.Box, direction: tuple[int, int]) -> tuple[int, int]:
    """Near and far edge of ``box`` measured along ``direction``."""
    dx, dy = direction
    a, b = box[0] * dx + box[1] * dy, box[2] * dx + box[3] * dy
    return min(a, b), max(a, b)


def generate_flow(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: base.GenOptions,
) -> base.Proposal:
    eid = str(entry.get("id", ""))
    stages, why = flow_stages(static, intent, entry)
    if stages is None:
        return base.Proposal(eid, "flow", (), (base.Skipped(-1, eid, "unresolved"),), (why,))
    poses = px.Poses.of(placement)
    for row in stages[0]:
        if point_in((poses.x[row], poses.y[row]), placement.outline.outer) < 0:
            ref = static.footprints[row].ref
            skipped = (base.Skipped(row, ref, "reference_unplaced"),)
            return base.Proposal(eid, "flow", (), skipped, (f"place {ref} first",))
    direction = AXES[str(entry.get("direction"))]
    gap = mm_to_nm(float(entry.get("gap_mm", DEFAULT_GAP_MM)))
    cache = ShapeCache(static)

    def box(row: int, shift: tuple[int, int] = (0, 0)) -> pat.Box:
        x, y, rot, side = poses.at(row)
        x, y = x + shift[0], y + shift[1]
        found = pat.part_box(cache, row, x, y, rot, side)
        return found if found is not None else (x, y, x, y)

    moves: list[tuple[int, int, int, int]] = []
    far = _span(_union([box(r) for r in stages[0]]), direction)[1]
    for stage in stages[1:]:
        fixed = {r for r in stage if r in frozen or bool(placement.locked[r])}
        movable = [r for r in stage if r not in fixed]
        near = _span(_union([box(r) for r in movable or stage]), direction)[0]
        d = far + gap - near
        shift = (d * direction[0], d * direction[1])
        for row in stage:
            x, y, rot, _ = poses.at(row)
            moves.append((row, x + shift[0], y + shift[1], rot))
        far = _span(_union([box(r, (0, 0) if r in fixed else shift) for r in stage]), direction)[1]
    return base.Proposal(eid, "flow", tuple(moves), ())


base.register("flow", generate_flow)
