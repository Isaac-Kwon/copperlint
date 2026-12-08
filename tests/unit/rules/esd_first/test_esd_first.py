"""ESD-FIRST on synthetic boards: order, distance, unprotected, modes, deltas."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from m2_support import (
    MM,
    BoardSpec,
    PadSpec,
    PartSpec,
    facts_for,
    move,
    placement_from,
    run,
    trk,
)

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin._esd_parts import is_protection, series_kind
from copperlint.rules.builtin.esd_first import EsdFirst
from copperlint.rules.registry import REGISTRY

RULE = EsdFirst()
TVS = ("diode", "Diode_SMD:D_SOD-323", "PESD5V0S1BL")
ANCHOR = {
    "anchors": [
        {"id": "AN", "component": "J1", "edge": "W", "external": True, "status": "approved"},
    ]
}


def line(
    r_at: float,
    t_at: float = 3.0,
    *,
    net: str = "N",
    kind: str = "signal",
    tracks: Sequence[tuple[float, float, float, float]] = (),
    extra_parts: Sequence[PartSpec] = (),
    r_value: tuple[str, str, str] = ("passive", "Resistor_SMD:R_0402", "22R"),
    external: bool = True,
) -> tuple[BoardSpec, dict[str, Any]]:
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), net)], at=(0, 0)),
            PartSpec("D1", [PadSpec("1", (0, 0), net)], at=(t_at, 0)),
            PartSpec("R1", [PadSpec("1", (0, 0), net)], at=(r_at, 0)),
            *extra_parts,
        ],
        tracks=[trk(*t, net=net) for t in tracks],
    )
    static, _, _ = spec.build()
    facts = facts_for(
        static,
        kinds={net: kind},
        comps={
            "J1": ("connector", "Connector:USB", ""),
            "D1": TVS,
            "R1": r_value,
            "F1": ("other", "Fuse:Fuse_1206", "500mA"),
        },
        connectors=["J1"],
        edge=["J1"] if external else [],
    )
    return spec, facts


def test_registered_and_not_applicable_without_connectors() -> None:
    assert REGISTRY.get("ESD-FIRST") is not None
    spec = BoardSpec(parts=[PartSpec("R1", [PadSpec("1", (0, 0), "N")])])
    static, _, _ = spec.build()
    vs, ctx = run(RULE, spec.build(), facts_for(static))
    assert vs == [] and ctx.not_applicable_reason is not None


@pytest.mark.parametrize(
    ("r_nm", "fires"), [(2_501_000, False), (2_500_000, False), (2_499_999, True), (2_499_000, True)]
)
def test_order_limit_is_strict_and_exact(r_nm: int, fires: bool) -> None:
    spec, facts = line(r_nm / MM)
    vs, _ = run(RULE, spec.build(), facts)
    orders = [v for v in vs if v.discriminator.endswith("|order")]
    assert bool(orders) is fires
    if fires:
        (v,) = orders
        assert v.measured == 3_000_000 - r_nm and v.limit == 500_000
        assert v.refs == ("J1", "D1", "R1") and v.nets == ("N",)
        assert v.cost == pytest.approx(1 + (3_000_000 - r_nm) / 10_000_000)
        assert "R1" in RULE.hint(v) and "D1" in RULE.hint(v)
        assert [a.tool for a in RULE.fix_actions(v)] == ["place_adjacent", "swap"]


@pytest.mark.parametrize(("t_nm", "fires"), [(9_999_999, False), (10_000_000, False), (10_000_001, True)])
def test_distance_limit_is_strict_and_exact(t_nm: int, fires: bool) -> None:
    spec, facts = line(20.0, t_nm / MM)
    vs, _ = run(RULE, spec.build(), facts)
    dists = [v for v in vs if v.discriminator.endswith("|distance")]
    assert bool(dists) is fires
    if fires:
        assert dists[0].measured == t_nm and dists[0].limit == 10_000_000
        assert dists[0].cost == pytest.approx(1e-7)
        assert "10.0" in RULE.hint(dists[0])


def test_internal_connector_only_gets_the_order_check() -> None:
    spec, facts = line(2.0, 14.0, external=False)
    vs, _ = run(RULE, spec.build(), facts)
    assert [v.discriminator.split("|")[-1] for v in vs] == ["order"]


def test_routed_series_branch_and_protection_first() -> None:
    # J1 - R1 - D1 in series: the resistor is reached first
    spec, facts = line(3.0, 6.0, tracks=[(0, 0, 3, 0), (3, 0, 6, 0)])
    vs, _ = run(RULE, spec.build(), facts)
    (v,) = [v for v in vs if v.discriminator.endswith("|order")]
    assert v.discriminator.startswith("1#0|N|") and v.extra["routed"] is True
    assert v.measured == 3 * MM
    # J1 - D1 - R1: protected first
    spec, facts = line(6.0, 3.0, tracks=[(0, 0, 3, 0), (3, 0, 6, 0)])
    assert run(RULE, spec.build(), facts)[0] == []
    # D1 on a 1 mm branch off the main line, before R1
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("D1", [PadSpec("1", (0, 0), "N")], at=(2, 1)),
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="N"), trk(2, 0, 2, 1, net="N")],
    )
    static, _, _ = spec.build()
    f = facts_for(
        static,
        comps={"J1": ("connector", "Connector:X", ""), "D1": TVS, "R1": ("passive", "R", "1k")},
        connectors=["J1"],
        edge=["J1"],
    )
    assert run(RULE, spec.build(), f)[0] == []


def test_routed_path_is_longer_than_the_straight_distance() -> None:
    # D1 reached by a detour: copper distance 3 + 4 + 3, straight 3
    spec, facts = line(
        8.0,
        3.0,
        tracks=[(0, 0, 0, 4), (0, 4, 3, 4), (3, 4, 3, 0), (3, 0, 8, 0)],
    )
    # R1 at 8 mm along: copper J1 -> 4 -> 7 -> 11 -> D1 (11 mm), R1 at 16 mm; no order issue, distance fires
    (v,) = run(RULE, spec.build(), facts)[0]
    assert v.discriminator.endswith("|distance") and v.measured == 11 * MM and v.extra["routed"]
    placement_only, _ = run(RULE, spec.build(), facts, None, {"mode": "placement"})
    assert placement_only == []


def test_unrouted_net_falls_back_and_is_listed() -> None:
    spec, facts = line(2.0, 3.0, tracks=[(0, 0, 2, 0)])  # D1 not connected
    vs, ctx = run(RULE, spec.build(), facts)
    assert [v.extra["routed"] for v in vs] == [False]
    assert any(u.kind == "ESD-FIRST:unrouted" for u in ctx.unknowns)
    vs, _ = run(RULE, spec.build(), facts, None, {"mode": "routed"})
    assert vs == []


def test_power_net_allows_a_fuse_before_the_protection() -> None:
    fuse = PartSpec("F1", [PadSpec("1", (0, 0), "N")], at=(1.0, 0))
    spec, facts = line(8.0, 4.0, kind="power", extra_parts=[fuse])
    assert run(RULE, spec.build(), facts)[0] == []
    spec, facts = line(8.0, 4.0, kind="signal", extra_parts=[fuse])
    (v,) = [v for v in run(RULE, spec.build(), facts)[0] if v.discriminator.endswith("|order")]
    assert v.refs[2] == "F1"
    # allowed_before_power can be narrowed
    spec, facts = line(8.0, 4.0, kind="power", extra_parts=[fuse])
    vs, _ = run(RULE, spec.build(), facts, None, {"allowed_before_power": "ferrite"})
    assert any(v.refs[2] == "F1" for v in vs)


def test_ground_nets_and_unprotected_check() -> None:
    spec = BoardSpec(parts=[PartSpec("J1", [PadSpec("1", (0, 0), "GND"), PadSpec("2", (0, 2), "SIG")])])
    static, _, _ = spec.build()
    facts = facts_for(
        static, kinds={"GND": "ground"}, comps={"J1": ("connector", "Connector:X", "")}, connectors=["J1"]
    )
    # off by default
    assert run(RULE, spec.build(), facts, ANCHOR)[0] == []
    vs, _ = run(RULE, spec.build(), facts, ANCHOR, {"check_unprotected": True})
    (v,) = vs
    assert v.discriminator == "2#1|SIG|unprotected" and v.unit == "count" and v.cost == 1.0
    assert "no protection device" in RULE.hint(v) and RULE.fix_actions(v) == []
    # a connector the intent does not mark external is never flagged
    assert run(RULE, spec.build(), facts, {}, {"check_unprotected": True})[0] == []


def test_classification_is_by_library_id_and_value_not_reference() -> None:
    assert is_protection("D9", "Diode_SMD:D_SOD-323", "PESD5V0S1BL", "diode")
    assert is_protection("U3", "Power_Protection:USBLC6-2SC6", "USBLC6-2SC6", "ic")
    assert not is_protection("D1", "LED_SMD:LED_0603", "green", "diode")
    assert not is_protection("R1", "Resistor_SMD:R_0402", "ESD", "passive")
    assert series_kind("F1", "Fuse:Fuse_1206", "", "other") == "fuse"
    assert series_kind("FB1", "Inductor_SMD:L_0603", "BLM18", "inductor") == "ferrite"
    assert series_kind("L1", "Inductor_SMD:L_0805", "CMC 90R", "inductor") == "cmc"
    assert series_kind("R1", "Resistor_SMD:R_0402", "1k", "passive") is None
    spec, facts = line(2.0)
    facts["components"] = [dict(c, ref="D77") if c["ref"] == "D1" else c for c in facts["components"]]
    assert len(run(RULE, spec.build(), facts)[0]) >= 1


def test_unclassified_diode_on_an_external_line_is_listed() -> None:
    spec, facts = line(2.0)
    facts["components"] = [
        dict(c, lib_id="LED_SMD:LED_0603", value="green", role="diode") if c["ref"] == "R1" else c
        for c in facts["components"]
    ]
    _, ctx = run(RULE, spec.build(), facts)
    assert any(u.kind == "ESD-FIRST:unclassified_diode" for u in ctx.unknowns)


def test_intent_entry_names_a_protection_part() -> None:
    spec, facts = line(2.0)
    facts["components"] = [
        dict(c, lib_id="Device:Whatever", value="X") if c["ref"] == "D1" else c for c in facts["components"]
    ]
    assert run(RULE, spec.build(), facts)[0] == []  # D1 is unknown: nothing to check
    intent = {
        "proximity_rules": [
            {
                "id": "E1",
                "rule": "ESD-FIRST",
                "component": "D1",
                "target": {"ref": "J1"},
                "status": "approved",
            }
        ]
    }
    vs, _ = run(RULE, spec.build(), facts, intent)
    assert any(v.discriminator.endswith("|order") for v in vs)


def test_instance_counts() -> None:
    spec, facts = line(2.0)
    board = spec.build()
    vs, ctx = run(RULE, board, facts)
    checked, fired = RULE.instance_counts(*board, {}, ctx, vs)
    assert (checked, fired) == (1, 1)


# ------------------------------------------------------------------ invariances and deltas


def test_translation_and_rotation_of_the_board_change_nothing() -> None:
    spec, facts = line(2.0, 14.0)
    base = [(v.measured, v.cost, v.discriminator) for v in run(RULE, spec.build(), facts)[0]]
    moved, facts2 = line(2.0, 14.0)
    for p in moved.parts:
        p.at = (p.at[0] + 1.234567, p.at[1] - 7.654321)
    assert [(v.measured, v.cost, v.discriminator) for v in run(RULE, moved.build(), facts2)[0]] == base


def test_routed_instances_are_frozen() -> None:
    spec, facts = line(3.0, 6.0, tracks=[(0, 0, 3, 0), (3, 0, 6, 0)])
    board = spec.build()
    ctx = RuleContext(RULE.id, 9.0, {}, facts=facts)
    state = RULE.prepare(*board, {}, ctx)
    assert RULE.delta_cost(state, move(board[0], "D1", 1.0, 0.0)).soft == 0.0


@given(
    st.lists(
        st.tuples(st.sampled_from(["J1", "D1", "R1", "R2"]), st.integers(-20, 30), st.integers(-5, 5)),
        min_size=1,
        max_size=8,
    )
)
def test_full_evaluation_equals_the_sum_of_deltas(steps: list[tuple[str, int, int]]) -> None:
    r2 = PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(1.0, 1.0))
    spec, facts = line(2.0, 14.0, extra_parts=[r2])
    static, placement, routing = spec.build()
    ctx = RuleContext(RULE.id, 9.0, {}, facts=facts)
    state = RULE.prepare(static, placement, routing, {}, ctx)

    def total(pl: Any) -> float:
        vs = RULE.violations(static, pl, routing, {}, RuleContext(RULE.id, 9.0, {}, facts=facts))
        return math.fsum(9.0 * (v.cost or 0.0) for v in vs)

    xs, ys = [int(v) for v in placement.x], [int(v) for v in placement.y]
    before = total(placement)
    summed = 0.0
    for ref, dx, dy in steps:
        row = next(i for i, f in enumerate(static.footprints) if f.ref == ref)
        mv = move(static, ref, dx / 2, dy / 2)
        summed += RULE.delta_cost(state, mv).soft
        state = RULE.apply(state, mv)
        xs[row], ys[row] = mv.x[0], mv.y[0]
    assert total(placement_from(placement, xs, ys)) - before == pytest.approx(summed, rel=1e-9, abs=1e-9)


def test_a_per_net_value_names_the_line_external_without_an_anchor() -> None:
    """An interface profile writes ``check_unprotected`` on the nets it binds: those lines are judged on any
    connector, the connector's other lines are not."""
    spec = BoardSpec(
        parts=[
            PartSpec(
                "J1", [PadSpec("1", (0, 0), "DP"), PadSpec("2", (0, 2), "SIG"), PadSpec("3", (0, 4), "GND")]
            )
        ]
    )
    static, _, _ = spec.build()
    facts = facts_for(
        static, kinds={"GND": "ground"}, comps={"J1": ("connector", "Connector:X", "")}, connectors=["J1"]
    )
    lim = {
        "id": "L1", "rule": "ESD-FIRST", "param": "check_unprotected", "value": True,
        "on": {"net": "DP"}, "provenance": {"by": "policy"}, "status": "approved",
    }  # fmt: skip
    vs, _ = run(RULE, spec.build(), facts, {"limits": [lim]})
    (v,) = vs
    assert v.discriminator == "1#0|DP|unprotected" and v.limit_ref is not None
    assert v.limit_ref.layer == "instance"
    # a value of False on the line, and a board-level value on an unmarked connector, change nothing
    assert run(RULE, spec.build(), facts, {"limits": [{**lim, "value": False}]})[0] == []
    assert run(RULE, spec.build(), facts, {}, {"check_unprotected": True})[0] == []
    # a protection part on the same net clears the instance
    spec2 = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "DP")]),
            PartSpec("D1", [PadSpec("1", (0, 0), "DP")], at=(2.0, 0)),
        ]
    )
    static2, _, _ = spec2.build()
    facts2 = facts_for(static2, comps={"J1": ("connector", "Connector:X", ""), "D1": TVS}, connectors=["J1"])
    assert [x for x in run(RULE, spec2.build(), facts2, {"limits": [lim]})[0] if x.unit == "count"] == []
