"""Helpers of the netlist-level analog rules: a pin token to a pad, a net to a point on the board, and the
no-move state. The module name starts with an underscore, so the rule loader does not import it."""

from __future__ import annotations

from copperlint.core.model import BoardStatic, Placement, Point
from copperlint.rules.base import RuleState
from copperlint.rules.builtin import _prox as px


class NoState(RuleState):
    """Findings of a netlist rule do not depend on any pose: nothing to keep."""


def pin_pad(static: BoardStatic, resolver: px.Resolver, token: str) -> tuple[int, int] | None:
    """``(row, pad index)`` of a pin token ``<component>.<pad>``."""
    ref, number = px.split_pin(token)
    row = resolver.row_of_token(ref)
    if row is None:
        return None
    pad = px.pad_by_token(static.footprints[row], number)
    return None if pad is None else (row, pad)


def net_point(static: BoardStatic, placement: Placement, net: str) -> Point:
    """Board position of the first pad (file order) on ``net``; the origin when the net has none."""
    for row, fp in enumerate(static.footprints):
        for i, pad in enumerate(fp.pads):
            if pad.net == net:
                pose = (
                    int(placement.x[row]),
                    int(placement.y[row]),
                    int(placement.rot[row]),
                    int(placement.side[row]),
                )
                return px.pad_centre(fp, i, pose)
    return (0, 0)


def part_point(placement: Placement, row: int) -> Point:
    return (int(placement.x[row]), int(placement.y[row]))


def net_part(static: BoardStatic, net: str) -> int | None:
    """Row of the first footprint (file order) with a pad on ``net``."""
    for row, fp in enumerate(static.footprints):
        if any(pad.net == net for pad in fp.pads):
            return row
    return None
