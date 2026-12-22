"""The zone builder: scanline cells, relations, windows, masks, cost-only pairs, the aux section."""

from __future__ import annotations

import math
import random
from typing import Any

import numpy as np
import pytest
from part_ad_support import _complement_board, entry, mixed_board, ranked_board
from soft_board_builder import MM, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper.kernels import Ring
from copperlint.core.model import Polygon, Routing
from copperlint.intent.zone_params import DEFAULT_ZONE_MULT, ZoneParams, intent_zone_params, read_zone_params
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import gnd_policy as gp
from copperlint.rules.builtin import part_ad as pa
from copperlint.rules.builtin._signal import speed_rank
from copperlint.rules.engine import active_rules
from copperlint.rules.registry import REGISTRY, RuleSet
from copperlint.solver.route import zones as zmod
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.zones import (
    YIELD_TAG,
    ZONES_TAG,
    build_zones,
    gate_mask,
    insert_section,
    polygon_mask,
    quiet_first,
    ring_spans,
    to_runs,
    window_mask,
    yield_permille,
)

GRID = Grid(-4 * MM, -8 * MM, 100_000, 260, 200)
"""Covers the code-built boards (parts between 0 and 20 mm)."""
LAYERS = (0, 1)


def crossing_rule(
    monkeypatch: pytest.MonkeyPatch, own: frozenset[str] = frozenset(), w_q16: int = 3 * 65536
) -> None:
    """Stand in for the crossing rule: weight 3, no crossing allowed, ``own`` nets with a limit of their
    own."""
    monkeypatch.setattr(zmod, "_crossing_rule", lambda *a, **k: zmod._Cross(w_q16, 0, lambda n: n in own))


def build(make: Any, mode: str = "wall", **kw: Any):  # noqa: ANN201
    static, pl, it = make()
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static,
        pl,
        kw.pop("intent", it),
        grid=GRID,
        layers=LAYERS,
        nets=nets,
        facts=simple_facts(static),
        params=ZoneParams(mode=mode),
        **kw,
    )
    return static, pl, it, nets, plan


# --------------------------------------------------------------------------- scanline


