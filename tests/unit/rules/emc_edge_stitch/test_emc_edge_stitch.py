"""EMC-EDGE-STITCH: not applicable without a frequency or pitch, gaps at +-1 um, invariances, unknown."""

from __future__ import annotations

import random
import time
from collections.abc import Sequence
from typing import Any

import numpy as np
import pytest
from routed_board_builder import BoardSpec, nm, rect, via, zone
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import FilledPolygon, Polygon, Zone
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.emc_edge_stitch import EmcEdgeStitch, fence_pitch
from copperlint.rules.registry import REGISTRY

RULE = EmcEdgeStitch()
OUT = rect(0, 0, 20, 20)
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
# arc length positions (mm) from the lower-left corner, counter-clockwise: 10, 30, 50 and 70 mm
FENCE = ((10, 1), (19, 10), (10, 19), (1, 10))


def board(vias: Sequence[tuple[float, float]] = FENCE) -> BoardSpec:
    return BoardSpec(
        vias=[via(x, y, net="GND") for x, y in vias],
        zones=[zone("F.Cu", "GND", OUT), zone("B.Cu", "GND", OUT)],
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
            filled=tuple(FilledPolygon(f.layer, mv(f.polygon)) for f in z.filled),
            net=z.net,
            is_filled=True,
        )
        for z in spec.zones
    ]
    vias = [via(v.at[0] / 1e6 + dx, v.at[1] / 1e6 + dy, net=v.net) for v in spec.vias]
    assert spec.outline is not None
    return BoardSpec(vias=vias, zones=zones, outline=mv(spec.outline))


def test_registered() -> None:
    assert "EMC-EDGE-STITCH" in REGISTRY
    assert RULE.needs == {"vias", "zones"} and RULE.holds_routing


def test_not_applicable_without_frequency_or_pitch() -> None:
    vs, ctx = lint(board([]))
    assert vs == [] and ctx.not_applicable_reason is not None
    assert "max_freq_mhz" in ctx.not_applicable_reason
    for given in ({"max_freq_mhz": 2450.0}, {"pitch_mm": 10.0}):
        _, ctx = lint(board([]), **given)
        assert ctx.not_applicable_reason is None


def test_default_pitch_is_a_twentieth_of_the_wavelength() -> None:
    p = fence_pitch(2450.0, 0.0, 4.2)
    assert 2_980_000 < p < 2_990_000  # about 3 mm at 2.45 GHz on FR-4
    assert fence_pitch(2450.0, 7.5, 4.2) == nm(7.5)  # an explicit pitch wins
    assert fence_pitch(0.0, 0.0, 4.2) == 0
    (v, *_), _ = lint(board(), max_freq_mhz=2450.0)
    assert v.limit == p and v.limit_ref is not None and v.limit_ref.param == "max_freq_mhz"


@pytest.mark.parametrize(("pitch", "fires"), [(19.999, True), (20.0, False), (20.001, False)])
def test_gap_limit_is_strict_to_the_micrometre(pitch: float, fires: bool) -> None:
    vs, _ = lint(board(), pitch_mm=pitch)
    if not fires:
        assert vs == []
        return
    assert [v.measured for v in vs] == [nm(20)] * 4 and {v.limit for v in vs} == {nm(pitch)}
    assert [v.at for v in vs] == [(nm(20), 0), (nm(20), nm(20)), (0, nm(20)), (0, 0)]
    assert vs[0].cost == pytest.approx((nm(20) - nm(pitch)) / nm(20))  # L0 = 20 mm without parts
    assert "no GND via" in RULE.hint(vs[0]) and RULE.fix_actions(vs[0])[0].tool == "add_via"


def test_a_missing_fence_via_leaves_one_long_gap() -> None:
    vs, _ = lint(board(FENCE[:3]), pitch_mm=10.0)
    assert sorted(v.measured for v in vs) == [nm(20)] * 2 + [nm(40)]


def test_vias_away_from_the_edge_do_not_fence_it() -> None:
    vs, _ = lint(board([(10, 10)]), pitch_mm=10.0)
    (v,) = vs
    assert v.measured == nm(80)  # the whole outline


def test_a_via_that_joins_only_one_pour_layer_does_not_fence() -> None:
    spec = BoardSpec(
        vias=[via(x, y, net="GND", layers=("F.Cu", "In1.Cu")) for x, y in FENCE],
        zones=[zone("F.Cu", "GND", OUT), zone("B.Cu", "GND", OUT)],
        copper=FOUR,
        outline=OUT,
    )
    (v,) = lint(spec, pitch_mm=10.0)[0]
    assert v.measured == nm(80)


