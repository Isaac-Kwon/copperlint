"""The limit API: precedence, strictest-wins, key checks (layering acceptance items)."""

from __future__ import annotations

from typing import Any

import pytest
from limits_support import SynRule, board, board_params_entry, context, lim, limit_entry

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.rules.base import RuleContext
from copperlint.rules.engine import active_rules, rule_context
from copperlint.rules.params import (
    ParamError,
    net_key,
    parse_param_overrides,
    part_key,
    pin_key,
    resolve_params,
)
from copperlint.rules.registry import REGISTRY

B = board()
RULE = SynRule()
U1, C1 = B.fp("U1"), B.fp("C1")
PART_U1 = part_key(U1)
PIN_U1_1 = pin_key(U1, 0)


def test_limit_for_without_keys_equals_param_on_every_rule() -> None:
    from copperlint.pipeline import default_ruleset

    rs = default_ruleset()
    intent = {
        "rules": {
            "PROX-DECAP": board_params_entry(max_distance_mm=2.5),
            "HARD-ANCHOR": board_params_entry(tolerance_mm=0.2),
        }
    }
    seen: set[str] = set()
    for doc in ({}, intent):
        from copperlint.core.model import Routing

        for act in active_rules(rs, doc, Routing()):
            ctx = rule_context(act, {})
            for name in act.rule.params:
                got = ctx.limit_for(name, act.rule.params)
                assert got.value == ctx.param(name, act.rule.params)
                want = act.params[name].origin
                assert got.layer == want, (act.rule.id, name)
                seen.add(got.layer)
    assert {"default", "board"} <= seen


def test_precedence_instance_board_ruleset_default() -> None:
    entry = limit_entry("L1", "max_mm", 2.5, {"part": "U1"})
    proposed = limit_entry("L2", "max_mm", 1.0, {"part": "U1"}, status="proposed")
    base = {"rules": {"SYN-LIM": board_params_entry(max_mm=3.0)}}
    rs = {"SYN-LIM": {"max_mm": 3.5}}
    keys = (PART_U1,)

    def go(intent: Any, ruleset: Any) -> tuple[object, str]:
        got = lim(context(RULE, B, intent, ruleset), RULE, keys)
        return got.value, got.layer

    assert go({**base, "limits": [entry, proposed]}, rs) == (2.5, "instance")
    assert go(base, rs) == (3.0, "board")
    assert go({}, rs) == (3.5, "ruleset")
    assert go({}, None) == (4.0, "default")
    assert go({"limits": [proposed]}, None) == (4.0, "default")  # a proposed entry never applies
    got = lim(context(RULE, B, {**base, "limits": [entry]}), RULE, keys)
    assert (got.entry, got.key, got.keys, got.cited) == ("limits/L1", PART_U1, keys, False)
    assert lim(context(RULE, B, base), RULE).entry == "rules/SYN-LIM"


@pytest.mark.parametrize(
    ("stricter", "keys_order", "want"),
    [
        ("lower", "part-pin", (1.5, "pin")),
        ("higher", "part-pin", (2.0, "part")),
        (None, "part-pin", (2.0, "part")),
        (None, "pin-part", (1.5, "pin")),
    ],
)
def test_strictest_wins_else_first_key(
    stricter: str | None, keys_order: str, want: tuple[float, str]
) -> None:
    rule = SynRule(stricter)
    entries = [
        limit_entry("A", "max_mm", 2.0, {"part": "U1"}),
        limit_entry("B", "max_mm", 1.5, {"pin": "U1.1"}),
    ]
    keys = (PART_U1, PIN_U1_1) if keys_order == "part-pin" else (PIN_U1_1, PART_U1)
    for order in (entries, entries[::-1]):  # the order of the entries changes nothing
        got = lim(context(rule, B, {"limits": order}), rule, keys)
        assert (got.value, got.key.kind if got.key else None) == want


def test_an_instance_value_may_loosen() -> None:
    got = lim(
        context(RULE, B, {"limits": [limit_entry("A", "max_mm", 6.0, {"part": "U1"})]}), RULE, (PART_U1,)
    )
    assert (got.value, got.layer) == (6.0, "instance")


def test_key_kind_the_param_does_not_declare_raises() -> None:
    ctx = context(RULE, B, {})
    with pytest.raises(ValueError, match="instance key"):
        ctx.limit_for("max_mm", RULE.params, (net_key("GND"),))
    with pytest.raises(ValueError, match="instance key"):
        ctx.limit_for("board_only", RULE.params, (PART_U1,))


def test_board_level_value_for_an_instance_only_param() -> None:
    with pytest.raises(ParamError, match="per instance"):
        resolve_params(RULE, {}, {"SYN-LIM": {"exempt": True}})  # type: ignore[arg-type]
    with pytest.raises(ParamError, match="per instance"):
        parse_param_overrides(["SYN-LIM.exempt=true"], [RULE])  # type: ignore[list-item]
    intent = {"rules": {"SYN-LIM": board_params_entry(exempt=True)}}
    resolved, issues = resolve_params(RULE, intent, {})  # type: ignore[arg-type]
    assert resolved["exempt"].origin == "default" and resolved["exempt"].value is False
    assert [i.kind for i in issues] == ["param"] and "instance-only" in issues[0].detail


def test_approved_intent_beats_the_command_line() -> None:
    rule = REGISTRY.get("PROX-DECAP")
    intent = {"rules": {"PROX-DECAP": board_params_entry(max_distance_mm=3.0)}}
    (cli,) = [parse_param_overrides(["PROX-DECAP.max_distance_mm=5"], [rule])]
    resolved, issues = resolve_params(rule, intent, cli)
    assert issues == []
    got = resolved["max_distance_mm"]
    assert (got.value, got.origin, got.entry) == (3.0, "board", "rules/PROX-DECAP")
    only, _ = resolve_params(rule, {}, cli)
    assert (only["max_distance_mm"].value, only["max_distance_mm"].origin) == (5, "ruleset")


def test_a_context_built_by_hand_still_answers() -> None:
    ctx = RuleContext("SYN-LIM", 1.0, {}, params={"max_mm": 3.0})
    got = ctx.limit_for("max_mm", RULE.params, (PART_U1,))
    assert (got.value, got.layer) == (3.0, "ruleset")
    assert RuleContext("SYN-LIM", 1.0, {}).limit_for("max_mm", RULE.params).layer == "default"
