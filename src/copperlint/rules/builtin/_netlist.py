"""Helpers of the netlist-level analog rules: a pin token to a pad, a net to a point on the board, and the
no-move state. The module name starts with an underscore, so the rule loader does not import it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.rules.base import Delta, Move, RuleContext, RuleState
from copperlint.rules.builtin import _prox as px


class NoState(RuleState):
    """Findings of a netlist rule do not depend on any pose: nothing to keep."""


class NetlistOnly:
    """``prepare`` / ``delta_cost`` / ``apply`` of a rule whose findings read the netlist."""

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return NoState()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: the findings read the netlist, which a move does not change."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state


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


def joined_by_resistor(static: BoardStatic, a: str | None, b: str) -> str | None:
    """Reference of a two-pad resistor with one pad on net ``a`` and the other on net ``b``, else ``None``."""
    if a is None or a == b:
        return None
    for fp in static.footprints:
        if len(fp.pads) != 2 or not fp.ref[:1] == "R" or not fp.ref[1:2].isdigit():
            continue
        if {fp.pads[0].net, fp.pads[1].net} == {a, b}:
            return fp.ref
    return None