def _random_polygon(rng: random.Random, grid: Grid) -> Polygon:
    """A star-shaped (often concave) polygon whose vertices sit on a 50 um lattice, so vertices and edges
    meet cell centres often."""
    n = rng.randrange(3, 12)
    cx, cy = grid.x0 + 20 * grid.p, grid.y0 + 15 * grid.p
    pts: list[tuple[int, int]] = []
    for k in range(n):
        a = 2 * math.pi * k / n
        r = rng.choice([3, 5, 8, 12]) * grid.p // 2
        pts.append(
            (cx + int(r * math.cos(a)) // 50_000 * 50_000, cy + int(r * math.sin(a)) // 50_000 * 50_000)
        )
    pts = [q for i, q in enumerate(pts) if q != pts[i - 1]]
    return Polygon(np.array(pts if len(pts) >= 3 else [(0, 0), (1, 0), (0, 1)], dtype=np.int64))


def test_scanline_membership_equals_ring_contains_on_random_polygons() -> None:
    rng = random.Random(7)
    for _ in range(60):
        p = rng.choice([50_000, 100_000, 130_000])
        grid = Grid(rng.randrange(-300_000, 300_000), rng.randrange(-300_000, 300_000), p, 40, 30)
        poly = _random_polygon(rng, grid)
        ring = Ring(poly)
        mask = polygon_mask([poly], grid)
        for j in range(grid.ny):
            for i in range(grid.nx):
                centre = (grid.x0 + i * p, grid.y0 + j * p)
                assert bool(mask[j, i]) == (ring.contains(centre) > 0), (poly.pts.tolist(), centre)


def test_cells_on_the_outline_are_not_inside() -> None:
    grid = Grid(0, 0, 100_000, 10, 10)
    square = Polygon(
        np.array([(200_000, 200_000), (600_000, 200_000), (600_000, 600_000), (200_000, 600_000)])
    )
    mask = polygon_mask([square], grid)
    assert mask.sum() == 3 * 3  # centres at 0.3 .. 0.5 mm; those on the four edges (0.2, 0.6) are outline
    assert not mask[2, 2] and not mask[6, 6] and mask[3, 3] and mask[5, 5]
    assert ring_spans([(0, 0)], grid) == {}


def test_union_of_several_rings_and_runs_round_trip() -> None:
    grid = Grid(0, 0, 100_000, 20, 6)
    a = Polygon(np.array([(100_000, 50_000), (500_000, 50_000), (500_000, 450_000), (100_000, 450_000)]))
    b = Polygon(
        np.array([(1_100_000, 50_000), (1_500_000, 50_000), (1_500_000, 450_000), (1_100_000, 450_000)])
    )
    mask = polygon_mask([a, b], grid)
    runs = to_runs(mask)
    rebuilt = np.zeros(mask.size, dtype=bool)
    last = -1
    for start, length in runs:
        assert length >= 1 and start > last  # ascending, disjoint
        rebuilt[start : start + length] = True
        last = start + length - 1
    assert (rebuilt.reshape(mask.shape) == mask).all()
    assert len(runs) == 2 * 4  # four rows (y = 0.1 .. 0.4 mm), two runs each, none merged across the gap


def test_the_gate_band_cannot_be_jumped_by_a_king_move() -> None:
    rng = random.Random(3)
    for _ in range(20):
        grid = Grid(0, 0, 100_000, 40, 30)
        mask = polygon_mask([_random_polygon(rng, grid)], grid)
        gate = gate_mask(mask)
        assert not (gate & ~mask).any()
        for j in range(grid.ny):
            for i in range(grid.nx):
                if not mask[j, i]:
                    continue
                around = [
                    mask[j + dj, i + di]
                    for dj in (-1, 0, 1)
                    for di in (-1, 0, 1)
                    if (di or dj) and 0 <= i + di < grid.nx and 0 <= j + dj < grid.ny
                ]
                # an interior cell with a neighbour outside is a gate cell; any other has none outside
                assert bool(gate[j, i]) == (not all(around))


# --------------------------------------------------------------------------- parameters


def test_zone_params_defaults_and_values() -> None:
    assert read_zone_params({}) == (ZoneParams(), ())
    assert ZoneParams().mode == "off" and ZoneParams().zone_mult == DEFAULT_ZONE_MULT
    assert ZoneParams().commit_order == "plan"
    zp, errors = read_zone_params(
        {
            "zone_mode": "wall",
            "zone_wall_min_speed": 2,
            "yield_by_speed": "slower",
            "zone_mult": 4000,
            "yield_commit_order": "quiet_first",
        }
    )
    assert (zp.mode, zp.wall_min_speed, zp.yield_by_speed, zp.zone_mult, zp.commit_order) == (
        "wall",
        2,
        "slower",
        4000,
        "quiet_first",
    ) and not errors


@pytest.mark.parametrize(
    "bad",
    [
        {"zone_mode": "hard"},
        {"zone_wall_min_speed": 4},
        {"zone_wall_min_speed": True},
        {"yield_by_speed": "fastest"},
        {"zone_mult": -1},
        {"zone_mult": 1 << 25},
        {"zone_mult": 1.5},
        {"yield_commit_order": "factor"},
    ],
)
def test_bad_zone_params_are_reported_and_keep_their_default(bad: dict[str, Any]) -> None:
    zp, errors = read_zone_params(bad)
    assert len(errors) == 1 and zp == ZoneParams()


def test_intent_zone_params_merge_approved_entries_in_file_order() -> None:
    entries = [
        {"status": "approved", "params": {"zone_mode": "cost", "zone_mult": 100}},
        {"status": "proposed", "params": {"zone_mode": "off"}},
        {"status": "approved", "params": {"zone_mode": "wall"}},
    ]
    zp, errors = intent_zone_params({"routing": entries})
    assert (zp.mode, zp.zone_mult, errors) == ("wall", 100, ())
    assert intent_zone_params({"routing": entries}, include_proposed=True)[0].mode == "wall"
    assert intent_zone_params({})[0] == ZoneParams()


# --------------------------------------------------------------------------- relations and masks


@pytest.mark.parametrize("make", [mixed_board, _complement_board])
def test_relation_table_equals_part_ad_foreign_lists(make: Any) -> None:
    static, pl, it, nets, plan = build(make)
    assert plan is not None
    foreign = pa.foreign_nets(static, pl, it, RuleContext("PART-AD", 1.0, {}, facts=simple_facts(static)))
    for pid, per in plan.relations.items():
        if pid.startswith("body:"):
            continue
        assert tuple(n for n, r in per.items() if r == "foreign") == tuple(
            n for n in foreign[pid] if n in nets
        )
    ids = [z.id for z in plan.zones]
    assert ids == sorted(i for i in ids if not i.startswith("body:")) + sorted(
        i for i in ids if i.startswith("body:")
    )  # partitions by id, then bodies


def test_foreign_nets_are_walled_inside_and_crossing_nets_on_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crossing_rule(monkeypatch)
    _static, _pl, _it, nets, plan = build(mixed_board)
    assert plan is not None
    by = {n.net: n for n in plan.nets}
    ana = next(z for z in plan.zones if z.id == "ANA")
    bit = 1 << ana.index
    assert by["N3"].wall_in & bit and not by["N3"].price_in & bit  # foreign to ANA
    assert (
        by["N1"].wall_gate & bit and not by["N1"].wall_in & bit
    )  # crossing: free inside, walled on the gate
    n2 = by["N2"]
    assert not (n2.wall_in | n2.wall_gate | n2.price_in | n2.price_gate) & bit  # own: free
    assert [n.net for n in plan.nets] == nets  # the kernel's net order
    for n in plan.nets:
        assert not n.wall_in & n.price_in and not n.wall_gate & n.price_gate
        assert len(n.mst_q16) == len(plan.zones)


def test_every_zone_is_on_every_track_layer_and_window_cells_are_outside_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crossing_rule(monkeypatch)
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    assert {z.layer_mask for z in plan.zones} == {0b11}
    ana = next(z for z in plan.zones if z.id == "ANA")
    assert ana.window_cells > 0
    gate_cells = {s + k for s, n in ana.gate for k in range(n)}
    win_cells = {s + k for s, n in ana.window for k in range(n)}
    assert not gate_cells & win_cells  # a window opens the band
    assert ana.cells == sum(n for _, n in ana.interior)


def test_a_partition_with_no_window_prices_its_crossing_nets_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crossing_rule(monkeypatch)
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    dig = next(z for z in plan.zones if z.id == "DIG")
    assert dig.window_cells == 0
    pairs = {(c.net, c.zone, c.reason) for c in plan.cost_only}
    assert ("N3", "DIG", "no_window") in pairs and ("N4", "DIG", "no_window") in pairs
    by = {n.net: n for n in plan.nets}
    assert by["N4"].price_gate & (1 << dig.index) and not by["N4"].wall_gate & (1 << dig.index)
    assert any("N4" in n and "no crossing window" in n for n in plan.notes)


def test_a_foreign_net_with_a_pad_inside_is_priced_with_a_note() -> None:
    _static, _pl, _it, _nets, plan = build(_complement_board)
    assert plan is not None
    assert ("L", "ANA", "pin_inside") in {(c.net, c.zone, c.reason) for c in plan.cost_only}
    by = {n.net: n for n in plan.nets}
    assert by["L"].price_in == 1 and by["L"].wall_in == 0
    assert any("net L" in n and "a pad of the net lies" in n for n in plan.notes)
    assert by["L"].mst_q16[0] > 0  # the pad MST runs inside the region: PART-AD already charges it


def test_cost_mode_prices_every_pair_and_lists_none_as_cost_only(monkeypatch: pytest.MonkeyPatch) -> None:
    crossing_rule(monkeypatch)
    _static, _pl, _it, _nets, plan = build(mixed_board, "cost")
    assert plan is not None and plan.mode == "cost"
    assert all(n.wall_in == 0 and n.wall_gate == 0 for n in plan.nets)
    assert any(n.price_in for n in plan.nets) and any(n.price_gate for n in plan.nets)
    assert plan.cost_only == ()


def test_wall_min_speed_prices_slower_foreign_nets_when_ranks_are_given() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
        params=ZoneParams(mode="wall", wall_min_speed=2), speed_rank={"N3": 1, "N7": 3},
    )  # fmt: skip
    assert plan is not None
    by = {n.net: n for n in plan.nets}
    ana = 1 << next(z.index for z in plan.zones if z.id == "ANA")
    assert by["N3"].price_in & ana and not by["N3"].wall_in & ana  # rank 1 < 2: priced
    assert by["N7"].wall_in & ana  # rank 3: walled
    assert ("N3", "ANA", "speed") in {(c.net, c.zone, c.reason) for c in plan.cost_only}