def test_a_pour_on_one_layer_only_has_no_fenced_edge() -> None:
    spec = board([])
    spec.zones = spec.zones[:1]
    vs, ctx = lint(spec, pitch_mm=10.0)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_only_the_edge_the_pours_reach_is_judged() -> None:
    spec = board([(1, 10)])
    spec.zones = [zone("F.Cu", "GND", OUT), zone("B.Cu", "GND", rect(0, 0, 10, 20))]
    vs, _ = lint(spec, pitch_mm=10.0)
    assert vs and all(v.at[0] <= nm(13) for v in vs)
    assert max(v.measured for v in vs) < nm(50)


def test_hatched_or_unfilled_pour_is_unknown_not_clean() -> None:
    spec = board([])
    spec.zones = [zone("F.Cu", "GND", OUT), zone("B.Cu", "GND", OUT, hatched=True)]
    vs, ctx = lint(spec, pitch_mm=10.0)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["EMC-EDGE-STITCH:ref_unknown"]
    assert "refill" in ctx.unknowns[0].detail
    spec.zones = [zone("F.Cu", "GND", OUT), Zone(layers=("B.Cu",), outline=OUT, net="GND")]
    vs, ctx = lint(spec, pitch_mm=10.0)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["EMC-EDGE-STITCH:ref_unknown"]


def test_translation_and_file_order_do_not_change_the_findings() -> None:
    base, _ = lint(board(FENCE[:3]), pitch_mm=10.0)
    assert base
    moved, _ = lint(shifted(board(FENCE[:3]), 100.37, -53.113), pitch_mm=10.0)
    assert [(v.measured, v.cost) for v in moved] == [(v.measured, v.cost) for v in base]
    assert [(v.at[0] - nm(100.37), v.at[1] + nm(53.113)) for v in moved] == [v.at for v in base]
    spec = board(tuple(reversed(FENCE[:3])))
    spec.zones.reverse()
    assert lint(spec, pitch_mm=10.0)[0] == base


def test_big_poured_board_is_fast() -> None:
    """100 x 100 mm, four layers, ragged ground pours, a via every 3 mm along the edge."""
    rng = random.Random(5)

    def ragged(inset: float) -> Polygon:
        pts: list[tuple[float, float]] = []
        n = 1000
        for k in range(n):
            t = 4 * k / n
            side, u = int(t), (t % 1) * 100
            wob = inset + (0.4 if k % 2 else 0.0) + rng.random() * 0.01
            pts.append([(u, wob), (100 - wob, u), (100 - u, 100 - wob), (wob, 100 - u)][side])
        return Polygon(np.array([(nm(x), nm(y)) for x, y in pts], dtype=np.int64))

    ring = [(u, 1.0) for u in range(2, 100, 3)] + [(99.0, u) for u in range(2, 100, 3)]
    ring += [(u, 99.0) for u in range(2, 100, 3)] + [(1.0, u) for u in range(2, 100, 3)]
    spec = BoardSpec(
        vias=[via(x, y, net="GND") for x, y in ring],
        zones=[zone(layer, "GND", ragged(0.5)) for layer in FOUR],
        copper=FOUR,
        outline=rect(0, 0, 100, 100),
    )
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params={"pitch_mm": 4.5})
    t0 = time.perf_counter()
    vs = RULE.violations(static, pl, routing, {}, ctx)
    n = RULE.instance_counts(static, pl, routing, {}, ctx, vs)
    took = time.perf_counter() - t0
    assert vs == [] and n[0] >= 1
    assert took < 5.0, f"EMC-EDGE-STITCH took {took:.2f} s"


@pytest.mark.parametrize(
    ("vias", "pitch", "counts"), [(FENCE, 19.999, (4, 4)), (FENCE, 20.0, (4, 0)), (FENCE[:3], 10.0, (3, 3))]
)
def test_every_span_between_fence_vias_is_one_instance(
    vias: Sequence[tuple[float, float]], pitch: float, counts: tuple[int, int]
) -> None:
    static, pl, routing = board(vias).build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params={"pitch_mm": pitch})
    vs = RULE.violations(static, pl, routing, {}, ctx)
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == counts
