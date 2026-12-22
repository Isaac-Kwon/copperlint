"""Running lint score for candidate moves: the one evaluator behind the daemon, the MCP tools and the placer.

``Evaluator`` prepares every rule a lint run would run (status ``ran``: not switched off by intent, inputs
available), with the same weights as the engine, and keeps one rule state per rule. ``evaluate(move)``
prices a candidate from the rules' ``delta_cost``, HARD rules first; ``apply(move)`` advances every state and
the running accumulators. After any sequence of applies ``key()`` equals ``engine.score_violations`` of a
full lint of the current placement (exactly for the HARD parts, within float rounding for the soft cost).
Reported results always come from a full lint; the evaluator only ranks candidates.

Rules, weights and parameters come from ``engine.active_rules`` (status ``ran``), as in a lint run.

Options for the search stages (all off by default, so the daemon prices every rule exactly):

* ``loop_only``: rules that need routing data are not priced at all (``frozen_cost``); the final lint reports
  them. So are rules that hold copper-dependent findings fixed (``holds_routing``), but only on a board that
  has tracks, arcs, vias or zones: without copper there is nothing to hold, and their distances are exact.
* ``lazy``: a ``DeferredRule`` whose ``every_n_of(state) > 1``, or one named in ``deferred_ids``, is not
  priced when ``evaluate(..., exact=False)``. Its cost is the value held from the last refresh; every
  ``every_n`` applies and on ``refresh_deferred`` it is recomputed by full evaluation and the difference is
  added to the soft cost as a logged refresh jump.
* ``shaping``: ``ShapingRule`` terms (below-limit gradients, never reported) are summed into ``shape``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import numpy as np

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import (
    BoundedRule,
    DeferredRule,
    Delta,
    LocalRule,
    Move,
    Rule,
    RuleContext,
    RuleState,
    ShapingRule,
    Tier,
    Violation,
    holds_routing,
)
from copperlint.rules.engine import ActiveRule, Score, active_rules, rule_context, score_violations
from copperlint.rules.registry import RuleSet
from copperlint.solver.allowed import allowances_of, with_allowances

SLOW_HARD_RULES = frozenset({"HARD-OUTLINE"})

__all__ = [
    "SLOW_HARD_RULES",
    "Eval",
    "Evaluator",
    "Finding",
    "HardFindings",
    "Jump",
    "Key",
    "Pose",
    "SolverDriftError",
    "fresh_rule",
]

Pose = tuple[int, int, int, int]
"""``(x, y, rot, side)``: board-local nm, millidegrees, 0 top / 1 bottom."""

Key = tuple[int, int, float]
"""Lint key ``(hard_count, hard_magnitude_nm, soft_cost)``."""


class SolverDriftError(RuntimeError):
    """The running score and a full evaluation disagree: a bug in a rule's delta or in the evaluator."""


@dataclass(frozen=True, slots=True)
class Eval:
    """Change of the score for one candidate move.

    ``by_rule`` lists ``(rule_id, hard_count, hard_magnitude, soft)`` for rules with a non-zero change.
    ``rejected`` is set when the caller forbade a HARD increase and the HARD rules showed one: the SOFT
    rules were then not evaluated and ``dsoft`` / ``dshape`` are 0.
    """

    dc: int
    dm: int
    dsoft: float
    dshape: float
    by_rule: tuple[tuple[str, int, int, float], ...] = ()
    rejected: bool = False
    exact: bool = True
    """False when deferred rules were left out of ``dsoft`` (their cost is refreshed later)."""
    pruned: bool = False
    """The move was refused from a lower bound of its SOFT change (``reject_above``): ``rejected`` is set too,
    and ``dsoft`` / ``dshape`` are 0."""

    @property
    def hard(self) -> tuple[int, int]:
        return (self.dc, self.dm)


@dataclass(frozen=True, slots=True)
class Jump:
    """A refresh of a deferred rule's cost: the difference to the held value."""

    rule: str
    delta: float


def fresh_rule(rule: Rule) -> Rule:
    """The rule instance to use in a loop. Rules keep no per-run state (the engine contract), so the
    registered instance is used as is."""
    return rule


