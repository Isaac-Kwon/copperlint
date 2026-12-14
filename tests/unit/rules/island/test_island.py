"""ISLAND: dead and weakly tied pour pieces, on exact synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone
from soft_board_builder import run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Zone
from copperlint.rules.base import Delta, RuleContext, Violation
from copperlint.rules.builtin.island import Island
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = Island()
OUTLINE = rect(-5, -10, 40, 10)
HOME = rect(-5, -5, 5, 5)


def board(zones: list[Zone], *, vias: list[Any] | None = None, tracks: list[Any] | None = None) -> BoardSpec:
    """R1.1 (GND) sits in the home island at the origin; a via on it takes GND to the bottom layer."""
    return BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(0, 0))],
        vias=[via(0, 0, "GND"), *(vias or [])],
        tracks=list(tracks or []),
        zones=zones,
        outline=OUTLINE,
    )


def far(w: float = 5.0, h: float = 4.0):
    return rect(20, -2, 20 + w, -2 + h)


def lint(spec: BoardSpec, params: Mapping[str, Any] | None = None) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    return run(RULE, static, pl, routing, params=params)


def tied(links: int) -> BoardSpec:
    """A far island on F.Cu tied to the home one by ``links`` vias that meet on a B.Cu track."""
    vs = [via(21 + k, 0, "GND") for k in range(links)]
    tracks = [trk(0, 0, 21, 0, net="GND", layer="B.Cu")]
    tracks += [trk(21, 0, 21 + k, 0, net="GND", layer="B.Cu") for k in range(1, links)]
    return board([zone("F.Cu", "GND", HOME, far(w=5.0, h=4.0), uuid="z1")], vias=vs, tracks=tracks)


def test_registered() -> None:
    assert "ISLAND" in REGISTRY
    assert RULE.needs == {"zones"}
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]
    row = next(r for r in load_catalog() if r.id == "ISLAND")
    assert (row.stage, row.milestone, row.status) == ("routing", "M5", "implemented")


def test_home_island_with_a_pad_is_clean() -> None:
    vs, ctx = lint(board([zone("F.Cu", "GND", HOME, uuid="z1")]))
    assert vs == [] and ctx.unknowns == []


def test_dead_island_reported_once_with_area() -> None:
    vs, _ = lint(board([zone("F.Cu", "GND", HOME, far(), uuid="z1")]))
    assert len(vs) == 1
    v = vs[0]
    assert (v.extra["kind"], v.measured, v.limit, v.unit) == ("dead", 20 * 10**12, 0, "mm2")
    assert v.nets == ("GND",) and v.ids == ()
    assert v.at == (nm(20), nm(-2))
    assert v.cost is not None and v.cost > 0


def test_island_joined_through_vias_and_tracks_is_not_dead() -> None:
    assert lint(tied(2))[0] == []


def test_weak_island_with_one_tie_fires_at_the_area_limit() -> None:
    # 5 x 4 mm = 20 mm2: at the limit it is reported (>=), 1 um less in one side it is not
    vs, _ = lint(tied(1))
    assert [(v.extra["kind"], v.measured, v.limit, v.extra["links"]) for v in vs] == [
        ("weak", 20 * 10**12, 20 * 10**12, 1)
    ]
    assert vs[0].limit_ref is not None and vs[0].limit_ref.param == "weak_min_area_mm2"


@pytest.mark.parametrize(("h", "fires"), [(3.999, False), (4.0, True), (4.001, True)])
def test_weak_area_limit_plus_minus_one_micron(h: float, fires: bool) -> None:
    spec = board(
        [zone("F.Cu", "GND", HOME, far(h=h), uuid="z1")],
        vias=[via(21, 0, "GND")],
        tracks=[trk(0, 0, 21, 0, net="GND", layer="B.Cu")],
    )
    assert bool(lint(spec)[0]) is fires


def test_two_ties_are_enough_and_min_links_is_a_parameter() -> None:
    assert lint(tied(2))[0] == []
    assert [v.extra["kind"] for v in lint(tied(2), {"min_links": 3})[0]] == ["weak"]
    assert lint(tied(1), {"min_links": 1})[0] == []


def test_island_holding_every_pad_of_its_net_is_never_weak() -> None:
    spec = BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(0, 0))],
        zones=[zone("F.Cu", "GND", HOME, uuid="z1")],
        outline=OUTLINE,
    )
    assert lint(spec, {"weak_min_area_mm2": 0})[0] == []


def test_zone_without_net_is_skipped_and_alone_is_not_applicable() -> None:
    vs, ctx = lint(board([zone("F.Cu", None, far(), uuid="z1"), zone("F.Cu", "GND", HOME, uuid="z2")]))
    assert vs == [] and ctx.unknowns == []
    alone = BoardSpec(parts=[], zones=[zone("F.Cu", None, far())], outline=OUTLINE)
    vs, ctx = lint(alone)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_hatched_zone_is_unknown_not_clean_and_not_a_finding() -> None:
    vs, ctx = lint(board([zone("F.Cu", "GND", HOME, far(), uuid="z1", hatched=True)]))
    assert vs == []
    assert {u.kind for u in ctx.unknowns} == {"ISLAND:ref_unknown"}


def test_unfilled_zone_is_unknown() -> None:
    unfilled = Zone(layers=("B.Cu",), outline=far(), filled=(), net="GND", is_filled=False, uuid="z9")
    vs, ctx = lint(board([zone("F.Cu", "GND", HOME, uuid="z1"), unfilled]))
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["ISLAND:ref_unknown"]
    assert "B.Cu" in ctx.unknowns[0].detail


def test_instance_counts_and_hint() -> None:
    spec = board([zone("F.Cu", "GND", HOME, far(), uuid="z1")])
    static, pl, routing = spec.build()
    vs, ctx = run(RULE, static, pl, routing)
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (2, 1)
    assert "no pad" in RULE.hint(vs[0]) and "20.0 mm2" in RULE.hint(vs[0])
    assert RULE.fix_actions(vs[0]) == []


def test_file_order_does_not_change_the_report() -> None:
    zs = [zone("F.Cu", "GND", HOME, uuid="z1"), zone("F.Cu", "GND", far(), uuid="z2")]
    a = lint(board(zs))[0]
    b = lint(board(zs[::-1]))[0]
    assert [(v.discriminator, v.measured, v.at) for v in a] == [
        (v.discriminator, v.measured, v.at) for v in b
    ]
    assert len(a) == 1


def test_translation_and_rename_invariance() -> None:
    spec = board([zone("F.Cu", "GND", HOME, far(), uuid="z1")])
    model = spec.build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset)
    assert base["ruleset"]["rules"]["ISLAND"]["status"] == "ran"
    assert [v["rule"] for v in base["violations"] if v["rule"] == "ISLAND"] == ["ISLAND"]
    assert check_invariants(model, ruleset, RULE) == []


def test_facts_helper_marks_gnd() -> None:
    static, _, _ = board([zone("F.Cu", "GND", HOME)]).build()
    assert {n["name"]: n["kind"] for n in simple_facts(static)["nets"]}["GND"] == "ground"
