"""STACK-REF: layers with controlled nets need a solid, ground reference beside them."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Any

from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect, trk, zone
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import RuleContext, Violation, holds_routing
from copperlint.rules.builtin.stack_ref import StackRef
from copperlint.rules.registry import REGISTRY

RULE = StackRef()
OUTLINE = rect(-5, -10, 40, 10)
PROV = {"by": "human"}
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def board(
    copper: tuple[str, ...] = FOUR,
    zones: Sequence[Any] = (),
    tracks: Sequence[Any] | None = None,
) -> tuple[Any, Any, Any]:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "SIG", layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "SIG", layers=("F.Cu",))], at=(20, 0)),
        ],
        tracks=list(tracks) if tracks is not None else [trk(0, 0, 20, 0, w=0.15, net="SIG")],
        zones=list(zones),
        copper=copper,
        outline=OUTLINE,
    )
    return spec.build()


def cls(**kw: Any) -> dict[str, Any]:
    return {
        "net_classes": [
            {"id": "c1", "status": "approved", "provenance": PROV, "nets": ["SIG"], "impedance_ohm": 50, **kw}
        ]
    }


def lint(
    model: tuple[Any, Any, Any],
    intent: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = model
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params=dict(params or {}))
    return RULE.violations(static, pl, routing, cls() if intent is None else intent, ctx), ctx


def test_registered_routing_rule() -> None:
    r = REGISTRY.get("STACK-REF")
    assert r.tier == "SOFT" and holds_routing(r)


def test_ground_plane_beside_the_layer_is_clean() -> None:
    m = board(zones=[zone("In1.Cu", "GND", OUTLINE), zone("In2.Cu", "+3V3", OUTLINE)])
    vs, ctx = lint(m)
    assert vs == [] and ctx.not_applicable_reason is None


def test_no_plane_beside_the_layer_fires() -> None:
    (v,) = lint(board(zones=[]))[0]
    assert v.extra["kind"] == "no_reference" and v.extra["layer"] == "F.Cu" and v.nets == ("SIG",)
    assert v.unit == "mm" and v.measured == 20_000_000 and v.cost == 1.0
    assert "solid reference plane" in RULE.hint(v)


def test_supply_plane_only_fires_and_can_be_allowed() -> None:
    m = board(zones=[zone("In1.Cu", "+3V3", OUTLINE), zone("In2.Cu", "GND", OUTLINE)])
    (v,) = lint(m)[0]
    assert v.extra["kind"] == "power_reference" and "+3V3" in v.extra["detail"]
    assert lint(m, params={"power_reference": "allow"})[0] == []


def test_partial_pour_is_not_solid() -> None:
    small = rect(-5, -10, 5, 10)  # about a fifth of the outline
    (v,) = lint(board(zones=[zone("In1.Cu", "GND", small)]))[0]
    assert v.extra["kind"] == "no_reference"


def test_orthogonal_neighbour_layers_are_accepted() -> None:
    tracks = [trk(0, 0, 20, 0, w=0.15, net="SIG"), trk(5, -8, 5, 8, w=0.15, layer="B.Cu", net="OTHER")]
    m = board(copper=("F.Cu", "B.Cu"), tracks=tracks)
    assert lint(m)[0] == []


def test_parallel_neighbour_layers_fire() -> None:
    tracks = [trk(0, 0, 20, 0, w=0.15, net="SIG"), trk(0, 3, 20, 3, w=0.15, layer="B.Cu", net="OTHER")]
    m = board(copper=("F.Cu", "B.Cu"), tracks=tracks)
    (v,) = lint(m)[0]
    assert v.extra["kind"] == "no_reference"


def test_short_runs_are_not_judged() -> None:
    assert lint(board(zones=[]), params={"min_run_mm": 25.0})[0] == []


def test_no_controlled_net_is_not_applicable() -> None:
    assert lint(board(), {})[1].not_applicable_reason
    proposed = cls()
    proposed["net_classes"][0]["status"] = "proposed"
    assert lint(board(), proposed)[1].not_applicable_reason


def test_high_speed_kind_counts_without_an_impedance() -> None:
    intent = {
        "net_classes": [
            {"id": "c1", "status": "approved", "provenance": PROV, "nets": ["SIG"], "kind": "high_speed"}
        ]
    }
    assert len(lint(board(zones=[]), intent)[0]) == 1


def test_hatched_neighbour_zone_is_unknown_not_a_finding() -> None:
    static, pl, routing = board(zones=[zone("In1.Cu", "GND", OUTLINE)])
    routing = dataclasses.replace(
        routing, zones=tuple(dataclasses.replace(z, hatched=True) for z in routing.zones)
    )
    vs, ctx = lint((static, pl, routing))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["STACK-REF:ref_unknown"]
