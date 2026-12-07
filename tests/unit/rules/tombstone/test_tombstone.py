"""TOMBSTONE: contact asymmetry of small chip parts, exact cases, invariances, smoke on committed boards."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from routed_support import BoardSpec, PadSpec, PartSpec, moved, nm, prepared, rect, run, trk, via, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement, Routing, Track, Zone
from copperlint.rules.builtin.tombstone import Tombstone

RULE = Tombstone()
ROOT = Path(__file__).resolve().parents[4]
MM = 1_000_000
TWO = {"max_ratio": 2.0}


def chip(
    ref: str = "C1",
    at: tuple[float, float] = (5.0, 5.0),
    nets: tuple[str | None, str | None] = ("A", "B"),
    **kw: Any,
) -> PartSpec:
    pads = [PadSpec("1", (0.0, 0.0), nets[0]), PadSpec("2", (1.0, 0.0), nets[1])]
    return PartSpec(ref, pads, at=at, **kw)


def facts_for(static: BoardStatic, cls: str = "chip_0402") -> dict[str, Any]:
    comps = [{"id": fp.key, "ref": fp.ref, "package_class": cls} for fp in static.footprints]
    return {"schema": "copperlint/facts@0", "components": comps, "nets": []}


def check(spec: BoardSpec, cls: str = "chip_0402", **kw: Any) -> list[Any]:
    """Violations with the limit of the specification's examples (the default is looser)."""
    triple = spec.build()
    params = {"max_ratio": 2.0, **kw.pop("params", {})}
    return run(RULE, triple, facts=facts_for(triple[0], cls), params=params, **kw)[0]


def two_traces(w1: float, w2: float, **kw: Any) -> BoardSpec:
    return BoardSpec(
        parts=[chip()],
        tracks=[trk(5, 5, 1, 5, w=w1, net="A"), trk(6, 5, 9, 5, w=w2, net="B")],
        **kw,
    )


def test_trace_ratio_limit_is_strict() -> None:
    assert check(two_traces(0.2, 0.4)) == []
    (v,) = check(two_traces(0.2, 0.401))
    assert (v.measured, v.limit, v.unit, v.refs, v.side) == (2_005_000, 2_000_000, "ratio", ("C1",), "top")
    assert v.cost == pytest.approx(0.0025)
    assert v.pins == ("C1.1", "C1.2") and v.nets == ("A", "B")
    assert check(two_traces(0.2, 0.4 - 0.000001)) == []
    assert len(check(two_traces(0.4, 0.2 + 0.001))) == 0
    assert len(check(two_traces(0.4, 0.2 - 0.001))) == 1


def test_swapping_the_pads_gives_the_same_ratio() -> None:
    a, b = check(two_traces(0.2, 0.401)), check(two_traces(0.401, 0.2))
    assert a[0].measured == b[0].measured


def test_pour_on_three_sides_of_pad_2() -> None:
    # ring around pad 2 is 0.7 mm square (x 5.65 .. 6.35 in file coordinates... part at 5, pad 2 at x = 6)
    pour = zone("F.Cu", "B", rect(5.66, 4.0, 8.0, 6.0))
    spec = BoardSpec(parts=[chip()], tracks=[trk(5, 5, 1, 5, w=0.2, net="A")], zones=[pour])
    (v,) = check(spec)
    assert v.extra["contact_a"] == nm(0.2)
    assert v.extra["contact_b"] == nm(0.69) * 2 + nm(
        0.7
    )  # top, bottom and the far side; the near side is open
    assert v.measured == 10_400_000


def test_both_pads_in_solid_pours_pass() -> None:
    pours = [zone("F.Cu", "A", rect(0, 0, 5.5, 10)), zone("F.Cu", "B", rect(5.6, 0, 12, 10))]
    spec = BoardSpec(parts=[chip()], zones=pours)
    assert check(spec) == []


def spokes(x_out: float, x_in: float) -> Zone:
    return zone("F.Cu", "B", rect(x_out, 4.75, x_in, 5.25))


