"""A small board and a synthetic rule for the limit-API tests (importable by name, see conftest)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from prox_support import Board, build, pad, part

from copperlint.rules.base import InstanceKey, Limit, Param, RuleContext
from copperlint.rules.params import build_override_index, resolve_params


class SynRule:
    """Not registered: a rule with one parameter per kind of declaration."""

    id = "SYN-LIM"
    tier = "SOFT"
    version = 1
    needs: frozenset[str] = frozenset()
    default_priority = None

    def __init__(self, stricter: str | None = "lower") -> None:
        self.params: Mapping[str, Param] = {
            "max_mm": Param(
                4.0,
                "mm",
                "test",
                keys=frozenset({"pin", "part"}),
                stricter=stricter,  # type: ignore[arg-type]
            ),
            "exempt": Param(False, "none", "test", keys=frozenset({"part"}), board=False),
            "board_only": Param(1.0, "mm", "test"),
        }


def board() -> Board:
    """U1 (pads 1-3 function VIN, pad 4 function GND), C1, and a second U1-less part C2."""
    u1 = part(
        1,
        "U1",
        [
            pad("1", "+3V3", function="VIN"),
            pad("2", "+3V3", function="VIN"),
            pad("3", "+3V3", function="VIN"),
            pad("4", "GND", function="GND"),
        ],
    )
    c1 = part(2, "C1", [pad("1", "+3V3"), pad("2", "GND")])
    c2 = part(3, "C2", [pad("1", "+3V3"), pad("2", "GND")])
    return build([(u1, (0, 0, 0, 0)), (c1, (3_000_000, 0, 0, 0)), (c2, (9_000_000, 0, 0, 0))])


def limit_entry(
    entry_id: str,
    param: str,
    value: object,
    on: Mapping[str, Any],
    status: str = "approved",
    rule: str = "SYN-LIM",
) -> dict[str, Any]:
    return {
        "id": entry_id,
        "rule": rule,
        "param": param,
        "value": value,
        "on": dict(on),
        "provenance": {"by": "human"},
        "status": status,
    }


def board_params_entry(**params: Any) -> dict[str, Any]:
    return {"provenance": {"by": "human"}, "status": "approved", "params": params}


def context(
    rule: SynRule,
    b: Board,
    intent: Mapping[str, Any],
    ruleset: Mapping[str, Mapping[str, Any]] | None = None,
) -> RuleContext:
    resolved, _ = resolve_params(rule, intent, ruleset or {})  # type: ignore[arg-type]
    index = build_override_index(b.static, intent, [rule])  # type: ignore[list-item]
    return RuleContext(
        rule.id,
        1.0,
        {},
        params={k: v.value for k, v in resolved.items()},
        overrides=index,
        board_params=resolved,
    )


def lim(ctx: RuleContext, rule: SynRule, keys: Sequence[InstanceKey] = ()) -> Limit:
    return ctx.limit_for("max_mm", rule.params, keys)


def source(v: Any) -> dict[str, Any]:
    """The report's ``limit_source`` of a violation, as the engine writes it; the violation must carry one."""
    from copperlint.rules.engine import _limit_source  # pyright: ignore[reportPrivateUsage]

    assert v.limit_ref is not None
    return _limit_source(v.limit_ref)
