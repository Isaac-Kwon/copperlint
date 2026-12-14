"""GND-POLICY: exact synthetic cases, limits at +-1 um, translation invariance, unknown planes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, poly, rect, zone
from soft_board_builder import run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Zone
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.gnd_policy import GndPolicy
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = GndPolicy()
OUTLINE = rect(0, 0, 40, 40)
# the region is the half plane left of x = 20; only that line lies inside the board outline
LEFT = [(-10, -10), (20, -10), (20, 50), (-10, 50)]


def part(ref: str, at: tuple[float, float], size: tuple[float, float] = (1, 1)) -> PartSpec:
    return PartSpec(ref, [PadSpec("1", (0, 0), None, size=size)], at=at)


def entry(policy: str, *, region: Sequence[tuple[float, float]] | None = None, **kw: Any) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": "analog",
        "kind": "analog",
        "components": ["U2"],
        "ground_policy": policy,
        "provenance": {"source": "test"},
        "status": "approved",
        **kw,
    }
    if region is not None:
        e["region_mm"] = [list(p) for p in region]
    return e


def intent(policy: str, **kw: Any) -> dict[str, Any]:
    kw.setdefault("region", LEFT)
    return {"partitions": [entry(policy, **kw)]}


def board(zones: list[Zone], parts: list[PartSpec] | None = None, dx: float = 0, dy: float = 0) -> BoardSpec:
    spec = BoardSpec(
        parts=parts if parts is not None else [part("U1", (30, 30)), part("U2", (5, 5))],
        zones=zones,
        copper=("F.Cu", "B.Cu"),
        outline=OUTLINE,
    )
    return spec


def lint(
    spec: BoardSpec, it: Mapping[str, Any], params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    return run(RULE, static, pl, routing, intent=it, facts=simple_facts(static), params=params)


def h_plane(y0: float, width: float, net: str = "GND", layer: str = "B.Cu") -> list[Zone]:
    """One piece of ground with a 0.4 mm slot along x = 20 and a bridge across it at y0 .. y0 + width."""
    y1 = y0 + width
    ring = poly(
        (0, 0), (19.8, 0), (19.8, y0), (20.2, y0), (20.2, 0), (40, 0), (40, 40),
        (20.2, 40), (20.2, y1), (19.8, y1), (19.8, 40), (0, 40),
    )  # fmt: skip
    return [zone(layer, net, ring)]


def two_pieces() -> list[Zone]:
    return [zone("B.Cu", "GND", rect(0, 0, 19.8, 40), rect(20.2, 0, 40, 40))]


def notch(length: float) -> list[Zone]:
    """One piece with a 2 mm wide slot along x = 20 open to the board edge at y = 40."""
    y = 40 - length
    ring = poly((0, 0), (40, 0), (40, 40), (21, 40), (21, y), (19, y), (19, 40), (0, 40))
    return [zone("B.Cu", "GND", ring)]


def test_registered() -> None:
    assert "GND-POLICY" in REGISTRY
    assert RULE.tier == "SOFT"
    assert RULE.needs == {"zones"}


def test_not_applicable_without_an_approved_partition() -> None:
    spec = board(h_plane(10, 2))
    assert lint(spec, {})[1].not_applicable_reason is not None
    proposed = intent("split_at_boundary")
    proposed["partitions"][0]["status"] = "proposed"
    vs, ctx = lint(spec, proposed)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_split_bridge_outside_the_adc_window_fires() -> None:
    vs, ctx = lint(board(h_plane(10, 2)), intent("split_at_boundary", boundary_components=["U1"]))
    assert [(v.extra["check"], v.extra["layer"], v.measured) for v in vs] == [("bridged", "B.Cu", nm(2))]
    assert vs[0].at == (nm(20), nm(10))
    assert vs[0].refs == ("U1",)
    assert vs[0].limit == nm(0.5)
    assert vs[0].cost == pytest.approx(2 / RULE_L0(board(h_plane(10, 2))))
    assert "split at the boundary" in RULE.hint(vs[0])
    assert ctx.not_applicable_reason is None


def RULE_L0(spec: BoardSpec) -> float:
    from copperlint.rules.builtin._soft_common import courtyard_l0

    static, pl, _ = spec.build()
    return courtyard_l0(static, pl.outline) / 1e6


def test_split_bridge_under_the_adc_courtyard_does_not_fire() -> None:
    parts = [part("U1", (20, 11), size=(4, 4)), part("U2", (5, 5))]
    vs, _ = lint(board(h_plane(10, 2), parts), intent("split_at_boundary", boundary_components=["U1"]))
    assert vs == []
    # the same bridge without the boundary component declared is a finding
    assert len(lint(board(h_plane(10, 2), parts), intent("split_at_boundary"))[0]) == 1


def test_bridge_partly_in_the_window_counts_only_the_part_outside() -> None:
    # the window reaches y = 9 .. 13 (courtyard 11 +- 2, grown by 1 mm gives 8 .. 14); bridge 6 .. 16
    parts = [part("U1", (20, 11), size=(4, 4)), part("U2", (5, 5))]
    vs, _ = lint(board(h_plane(6, 10), parts), intent("split_at_boundary", boundary_components=["U1"]))
    # the window edge itself is inside the window, so each of the two runs ends 1 nm short
    assert [v.measured for v in vs] == [nm(4) - 2]
    assert vs[0].extra["runs"] == 2


def test_two_ground_nets_meeting_at_the_boundary_are_never_bridged() -> None:
    zones = [zone("B.Cu", "AGND", rect(0, 0, 20, 40)), zone("B.Cu", "DGND", rect(20, 0, 40, 40))]
    vs, ctx = lint(board(zones), intent("split_at_boundary"))
    assert vs == []
    assert not [u for u in ctx.unknowns if u.kind == "GND-POLICY:ref_unknown"]


def test_a_solid_plane_under_split_at_boundary_is_bridged_along_the_whole_boundary() -> None:
    vs, _ = lint(board([zone("B.Cu", "GND", rect(0, 0, 40, 40))]), intent("split_at_boundary"))
    assert [v.measured for v in vs] == [nm(40)]


@pytest.mark.parametrize(("width", "fires"), [(0.499, False), (0.5, False), (0.501, True)])
def test_bridge_limit_plus_minus_one_um(width: float, fires: bool) -> None:
    vs, _ = lint(board(h_plane(10, width)), intent("split_at_boundary"))
    assert [v.measured for v in vs] == ([nm(width)] if fires else [])


def test_solid_plane_is_clean_and_separate_pieces_split() -> None:
    assert lint(board([zone("B.Cu", "GND", rect(0, 0, 40, 40))]), intent("solid_partitioned"))[0] == []
    assert lint(board(h_plane(10, 2)), intent("solid_partitioned"))[0] == []
    vs, _ = lint(board(two_pieces()), intent("solid_partitioned"))
    assert [(v.extra["check"], v.extra["layer"]) for v in vs] == [("split", "B.Cu")]
    assert vs[0].at[0] == nm(20)
    assert "separate piece" in RULE.hint(vs[0])


def test_solid_plane_with_a_slot_along_the_boundary_fires_gap() -> None:
    vs, _ = lint(board(notch(30)), intent("solid_partitioned"))
    assert [(v.extra["check"], v.measured, v.limit) for v in vs] == [("gap", nm(30) - 1, nm(5))]
    assert vs[0].at == (nm(20), nm(10) + 1)
    assert "slot" in RULE.hint(vs[0])


@pytest.mark.parametrize(("length", "fires"), [(4.999, False), (5.0, False), (5.001, True)])
def test_gap_limit_plus_minus_one_um(length: float, fires: bool) -> None:
    vs, _ = lint(board(notch(length)), intent("solid_partitioned"))
    assert [v.extra["check"] for v in vs] == (["gap"] if fires else [])


def test_gap_in_the_bridge_window_is_not_counted() -> None:
    parts = [part("U1", (20, 25), size=(4, 40)), part("U2", (5, 5))]  # window y 5 .. 45 grown by 1 mm
    vs, _ = lint(board(notch(30), parts), intent("solid_partitioned", boundary_components=["U1"]))
    assert vs == []


def test_hatched_or_unfilled_plane_is_unknown_not_clean() -> None:
    hatched = zone("B.Cu", "GND", rect(0, 0, 19.8, 40), rect(20.2, 0, 40, 40), hatched=True)
    vs, ctx = lint(board([hatched]), intent("solid_partitioned"))
    assert vs == [] and "GND-POLICY:ref_unknown" in {u.kind for u in ctx.unknowns}
    assert "refill" in next(u.detail for u in ctx.unknowns if u.kind == "GND-POLICY:ref_unknown")
    empty = Zone(layers=("B.Cu",), outline=rect(0, 0, 40, 40), filled=(), net="GND", is_filled=False)
    vs, ctx = lint(board([empty]), intent("split_at_boundary"))
    assert vs == [] and "GND-POLICY:ref_unknown" in {u.kind for u in ctx.unknowns}


def test_no_plane_layer_is_unknown() -> None:
    vs, ctx = lint(board([zone("B.Cu", "GND", rect(0, 0, 10, 10))]), intent("split_at_boundary"))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["GND-POLICY:no_plane_layer"]


def test_region_from_the_courtyards_of_the_components() -> None:
    # U2's pad box (the stand-in courtyard) spans x -10 .. 20 and y -10 .. 50, the same half plane as LEFT
    parts = [part("U1", (30, 30)), part("U2", (5, 20), size=(30, 60))]
    it = {"partitions": [entry("split_at_boundary")]}
    vs, _ = lint(board(h_plane(10, 2), parts), it)
    assert [v.measured for v in vs] == [nm(2)]


def test_hull_region_is_translation_invariant() -> None:
    parts = [part("U1", (30, 30)), part("U2", (5, 20), size=(30, 60))]
    spec = board(h_plane(10, 2), parts)
    model = spec.build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    it = {"partitions": [entry("split_at_boundary")]}
    base = perturb_run(model, ruleset, intent_doc=it)
    assert base["ruleset"]["rules"]["GND-POLICY"]["status"] == "ran"
    assert [v["measured"] for v in base["violations"] if v["rule"] == "GND-POLICY"] == [2.0]
    assert check_invariants(model, ruleset, RULE, intent_doc=it) == []


def test_findings_are_sorted_and_repeatable() -> None:
    spec = board(h_plane(10, 2))
    it = intent("split_at_boundary", boundary_components=["U1"])
    a, b = lint(spec, it)[0], lint(spec, it)[0]
    assert a == b
    assert [v.discriminator for v in a] == sorted(v.discriminator for v in a)


def test_delta_cost_is_zero_and_state_is_trivial() -> None:
    from soft_board_builder import move_of, prepared

    static, pl, _ = board(h_plane(10, 2)).build()
    state = prepared(RULE, static, pl, facts=simple_facts(static))
    assert RULE.delta_cost(state, move_of(pl, 0, x=1)).soft == 0.0
    assert RULE.apply(state, move_of(pl, 0, x=1)) is state
