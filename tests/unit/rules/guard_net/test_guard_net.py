from __future__ import annotations

from typing import Any

from prox_support import MM, Board, build, facts, pad, part

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.guard_net import GuardNet
from copperlint.rules.registry import REGISTRY

RULE = GuardNet()


def guards(**extra: Any) -> dict[str, Any]:
    e = {"id": "G1", "guarded": ["HZ"], "guard": "GRD", "drive": "driven", "drivers": ["U1.3"],
         "status": "approved", "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"guards": [e]}


def board(driver_net: str = "GRD") -> Board:
    u = part(1, "U1", [pad("1", "HZ"), pad("2", "GND"), pad("3", driver_net)])
    r = part(2, "R1", [pad("1", "GRD"), pad("2", "GND")])
    return build([(u, (0, 0, 0, 0)), (r, (4 * MM, 0, 0, 0))])


KINDS = {"HZ": "signal", "GRD": "signal", "GND": "ground", "VCC": "power"}


def run(
    b: Board, intent: dict[str, Any], kinds: dict[str, str] | None = None
) -> tuple[list[Any], RuleContext]:
    c = RuleContext(RULE.id, 3.0, {}, facts=facts(nets=kinds or KINDS))
    return RULE.violations(b.static, b.placement, b.routing, intent, c), c


def got(vs: list[Any]) -> set[str]:
    return {str(v.extra["check"]) for v in vs}


def test_registered() -> None:
    assert REGISTRY.get("GUARD-NET").needs == frozenset()


def test_a_driven_guard_with_its_driver_is_clean() -> None:
    vs, c = run(board(), guards())
    assert vs == [] and c.not_applicable_reason is None


def test_driver_pin_not_on_the_guard_net() -> None:
    vs, _ = run(board("HZ"), guards())
    assert got(vs) == {"driver_off_net"} and vs[0].extra["pin"] == "U1.3" and vs[0].cost == 1.0


def test_guard_on_a_rail_or_the_guarded_net() -> None:
    assert "on_rail" in got(run(board(), guards(), {**KINDS, "GRD": "ground"})[0])
    assert "on_rail" in got(run(board(), guards(), {**KINDS, "GRD": "power"})[0])
    assert "same_net" in got(run(board(), guards(guarded=["HZ", "GRD"]))[0])


def test_ground_guard_must_be_ground() -> None:
    intent = guards(drive="ground")
    assert got(run(board(), intent)[0]) == {"not_ground"}
    assert run(board(), intent, {**KINDS, "GRD": "ground"})[0] == []


def test_missing_inputs_are_unknowns_not_findings() -> None:
    intent = guards()
    del intent["guards"][0]["drive"]
    vs, c = run(board(), intent)
    assert vs == [] and [u.kind for u in c.unknowns] == ["GUARD-NET:drive_required"]
    intent = guards()
    del intent["guards"][0]["drivers"]
    vs, c = run(board(), intent)
    assert vs == [] and c.unknowns[0].kind == "GUARD-NET:drivers_required"


def test_not_applicable_without_a_guard_entry() -> None:
    assert run(board(), {})[1].not_applicable_reason is not None


def test_driver_reaching_the_guard_through_one_series_resistor_is_on_the_net() -> None:
    u = part(1, "U1", [pad("1", "HZ"), pad("2", "GND"), pad("3", "DRV")])
    r = part(2, "R1", [pad("1", "DRV"), pad("2", "GRD")])
    b = build([(u, (0, 0, 0, 0)), (r, (4 * MM, 0, 0, 0))])
    assert run(b, guards())[0] == []
    # a capacitor between the nets is no series resistor
    c = part(2, "C1", [pad("1", "DRV"), pad("2", "GRD")])
    b = build([(u, (0, 0, 0, 0)), (c, (4 * MM, 0, 0, 0))])
    assert got(run(b, guards())[0]) == {"driver_off_net"}
