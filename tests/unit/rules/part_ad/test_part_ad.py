"""PART-AD: exact synthetic cases, perturbation properties, delta == full, smoke on committed boards."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, full_cost, move_of, placed, prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement, Routing, Track
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.part_ad import PARAMS, PartAd, PartState
from copperlint.rules.registry import REGISTRY

RULE = PartAd()
ROOT = Path(__file__).resolve().parents[4]


def entry(
    pid: str,
    kind: str,
    comps: Sequence[str],
    *,
    boundary: Sequence[str] = (),
    region: Sequence[tuple[float, float]] | None = None,
    status: str = "approved",
) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": pid,
        "kind": kind,
        "components": list(comps),
        "ground_policy": "solid_partitioned",
        "provenance": {"source": "test"},
        "status": status,
    }
    if boundary:
        e["boundary_components"] = list(boundary)
    if region is not None:
        e["region_mm"] = [list(p) for p in region]
    return e


def square(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


ANALOG_SQUARE = square(0, 0, 10, 10)


def by_kind(vs: Sequence[Violation], prefix: str) -> list[Violation]:
    return [v for v in vs if v.discriminator.startswith(prefix)]


def test_registered() -> None:
    assert "PART-AD" in REGISTRY
    assert PARAMS["validity_include_proposed"].default is False


def intruder_board(offset_nm: int) -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """Analog region 10 x 10 mm; digital D1 (2 x 2 mm courtyard) whose left edge is 10 mm + offset."""
    parts = [
        Part("A1", [("1", 0, 0, "N1")], at=(5 * MM, 5 * MM)),
        Part("D1", [("1", 0, 0, "N2")], at=(11 * MM + offset_nm, 5 * MM), half=(MM, MM)),
        Part("D2", [("1", 0, 0, "N3")], at=(30 * MM, 5 * MM)),
    ]
    static, pl, _ = build(parts)
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1"], region=ANALOG_SQUARE),
            entry("DIG", "digital", ["D1", "D2"]),
        ]
    }
    return static, pl, intent


@pytest.mark.parametrize(("offset", "depth"), [(-1, 1), (0, 0), (1, 0), (-1_000, 1_000), (-MM, MM)])
def test_intruder_depth_exact(offset: int, depth: int) -> None:
    static, pl, intent = intruder_board(offset)
    vs, _ = run(RULE, static, pl, intent=intent)
    hits = by_kind(vs, "intruder:")
    if depth == 0:
        assert hits == []
        return
    assert len(hits) == 1
    v = hits[0]
    assert (v.measured, v.refs, v.discriminator) == (depth, ("D1",), "intruder:ANA")
    assert v.cost == pytest.approx(1.0 + depth / (RULE_L0(static)))
    assert v.unit == "mm" and v.limit == 0


def RULE_L0(static: BoardStatic) -> int:
    from copperlint.rules.builtin._soft_common import courtyard_l0

    return courtyard_l0(static)


def test_hint_and_fix() -> None:
    static, pl, intent = intruder_board(-MM)
    v = by_kind(run(RULE, static, pl, intent=intent)[0], "intruder:")[0]
    assert "D1 (digital)" in RULE.hint(v) and "1.0 mm inside the ANALOG region ANA" in RULE.hint(v)
    assert [(f.tool, f.args["ref"]) for f in RULE.fix_actions(v)] == [
        ("move_out", "D1"),
        ("adjust_region", "D1"),
    ]


def test_proposed_ignored_unless_validity_switch() -> None:
    static, pl, intent = intruder_board(-MM)
    for e in intent["partitions"]:
        e["status"] = "proposed"
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert vs == [] and ctx.not_applicable_reason is not None
    ctx2 = RuleContext("PART-AD", 1.0, {}, params={"validity_include_proposed": True})
    from soft_board_builder import simple_facts

    ctx2.facts = simple_facts(static)
    vs2 = RULE.violations(static, pl, Routing(), intent, ctx2)
    assert len(by_kind(vs2, "intruder:")) == 1 and ctx2.not_applicable_reason is None


def test_not_applicable_without_analog_partition() -> None:
    static, pl, intent = intruder_board(-MM)
    intent["partitions"] = [e for e in intent["partitions"] if e["kind"] == "digital"]
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, ctx = run(RULE, static, pl, intent={})
    assert vs == [] and ctx.not_applicable_reason is not None


def test_coordinates_are_kicad_board_frame() -> None:
    """region_mm is in file coordinates: a board whose origin is not zero shifts it."""
    static, pl, intent = intruder_board(-MM)
    from dataclasses import replace

    moved = replace(static, origin=(100 * MM, 50 * MM))
    intent["partitions"][0]["region_mm"] = [[x + 100, y + 50] for x, y in ANALOG_SQUARE]
    vs, _ = run(RULE, moved, pl, intent=intent)
    assert len(by_kind(vs, "intruder:")) == 1


def test_complement_mode_shared_net_is_not_an_intruder() -> None:
    parts = [
        Part("A1", [("1", 0, 0, "N1"), ("2", 0, 0, "SIG")], at=(5 * MM, 5 * MM)),
        Part("C1", [("1", 0, 0, "SIG")], at=(6 * MM, 6 * MM)),  # shares SIG with A1: belongs there
        Part("LED", [("1", 0, 0, "L")], at=(4 * MM, 4 * MM)),  # unrelated
        Part("FAR", [("1", 0, 0, "F")], at=(40 * MM, 40 * MM)),
    ]
    static, pl, _ = build(parts)
    intent = {"partitions": [entry("ANA", "analog", ["A1"], region=ANALOG_SQUARE)]}
    vs, _ = run(RULE, static, pl, intent=intent)
    assert [v.refs for v in by_kind(vs, "intruder:")] == [("LED",)]


def test_exempt_mechanical_role() -> None:
    parts = [Part("A1", [("1", 0, 0, "N1")], at=(5 * MM, 5 * MM)), Part("H1", [], at=(4 * MM, 4 * MM))]
    static, pl, _ = build(parts)
    from soft_board_builder import simple_facts

    facts = simple_facts(static, {static.footprints[1].key: {"role": "mechanical"}})
    intent = {"partitions": [entry("ANA", "analog", ["A1"], region=ANALOG_SQUARE)]}
    assert run(RULE, static, pl, intent=intent, facts=facts)[0] == []
    assert len(run(RULE, static, pl, intent=intent)[0]) == 1


def net_board(x_far: int) -> tuple[BoardStatic, Placement, dict[str, Any]]:
    parts = [
        Part("A1", [("1", 0, 0, "A")], at=(5 * MM, 8 * MM)),
        Part("D1", [("1", 0, 0, "SPI")], at=(-5 * MM, 5 * MM), half=(MM // 4, MM // 4)),
        Part("D2", [("1", 0, 0, "SPI")], at=(x_far, 5 * MM), half=(MM // 4, MM // 4)),
    ]
    static, pl, _ = build(parts)
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1"], region=ANALOG_SQUARE),
            entry("DIG", "digital", ["D1", "D2"]),
        ]
    }
    return static, pl, intent


def test_net_crossing_length_is_exact() -> None:
    static, pl, intent = net_board(5 * MM)  # D2 itself inside the region; the edge covers x = 0..5 mm
    vs, _ = run(RULE, static, pl, intent=intent)
    nets = by_kind(vs, "net:")
    assert [(v.measured, v.nets, v.discriminator) for v in nets] == [(5 * MM, ("SPI",), "net:SPI:ANA")]
    assert nets[0].refs == ("D1", "D2")
    static, pl, intent = net_board(15 * MM)
    nets = by_kind(run(RULE, static, pl, intent=intent)[0], "net:")
    assert [v.measured for v in nets] == [10 * MM]


@pytest.mark.parametrize(("x_far", "fires"), [(MM // 2 - 1, False), (MM // 2, False), (MM // 2 + 1, True)])
def test_min_net_inside_is_strict(x_far: int, fires: bool) -> None:
    # the edge from D1 (x = -5 mm) to D2 is inside the square from x = 0 to x_far
    static, pl, intent = net_board(x_far)
    nets = by_kind(run(RULE, static, pl, intent=intent)[0], "net:")
    assert bool(nets) is fires
    if fires:
        assert nets[0].measured == x_far


def test_net_in_routed_copy_follows_the_copper() -> None:
    from dataclasses import replace

    from soft_board_builder import simple_facts

    from copperlint.copper import CopperModel
    from copperlint.core.model import StackLayer, StackUp

    static, pl, intent = net_board(15 * MM)
    static = replace(
        static,
        stackup=StackUp((StackLayer("F.Cu", "copper"), StackLayer("B.Cu", "copper")), 1_600_000),
    )
    facts = simple_facts(static)
    assert by_kind(run(RULE, static, pl, intent=intent, facts=facts)[0], "net:")[0].measured == 10 * MM
    pads = [(-5 * MM, 5 * MM), (15 * MM, 5 * MM)]
    # detour below the square (y = -3 mm) instead of straight across
    pts = [pads[0], (-5 * MM, -3 * MM), (15 * MM, -3 * MM), pads[1]]
    tracks = tuple(Track(a, b, 200_000, "F.Cu", "SPI") for a, b in zip(pts, pts[1:], strict=False))
    routing = Routing(tracks=tracks)
    ctx = RuleContext("PART-AD", 1.0, {}, facts=facts)
    ctx.copper = CopperModel(static, pl, routing)
    assert ctx.copper.net("SPI").routing_state() == "fully_connected"
    assert by_kind(RULE.violations(static, pl, routing, intent, ctx), "net:") == []
    # a straight copper run across the square is measured as copper (and frozen)
    straight = Routing(tracks=(Track(pads[0], pads[1], 200_000, "F.Cu", "SPI"),))
    ctx2 = RuleContext("PART-AD", 1.0, {}, facts=facts)
    ctx2.copper = CopperModel(static, pl, straight)
    hit = by_kind(RULE.violations(static, pl, straight, intent, ctx2), "net:")
    assert [(v.measured, v.extra["routed"]) for v in hit] == [(10 * MM, True)]
    assert RULE.fix_actions(hit[0])[0].tool == "reroute_hint"
    state = RULE.prepare(static, pl, straight, intent, ctx2)
    moved = RULE.delta_cost(state, move_of(pl, 2, x=-20 * MM))  # D2 leaves; the copper stays
    assert moved.soft == 0.0


@pytest.mark.parametrize(
    ("boundary_of", "fires"),
    [
        (("DIG",), True),  # isolator listed on the digital side only: the net is foreign to the analog square
        (("ANA",), False),  # the analog partition's own boundary part: the net is local to it
        (("ANA", "DIG"), False),
    ],
)
def test_only_own_boundary_parts_make_a_net_local(boundary_of: tuple[str, ...], fires: bool) -> None:
    from part_ad_support import isolator_board

    static, pl, intent = isolator_board(boundary_of)
    nets = by_kind(run(RULE, static, pl, intent=intent)[0], "net:")
    got = [(v.measured, v.nets, v.discriminator) for v in nets]
    assert got == ([(10 * MM, ("SPI",), "net:SPI:ANA")] if fires else [])


def boundary_board(x_nm: int) -> tuple[BoardStatic, Placement, dict[str, Any]]:
    parts = [
        Part("A1", [("1", 0, 0, "A")], at=(5 * MM, 5 * MM)),
        Part("D1", [("1", 0, 0, "D")], at=(15 * MM, 5 * MM)),
        Part("B1", [("1", 0, 0, "B")], at=(x_nm, 5 * MM), half=(MM, MM)),
    ]
    static, pl, _ = build(parts)
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1"], boundary=["B1"], region=ANALOG_SQUARE),
            entry("DIG", "digital", ["D1"], region=square(10, 0, 20, 10)),
        ]
    }
    return static, pl, intent


def test_boundary_part_straddling_is_clean() -> None:
    static, pl, intent = boundary_board(10 * MM)
    assert by_kind(run(RULE, static, pl, intent=intent)[0], "boundary:") == []


@pytest.mark.parametrize(("extra", "fires"), [(-1, False), (0, False), (1, True), (500_000, True)])
def test_boundary_tolerance_strict(extra: int, fires: bool) -> None:
    # the part's right edge sits (1 mm + extra) inside the analog region, its centre at 10 - 1 - 1 - extra
    x = 8 * MM - extra
    static, pl, intent = boundary_board(x)
    hits = by_kind(run(RULE, static, pl, intent=intent)[0], "boundary:")
    assert (len(hits) == 1) is fires
    if fires:
        v = hits[0]
        assert v.measured == MM + extra and v.limit == MM
        assert v.cost == pytest.approx(extra / MM)
        assert RULE.fix_actions(v)[0].tool == "move_to"
        assert "boundary of ANA" in RULE.hint(v)


def derived_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    parts = [
        Part("A1", [("1", 0, 0, "A1")], at=(0, 0), half=(MM, MM)),
        Part("A2", [("1", 0, 0, "A2")], at=(3 * MM, 0), half=(MM, MM)),  # gap 1 mm to A1
        Part("A3", [("1", 0, 0, "A3")], at=(30 * MM, 0), half=(MM, MM)),  # second cluster
        Part("D1", [("1", 0, 0, "D1")], at=(1_500_000, 0), half=(MM // 2, MM // 2)),  # inside hull of A1+A2
        Part("D2", [("1", 0, 0, "D2")], at=(15 * MM, 0), half=(MM // 2, MM // 2)),  # between the clusters
    ]
    static, pl, _ = build(parts)
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1", "A2", "A3"]),
            entry("DIG", "digital", ["D1", "D2"]),
        ]
    }
    return static, pl, intent


def test_hulls_are_per_cluster() -> None:
    static, pl, intent = derived_board()
    vs, _ = run(RULE, static, pl, intent=intent)
    assert [(v.refs, v.discriminator) for v in by_kind(vs, "intruder:")] == [(("D1",), "intruder:ANA")]


def test_link_gap_merges_clusters() -> None:
    static, pl, intent = derived_board()
    ctx = RuleContext("PART-AD", 1.0, {}, params={"link_gap_mm": 30.0})
    from soft_board_builder import simple_facts

    ctx.facts = simple_facts(static)
    vs = RULE.violations(static, pl, Routing(), intent, ctx)
    assert sorted(v.refs[0] for v in by_kind(vs, "intruder:ANA")) == ["D1", "D2"]


def test_tiny_partition_has_no_derived_region() -> None:
    static, pl, intent = derived_board()
    intent["partitions"][0]["components"] = ["A1"]
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert by_kind(vs, "intruder:") == []
    assert [u.kind for u in ctx.unknowns if u.kind.startswith("PART-AD")] == ["PART-AD:tiny_partition"]


def test_swapping_kinds_mirrors_the_intruders() -> None:
    parts = [
        Part("A1", [("1", 0, 0, "N1")], at=(0, 0), half=(2 * MM, 2 * MM)),
        Part("A2", [("1", 0, 0, "N2")], at=(3 * MM, 0), half=(2 * MM, 2 * MM)),
        Part("D1", [("1", 0, 0, "N3")], at=(20 * MM, 0), half=(2 * MM, 2 * MM)),
        Part("D2", [("1", 0, 0, "N4")], at=(23 * MM, 0), half=(2 * MM, 2 * MM)),
        Part("X1", [("1", 0, 0, "N5")], at=(1 * MM, 0), half=(MM // 2, MM // 2)),
        Part("Y1", [("1", 0, 0, "N6")], at=(21 * MM, 0), half=(MM // 2, MM // 2)),
    ]
    static, pl, _ = build(parts)
    a = {"partitions": [entry("P", "analog", ["A1", "A2", "Y1"]), entry("Q", "digital", ["D1", "D2", "X1"])]}
    b = {"partitions": [entry("P", "digital", ["A1", "A2", "Y1"]), entry("Q", "analog", ["D1", "D2", "X1"])]}
    va = sorted((v.refs, v.measured, v.discriminator) for v in run(RULE, static, pl, intent=a)[0])
    vb = sorted((v.refs, v.measured, v.discriminator) for v in run(RULE, static, pl, intent=b)[0])
    assert va == vb and len(va) > 0


def test_net_rename_changes_nothing() -> None:
    static, pl, intent = net_board(15 * MM)
    a = [(v.measured, v.cost, v.refs) for v in run(RULE, static, pl, intent=intent)[0]]
    parts = [
        Part("A1", [("1", 0, 0, "zz")], at=(5 * MM, 8 * MM)),
        Part("D1", [("1", 0, 0, "bus")], at=(-5 * MM, 5 * MM), half=(MM // 4, MM // 4)),
        Part("D2", [("1", 0, 0, "bus")], at=(15 * MM, 5 * MM), half=(MM // 4, MM // 4)),
    ]
    static2, pl2, _ = build(parts)
    b = [(v.measured, v.cost, v.refs) for v in run(RULE, static2, pl2, intent=intent)[0]]
    assert a == b


# ------------------------------------------------------------------ delta == full


def mixed_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    parts = [
        Part("A1", [("1", 0, 0, "N1"), ("2", MM, 0, "N2")], at=(0, 0), half=(MM, MM)),
        Part("A2", [("1", 0, 0, "N2"), ("2", MM, 0, "N5")], at=(4 * MM, 0), half=(MM, MM)),
        Part("A3", [("1", 0, 0, "N6")], at=(0, 4 * MM), half=(MM, MM)),
        Part("D1", [("1", 0, 0, "N3"), ("2", MM, 0, "N4")], at=(12 * MM, 0), half=(MM, MM)),
        Part("D2", [("1", 0, 0, "N3"), ("2", 0, MM, "N7")], at=(12 * MM, 5 * MM), half=(MM, MM)),
        Part("D3", [("1", 0, 0, "N4"), ("2", 0, MM, "N7"), ("3", 0, 0, "GND")], at=(16 * MM, 2 * MM)),
        Part("B1", [("1", 0, 0, "N5"), ("2", MM, 0, "N4")], at=(7 * MM, 0), half=(MM, MM)),
        Part("U1", [("1", 0, 0, "N3"), ("2", 0, 0, "N1"), ("3", 0, 0, "GND")], at=(6 * MM, 6 * MM)),
        Part("U2", [("1", 0, 0, "N8"), ("2", 0, 0, "N7")], at=(2 * MM, -5 * MM)),
    ]
    static, pl, _ = build(parts)
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1", "A2", "A3"], boundary=["B1"]),
            entry("DIG", "digital", ["D1", "D2", "D3"]),
        ]
    }
    return static, pl, intent


MOVE = st.tuples(
    st.integers(0, 8),
    st.integers(-8, 24),
    st.integers(-8, 12),
    st.sampled_from([0, 90_000, 180_000, 45_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, intent = mixed_board()
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent)


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=6))
def test_apply_equals_rebuild_and_shaping_tracks(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, intent = mixed_board()
    state = prepared(RULE, static, pl, intent=intent)
    cur = pl
    shaping = RULE.shaping_total(state)
    for r, x, y, rot, sd in seq:
        mv = move_of(cur, r, x=x * MM, y=y * MM, rot=rot, side=sd)
        shaping += RULE.shaping(state, mv)
        state = RULE.apply(state, mv)
        cur = placed(cur, mv)
    fresh = prepared(RULE, static, cur, intent=intent)
    assert isinstance(state, PartState) and isinstance(fresh, PartState)
    assert state.totals == fresh.totals
    assert state.intr == fresh.intr and state.netin == fresh.netin and state.bdist == fresh.bdist
    assert shaping == pytest.approx(RULE.shaping_total(fresh), abs=1e-9)


def test_moving_an_uninvolved_part_changes_nothing() -> None:
    static, pl, intent = mixed_board()
    state = prepared(RULE, static, pl, intent=intent)
    far = move_of(pl, 8, x=500 * MM, y=500 * MM)  # U2: no net crosses a region, far from everything
    assert RULE.delta_cost(state, far).soft == 0.0


def test_translation_and_rot90_invariance() -> None:
    static, pl, intent = mixed_board()
    base = [(v.measured, v.cost, v.refs, v.discriminator) for v in run(RULE, static, pl, intent=intent)[0]]
    assert base
    shifted = Placement(pl.x + 1_234_567, pl.y - 7_654_321, pl.rot, pl.side, pl.locked, pl.outline)
    got = [
        (v.measured, v.cost, v.refs, v.discriminator) for v in run(RULE, static, shifted, intent=intent)[0]
    ]
    assert got == base
    rot = Placement(-pl.y, pl.x, (pl.rot + 90_000) % 360_000, pl.side, pl.locked, pl.outline)
    got = [(v.measured, v.cost, v.refs, v.discriminator) for v in run(RULE, static, rot, intent=intent)[0]]
    assert got == base


def test_instance_counts() -> None:
    static, pl, intent = mixed_board()
    vs, ctx = run(RULE, static, pl, intent=intent)
    checked, fired = RULE.instance_counts(static, pl, Routing(), intent, ctx, vs)
    assert fired == len(vs) and checked >= fired > 0


# ------------------------------------------------------------------ committed boards


def intent_for(static: BoardStatic) -> dict[str, Any]:
    refs = [fp.ref for fp in static.footprints]
    refs = sorted({r for r in refs if sum(1 for fp in static.footprints if fp.ref == r) == 1})
    third = len(refs) // 3
    return {
        "partitions": [
            entry("ANA", "analog", refs[:third]),
            entry("DIG", "digital", refs[third : 2 * third]),
        ]
    }


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    intent = intent_for(res.static)
    a, _ = run(RULE, res.static, res.placement, res.routing, intent=intent)
    b, _ = run(RULE, res.static, res.placement, res.routing, intent=intent)
    assert a == b
    assert full_cost(a) >= 0.0
    state = prepared(RULE, res.static, res.placement, intent=intent)
    row = len(res.static.footprints) // 2
    mv = move_of(res.placement, row, x=int(res.placement.x[row]) + 3 * MM)
    after = placed(res.placement, mv)
    d = RULE.delta_cost(state, mv).soft
    full = full_cost(run(RULE, res.static, after, res.routing, intent=intent)[0]) - full_cost(a)
    assert d == pytest.approx(full, abs=1e-9)


def test_exact_fallback_matches_the_kernel_and_survives_huge_segments() -> None:
    import numpy as np

    from copperlint.core.model import Polygon
    from copperlint.rules.builtin.part_ad import _covered_exact, _seg_inside, make_region

    region = make_region([Polygon(np.array([[0, 0], [10 * MM, 0], [10 * MM, 10 * MM], [0, 10 * MM]]))])
    assert region is not None
    for a, b in [
        ((-5 * MM, 5 * MM), (5 * MM, 5 * MM)),
        ((-5 * MM, -5 * MM), (15 * MM, 15 * MM)),
        ((0, 0), (10 * MM, 0)),
        ((3 * MM, 3 * MM), (4 * MM, 7 * MM)),
        ((-5 * MM, 20 * MM), (30 * MM, 20 * MM)),
    ]:
        assert abs(_covered_exact(a, b, region.rings) - _seg_inside((*a, *b, -1, -1), region)) <= 1
    far = (900_000_000, 1_000_000_007)
    assert _seg_inside((-far[0], -far[1], far[0], far[1] + 13, -1, -1), region) > 0


def test_repeated_move_is_evaluated_once_per_state() -> None:
    static, pl, intent = intruder_board(MM)
    state = prepared(RULE, static, pl, intent=intent)
    move = move_of(pl, 1, x=8 * MM, y=5 * MM)
    first = RULE.apply(state, move)
    assert RULE.apply(state, move) is first
    assert isinstance(first, PartState)
    assert first.last == []
