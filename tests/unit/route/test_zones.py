"""The zone builder: scanline cells, relations, windows, masks, cost-only pairs, the aux section."""

from __future__ import annotations

import math
import random
from collections import Counter
from typing import Any

import numpy as np
import pytest
from part_ad_support import _complement_board, entry, mixed_board, ranked_board, square
from soft_board_builder import MM, Part, simple_facts
from soft_board_builder import build as build_parts

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper.kernels import Ring
from copperlint.core.model import Polygon, Routing, Track
from copperlint.intent.zone_params import DEFAULT_ZONE_MULT, ZoneParams, intent_zone_params, read_zone_params
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import gnd_policy as gp
from copperlint.rules.builtin import part_ad as pa
from copperlint.rules.builtin import part_cross as pcr
from copperlint.rules.builtin._signal import speed_rank
from copperlint.rules.engine import active_rules
from copperlint.rules.registry import REGISTRY, RuleSet
from copperlint.solver.route import zones as zmod
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.key import LIM
from copperlint.solver.route.plan import _entries as plan_entries  # pyright: ignore[reportPrivateUsage]
from copperlint.solver.route.zones import (
    CROSS_TAG,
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


def crossing_rule(monkeypatch: pytest.MonkeyPatch, w_q16: int = 3 * 65536, excursion: int = 0) -> None:
    """Stand in for the crossing rule: weight 3, no crossing outside a window, ``excursion`` its
    ``min_excursion_mm`` in nm."""
    monkeypatch.setattr(zmod, "_crossing_rule", lambda *a, **k: zmod._Cross(w_q16, excursion))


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


def test_intent_zone_params_merge_entries_in_id_order_as_the_plan_does() -> None:
    """The zone fields merge in entry id order, as the plan merges every other param: the entry with the later
    id wins in both, whatever the file order."""
    entries = [
        {"id": "r-b", "status": "approved", "params": {"zone_mode": "wall", "iterations": 7}},
        {"id": "r-c", "status": "proposed", "params": {"zone_mode": "off"}},
        {
            "id": "r-a",
            "status": "approved",
            "params": {"zone_mode": "cost", "zone_mult": 100, "iterations": 3},
        },
    ]
    zp, errors = intent_zone_params({"routing": entries})
    assert (zp.mode, zp.zone_mult, errors) == ("wall", 100, ())
    merged: dict[str, Any] = {}
    for e in plan_entries({"routing": entries}, "routing", ("approved",)):
        merged.update(e["params"])
    assert (merged["zone_mode"], merged["iterations"]) == ("wall", 7)
    assert intent_zone_params({"routing": entries}, include_proposed=True)[0].mode == "off"
    assert intent_zone_params({"routing": entries[::-1]})[0] == zp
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


def test_every_zone_is_on_every_track_layer_and_the_band_opens_only_in_window_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crossing_rule(monkeypatch)
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    assert {z.layer_mask for z in plan.zones} == {0b11}
    ana = next(z for z in plan.zones if z.id == "ANA")
    assert ana.window_cells > 0
    inside = {s + k for s, n in ana.interior for k in range(n)}
    gate_cells = {s + k for s, n in ana.gate for k in range(n)}
    win_cells = {s + k for s, n in ana.window for k in range(n)}
    # the kernel's portals: interior cells off the gate with a neighbour outside the interior
    portals = {
        c
        for c in inside - gate_cells
        if any(
            GRID.cell(GRID.ij(c)[0] + dx, GRID.ij(c)[1] + dy) not in inside
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
        )
    }
    assert portals and portals <= win_cells, "the band opens, and only where a window is"
    assert gate_cells & win_cells, "the wall follows the rule's window test, not the grown window"
    assert ana.uncounted_cells == len(win_cells) >= ana.window_cells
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


def test_a_crossing_limit_of_a_net_changes_no_wall_and_outside_crossings_have_no_allowance() -> None:
    """``max_crossings`` limits crossings in the windows, which the router does not price; crossings
    outside every window have none, so the zone's limit word is 0 and a per-net limit keeps the wall."""
    static, pl, it = mixed_board()
    lim = {
        "id": "L1", "rule": "PART-CROSS", "param": "max_crossings", "value": 5, "on": {"net": "N1"},
        "provenance": {"by": "human"}, "status": "approved",
    }  # fmt: skip
    it = {**it, "limits": [lim]}
    _s, _p, _i, _n, plan = build(lambda: (static, pl, it))
    assert plan is not None
    ana = next(z for z in plan.zones if z.id == "ANA")
    by = {n.net: n for n in plan.nets}
    assert by["N1"].wall_gate & (1 << ana.index) and not by["N1"].price_gate & (1 << ana.index)
    assert all(z.limit == 0 for z in plan.zones) and ana.w_cross_q16 > 0
    assert not [c for c in plan.cost_only if (c.net, c.zone) == ("N1", "ANA")], "walled, so not listed"


def test_without_a_crossing_rule_there_is_no_gate_wall_and_the_weight_word_is_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(zmod, "CROSSING_RULE", "NO-SUCH-RULE")
    _static, _pl, _it, _nets, plan = build(mixed_board)
    assert plan is not None
    assert all(n.wall_gate == 0 and n.price_gate == 0 for n in plan.nets)
    assert all(z.w_cross_q16 == 0 and z.limit == 0 for z in plan.zones)
    assert any("no crossing rule is registered" in n for n in plan.notes)


def test_a_net_with_a_body_allowance_of_its_own_gets_no_pair_on_that_body_zone() -> None:
    """AN-DIG-UNDER resolves ``max_under_mm`` per (subject, net); a body zone holds the subject's value only.
    A net with a value of its own, larger or smaller, is neither walled nor priced there and has no cost by
    the zone's allowance (the lint would report none of it); a note says so and the other nets keep the
    wall."""
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    facts = simple_facts(static)
    base = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert base is not None
    body = next(z for z in base.zones if z.kind == "body")
    net, other = sorted(base.relations[body.id])[:2]
    assert next(n for n in base.nets if n.net == net).wall_in & (1 << body.index)
    for value in (3.0, 0.25):
        lim = {
            "id": "L1", "rule": "AN-DIG-UNDER", "param": "max_under_mm", "value": value, "on": {"net": net},
            "provenance": {"source": "test"}, "status": "approved",
        }  # fmt: skip
        if value < 1:
            lim = {**lim, "on": {"part": body.subject}}  # the subject at 0.25 mm, the net left at the default
            lim = [lim, {**lim, "id": "L2", "value": 0.0, "on": {"net": net}}]
        else:
            lim = [lim]
        for mode in ("wall", "cost"):
            plan = build_zones(
                static, pl, {**it, "limits": lim}, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
                params=ZoneParams(mode=mode),
            )  # fmt: skip
            assert plan is not None
            z = next(z for z in plan.zones if z.id == body.id)
            row = next(n for n in plan.nets if n.net == net)
            assert not (row.wall_in | row.price_in) >> z.index & 1, (value, mode)
            kept = next(n for n in plan.nets if n.net == other)
            assert (kept.wall_in | kept.price_in) >> z.index & 1, "the body's other digital nets stay"
            assert net not in plan.relations[body.id] and other in plan.relations[body.id]
            assert not [c for c in plan.cost_only if c.net == net and c.zone == body.id]
            assert f"net {net}, zone {body.id}: no wall and no price" in " ".join(plan.notes)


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
    monkeypatch.setattr(zmod, "_crossing_rule", lambda *a, **k: zmod._Cross(0))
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


# --------------------------------------------------------------------------- crossing walls (PART-CROSS)


def drawn_pair(
    *, split: bool = False, power_trace: bool = True, b1: tuple[float, float] = (10, 8)
) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    """ANA (analog, drawn 0..10 mm square, boundary part B1 on its east edge at y 8 mm) and DIG (digital,
    drawn 10..20 mm square): they share the edge x = 10 mm. S runs from analog A1 to digital D1 (crossing
    both), OWN between A1 and A2 (all in ANA), U between two unassigned parts west and south of ANA (from
    parts outside every partition), VDDA from A1 to an unassigned supply part (a supply trace when
    ``power_trace``). With ``split`` ANA has a split ground and no drawn region. ``b1``: where B1 is (mm)."""
    parts = [
        Part("A1", [("1", 0, 0, "S"), ("2", MM, 0, "OWN"), ("3", 0, MM, "VDDA")], at=(3 * MM, 5 * MM)),
        Part("A2", [("1", 0, 0, "OWN")], at=(7 * MM, 3 * MM)),
        Part("B1", [("1", 0, 0, "S")], at=(round(b1[0] * MM), round(b1[1] * MM))),
        Part("D1", [("1", 0, 0, "S")], at=(15 * MM, 5 * MM)),
        Part("X1", [("1", 0, 0, "U")], at=(-3 * MM, 2 * MM)),
        Part("X2", [("1", 0, 0, "U")], at=(5 * MM, -6 * MM)),
        Part("X3", [("1", 0, 0, "VDDA")], at=(-3 * MM, 9 * MM)),
    ]
    static, pl, _ = build_parts(parts)
    ana = entry(
        "ANA", "analog", ["A1", "A2"], boundary=["B1"], region=None if split else square(0, 0, 10, 10)
    )
    if split:
        ana["ground_policy"] = "split_at_boundary"
    intent = {"partitions": [ana, entry("DIG", "digital", ["D1"], region=square(10, 0, 20, 10))]}
    facts = simple_facts(static)
    if power_trace:
        for row in facts["nets"]:
            if row["name"] == "VDDA":
                row["plane_net"] = False
    return static, pl, intent, facts


def crossing_plan(
    split: bool = False, power_trace: bool = True, b1: tuple[float, float] = (10, 8), **kw: Any
) -> Any:
    static, pl, it, facts = drawn_pair(split=split, power_trace=power_trace, b1=b1)
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall"), **kw
    )
    assert plan is not None
    return plan