def test_thermal_relief_spokes_count_as_their_width() -> None:
    relief = [zone("F.Cu", "B", rect(5.3, 4.75, 5.7, 5.25), rect(6.3, 4.75, 6.9, 5.25))]
    ok = BoardSpec(parts=[chip()], tracks=[trk(5, 5, 1, 5, w=0.5, net="A")], zones=relief)
    assert check(ok) == []
    thin = BoardSpec(parts=[chip()], tracks=[trk(5, 5, 1, 5, w=0.499, net="A")], zones=relief)
    (v,) = check(thin)
    assert v.extra["contact_b"] == nm(1.0)


def test_unconnected_pad_uses_the_floor() -> None:
    spec = BoardSpec(parts=[chip(nets=(None, "B"))], tracks=[trk(6, 5, 9, 5, w=0.2, net="B")])
    assert check(spec) == []  # 0.2 / 0.1 = 2.0
    spec = BoardSpec(parts=[chip(nets=(None, "B"))], tracks=[trk(6, 5, 9, 5, w=0.3, net="B")])
    (v,) = check(spec)
    assert v.measured == 3_000_000


def test_unknown_and_larger_classes_are_not_judged() -> None:
    spec = two_traces(0.2, 0.8)
    triple = spec.build()
    vs, ctx = run(RULE, triple, facts=facts_for(triple[0], "unknown"))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["package_class"]
    vs, ctx = run(RULE, triple, facts=facts_for(triple[0], "chip_0603"), params={"max_ratio": 2.0})
    assert vs == [] and ctx.not_applicable_reason is not None
    assert (
        len(
            run(
                RULE,
                triple,
                facts=facts_for(triple[0], "chip_0603"),
                params={"tombstone_classes": "chip_0603"},
            )[0]
        )
        == 1
    )
    assert len(check(spec, "chip_0201")) == 1


def test_parts_that_are_not_two_pad_smd_chips_are_skipped() -> None:
    three = PartSpec("Q1", [PadSpec(str(i), (float(i), 0.0), "A") for i in (1, 2, 3)], at=(5.0, 5.0))
    spec = BoardSpec(parts=[three], tracks=[trk(5, 5, 1, 5, w=0.2, net="A")])
    triple = spec.build()
    vs, ctx = run(RULE, triple, facts=facts_for(triple[0]))
    assert vs == [] and ctx.not_applicable_reason is not None


def test_unfilled_zone_on_the_pad_is_unknown() -> None:
    bare = Zone(layers=("F.Cu",), outline=rect(5.5, 4, 8, 6), net="B", is_filled=False)
    spec = BoardSpec(parts=[chip()], tracks=[trk(5, 5, 1, 5, w=0.2, net="A")], zones=[bare])
    triple = spec.build()
    vs, ctx = run(RULE, triple, facts=facts_for(triple[0]))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["TOMBSTONE:zone_unfilled"]


def test_no_copper_is_not_applicable() -> None:
    spec = BoardSpec(parts=[chip()])
    triple = spec.build()
    vs, ctx = run(RULE, triple, facts=facts_for(triple[0]))
    assert vs == [] and ctx.not_applicable_reason is not None


def test_via_beside_the_pad_counts_as_contact() -> None:
    spec = BoardSpec(
        parts=[chip()],
        tracks=[trk(5, 5, 1, 5, w=0.2, net="A")],
        vias=[via(6.35, 5.0, net="B", size=0.8)],  # disc centred on the ring's right side
    )
    (v,) = check(spec)
    assert v.extra["contact_b"] > nm(0.5)


def test_bottom_part_and_rotated_part() -> None:
    spec = BoardSpec(
        parts=[chip(bottom=True)],
        tracks=[
            trk(5, 5, 1, 5, w=0.2, layer="B.Cu", net="A"),
            trk(6, 5, 9, 5, w=0.401, layer="B.Cu", net="B"),
        ],
    )
    (v,) = check(spec)
    assert v.side == "bottom" and v.measured == 2_005_000
    rot = BoardSpec(
        parts=[chip(rot_deg=90)],
        tracks=[trk(5, 5, 5, 9, w=0.2, net="A"), trk(5, 4, 5, 1, w=0.401, net="B")],
    )
    assert check(rot)[0].measured == 2_005_000