def test_min_speed_without_ranks_uses_the_signal_ranks_and_a_quiet_net_is_not_slow() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    facts = simple_facts(static)
    ctx = RuleContext("PART-AD", 1.0, {}, facts=facts)
    ranks = speed_rank(static, it, ctx)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
        params=ZoneParams(mode="wall", wall_min_speed=1),
    )  # fmt: skip
    assert plan is not None
    ana = 1 << next(z.index for z in plan.zones if z.id == "ANA")
    by = {n.net: n for n in plan.nets}
    for n in zmod_foreign(plan, "ANA"):
        priced = bool(by[n].price_in & ana)
        assert priced == (ranks[n] < 1)  # rank 0 (quiet) is priced at min speed 1, never walled as rank 1
    # a partial map overrides only the nets it lists
    part = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
        params=ZoneParams(mode="wall", wall_min_speed=2), speed_rank={"N3": 3},
    )  # fmt: skip
    assert part is not None
    pby = {n.net: n for n in part.nets}
    assert pby["N3"].wall_in & ana


def zmod_foreign(plan: Any, zid: str) -> list[str]:
    return sorted(n for n, r in plan.relations[zid].items() if r == "foreign")


def test_a_rule_that_is_off_builds_no_zone_and_the_engines_weight_is_used() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    facts = simple_facts(static)
    rs = RuleSet.from_registry(REGISTRY, (), "0.0.1")

    def plan_for(intent: dict[str, Any]) -> Any:
        act = {a.rule.id: a for a in active_rules(rs, intent, Routing())}
        return build_zones(
            static, pl, intent, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
            params=ZoneParams(mode="wall"), active=act,
        )  # fmt: skip

    on = plan_for(it)
    assert on is not None
    ad = {a.rule.id: a for a in active_rules(rs, it, Routing())}["PART-AD"]
    ana = next(z for z in on.zones if z.id == "ANA")
    assert ana.w_q16 == round(ad.weight * 65536) and ad.weight != 1.0
    prio = {"priorities": {"rules": {"PART-AD": "off", "AN-DIG-UNDER": "off"}}}
    off = plan_for({**it, **prio})
    assert off is not None and off.zones == () and off.aux_section() == []
    assert any("PART-AD is off" in n for n in off.notes) and any(
        "AN-DIG-UNDER is off" in n for n in off.notes
    )
    part_off = plan_for({**it, "priorities": {"rules": {"PART-AD": "off"}}})
    assert part_off is not None and all(z.kind == "body" for z in part_off.zones)


