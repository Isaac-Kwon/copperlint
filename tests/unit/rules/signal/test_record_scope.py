"""Scope from an approved net_signals record: RET-PATH, RET-VIA, STACK-REF, HS-BEND and STUB also judge a
net whose record gives an edge of at most ``scope_max_rise_ps``; without a record nothing changes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mixed_support import entry
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect, trk, via, zone
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Rule, RuleContext, Violation
from copperlint.rules.builtin._signal import record_scope
from copperlint.rules.builtin.hs_bend import HsBend
from copperlint.rules.builtin.ret_path import RetPath
from copperlint.rules.builtin.ret_via import RetVia
from copperlint.rules.builtin.stack_ref import StackRef
from copperlint.rules.builtin.stub import Stub

NET = "ADCDATA"
"""No class, no fast name: only a record can bring it into scope."""
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def board() -> BoardSpec:
    """A net with a rectangular detour over a slot in the In1 ground plane (three right-angle corners)."""
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(10, 0)),
        ],
        tracks=[
            trk(0, 0, 5, 0, net=NET, layer="F.Cu"),
            trk(5, 0, 5, 5, net=NET, layer="F.Cu"),
            trk(5, 5, 10, 5, net=NET, layer="F.Cu"),
            trk(10, 5, 10, 0, net=NET, layer="F.Cu"),
        ],
        zones=[zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))],
        copper=FOUR,
        outline=rect(-5, -10, 25, 10),
    )


def dive_board() -> BoardSpec:
    """F.Cu to B.Cu through one via, GND under F.Cu and +3V3 over B.Cu, no return via."""
    full = rect(-5, -10, 25, 10)
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), NET, layers=("B.Cu",))], at=(20, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net=NET, layer="F.Cu"), trk(10, 0, 20, 0, net=NET, layer="B.Cu")],
        vias=[via(10, 0, NET)],
        zones=[zone("In1.Cu", "GND", full), zone("In2.Cu", "+3V3", full)],
        copper=FOUR,
        outline=full,
    )


def bare_run_board() -> BoardSpec:
    """A 20 mm F.Cu run on a four-layer board with no plane and no routed copper beside it."""
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(20, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, net=NET, layer="F.Cu")],
        copper=FOUR,
        outline=rect(-5, -10, 25, 10),
    )


def stub_board() -> BoardSpec:
    """A 20 mm run with a 4 mm dead-end branch halfway."""
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), NET, layers=("F.Cu",))], at=(20, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, net=NET, layer="F.Cu"), trk(10, 0, 10, 4, net=NET, layer="F.Cu")],
        outline=rect(-5, -10, 25, 10),
    )


def record(edge_ps: int = 1500, role: str = "aggressor", net: str = NET) -> dict[str, Any]:
    return {
        "net_signals": [
            entry(id="S1", nets=[net], role=role, edge_rise_ps=edge_ps, basis={"edge_rise_ps": "heuristic"})
        ]
    }


def run(
    rule: Rule,
    intent: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
    spec: BoardSpec | None = None,
) -> list[Violation]:
    static, pl, routing = (spec or board()).build()
    ctx = RuleContext(rule.id, 1.0, {}, facts=simple_facts(static), params=dict(params or {}))
    return rule.violations(static, pl, routing, intent, ctx)


def test_record_scope_is_empty_without_a_record_and_for_a_slow_or_victim_record() -> None:
    static, _, _ = board().build()
    ctx = RuleContext("RET-PATH", 1.0, {}, facts=simple_facts(static))
    assert record_scope(static, {}, ctx, 10000) == frozenset()
    assert record_scope(static, record(), ctx, 10000) == {NET}
    assert record_scope(static, record(20000), ctx, 10000) == frozenset()
    assert record_scope(static, record(10000), ctx, 10000) == {NET}
    assert record_scope(static, record(role="victim"), ctx, 10000) == frozenset()
    assert ctx.unknowns == []


def test_ret_path_judges_a_recorded_net_over_a_plane_slot() -> None:
    assert run(RetPath(), {}) == []
    assert [v.extra["kind"] for v in run(RetPath(), record())] == ["slot"]
    assert run(RetPath(), record(20000)) == []
    assert run(RetPath(), record(1500), {"scope_max_rise_ps": 1000}) == []


def test_hs_bend_judges_right_angles_on_a_recorded_net() -> None:
    assert run(HsBend(), {}) == []
    assert [v.extra["kind"] for v in run(HsBend(), record())] == ["right"] * 3
    assert run(HsBend(), record(20000)) == []


def proposed() -> dict[str, Any]:
    rec = record()
    rec["net_signals"][0]["status"] = "proposed"
    return rec


def check_record_cases(rule: Rule, spec: BoardSpec, kind: str) -> None:
    """No finding without a record, for a slow or victim record, a proposed entry or a lowered bound."""
    assert run(rule, {}, spec=spec) == []
    assert [v.extra["kind"] for v in run(rule, record(1500), spec=spec)] == [kind]
    assert run(rule, record(20000), spec=spec) == []
    assert run(rule, record(role="victim"), spec=spec) == []
    assert run(rule, proposed(), spec=spec) == []
    assert run(rule, record(1500), {"scope_max_rise_ps": 1000}, spec=spec) == []


def test_ret_via_judges_a_recorded_net_that_changes_layer() -> None:
    check_record_cases(RetVia(), dive_board(), "ref_net_change")


def test_stack_ref_judges_a_recorded_net_without_a_reference() -> None:
    check_record_cases(StackRef(), bare_run_board(), "no_reference")


def test_stub_judges_a_recorded_net_with_a_dead_end() -> None:
    check_record_cases(Stub(), stub_board(), "dead_end")


def test_every_rule_with_the_scope_has_the_param_and_version_two() -> None:
    for rule in (RetPath(), RetVia(), StackRef(), HsBend(), Stub()):
        assert rule.version == 2
        assert rule.params["scope_max_rise_ps"].default == 10000
