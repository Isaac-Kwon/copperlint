"""Tidy generator: each part goes to the grid point nearest to it and, with ``rotation: same``, takes the
first part's rotation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin.grid_snap import grid_point, read_tidy
from copperlint.solver.patterns.base import GenOptions, Proposal, register


def generate_tidy(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: GenOptions,
) -> Proposal:
    eid = str(entry.get("id", ""))
    tidy, missing = read_tidy(static, intent, entry)
    notes = tuple(f"{t} names no part" for t in missing)
    if tidy is None:
        return Proposal(eid, "tidy", (), (), (*notes, "nothing moved: the entry cannot be read"))
    poses = px.Poses.of(placement)
    moves: list[tuple[int, int, int, int]] = []
    for _, r in tidy.parts:
        x, y, rot, _side = poses.at(r)
        if tidy.anchor is not None:
            rot = poses.at(tidy.anchor)[2]
        moves.append((r, *grid_point(tidy, x, y), rot))
    return Proposal(eid, "tidy", tuple(moves), (), notes)


register("tidy", generate_tidy)