def test_ruleset_parameter_overrides_reach_the_zones() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    rs = RuleSet.from_registry(REGISTRY, (), "0.0.1").with_param_overrides(
        {"PART-AD": {"min_net_inside_mm": 2.0}}
    )
    act = {a.rule.id: a for a in active_rules(rs, it, Routing())}
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
        params=ZoneParams(mode="wall"), active=act,
    )  # fmt: skip
    assert plan is not None
    assert next(z for z in plan.zones if z.id == "ANA").min_nm == 2_000_000


def test_a_net_with_a_crossing_limit_of_its_own_is_priced_not_walled(monkeypatch: pytest.MonkeyPatch) -> None:
    crossing_rule(monkeypatch, own=frozenset({"N1"}))
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    ana = 1 << next(z.index for z in plan.zones if z.id == "ANA")
    by = {n.net: n for n in plan.nets}
    assert by["N1"].price_gate & ana and not by["N1"].wall_gate & ana
    assert ("N1", "ANA", "net_limit") in {(c.net, c.zone, c.reason) for c in plan.cost_only}
    assert any("net N1" in n and "limit of its own" in n for n in plan.notes)


def test_without_a_crossing_rule_there_is_no_gate_wall_and_the_weight_word_is_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(zmod, "CROSSING_RULE", "NO-SUCH-RULE")
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    assert all(n.wall_gate == 0 and n.price_gate == 0 for n in plan.nets)
    assert all(z.w_cross_q16 == 0 and z.limit == 0 for z in plan.zones)
    assert any("no crossing rule is registered" in n for n in plan.notes)


