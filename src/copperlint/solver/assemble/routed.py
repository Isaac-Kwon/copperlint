"""The HARD rules the placer loop leaves out because they need routing (``needs`` or ``holds_routing``, e.g.
VIA-IN-PAD): the full lint, and so the commit gate, counts them. The assembly steps add them to every key
and count they compare, the same way everywhere: ``with_routed`` for a score key, ``new_findings`` for the
findings a step adds (per rule and parts, as the loop's kept findings are)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Violation, holds_routing
from copperlint.rules.engine import ActiveRule, active_rules, rule_context
from copperlint.rules.registry import RuleSet
from copperlint.solver.allowed import allowances_of
from copperlint.solver.evaluate import Evaluator, Key

FindingKey = tuple[str, tuple[str, ...]]
"""A finding per rule and parts (its magnitude and discriminator aside)."""


def _routed(act: ActiveRule) -> bool:
    rule = act.rule
    return act.status == "ran" and rule.tier == "HARD" and bool(rule.needs or holds_routing(rule))


def _run(
    acts: Iterable[ActiveRule],
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    ruleset: RuleSet,
) -> list[Violation]:
    allowances = allowances_of(static, intent, ruleset)
    out: list[Violation] = []
    for act in acts:
        ctx = rule_context(act, fab, facts)
        vs = act.rule.violations(static, placement, routing, intent, ctx)
        if ctx.not_applicable_reason is None:  # the lint drops a not-applicable rule's findings too
            out.extend(allowances.split(vs)[0] if act.rule.tier == "HARD" else vs)
    return out


def routed_hard(ev: Evaluator) -> list[Violation]:
    """Findings of the routed HARD rules the evaluator's loop leaves out, at its current poses (none when the
    evaluator runs every rule itself)."""
    left_out = set(ev.frozen_cost)
    acts = [a for a in ev.actives if a.rule.id in left_out and _routed(a)]
    return _run(acts, ev.static, ev.placement, ev.routing, ev.intent, ev.fab, ev.facts, ev.ruleset)


def routed_hard_at(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
) -> list[Violation]:
    """``routed_hard`` of a placement without building an evaluator: only those rules run."""
    acts = [a for a in active_rules(ruleset, intent, routing) if _routed(a)]
    return _run(acts, static, placement, routing, intent, fab, facts, ruleset)


def with_routed(key: Key, routed: Sequence[Violation]) -> Key:
    """The loop's score key with the routed HARD findings added (count and magnitude), as the lint scores."""
    return (key[0] + len(routed), key[1] + sum(v.magnitude or 0 for v in routed), key[2])


def routed_key(routed: Sequence[Violation]) -> tuple[int, int]:
    """Count and total magnitude of routed HARD findings; compared as a tuple, a rise in either is worse."""
    return len(routed), sum(v.magnitude or 0 for v in routed)


def finding_counts(findings: Iterable[tuple[str, tuple[str, ...]]]) -> dict[FindingKey, int]:
    """How many findings there are per rule and parts."""
    out: dict[FindingKey, int] = {}
    for rule, ids in findings:
        k = (rule, tuple(ids))
        out[k] = out.get(k, 0) + 1
    return out


def violation_keys(vs: Iterable[Violation]) -> list[FindingKey]:
    return [(v.rule, tuple(v.ids)) for v in vs]


def new_findings(after: Mapping[FindingKey, int], before: Mapping[FindingKey, int]) -> int:
    """Findings of ``after`` that were not there before, per rule and parts (a finding whose magnitude
    changed is not new)."""
    return sum(max(0, n - before.get(k, 0)) for k, n in after.items())
