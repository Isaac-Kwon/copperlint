"""Rule parameter overrides: where a run's parameter values come from, and how they are checked.

Order of precedence for every parameter of a rule, lowest first:

1. the rule's declared default (``Param.default``);
2. the intent: ``rules.<RULE-ID>.params.<name>`` of an entry with ``status: approved``;
3. the ruleset: ``RuleSet.param_overrides`` (the command line's ``--param RULE.name=value``).

Rules read the value actually used from their context (``ctx.param``); the report prints it with its
source. A bad value in the intent is listed as an unknown and the default stays in force; a bad value in
the ruleset raises ``ParamError``, because it is a mistake of whoever started the run.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

from copperlint.rules.base import Param, ParamValue, Rule, Unknown

Origin = Literal["default", "intent", "ruleset"]
ParamOverrides = Mapping[str, Mapping[str, ParamValue]]
"""Rule id to parameter name to value."""

INTENT_KEY: Final = "rules"
_REAL_UNITS: Final = frozenset({"mm", "mm2", "ratio", "deg"})
"""Parameters in these units take fractions even when their default is a whole number."""


class ParamError(ValueError):
    """A parameter override names no rule or parameter, or its value is not valid."""


@dataclass(frozen=True, slots=True)
class ResolvedParam:
    value: ParamValue
    source: str
    origin: Origin


def check_value(rule_id: str, name: str, param: Param, raw: object) -> ParamValue:
    """``raw`` as a value of ``param``; ``ParamError`` when it does not fit."""
    where = f"{rule_id}.{name}"
    if isinstance(param.default, bool):
        if not isinstance(raw, bool):
            raise ParamError(f"{where}: expected true or false, got {raw!r}")
        return raw
    if isinstance(param.default, str):
        if not isinstance(raw, str):
            raise ParamError(f"{where}: expected a string, got {raw!r}")
        if param.choices is not None and raw not in param.choices:
            raise ParamError(f"{where}: {raw!r} is not one of {', '.join(param.choices)}")
        return raw
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ParamError(f"{where}: expected a number, got {raw!r}")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ParamError(f"{where}: value must be finite")
    if param.minimum is not None and raw < param.minimum:
        raise ParamError(f"{where}: {raw!r} is below the minimum {param.minimum:g}")
    if isinstance(param.default, int) and param.unit not in _REAL_UNITS:
        if raw != int(raw):
            raise ParamError(f"{where}: expected a whole number, got {raw!r}")
        return int(raw)
    return raw


def parse_param_overrides(items: Sequence[str], rules: Sequence[Rule]) -> dict[str, dict[str, ParamValue]]:
    """Parse ``RULE-ID.name=value`` strings (the command line form) into an override table.

    Numbers are read for numeric parameters, the text as is for string parameters. A repeated
    parameter keeps its last value.
    """
    by_id = {r.id: r for r in rules}
    out: dict[str, dict[str, ParamValue]] = {}
    for item in items:
        left, eq, text = item.partition("=")
        rule_id, dot, name = left.partition(".")
        if not eq or not dot or not rule_id or not name:
            raise ParamError(f"bad parameter override {item!r}; expected RULE-ID.name=value")
        rule = by_id.get(rule_id)
        if rule is None:
            raise ParamError(f"{item!r}: unknown rule {rule_id!r}")
        param = rule.params.get(name)
        if param is None:
            raise ParamError(f"{item!r}: rule {rule_id} has no parameter {name!r}")
        raw: object = text
        if isinstance(param.default, bool):
            raw = {"true": True, "false": False}.get(text.lower(), text)
        elif not isinstance(param.default, str):
            try:
                raw = int(text) if text.lstrip("+-").isdigit() else float(text)
            except ValueError:
                raise ParamError(f"{item!r}: {text!r} is not a number") from None
        out.setdefault(rule_id, {})[name] = check_value(rule_id, name, param, raw)
    return out


def validate_overrides(overrides: ParamOverrides, rules: Sequence[Rule]) -> None:
    """Check a ruleset's override table against the rules it will run; raises ``ParamError``."""
    by_id = {r.id: r for r in rules}
    for rule_id in sorted(overrides):
        rule = by_id.get(rule_id)
        if rule is None:
            raise ParamError(f"parameter override for unknown rule {rule_id!r}")
        for name in sorted(overrides[rule_id]):
            param = rule.params.get(name)
            if param is None:
                raise ParamError(f"rule {rule_id} has no parameter {name!r}")
            check_value(rule_id, name, param, overrides[rule_id][name])


def overrides_tag(overrides: ParamOverrides) -> str:
    """A short stable text of an override table, for the state hash; empty when there are none."""
    parts = [f"{r}.{n}={overrides[r][n]!r}" for r in sorted(overrides) for n in sorted(overrides[r])]
    return ";".join(parts)


def _mapping(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _intent_params(intent: Mapping[str, Any], rule_id: str) -> Mapping[str, Any]:
    entry = _mapping(_mapping(intent.get(INTENT_KEY)).get(rule_id))
    if entry.get("status") != "approved":
        return {}
    return _mapping(entry.get("params"))


def resolve_params(
    rule: Rule, intent: Mapping[str, Any], overrides: ParamOverrides
) -> tuple[dict[str, ResolvedParam], list[Unknown]]:
    """The value of every declared parameter of ``rule`` with its source, and the intent entries that
    could not be used (unknown name, wrong type), listed instead of applied."""
    resolved: dict[str, ResolvedParam] = {
        name: ResolvedParam(p.default, p.source, "default") for name, p in rule.params.items()
    }
    issues: list[Unknown] = []
    from_intent = _intent_params(intent, rule.id)
    prov = _mapping(_mapping(_mapping(intent.get(INTENT_KEY)).get(rule.id)).get("provenance")).get("source")
    via = f" ({prov})" if isinstance(prov, str) and prov else ""
    for name in sorted(from_intent):
        param = rule.params.get(name)
        if param is None:
            issues.append(Unknown("param", f"{rule.id}: intent sets unknown parameter {name!r}"))
            continue
        try:
            value = check_value(rule.id, name, param, from_intent[name])
        except ParamError as exc:
            issues.append(Unknown("param", f"intent override ignored: {exc}"))
            continue
        resolved[name] = ResolvedParam(value, f"intent rules.{rule.id}.params.{name}{via}", "intent")
    for name, raw in sorted(overrides.get(rule.id, {}).items()):
        param = rule.params.get(name)
        if param is None:
            raise ParamError(f"rule {rule.id} has no parameter {name!r}")
        resolved[name] = ResolvedParam(
            check_value(rule.id, name, param, raw), f"ruleset override {rule.id}.{name}", "ruleset"
        )
    return resolved, issues
