"""ESD-CAP: protection part capacitance against the line budget, from part data or a stated limit."""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import Any

import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec
from soft_board_builder import run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.esd_cap import EsdCap, parse_pf
from copperlint.rules.registry import REGISTRY

RULE = EsdCap()
PROV = {"by": "human"}
TVS = {"lib_id": "Diode:PESD5V0S1BL", "value": "PESD5V0S1BL", "role": "diode"}


def board(fields: tuple[tuple[str, str], ...] = (("Cap_pF", "3.0"),)) -> tuple[Any, Any, Any, dict[str, Any]]:
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "DP"), PadSpec("2", (0, 5), "GND")], at=(0, 0)),
            PartSpec("D1", [PadSpec("1", (0, 0), "DP"), PadSpec("2", (0, 1), "GND")], at=(3, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "DP")], at=(8, 0)),
        ]
    )
    static, pl, routing = spec.build()
    d1 = next(i for i, f in enumerate(static.footprints) if f.ref == "D1")
    fps = list(static.footprints)
    fps[d1] = dataclasses.replace(fps[d1], fields=fields)
    static = dataclasses.replace(static, footprints=tuple(fps))
    comps = {fps[d1].key: TVS}
    facts = simple_facts(static, comps)
    j1 = next(f for f in fps if f.ref == "J1")
    facts["connectors"] = [{"component": {"id": j1.key, "ref": "J1"}}]
    return static, pl, routing, facts


def budget(value: float, on: dict[str, str] | None = None, param: str = "max_cap_pf") -> dict[str, Any]:
    return {
        "limits": [
            {
                "id": "L1", "rule": "ESD-CAP", "param": param, "value": value,
                "on": on or {"net": "DP"}, "provenance": PROV, "status": "approved",
            }
        ]
    }  # fmt: skip


def lint(fields: tuple[tuple[str, str], ...] = (("Cap_pF", "3.0"),), intent: Any = None, params: Any = None):
    static, pl, routing, facts = board(fields)
    return run(RULE, static, pl, routing, intent=intent, facts=facts, params=params)


def test_registered_and_catalogued() -> None:
    assert "ESD-CAP" in REGISTRY and RULE.holds_routing is False


def test_no_budget_is_not_applicable() -> None:
    vs, ctx = lint()
    assert vs == [] and ctx.not_applicable_reason is not None


@pytest.mark.parametrize(
    ("cap", "limit", "fires"),
    [
        ("3.0", 3.0, False),
        ("3.001", 3.0, True),
        ("2.999", 3.0, False),
        ("0.5", 0.25, True),
        ("0.25", 0.25, False),
    ],
)
def test_limit_is_strict_and_exact(cap: str, limit: float, fires: bool) -> None:
    vs, _ = lint((("Cap_pF", cap),), budget(limit))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert v.refs == ("D1",) and v.nets == ("DP",) and v.extra["budget_pf"] == limit
        assert v.cost == pytest.approx(float(Decimal(cap)) / limit - 1.0)
        assert "D1" in RULE.hint(v) and RULE.fix_actions(v) == []
        assert v.limit_ref is not None and v.limit_ref.layer == "instance"


def test_stated_part_capacitance_overrides_the_field() -> None:
    both = {
        "limits": [
            *budget(1.0)["limits"],
            {**budget(5.0, {"part": "D1"}, "part_cap_pf")["limits"][0], "id": "L2"},
        ]
    }
    vs, _ = lint((("Cap_pF", "0.2"),), both)
    assert len(vs) == 1 and vs[0].extra["cap_pf"] == 5.0 and vs[0].extra["cap_source"].startswith("limit")
    vs, _ = lint((("Cap_pF", "0.2"),), budget(1.0))
    assert vs == []


def test_missing_capacitance_is_unknown_not_a_pass() -> None:
    vs, ctx = lint((), budget(1.0))
    assert vs == [] and any(u.kind == "ESD-CAP:no_capacitance" for u in ctx.unknowns)


@pytest.mark.parametrize(
    ("text", "name", "pf"),
    [
        ("0.5", "Cap_pF", "0.5"),
        ("0,5", "Cap_pF", "0.5"),
        ("500fF", "Capacitance", "0.5"),
        ("3.5pF", "Capacitance", "3.5"),
        ("0.001nF", "Capacitance", "1"),
        ("3.5", "Capacitance", None),
        ("n/a", "Cap_pF", None),
    ],
)
def test_field_parsing(text: str, name: str, pf: str | None) -> None:
    got = parse_pf(text, name)
    assert (got is None) if pf is None else got == Decimal(pf)


def test_budget_on_a_ground_pad_does_not_count_and_other_nets_are_not_judged() -> None:
    vs, ctx = lint((("Cap_pF", "9"),), budget(1.0, {"net": "GND"}))
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, _ = lint((("Cap_pF", "9"),), budget(1.0, {"net": "OTHER"}))
    assert vs == []


def test_board_level_budget_applies_to_every_signal_pad() -> None:
    vs, _ = lint((("Cap_pF", "4"),), params={"max_cap_pf": 3.0})
    assert len(vs) == 1 and vs[0].limit_ref is not None and vs[0].limit_ref.layer == "ruleset"


def test_deterministic_and_position_independent() -> None:
    a, _ = lint((("Cap_pF", "4"),), budget(3.0))
    b, _ = lint((("Cap_pF", "4"),), budget(3.0))
    assert a == b


def test_renaming_the_part_keeps_the_classification() -> None:
    static, pl, routing, facts = board((("Cap_pF", "4"),))
    renamed = dataclasses.replace(
        static,
        footprints=tuple(dataclasses.replace(f, ref=f"Q{i}") for i, f in enumerate(static.footprints)),
    )
    a, _ = run(RULE, static, pl, routing, intent=budget(3.0), facts=facts)
    b, _ = run(RULE, renamed, pl, routing, intent=budget(3.0), facts=facts)
    assert [(v.measured, v.cost) for v in a] == [(v.measured, v.cost) for v in b] and len(a) == 1
