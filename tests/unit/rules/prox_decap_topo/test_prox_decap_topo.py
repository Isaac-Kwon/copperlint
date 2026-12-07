"""PROX-DECAP-TOPO on synthetic routed boards: entry order, shared via allowance, loop length."""

from __future__ import annotations

import dataclasses

import pytest
from m2_support import MM, BoardSpec, PadSpec, PartSpec, facts_for, nm, rect, run, trk, via, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Move, Priority, RuleContext
from copperlint.rules.builtin.prox_decap_topo import ProxDecapTopo
from copperlint.rules.registry import REGISTRY

RULE = ProxDecapTopo()
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
PLANES = (rect(-20, -20, 30, 30),)


def board(
    cap_x: float = 2.0,
    *,
    via_at: str = "pin",
    track: bool = True,
    pour_on_top: bool = False,
    gnd_vias: bool = True,
) -> tuple[BoardSpec, dict[str, object]]:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "V33"), PadSpec("2", (0, 3), "GND")], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "V33"), PadSpec("2", (0, 3), "GND")], at=(cap_x, 0)),
        ],
        copper=FOUR,
        core_mm=0.2,
        zones=[zone("In1.Cu", "GND", *PLANES)],
    )
    if pour_on_top:
        spec.zones.append(zone("F.Cu", "V33", rect(-5, -5, 20, 2)))
    else:
        spec.zones.append(zone("In2.Cu", "V33", *PLANES))
        spec.vias.append(via(0.0 if via_at == "pin" else cap_x, 0.0, "V33", layers=("F.Cu", "In2.Cu")))
    if track:
        spec.tracks.append(trk(0, 0, cap_x, 0, net="V33"))
    if gnd_vias:
        spec.vias.append(via(0, 3, "GND", layers=("F.Cu", "In1.Cu")))
        spec.vias.append(via(cap_x, 3, "GND", layers=("F.Cu", "In1.Cu")))
    static, _, _ = spec.build()
    facts = facts_for(
        static, kinds={"V33": "power", "GND": "ground"}, decaps=[("C1", "V33", "GND", [("U1", "1")])]
    )
    return spec, facts


def orders(vs: list) -> list:
    return [v for v in vs if v.discriminator.endswith("|order")]


def test_registered_with_low_priority_and_track_need() -> None:
    assert REGISTRY.get("PROX-DECAP-TOPO").id == RULE.id
    assert RULE.default_priority == Priority.P3 and RULE.needs == {"tracks"}


def test_via_at_the_pin_with_the_cap_behind_fires_by_the_track_length() -> None:
    spec, facts = board(2.0, via_at="pin")
    (v,) = orders(run(RULE, spec.build(), facts)[0])
    assert v.measured == 2 * MM and v.limit == 300_000
    assert v.cost == pytest.approx(2 * MM / 300_000)
    assert v.refs == ("C1", "U1") and v.pins == ("C1.1", "U1.1") and v.nets == ("V33",)
    assert "C1 is behind U1 pin 1" in RULE.hint(v)
    fixes = RULE.fix_actions(v)
    assert [a.tool for a in fixes] == ["move_via", "place_adjacent"]
    assert fixes[0].args["target_ref"] == "C1"


def test_via_at_the_cap_passes() -> None:
    spec, facts = board(2.0, via_at="cap")
    assert orders(run(RULE, spec.build(), facts)[0]) == []


def test_pour_under_both_pads_passes_and_loop_is_straight() -> None:
    spec, facts = board(2.0, pour_on_top=True)
    vs, _ = run(RULE, spec.build(), facts)
    assert orders(vs) == []


@pytest.mark.parametrize(("cap_nm", "fires"), [(400_000, False), (500_000, False), (501_000, True)])
def test_shared_via_allowance(cap_nm: int, fires: bool) -> None:
    spec, facts = board(cap_nm / MM, via_at="pin")
    vs = orders(run(RULE, spec.build(), facts)[0])
    assert bool(vs) is fires


@pytest.mark.parametrize(("cap_nm", "fires"), [(299_000, False), (300_000, False), (301_000, True)])
def test_order_tolerance_when_the_allowance_is_off(cap_nm: int, fires: bool) -> None:
    spec, facts = board(cap_nm / MM, via_at="pin")
    vs = orders(run(RULE, spec.build(), facts, None, {"share_tol_mm": 0.0})[0])
    assert bool(vs) is fires


def test_loop_is_supply_track_plus_ground_path_through_the_plane() -> None:
    spec, facts = board(2.0, via_at="cap")
    static, placement, routing = spec.build()
    from copperlint.copper import CopperModel

    h = CopperModel(static, placement, routing).z[1]  # F.Cu to In1.Cu
    vs, _ = run(RULE, spec.build(), facts, None, {"max_loop_mm": 4.0})
    (v,) = [v for v in vs if v.discriminator.endswith("|loop")]
    assert v.measured == 2 * MM + 2 * MM + 2 * h and v.limit == 4 * MM
    assert v.cost == pytest.approx((v.measured - 4 * MM) / (4 * MM))
    assert v.nets == ("V33", "GND") and "Decap loop C1 to U1 pin 1" in RULE.hint(v)
    assert run(RULE, spec.build(), facts)[0] == []  # default limit 13 mm


