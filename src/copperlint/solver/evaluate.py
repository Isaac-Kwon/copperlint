"""Incremental evaluation of the lint score for candidate moves (pure).

``Evaluator`` prepares every rule a lint run would run (status ``ran``: not switched off by intent, inputs
available), with the same weights as the engine, and keeps one rule state per rule. ``delta(move)`` sums
the rules' ``delta_cost``; ``apply(move)`` advances every state and the running score. After any sequence
of applies ``score()`` equals ``engine.score_violations`` of a full lint of the current placement (exactly
for the HARD parts, within float rounding for the soft cost). Reported results always come from a full lint;
the evaluator only ranks candidates and gives provisional scores.

Rules, weights and parameters come from ``engine.active_rules`` (status ``ran``), as in a lint run.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Delta, Move, Rule, RuleContext, RuleState, Tier, Violation
from copperlint.rules.engine import ActiveRule, Score, active_rules, rule_context, score_violations
from copperlint.rules.registry import RuleSet

SLOW_HARD_RULES = frozenset({"HARD-OUTLINE"})

__all__ = ["SLOW_HARD_RULES", "Evaluator", "fresh_rule"]


def fresh_rule(rule: Rule) -> Rule:
    """The rule instance to use in a loop. Rules keep no per-run state (the engine contract), so the
    registered instance is used as is."""
    return rule


@dataclass(frozen=True, slots=True)
class _Run:
    rule_id: str
    rule: Rule
    weight: float
    tier: Tier
    ctx: RuleContext
    active: ActiveRule


class Evaluator:
    """Running score of one placement under the active rules. Not thread-safe; ``fork`` is cheap."""

    def __init__(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        fab: Mapping[str, Any],
        ruleset: RuleSet,
        facts: Mapping[str, Any] | None = None,
    ) -> None:
        self.static = static
        self.routing = routing
        self.intent = intent
        self.fab = fab
        self.ruleset = ruleset
        self.facts: Mapping[str, Any] = dict(facts or {})
        runs: list[_Run] = []
        found: dict[str, list[Violation]] = {}
        for a in active_rules(ruleset, intent, routing):
            if a.status != "ran":
                continue
            probe = rule_context(a, fab, self.facts)
            vs = a.rule.violations(static, placement, routing, intent, probe)
            if probe.not_applicable_reason is not None:
                continue  # the lint drops this rule's findings too
            found[a.rule.id] = vs
            runs.append(
                _Run(
                    a.rule.id, fresh_rule(a.rule), a.weight, a.rule.tier, rule_context(a, fab, self.facts), a
                )
            )
        self._runs: tuple[_Run, ...] = tuple(runs)
        self._by_id = {r.rule_id: r for r in self._runs}
        self.placement = placement
        self._states: dict[str, RuleState] = {
            r.rule_id: r.rule.prepare(static, placement, routing, intent, r.ctx) for r in self._runs
        }
        start = score_violations(found, self.weights)
        self._hard_count = start.hard_count
        self._hard_mag = start.hard_magnitude
        self._soft_start = start.soft
        self._soft_deltas: list[float] = []
        self.applied = 0

    # ------------------------------------------------------------------ identity

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(r.rule_id for r in self._runs)

    @property
    def weights(self) -> dict[str, float]:
        return {r.rule_id: r.weight for r in self._runs if r.tier == "SOFT"}

    def fork(self) -> Evaluator:
        """An independent copy at the same state (rule states are immutable, so they are shared)."""
        other = Evaluator.__new__(Evaluator)
        other.static = self.static
        other.routing = self.routing
        other.intent = self.intent
        other.fab = self.fab
        other.ruleset = self.ruleset
        other.facts = self.facts
        other._runs = self._runs
        other._by_id = self._by_id
        other.placement = self.placement
        other._states = dict(self._states)
        other._hard_count = self._hard_count
        other._hard_mag = self._hard_mag
        other._soft_start = self._soft_start
        other._soft_deltas = list(self._soft_deltas)
        other.applied = self.applied
        return other

    # ------------------------------------------------------------------ scoring

    def score(self) -> Score:
        return Score(self._hard_count, self._hard_mag, math.fsum([self._soft_start, *self._soft_deltas]))

    def key(self) -> tuple[int, int, float]:
        s = self.score()
        return (s.hard_count, s.hard_magnitude, s.soft)

    def delta(self, move: Move, *, tiers: Sequence[Tier] = ("HARD", "SOFT")) -> Delta:
        total = Delta()
        for r in self._runs:
            if r.tier in tiers:
                total = total + r.rule.delta_cost(self._states[r.rule_id], move)
        return total

    def hard_delta(self, move: Move) -> Delta:
        return self.delta(move, tiers=("HARD",))

    def apply(self, move: Move) -> Delta:
        """Advance to the placement after ``move``; returns the move's delta."""
        d = self.delta(move)
        for r in self._runs:
            self._states[r.rule_id] = r.rule.apply(self._states[r.rule_id], move)
        p = self.placement
        for k, row in enumerate(move.rows):
            p = p.with_pose(row, x=move.x[k], y=move.y[k], rot=move.rot[k], side=move.side[k])  # type: ignore[arg-type]
        self.placement = p
        self._hard_count += d.hard_count
        self._hard_mag += d.hard_magnitude
        self._soft_deltas.append(d.soft)
        self.applied += 1
        return d

    # ------------------------------------------------------------------ full evaluation

    def violations(self, *, tiers: Sequence[Tier] = ("HARD", "SOFT")) -> dict[str, list[Violation]]:
        """Violations of the current placement (fresh rule instances, nothing cached)."""
        out: dict[str, list[Violation]] = {}
        for r in self._runs:
            if r.tier in tiers:
                ctx = rule_context(r.active, self.fab, self.facts)
                out[r.rule_id] = r.rule.violations(
                    self.static, self.placement, self.routing, self.intent, ctx
                )
        return out

    def full_score(self) -> Score:
        return score_violations(self.violations(), self.weights)

    def hard_rows(self) -> dict[int, int]:
        """Row -> number of HARD violations it takes part in, for the current placement."""
        counts: dict[int, int] = {}
        for per_rule in self.hard_rows_by_rule().values():
            for row, n in per_rule.items():
                counts[row] = counts.get(row, 0) + n
        return counts

    def hard_rows_by_rule(self) -> dict[str, dict[int, int]]:
        """HARD rule id -> (row -> number of that rule's violations the row takes part in)."""
        index = self.static.index
        out: dict[str, dict[int, int]] = {}
        for rule_id, vs in self.violations(tiers=("HARD",)).items():
            counts: dict[int, int] = {}
            for v in vs:
                for key in set(v.ids):
                    row = index.get(key)
                    if row is not None:
                        counts[row] = counts.get(row, 0) + 1
            out[rule_id] = counts
        return out

    def hard_rule_ids(self) -> tuple[str, ...]:
        """HARD rules, cheapest first (the outline rule's exact geometry is the slowest)."""
        ids = [r.rule_id for r in self._runs if r.tier == "HARD"]
        return tuple(sorted(ids, key=lambda i: (i in SLOW_HARD_RULES, i)))

    def context(self, rule_id: str) -> RuleContext | None:
        """The context a running rule gets (resolved parameters), None when the rule does not run."""
        run = self._by_id.get(rule_id)
        return run.ctx if run is not None else None

    def rule_delta(self, rule_id: str, move: Move) -> Delta:
        run = self._by_id[rule_id]
        return run.rule.delta_cost(self._states[rule_id], move)