def test_translation_split_track_and_unrelated_copper() -> None:
    base = check(two_traces(0.2, 0.401))
    triple = two_traces(0.2, 0.401).build()
    static, pl, routing = triple
    dx, dy = 1_234_567, -7_654_321
    pl2 = Placement(pl.x + dx, pl.y + dy, pl.rot, pl.side, pl.locked, pl.outline)
    tracks = tuple(
        replace(t, start=(t.start[0] + dx, t.start[1] + dy), end=(t.end[0] + dx, t.end[1] + dy))
        for t in routing.tracks
    )
    moved_v = run(RULE, (static, pl2, Routing(tracks)), facts=facts_for(static), params=TWO)[0]
    assert [(v.measured, v.ids) for v in base] == [(v.measured, v.ids) for v in moved_v]
    # split the wide track into two collinear pieces; add an unrelated net far away
    t = routing.tracks[1]
    mid = ((t.start[0] + t.end[0]) // 2, t.start[1])
    split = (
        routing.tracks[0],
        replace(t, end=mid),
        replace(t, start=mid),
        Track((nm(60), nm(60)), (nm(70), nm(60)), 200_000, "F.Cu", "Z"),
    )
    out = run(RULE, (static, pl, Routing(split)), facts=facts_for(static), params=TWO)[0]
    assert [v.measured for v in out] == [v.measured for v in base]


def test_perturbation_only_the_widened_part_fires() -> None:
    parts = [chip("C1", (5, 5)), chip("C2", (5, 20), nets=("C", "D")), chip("C3", (5, 35), nets=("E", "F"))]
    tracks = [
        trk(5, 5, 1, 5, w=0.2, net="A"), trk(6, 5, 9, 5, w=0.2, net="B"),
        trk(5, 20, 1, 20, w=0.2, net="C"), trk(6, 20, 9, 20, w=0.2, net="D"),
        trk(5, 35, 1, 35, w=0.2, net="E"), trk(6, 35, 9, 35, w=0.2, net="F"),
    ]  # fmt: skip
    assert check(BoardSpec(parts=parts, tracks=tracks)) == []
    tracks[3] = trk(6, 20, 9, 20, w=0.6, net="D")
    (v,) = check(BoardSpec(parts=parts, tracks=tracks))
    assert v.refs == ("C2",)
    assert "C2 (chip_0402)" in RULE.hint(v) and "ratio 3.0" in RULE.hint(v)
    tools = [f.tool for f in RULE.fix_actions(v)]
    assert tools == ["reroute_hint", "widen_track"]
    assert RULE.fix_actions(v)[1].args == {"net": "C", "width_mm": 0.3}


def test_instance_counts_and_placement_moves_change_nothing() -> None:
    spec = two_traces(0.2, 0.401)
    triple = spec.build()
    static, pl, routing = triple
    facts = facts_for(static)
    vs, ctx = run(RULE, triple, facts=facts, params=TWO)
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (1, 1)
    state = prepared(RULE, triple, facts=facts, params=TWO)
    d = RULE.delta_cost(state, moved(pl, 0, x=int(pl.x[0]) + 3 * MM))
    assert (d.hard_count, d.hard_magnitude, d.soft) == (0, 0, 0.0)
    assert RULE.apply(state, moved(pl, 0)) is state


BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_smoke_and_determinism(name: str) -> None:
    from copperlint.pipeline import lint_board

    path = ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb"
    a = lint_board(path, generated_at="2026-01-01T00:00:00Z").report
    b = lint_board(path, generated_at="2026-01-01T00:00:00Z").report
    assert a == b
    assert a["body"]["ruleset"]["rules"]["TOMBSTONE"]["status"] in ("ran", "not_applicable")


def test_ring_contains_scaled_survives_huge_denominators() -> None:
    from fractions import Fraction

    from copperlint.copper import Ring

    ring = Ring(rect(0, 0, 10, 10))
    t = Fraction(1, 3**40)  # a denominator past int64 once scaled by the coordinates
    px, py, den = 5 * MM * t.denominator + t.numerator, 5 * MM * t.denominator, t.denominator
    assert ring.contains_scaled(px, py, den) == 1
    assert ring.contains_scaled(-px, py, den) == -1


def test_default_limit_is_the_corpus_value() -> None:
    triple = two_traces(0.2, 0.401).build()
    facts = facts_for(triple[0])
    assert run(RULE, triple, facts=facts)[0] == []  # 2.005 is under the default of 6
    (v,) = run(RULE, two_traces(0.2, 1.3).build(), facts=facts)[0]
    assert v.limit == 6_000_000