def test_loop_limit_from_the_intent_entry() -> None:
    spec, facts = board(2.0, via_at="cap")
    static, _, _ = spec.build()
    intent = {
        "proximity_rules": [
            {
                "id": "D1",
                "rule": "PROX-DECAP",
                "component": "C1",
                "target": {"ref": "U1", "pin": "1"},
                "params": {"max_loop_mm": 3.0},
                "status": "approved",
            }
        ]
    }
    vs, _ = run(RULE, spec.build(), facts, intent)
    assert [v.limit for v in vs if v.discriminator.endswith("|loop")] == [3 * MM]


def test_unrouted_cap_is_listed_and_not_reported() -> None:
    spec, facts = board(2.0, track=False, via_at="cap")
    vs, ctx = run(RULE, spec.build(), facts)
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["PROX-DECAP-TOPO:unrouted"]
    assert RULE.instance_counts(*spec.build(), {}, ctx, vs) == (0, 0)


def test_cap_beyond_the_reach_is_not_an_instance_unless_the_intent_names_it() -> None:
    spec, facts = board(8.0, via_at="pin")
    assert run(RULE, spec.build(), facts)[0] == []
    intent = {
        "proximity_rules": [
            {
                "id": "D1",
                "rule": "PROX-DECAP",
                "component": "C1",
                "target": {"ref": "U1", "pin": "1"},
                "status": "approved",
            }
        ]
    }
    assert len(orders(run(RULE, spec.build(), facts, intent)[0])) == 1


def _track_only(order: str) -> tuple[tuple[object, object, object], dict[str, object]]:
    cx = 2 if order == "pin_first" else -2
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "V33")], at=(-5, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "V33"), PadSpec("2", (0, 3), "GND")], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "V33"), PadSpec("2", (0, 3), "GND")], at=(cx, 0)),
        ],
        tracks=[trk(0, 3, cx, 3, net="GND")],
    )
    spec.tracks += [trk(-5, 0, min(0, cx), 0, net="V33"), trk(min(0, cx), 0, max(0, cx), 0, net="V33")]
    static, placement, routing = spec.build()
    fps = tuple(
        dataclasses.replace(f, pads=tuple(dataclasses.replace(p, pintype="power_out") for p in f.pads))
        if f.ref == "R1"
        else f
        for f in static.footprints
    )
    static = dataclasses.replace(static, footprints=fps)
    facts = facts_for(
        static, kinds={"V33": "power", "GND": "ground"}, decaps=[("C1", "V33", "GND", [("U1", "1")])]
    )
    return (static, placement, routing), facts


def test_track_only_supply_uses_the_source_pad() -> None:
    brd, facts = _track_only("pin_first")
    (v,) = orders(run(RULE, brd, facts)[0])  # type: ignore[arg-type]
    assert v.measured == 2 * MM
    brd, facts = _track_only("cap_first")
    assert orders(run(RULE, brd, facts)[0]) == []  # type: ignore[arg-type]


def test_not_applicable_without_decaps_and_delta_is_zero() -> None:
    spec = BoardSpec(parts=[PartSpec("R1", [PadSpec("1", (0, 0), "A")])])
    vs, ctx = run(RULE, spec.build(), {})
    assert vs == [] and ctx.not_applicable_reason is not None
    spec, facts = board()
    board_ = spec.build()
    state = RULE.prepare(*board_, {}, RuleContext(RULE.id, 1.0, {}, facts=facts))
    mv = Move((0,), (nm(1),), (0,), (0,), (0,))
    assert RULE.delta_cost(state, mv).soft == 0.0 and RULE.apply(state, mv) is state


def test_translation_and_file_order_change_nothing() -> None:
    spec, facts = board(2.0, via_at="pin")
    base = [(v.measured, v.cost, v.discriminator) for v in run(RULE, spec.build(), facts)[0]]
    moved, facts2 = board(2.0, via_at="pin")
    for part in moved.parts:
        part.at = (part.at[0] + 1.234567, part.at[1] - 7.654321)
    for t in range(len(moved.tracks)):
        tr = moved.tracks[t]
        moved.tracks[t] = dataclasses.replace(
            tr,
            start=(tr.start[0] + nm(1.234567), tr.start[1] - nm(7.654321)),
            end=(tr.end[0] + nm(1.234567), tr.end[1] - nm(7.654321)),
        )
    for i, vv in enumerate(moved.vias):
        moved.vias[i] = dataclasses.replace(vv, at=(vv.at[0] + nm(1.234567), vv.at[1] - nm(7.654321)))
    assert [(v.measured, v.cost, v.discriminator) for v in run(RULE, moved.build(), facts2)[0]] == base
    spec.vias.reverse()
    spec.tracks.reverse()
    assert [(v.measured, v.cost, v.discriminator) for v in run(RULE, spec.build(), facts)[0]] == base
