"""Row generator: the first part keeps its position; the others go to their places of the row, and all take
its rotation (the entry's ``rotation_deg`` when given, which also turns the first part in place)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin.row_align import read_row, row_places
from copperlint.solver.patterns.base import GenOptions, Proposal, Skipped, register


def generate_row(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: GenOptions,
) -> Proposal:
    eid = str(entry.get("id", ""))
    row, missing = read_row(static, intent, entry, {})
    notes = tuple(f"{t} names no part" for t in missing)
    if row is None:
        return Proposal(eid, "row", (), (), (*notes, "nothing moved: the first part cannot be read"))
    poses = px.Poses.of(placement)
    fps = static.footprints
    r0 = row.parts[0][1]
    first = poses.at(r0)
    at = (first[0], first[1])
    outline = placement.outline
    if point_in(at, outline.outer) < 0 or any(point_in(at, h) > 0 for h in outline.holes):
        return Proposal(eid, "row", (), (Skipped(r0, fps[r0].ref, "reference_unplaced"),), notes)
    places = row_places(row, poses.at)
    if row.pitch is None and len(row.parts) > 1 and places[-1][1:3] == at:
        why = "nothing moved: the first and last part are at one place along the row; give pitch_mm"
        return Proposal(eid, "row", (), (), (*notes, why))
    moves: list[tuple[int, int, int, int]] = []
    skipped: list[Skipped] = []
    for r, x, y, rot in places:
        if poses.side[r] != first[3]:
            skipped.append(Skipped(r, fps[r].ref, "side_mismatch"))
            continue
        moves.append((r, x, y, rot))
    return Proposal(eid, "row", tuple(moves), tuple(skipped), notes)


register("row", generate_row)