class _Slot:
    """One running rule: its prepared state and, for deferred rules, the held cost."""

    __slots__ = ("act", "ctx", "every_n", "held", "kind", "rule", "shaping", "since_refresh", "state", "tier")

    def __init__(
        self, act: ActiveRule, rule: Rule, kind: str, state: RuleState, ctx: RuleContext, shaping: bool
    ) -> None:
        self.act = act
        self.rule = rule
        self.tier: Tier = rule.tier
        self.kind = kind  # "hard" | "soft" | "deferred"
        self.state = state
        self.ctx = ctx
        self.shaping = shaping
        self.every_n = 0
        self.held = 0.0
        self.since_refresh = 0

    def clone(self) -> _Slot:
        o = _Slot(self.act, self.rule, self.kind, self.state, self.ctx, self.shaping)
        o.every_n, o.held, o.since_refresh = self.every_n, self.held, self.since_refresh
        return o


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
        *,
        loop_only: bool = False,
        lazy: bool = False,
        shaping: bool = False,
        deferred_ids: Collection[str] = (),
    ) -> None:
        self.static = static
        self.routing = routing
        self.intent = intent
        self.fab = fab
        self.ruleset = ruleset
        self.facts: Mapping[str, Any] = dict(facts or {})
        self.loop_only = loop_only
        self.lazy = lazy
        self.track_shape = shaping
        self.deferred_ids = frozenset(deferred_ids)
        self.base = placement
        self.actives = tuple(active_rules(ruleset, intent, routing))
        self.on_jump: Callable[[Jump], None] | None = None
        self.applied = 0
        self.hard_count = 0
        self.hard_mag = 0
        self.soft = 0.0
        self.shape_sum = 0.0
        self.slots: list[_Slot] = []
        self.skipped: dict[str, str] = {}
        self.frozen_cost: list[str] = []
        self.x: list[int] = placement.x.tolist()
        self.y: list[int] = placement.y.tolist()
        self.rot: list[int] = placement.rot.tolist()
        self.side: list[int] = placement.side.tolist()
        self._pl: Placement | None = placement
        self._build()

    # ------------------------------------------------------------------ construction

    def _build(self) -> None:
        """(Re)build every rule state and the accumulators for the current poses."""
        placement = self.placement
        self.slots = []
        self.skipped = {}
        self.frozen_cost = []
        runs: dict[str, list[Violation]] = {}
        weights: dict[str, float] = {}
        r = self.routing
        copper = bool(r.tracks or r.arcs or r.vias or r.zones)
        allowances = allowances_of(self.static, self.intent, self.ruleset)
        for act in self.actives:
            rule = act.rule
            if act.status != "ran":
                self.skipped[rule.id] = act.reason or act.status
                continue
            if self.loop_only and (rule.needs or (copper and holds_routing(rule))):
                self.frozen_cost.append(rule.id)
                continue
            fresh = with_allowances(fresh_rule(rule), self.static, allowances)
            ctx = rule_context(act, self.fab, self.facts)
            vs = fresh.violations(self.static, placement, self.routing, self.intent, ctx)
            if ctx.not_applicable_reason is not None:
                self.skipped[rule.id] = ctx.not_applicable_reason
                continue  # the lint drops this rule's findings too
            state = fresh.prepare(
                self.static, placement, self.routing, self.intent, rule_context(act, self.fab, self.facts)
            )
            slot = _Slot(
                act,
                fresh,
                "hard" if rule.tier == "HARD" else "soft",
                state,
                ctx,
                self.track_shape and isinstance(fresh, ShapingRule),
            )
            if self.lazy and slot.kind == "soft":
                if isinstance(fresh, DeferredRule):
                    n = int(fresh.every_n_of(state))
                    if n > 1 or rule.id in self.deferred_ids:
                        slot.kind = "deferred"
                        slot.every_n = max(1, n)
                elif rule.id in self.deferred_ids:
                    slot.kind = "deferred"
                    slot.every_n = 50
            runs[rule.id] = vs
            if rule.tier == "SOFT":
                weights[rule.id] = act.weight
            self.slots.append(slot)
        score = score_violations(runs, weights)
        self.hard_count, self.hard_mag, self.soft = score.hard_count, score.hard_magnitude, score.soft
        for s in self.slots:
            if s.kind == "deferred":
                s.held = score_violations({s.rule.id: runs[s.rule.id]}, {s.rule.id: s.act.weight}).soft
        self.shape_sum = 0.0
        self._index()

    def _index(self) -> None:
        self._hard = tuple(s for s in self.slots if s.kind == "hard")
        self._tail = tuple(s for s in self.slots if s.kind != "hard" or s.shaping)
        self._by_id = {s.rule.id: s for s in self.slots}
        self._deferred = tuple(s for s in self.slots if s.kind == "deferred")
        self._bounded = frozenset(
            id(s) for s in self.slots if s.kind == "soft" and isinstance(s.rule, BoundedRule)
        )

    # ------------------------------------------------------------------ identity and poses

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(s.rule.id for s in self.slots)

    @property
    def weights(self) -> dict[str, float]:
        return {s.rule.id: s.act.weight for s in self.slots if s.tier == "SOFT"}

    @property
    def n(self) -> int:
        return len(self.x)

    @property
    def placement(self) -> Placement:
        """The current placement; the same object until the next ``apply`` / ``set_poses``."""
        if self._pl is None:
            self._pl = Placement(
                x=np.array(self.x, dtype=np.int64),
                y=np.array(self.y, dtype=np.int64),
                rot=np.array(self.rot, dtype=np.int64),
                side=np.array(self.side, dtype=np.int8),
                locked=self.base.locked,
                outline=self.base.outline,
            )
        return self._pl

    def current_placement(self) -> Placement:
        return self.placement

    def pose(self, row: int) -> Pose:
        return (self.x[row], self.y[row], self.rot[row], self.side[row])

    def snapshot(self) -> tuple[Pose, ...]:
        return tuple(self.pose(i) for i in range(self.n))

    def set_poses(self, poses: Sequence[Pose]) -> None:
        """Replace every pose and rebuild all rule states and accumulators (restoring an incumbent). The
        running shaping sum is kept."""
        self.x = [p[0] for p in poses]
        self.y = [p[1] for p in poses]
        self.rot = [p[2] for p in poses]
        self.side = [p[3] for p in poses]
        self._pl = None
        shape = self.shape_sum
        self._build()
        self.shape_sum = shape

    def fork(self) -> Evaluator:
        """An independent copy at the same state (rule states are immutable, so they are shared)."""
        other = Evaluator.__new__(Evaluator)
        other.__dict__.update(self.__dict__)
        other.slots = [s.clone() for s in self.slots]
        other.x, other.y, other.rot, other.side = list(self.x), list(self.y), list(self.rot), list(self.side)
        other.skipped = dict(self.skipped)
        other.frozen_cost = list(self.frozen_cost)
        other.on_jump = None
        other._index()
        return other

    # ------------------------------------------------------------------ score

    def score(self) -> Score:
        return Score(self.hard_count, self.hard_mag, self.soft)

    def key(self) -> Key:
        return (self.hard_count, self.hard_mag, self.soft)

    def shape(self) -> float:
        return self.shape_sum

    def param(self, rule_id: str, name: str, default: float) -> float:
        for act in self.actives:
            if act.rule.id == rule_id and name in act.params:
                v = act.params[name].value
                if isinstance(v, (int, float)):
                    return float(v)
        return default

    # ------------------------------------------------------------------ evaluation

    def evaluate(
        self,
        move: Move,
        *,
        forbid_hard_increase: bool = False,
        exact: bool = True,
        shaping: bool = True,
        reject_above: float | None = None,
    ) -> Eval:
        """Price ``move`` without applying it. HARD rules first; with ``forbid_hard_increase`` a HARD increase
        returns ``rejected`` before any SOFT rule is asked. With ``exact=False`` deferred rules are left
        out. With ``reject_above`` and no HARD change, the SOFT rules with a lower bound
        (``BoundedRule``) are priced last: when the other rules' terms plus the bounds already exceed
        ``reject_above`` the result is ``rejected`` and ``pruned`` and the bounded rules are not priced; else
        the result equals the one without ``reject_above``."""
        dc = dm = 0
        parts: list[tuple[str, int, int, float]] = []
        for s in self._hard:
            d = s.rule.delta_cost(s.state, move)
            dc += d.hard_count
            dm += d.hard_magnitude
            if d.hard_count or d.hard_magnitude:
                parts.append((s.rule.id, d.hard_count, d.hard_magnitude, 0.0))
        if forbid_hard_increase and (dc, dm) > (0, 0):
            return Eval(dc, dm, 0.0, 0.0, tuple(parts), rejected=True, exact=exact)
        if reject_above is not None and (dc, dm) == (0, 0) and self._bounded:
            return self._evaluate_bounded(move, parts, exact, shaping, reject_above)
        terms: list[float] = []
        shape = 0.0
        for s in self._tail:
            if s.kind == "hard":
                if shaping:
                    shape += cast(ShapingRule, s.rule).shaping(s.state, move)
                continue
            if s.kind == "deferred" and not exact:
                continue
            d = s.rule.delta_cost(s.state, move)
            if d.soft:
                terms.append(d.soft)
                parts.append((s.rule.id, 0, 0, d.soft))
            if s.shaping and shaping:
                shape += cast(ShapingRule, s.rule).shaping(s.state, move)
        return Eval(dc, dm, math.fsum(terms) if terms else 0.0, shape, tuple(parts), exact=exact)

    def _evaluate_bounded(
        self,
        move: Move,
        parts: list[tuple[str, int, int, float]],
        exact: bool,
        shaping: bool,
        reject_above: float,
    ) -> Eval:
        """The tail of ``evaluate`` with the bounded slots priced after the others (see ``evaluate``). The
        terms and shaping values are put together in tail order, so the result is that of the plain loop."""
        tail = self._tail
        got: list[tuple[float, float | None] | None] = [None] * len(tail)
        terms: list[float] = []

        def price(k: int) -> float:
            s = tail[k]
            soft = s.rule.delta_cost(s.state, move).soft
            sv = cast(ShapingRule, s.rule).shaping(s.state, move) if s.shaping and shaping else None
            got[k] = (soft, sv)
            return soft

        late: list[int] = []
        for k, s in enumerate(tail):
            if s.kind == "hard":
                if shaping:
                    got[k] = (0.0, cast(ShapingRule, s.rule).shaping(s.state, move))
                continue
            if s.kind == "deferred" and not exact:
                continue
            if id(s) in self._bounded:
                late.append(k)
                continue
            soft = price(k)
            if soft:
                terms.append(soft)
        bounds: list[float] = []
        for k in late:
            s = tail[k]
            b = cast(BoundedRule, s.rule).soft_lower_bound(s.state, move)
            if b is None:
                bounds = []
                break
            bounds.append(b)
        else:
            if math.fsum(terms + bounds) > reject_above:
                return Eval(0, 0, 0.0, 0.0, tuple(parts), rejected=True, exact=exact, pruned=True)
        for k in late:
            price(k)
        shape = 0.0
        out_terms: list[float] = []
        for k, s in enumerate(tail):
            g = got[k]
            if g is None:
                continue
            if g[0]:
                out_terms.append(g[0])
                parts.append((s.rule.id, 0, 0, g[0]))
            if g[1] is not None:
                shape += g[1]
        return Eval(0, 0, math.fsum(out_terms) if out_terms else 0.0, shape, tuple(parts), exact=exact)

    def delta(self, move: Move, *, tiers: Sequence[Tier] = ("HARD", "SOFT")) -> Delta:
        """Change of the lint key for ``move`` over the rules of ``tiers`` (no shaping)."""
        if "SOFT" in tiers and "HARD" in tiers:
            ev = self.evaluate(move, shaping=False)
            return Delta(ev.dc, ev.dm, ev.dsoft)
        dc = dm = 0
        terms: list[float] = []
        for s in self.slots:
            if s.tier in tiers:
                d = s.rule.delta_cost(s.state, move)
                dc += d.hard_count
                dm += d.hard_magnitude
                if d.soft:
                    terms.append(d.soft)
        return Delta(dc, dm, math.fsum(terms) if terms else 0.0)

    def hard_delta(self, move: Move) -> tuple[int, int]:
        """Change of ``(hard_count, hard_magnitude)`` for ``move``; the SOFT rules are not asked."""
        dc = dm = 0
        for s in self._hard:
            d = s.rule.delta_cost(s.state, move)
            dc += d.hard_count
            dm += d.hard_magnitude
        return dc, dm

    def rule_delta(self, rule_id: str, move: Move) -> Delta:
        s = self._by_id[rule_id]
        return s.rule.delta_cost(s.state, move)

    def apply(self, move: Move, ev: Eval | None = None) -> list[Jump]:
        """Make the move part of the state. Returns refresh jumps of deferred rules that came due."""
        if ev is None:
            ev = self.evaluate(move, shaping=self.track_shape)
        if ev.rejected:
            raise ValueError("cannot apply a rejected evaluation")
        per_rule = {r: soft for r, _, _, soft in ev.by_rule}
        for s in self.slots:
            s.state = s.rule.apply(s.state, move)
            if s.kind == "deferred":
                if ev.exact:
                    s.held += per_rule.get(s.rule.id, 0.0)
                s.since_refresh += 1
        for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
            self.x[r], self.y[r], self.rot[r], self.side[r] = x, y, rot, sd
        self._pl = None
        self.hard_count += ev.dc
        self.hard_mag += ev.dm
        self.soft += ev.dsoft
        self.shape_sum += ev.dshape
        self.applied += 1
        jumps: list[Jump] = []
        for s in self._deferred:
            if s.since_refresh >= s.every_n:
                jumps.append(self._refresh(s))
        return jumps

    # ------------------------------------------------------------------ deferred rules

    def _refresh(self, s: _Slot) -> Jump:
        placement = self.placement
        ctx = rule_context(s.act, self.fab, self.facts)
        vs = s.rule.violations(self.static, placement, self.routing, self.intent, ctx)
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
        return [self._refresh(s) for s in self._deferred]

    # ------------------------------------------------------------------ full evaluation

    def violations(self, *, tiers: Sequence[Tier] = ("HARD", "SOFT")) -> dict[str, list[Violation]]:
        """Violations of the current placement (nothing cached), by rule id."""
        placement = self.placement
        out: dict[str, list[Violation]] = {}
        for s in self.slots:
            if s.tier in tiers:
                ctx = rule_context(s.act, self.fab, self.facts)
                out[s.rule.id] = s.rule.violations(self.static, placement, self.routing, self.intent, ctx)
        return out

    def tagged_violations(self, tier: Tier | None = None) -> list[tuple[Rule, Violation]]:
        """Full evaluation as ``(rule, violation)`` pairs: rule order, then report order."""
        placement = self.placement
        out: list[tuple[Rule, Violation]] = []
        for s in self.slots:
            if tier is not None and s.tier != tier:
                continue
            ctx = rule_context(s.act, self.fab, self.facts)
            for v in s.rule.violations(self.static, placement, self.routing, self.intent, ctx):
                out.append((s.rule, v))
        return out

    def hard_violations(self) -> list[Violation]:
        """Violations of the HARD rules in the current placement, in rule then report order."""
        return [v for _, v in self.tagged_violations("HARD")]

    def full_score(self) -> Score:
        return score_violations(self.violations(), self.weights)

    def full_key(self) -> Key:
        s = self.full_score()
        return (s.hard_count, s.hard_magnitude, s.soft)

    def check_drift(self, stage: str) -> Key:
        """Raise ``SolverDriftError`` when the running key and the full key differ. Deferred rules are
        refreshed first (their held values are stale by design)."""
        self.refresh_deferred()
        full = self.full_key()
        hc, hm, soft = self.key()
        if (hc, hm) != (full[0], full[1]) or abs(soft - full[2]) > 1e-6 * max(1.0, abs(full[2])):
            raise SolverDriftError(f"after {stage}: running key {self.key()} != full key {full}")
        return full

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
        ids = [s.rule.id for s in self._hard]
        return tuple(sorted(ids, key=lambda i: (i in SLOW_HARD_RULES, i)))

    def context(self, rule_id: str) -> RuleContext | None:
        """The context a running rule gets (resolved parameters), None when the rule does not run."""
        s = self._by_id.get(rule_id)
        return s.ctx if s is not None else None

    def hard_states(self) -> tuple[tuple[Rule, RuleState], ...]:
        """``(rule, state)`` of every running HARD rule, in rule order; states are in step with the poses."""
        return tuple((s.rule, s.state) for s in self._hard)

    def rule_violations(self, rule_id: str) -> list[Violation]:
        """Full evaluation of one running rule for the current placement."""
        s = self._by_id[rule_id]
        ctx = rule_context(s.act, self.fab, self.facts)
        return s.rule.violations(self.static, self.placement, self.routing, self.intent, ctx)


