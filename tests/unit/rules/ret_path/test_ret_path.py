"""RET-PATH: exact synthetic cases, metamorphic checks and a smoke run on the committed boards."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, poly, rect, trk, via, zone
from soft_board_builder import run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Zone
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import lint_board, lint_model
from copperlint.rules.base import Move, RuleContext, Violation
from copperlint.rules.builtin.ret_path import RetPath
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = RetPath()
ROOT = Path(__file__).resolve().parents[4]
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(-5, -10, 25, 10)
CLOCK = {"net_classes": [{"id": "n1", "status": "approved", "nets": ["CLK"], "kind": "clock"}]}


def board(
    zones: list[Zone], *, layer: str = "F.Cu", copper: tuple[str, ...] = FOUR, vias: Sequence[Any] = ()
):
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "CLK", layers=(layer,))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "CLK", layers=(layer,))], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="CLK", layer=layer)],
        vias=list(vias),
        zones=zones,
        copper=copper,
        outline=OUTLINE,
    )


def lint(
    spec: BoardSpec, intent: Mapping[str, Any] | None = CLOCK, params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params=dict(params or {}))
    return RULE.violations(static, pl, routing, intent or {}, ctx), ctx


def lint_with(spec: BoardSpec, params: Mapping[str, Any]) -> list[Violation]:
    return lint(spec, CLOCK, params)[0]


GND = rect(-5, -10, 25, 10)


def test_registered_and_needs_copper() -> None:
    assert "RET-PATH" in REGISTRY
    assert RULE.needs == {"tracks", "zones"}


def test_solid_plane_is_clean() -> None:
    vs, ctx = lint(board([zone("In1.Cu", "GND", GND)]))
    assert vs == [] and ctx.unknowns == []


def test_slot_two_islands_same_net_measured_exactly() -> None:
    vs, _ = lint(board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))]))
    assert [(v.measured, v.extra["kind"], v.limit) for v in vs] == [(200_000, "slot", None)]
    assert vs[0].nets == ("CLK",)
    assert vs[0].cost == pytest.approx(1 + 0.2 / 1.5)
    assert vs[0].at == (nm(5), 0)
    assert vs[0].refs == ("R1", "R2") and vs[0].pins == ("R1.1", "R2.1")


def test_split_between_two_nets() -> None:
    vs, _ = lint(
        board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10)), zone("In1.Cu", "+3V3", rect(5.1, -10, 25, 10))])
    )
    assert [(v.measured, v.extra["kind"]) for v in vs] == [(200_000, "split")]
    assert "between GND and +3V3" in RULE.hint(vs[0])


def test_split_fix_is_a_stitching_part_and_a_slot_fix_is_a_reroute() -> None:
    split, _ = lint(
        board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10)), zone("In1.Cu", "+3V3", rect(5.1, -10, 25, 10))])
    )
    fixes = RULE.fix_actions(split[0])
    assert [f.tool for f in fixes] == ["add_part", "reroute_hint"]
    assert fixes[0].args["net_b"] == "+3V3"
    slot, _ = lint(board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))]))
    assert [f.tool for f in RULE.fix_actions(slot[0])] == ["reroute_hint"]


def notch(width_mm: float) -> list[Zone]:
    """One island with a notch of the given width across the track: both ends are the same island."""
    x0, x1 = 5 - width_mm / 2, 5 + width_mm / 2
    ring = poly((-5, -10), (x0, -10), (x0, 5), (x1, 5), (x1, -10), (25, -10), (25, 10), (-5, 10))
    return [zone("In1.Cu", "GND", ring)]


@pytest.mark.parametrize(("width", "fires"), [(0.999, False), (1.0, True), (1.001, True)])
def test_void_limit_is_the_minimum_run(width: float, fires: bool) -> None:
    vs, _ = lint(board(notch(width)), params={"min_void_run_mm": 1.0})
    assert [(v.measured, v.extra["kind"], v.limit) for v in vs] == (
        [(nm(width), "void", nm(1.0))] if fires else []
    )
    if fires:
        assert vs[0].cost == pytest.approx(width)


def test_void_below_limit_does_not_fire_with_a_lower_limit_param() -> None:
    vs = lint_with(board(notch(0.5)), {"min_void_run_mm": 0.4})
    assert [v.measured for v in vs] == [500_000]
    assert lint_with(board(notch(0.5)), {}) == []


def test_stripline_or_covers_a_hole_in_one_reference() -> None:
    zs = [zone("F.Cu", "GND", GND), zone("In2.Cu", "GND", *[r.polygon for r in notch(2.0)[0].filled])]
    # the track is on In1: referenced by F.Cu (solid) and In2 (notched): covered by the OR
    spec = board(zs, layer="In1.Cu")
    vs, ctx = lint(spec)
    assert vs == []
    assert not any(u.kind.startswith("RET-PATH") for u in ctx.unknowns)


def test_two_layer_board_without_a_pour_is_not_judged() -> None:
    bottom = rect(-5, -10, 25, -2)  # 40 % of the board
    spec = board([zone("B.Cu", "GND", bottom)], copper=("F.Cu", "B.Cu"))
    vs, ctx = lint(spec)
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["RET-PATH:no_reference_layer"]
    assert [
        v.extra["kind"]
        for v in lint(board([zone("B.Cu", "GND", rect(-5, -10, 25, 0.1))], copper=("F.Cu", "B.Cu")))[0]
    ] == []


def test_hatched_plane_is_unknown_not_clean() -> None:
    z = zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10), hatched=True)
    vs, ctx = lint(board([z]))
    assert vs == []
    assert "RET-PATH:ref_unknown" in {u.kind for u in ctx.unknowns}


def test_zone_filled_but_empty_is_no_copper_not_unknown() -> None:
    empty = Zone(layers=("In2.Cu",), outline=GND, filled=(), net="GND", is_filled=True)
    vs, ctx = lint(board([zone("In1.Cu", "GND", GND), empty]))
    assert vs == [] and ctx.unknowns == []


def test_scope_is_classified_nets_only() -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    assert lint(spec, intent={})[1].not_applicable_reason is not None
    other = {"net_classes": [{"id": "n1", "status": "approved", "nets": ["CLK"], "kind": "power"}]}
    assert lint(spec, intent=other)[1].not_applicable_reason is not None
    proposed = {"net_classes": [{"id": "n1", "status": "proposed", "nets": ["CLK"], "kind": "clock"}]}
    assert lint(spec, intent=proposed)[0] == []
    for kind in ("high_speed", "clock", "sensitive"):
        ok = {"net_classes": [{"id": "n1", "status": "approved", "nets": ["CLK"], "kind": kind}]}
        assert len(lint(spec, intent=ok)[0]) == 1
    assert len(lint_with_scope(spec, "all_signals")) == 1


def lint_with_scope(spec: BoardSpec, scope: str) -> list[Violation]:
    return lint(spec, {}, {"scope": scope})[0]


def test_diff_pair_candidates_are_in_scope() -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    static, pl, routing = spec.build()
    facts = dict(simple_facts(static))
    facts["diff_pair_candidates"] = [{"p": "CLK", "n": "CLK_N"}]
    assert len(run(RULE, static, pl, routing, facts=facts)[0]) == 1


def test_plane_net_is_never_in_scope() -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    spec.tracks.append(trk(0, 3, 10, 3, net="GND"))
    spec.parts[0].pads.append(PadSpec("2", (0, 3), "GND"))
    intent = {"net_classes": [{"id": "n1", "status": "approved", "nets": ["GND"], "kind": "clock"}]}
    assert lint(spec, intent=intent)[1].not_applicable_reason is not None


def test_escape_distance_hides_antipad_gap_at_a_via() -> None:
    # a 1.2 mm notch beside a signal via: inside the escape (0.5 mm + via radius 0.3) -> not counted
    x0, x1 = 0.4, 1.6
    ring = poly((-5, -10), (x0, -10), (x0, 5), (x1, 5), (x1, -10), (25, -10), (25, 10), (-5, 10))
    spec = board([zone("In1.Cu", "GND", ring)], vias=[via(1.0, 0.0, net="CLK")])
    vs, _ = lint(spec)
    assert vs == []


def test_run_to_a_track_end_is_a_void() -> None:
    # plane stops 4 mm before the end of the track, and the end is not at a pad of the net
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 6, 3), rect(-5, 3, 25, 10))])
    spec.parts[1].pads[0].net = "OTHER"
    vs, _ = lint(spec)
    assert [(v.extra["kind"], v.measured) for v in vs] == [("void", nm(4))]


def test_arc_pieces_are_joined_into_one_run() -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    spec.tracks = [trk(0, 0, 4, 0, net="CLK"), trk(4, 0, 10, 0, net="CLK")]
    vs, _ = lint(spec)
    assert [(v.measured, v.extra["kind"]) for v in vs] == [(200_000, "slot")]


def test_delta_cost_is_zero_and_state_is_trivial() -> None:
    from soft_board_builder import move_of, prepared

    spec = board([zone("In1.Cu", "GND", GND)])
    static, pl, routing = spec.build()
    state = prepared(RULE, static, pl, facts=simple_facts(static))
    assert RULE.delta_cost(state, move_of(pl, 0, x=1)).soft == 0.0
    assert RULE.apply(state, move_of(pl, 0, x=1)) is state


def test_metamorphic_translation_rename_local() -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    model = spec.build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset, intent_doc=CLOCK)
    assert base["ruleset"]["rules"]["RET-PATH"]["status"] == "ran"
    assert [v["measured"] for v in base["violations"] if v["rule"] == "RET-PATH"] == [0.2]
    assert check_invariants(model, ruleset, RULE, intent_doc=CLOCK) == []


def test_instance_counts() -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    static, pl, routing = spec.build()
    vs, ctx = run(RULE, static, pl, routing, intent=CLOCK, facts=simple_facts(static))
    assert RULE.instance_counts(static, pl, routing, CLOCK, ctx, vs) == (1, 1)


@pytest.mark.parametrize("name", ["hasp-switchplate", "i2c-moisture-sensor", "n0183to2k"])
def test_committed_boards_run_and_are_deterministic(name: str) -> None:
    pcb = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    a = lint_board(pcb).report["body"]
    b = lint_board(pcb).report["body"]
    assert a == b
    assert a["ruleset"]["rules"]["RET-PATH"]["status"] in ("ran", "not_applicable")


def _clip_half(pts: list[tuple[int, int]], y: int, keep_below: bool) -> list[tuple[int, int]]:
    """Sutherland-Hodgman against the half-plane ``py <= y`` (or ``py >= y``); exact on horizontal cuts."""

    def inside(p: tuple[int, int]) -> bool:
        return p[1] <= y if keep_below else p[1] >= y

    out: list[tuple[int, int]] = []
    for i, cur in enumerate(pts):
        prev = pts[i - 1]
        if inside(cur) != inside(prev):
            t = (y - prev[1]) / (cur[1] - prev[1])
            out.append((round(prev[0] + t * (cur[0] - prev[0])), y))
        if inside(cur):
            out.append(cur)
    return out


def test_perturbation_cut_across_the_inner_plane_adds_one_slot() -> None:
    import dataclasses

    import numpy as np

    from copperlint.core.model import FilledPolygon, Polygon

    pcb = next((ROOT / "fixtures" / "boards" / "i2c-moisture-sensor").glob("*.kicad_pcb"))
    res = load_board(pcb)
    intent = {"net_classes": [{"id": "n1", "status": "approved", "nets": ["/SCK/SCL"], "kind": "clock"}]}

    def rows(routing: Any) -> dict[str, list[Any]]:
        body = lint_model(
            res.static, res.placement, routing, intent_doc=intent, generated_at="2026-01-01T00:00:00Z"
        )["body"]
        out: dict[str, list[Any]] = {}
        for v in body["violations"]:
            out.setdefault(v["rule"], []).append(v)
        return out

    base = rows(res.routing)
    zones = list(res.routing.zones)
    k = next(i for i, z in enumerate(zones) if z.layers == ("In2.Cu",) and z.filled)
    ring = [(int(x), int(y)) for x, y in zones[k].filled[0].polygon.pts.tolist()]
    low = _clip_half(ring, nm(-60.25), keep_below=True)
    high = _clip_half(ring, nm(-59.75), keep_below=False)
    zones[k] = dataclasses.replace(
        zones[k],
        filled=tuple(FilledPolygon("In2.Cu", Polygon(np.array(p, dtype=np.int64))) for p in (low, high)),
    )
    cut = rows(dataclasses.replace(res.routing, zones=tuple(zones)))
    assert "RET-PATH" not in base
    assert [(v["measured"], v["nets"]) for v in cut["RET-PATH"]] == [(0.5, ["/SCK/SCL"])]
    # the cut plane is also a split plane with a weakly tied piece, which PLANE-FRAG and ISLAND report, and its
    # two halves face the other ground pours as new pieces, which STITCH judges again
    other = ("RET-PATH", "PLANE-FRAG", "ISLAND", "STITCH")
    assert {r: v for r, v in cut.items() if r not in other} == {
        r: v for r, v in base.items() if r not in other
    }


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    st.lists(st.tuples(st.integers(0, 3), st.integers(-30, 30), st.integers(30, 80)), min_size=1, max_size=6)
)
def test_full_evaluation_equals_sum_of_deltas_for_unrelated_part_moves(
    moves: list[tuple[int, int, int]],
) -> None:
    spec = board([zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))])
    spec.parts += [PartSpec(f"C{i}", [PadSpec("1", (0, 0), "OTHER")], at=(40 + i, 40)) for i in range(4)]
    static, pl, routing = spec.build()
    facts = simple_facts(static)
    state = prepared_state(static, pl, routing, facts)
    before = sum(v.cost or 0.0 for v in run(RULE, static, pl, routing, intent=CLOCK, facts=facts)[0])
    total = 0.0
    cur = pl
    rows = [i for i, fp in enumerate(static.footprints) if fp.ref.startswith("C")]
    for which, x, y in moves:
        row = rows[which % len(rows)]
        mv = Move((row,), (nm(x),), (nm(y),), (0,), (0,))
        total += RULE.delta_cost(state, mv).soft
        state = RULE.apply(state, mv)
        cur = cur.with_pose(row, x=nm(x), y=nm(y))
    after = sum(v.cost or 0.0 for v in run(RULE, static, cur, routing, intent=CLOCK, facts=facts)[0])
    assert after - before == pytest.approx(total, abs=1e-12)


def prepared_state(static: Any, pl: Any, routing: Any, facts: Any) -> Any:
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts)
    return RULE.prepare(static, pl, routing, CLOCK, ctx)