def gate_nets(plan: Any, zid: str) -> set[str]:
    z = next(z for z in plan.zones if z.id == zid)
    return {nz.net for nz in plan.nets if (nz.wall_gate | nz.price_gate) >> z.index & 1}


def cells(runs: Any) -> set[int]:
    return {s + k for s, n in runs for k in range(n)}


def test_crossing_walls_follow_the_nets_the_crossing_rule_judges() -> None:
    plan = crossing_plan()
    assert [(z.id, z.role) for z in plan.zones] == [
        ("ANA", "inside"),
        ("ANA:unzoned", "unzoned"),
        ("DIG", "inside"),
        ("DIG:shared", "shared"),
    ]
    assert gate_nets(plan, "ANA") == {"S", "OWN", "VDDA"}, "crossing, own on a drawn outline, a supply trace"
    assert gate_nets(plan, "ANA:unzoned") == {"U"}, "a net of parts outside every partition"
    assert gate_nets(plan, "DIG") == set(), (
        "DIG keeps its foreign nets; the net ANA judges too is on the twin"
    )
    assert gate_nets(plan, "DIG:shared") == {"S"}
    static, pl, it, facts = drawn_pair()
    lay = pa.zone_layout(static, pl, it, RuleContext("PART-AD", 1.0, {}, facts=facts))
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=facts)
    judged = {j.spec.pid: dict(j.judges) for j in pcr.judged_partitions(static, pl, it, lay, ctx, ctx)}
    assert judged["ANA"] == {"OWN": "window", "S": "window", "U": "unzoned", "VDDA": "window"}
    by = {nz.net: nz for nz in plan.nets}
    unz = next(z for z in plan.zones if z.id == "ANA:unzoned")
    assert by["U"].wall_gate == 1 << unz.index and not by["U"].wall_in, "closed band, no inside cost"
    assert unz.window == () and unz.w_q16 == 0 and unz.w_cross_q16 > 0 and unz.gate_cells > 0


def test_a_poured_or_plane_supply_net_gets_no_crossing_wall() -> None:
    plan = crossing_plan(power_trace=False)
    assert "VDDA" not in gate_nets(plan, "ANA")


def test_a_shared_outline_is_counted_once_and_opens_at_either_window_for_the_nets_both_judge() -> None:
    """ANA and DIG share the edge x = 10 mm; only ANA has a boundary part (B1, at y 8 mm). PART-CROSS reads a
    crossing of both outlines there as one and accepts a window of either, for a net both judge: S goes on
    ``DIG:shared``, whose band opens at B1's window, and is walled there (it was priced, ``no_window``).
    Within the excursion length and two pitches of the edge's end (y 10 mm) the two outlines stop mirroring
    each other, so the twin stays closed there although the window reaches it."""
    plan = crossing_plan()
    ana = next(z for z in plan.zones if z.id == "ANA")
    dig = next(z for z in plan.zones if z.id == "DIG")
    twin = next(z for z in plan.zones if z.id == "DIG:shared")
    at = lambda x, y: GRID.cell(round((x * MM - GRID.x0) / GRID.p), round((y * MM - GRID.y0) / GRID.p))  # noqa: E731
    # B1's window (ANA's boundary part on the shared edge) opens ANA's band and the twin's
    assert at(9.9, 8) in cells(ana.window) and at(9.9, 8) not in cells(ana.gate)
    assert at(10.1, 8) in cells(twin.window) and at(10.1, 8) not in cells(twin.gate)
    assert at(10.0, 8) not in cells(ana.gate) | cells(twin.gate), "the cell on the edge is free for both"
    assert at(10.1, 3) in cells(twin.gate) and at(10.0, 3) in cells(twin.gate), "away from the window"
    # B1's window reaches y 9.5 mm; from 9.3 mm on the corner of both squares is within 0.7 mm
    assert at(10.1, 9.2) not in cells(twin.gate) and at(10.1, 9.4) in cells(twin.gate)
    assert at(10.1, 9.4) in cells(twin.window), "uncounted all the same: the count leaves out more"
    assert twin.role == "shared" and twin.w_q16 == 0 and twin.w_cross_q16 == ana.w_cross_q16
    assert twin.interior == dig.interior and twin.fold_nm == ana.fold_nm
    s_net = next(nz for nz in plan.nets if nz.net == "S")
    assert s_net.wall_gate == 1 << ana.index | 1 << twin.index and not s_net.price_gate
    assert not plan.cost_only
    assert "zone DIG:shared: 1 net(s) that ANA judges too" in " ".join(plan.notes)
    # DIG's own zone holds no crossing net now: a plain band, nothing counted on it
    assert not gate_nets(plan, "DIG") and dig.fold_nm == 0 and dig.window_cells == 0
    assert twin.uncounted_cells == len(cells(twin.window)) > twin.window_cells > 0, "ANA's window, near DIG"
    # the twin does not count a move across the shared edge: ANA counts it once
    assert at(9.9, 3) in cells(twin.window) and at(9.9, 3) not in cells(ana.window)
    assert at(10.1, 3) not in cells(ana.window)
    assert ana.limit == twin.limit == 0, "no crossing outside a window is allowed"
    # ANA gets no twin: DIG has no window to add, and OWN and VDDA are judged by ANA alone
    assert "ANA:shared" not in [z.id for z in plan.zones]


def test_mirrored_outlines_are_one_line_with_the_regions_on_opposite_sides() -> None:
    """``part_cross.mirrored``: the test that lets a shared twin open at the other partition's window."""

    def ring(pts: list[tuple[float, float]]) -> Ring:
        return Ring(Polygon(np.array([(round(x * MM), round(y * MM)) for x, y in pts], dtype=np.int64)))

    west = [ring(square(0, 0, 10, 10))]
    east = [ring(square(10, 0, 20, 10))]
    reach = 700_000
    assert pcr.mirrored(west, east, (10 * MM, 5 * MM), reach)
    assert pcr.mirrored(east, west, (10 * MM, 5 * MM), reach)
    assert pcr.mirrored(west, east, (10 * MM + 1, 5 * MM), reach), "a rounded point, a nanometre off the line"
    assert pcr.mirrored(west, east, (10 * MM, 9_299_000), reach), "the corner is just out of reach"
    assert not pcr.mirrored(west, east, (10 * MM, 9_301_000), reach), "a corner within reach"
    assert not pcr.mirrored(west, east, (10 * MM, 5 * MM), 0)
    assert not pcr.mirrored(west, west, (10 * MM, 5 * MM), reach), "the same side of the line"
    assert not pcr.mirrored(west, [ring(square(10.005, 0, 20, 10))], (10 * MM, 5 * MM), reach), "a 5 um gap"
    assert not pcr.mirrored(west, [ring(square(12, 0, 20, 10))], (10 * MM, 5 * MM), reach), "one outline only"
    # the other region starts later along the common line: its corner at y 4 mm ends the mirrored stretch
    short = [ring(square(10, 4, 20, 10))]
    assert pcr.mirrored(west, short, (10 * MM, 6 * MM), reach)
    assert not pcr.mirrored(west, short, (10 * MM, 4_500_000), reach)
    # a second hull of one region near the point, and an oblique common edge
    assert not pcr.mirrored([*west, ring(square(9, 4.5, 9.8, 5.5))], east, (10 * MM, 5 * MM), reach)
    lo = [ring([(0, 0), (10, 0), (0, 10)])]
    hi = [ring([(10, 0), (10, 10), (0, 10)])]
    assert pcr.mirrored(lo, hi, (5 * MM, 5 * MM), reach) and not pcr.mirrored(
        lo, hi, (5 * MM, 5 * MM), 8 * MM
    )


def test_grown_windows_reach_the_larger_margin_straight_out_from_an_edge() -> None:
    """A 1 mm square courtyard with a margin of 0.2 mm, grown by the shared-outline tolerance: a point 5 um
    past the margin is in the grown window straight out from an edge as well as near a corner, and one 15 um
    past is not."""
    win = gp.window_rings([Polygon(np.array([[0, 0], [MM, 0], [MM, MM], [0, MM]], dtype=np.int64))], 200_000)
    wide = win.grown(pcr.SHARED_TOL)
    assert wide.margin == 200_000 + pcr.SHARED_TOL and wide.rings[0][1] is win.rings[0][1]
    assert wide.box() == (-210_000, -210_000, 1_210_000, 1_210_000)
    for q in ((1_205_000, 500_000), (500_000, -205_000), (-205_000, 500_000), (500_000, 1_205_000)):
        assert wide.contains(q) and not win.contains(q), q
    assert wide.contains((1_145_000, 1_145_000)) and not win.contains((1_145_000, 1_145_000)), "by a corner"
    assert wide.contains((1_210_000, 500_000)) and not wide.contains((1_215_000, 500_000))