def test_a_per_net_body_allowance_makes_that_pair_cost_only() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    facts = simple_facts(static)
    base = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert base is not None
    body = next(z for z in base.zones if z.kind == "body")
    net = sorted(base.relations[body.id])[0]
    assert next(n for n in base.nets if n.net == net).wall_in & (1 << body.index)
    lim = {
        "id": "L1", "rule": "AN-DIG-UNDER", "param": "max_under_mm", "value": 3.0, "on": {"net": net},
        "provenance": {"source": "test"}, "status": "approved",
    }  # fmt: skip
    row = {"limits": [lim]}
    plan = build_zones(
        static, pl, {**it, **row}, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
        params=ZoneParams(mode="wall"),
    )  # fmt: skip
    assert plan is not None
    assert (net, body.id, "net_limit") in {(c.net, c.zone, c.reason) for c in plan.cost_only}


def test_insert_section_keeps_tags_ascending() -> None:
    aux = [1, 2, 7, 8, 3, 1, 9, 5, 2, 4, 4, 16, 1, 0]
    got = insert_section(aux, [4, 3, 1, 2, 3])
    assert got == [1, 2, 7, 8, 3, 1, 9, 4, 3, 1, 2, 3, 5, 2, 4, 4, 16, 1, 0]
    assert insert_section([], [4, 1, 0]) == [4, 1, 0]
    assert insert_section(aux, []) == aux
    assert insert_section([1, 1, 5], [4, 0]) == [1, 1, 5, 4, 0]
    with pytest.raises(ValueError):
        insert_section([4, 0], [4, 0])


def test_intent_overrides_reach_the_zones() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)

    def zones(intent: dict[str, Any]) -> Any:
        plan = build_zones(
            static, pl, intent, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
            params=ZoneParams(mode="wall"),
        )  # fmt: skip
        assert plan is not None
        return {z.id: z for z in plan.zones}

    prov = {"source": "test"}
    wide = {
        **it,
        "rules": {
            "PART-AD": {"params": {"min_net_inside_mm": 1.5}, "provenance": prov, "status": "approved"},
            "GND-POLICY": {"params": {"bridge_margin_mm": 2.5}, "provenance": prov, "status": "approved"},
        },
    }
    assert zones(it)["ANA"].min_nm == 500_000 and zones(wide)["ANA"].min_nm == 1_500_000
    assert zones(wide)["ANA"].window_cells > zones(it)["ANA"].window_cells


def test_a_ground_domain_bridge_part_opens_a_window() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    facts = simple_facts(static)
    gd = {
        "id": "GD1", "provenance": {"source": "test"}, "status": "approved",
        "domains": [{"name": "a", "role": "digital", "nets": ["N3"]}, {"name": "b", "nets": ["N4"]}],
        "bridge": {"parts": ["D3"]},
    }  # fmt: skip
    plan = build_zones(
        static, pl, {**it, "ground_domains": [gd]}, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
        params=ZoneParams(mode="wall"),
    )  # fmt: skip
    assert plan is not None
    assert next(z for z in plan.zones if z.id == "DIG").window_cells > 0  # DIG's kind is the domain's role
    assert next(z for z in plan.zones if z.id == "ANA").window_cells > 0  # its own boundary part B1 stays


