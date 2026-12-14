"""Allowed HARD instances in the search: the loop counts what the lint and the commit gate count.

A HARD rule with a usable allowance is wrapped: its findings are filtered the way the engine filters them,
and its deltas leave the allowed ones out. Only a move of a part an allowance names evaluates the rule in
full; every other move keeps the rule's own delta. The wrapper offers no row-local or shaping face, so a
search evaluates such a rule in full where it would have asked for one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.allowance import Allowances, allowance_specs, resolve_allowances
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    Rule,
    RuleContext,
    RuleState,
    Tier,
    Violation,
    holds_routing,
)
from copperlint.rules.registry import RuleSet

__all__ = ["AllowedRule", "allowances_of", "with_allowances"]


def allowances_of(static: BoardStatic, intent: Mapping[str, Any], ruleset: RuleSet) -> Allowances:
    return resolve_allowances(static, intent, allowance_specs(ruleset.catalog))


def with_allowances(rule: Rule, static: BoardStatic, allowances: Allowances) -> Rule:
    """``rule`` itself unless it is a HARD rule an allowance names."""
    keys = [a.key for a in allowances.rows if a.rule == rule.id]
    if rule.tier != "HARD" or not keys:
        return rule
    rows = frozenset(i for i, fp in enumerate(static.footprints) if any(fp.key in k for k in keys))
    return AllowedRule(rule, allowances, rows)


@dataclass(frozen=True)
class _State(RuleState):
    inner: RuleState
    static: BoardStatic
    placement: Placement
    routing: Routing
    intent: Mapping[str, Any]
    ctx: RuleContext
    allowed: tuple[int, int]
    """Count and magnitude of the findings left out at ``placement``."""


class AllowedRule:
    def __init__(self, inner: Rule, allowances: Allowances, rows: frozenset[int]) -> None:
        self.inner = inner
        self.allowances = allowances
        self.rows = rows
        self.id: str = inner.id
        self.tier: Tier = inner.tier
        self.version: int = inner.version
        self.default_priority: Priority | None = inner.default_priority
        self.params: Mapping[str, Param] = inner.params
        self.needs: frozenset[str] = inner.needs
        self.holds_routing = holds_routing(inner)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        return self.allowances.split(self.inner.violations(static, placement, routing, intent, ctx))[0]

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        inner = self.inner.prepare(static, placement, routing, intent, ctx)
        state = _State(inner, static, placement, routing, intent, ctx, (0, 0))
        return replace(state, allowed=self._allowed(state, placement))

    def _allowed(self, state: _State, placement: Placement) -> tuple[int, int]:
        ctx = replace(state.ctx, unknowns=[], fab_applied={}, used=set(), matched=set())
        vs = self.inner.violations(state.static, placement, state.routing, state.intent, ctx)
        kept = self.allowances.split(vs)[0]
        magnitude = sum(v.magnitude or 0 for v in vs) - sum(v.magnitude or 0 for v in kept)
        return len(vs) - len(kept), magnitude

    def _moved(self, state: _State, move: Move) -> tuple[Placement, tuple[int, int]]:
        placement = state.placement
        for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
            placement = placement.with_pose(r, x=x, y=y, rot=rot, side=side)  # type: ignore[arg-type]
        if self.rows.isdisjoint(move.rows):
            return placement, state.allowed
        return placement, self._allowed(state, placement)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        d = self.inner.delta_cost(state.inner, move)
        if self.rows.isdisjoint(move.rows):
            return d
        _, (count, magnitude) = self._moved(state, move)
        return Delta(
            d.hard_count - (count - state.allowed[0]),
            d.hard_magnitude - (magnitude - state.allowed[1]),
            d.soft,
        )

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        placement, allowed = self._moved(state, move)
        return replace(state, inner=self.inner.apply(state.inner, move), placement=placement, allowed=allowed)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        return self.inner.instance_counts(  # type: ignore[attr-defined]
            static, placement, routing, intent, ctx, violations
        )

    def hint(self, v: Violation) -> str:
        return self.inner.hint(v)

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return self.inner.fix_actions(v)