def test_a_move_across_a_shared_outline_just_past_a_window_is_not_counted() -> None:
    """A 4 um grid over the place where the shared edge x = 10 mm leaves B1's window (straight out from the
    courtyard's top edge): the cells beside the edge up to the shared-outline tolerance past the window are
    uncounted in both zones; a row further out the first zone counts again, and the later zone leaves the
    move to it."""
    static, pl, it, facts = drawn_pair()
    margin = gp.bridge_margin(static, it, RuleContext("GND-POLICY", 1.0, {}, facts=facts))
    top = 8 * MM + MM // 2 + margin  # where B1's window ends on the shared edge
    p, half = 4000, 20
    grid = Grid(10 * MM - p // 2 - half * p, top - p // 2 - half * p, p, 2 * half, 2 * half)
    plan = build_zones(
        static,
        pl,
        it,
        grid=grid,
        layers=LAYERS,
        nets=sorted(n.name for n in static.nets),
        facts=facts,
        params=ZoneParams(mode="wall"),
    )
    assert plan is not None
    assert "DIG:shared" in [z.id for z in plan.zones], "S is on DIG's twin: ANA judges it too"
    ana, dig = (cells(next(z for z in plan.zones if z.id == zid).window) for zid in ("ANA", "DIG:shared"))
    west, east = half, half + 1  # the columns 2 um either side of the edge
    for j, past in ((half, -2000), (half + 1, 2000), (half + 2, 6000), (half + 3, 10_000)):
        assert grid.y0 + j * p - top == past
        assert {grid.cell(west, j), grid.cell(east, j)} <= ana & dig, past
    far = {grid.cell(west, half + 4), grid.cell(east, half + 4)}  # 14 um past the window
    assert not far & ana, "ANA counts a crossing there"
    assert far & dig == {grid.cell(west, half + 4)}, "the twin leaves it to ANA: only ANA's cell is uncounted"


def test_the_cross_section_carries_the_fold_and_the_outline_cells() -> None:
    plan = crossing_plan()
    ana = next(z for z in plan.zones if z.id == "ANA")
    assert ana.fold_nm == 500_000 + 2 * GRID.p, "min_excursion_mm and two pitches"
    edge = cells(ana.outline)
    assert edge and not edge & cells(ana.interior)
    assert GRID.cell(40, 130) in edge, "x = 0 mm lies on the grid: those centres are on the outline"
    words = plan.cross_section()
    assert words[0] == CROSS_TAG and words[1] == len(words) - 2
    assert words[2:4] == [ana.fold_nm, len(ana.outline)]
    assert insert_section(plan.aux_section(), words)[: len(plan.aux_section())] == plan.aux_section()


def test_a_split_ground_without_a_drawn_region_is_crossed_on_the_pours_outline() -> None:
    """PART-AD measures a split partition without ``region_mm`` by the pour's outline, the one PART-CROSS
    walks: one zone ``ANA`` on that outline holds the crossing nets' gate and the foreign nets' inside."""
    static, pl, it, facts = drawn_pair(split=True)
    lay = pa.zone_layout(static, pl, it, RuleContext("PART-AD", 1.0, {}, facts=facts))
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=facts)
    jd = next(j for j in pcr.judged_partitions(static, pl, it, lay, ctx, ctx) if j.spec.pid == "ANA")
    ana_reg = dict(zip((sp.pid for sp in lay.specs), lay.regions, strict=True))["ANA"]
    assert jd.on_pour and jd.region is not None and ana_reg is not None
    assert zmod._same_region(jd.region, ana_reg), "one outline for both rules"
    plan = crossing_plan(split=True)
    assert [(z.id, z.role) for z in plan.zones if z.id.startswith("ANA")] == [
        ("ANA", "inside"),
        ("ANA:unzoned", "unzoned"),
    ]
    ana = next(z for z in plan.zones if z.id == "ANA")
    assert ana.w_q16 > 0 and ana.w_cross_q16 > 0
    assert cells(ana.interior) == cells(to_runs(polygon_mask(jd.region.hulls, GRID)))
    assert gate_nets(plan, "ANA") == {"S", "OWN", "VDDA"}
    assert not any("another outline" in n for n in plan.notes)


@pytest.mark.parametrize("inside", [False, True])
def test_a_foreign_net_of_a_split_outline_is_part_ad_s_alone(inside: bool) -> None:
    """A net foreign to a split partition without ``region_mm`` is PART-AD's alone there (PART-CROSS does not
    judge it on that partition): on zone ``ANA`` it is walled on the interior, or priced there when a pad of it
    lies inside, and it has no gate bit on ``ANA``. No ``:foreign`` twin is built. (F stays an own net of DIG,
    whose drawn outline PART-CROSS judges it on.)"""
    extra = [
        Part("D2", [("1", 0, 0, "F")], at=(5 * MM, -5 * MM)),
        Part("D3", [("1", 0, 0, "F")], at=(5 * MM, 13 * MM)),
    ]
    if inside:
        extra.append(Part("D4", [("1", 0, 0, "F")], at=(5 * MM, 4 * MM)))
    static, pl, it, facts = _with_foreign(extra)
    lay = pa.zone_layout(static, pl, it, RuleContext("PART-AD", 1.0, {}, facts=facts))
    assert "F" in next(sp for sp in lay.specs if sp.pid == "ANA").foreign
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=facts)
    judged = {j.spec.pid: dict(j.judges) for j in pcr.judged_partitions(static, pl, it, lay, ctx, ctx)}
    assert "F" not in judged["ANA"] and judged["DIG"]["F"] == "window"
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert plan is not None
    assert not any(z.id.endswith(":foreign") for z in plan.zones)
    assert {z.role for z in plan.zones} <= {"inside", "unzoned", "shared", "body"}
    ana = next(z for z in plan.zones if z.id == "ANA")
    f = next(nz for nz in plan.nets if nz.net == "F")
    assert not (f.wall_gate | f.price_gate) >> ana.index & 1, "no gate bit: PART-CROSS does not judge F on ANA"
    if inside:
        assert f.price_in >> ana.index & 1 and not f.wall_in >> ana.index & 1
        assert any(c.net == "F" and c.zone == "ANA" for c in plan.cost_only)
    else:
        assert f.wall_in >> ana.index & 1 and not f.price_in >> ana.index & 1
    # PART-CROSS reports no crossing of ANA's outline by F, however it is routed across ANA
    for x in (3.0, 5.0, 6.5):
        path = line(GRID, (x, -5), (x, 13))
        n = GRID.nx * GRID.ny
        ends = [(path[k - 1], path[k]) for k in range(1, len(path))]
        tracks = [Track(GRID.center(a % n), GRID.center(b % n), 150_000, "F.Cu", "F") for a, b in ends]
        found = pcr._evaluate(
            static, pl, Routing(tracks=tuple(tracks)), it, RuleContext("PART-CROSS", 1.0, {}, facts=facts)
        )
        assert found is not None
        assert not [g for g in found.groups if g.net == "F" and "ANA" in g.pids]


def _with_foreign(extra: list[Any]) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    """ANA (split ground, no drawn region: members A1 and A2, boundary part B1) and DIG (drawn 10..20 mm
    square) as in :func:`drawn_pair`, with ``extra`` parts made members of DIG."""
    parts = [
        Part("A1", [("1", 0, 0, "S"), ("2", MM, 0, "OWN"), ("3", 0, MM, "VDDA")], at=(3 * MM, 5 * MM)),
        Part("A2", [("1", 0, 0, "OWN")], at=(7 * MM, 3 * MM)),
        Part("B1", [("1", 0, 0, "S")], at=(10 * MM, 8 * MM)),
        Part("D1", [("1", 0, 0, "S")], at=(15 * MM, 5 * MM)),
        *extra,
    ]
    static, pl, _ = build_parts(parts)
    ana = entry("ANA", "analog", ["A1", "A2"], boundary=["B1"])
    ana["ground_policy"] = "split_at_boundary"
    dig = entry("DIG", "digital", ["D1", *(p.ref for p in extra)], region=square(10, 0, 20, 10))
    return static, pl, {"partitions": [ana, dig]}, simple_facts(static)


