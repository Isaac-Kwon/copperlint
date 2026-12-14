"""STITCH: limits at +-1 um, none / gap, invariances, unknown pours and the speed on a large poured board."""

from __future__ import annotations

import random
import time
from collections.abc import Sequence
from typing import Any

import numpy as np
import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper.kernels import Ring
from copperlint.core.model import PadKind, Polygon, Zone
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin import _stitch as st
from copperlint.rules.builtin.stitch import Stitch
from copperlint.rules.registry import REGISTRY

RULE = Stitch()
OUT = rect(0, 0, 20, 20)
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def board(
    vias: Sequence[tuple[float, float]] = ((10, 10),), *, copper: tuple[str, ...] = ("F.Cu", "B.Cu")
) -> BoardSpec:
    return BoardSpec(
        vias=[via(x, y, net="GND", layers=(copper[0], copper[-1])) for x, y in vias],
        zones=[zone(copper[0], "GND", OUT), zone(copper[-1], "GND", OUT)],
        copper=copper,
        outline=OUT,
    )


def lint(spec: BoardSpec, **params: Any) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params=dict(params))
    return RULE.violations(static, pl, routing, {}, ctx), ctx


def shifted(spec: BoardSpec, dx: float, dy: float) -> BoardSpec:
    def mv(poly: Polygon) -> Polygon:
        return Polygon(poly.pts + np.array([nm(dx), nm(dy)], dtype=np.int64))

    zones = [
        Zone(
            layers=z.layers,
            outline=mv(z.outline),
            filled=tuple(type(f)(f.layer, mv(f.polygon)) for f in z.filled),
            net=z.net,
            is_filled=True,
        )
        for z in spec.zones
    ]
    vias = [via(v.at[0] / 1e6 + dx, v.at[1] / 1e6 + dy, net=v.net, layers=v.layers) for v in spec.vias]
    assert spec.outline is not None
    return BoardSpec(vias=vias, zones=zones, copper=spec.copper, outline=mv(spec.outline))


def test_registered() -> None:
    assert "STITCH" in REGISTRY
    assert RULE.needs == {"vias", "zones"} and RULE.holds_routing


# the farthest sample from a via at (10, 10) is the corner cell (1.25, 1.25): reach^2 = 2 * 8.75^2 mm2, so
# a square grid of pitch p passes exactly when p^2 >= 2 * reach^2 = 306.25 mm2, i.e. p >= 17.5 mm
@pytest.mark.parametrize(("pitch", "fires"), [(17.499, True), (17.5, False), (17.501, False)])
def test_gap_limit_is_strict_to_the_micrometre(pitch: float, fires: bool) -> None:
    vs, ctx = lint(board(), pitch_mm=pitch)
    assert ctx.not_applicable_reason is None
    assert len(vs) == (1 if fires else 0)
    if fires:
        (v,) = vs
        assert v.extra["problem"] == "gap" and v.nets == ("GND",)
        assert v.measured == 12_374_368 and v.limit is not None and v.measured > v.limit
        assert v.at == (nm(1.25), nm(1.25))
        assert v.cost is not None and v.cost > 0
        assert v.extra["layer_pairs"] == ("F.Cu-B.Cu",) and v.extra["connectors"] == 1
        assert 0 < float(v.extra["uncovered_mm2"]) <= 18 * 18


def test_a_regular_via_grid_at_the_pitch_is_clean() -> None:
    grid = [(x, y) for x in (5, 15) for y in (5, 15)]
    vs, _ = lint(board(grid), pitch_mm=10.0)
    assert vs == []


def test_no_via_at_all_is_reported_as_none() -> None:
    vs, _ = lint(board([]))
    (v,) = vs
    assert v.extra["problem"] == "none" and v.measured == 2 * v.limit  # type: ignore[operator]
    assert float(v.extra["uncovered_mm2"]) == pytest.approx(18 * 18)
    assert "not joined" in RULE.hint(v) and RULE.fix_actions(v)[0].tool == "add_via"


def test_a_via_that_does_not_span_both_layers_does_not_join_them() -> None:
    spec = board([], copper=FOUR)
    spec.vias = [via(10, 10, net="GND", layers=("F.Cu", "In1.Cu"))]
    (v,) = lint(spec)[0]
    assert v.extra["problem"] == "none" and v.extra["layer_pairs"] == ("F.Cu-B.Cu",)


