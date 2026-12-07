"""Shared base of routing-only rules: placement moves do not move copper, so nothing they report changes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Delta, Move, RuleContext, RuleState


@dataclass(frozen=True)
class NoState(RuleState):
    """Per-run state of a routing-only rule: there is none."""


class RoutingOnly:
    """``prepare`` / ``delta_cost`` / ``apply`` of a rule whose findings placement moves cannot change.

    ``delta_cost`` is always zero: the placer holds the rule at its starting value.
    """

    holds_routing = True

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
        """Zero: moving parts does not move copper."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state