def test_body_zones_close_foreign_digital_nets_over_a_converter() -> None:
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    body = [z for z in plan.zones if z.kind == "body"]
    assert body and all(z.gate == () and z.window == () for z in body)
    for z in body:
        assert z.min_nm == 0 and z.l0_nm == 1_000_000  # allowance 0, denominator max(allowance, 1 mm)
        assert set(plan.relations[z.id].values()) == {"foreign"}


# --------------------------------------------------------------------------- the aux section


def test_off_builds_nothing_and_a_board_without_partitions_has_no_section() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    facts = simple_facts(static)
    assert (
        build_zones(static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams())
        is None
    )
    bare = build_zones(
        static, pl, {}, grid=GRID, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert bare is not None and bare.zones == () and bare.aux_section() == [] and bare.payload() == []
    none = build_zones(
        static, pl, it, grid=GRID, layers=(), nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert none is None


def test_aux_section_layout_and_two_runs_give_the_same_words(monkeypatch: pytest.MonkeyPatch) -> None:
    crossing_rule(monkeypatch)
    _static, _pl, _it, nets, plan = build(mixed_board)
    again = build(mixed_board)[4]
    assert plan is not None and again is not None
    words = plan.aux_section()
    assert words == again.aux_section() and plan.summary() == again.summary()
    assert words[0] == ZONES_TAG and words[1] == len(words) - 2
    body = words[2:]
    assert body[:4] == [len(plan.zones), 2, DEFAULT_ZONE_MULT, GRID.p]
    at = 4
    for z in plan.zones:
        assert body[at] == z.layer_mask
        at += 1
        for runs in (z.interior, z.gate, z.window):
            assert body[at] == len(runs)
            assert body[at + 1 : at + 1 + 2 * len(runs)] == [v for r in runs for v in r]
            at += 1 + 2 * len(runs)
        assert body[at : at + 6] == [
            z.w_q16, z.w_cross_q16, z.min_nm, z.l0_nm, z.limit, 0 if z.kind == "partition" else 1
        ]  # fmt: skip
        at += 6
    assert len(body) - at == len(nets) * (4 + len(plan.zones))


def test_the_rules_unknowns_come_back_as_notes() -> None:
    static, pl, _ = _complement_board()
    one_part = {
        "partitions": [entry("ANA", "analog", ["A1"])]
    }  # one member, no region: PART-AD cannot draw it
    plan = build_zones(
        static, pl, one_part, grid=GRID, layers=LAYERS, nets=sorted(n.name for n in static.nets),
        facts=simple_facts(static), params=ZoneParams(mode="wall"),
    )  # fmt: skip
    assert plan is not None and plan.zones == ()
    assert any("PART-AD:tiny_partition" in n for n in plan.notes)
    assert any("zone ANA: the partition has no region" in n for n in plan.notes)
    assert len(plan.notes) == len(set(plan.notes))


def test_window_mask_is_the_windows_own_test() -> None:
    static, pl, it = mixed_board()
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=simple_facts(static))
    polys = gp.bridge_windows(static, pl, it, ctx)["ANA"]
    win = gp.window_rings(polys, 1_000_000)
    mask = window_mask(win, GRID)
    for j in range(0, GRID.ny, 7):
        for i in range(0, GRID.nx, 5):
            assert bool(mask[j, i]) == win.contains((GRID.x0 + i * GRID.p, GRID.y0 + j * GRID.p))


def test_a_call_on_some_nets_carries_their_rows_only_and_the_pitch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel's net order is the call's: the section for nets (2, 0) has their rows in that order."""
    crossing_rule(monkeypatch)
    _static, _pl, _it, nets, plan = build(mixed_board)
    assert plan is not None and plan.zones and plan.pitch_nm == GRID.p
    whole = plan.payload()
    rows = 4 + len(plan.zones)
    head = len(whole) - len(nets) * rows
    some = plan.section([2, 0])
    assert some[0] == ZONES_TAG and some[1] == len(some) - 2
    body = some[2:]
    assert body[:head] == whole[:head]
    assert body[head:] == whole[head + 2 * rows : head + 3 * rows] + whole[head : head + rows]
    assert plan.section(None) == plan.aux_section()


def test_without_drops_a_nets_walls_prices_and_pad_tree_cost_with_a_note() -> None:
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    paired = [nz.net for nz in plan.nets if nz.wall_in | nz.price_in]
    assert paired
    out = plan.without([paired[0]], "poured")
    (row,) = [nz for nz in out.nets if nz.net == paired[0]]
    assert (row.wall_in, row.wall_gate, row.price_in, row.price_gate) == (0, 0, 0, 0)
    assert not any(row.mst_q16) and len(row.mst_q16) == len(plan.zones)
    assert f"net {paired[0]}: no zone wall or price (poured)" in out.notes
    assert [nz for nz in out.nets if nz.net != paired[0]] == [nz for nz in plan.nets if nz.net != paired[0]]
    assert plan.without(["no such net"], "poured") == plan


def test_the_wall_test_matches_the_kernels_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """``walls`` and ``wall_masks`` read the section as the kernel does: cells per zone bit, zones per layer,
    no wall in cost mode, gate walls only with a crossing weight."""
    crossing_rule(monkeypatch)
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    zin, zgate, lmask = plan.walls(GRID.nx * GRID.ny, 3)
    for z in plan.zones:
        bit = 1 << z.index
        assert int(((zin & bit) != 0).sum()) == z.cells
        assert int(((zgate & bit) != 0).sum()) == z.gate_cells
    assert lmask[2] == 0
    assert all(
        bool(lmask[li] >> z.index & 1) == bool(z.layer_mask >> li & 1) for z in plan.zones for li in (0, 1)
    )
    gated = [i for i, nz in enumerate(plan.nets) if nz.wall_gate]
    assert gated and plan.wall_masks(gated[0])[1] == plan.nets[gated[0]].wall_gate
    cost = build(mixed_board, mode="cost")[4]
    assert cost is not None and all(cost.wall_masks(i) == (0, 0) for i in range(len(cost.nets)))
    monkeypatch.setattr(zmod, "_crossing_rule", lambda *a, **k: zmod._Cross(0, 0, lambda n: False))
    quiet = build(mixed_board)[4]
    assert quiet is not None
    assert all(quiet.wall_masks(i)[1] == 0 for i in range(len(quiet.nets)))


# --------------------------------------------------------------------------- yield by speed

YIELD_TABLE = {
    # rank:          quiet slow  medium fast
    "analog_first": (500, 2000, 1500, 1000),
    "faster": (500, 1000, 1500, 2000),
    "slower": (2000, 1500, 1000, 500),
    "off": (1000, 1000, 1000, 1000),
}


def test_the_yield_permille_table_of_the_four_orders() -> None:
    for order, row in YIELD_TABLE.items():
        assert tuple(yield_permille(order, rank) for rank in range(4)) == row, order
    assert ZoneParams().yield_by_speed == "analog_first"
    for order in ("analog_first", "faster"):
        assert yield_permille(order, 0) == min(YIELD_TABLE[order]), "a quiet net is last: never the payer"


def test_a_fixture_with_one_net_per_rank_gets_the_factor_of_its_rank() -> None:
    static, pl, it = ranked_board()
    nets = sorted(n.name for n in static.nets)
    rank = {"N7": 3, "N4": 2, "N3": 1, "N1": 0, "GND": 0}
    for order, row in YIELD_TABLE.items():
        plan = build_zones(
            static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
            params=ZoneParams(mode="wall", yield_by_speed=order),
        )  # fmt: skip
        assert plan is not None and plan.yield_by_speed == order
        assert plan.summary()["yield_by_speed"] == order
        if order == "off":
            assert plan.yields == () and plan.yield_section() == []
            continue
        factor = dict(zip(nets, plan.yields, strict=True))
        for net, r in rank.items():
            assert factor[net] == row[r], (order, net)
        section = plan.yield_section()
        assert section[0] == YIELD_TAG and section[1] == len(section) - 2
        pairs = list(zip(section[2::2], section[3::2], strict=True))
        assert pairs == [(i, f) for i, f in enumerate(plan.yields) if f != 1000]
        # a call on some nets numbers them in call order
        some = [nets.index("N7"), nets.index("N3")]
        body = [v for i, net in enumerate(("N7", "N3")) if factor[net] != 1000 for v in (i, factor[net])]
        assert plan.yield_section(some) == [YIELD_TAG, len(body), *body]


def test_the_yield_section_needs_a_zone_and_reordering_keeps_each_nets_factor() -> None:
    static, pl, it = ranked_board()
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
        params=ZoneParams(mode="wall"),
    )  # fmt: skip
    assert plan is not None
    back = list(reversed(nets))
    again = plan.reordered(back)
    assert [n.net for n in again.nets] == back
    assert dict(zip(back, again.yields, strict=True)) == dict(zip(nets, plan.yields, strict=True))
    from dataclasses import replace

    assert replace(plan, zones=()).yield_section() == [], "no zone: no section"
    even = replace(plan, yields=tuple(1000 for _ in nets))
    assert even.yield_section() == [YIELD_TAG, 0], "every factor 1000: an empty section"


def test_without_speed_information_digital_nets_share_one_factor() -> None:
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
        params=ZoneParams(mode="wall"),
    )  # fmt: skip
    assert plan is not None
    factor = dict(zip(nets, plan.yields, strict=True))
    assert {factor[n] for n in ("N3", "N4", "N7", "N8")} == {2000}, "every digital net ranks slow"
    assert {factor[n] for n in ("N1", "N2", "GND")} == {500}


def test_each_net_carries_its_yield_rank_and_source_and_a_conflict_net_gets_a_note() -> None:
    """``mixed_board`` with a converter on D1 whose analog pin is N3 (digital by partition): N3 ranks 0 with
    its claim as the source, never gives way, and the plan says so in a note; the per-net table names rank,
    factor and source."""
    static, pl, it = mixed_board()
    adc = {"id": "ADC", "part": "D1", "analog_pins": ["D1.1"], "digital_pins": ["D1.2"]}
    it = {**it, "data_converters": [{**adc, "provenance": {"source": "test"}, "status": "approved"}]}
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
        params=ZoneParams(mode="wall"),
    )  # fmt: skip
    assert plan is not None
    why = plan.yield_of()
    assert why["N3"] == (0, 500, "conflict:converter:ADC")
    assert why["N4"] == (2, 1500, "converter:ADC")
    assert why["N1"] == (0, 500, "quiet")
    assert any(n.startswith("net N3: the intent claims it analog (converter:ADC)") for n in plan.notes)
    again = plan.reordered(list(reversed(nets)))
    assert again.yield_of() == why
    off = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=simple_facts(static),
        params=ZoneParams(mode="wall", yield_by_speed="off"),
    )  # fmt: skip
    assert off is not None and off.yield_of() == {} and off.ranks == () and off.sources == ()
    assert not any("claims it analog" in n for n in off.notes)


def test_quiet_first_moves_only_the_nets_that_never_give_way() -> None:
    """Inside each tier the nets below 1000 come first; every other net keeps its plan place (no sort by
    factor: a medium net stays ahead of a slow one when the plan puts it there)."""
    tiers = [1, 1, 1, 3, 3, 3, 3]
    factors = [2000, 500, 1000, 1500, 2000, 500, 1000]
    assert quiet_first(tiers, factors) == [1, 0, 2, 5, 3, 4, 6]
    assert quiet_first(tiers, [1000] * 7) == list(range(7))
    assert quiet_first([], []) == []
