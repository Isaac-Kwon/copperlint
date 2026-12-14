"""Edge rail generator: the first part stays; the others go at the rail pitch along the edge, with the first
part's inset and rotation. ``inset_mm`` of the entry is not applied, as the first part never moves."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin.edge_pitch import rail_place, read_rail
from copperlint.solver.patterns.base import GenOptions, Proposal, Skipped, register


def generate_edge_rail(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: GenOptions,
) -> Proposal:
    eid = str(entry.get("id", ""))
    rail, missing = read_rail(static, intent, entry, {})
    notes = tuple(f"{t} names no part" for t in missing)
    if rail is None:
        return Proposal(eid, "edge_rail", (), (), (*notes, "nothing moved: the first part cannot be read"))
    poses = px.Poses.of(placement)
    fps = static.footprints
    r0 = rail.parts[0][1]
    first = poses.at(r0)
    at = (first[0], first[1])
    outline = placement.outline
    if point_in(at, outline.outer) < 0 or any(point_in(at, h) > 0 for h in outline.holes):
        return Proposal(eid, "edge_rail", (), (Skipped(r0, fps[r0].ref, "reference_unplaced"),), notes)
    moves: list[tuple[int, int, int, int]] = []
    skipped: list[Skipped] = []
    for i, row in rail.parts[1:]:
        if poses.side[row] != first[3]:
            skipped.append(Skipped(row, fps[row].ref, "side_mismatch"))
            continue
        x, y = rail_place(rail, first, i)
        moves.append((row, x, y, first[2]))
    return Proposal(eid, "edge_rail", tuple(moves), tuple(skipped), notes)


register("edge_rail", generate_edge_rail)
