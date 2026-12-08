"""ESD-RETURN: ground via distance and count at a protection part, distance to the connector ground."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, via, zone
from soft_board_builder import run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import PadKind
from copperlint.rules.builtin.esd_return import EsdReturn
from copperlint.rules.registry import REGISTRY

RULE = EsdReturn()
TVS = {"lib_id": "Diode:PESD5V0S1BL", "value": "PESD5V0S1BL", "role": "diode"}


def board(
    vias: list[Any], d1_at: float = 3.0, *, gnd_tht: bool = False
) -> tuple[Any, Any, Any, dict[str, Any]]:
    gp = PadSpec("2", (0, 1), "GND", kind=PadKind.THT, drill=0.3) if gnd_tht else PadSpec("2", (0, 1), "GND")
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "DP"), PadSpec("2", (0, 5), "GND")], at=(0, 0)),
            PartSpec("D1", [PadSpec("1", (0, 0), "DP"), gp], at=(d1_at, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "DP")], at=(20, 0)),
        ],
        vias=vias,
    )
    static, pl, routing = spec.build()
    d1 = next(f for f in static.footprints if f.ref == "D1")
    j1 = next(f for f in static.footprints if f.ref == "J1")
    facts = simple_facts(static, {d1.key: TVS})
    facts["connectors"] = [{"component": {"id": j1.key, "ref": "J1"}}]
    return static, pl, routing, facts


def lint(vias: list[Any], d1_at: float = 3.0, params: Any = None, **kw: Any):
    static, pl, routing, facts = board(vias, d1_at, **kw)
    return run(RULE, static, pl, routing, facts=facts, params=params)


def checks(vs: list[Any]) -> set[str]:
    return {v.extra["check"] for v in vs}


def test_registered_routing_only() -> None:
    assert "ESD-RETURN" in REGISTRY and RULE.holds_routing


@pytest.mark.parametrize(("dx", "fires"), [(1.0, False), (1.001, True), (0.5, False)])
def test_via_distance_limit_is_exact(dx: float, fires: bool) -> None:
    # D1 ground pad centre is at (3, 1); a second via 1.5 mm away keeps the count satisfied
    vs, _ = lint([via(3 + dx, 1, "GND"), via(3, 2.5, "GND")])
    got = [v for v in vs if v.extra["check"] == "via"]
    assert bool(got) is fires
    if fires:
        assert got[0].measured == nm(dx) and got[0].limit == nm(1.0)
        assert "via" in RULE.hint(got[0]) and RULE.fix_actions(got[0])[0].tool == "add_via"


def test_nearest_via_decides_not_the_first() -> None:
    vs, _ = lint([via(9, 9, "GND"), via(3.5, 1, "GND"), via(2.5, 1, "GND")])
    assert "via" not in checks(vs)


@pytest.mark.parametrize(("n", "fires"), [(1, True), (2, False), (3, False)])
def test_via_count_within_search_radius(n: int, fires: bool) -> None:
    vs, _ = lint([via(3 + 0.3 * i, 1.0, "GND") for i in range(n)] + [via(30, 30, "GND")])
    assert ("count" in checks(vs)) is fires
    if fires:
        (c,) = [v for v in vs if v.extra["check"] == "count"]
        assert c.measured == n and c.limit == 2 and "1 of 2" in RULE.hint(c).replace("Only ", "")


def test_a_via_outside_the_search_radius_does_not_count() -> None:
    vs, _ = lint([via(3.3, 1, "GND"), via(3 + 2.001, 1, "GND")])
    assert "count" in checks(vs)
    vs, _ = lint([via(3.3, 1, "GND"), via(3 + 2.0, 1, "GND")])
    assert "count" not in checks(vs)


def test_other_net_vias_are_ignored() -> None:
    vs, _ = lint([via(3, 1, "DP"), via(3, 1.1, "DP"), via(30, 30, "GND")])
    assert {"via", "count"} <= checks(vs)


def test_through_hole_ground_pin_counts_as_a_return_via() -> None:
    vs, _ = lint([via(3.4, 1, "GND")], gnd_tht=True)
    assert checks(vs) == set()


@pytest.mark.parametrize(("at", "fires"), [(10.0, False), (10.001, True)])
def test_connector_ground_distance_limit(at: float, fires: bool) -> None:
    # J1 ground pad at (0, 5); D1 ground pad at (at, 1) -> farther than the limit when above 10 mm
    import math

    x = math.sqrt(10.0**2 - 4.0**2) + (0.0 if not fires else 0.002)
    vs, _ = lint([via(x, 1, "GND"), via(x, 1.1, "GND")], d1_at=x)
    assert ("shield" in checks(vs)) is fires


def test_ground_net_without_vias_is_unknown_and_no_connector_is_not_applicable() -> None:
    vs, ctx = lint([])
    assert vs == [] and any(u.kind == "ESD-RETURN:no_via" for u in ctx.unknowns)
    static, pl, routing, facts = board([via(3, 1, "GND")])
    facts = {**facts, "connectors": []}
    vs, ctx = run(RULE, static, pl, routing, facts=facts)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_instance_limit_tightens_the_via_distance() -> None:
    intent = {
        "limits": [
            {
                "id": "L1",
                "rule": "ESD-RETURN",
                "param": "max_via_mm",
                "value": 0.3,
                "on": {"net": "GND"},
                "provenance": {"by": "human"},
                "status": "approved",
            }
        ]
    }
    static, pl, routing, facts = board([via(3.5, 1, "GND"), via(3, 1.45, "GND")])
    vs, _ = run(RULE, static, pl, routing, intent=intent, facts=facts)
    assert any(
        v.extra["check"] == "via" and v.limit_ref is not None and v.limit_ref.layer == "instance" for v in vs
    )


def test_translation_invariance() -> None:
    a, _ = lint([via(5, 1, "GND")])
    static, pl, routing, facts = board([via(5, 1, "GND")])
    shifted = dataclasses.replace(pl, x=pl.x + nm(7), y=pl.y + nm(3))
    routing2 = dataclasses.replace(
        routing,
        vias=tuple(dataclasses.replace(v, at=(v.at[0] + nm(7), v.at[1] + nm(3))) for v in routing.vias),
    )
    b, _ = run(RULE, static, shifted, routing2, facts=facts)
    assert [(v.discriminator, v.measured, v.limit) for v in a] == [
        (v.discriminator, v.measured, v.limit) for v in b
    ]


def test_renaming_references_changes_nothing_but_the_names() -> None:
    a, _ = lint([via(5, 1, "GND")])
    static, pl, routing, facts = board([via(5, 1, "GND")])
    renamed = dataclasses.replace(
        static,
        footprints=tuple(dataclasses.replace(f, ref=f"Z{i}") for i, f in enumerate(static.footprints)),
    )
    b, _ = run(RULE, renamed, pl, routing, facts=facts)
    assert [(v.measured, v.limit, v.extra["check"], v.at) for v in a] == [
        (v.measured, v.limit, v.extra["check"], v.at) for v in b
    ]


def test_a_ground_pad_inside_a_same_layer_pour_needs_no_via() -> None:
    spec_vias: list[Any] = []
    static, pl, routing, facts = board(spec_vias)
    routing = dataclasses.replace(routing, zones=(zone("F.Cu", "GND", rect(-5, -5, 30, 15)),))
    vs, ctx = run(RULE, static, pl, routing, facts=facts)
    assert {v.extra["check"] for v in vs} <= {"shield"} and not ctx.unknowns
    # the same pour away from the pad does not exempt it
    routing = dataclasses.replace(routing, zones=(zone("F.Cu", "GND", rect(10, -5, 30, 15)),))
    vs, ctx = run(RULE, static, pl, routing, facts=facts)
    assert any(u.kind == "ESD-RETURN:no_via" for u in ctx.unknowns)
