"""Generator of a standalone ``chain``: the chained parts in link order on the chain's lattice or axis.

The first part is the reference and does not move; the others take its rotation. On a lattice part ``i`` goes
to site ``i``; on an axis the spacing is the lower median of the current spacings. A chain tied to an
``array`` moves nothing: the array's pattern places its channel leads.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin.chain_hop import lower_median, read_chain
from copperlint.solver.patterns import base


def generate_chain(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: base.GenOptions,
) -> base.Proposal:
    eid = str(entry.get("id", ""))

    def nothing(note: str, *skipped: base.Skipped) -> base.Proposal:
        return base.Proposal(eid, "chain", (), skipped, (note,))

    if "array" in entry:
        return nothing(f"the chained parts are the channel leads of {entry['array']}; apply that entry")
    chain, why = read_chain(static, intent, entry)
    if chain is None:
        return nothing(why, base.Skipped(-1, eid, "unresolved"))
    if chain.lattice is None and chain.axis is None:
        return nothing("the entry has no array, lattice or axis, so it gives no positions")
    poses = px.Poses.of(placement)
    parts = chain.parts
    first = parts[0]
    x0, y0, rot, side = poses.at(first)
    if point_in((x0, y0), placement.outline.outer) < 0:
        ref = static.footprints[first].ref
        return nothing(f"place {ref} first", base.Skipped(first, ref, "reference_unplaced"))
    pitch = 0
    if chain.axis is not None:
        spacing = [
            px.hypot_round(poses.x[b] - poses.x[a], poses.y[b] - poses.y[a])
            for a, b in zip(parts, parts[1:], strict=False)
        ]
        pitch = lower_median(spacing)
        if pitch == 0:
            return nothing("the chained parts are on one point, so there is no spacing to repeat")
    moves: list[tuple[int, int, int, int]] = []
    skipped: list[base.Skipped] = []
    for i, row in enumerate(parts[1:], start=1):
        if poses.side[row] != side:
            skipped.append(base.Skipped(row, static.footprints[row].ref, "side_mismatch"))
            continue
        if chain.lattice is not None:
            x, y = pat.site(chain.lattice, (x0, y0), 0, i)
        else:
            assert chain.axis is not None
            x, y = x0 + i * pitch * chain.axis[0], y0 + i * pitch * chain.axis[1]
        moves.append((row, x, y, rot))
    return base.Proposal(eid, "chain", tuple(moves), tuple(skipped))


base.register("chain", generate_chain)
