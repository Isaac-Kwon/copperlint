# ruff: noqa: E501
"""TIMING-DELAY: layer-specific delay, via barrel delay, package delay, limits from the intent only."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

import pytest
from perturb import translate
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect, trk, via, zone
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core import impedance as imp
from copperlint.core.model import StackLayer, StackUp
from copperlint.rules.base import RuleContext, Violation, holds_routing
from copperlint.rules.builtin.timing_delay import TimingDelay
from copperlint.rules.registry import REGISTRY

RULE = TimingDelay()
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(-5, -10, 40, 10)
PROV = {"by": "human"}
H = 200_000
ER = 4300
GAPS = (H, 1_000_000, 300_000)
"""Dielectric between F-In1, In1-In2, In2-B: the bottom layer sits farther from its plane."""
T = 35_000
W = 150_000


def stack(gaps: tuple[int, ...] = GAPS, er: int | None = ER) -> StackUp:
    rows: list[StackLayer] = []
    for i, n in enumerate(FOUR):
        rows.append(StackLayer(n, "copper", thickness=T))
        if i < 3:
            rows.append(StackLayer(f"d{i}", "core", thickness=gaps[i], epsilon_r_milli=er))
    return StackUp(tuple(rows), 1_600_000, from_file=True)


def board(
    *, b_layer: str = "F.Cu", b_vias: bool = False, extra_b: float = 0.0, with_stack: bool = True
) -> tuple[Any, Any, Any]:
    """J1 and U1 20 mm apart; net A straight on F.Cu, net B the same length (``extra_b`` longer) on ``b_layer``
    (a pair of through vias takes it there when ``b_vias``)."""
    tracks = [trk(0, 0, 20, 0, w=0.15, net="A")]
    vias = []
    end = 20 + extra_b
    if b_vias:
        tracks += [
            trk(0, 1, 5, 1, w=0.15, net="B"),
            trk(5, 1, end - 5, 1, w=0.15, net="B", layer=b_layer),
            trk(end - 5, 1, end, 1, w=0.15, net="B"),
        ]
        vias = [via(5, 1, net="B"), via(end - 5, 1, net="B")]
    else:
        tracks.append(trk(0, 1, end, 1, w=0.15, net="B", layer=b_layer))
    pads = {"B.Cu": ("B.Cu",)}.get(b_layer, ("F.Cu",))

    def part(ref: str, at: tuple[float, float], dx: float) -> PartSpec:
        return PartSpec(
            ref,
            [
                PadSpec("1", (0, 0), "A", size=(0.2, 0.2), layers=("F.Cu",)),
                PadSpec("2", (dx, 1.0), "B", size=(0.2, 0.2), layers=pads if not b_vias else ("F.Cu",)),
            ],
            at=at,
        )

    spec = BoardSpec(
        parts=[part("J1", (0, 0), 0), part("U1", (20, 0), extra_b)],
        tracks=tracks,
        vias=vias,
        zones=[zone("In1.Cu", "GND", OUTLINE), zone("In2.Cu", "GND", OUTLINE)],
        copper=FOUR,
        outline=OUTLINE,
    )
    static, pl, routing = spec.build()
    if with_stack:
        static = dataclasses.replace(static, stackup=stack())
    return static, pl, routing


def group(items: list[str] | None = None, **fields: Any) -> dict[str, Any]:
    return {
        "matched_groups": [
            {
                "id": "G1",
                "nets": items or ["A", "B"],
                "status": "approved",
                "provenance": PROV,
                **fields,
            }
        ]
    }


def lint(
    model: tuple[Any, Any, Any], intent: Mapping[str, Any], params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = model
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params=dict(params or {}))
    return RULE.violations(static, pl, routing, intent, ctx), ctx


def top_rate() -> int:
    return imp.microstrip(W, H, T, ER, imp.Coat(20_000, 3500)).delay_fs_per_mm


def test_registered_soft_routing_rule() -> None:
    r = REGISTRY.get("TIMING-DELAY")
    assert r.tier == "SOFT" and r.needs == frozenset({"tracks", "vias", "zones"}) and holds_routing(r)


def test_equal_copper_equal_delay_is_clean() -> None:
    vs, ctx = lint(board(), group(max_delay_skew_ps=0.0))
    assert vs == [] and ctx.not_applicable_reason is None


def test_equal_length_different_layers_differ_in_time() -> None:
    """B runs on the bottom layer (a thicker gap, a different effective permittivity) with the same length
    as A: TIMING-LEN sees no skew, the delay differs by the per-mm rate difference."""
    model = board(b_layer="B.Cu", b_vias=True)
    vs, _ = lint(model, group(max_delay_skew_ps=1.0))
    (v,) = vs
    assert v.unit == "ps" and v.extra["check"] == "skew"
    assert v.nets and v.extra["longest"] in ("A", "B")
    assert v.limit == 1000 and v.measured > 1000


def test_via_barrel_delay_is_counted() -> None:
    vs, _ = lint(board(b_layer="B.Cu", b_vias=True), group(max_delay_skew_ps=0.5))
    (v,) = vs
    assert v.extra["longest"] == "B" and v.extra["vias_longest"] == 2
    # two barrels through 0.2 + 1.0 + 0.3 mm of er 4.3 dielectric
    barrel = round(1.5 * (4.3**0.5) / imp.C_MM_PER_FS)
    assert v.extra["via_ps_longest"] == pytest.approx(2 * barrel / 1000, abs=0.01)


def test_delay_limit_is_strict_in_femtoseconds() -> None:
    """A is 20 mm on F.Cu: its delay is exactly round(20 mm x rate) fs."""
    d = round(20_000_000 / 1e6 * top_rate())
    # the measured copper is the sum of per-piece roundings; one piece here
    for limit_ps, fires in ((d / 1000 + 0.001, False), (d / 1000 - 0.001, True)):
        vs, _ = lint(board(), group(["A", "B"], max_delay_ps=limit_ps))
        assert bool(vs) is fires
    (v,) = lint(board(), group(max_delay_ps=d / 1000 - 0.001))[0][:1]
    assert v.measured >= d - 1000  # B is 1 mm to the side but equally long


def test_package_delay_is_added() -> None:
    d = lint(board(), group(max_delay_skew_ps=0.0, package_delay_ps={"A": 10.0}))[0]
    (v,) = d
    assert v.extra["longest"] == "A" and v.extra["package_ps"] == pytest.approx(10.0)
    assert abs(v.measured - 10_000) <= 1


def test_no_limit_in_the_intent_is_not_applicable() -> None:
    assert lint(board(), group())[1].not_applicable_reason
    assert lint(board(), {})[1].not_applicable_reason


def test_no_stackup_is_not_applicable() -> None:
    _, ctx = lint(board(with_stack=False), group(max_delay_skew_ps=1.0))
    assert ctx.not_applicable_reason and "stack-up" in ctx.not_applicable_reason


def test_unrouted_item_is_unknown_not_a_finding() -> None:
    static, pl, routing = board()
    routing = dataclasses.replace(routing, tracks=tuple(t for t in routing.tracks if t.net != "B"))
    vs, ctx = lint((static, pl, routing), group(max_delay_skew_ps=0.0))
    assert vs == [] and any(u.kind == "TIMING-DELAY:unrouted" for u in ctx.unknowns)


def test_missing_permittivity_is_unknown() -> None:
    static, pl, routing = board()
    static = dataclasses.replace(static, stackup=stack(er=None))
    vs, ctx = lint((static, pl, routing), group(max_delay_skew_ps=0.0))
    assert vs == [] and any(u.kind == "TIMING-DELAY:stackup_gap" for u in ctx.unknowns)


def test_translation_changes_nothing() -> None:
    a = lint(board(b_layer="B.Cu", b_vias=True), group(max_delay_skew_ps=0.5))[0]
    b = lint(
        translate(board(b_layer="B.Cu", b_vias=True), 3_000_000, -2_000_000), group(max_delay_skew_ps=0.5)
    )[0]
    assert [(v.measured, v.limit, v.discriminator) for v in a] == [
        (v.measured, v.limit, v.discriminator) for v in b
    ]


def test_hint_and_fix_name_the_slow_and_fast_net() -> None:
    (v,) = lint(board(b_layer="B.Cu", b_vias=True), group(max_delay_skew_ps=0.5))[0]
    assert "closed-form estimate" in RULE.hint(v)
    act = RULE.fix_actions(v)[0]
    assert act.tool == "reroute_hint" and act.args["net"] == v.extra["shortest"]
    assert isinstance(act.args["length_nm"], int) and act.args["length_nm"] > 0