def test_one_far_point_on_four_ground_layers_is_one_finding() -> None:
    spec = BoardSpec(
        vias=[via(10, 10, net="GND", layers=("F.Cu", "B.Cu"))],
        zones=[zone(layer, "GND", OUT) for layer in FOUR],
        copper=FOUR,
        outline=OUT,
    )
    (v,) = lint(spec, pitch_mm=17.499)[0]
    assert v.extra["layers"] == "F.Cu, In1.Cu, In2.Cu, B.Cu"
    assert v.extra["layer_pairs"] == (
        "F.Cu-In1.Cu", "F.Cu-In2.Cu", "F.Cu-B.Cu", "In1.Cu-In2.Cu", "In1.Cu-B.Cu", "In2.Cu-B.Cu",
    )  # fmt: skip
    assert v.measured == 12_374_368 and v.at == (nm(1.25), nm(1.25))
    assert "GND pours on F.Cu, In1.Cu, In2.Cu, B.Cu" in RULE.hint(v)
    spec.zones.reverse()
    assert lint(spec, pitch_mm=17.499)[0] == [v]


def test_a_through_hole_pin_is_a_connector() -> None:
    spec = board([])
    spec.parts = [
        PartSpec(
            "J1", [PadSpec("1", (0, 0), "GND", size=(1.5, 1.5), kind=PadKind.THT, drill=0.8)], at=(10, 10)
        )
    ]
    vs, _ = lint(spec, pitch_mm=17.499)
    assert [v.extra["problem"] for v in vs] == ["gap"] and vs[0].extra["connectors"] == 1
    assert lint(spec, pitch_mm=17.5)[0] == []


def test_small_overlap_is_skipped_and_the_rule_is_not_applicable() -> None:
    # 18 x 18 mm kept after the edge margin: 324 mm2
    vs, ctx = lint(board([]), min_overlap_mm2=324.1)
    assert vs == [] and ctx.not_applicable_reason is not None
    assert len(lint(board([]), min_overlap_mm2=323.9)[0]) == 1


def test_edge_margin_removes_the_edge_samples() -> None:
    # without a margin the corner cell (0.25, 0.25) is the farthest sample
    (v,) = lint(board(), edge_margin_mm=0.0, pitch_mm=17.0)[0]
    assert v.at == (nm(0.25), nm(0.25))


def test_a_single_pour_layer_is_not_applicable() -> None:
    spec = board()
    spec.zones = spec.zones[:1]
    vs, ctx = lint(spec)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_hatched_or_unfilled_pour_is_unknown_not_clean() -> None:
    spec = board([])
    spec.zones = [zone("F.Cu", "GND", OUT), zone("B.Cu", "GND", OUT, hatched=True)]
    vs, ctx = lint(spec)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["STITCH:ref_unknown"]
    assert "refill" in ctx.unknowns[0].detail and "B.Cu" in ctx.unknowns[0].detail
    spec.zones = [zone("F.Cu", "GND", OUT), Zone(layers=("B.Cu",), outline=OUT, net="GND")]
    vs, ctx = lint(spec)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["STITCH:ref_unknown"]


def test_a_cutout_is_not_sampled() -> None:
    spec = board()
    assert spec.outline is not None
    spec.outline = OUT
    static, pl, routing = spec.build()
    import dataclasses

    from copperlint.core.model import Outline

    pl = dataclasses.replace(pl, outline=Outline(OUT, (rect(1, 1, 19, 19),)))
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params={"edge_margin_mm": 0.0})
    # the cut-out removes everything but a 1 mm frame, in which no sample is farther than ~ 12.7 mm
    vs = RULE.violations(static, pl, routing, {}, ctx)
    assert all(v.at[0] < nm(1) or v.at[0] > nm(19) or v.at[1] < nm(1) or v.at[1] > nm(19) for v in vs)


