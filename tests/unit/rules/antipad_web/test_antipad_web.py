"""ANTIPAD-WEB: exact synthetic cases, limits, metamorphic checks and a smoke run on the committed boards."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from limits_support import source
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone
from soft_board_builder import move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import PadKind, Polygon
from copperlint.pipeline import lint_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.antipad_web import AntipadWeb
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.tools import defects as _defects  # noqa: F401  (registers the second-wave generators)
from copperlint.tools.defects_m2 import _keyhole  # pyright: ignore[reportPrivateUsage]

RULE = AntipadWeb()
ROOT = Path(__file__).resolve().parents[4]
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(-5, -10, 25, 10)
PROV = {"by": "human"}


def plane_with_holes(*holes: tuple[float, float, float, float]) -> Polygon:
    """The outline square with rectangular holes ``(cx, cy, length, width)`` joined by zero-width bridges."""
    pts: Any = np.array([(nm(-5), nm(-10)), (nm(25), nm(-10)), (nm(25), nm(10)), (nm(-5), nm(10))], np.int64)
    for cx, cy, ln, wd in holes:
        pts = _keyhole(pts, (nm(cx), nm(cy)), (1, 0), nm(ln), nm(wd))
    return Polygon(pts)


def board(
    holes: Sequence[tuple[float, float, float, float]],
    vias: Sequence[tuple[float, float]],
    *,
    net: str = "CLK",
    plane: Polygon | None = None,
    track: bool = True,
) -> BoardSpec:
    """Vias of ``net`` through a GND plane on In1; a track of the net on F.Cu runs 0.3 mm beside them."""
    ring = plane if plane is not None else plane_with_holes(*holes)
    xs = [x for x, _ in vias] or [0.0]
    return BoardSpec(
        tracks=[trk(min(xs) - 1, 0.3, max(xs) + 1, 0.3, net=net)] if track else [],
        vias=[via(x, y, net=net) for x, y in vias],
        zones=[zone("In1.Cu", "GND", ring)],
        copper=FOUR,
        outline=OUTLINE,
    )


def pair(gap_mm: float) -> BoardSpec:
    """Two 1.0 mm square antipads whose copper web along the centre line is ``gap_mm`` wide."""
    pitch = 1.0 + gap_mm
    return board([(4, 0, 1.0, 1.0), (4 + pitch, 0, 1.0, 1.0)], [(4, 0), (4 + pitch, 0)])


def lint(
    spec: BoardSpec, intent: Mapping[str, Any] | None = None, params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params=dict(params or {}))
    return RULE.violations(static, pl, routing, intent or {}, ctx), ctx


def test_registered_and_needs_copper() -> None:
    assert "ANTIPAD-WEB" in REGISTRY
    assert RULE.needs == {"vias", "zones"} and RULE.holds_routing


@pytest.mark.parametrize(("limit", "fires"), [(0.199, False), (0.2, False), (0.201, True)])
def test_web_limit_is_strict_on_the_measured_web(limit: float, fires: bool) -> None:
    vs, _ = lint(pair(0.2), params={"min_web_mm": limit})
    assert [(v.measured, v.limit) for v in vs] == ([(nm(0.2), nm(limit))] if fires else [])
    if fires:
        assert vs[0].extra["kind"] == "thin" and vs[0].nets == ("CLK",)
        assert vs[0].cost == pytest.approx((nm(limit) - nm(0.2)) / nm(limit))
        assert vs[0].at == (nm(4.6), 0)


def test_wide_web_is_clean() -> None:
    assert lint(pair(1.0))[0] == []


def test_a_merged_pair_is_reported_only_below_the_row_limit() -> None:
    spec = board([(4.6, 0, 2.2, 1.0)], [(4, 0), (5.2, 0)])
    assert lint(spec)[0] == []
    (v,) = lint(spec, params={"max_merged_holes": 1})[0]
    assert v.extra["kind"] == "cluster" and v.measured == 0 and v.cost == pytest.approx(2.0)
    assert v.extra["holes"] == 2 and "antipads" in RULE.hint(v)
    assert RULE.fix_actions(v)[0].tool == "move_via"


@pytest.mark.parametrize(("count", "fires"), [(3, False), (4, True)])
def test_a_row_of_merged_holes_is_one_cluster_finding(count: int, fires: bool) -> None:
    xs = [2 + 1.2 * i for i in range(count)]
    spec = board([((xs[0] + xs[-1]) / 2, 0, xs[-1] - xs[0] + 1.0, 1.0)], [(x, 0) for x in xs])
    vs, _ = lint(spec)
    assert len(vs) == (1 if fires else 0)
    if fires:
        assert vs[0].extra["holes"] == 4 and vs[0].cost == pytest.approx(1 + 1 / 3)


def test_a_gap_in_the_plane_without_antipads_is_not_a_web() -> None:
    ring = plane_with_holes()
    spec = board([], [(4, 0), (5.2, 0)], plane=ring)
    spec.zones = [zone("In1.Cu", "GND", rect(-5, -10, 2.5, 10), rect(7, -10, 25, 10))]
    vs, ctx = lint(spec)
    assert vs == [] and ctx.unknowns == []


def test_a_third_hole_between_two_blocks_the_long_pair() -> None:
    spec = board([(2, 0, 1.0, 1.0), (3.2, 0, 1.0, 1.0), (4.4, 0, 1.0, 1.0)], [(2, 0), (3.2, 0), (4.4, 0)])
    vs, _ = lint(spec, params={"min_web_mm": 0.3})
    assert sorted(v.measured for v in vs) == [nm(0.2), nm(0.2)]  # only the two neighbouring pairs


def test_holes_further_apart_than_pair_max_are_not_neighbours() -> None:
    spec = board([(0, 0, 1.0, 1.0), (4.5, 0, 1.0, 1.0)], [(0, 0), (4.5, 0)])
    assert lint(spec, params={"min_web_mm": 9.0})[0] == []
    assert len(lint(spec, params={"min_web_mm": 9.0, "pair_max_mm": 5.0})[0]) == 1


def test_a_via_connected_to_the_plane_is_not_an_antipad() -> None:
    spec = pair(0.2)
    spec.vias = [via(4, 0, net="GND"), via(5.2, 0, net="CLK")]
    assert lint(spec)[0] == []


def test_holes_of_other_nets_are_judged_when_one_is_a_scope_net() -> None:
    spec = pair(0.2)
    spec.vias = [via(4, 0, net="CLK"), via(5.2, 0, net="OTHER")]
    (v,) = lint(spec, params={"min_web_mm": 0.3})[0]
    assert v.nets == ("CLK",)


def test_pair_without_a_scope_net_nearby_is_not_judged() -> None:
    spec = pair(0.2)
    spec.vias = [via(4, 0, net="A"), via(5.2, 0, net="B")]
    spec.tracks = []
    vs, ctx = lint(spec)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_a_via_of_a_scope_net_without_a_track_over_the_web_is_not_judged() -> None:
    spec = pair(0.2)
    spec.tracks = []
    spec.parts = [
        PartSpec("R1", [PadSpec("1", (0, 0), "SCK")], at=(0, 5)),
        PartSpec("R2", [PadSpec("1", (0, 0), "SCK")], at=(10, 5)),
    ]
    spec.tracks = [trk(0, 5, 10, 5, net="SCK")]  # a scope track far from the holes
    assert lint(spec, params={"min_web_mm": 0.3})[0] == []


def test_a_track_ending_at_a_hole_does_not_cross_its_web() -> None:
    spec = pair(0.2)
    spec.tracks = [trk(0, 0, 4, 0, net="CLK")]  # ends at the first via: the web is behind it
    assert lint(spec, params={"min_web_mm": 0.3, "reach_mm": 0.05})[0] == []


def test_scope_net_track_over_the_web_on_an_adjacent_layer_brings_the_pair_in_scope() -> None:
    spec = pair(0.2)
    spec.vias = [via(4, 0, net="A"), via(5.2, 0, net="B")]
    spec.tracks = [trk(4.6, -2, 4.6, 2, net="SCK")]  # across the web
    spec.parts = [
        PartSpec("R1", [PadSpec("1", (0, 0), "SCK")], at=(4.6, -2)),
        PartSpec("R2", [PadSpec("1", (0, 0), "SCK")], at=(4.6, 2)),
    ]
    (v,) = lint(spec, params={"min_web_mm": 0.3})[0]
    assert v.nets == ("SCK",)
    spec.tracks = [trk(4.6, 1.0, 4.6, 3, net="SCK")]  # 1.0 mm from the line between the vias
    assert lint(spec, params={"min_web_mm": 0.3})[0] == []
    spec.tracks = [trk(4.6, 0.7, 4.6, 3, net="SCK")]
    assert lint(spec, params={"min_web_mm": 0.3})[0] == []
    assert len(lint(spec, params={"min_web_mm": 0.3, "reach_mm": 0.8})[0]) == 1


def test_through_hole_pin_is_a_hole() -> None:
    spec = pair(0.2)
    spec.vias = [via(4, 0, net="CLK")]
    spec.parts = [
        PartSpec(
            "J1", [PadSpec("1", (0, 0), "OTHER", kind=PadKind.THT, drill=0.8, size=(1.2, 1.2))], at=(5.2, 0)
        )
    ]
    (v,) = lint(spec, params={"min_web_mm": 0.3})[0]
    assert v.refs == ("J1",) and v.measured == nm(0.2)


def test_fill_not_cleared_around_a_via_is_unknown_not_a_finding() -> None:
    spec = board([], [(4, 0), (5.2, 0)], plane=rect(-5, -10, 25, 10))
    vs, ctx = lint(spec)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["ANTIPAD-WEB:not_cleared"]


def test_hatched_plane_is_unknown() -> None:
    spec = pair(0.2)
    spec.zones = [zone("In1.Cu", "GND", plane_with_holes((4, 0, 1.0, 1.0)), hatched=True)]
    vs, ctx = lint(spec)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["ANTIPAD-WEB:ref_unknown"]


def test_two_layer_board_without_a_plane_is_clean() -> None:
    spec = pair(0.2)
    spec.copper = ("F.Cu", "B.Cu")
    spec.zones = []
    assert lint(spec)[0] == []


def limit(value: float, net: str = "CLK", id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "ANTIPAD-WEB", "param": "min_web_mm", "value": value,
        "on": {"net": net}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def test_instance_limit_changes_the_verdict_and_names_its_source() -> None:
    assert lint(pair(0.2))[0] == []
    (v,) = lint(pair(0.2), {"limits": [limit(0.3)]})[0]
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "min_web_mm")
    assert lint(pair(0.2), {"limits": [limit(0.3, net="OTHER")]})[0] == []
    (w,) = lint(pair(0.2), {"limits": [limit(0.3), limit(0.4, id_="L2")]})[0]
    assert source(w)["entry"] == "limits/L2"  # the higher minimum is stricter


def test_delta_cost_is_zero_and_state_is_trivial() -> None:
    spec = pair(0.2)
    spec.parts = [PartSpec("C1", [PadSpec("1", (0, 0), "OTHER")], at=(15, 5))]
    static, pl, _ = spec.build()
    state = prepared(RULE, static, pl, facts=simple_facts(static))
    assert RULE.delta_cost(state, move_of(pl, 0, x=1)).soft == 0.0
    assert RULE.apply(state, move_of(pl, 0, x=1)) is state


def test_metamorphic_translation_rename_local() -> None:
    model = pair(0.1).build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset)
    assert base["ruleset"]["rules"]["ANTIPAD-WEB"]["status"] == "ran"
    assert [v["measured"] for v in base["violations"] if v["rule"] == "ANTIPAD-WEB"] == [0.1]
    assert check_invariants(model, ruleset, RULE) == []


def test_instance_counts() -> None:
    static, pl, routing = pair(0.2).build()
    vs, ctx = run(RULE, static, pl, routing, facts=simple_facts(static), params={"min_web_mm": 0.3})
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (1, 1)


@pytest.mark.parametrize("name", ["hasp-switchplate", "i2c-moisture-sensor", "n0183to2k"])
def test_committed_boards_run_and_are_deterministic(name: str) -> None:
    pcb = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    a = lint_board(pcb).report["body"]
    b = lint_board(pcb).report["body"]
    assert a == b
    assert a["ruleset"]["rules"]["ANTIPAD-WEB"]["status"] in ("ran", "not_applicable")


def test_two_vias_of_one_net_on_one_spot_are_one_hole() -> None:
    spec = board([(4, 0, 1.0, 1.0)], [(4, 0), (4, 0)])
    assert lint(spec)[0] == []
    assert lint(spec, params={"max_merged_holes": 1})[0] == []  # one antipad, no pair at all


def test_a_doubled_via_beside_a_thin_web_gives_one_finding() -> None:
    spec = board([(4, 0, 1.0, 1.0), (5.2, 0, 1.0, 1.0)], [(4, 0), (4, 0), (5.2, 0)])
    vs, _ = lint(spec, params={"min_web_mm": 0.3})
    assert [(v.extra["kind"], v.measured) for v in vs] == [("thin", nm(0.2))]
    static, pl, routing = spec.build()
    found, ctx = run(RULE, static, pl, routing, facts=simple_facts(static), params={"min_web_mm": 0.3})
    assert RULE.instance_counts(static, pl, routing, {}, ctx, found) == (1, 1)


def test_a_doubled_hole_in_a_merged_row_is_counted_once() -> None:
    xs = [2.0, 3.2, 4.4]
    spec = board([(3.2, 0, 3.4, 1.0)], [(x, 0) for x in xs] + [(3.2, 0)])
    assert lint(spec)[0] == []  # three holes pass at the default row limit of 3
    (v,) = lint(spec, params={"max_merged_holes": 2})[0]
    assert v.extra["kind"] == "cluster" and v.extra["holes"] == 3


def test_holes_of_two_nets_on_one_spot_do_not_crash_and_leave_no_web() -> None:
    spec = board([(4, 0, 1.0, 1.0)], [(4, 0)])
    spec.vias.append(via(4, 0, net="OTHER"))
    assert lint(spec)[0] == []  # one merged pair stays under the row limit
    (v,) = lint(spec, params={"max_merged_holes": 1})[0]
    assert v.extra["kind"] == "cluster" and v.extra["holes"] == 2 and v.measured == 0
    assert v.at == (nm(4), 0)


def test_partly_overlapping_holes_leave_no_web() -> None:
    spec = board([(4.6, 0, 1.6, 1.0)], [(4, 0), (5.2, 0)])
    assert lint(spec)[0] == []
    (v,) = lint(spec, params={"max_merged_holes": 1})[0]
    assert v.extra["kind"] == "cluster" and v.extra["holes"] == 2 and v.measured == 0
