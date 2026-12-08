# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_gate_route import PwrGateRoute
from copperlint.rules.registry import REGISTRY

RULE = PwrGateRoute()


def stage_intent(resistor: bool = True, **kw: Any) -> dict[str, Any]:
    gate: dict[str, Any] = {"driver_pin": "U1.1", "gate_pin": "Q1.1"}
    if resistor:
        gate["resistor"] = "R1"
    return {
        "power_stages": [
            {
                "id": "PS",
                "driver": "U1",
                "gates": [gate],
                "status": "approved",
                "provenance": {"by": "human"},
                **kw,
            }
        ]
    }


def board(w: float = 0.2, vias: int = 0, resistor: bool = True, drv_to: float = 5.0) -> tuple[Any, Any, Any]:
    """Driver pin (0,0) - 5 mm - R1 - 4 mm - Q1 gate at (10,0); 9 mm of copper."""
    gate_net = "GATE" if resistor else "DRV"
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "DRV", size=(0.4, 0.4))], at=(0, 0)),
        PartSpec("Q1", [PadSpec("1", (0, 0), gate_net, size=(0.4, 0.4))], at=(10, 0)),
    ]
    tracks: list[Any] = []
    vs: list[Any] = []
    if resistor:
        parts.append(
            PartSpec(
                "R1",
                [PadSpec("1", (0, 0), "DRV", size=(0.4, 0.4)), PadSpec("2", (1, 0), "GATE", size=(0.4, 0.4))],
                at=(drv_to, 0),
            )
        )
        tracks.append(trk(0, 0, drv_to, 0, w=w, net="DRV"))
        start = drv_to + 1
    else:
        start = 0.0
    net = gate_net
    if vias == 0:
        tracks.append(trk(start, 0, 10, 0, w=w, net=net))
    else:
        # F.Cu to x=8, via, B.Cu to x=9, via, F.Cu to the pad: two layer changes
        tracks += [
            trk(start, 0, 8, 0, w=w, net=net),
            trk(8, 0, 9, 0, w=w, net=net, layer="B.Cu"),
            trk(9, 0, 10, 0, w=w, net=net),
        ]
        vs += [via(8, 0, net=net), via(9, 0, net=net)]
    return BoardSpec(parts=parts, tracks=tracks, vias=vs).build()


def kinds(vs: list[Any]) -> list[str]:
    return sorted(v.extra["kind"] for v in vs)


def test_registered() -> None:
    r = REGISTRY.get("PWR-GATE-ROUTE")
    assert r.tier == "SOFT" and r.needs == frozenset({"tracks"})


def test_short_wide_gate_through_a_resistor_is_clean() -> None:
    b = board()
    vs, ctx = run(RULE, b, intent=stage_intent())
    assert vs == [] and ctx.not_applicable_reason is None
    assert RULE.instance_counts(*b, stage_intent(), ctx, vs) == (1, 0)


@pytest.mark.parametrize(("limit", "fires"), [(8.999, True), (9.0, False), (9.001, False)])
def test_length_limit_to_the_micrometre_both_hops_counted(limit: float, fires: bool) -> None:
    vs, _ = run(RULE, board(), intent=stage_intent(gate_max_length_mm=limit))
    assert kinds(vs) == (["length"] if fires else [])
    if fires:
        assert (vs[0].measured, vs[0].limit) == (nm(9), nm(limit))


def test_no_resistor_is_one_path() -> None:
    it = stage_intent(resistor=False, gate_max_length_mm=10.0)
    assert run(RULE, board(resistor=False), intent=it)[0] == []
    it = stage_intent(resistor=False, gate_max_length_mm=9.9)
    vs, _ = run(RULE, board(resistor=False), intent=it)
    assert kinds(vs) == ["length"] and vs[0].measured == nm(10)


@pytest.mark.parametrize(("max_vias", "fires"), [(0, True), (1, True), (2, False)])
def test_via_count(max_vias: int, fires: bool) -> None:
    vs, _ = run(RULE, board(vias=2), intent=stage_intent(gate_max_vias=max_vias, gate_max_length_mm=50.0))
    assert kinds(vs) == (["vias"] if fires else [])
    if fires:
        assert (vs[0].measured, vs[0].limit) == (2, max_vias)


def test_narrow_neck_fires_at_the_width_limit() -> None:
    assert run(RULE, board(w=0.2), intent=stage_intent())[0] == []
    (v,), _ = run(RULE, board(w=0.15), intent=stage_intent())
    assert (v.extra["kind"], v.measured, v.limit) == ("width", nm(0.15), nm(0.2))
    assert run(RULE, board(w=0.15), intent=stage_intent(gate_min_width_mm=0.15))[0] == []


def test_resistor_that_does_not_join_the_nets_is_unknown() -> None:
    it = stage_intent()
    it["power_stages"][0]["gates"][0]["resistor"] = "Q1"
    vs, ctx = run(RULE, board(), intent=it)
    assert vs == [] and any("resistor" in u.kind for u in ctx.unknowns)


def test_unrouted_gate_is_unknown_not_a_finding() -> None:
    spec_board = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "DRV")], at=(0, 0)),
            PartSpec("Q1", [PadSpec("1", (0, 0), "DRV")], at=(10, 0)),
            PartSpec("R1", [PadSpec("1", (0, 0), "DRV")], at=(5, 5)),
        ],
        tracks=[trk(0, 5, 3, 5, net="OTHER")],
    ).build()
    vs, ctx = run(RULE, spec_board, intent=stage_intent(resistor=False))
    assert vs == [] and any("unrouted" in u.kind for u in ctx.unknowns)


def test_not_applicable_without_a_power_stage() -> None:
    assert run(RULE, board(), intent={})[1].not_applicable_reason is not None


def test_translation_invariance() -> None:
    from perturb import translate

    b = board(w=0.15)
    base = [(v.measured, v.discriminator) for v in run(RULE, b, intent=stage_intent())[0]]
    assert base
    assert [(v.measured, v.discriminator) for v in run(RULE, translate(b), intent=stage_intent())[0]] == base
