"""PLANE-FRAG: split and cut ground planes, on exact synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import pytest
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, zone
from soft_board_builder import run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Zone
from copperlint.rules.base import Delta, RuleContext, Violation
from copperlint.rules.builtin.plane_frag import PlaneFrag
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = PlaneFrag()
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(0, 0, 30, 11)
BIG = rect(0, 0, 30, 8)


def board(zones: list[Zone], tracks: list[Any] | None = None, layer: str = "In1.Cu") -> BoardSpec:
    return BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (1, 1), "GND")], at=(0, 0))],
        tracks=list(tracks or []),
        zones=zones,
        copper=FOUR,
        outline=OUTLINE,
    )


def lint(spec: BoardSpec, params: Mapping[str, Any] | None = None) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    return run(RULE, static, pl, routing, params=params)


def sig(x0: float, x1: float, y: float = 4.0, net: str = "SIG", layer: str = "In1.Cu") -> Any:
    return trk(x0, y, x1, y, net=net, layer=layer)


def test_registered() -> None:
    assert "PLANE-FRAG" in REGISTRY
    assert RULE.needs == {"tracks", "zones"}
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]
    row = next(r for r in load_catalog() if r.id == "PLANE-FRAG")
    assert (row.stage, row.milestone, row.status) == ("routing", "M5", "implemented")


def test_solid_plane_is_clean() -> None:
    vs, ctx = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")]))
    assert vs == [] and ctx.unknowns == [] and ctx.not_applicable_reason is None


def test_split_reports_every_piece_after_the_largest() -> None:
    small = rect(0, 8.5, 3, 10.5)  # 6 mm2
    vs, _ = lint(board([zone("In1.Cu", "GND", BIG, small, uuid="z1")]))
    assert len(vs) == 1
    v = vs[0]
    assert (v.extra["kind"], v.extra["piece"], v.extra["pieces"]) == ("split", 2, 2)
    assert (v.measured, v.limit, v.unit) == (6 * 10**12, 4 * 10**12, "mm2")
    assert v.nets == ("GND",) and v.at == (0, nm(8.5))
    assert "piece 2 of 2" in RULE.hint(v) and "6.0 mm2" in RULE.hint(v)


def test_three_pieces_give_two_findings() -> None:
    zs = [zone("In1.Cu", "GND", BIG, rect(0, 8.5, 3, 10.5), rect(5, 8.5, 9, 10.5), uuid="z1")]
    vs, _ = lint(board(zs))
    got = sorted((v.extra["piece"], v.extra["pieces"], v.measured) for v in vs)
    assert got == [(2, 3, 8 * 10**12), (3, 3, 6 * 10**12)]


@pytest.mark.parametrize(("h", "fires"), [(1.999, False), (2.0, True), (2.001, True)])
def test_fragment_limit_plus_minus_one_micron(h: float, fires: bool) -> None:
    vs, _ = lint(board([zone("In1.Cu", "GND", BIG, rect(0, 8.5, 2, 8.5 + h), uuid="z1")]))
    assert bool(vs) is fires


def test_plane_share_gates_the_layer() -> None:
    zs = [zone("In1.Cu", "GND", BIG, rect(0, 8.5, 3, 10.5), uuid="z1")]
    assert len(lint(board(zs))[0]) == 1  # covers 246/330 = 0.75
    assert lint(board(zs), {"min_plane_share": 0.8})[0] == []


@pytest.mark.parametrize(("end", "fires"), [(9.999, False), (10.0, False), (10.001, True)])
def test_cut_limit_plus_minus_one_micron(end: float, fires: bool) -> None:
    vs, _ = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(5, end)]))
    assert bool(vs) is fires


def test_cut_measured_and_fields() -> None:
    vs, _ = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(5, 15)]))
    (v,) = vs
    assert (v.extra["kind"], v.measured, v.limit, v.unit) == ("cut", nm(10), nm(5), "mm")
    assert v.nets == ("GND", "SIG") and v.at == (nm(10), nm(4))
    assert "move the track to a signal layer" in RULE.hint(v)
    assert [a.tool for a in RULE.fix_actions(v)] == ["reroute_hint"]


def test_cut_sums_touching_pieces_but_not_separate_runs() -> None:
    one = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(5, 8), sig(8, 11)]))[0]
    assert [v.measured for v in one] == [nm(6)]
    two = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(5, 8), sig(15, 18)]))[0]
    assert two == []
    named = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(5, 8), sig(8, 11, net="OTHER")]))[0]
    assert named == []


def test_own_net_and_signal_layer_tracks_and_outside_tracks_do_not_cut() -> None:
    zs = [zone("In1.Cu", "GND", BIG, uuid="z1")]
    assert lint(board(zs, [sig(5, 15, net="GND")]))[0] == []
    assert lint(board(zs, [sig(5, 15, layer="F.Cu")]))[0] == []
    assert lint(board(zs, [sig(5, 15, y=9.5)]))[0] == []  # beyond the zone outline


def test_only_the_part_inside_the_zone_outline_counts() -> None:
    vs, _ = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(25, 33)]))
    assert vs == []  # 5 mm inside, 3 mm past the edge
    vs, _ = lint(board([zone("In1.Cu", "GND", BIG, uuid="z1")], [sig(23, 33)]))
    assert [v.measured for v in vs] == [nm(7)]


def test_hatched_and_unfilled_planes_are_unknown_not_clean() -> None:
    vs, ctx = lint(board([zone("In1.Cu", "GND", BIG, rect(0, 8.5, 3, 10.5), uuid="z1", hatched=True)]))
    assert vs == [] and {u.kind for u in ctx.unknowns} == {"PLANE-FRAG:ref_unknown"}
    unfilled = Zone(layers=("In1.Cu",), outline=BIG, filled=(), net="GND", is_filled=False, uuid="z2")
    vs, ctx = lint(board([unfilled], [sig(5, 15)]))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["PLANE-FRAG:ref_unknown"]
    assert "In1.Cu" in ctx.unknowns[0].detail


def test_not_applicable_without_ground_zone_and_zones_without_net_are_skipped() -> None:
    vs, ctx = lint(board([zone("In1.Cu", None, BIG, rect(0, 8.5, 3, 10.5))]))
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, ctx = lint(board([zone("In1.Cu", "+5V", BIG, rect(0, 8.5, 3, 10.5))]))
    assert vs == [] and ctx.not_applicable_reason is not None


def test_ground_domain_net_counts_as_ground() -> None:
    spec = BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (1, 1), "QUIET")], at=(0, 0))],
        zones=[zone("In1.Cu", "QUIET", BIG, rect(0, 8.5, 3, 10.5), uuid="z1")],
        copper=FOUR,
        outline=OUTLINE,
    )
    assert lint(spec)[1].not_applicable_reason is not None
    intent = {
        "ground_domains": [
            {
                "id": "g1",
                "status": "approved",
                "domains": [{"name": "an", "nets": ["QUIET"], "role": "analog"}],
            }
        ]
    }
    static, pl, routing = spec.build()
    vs, _ = run(RULE, static, pl, routing, intent=intent)
    assert [v.extra["kind"] for v in vs] == ["split"]


def test_instance_counts() -> None:
    spec = board([zone("In1.Cu", "GND", BIG, rect(0, 8.5, 3, 10.5), uuid="z1")], [sig(5, 15)])
    static, pl, routing = spec.build()
    vs, ctx = run(RULE, static, pl, routing)
    assert len(vs) == 2
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (1, 1)


def test_file_order_does_not_change_the_report() -> None:
    zs = [zone("In1.Cu", "GND", BIG, uuid="z1"), zone("In1.Cu", "GND", rect(0, 8.5, 3, 10.5), uuid="z2")]
    tracks = [replace(sig(5, 15), uuid="t1"), replace(sig(5, 15, y=6.0, net="OTHER"), uuid="t2")]
    a = lint(board(zs, tracks))[0]
    b = lint(board(zs[::-1], tracks[::-1]))[0]
    assert len(a) == 3
    assert [(v.discriminator, v.measured, v.at) for v in a] == [
        (v.discriminator, v.measured, v.at) for v in b
    ]


def test_translation_rename_and_local_invariance() -> None:
    spec = board([zone("In1.Cu", "GND", BIG, rect(0, 8.5, 3, 10.5), uuid="z1")], [sig(5, 15)])
    model = spec.build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset)
    assert base["ruleset"]["rules"]["PLANE-FRAG"]["status"] == "ran"
    assert check_invariants(model, ruleset, RULE) == []


def test_outer_layer_cut_is_judged_only_when_asked() -> None:
    spec = board([zone("B.Cu", "GND", BIG, uuid="z1")], [sig(5, 15, layer="B.Cu")])
    assert lint(spec)[0] == []
    vs, _ = lint(spec, {"judge_outer_cuts": True})
    assert [(v.extra["kind"], v.extra["layer"], v.measured) for v in vs] == [("cut", "B.Cu", nm(10))]
    top = board([zone("F.Cu", "GND", BIG, uuid="z1")], [sig(5, 15, layer="F.Cu")])
    assert lint(top)[0] == [] and len(lint(top, {"judge_outer_cuts": True})[0]) == 1


def test_inner_layer_cut_still_fires_and_outer_split_still_reported() -> None:
    inner = board([zone("In2.Cu", "GND", BIG, uuid="z1")], [sig(5, 15, layer="In2.Cu")])
    assert [v.extra["kind"] for v in lint(inner)[0]] == ["cut"]
    outer = board([zone("B.Cu", "GND", BIG, rect(0, 8.5, 3, 10.5), uuid="z1")])
    assert [v.extra["kind"] for v in lint(outer)[0]] == ["split"]