Finding = tuple[str, tuple[str, ...], int | None]
"""One HARD violation as a search loop sees it: ``(rule id, ids, magnitude)``."""


def finding_key(f: Finding) -> tuple[str, tuple[str, ...], int]:
    return (f[0], f[1], -1 if f[2] is None else f[2])


class HardFindings:
    """The HARD violations of an evaluator's current placement, kept in step without a full evaluation.

    ``sync()`` looks for the rows whose pose changed since the last sync. A ``LocalRule`` is asked only for
    the findings of those rows (from the rule state the evaluator keeps), after the findings they decided are
    dropped; any other HARD rule is evaluated in full again. The findings always equal those of
    ``Evaluator.hard_violations()`` as a multiset (``check`` compares; a property test holds them equal over
    random moves). With ``verify`` every sync is checked against the full evaluation (debugging; slow)."""

    verify = False

    def __init__(self, ev: Evaluator) -> None:
        self.ev = ev
        self._poses: list[Pose] | None = None
        self._next = 0
        self._entries: dict[int, Finding] = {}
        self._decided: dict[int, tuple[int, ...]] = {}
        """Entry -> deciding rows (local rules only)."""
        self._by_decider: dict[int, set[int]] = {}
        self._by_member: dict[int, set[int]] = {}
        """Row named by the entry's ids (through ``static.index``) -> entries."""
        self._whole: dict[str, list[int]] = {}
        """Entries of the rules evaluated in full, by rule id."""
        self._members: dict[int, tuple[int | None, ...]] = {}

    def __len__(self) -> int:
        self.sync()
        return len(self._entries)

    def _add(
        self, rule_id: str, ids: tuple[str, ...], magnitude: int | None, rows: tuple[int, ...] | None
    ) -> int:
        e = self._next
        self._next += 1
        self._entries[e] = (rule_id, ids, magnitude)
        index = self.ev.static.index
        members = tuple(index.get(k) for k in ids)
        self._members[e] = members
        for m in set(members):
            if m is not None:
                self._by_member.setdefault(m, set()).add(e)
        if rows is None:
            self._whole.setdefault(rule_id, []).append(e)
        else:
            self._decided[e] = rows
            for r in set(rows):
                self._by_decider.setdefault(r, set()).add(e)
        return e

    def _drop(self, e: int) -> None:
        del self._entries[e]
        for m in set(self._members.pop(e)):
            if m is not None:
                s = self._by_member[m]
                s.discard(e)
                if not s:
                    del self._by_member[m]
        rows = self._decided.pop(e, None)
        for r in set(rows or ()):
            s = self._by_decider[r]
            s.discard(e)
            if not s:
                del self._by_decider[r]

    def sync(self) -> None:
        ev = self.ev
        poses = [ev.pose(i) for i in range(ev.n)]
        if self._poses is None:
            moved: list[int] = list(range(ev.n))
        else:
            old = self._poses
            moved = [i for i in range(ev.n) if poses[i] != old[i]]
            if not moved:
                return
        self._poses = poses
        for e in sorted({e for r in moved for e in self._by_decider.get(r, ())}):
            self._drop(e)
        placement = ev.placement
        for rule, state in ev.hard_states():
            if isinstance(rule, LocalRule):
                for f in rule.row_findings(state, placement, moved):
                    self._add(rule.id, f.ids, f.magnitude, f.rows)
            else:
                for e in self._whole.pop(rule.id, []):
                    self._drop(e)
                for v in ev.rule_violations(rule.id):
                    self._add(rule.id, v.ids, v.magnitude, None)
        if self.verify:
            self._compare(ev.hard_violations())

    def findings(self) -> list[Finding]:
        """Every current HARD finding (entry order)."""
        self.sync()
        return list(self._entries.values())

    def involving(self, row: int) -> list[tuple[Finding, tuple[int | None, ...]]]:
        """Findings whose ids name ``row``, each with the rows its ids name (``None``: not on the board)."""
        self.sync()
        return [(self._entries[e], self._members[e]) for e in sorted(self._by_member.get(row, ()))]

    def check(self, full: Sequence[Violation] | None = None) -> None:
        """Raise ``SolverDriftError`` unless the findings equal the full evaluation (``full``: its result,
        when the caller has it already)."""
        self.sync()
        self._compare(self.ev.hard_violations() if full is None else full)

    def _compare(self, vs: Sequence[Violation]) -> None:
        want = sorted(finding_key((v.rule, v.ids, v.magnitude)) for v in vs)
        have = sorted(finding_key(f) for f in self._entries.values())
        if want != have:
            raise SolverDriftError(
                f"HARD findings out of step with the full evaluation: {len(have)} kept, {len(want)} found"
            )
