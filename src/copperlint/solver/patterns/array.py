"""Generator of the ``array`` and ``mirror`` kinds: copy the reference channel onto the others.

An array channel goes to its lattice site, a mirrored copy across ``axis_mm`` (or about its lead where it
is, without an axis). A locked or held lead, or one on the other side from the reference lead, stays and its
channel is built about it. The reference channel never moves.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin._prox import Poses
from copperlint.solver.patterns import base

__all__ = ["on_board"]


def on_board(placement: Placement, row: int) -> bool:
    """Is the part's origin inside the outline (the edge counts) and outside its cut-outs?"""
    at = (int(placement.x[row]), int(placement.y[row]))
    outline = placement.outline
    return point_in(at, outline.outer) >= 0 and all(point_in(at, h) <= 0 for h in outline.holes)


def _generate(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: base.GenOptions,
) -> base.Proposal:
    eid = str(entry.get("id", ""))
    table, unresolved = pat.channel_table(static, intent, entry)
    if table is None:
        raise base.PatternError("pattern_invalid", f"{eid}: the channel table is not usable")
    if table.kind == "array" and table.lattice is None:
        raise base.PatternError("pattern_no_lattice", f"{eid}: an array needs a lattice to be generated")
    unknown = sorted(set(opts.channels) - set(table.channel_ids))
    if unknown:
        raise base.PatternError("unknown_channel", f"{eid} has no channel {', '.join(unknown)}")
    fps = static.footprints
    pose = Poses.of(placement).at
    skipped = [base.Skipped(-1, token, "unresolved") for token in unresolved]

    def skip(row: int, reason: str) -> None:
        skipped.append(base.Skipped(row, fps[row].ref, reason))

    def proposal(moves: list[tuple[int, int, int, int]]) -> base.Proposal:
        return base.Proposal(eid, table.kind, tuple(moves), tuple(skipped))

    ref_lead = table.lead_row(table.reference)
    if ref_lead is None:
        skipped.append(base.Skipped(-1, table.channel_ids[table.reference], "reference_unplaced"))
        return proposal([])
    if not on_board(placement, ref_lead):
        skip(ref_lead, "reference_unplaced")
        return proposal([])
    origin = pat.frame_of(pose, ref_lead)
    source = table.rows[table.reference]
    moves: list[tuple[int, int, int, int]] = []
    for k, channel in enumerate(table.channel_ids):
        if k == table.reference or (opts.channels and channel not in opts.channels):
            continue
        lead = table.lead_row(k)
        if lead is None:
            skipped.append(base.Skipped(-1, channel, "missing_member"))
            continue
        here = pat.frame_of(pose, lead)
        locked = lead in frozen or bool(placement.locked[lead])
        # no side change: a lead on the other side cannot go to its site either
        fixed = locked or pose(lead)[3] != pose(ref_lead)[3]
        if fixed:
            frame = here
            skip(lead, "locked_lead" if locked else "side_mismatch")
        elif table.lattice is not None:
            x, y = pat.site(table.lattice, origin[:2], table.reference, k)
            frame = (x, y, origin[2])
        else:
            assert table.relation is not None
            if table.axis_nm is not None:
                frame = pat.mirror_about(table.relation, table.axis_nm, origin)
            else:
                frame = pat.mirror_pose(table.relation, origin, here, origin)
        targets = pat.expected_poses(table, pose, k, frame)
        for j, row in enumerate(table.rows[k]):
            from_row = source[j]
            if row is None:
                if from_row is not None:
                    role = table.roles[j] if j < len(table.roles) else str(j)
                    skipped.append(base.Skipped(-1, f"{channel}:{role}", "missing_member"))
            elif fixed and row == lead:
                continue
            elif from_row is None:
                skip(row, "missing_member")
            elif pose(row)[3] != pose(from_row)[3]:
                skip(row, "side_mismatch")
            else:
                moves.append((row, *targets[row]))
    return proposal(moves)


base.register("array", _generate)
base.register("mirror", _generate)