def test_translation_and_file_order_do_not_change_the_findings() -> None:
    spec = board([(4, 4), (16, 4)])
    base, _ = lint(spec, pitch_mm=8.0)
    assert base
    moved, _ = lint(shifted(spec, 100.37, -53.113), pitch_mm=8.0)
    assert [(v.measured, v.cost, v.extra["uncovered_mm2"]) for v in moved] == [
        (v.measured, v.cost, v.extra["uncovered_mm2"]) for v in base
    ]
    assert [(v.at[0] - nm(100.37), v.at[1] + nm(53.113)) for v in moved] == [v.at for v in base]
    spec2 = board([(16, 4), (4, 4)])
    spec2.zones.reverse()
    again, _ = lint(spec2, pitch_mm=8.0)
    assert again == base


def test_rasteriser_matches_the_exact_point_test() -> None:
    rng = random.Random(7)
    for _ in range(25):
        n = rng.randrange(3, 40)
        cx, cy = rng.uniform(5, 15), rng.uniform(5, 15)
        angles = sorted(rng.uniform(0, 6.283) for _ in range(n))
        pts = [
            (nm(float(cx + rng.uniform(1, 9) * np.cos(a))), nm(float(cy + rng.uniform(1, 9) * np.sin(a))))
            for a in angles
        ]
        ring = Ring(Polygon(np.array(pts, dtype=np.int64)))
        grid = st.Grid((0, 0, nm(20), nm(20)), nm(0.37))
        win = st.rasterise(grid, ring)
        got = np.zeros((grid.ny, grid.nx), dtype=bool)
        st.paint(got, win)
        want = np.array(
            [[ring.contains((grid.cx(i), grid.cy(j))) >= 0 for i in range(grid.nx)] for j in range(grid.ny)]
        )
        # a centre exactly on an edge may go either way; everything else must agree
        on_edge = np.array(
            [[ring.contains((grid.cx(i), grid.cy(j))) == 0 for i in range(grid.nx)] for j in range(grid.ny)]
        )
        assert ((got == want) | on_edge).all()


def test_big_poured_board_is_fast() -> None:
    """100 x 100 mm, four layers, ground pours with thousands of vertices, 100 vias, other nets' tracks."""
    rng = random.Random(3)

    def ragged(inset: float) -> Polygon:
        pts: list[tuple[float, float]] = []
        n = 1000
        for k in range(n):  # a closed ring along the board edge with a notch every few vertices
            t = 4 * k / n
            side, u = int(t), (t % 1) * 100
            wob = inset + (0.4 if k % 2 else 0.0) + rng.random() * 0.01
            pts.append([(u, wob), (100 - wob, u), (100 - u, 100 - wob), (wob, 100 - u)][side])
        return Polygon(np.array([(nm(x), nm(y)) for x, y in pts], dtype=np.int64))

    spec = BoardSpec(
        vias=[via(x, y, net="GND") for x in range(5, 100, 10) for y in range(5, 100, 10)],
        tracks=[trk(5, y, 95, y, layer="F.Cu", net=f"S{y}") for y in range(7, 95, 4)],
        zones=[zone(layer, "GND", ragged(0.5)) for layer in FOUR],
        copper=FOUR,
        outline=rect(0, 0, 100, 100),
    )
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static))
    t0 = time.perf_counter()
    vs = RULE.violations(static, pl, routing, {}, ctx)
    n = RULE.instance_counts(static, pl, routing, {}, ctx, vs)
    took = time.perf_counter() - t0
    assert n[0] == 6 and vs == []  # six layer pairs, a 10 mm via grid: clean
    assert took < 5.0, f"STITCH took {took:.2f} s"

    # few vias on the same board: tens of thousands of samples beyond the limit, still quick
    sparse = BoardSpec(
        vias=[via(x, y, net="GND") for x in (25, 75) for y in (25, 75)],
        zones=spec.zones,
        copper=FOUR,
        outline=spec.outline,
    )
    static, pl, routing = sparse.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static))
    t0 = time.perf_counter()
    vs = RULE.violations(static, pl, routing, {}, ctx)
    took = time.perf_counter() - t0
    assert (
        len(vs) == 1 and len(vs[0].extra["layer_pairs"]) == 6 and all(v.extra["problem"] == "gap" for v in vs)
    )
    assert took < 5.0, f"STITCH with gaps took {took:.2f} s"
