"""The objective: the lint rules' fast face, driven as one running score.

``Objective`` keeps, per active rule, a fresh rule instance and its prepared state, plus the running
accumulators ``hard_count``, ``hard_mag``, ``soft`` (weighted lint soft cost) and ``shape`` (solver-only
shaping). Candidates are priced with ``delta_cost`` (HARD rules first, SOFT rules only when the HARD change
is acceptable) and accepted moves are made part of every rule's state with ``apply``.

Rule groups
-----------
* loop rules: no routing needs, not deferred. Priced per candidate.
* deferred rules (``DeferredRule`` with ``every_n > 1``, or named in the config): not priced per candidate
  in the lazy mode. Their cost is the value held from the last refresh; every ``every_n`` accepted moves
  and at stage end the cost is recomputed from a full evaluation and the difference is added to ``soft`` as
  a refresh jump.
* frozen-cost rules (``needs`` routing): not part of the loop at all; the final full lint reports them.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import (
    DeferredRule,
    Move,
    Rule,
    RuleContext,
    RuleState,
    ShapingRule,
    Violation,
)
from copperlint.rules.engine import ActiveRule, active_rules, rule_context, score_violations
from copperlint.rules.registry import RuleSet
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.evaluator import Eval, Key, Pose


class SolverDriftError(RuntimeError):
    """The running score and a full evaluation disagree: a bug in a rule's delta or in the objective."""


@dataclass(slots=True)
class _Slot:
    act: ActiveRule
    rule: Rule
    kind: str  # "hard" | "soft" | "deferred"
    state: RuleState
    ctx: RuleContext
    shaping: bool
    every_n: int = 0
    held: float = 0.0
    since_refresh: int = 0


@dataclass(frozen=True, slots=True)
class Jump:
    """A refresh of a deferred rule's cost: the difference to the held value."""

    rule: str
    delta: float


def _fresh(rule: Rule) -> Rule:
    """A new instance of the rule's class; rules keep no per-run state, but never share singletons."""
    try:
        return type(rule)()  # type: ignore[call-arg]
    except TypeError:
        return rule