def line(grid: Grid, a: tuple[float, float], b: tuple[float, float], layer: int = 0) -> list[int]:
    """The states of the straight grid path (orthogonal or diagonal) from ``a`` to ``b`` (mm) on ``layer``."""
    (i0, j0), (i1, j1) = (
        ((round(x * MM) - grid.x0 + grid.p // 2) // grid.p, (round(y * MM) - grid.y0 + grid.p // 2) // grid.p)
        for x, y in (a, b)
    )
    steps = max(abs(i1 - i0), abs(j1 - j0))
    assert steps and abs(i1 - i0) in (0, steps) and abs(j1 - j0) in (0, steps), (a, b)
    di, dj = (i1 - i0) // steps, (j1 - j0) // steps
    return [layer * grid.nx * grid.ny + grid.cell(i0 + k * di, j0 + k * dj) for k in range(steps + 1)]


def rule_outside(
    static: Any,
    pl: Any,
    it: dict[str, Any],
    facts: dict[str, Any],
    grid: Grid,
    net: str,
    paths: Any,
    merged: bool = False,
) -> int:
    """The crossings outside the windows PART-CROSS reports for ``net`` when ``paths`` (kernel states) are
    its tracks: the rule's own evaluation, over every partition that judges the net. One track per move, or
    with ``merged`` one per straight stretch (it ends at a path end, a bend, a via and a state another path
    holds), as the router writes copper."""
    n = grid.nx * grid.ny
    held = Counter(s for path in paths for s in set(path))
    ends: list[tuple[int, int]] = []
    for path in paths:
        start = 0
        for k in range(1, len(path)):
            a, b = path[k - 1], path[k]
            if a // n != b // n:
                start = k
                continue
            stop = not merged or k == len(path) - 1 or held[b] > 1 or path[k + 1] // n != b // n
            if not stop:
                (i0, j0), (i1, j1), (i2, j2) = (grid.ij(s % n) for s in (a, b, path[k + 1]))
                stop = (i1 - i0, j1 - j0) != (i2 - i1, j2 - j1)
            if stop:
                ends.append((path[start], b))
                start = k
    tracks = [
        Track(grid.center(a % n), grid.center(b % n), 150_000, ("F.Cu", "B.Cu")[a // n], net) for a, b in ends
    ]
    found = pcr._evaluate(
        static, pl, Routing(tracks=tuple(tracks)), it, RuleContext("PART-CROSS", 1.0, {}, facts=facts)
    )
    assert found is not None
    return sum(len(g.outside) for g in found.groups if g.net == net)


@pytest.mark.parametrize("offset", [0, 30_000, 50_000])
def test_the_kernels_crossing_count_is_never_above_the_rules_count_on_grid_paths(offset: int) -> None:
    """Random grid walks around ANA on two layers, the outline on the cell centres and off them: the count
    the kernel puts in the key for a net (all its paths as one copper) never exceeds the crossings PART-CROSS
    reports outside ANA's windows on the same centrelines (one track per move, and one per straight stretch),
    and they agree on most walks. With the trees a per-path count read above the rule: a branch that leaves
    from a cell on the outline and rides it into the window, and two paths that cross the same point on
    different layers."""
    from copperlint.solver.route import negotiate as ng

    grid = Grid(GRID.x0 + offset, GRID.y0 + offset, GRID.p, GRID.nx, GRID.ny)
    static, pl, it, facts = drawn_pair()
    it = {**it, "partitions": [it["partitions"][0]]}  # ANA alone
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=grid, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert plan is not None
    ana = next(z for z in plan.zones if z.id == "ANA")
    n = grid.nx * grid.ny
    zones = ng._parse_zones(plan.payload(), n, 2, len(plan.nets))
    assert zones is not None
    zones = ng._parse_cross(plan.cross_payload(), n, zones)
    assert zones is not None

    def walk(rng: random.Random, start: int, avoid: set[int], steps: int) -> list[int]:
        layer, c = divmod(start, n)
        i, j = grid.ij(c)
        path = [start]
        seen = avoid | {c}
        for _ in range(steps):
            options = [
                grid.cell(i + dx, j + dy)
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))
                if 0 <= i + dx < grid.nx and 0 <= j + dy < grid.ny and grid.cell(i + dx, j + dy) not in seen
            ]
            if not options:
                break
            c = rng.choice(options)
            i, j = grid.ij(c)
            path.append(layer * n + c)
            seen.add(c)
        return path

    def router(paths: list[list[int]]) -> int:
        return ng._crossings(zones, ana.index, paths, grid.nx, n, 1000, 1414)

    def lint(paths: list[list[int]]) -> int:
        return min(rule_outside(static, pl, it, facts, grid, "S", paths, merged) for merged in (False, True))

    rng = random.Random(7)
    agree = 0
    for _ in range(300):
        start = rng.randrange(2) * n + grid.cell(rng.randrange(30, 160), rng.randrange(70, 190))
        path = walk(rng, start, set(), rng.randrange(5, 120))
        r, li = router([path]), lint([path])
        assert r <= li, (path, r, li)
        agree += r == li
    assert agree >= 200, agree

    def both(paths: list[list[int]]) -> tuple[int, int]:
        r, li = router(paths), lint(paths)
        assert r <= li, (paths, r, li)
        return r, li

    def to(a: tuple[float, float], b: tuple[float, float], layer: int = 0) -> list[int]:
        return line(grid, a, b, layer)

    # a Y on ANA's west edge, away from the window: A comes in and ends 0.1 mm inside, B leaves from there
    a = to((-1, 4), (0.1, 4))
    b = to((0.1, 4), (0.1, 4.1)) + to((0.1, 4.1), (-0.1, 4.3))[1:] + to((-0.1, 4.3), (-1, 4.3))[1:]
    both([a, b])
    # A crosses the east edge away from the window; B leaves from A's cell at the edge, rides the edge
    # into the window and leaves there: one place for the rule, with an exit in the window
    a = to((13, 5), (7, 5))
    b = to((10, 5), (10, 7.5)) + to((10, 7.5), (10.5, 8))[1:]
    assert both([a]) == (1, 1)
    if not offset:
        assert both([a, b]) == (0, 0)
    else:
        both([a, b])
    # A crosses the west edge on layer 0; B leaves A outside through a via and crosses the same point on
    # layer 1: the rule drops the layer and reads one place
    a = to((-3, 3), (3, 3))
    b = [a[10], *to((-2, 3), (1, 3), 1), *to((1, 3), (2, 4), 1)[1:], *to((2, 4), (2, 5), 1)[1:]]
    assert both([a]) == (1, 1) and both([b]) == (1, 1)
    assert both([a, b]) == (1, 1)
    # a pad on both layers just inside the west edge: A ends on it on layer 0, B leaves it on layer 1 (no via)
    a = to((-1, 3), (0.2, 3))
    b = [*to((0.2, 3), (0.2, 3.2), 1), *to((0.2, 3.2), (-1, 3.2), 1)[1:]]
    both([a, b])
    # random two- and three-path trees: each later path leaves from a cell of an earlier one, on its layer,
    # through a via on the other, or on the other without one (a pad on both layers)
    for _ in range(300):
        start = rng.randrange(2) * n + grid.cell(rng.randrange(30, 90), rng.randrange(70, 130))
        paths = [walk(rng, start, set(), rng.randrange(10, 80))]
        for _ in range(rng.randrange(1, 3)):
            base = rng.choice(paths)
            s0 = base[rng.randrange(len(base))]
            used = {s % n for p in paths for s in p} if rng.random() < 0.7 else {s % n for s in base}
            other = (1 - s0 // n) * n + s0 % n
            kind = rng.random()
            if kind < 0.3:
                paths.append([s0, *walk(rng, other, used, rng.randrange(5, 60))])
            elif kind < 0.5:
                paths.append(walk(rng, other, used, rng.randrange(2, 30)))
            else:
                paths.append(walk(rng, s0, used, rng.randrange(5, 60)))
        both(paths)


def plan_call(plan: Any, seed: int, b1: tuple[float, float] = (10, 8)) -> tuple[Any, ...]:
    """A kernel call on ``plan``'s grid (2 layers, one rule class, a few random wall segments): every net's
    pins of ``drawn_pair`` (moved by a cell at random), with the plan's ``ZONES`` and ``CROSS`` sections."""
    from copperlint.solver.route.grid import DIRS
    from copperlint.solver.route.obstacles import BLOCKED

    rng = random.Random(seed)
    nx, ny, nl = GRID.nx, GRID.ny, 2
    at = lambda x, y: round((y * MM - GRID.y0) / GRID.p) * nx + round((x * MM - GRID.x0) / GRID.p)  # noqa: E731
    pins = {
        "S": [(3, 5), b1, (15, 5)],
        "OWN": [(4, 5), (7, 3)],
        "VDDA": [(3, 6), (-3, 9)],
        "U": [(-3, 2), (5, -6)],
    }
    names = [nz.net for nz in plan.nets]
    off: list[int] = []
    idx = np.zeros((4, 1, 1, 9, 2), dtype=np.int64)
    for d, (dx, dy) in enumerate(DIRS):
        idx[0, 0, 0, d] = (len(off) // 2, 2)
        off += [0, 0, dx, dy]
    rows: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    for nm in names:
        for x, y in pins.get(nm, []):
            rows.append((rng.randrange(nl), at(x + rng.choice([0, 0, 1]) * 0.1, y), 0))
            pin_ptr.append(len(rows))
        net_ptr.append(len(pin_ptr) - 1)
    blk = np.zeros((1, nl, ny, nx), dtype=np.uint32)
    for _ in range(rng.randrange(0, 6)):
        x, y, length = rng.randrange(nx), rng.randrange(ny), rng.randrange(5, 60)
        if rng.random() < 0.5:
            blk[0, :, y, x : x + length] = BLOCKED
        else:
            blk[0, :, y : y + length, x] = BLOCKED
    for _, c, _ in rows:
        blk[0, :, c // nx, c % nx] = 0
    params = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, 6, 2_000_000, 0, 0]
    params += [1_000_000, 1_000_000, 0, 0, 2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
    aux = insert_section(plan.section(list(range(len(names)))), plan.cross_section())
    return (
        nx,
        ny,
        nl,
        1,
        blk,
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array([(0, i + 1, 0, 0) for i in range(len(names))], dtype=np.int64).reshape(-1, 4),
        np.arange(len(names), dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )


ON_POUR = (5, 4.75)
"""A place on the outline of ANA's split ground (the hull of A1 and A2, grown): B1 opens a window there."""


@pytest.mark.parametrize(("split", "b1"), [(False, (10, 8)), (True, (10, 8)), (True, ON_POUR)])
def test_a_built_crossing_plan_routes_to_the_same_bytes_in_both_kernels(
    split: bool, b1: tuple[float, float]
) -> None:
    """End to end: the zones and crossing sections ``build_zones`` writes for the drawn pair (a drawn region,
    a split ground's outline without a window on it, and one with a window: nets walled on the pour's
    outline) route to the same bytes in the native kernel and the Python reference."""
    pytest.importorskip("copperlint_native")
    from copperlint import _native
    from copperlint.solver.route.negotiate import route_grid2_py

    if _native.NATIVE is None:
        pytest.skip("copperlint_native is built with another kernel version")
    plan = crossing_plan(split=split, b1=b1)
    if split:
        assert not any(z.id == "ANA:outline" for z in plan.zones), "one zone on the pour's outline"
    if b1 == ON_POUR:
        ana = next(z for z in plan.zones if z.id == "ANA")
        walled = {nz.net for nz in plan.nets if nz.wall_gate >> ana.index & 1}
        assert walled == {"S", "OWN", "VDDA"}, "walled on the pour's outline"
    for seed in range(2):
        args = plan_call(plan, seed, b1)
        want = route_grid2_py(*args)
        assert want is not None
        assert _native.NATIVE.route_grid2(*args) == want, seed


def test_a_crossing_net_whose_window_is_far_off_its_way_is_priced() -> None:
    """``far_window``: pads on both sides of the outline, the only open gate cell far along it."""
    nx = 40
    inside = np.zeros((20, nx), dtype=np.bool_)
    inside[:, :20] = True
    opened = np.zeros_like(inside)
    opened[0, 19] = True
    pads = np.array([10 * nx + 18, 10 * nx + 22], dtype=np.int64)
    mm = 1_000_000
    assert zmod.far_window(pads, inside.ravel(), opened, nx, mm), "straight 4 cells, through the window ~22"
    assert zmod.FAR_WINDOW_MIN_EXTRA_NM == 10 * mm
    assert not zmod.far_window(pads, inside.ravel(), opened, nx, mm // 2), "under 10 mm longer: walled"
    opened[10, 19] = True
    assert not zmod.far_window(pads, inside.ravel(), opened, nx, mm), "a window on the way"
    assert not zmod.far_window(pads[:1], inside.ravel(), opened, nx, mm), "pads on one side"


# --------------------------------------------------------------------------- the walls against the rule

OBLIQUE = [(0.03, 0.07), (9.96, 1.13), (8.41, 9.87), (1.27, 8.02)]
"""A region with no edge along the grid; (9.185, 5.5) lies on its east edge."""


def window_pair(
    a: tuple[float, float],
    b: tuple[float, float],
    region: Any = None,
    b1: tuple[float, float] = (10, 8),
) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    """ANA (analog, drawn: the 0..10 mm square unless ``region`` is given) with boundary part B1 at ``b1``
    (mm): net S runs from A1 at ``a`` (a member) to X1 at ``b`` (unassigned), net W from B1 to X2 east of
    it."""
    nm = lambda p: (round(p[0] * MM), round(p[1] * MM))  # noqa: E731
    parts = [
        Part("A1", [("1", 0, 0, "S")], at=nm(a)),
        Part("X1", [("1", 0, 0, "S")], at=nm(b)),
        Part("B1", [("1", 0, 0, "W")], at=nm(b1)),
        Part("X2", [("1", 0, 0, "W")], at=nm((b1[0] + 3, b1[1]))),
    ]
    static, pl, _ = build_parts(parts)
    ana = entry("ANA", "analog", ["A1"], boundary=["B1"], region=region or square(0, 0, 10, 10))
    return static, pl, {"partitions": [ana]}, simple_facts(static)


def pair_plan(board: tuple[Any, Any, dict[str, Any], dict[str, Any]], grid: Grid = GRID) -> Any:
    static, pl, it, facts = board
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=grid, layers=LAYERS, nets=nets, facts=facts, params=ZoneParams(mode="wall")
    )
    assert plan is not None
    return plan


def test_a_crossing_net_far_from_its_window_is_priced_and_a_near_one_is_walled() -> None:
    """The builder's ``far_window``: the reason, the masks, its place after the other reasons, and the floor
    (a detour under 10 mm longer than the straight way keeps the wall, whatever the ratio)."""

    def of(a: tuple[float, float], b: tuple[float, float], b1: tuple[float, float] = (10, 8)) -> Any:
        plan = pair_plan(window_pair(a, b, b1=b1))
        ana = next(z for z in plan.zones if z.id == "ANA")
        s = next(nz for nz in plan.nets if nz.net == "S")
        reasons = [c.reason for c in plan.cost_only if (c.net, c.zone) == ("S", "ANA")]
        return (s.wall_gate >> ana.index & 1, s.price_gate >> ana.index & 1), reasons, plan.notes

    masks, reasons, notes = of(
        (1, 1), (-2, 1)
    )  # 3 mm apart across the west edge, the window some 30 mm round
    assert masks == (0, 1) and reasons == ["far_window"]
    assert any("net S, zone ANA: priced, not walled" in t and "more than 10 mm longer" in t for t in notes)
    masks, reasons, _ = of((8, 8), (12, 6))  # next to the window
    assert masks == (1, 0) and not reasons
    masks, reasons, _ = of((9.2, 5), (10.8, 5))  # 1.6 mm apart, 6 mm through the window: under the floor
    assert masks == (1, 0) and not reasons
    masks, reasons, _ = of((9.9, 1), (12, 1))  # a pad on the band, far from the window
    assert masks == (0, 1) and reasons == ["pin_inside"]
    masks, reasons, _ = of((1, 1), (-2, 1), b1=(14, 8))  # no window opens the band
    assert masks == (0, 1) and reasons == ["no_window"]


def test_a_window_that_opens_no_band_cell_prices_the_crossing_nets_and_says_so() -> None:
    plan = crossing_plan(b1=(14, 8))  # B1 lies 4 mm east of ANA's outline
    ana = next(z for z in plan.zones if z.id == "ANA")
    assert ana.window_cells > 0 and ana.uncounted_cells >= ana.window_cells
    assert {(c.net, c.reason) for c in plan.cost_only if c.zone == "ANA"} == {
        ("OWN", "no_window"),
        ("S", "no_window"),
        ("VDDA", "no_window"),
    }
    assert not any(nz.wall_gate >> ana.index & 1 for nz in plan.nets)
    text = "net S, zone ANA: priced, not walled (no crossing window opens the zone's boundary band)"
    assert text in plan.notes


def test_past_the_zone_limit_the_partitions_own_zones_are_kept_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zmod, "MAX_ZONES", 2)
    plan = crossing_plan()
    assert [z.id for z in plan.zones] == ["ANA", "DIG"], "the twin goes, the later partition stays"
    assert "zone ANA:unzoned: past 2 zones, not built" in plan.notes
    u = next(nz for nz in plan.nets if nz.net == "U")
    assert not (u.wall_in | u.wall_gate | u.price_in | u.price_gate)


def test_a_shared_twin_past_the_zone_limit_gives_its_nets_back_to_the_zone_they_came_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With room for it S is on ``DIG:shared`` and DIG's own zone holds no crossing net. Past the limit the
    twin is not built, and S may not lose its place on DIG's boundary with it: it goes back on DIG's own
    zone (priced there, DIG has no window of its own), and the plan is the one of a builder that makes no
    twin at all, but for the note."""
    assert gate_nets(crossing_plan(), "DIG:shared") == {"S"}
    monkeypatch.setattr(zmod, "MAX_ZONES", 2)
    plan = crossing_plan()
    assert [z.id for z in plan.zones] == ["ANA", "DIG"]
    ana, dig = plan.zones
    assert gate_nets(plan, "DIG") == {"S"} and dig.fold_nm == ana.fold_nm > 0 and dig.window_cells > 0
    assert ("S", "DIG", "no_window") in {(c.net, c.zone, c.reason) for c in plan.cost_only}
    note = "zone DIG:shared: past 2 zones, not built; its 1 net(s) stay on zone DIG, behind that partition's"
    assert [n for n in plan.notes if n.startswith(note)], plan.notes
    assert not [n for n in plan.notes if "may cross the shared outline" in n], "no twin, no note of one"
    monkeypatch.setattr(zmod, "_shared_twins", lambda *a, **k: [])
    plain = crossing_plan()
    assert (plan.zones, plan.nets, plan.cost_only) == (plain.zones, plain.nets, plain.cost_only)
    assert [n for n in plan.notes if not n.startswith(note)] == list(plain.notes)


def test_the_fold_is_clamped_to_the_largest_length_the_kernel_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    crossing_rule(monkeypatch, excursion=LIM)
    plan = crossing_plan()
    assert {z.fold_nm for z in plan.zones if z.kind == "partition"} == {LIM}
    assert plan.cross_section()[2] == LIM
    crossing_rule(monkeypatch, excursion=0)
    assert {z.fold_nm for z in crossing_plan().zones} == {0}, "no excursion length: nothing folds"


def kernel_call(
    plan: Any, grid: Grid, rows_of: dict[str, list[tuple[int, int]]], blk: Any
) -> tuple[Any, ...]:
    """A kernel call on ``grid`` with one rule class and ``plan``'s ``ZONES`` and ``CROSS`` sections:
    ``rows_of`` gives each net's pins as (layer, cell), ``blk`` the blocked states ``(1, nl, ny, nx)``."""
    from copperlint.solver.route.grid import DIRS

    nx, ny, nl = grid.nx, grid.ny, blk.shape[1]
    names = [nz.net for nz in plan.nets]
    off: list[int] = []
    idx = np.zeros((4, 1, 1, 9, 2), dtype=np.int64)
    for d, (dx, dy) in enumerate(DIRS):
        idx[0, 0, 0, d] = (len(off) // 2, 2)
        off += [0, 0, dx, dy]
    rows: list[tuple[int, int, int]] = []
    pin_ptr, net_ptr = [0], [0]
    for nm in names:
        for layer, c in rows_of.get(nm, []):
            rows.append((layer, c, 0))
            pin_ptr.append(len(rows))
        net_ptr.append(len(pin_ptr) - 1)
    params = [1000, 1414, 200, 1000, 8000, 500, 1500, 200, 6, 2_000_000, 0, 0]
    params += [1_000_000, 1_000_000, 0, 0, 2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
    aux = insert_section(plan.section(list(range(len(names)))), plan.cross_section())
    return (
        nx,
        ny,
        nl,
        1,
        blk,
        np.zeros((1, ny, nx), dtype=np.uint32),
        np.array([1000] * nl, dtype=np.int64),
        np.array(off, dtype=np.int32).reshape(-1, 2),
        idx,
        np.array(rows, dtype=np.int64).reshape(-1, 3),
        np.array(pin_ptr, dtype=np.int64),
        np.array(net_ptr, dtype=np.int64),
        np.array([(0, i + 1, 0, 0) for i in range(len(names))], dtype=np.int64).reshape(-1, 4),
        np.arange(len(names), dtype=np.int64),
        np.zeros((2, 1, nl + 1, ny, nx), dtype=np.uint16),
        np.array(params, dtype=np.int64),
        np.array(aux, dtype=np.int64),
    )


def routed(words: list[int], n: int) -> tuple[int, list[list[tuple[int, list[int]]]]]:
    """Of a format-2 result: the connections relaxed through a wall, and per net its connections as
    (status, states)."""
    at = 6 + words[5] + 7  # the unit block, the key block
    at += 1 + words[at]  # the term block
    at += 1 + words[at]  # the yield block
    nets: list[list[tuple[int, list[int]]]] = []
    for _ in range(words[4]):
        count = words[at + 1]
        at += 2
        conns: list[tuple[int, list[int]]] = []
        for _ in range(count):
            status, m = words[at + 1], words[at + 2]
            pairs = words[at + 3 : at + 3 + 2 * m]
            conns.append((status, [la * n + c for la, c in zip(pairs[0::2], pairs[1::2], strict=True)]))
            at += 5 + 2 * m
        nets.append(conns)
    return words[15], nets


@pytest.mark.parametrize(
    ("offset", "region", "b1"),
    [(0, None, (10, 8)), (30_000, None, (10, 8)), (30_000, OBLIQUE, (9.185, 5.5))],
)
def test_a_walled_route_with_nothing_relaxed_crosses_only_in_a_window(
    monkeypatch: pytest.MonkeyPatch, offset: int, region: Any, b1: tuple[float, float]
) -> None:
    """The walls against the rule: random pad pairs across ANA's outline (one window, on its east edge),
    blocked stretches on one layer or both, the outline on the cell centres and 30 um off them, along the
    grid and oblique. Each pair is routed by a kernel with the zones the builder wrote, and its centrelines
    (one track per move, and one per straight stretch) go through PART-CROSS itself: a walled net whose route
    was not relaxed has no crossing outside the window, and the kernel's count is never above the rule's."""
    from copperlint import _native
    from copperlint.solver.route import negotiate as ng
    from copperlint.solver.route.obstacles import BLOCKED

    monkeypatch.setattr(zmod, "FAR_WINDOW_FACTOR", 10**9)  # every pair keeps its wall
    grid = Grid(GRID.x0 + offset, GRID.y0 + offset, GRID.p, GRID.nx, GRID.ny)
    nx, ny, n = grid.nx, grid.ny, grid.nx * grid.ny
    at = lambda x, y: grid.cell(  # noqa: E731
        (round(x * MM) - grid.x0 + grid.p // 2) // grid.p, (round(y * MM) - grid.y0 + grid.p // 2) // grid.p
    )
    rng = random.Random(11)
    native = _native.NATIVE
    kept = 0
    pairs = 16 if native is not None else 4
    for k in range(pairs):
        a = (round(rng.uniform(3, 7), 1), round(rng.uniform(3, 7), 1))  # inside either region
        side = rng.choice("EWNS")
        along, out = round(rng.uniform(0, 10), 1), round(rng.uniform(1.5, 3), 1)
        b = {"E": (10 + out, along), "W": (-out, along), "N": (along, 11.5), "S": (along, -out)}[side]
        board = window_pair(a, b, region, b1)
        plan = pair_plan(board, grid)
        ana = next(z for z in plan.zones if z.id == "ANA")
        s = next(i for i, nz in enumerate(plan.nets) if nz.net == "S")
        assert plan.nets[s].wall_gate >> ana.index & 1, (a, b)
        blk = np.zeros((1, 2, ny, nx), dtype=np.uint32)
        for _ in range(rng.randrange(0, 15)):
            x, y, length = rng.randrange(30, 150), rng.randrange(70, 190), rng.randrange(5, 40)
            layers = slice(None) if rng.random() < 0.5 else rng.randrange(2)
            if rng.random() < 0.5:
                blk[0, layers, y, x : x + length] = BLOCKED
            else:
                blk[0, layers, y : y + length, x] = BLOCKED
        pins = {
            "S": [(rng.randrange(2), at(*a)), (rng.randrange(2), at(*b))],
            "W": [(0, at(*b1)), (0, at(b1[0] + 3, b1[1]))],
        }
        for rows in pins.values():
            for _, c in rows:
                blk[0, :, c // nx, c % nx] = 0
        args = kernel_call(plan, grid, pins, blk)
        raw = ng.route_grid2_py(*args) if native is None or k % 8 == 0 else native.route_grid2(*args)
        assert raw is not None
        relaxed, nets = routed(np.frombuffer(raw, dtype=np.int64).tolist(), n)
        paths = [path for _status, path in nets[s]]
        per_move, merged = (rule_outside(*board, grid, "S", paths, m) for m in (False, True))
        outside = max(per_move, merged)
        zones = ng._parse_zones(plan.payload(), n, 2, len(plan.nets))
        assert zones is not None
        zones = ng._parse_cross(plan.cross_payload(), n, zones)
        assert zones is not None
        assert ng._crossings(zones, ana.index, paths, nx, n, 1000, 1414) <= min(per_move, merged), (a, b)
        if not relaxed and all(status == 0 for status, _path in nets[s]):
            kept += 1
            assert outside == 0, (a, b, [(st // n, *grid.ij(st % n)) for st in paths[0]])
    assert kept >= pairs * 2 // 3, kept


# --------------------------------------------------------------------------- the key against the rule


def lint_cost(
    board: tuple[Any, Any, dict[str, Any], dict[str, Any]], grid: Grid, paths: dict[str, Any]
) -> float:
    """The cost PART-CROSS itself reports (its ``violations``, weight 1) when ``paths`` (per net, kernel
    states) are the board's tracks, one track per move."""
    static, pl, it, facts = board
    n = grid.nx * grid.ny
    tracks = [
        Track(grid.center(a % n), grid.center(b % n), 150_000, ("F.Cu", "B.Cu")[a // n], net)
        for net, held in sorted(paths.items())
        for path in held
        for a, b in zip(path, path[1:], strict=False)
        if a // n == b // n
    ]
    rule = REGISTRY.get("PART-CROSS")
    found = rule.violations(
        static, pl, Routing(tracks=tuple(tracks)), it, RuleContext("PART-CROSS", 1.0, {}, facts=facts)
    )
    return sum(v.cost or 0.0 for v in found)


def test_the_keys_crossing_cost_is_the_cost_the_crossing_rule_reports() -> None:
    """Zones built with PART-CROSS as it is registered (no stand-in), prices of 0 so every net runs straight:
    the ``soft`` word of the kernel's key equals the cost the rule reports for the same centre lines, check by
    check. S crosses the shared edge outside the window (``outside``, one crossing for both partitions), U
    passes through ANA (``unzoned``, in and out), the supply trace VDDA leaves ANA by its west edge
    (``outside``), OWN stays inside. No crossing outside a window is free: the first one already costs the
    rule's weight, whatever ``max_crossings`` says (it limits crossings inside the windows)."""
    from copperlint import _native
    from copperlint.solver.route import negotiate as ng

    board = drawn_pair()
    static, pl, it, facts = board
    lim = {
        "id": "L1", "rule": "PART-CROSS", "param": "max_crossings", "value": 6, "on": {"net": "S"},
        "provenance": {"by": "human"}, "status": "approved",
    }  # fmt: skip
    it = {**it, "limits": [lim]}
    board = (static, pl, it, facts)
    nets = sorted(n.name for n in static.nets)
    plan = build_zones(
        static, pl, it, grid=GRID, layers=LAYERS, nets=nets, facts=facts,
        params=ZoneParams(mode="cost", zone_mult=0),
    )  # fmt: skip
    assert plan is not None and all(z.limit == 0 for z in plan.zones)
    w = next(z for z in plan.zones if z.id == "ANA").w_cross_q16
    assert w == 65536, "the rule's weight, 1 without a ruleset"
    n = GRID.nx * GRID.ny
    at = lambda x, y: GRID.cell(round((x * MM - GRID.x0) / GRID.p), round((y * MM - GRID.y0) / GRID.p))  # noqa: E731
    pins = {
        "S": [(0, at(5, 5)), (0, at(15, 5))],
        "U": [(0, at(2, -2)), (0, at(2, 11.5))],
        "VDDA": [(0, at(1, 6)), (0, at(-3, 6))],
        "OWN": [(0, at(4, 4)), (0, at(7, 3))],
    }
    args = kernel_call(plan, GRID, pins, np.zeros((1, 2, GRID.ny, GRID.nx), dtype=np.uint32))
    raw = ng.route_grid2_py(*args)
    assert raw is not None
    if _native.NATIVE is not None:
        assert _native.NATIVE.route_grid2(*args) == raw
    words = np.frombuffer(raw, dtype=np.int64).tolist()
    _relaxed, routes = routed(words, n)
    assert all(status == 0 for conns in routes for status, _ in conns)
    paths = {nz.net: [path for _status, path in routes[i]] for i, nz in enumerate(plan.nets)}
    each = {net: lint_cost(board, GRID, {net: held}) for net, held in paths.items()}
    assert each == {"OWN": 0.0, "S": 1.0, "U": 2.0, "VDDA": 1.0}
    soft = words[6 + words[5] + 1 + 3]  # the key block follows the unit block and its length word
    assert soft == round(sum(each.values()) * w) == 4 * 65536


# --------------------------------------------------------------------------- shared outlines against the rule


def seam_pair(
    a: tuple[float, float], d: tuple[float, float], owner: str, y: float
) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    """ANA (analog, drawn 0..10 mm square) and DIG (digital, drawn 10..20 mm square) share the edge x = 10 mm.
    B1 sits on that edge at ``y`` mm and is a boundary part of ``owner`` alone. S runs from A1 at ``a`` (in
    ANA) to D1 at ``d`` (in DIG): both partitions judge it by their windows. OWN stays in ANA."""
    nm = lambda p: (round(p[0] * MM), round(p[1] * MM))  # noqa: E731
    parts = [
        Part("A1", [("1", 0, 0, "S")], at=nm(a)),
        Part("A2", [("1", 0, 0, "OWN")], at=(2 * MM, 2 * MM)),
        Part("A3", [("1", 0, 0, "OWN")], at=(2 * MM, 8 * MM)),
        Part("D1", [("1", 0, 0, "S")], at=nm(d)),
        Part("B1", [("1", 0, 0, "W")], at=nm((10, y))),
        Part("X2", [("1", 0, 0, "W")], at=nm((10, 14))),
    ]
    static, pl, _ = build_parts(parts)
    ana = entry(
        "ANA",
        "analog",
        ["A1", "A2", "A3"],
        boundary=["B1"] if owner == "ANA" else [],
        region=square(0, 0, 10, 10),
    )
    dig = entry(
        "DIG", "digital", ["D1"], boundary=["B1"] if owner == "DIG" else [], region=square(10, 0, 20, 10)
    )
    return static, pl, {"partitions": [ana, dig]}, simple_facts(static)


def test_the_net_both_partitions_judge_goes_on_the_twin_and_the_others_stay_behind_their_own_windows() -> (
    None
):
    """B1 is DIG's boundary part alone: ANA has no window of its own. S (judged by both) is on ``ANA:shared``
    and walled there, with the band open at B1; OWN (ANA's alone) stays on ANA, whose band B1 does not open,
    and is priced there for want of a window."""
    plan = pair_plan(seam_pair((5, 5), (15, 5), "DIG", 5))
    ids = [z.id for z in plan.zones]
    assert "ANA:shared" in ids and "DIG:shared" not in ids, ids
    ana, twin, dig = (next(z for z in plan.zones if z.id == zid) for zid in ("ANA", "ANA:shared", "DIG"))
    assert ids.index("ANA:shared") < ids.index("DIG"), "a twin follows its partition's zones"
    at = lambda x, y: GRID.cell(round((x * MM - GRID.x0) / GRID.p), round((y * MM - GRID.y0) / GRID.p))  # noqa: E731
    assert at(9.9, 5) in cells(ana.gate) and at(9.9, 5) not in cells(twin.gate)
    assert at(10.1, 5) not in cells(dig.gate), "DIG's own window"
    assert gate_nets(plan, "ANA") == {"OWN"} and gate_nets(plan, "ANA:shared") == {"S"}
    s = next(nz for nz in plan.nets if nz.net == "S")
    assert s.wall_gate == 1 << twin.index | 1 << dig.index
    priced = {(c.net, c.zone, c.reason) for c in plan.cost_only}
    assert ("OWN", "ANA", "no_window") in priced and not [c for c in priced if c[0] == "S"]


GRID3 = Grid(-4 * MM, -4 * MM, 100_000, 260, 260)
"""Covers the three squares of ``corner_trio`` (0 to 20 mm both ways)."""


def corner_trio(own_window: bool = True) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    """ANA (analog, drawn 0..10 mm square) shares its east edge with DIG (digital, x 10..20 mm) and its north
    edge with AN2 (analog, y 10..20 mm). B1 on the east edge is DIG's boundary part alone, B2 on the north
    edge AN2's alone, and B0 on ANA's west edge ANA's own (left out without ``own_window``). S runs from ANA
    to DIG, T from ANA to AN2, R to both; OWN stays in ANA."""
    parts = [
        Part("A1", [("1", 0, 0, "S")], at=(5 * MM, 5 * MM)),
        Part("A2", [("1", 0, 0, "OWN")], at=(2 * MM, 2 * MM)),
        Part("A3", [("1", 0, 0, "T")], at=(3 * MM, 7 * MM)),
        Part("A4", [("1", 0, 0, "OWN")], at=(4 * MM, 2 * MM)),
        Part("A5", [("1", 0, 0, "R")], at=(7 * MM, 7 * MM)),
        Part("A6", [("1", 0, 0, "Q")], at=(2 * MM, 5 * MM)),
        Part("B0", [("1", 0, 0, "Q")], at=(0, 5 * MM)),
        Part("B1", [("1", 0, 0, "W")], at=(10 * MM, 5 * MM)),
        Part("B2", [("1", 0, 0, "V")], at=(5 * MM, 10 * MM)),
        Part("C1", [("1", 0, 0, "T")], at=(3 * MM, 15 * MM)),
        Part("C2", [("1", 0, 0, "R")], at=(7 * MM, 15 * MM)),
        Part("C3", [("1", 0, 0, "V")], at=(5 * MM, 17 * MM)),
        Part("D1", [("1", 0, 0, "S")], at=(15 * MM, 5 * MM)),
        Part("D2", [("1", 0, 0, "R")], at=(15 * MM, 7 * MM)),
        Part("D3", [("1", 0, 0, "W")], at=(17 * MM, 5 * MM)),
    ]
    static, pl, _ = build_parts(parts)
    ana = entry(
        "ANA",
        "analog",
        ["A1", "A2", "A3", "A4", "A5", "A6"],
        boundary=["B0"] if own_window else [],
        region=square(0, 0, 10, 10),
    )
    dig = entry("DIG", "digital", ["D1", "D2", "D3"], boundary=["B1"], region=square(10, 0, 20, 10))
    an2 = entry("AN2", "analog", ["C1", "C2", "C3"], boundary=["B2"], region=square(0, 10, 10, 20))
    return static, pl, {"partitions": [ana, dig, an2]}, simple_facts(static)


@pytest.mark.parametrize("own_window", [True, False])
def test_a_partition_between_two_neighbours_gets_a_twin_per_set_of_neighbours_that_judge_a_net(
    own_window: bool,
) -> None:
    """The partner of a shared twin is chosen per net. ANA lies between DIG and AN2, each with its one
    window on the edge it shares with ANA. S (ANA and DIG judge it) may leave ANA at DIG's window and not at
    AN2's, T (ANA and AN2) the other way round, R (all three) at both; OWN only at ANA's own window. One
    twin with every neighbour would hold no net here, and S and T would stay behind ANA's own windows."""
    plan = pair_plan(corner_trio(own_window), GRID3)
    ids = [z.id for z in plan.zones]
    twins = ["ANA:shared:AN2", "ANA:shared:AN2+DIG", "ANA:shared:DIG"]
    assert [i for i in ids if ":shared" in i] == twins, ids
    assert ids.index("ANA") < ids.index(twins[0]) and ids.index(twins[2]) < ids.index("DIG")
    zone = {z.id: z for z in plan.zones}
    assert all(zone[t].role == "shared" and zone[t].w_q16 == 0 for t in twins)
    assert [gate_nets(plan, t) for t in twins] == [{"T"}, {"R"}, {"S"}]
    assert gate_nets(plan, "ANA") == {"OWN", "Q"}, "the nets ANA judges alone keep to its own windows"
    assert {"S", "R"} <= gate_nets(plan, "DIG") and {"T", "R"} <= gate_nets(plan, "AN2")
    by = {nz.net: nz for nz in plan.nets}
    bit = lambda *zs: sum(1 << zone[zid].index for zid in zs)  # noqa: E731
    assert (by["S"].wall_gate, by["S"].price_gate) == (bit("ANA:shared:DIG", "DIG"), 0)
    assert (by["T"].wall_gate, by["T"].price_gate) == (bit("ANA:shared:AN2", "AN2"), 0)
    assert (by["R"].wall_gate, by["R"].price_gate) == (bit("ANA:shared:AN2+DIG", "AN2", "DIG"), 0)
    assert not [c for c in plan.cost_only if c.net in ("S", "T", "R")], plan.cost_only
    at = lambda x, y: GRID3.cell(round((x * MM - GRID3.x0) / GRID3.p), round((y * MM - GRID3.y0) / GRID3.p))  # noqa: E731
    gate = {zid: cells(zone[zid].gate) for zid in ("ANA", *twins)}
    east, north, west = at(9.9, 5), at(5, 9.9), at(0.1, 5)  # ANA's band at B1, B2 and B0
    assert [east in gate[t] for t in twins] == [True, False, False], "DIG's window: for S and R"
    assert [north in gate[t] for t in twins] == [False, False, True], "AN2's window: for T and R"
    assert east in gate["ANA"] and north in gate["ANA"], "no window of ANA's own"
    assert all((west in gate[zid]) is (not own_window) for zid in gate), "ANA's own window opens every one"
    priced = {(c.net, c.zone, c.reason) for c in plan.cost_only}
    assert (("OWN", "ANA", "no_window") in priced) is (not own_window)
    text = " ".join(plan.notes)
    assert "zone ANA:shared:DIG: 1 net(s) that DIG judges too" in text
    assert "zone ANA:shared:AN2+DIG: 1 net(s) that AN2, DIG judge too" in text


@pytest.mark.parametrize(
    ("owner", "y", "offset"),
    [("DIG", 5.0, 0), ("ANA", 5.0, 30_000), ("DIG", 9.3, 0), ("ANA", 0.8, 50_000), ("DIG", 5.0, 17_001)],
)
def test_a_route_through_the_other_partitions_window_on_a_shared_outline_is_no_finding(
    monkeypatch: pytest.MonkeyPatch, owner: str, y: float, offset: int
) -> None:
    """The shared twin against the rule: random pad pairs either side of the edge ANA and DIG share, the only
    window on that edge a boundary part of one of the two (in the middle of the edge, and close enough to
    its end that part of the window is past the mirrored stretch), blocked stretches, the edge on the cell
    centres and off them. Each pair is routed by a kernel with the zones the builder wrote and its centre
    lines go through PART-CROSS itself: a route with nothing relaxed has no crossing outside the windows,
    most pairs route without a relaxed search (before the twin every one was refused at the other
    partition's band or priced), and the kernel's count is never above the rule's."""
    from copperlint import _native
    from copperlint.solver.route import negotiate as ng
    from copperlint.solver.route.obstacles import BLOCKED

    monkeypatch.setattr(zmod, "FAR_WINDOW_FACTOR", 10**9)  # every pair keeps its wall
    grid = Grid(GRID.x0 + offset, GRID.y0 + offset, GRID.p, GRID.nx, GRID.ny)
    nx, ny, n = grid.nx, grid.ny, grid.nx * grid.ny
    at = lambda px, py: grid.cell(  # noqa: E731
        (round(px * MM) - grid.x0 + grid.p // 2) // grid.p, (round(py * MM) - grid.y0 + grid.p // 2) // grid.p
    )
    rng = random.Random(23)
    native = _native.NATIVE
    kept = 0
    pairs = 12 if native is not None else 3
    for k in range(pairs):
        a = (round(rng.uniform(2, 7.5), 1), round(rng.uniform(1.5, 8.5), 1))
        d = (round(rng.uniform(12.5, 18), 1), round(rng.uniform(1.5, 8.5), 1))
        board = seam_pair(a, d, owner, y)
        plan = pair_plan(board, grid)
        other = "DIG" if owner == "ANA" else "ANA"
        twin = next(z for z in plan.zones if z.id == f"{other}:shared")
        own = next(z for z in plan.zones if z.id == owner)
        s = next(i for i, nz in enumerate(plan.nets) if nz.net == "S")
        assert plan.nets[s].wall_gate == 1 << twin.index | 1 << own.index, (a, d)
        blk = np.zeros((1, 2, ny, nx), dtype=np.uint32)
        for _ in range(rng.randrange(0, 12)):
            bx, by, length = rng.randrange(50, 230), rng.randrange(70, 190), rng.randrange(5, 40)
            layers = slice(None) if rng.random() < 0.5 else rng.randrange(2)
            if rng.random() < 0.5:
                blk[0, layers, by, bx : bx + length] = BLOCKED
            else:
                blk[0, layers, by : by + length, bx] = BLOCKED
        pins = {"S": [(rng.randrange(2), at(*a)), (rng.randrange(2), at(*d))]}
        for _, c in pins["S"]:
            blk[0, :, c // nx, c % nx] = 0
        args = kernel_call(plan, grid, pins, blk)
        raw = ng.route_grid2_py(*args) if native is None or k % 6 == 0 else native.route_grid2(*args)
        assert raw is not None
        relaxed, nets = routed(np.frombuffer(raw, dtype=np.int64).tolist(), n)
        paths = [path for _status, path in nets[s]]
        per_move, merged = (rule_outside(*board, grid, "S", paths, m) for m in (False, True))
        zones = ng._parse_zones(plan.payload(), n, 2, len(plan.nets))
        assert zones is not None
        zones = ng._parse_cross(plan.cross_payload(), n, zones)
        assert zones is not None
        counted = sum(ng._crossings(zones, z.index, paths, nx, n, 1000, 1414) for z in (twin, own))
        assert counted <= min(per_move, merged), (a, d, counted, per_move, merged)
        if not relaxed and all(status == 0 for status, _path in nets[s]):
            kept += 1
            assert max(per_move, merged) == 0, (a, d, [(st // n, *grid.ij(st % n)) for st in paths[0]])
    assert kept >= pairs * 2 // 3, kept


def test_a_rule_switched_off_in_a_routing_entrys_terms_leaves_its_nets_without_that_rules_pairs() -> None:
    """``terms_off`` (a routing entry's ``terms``, resolved to nets by the plan): per rule the nets lose that
    rule's wall, price and cost, and no other rule's. The notes count them."""
    base = crossing_plan()
    assert gate_nets(base, "ANA") == {"S", "OWN", "VDDA"} and gate_nets(base, "ANA:unzoned") == {"U"}
    by = {nz.net: nz for nz in base.nets}
    dig = next(z for z in base.zones if z.id == "DIG")
    assert by["OWN"].wall_in >> dig.index & 1, "OWN is foreign to DIG"
    plan = crossing_plan(terms_off={"PART-CROSS": ["S", "U", "NO-SUCH-NET"], "PART-AD": ["OWN"]})
    ids = [z.id for z in plan.zones]
    assert "ANA:unzoned" not in ids and "DIG:shared" not in ids, "zones left without a net are not built"
    assert gate_nets(plan, "ANA") == {"OWN", "VDDA"}
    by = {nz.net: nz for nz in plan.nets}
    assert not (by["S"].wall_gate | by["S"].price_gate | by["U"].wall_gate | by["U"].price_gate)
    dig = next(z for z in plan.zones if z.id == "DIG")
    assert not (by["OWN"].wall_in | by["OWN"].price_in) >> dig.index & 1 and by["OWN"].mst_q16 == (0,) * len(
        ids
    )
    assert by["VDDA"].wall_in >> dig.index & 1, "PART-AD still walls the nets not switched off"
    assert by["OWN"].wall_gate, "and PART-CROSS still walls OWN"
    assert (
        "PART-CROSS: no zone wall, price or cost for 2 net(s) (switched off by a routing entry's terms)"
        in (plan.notes)
    )
    assert any(t.startswith("PART-AD: no zone wall, price or cost for 1 net(s)") for t in plan.notes)
    # a body zone's nets by AN-DIG-UNDER
    static, pl, it = mixed_board()
    nets = sorted(n.name for n in static.nets)
    kw: dict[str, Any] = {"grid": GRID, "layers": LAYERS, "nets": nets, "facts": simple_facts(static)}
    full = build_zones(static, pl, it, params=ZoneParams(mode="wall"), **kw)
    assert full is not None
    body = next(z for z in full.zones if z.kind == "body")
    gone = sorted(full.relations[body.id])
    cut = build_zones(static, pl, it, params=ZoneParams(mode="wall"), terms_off={"AN-DIG-UNDER": gone}, **kw)
    assert cut is not None and not [z for z in cut.zones if z.kind == "body"]
    assert [z.id for z in cut.zones] == [z.id for z in full.zones if z.kind != "body"]


def test_the_crossing_wall_needs_the_crossing_row_of_the_term_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit word of a zone is the allowance the term table's ``zone:cross`` row gives for crossings
    outside the windows (0); without the row no crossing wall is built."""
    from copperlint.rules import copper_terms as ct

    assert ct.crossing_limit(zmod.CROSSING_RULE) == 0 and ct.crossing_limit("PART-AD") is None
    monkeypatch.setattr(zmod, "crossing_limit", lambda _rid: None)
    plan = crossing_plan()
    assert all(not (nz.wall_gate | nz.price_gate) for nz in plan.nets)
    assert all(z.w_cross_q16 == 0 for z in plan.zones)
    assert any("has no crossing row in the router's term table" in t for t in plan.notes)
