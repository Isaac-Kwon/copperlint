"""Bank generator: the parts in source pin order on a row parallel to the source pins.

The first part stays where it is, so the row keeps its distance from the source. Part k goes k pitches along
the source pin row (default pitch: the distance between the first two source pins), turned so its source-side
pad faces the same way as the first part's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Footprint, Placement
from copperlint.core.units import FULL_TURN_MDEG, div_round, mm_to_nm
from copperlint.rules.base import Limit
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin.bank_cross import BankPart, pad_at, read_bank, row_axis
from copperlint.solver.patterns.base import GenOptions, Proposal, Skipped, register

_NO_LIMIT = Limit("max_crossings", 0, "default")


def _ends(fp: Footprint, part: BankPart, rot: int, side: int) -> tuple[tuple[int, int], tuple[int, int]]:
    """Both pads of a part about its origin at ``rot``: source side first."""
    at = (0, 0, rot, side)
    return pad_at(fp, part.pad, at), pad_at(fp, part.other, at)


def generate_bank(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: GenOptions,
) -> Proposal:
    eid = str(entry.get("id", ""))
    bank, problems = read_bank(static, intent, entry, _NO_LIMIT)
    if bank is None or bank.parts[0].index != 0:
        return Proposal(eid, "bank", (), (), (*problems, "nothing moved: the first part cannot be read"))
    poses = px.Poses.of(placement)
    fps = static.footprints
    first = bank.parts[0]
    x0, y0, rot0, side0 = poses.at(first.row)
    outline = placement.outline
    if point_in((x0, y0), outline.outer) < 0 or any(point_in((x0, y0), h) > 0 for h in outline.holes):
        return Proposal(
            eid, "bank", (), (Skipped(first.row, fps[first.row].ref, "reference_unplaced"),), problems
        )
    e = row_axis(static, bank, poses.at)
    src = fps[bank.source]
    a = pad_at(src, first.src_pad, poses.at(bank.source))
    b = pad_at(src, bank.parts[min(1, len(bank.parts) - 1)].src_pad, poses.at(bank.source))
    if bank.axis is not None:  # the named axis, pointing the way the source pins run
        last = pad_at(src, bank.parts[-1].src_pad, poses.at(bank.source))
        if (last[0] - a[0]) * e[0] + (last[1] - a[1]) * e[1] < 0:
            e = (-e[0], -e[1])
    length = px.hypot_round(*e)
    pitch = mm_to_nm(entry["pitch_mm"]) if "pitch_mm" in entry else px.hypot_round(b[0] - a[0], b[1] - a[1])
    if length == 0 or pitch == 0:
        return Proposal(eid, "bank", (), (), (*problems, "nothing moved: the source pins give no row"))

    near, far = _ends(fps[first.row], first, rot0, side0)
    mid0 = (x0 + (near[0] + far[0]) // 2, y0 + (near[1] + far[1]) // 2)
    facing = (near[0] - far[0], near[1] - far[1])
    moves: list[tuple[int, int, int, int]] = []
    skipped: list[Skipped] = []
    for part in bank.parts[1:]:
        fp = fps[part.row]
        if poses.side[part.row] != side0:
            skipped.append(Skipped(part.row, fp.ref, "side_mismatch"))
            continue

        def alignment(rot: int, fp: Footprint = fp, part: BankPart = part) -> int:
            n, f = _ends(fp, part, rot, side0)
            return (n[0] - f[0]) * facing[0] + (n[1] - f[1]) * facing[1]

        turns = [(rot0 + q * FULL_TURN_MDEG // 4) % FULL_TURN_MDEG for q in range(4)]
        rot = max(turns, key=alignment)  # the first of equals, so the first part's rotation wins a tie
        n, f = _ends(fp, part, rot, side0)
        step = part.index * pitch
        moves.append(
            (
                part.row,
                mid0[0] + div_round(e[0] * step, length) - (n[0] + f[0]) // 2,
                mid0[1] + div_round(e[1] * step, length) - (n[1] + f[1]) // 2,
                rot,
            )
        )
    return Proposal(eid, "bank", tuple(moves), tuple(skipped), problems)


register("bank", generate_bank)