@dataclass(slots=True)
class Objective:
    """Running score over the rules of one run. Implements ``evaluator.Evaluator``."""

    static: BoardStatic
    routing: Routing
    intent: Mapping[str, Any]
    fab: Mapping[str, Any]
    facts: Mapping[str, Any]
    config: PlaceConfig
    base: Placement
    x: list[int]
    y: list[int]
    rot: list[int]
    side: list[int]
    actives: tuple[ActiveRule, ...]
    slots: list[_Slot] = field(default_factory=lambda: [])
    hard_count: int = 0
    hard_mag: int = 0
    soft: float = 0.0
    shape_sum: float = 0.0
    skipped: dict[str, str] = field(default_factory=lambda: {})
    frozen_cost: list[str] = field(default_factory=lambda: [])
    weights: dict[str, float] = field(default_factory=lambda: {})
    on_jump: Callable[[Jump], None] | None = None

    # ------------------------------------------------------------------ construction

    @classmethod
    def create(
        cls,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        fab: Mapping[str, Any],
        ruleset: RuleSet,
        facts: Mapping[str, Any],
        config: PlaceConfig,
    ) -> Objective:
        actives = active_rules(ruleset, intent, routing)
        obj = cls(
            static,
            routing,
            intent,
            fab,
            facts,
            config,
            placement,
            placement.x.tolist(),
            placement.y.tolist(),
            placement.rot.tolist(),
            placement.side.tolist(),
            actives,
        )
        obj._build()
        return obj

    def _placement(self) -> Placement:
        return Placement(
            x=np.array(self.x, dtype=np.int64),
            y=np.array(self.y, dtype=np.int64),
            rot=np.array(self.rot, dtype=np.int64),
            side=np.array(self.side, dtype=np.int8),
            locked=self.base.locked,
            outline=self.base.outline,
        )

    def _build(self) -> None:
        self.slots = []
        self.skipped = {}
        self.frozen_cost = []
        self.weights = {}
        placement = self._placement()
        runs: dict[str, list[Violation]] = {}
        for act in self.actives:
            rule = act.rule
            if act.status != "ran":
                self.skipped[rule.id] = act.reason or act.status
                continue
            if rule.needs:
                self.frozen_cost.append(rule.id)
                continue
            fresh = _fresh(rule)
            ctx = rule_context(act, self.fab, self.facts)
            vs = fresh.violations(self.static, placement, self.routing, self.intent, ctx)
            if ctx.not_applicable_reason is not None:
                self.skipped[rule.id] = ctx.not_applicable_reason
                continue
            state = fresh.prepare(
                self.static, placement, self.routing, self.intent, rule_context(act, self.fab, self.facts)
            )
            slot = _Slot(
                act,
                fresh,
                "hard" if rule.tier == "HARD" else "soft",
                state,
                ctx,
                isinstance(fresh, ShapingRule),
            )
            if slot.kind == "soft" and isinstance(fresh, DeferredRule):
                n = int(fresh.every_n_of(state))
                if n > 1 or rule.id in self.config.deferred:
                    slot.kind = "deferred"
                    slot.every_n = max(1, n)
            elif slot.kind == "soft" and rule.id in self.config.deferred:
                slot.kind = "deferred"
                slot.every_n = 50
            runs[rule.id] = vs
            self.weights[rule.id] = act.weight
            self.slots.append(slot)
        score = score_violations(runs, self.weights)
        self.hard_count, self.hard_mag, self.soft = score.hard_count, score.hard_magnitude, score.soft
        for s in self.slots:
            if s.kind == "deferred":
                s.held = score_violations({s.rule.id: runs[s.rule.id]}, self.weights).soft
        self.shape_sum = 0.0

    # ------------------------------------------------------------------ poses

    @property
    def n(self) -> int:
        return len(self.x)

    def pose(self, row: int) -> Pose:
        return (self.x[row], self.y[row], self.rot[row], self.side[row])

    def current_placement(self) -> Placement:
        return self._placement()

    def set_poses(self, poses: Sequence[Pose]) -> None:
        """Replace every pose and rebuild all rule states and accumulators (used to restore an incumbent)."""
        self.x = [p[0] for p in poses]
        self.y = [p[1] for p in poses]
        self.rot = [p[2] for p in poses]
        self.side = [p[3] for p in poses]
        shape = self.shape_sum
        self._build()
        self.shape_sum = shape

    def snapshot(self) -> tuple[Pose, ...]:
        return tuple(self.pose(i) for i in range(self.n))

    # ------------------------------------------------------------------ score

    def key(self) -> Key:
        return (self.hard_count, self.hard_mag, self.soft)

    def shape(self) -> float:
        return self.shape_sum

    def search_value(self) -> float:
        return self.soft + self.config.shaping_scale * self.shape_sum

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(s.rule.id for s in self.slots)

    def param(self, rule_id: str, name: str, default: float) -> float:
        for act in self.actives:
            if act.rule.id == rule_id and name in act.params:
                v = act.params[name].value
                if isinstance(v, (int, float)):
                    return float(v)
        return default

    # ------------------------------------------------------------------ evaluation

    def evaluate(self, move: Move, *, forbid_hard_increase: bool = False, exact: bool = True) -> Eval:
        dc = dm = 0
        parts: list[tuple[str, int, int, float]] = []
        for s in self.slots:
            if s.kind != "hard":
                continue
            d = s.rule.delta_cost(s.state, move)
            dc += d.hard_count
            dm += d.hard_magnitude
            if d.hard_count or d.hard_magnitude:
                parts.append((s.rule.id, d.hard_count, d.hard_magnitude, 0.0))
        if forbid_hard_increase and (dc, dm) > (0, 0):
            return Eval(dc, dm, 0.0, 0.0, tuple(parts), rejected=True, exact=exact)
        terms: list[float] = []
        shape = 0.0
        for s in self.slots:
            if s.kind == "hard":
                if s.shaping:
                    assert isinstance(s.rule, ShapingRule)
                    shape += s.rule.shaping(s.state, move)
                continue
            if s.kind == "deferred" and not exact:
                continue
            d = s.rule.delta_cost(s.state, move)
            if d.soft:
                terms.append(d.soft)
                parts.append((s.rule.id, 0, 0, d.soft))
            if s.shaping:
                assert isinstance(s.rule, ShapingRule)
                shape += s.rule.shaping(s.state, move)
        return Eval(dc, dm, math.fsum(terms) if terms else 0.0, shape, tuple(parts), exact=exact)

    def hard_delta(self, move: Move) -> tuple[int, int]:
        """Change of ``(hard_count, hard_magnitude)`` for ``move``; the SOFT rules are not asked."""
        dc = dm = 0
        for s in self.slots:
            if s.kind == "hard":
                d = s.rule.delta_cost(s.state, move)
                dc += d.hard_count
                dm += d.hard_magnitude
        return dc, dm

    def apply(self, move: Move, ev: Eval | None = None) -> list[Jump]:
        """Make the move part of the state. Returns refresh jumps of deferred rules that came due."""
        if ev is None:
            ev = self.evaluate(move)
        if ev.rejected:
            raise ValueError("cannot apply a rejected evaluation")
        per_rule = {r: soft for r, _, _, soft in ev.by_rule}
        jumps: list[Jump] = []
        for s in self.slots:
            s.state = s.rule.apply(s.state, move)
            if s.kind == "deferred":
                if ev.exact:
                    s.held += per_rule.get(s.rule.id, 0.0)
                s.since_refresh += 1
        for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
            self.x[r], self.y[r], self.rot[r], self.side[r] = x, y, rot, sd
        self.hard_count += ev.dc
        self.hard_mag += ev.dm
        self.soft += ev.dsoft
        self.shape_sum += ev.dshape
        for s in self.slots:
            if s.kind == "deferred" and s.since_refresh >= s.every_n:
                jumps.append(self._refresh(s))
        return jumps

    # ------------------------------------------------------------------ deferred rules

    def _refresh(self, s: _Slot) -> Jump:
        placement = self._placement()
        fresh = _fresh(s.rule)
        ctx = rule_context(s.act, self.fab, self.facts)
        vs = fresh.violations(self.static, placement, self.routing, self.intent, ctx)
        cost = score_violations({s.rule.id: vs}, {s.rule.id: s.act.weight}).soft
        jump = cost - s.held
        s.held = cost
        s.since_refresh = 0
        s.state = s.rule.prepare(
            self.static, placement, self.routing, self.intent, rule_context(s.act, self.fab, self.facts)
        )
        self.soft += jump
        j = Jump(s.rule.id, jump)
        if self.on_jump is not None:
            self.on_jump(j)
        return j

    def refresh_deferred(self) -> list[Jump]:
        """Refresh every deferred rule now (stage end, before an incumbent comparison)."""
        return [self._refresh(s) for s in self.slots if s.kind == "deferred"]

    # ------------------------------------------------------------------ full evaluation

    def violations(self, *, tier: str | None = None) -> list[tuple[Rule, Violation]]:
        """Full evaluation by fresh instances of the loop rules, rule id then report order."""
        placement = self._placement()
        out: list[tuple[Rule, Violation]] = []
        for s in self.slots:
            if tier is not None and s.rule.tier != tier:
                continue
            fresh = _fresh(s.rule)
            ctx = rule_context(s.act, self.fab, self.facts)
            for v in fresh.violations(self.static, placement, self.routing, self.intent, ctx):
                out.append((fresh, v))
        return out

    def hard_violations(self) -> list[Violation]:
        return [v for _, v in self.violations(tier="HARD")]

    def full_key(self) -> Key:
        placement = self._placement()
        runs: dict[str, list[Violation]] = {}
        for s in self.slots:
            fresh = _fresh(s.rule)
            ctx = rule_context(s.act, self.fab, self.facts)
            runs[s.rule.id] = fresh.violations(self.static, placement, self.routing, self.intent, ctx)
        score = score_violations(runs, self.weights)
        return (score.hard_count, score.hard_magnitude, score.soft)

    def check_drift(self, stage: str) -> Key:
        """Raise ``SolverDriftError`` when the running key and the full key differ. Refresh deferred rules
        first (the held values are stale by design)."""
        self.refresh_deferred()
        full = self.full_key()
        hc, hm, soft = self.key()
        if (hc, hm) != (full[0], full[1]) or abs(soft - full[2]) > 1e-6 * max(1.0, abs(full[2])):
            raise SolverDriftError(f"after {stage}: running key {self.key()} != full key {full}")
        return full
