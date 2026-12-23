"""Partition zones in a whole route: the mode comes from the option, else the intent; zones off is the route
without zones; the zones lie on the track layers and list the routed nets; the key's zone cost agrees with the
lint of the routed copper; partitions without a zone leave a note; in a gap both walled nets need, the yield
order says which one gives way; a walled net left open is routed once more without its zones; the result
names each relaxed net's yield rank, factor and source."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from part_ad_support import entry, mixed_board
from routed_board_builder import stackup
from soft_board_builder import MM, Part, build, rect, simple_facts

import copperlint.solver.route as route_module
from copperlint.core.model import Outline, Routing
from copperlint.routing import partition_zones_json
from copperlint.solver.route import RouteOptions, RouteResult, maze, route_board
from copperlint.solver.route import commit as commit_module
from copperlint.solver.wire import WireRules


def _route(intent_extra: dict[str, Any] | None = None, **options: Any) -> RouteResult:
    static, pl, it = mixed_board()
    static = replace(static, stackup=stackup(("F.Cu", "B.Cu")))
    pl = replace(pl, outline=Outline(rect(20 * MM, 20 * MM)))
    intent = {**it, **(intent_extra or {})}
    rt = Routing((), (), (), ())
    return route_board(static, pl, rt, intent, {}, simple_facts(static), WireRules(), RouteOptions(**options))


def _copper(r: RouteResult) -> tuple[Any, ...]:
    return (r.tracks, r.vias, r.key, r.units)


def test_zones_off_builds_no_zone_and_routes_as_without_the_option() -> None:
    off = _route(zones="off")
    assert off.partition_zones is None and off.zone_relaxed == 0
    assert _copper(off) == _copper(_route())
    assert off.costs == _route().costs and "zone_mult" not in off.costs


def test_wall_mode_builds_zones_on_the_track_layers_for_the_routed_nets() -> None:
    r = _route(zones="wall")
    pz = r.partition_zones
    assert pz is not None and pz.mode == "wall" and pz.zones
    assert all(z.layer_mask == 0b11 for z in pz.zones)
    assert sorted(nz.net for nz in pz.nets) == sorted(n.name for n in r.nets)
    assert pz.summary()["walled_pairs"] > 0
    assert r.costs["zone_mult"] == pz.zone_mult
    assert r.zone_relaxed == 0
    assert _copper(r) == _copper(_route(zones="wall"))


def test_cost_mode_prices_the_pairs_wall_mode_walls() -> None:
    wall = _route(zones="wall").partition_zones
    cost = _route(zones="cost").partition_zones
    assert wall is not None and cost is not None
    # every pair wall mode walls or prices (a crossing net of a zone without a window) cost mode prices
    assert wall.summary()["walled_pairs"] > 0
    assert cost.summary()["priced_pairs"] == wall.summary()["walled_pairs"] + wall.summary()["priced_pairs"]
    assert cost.summary()["walled_pairs"] == 0


def test_the_mode_comes_from_the_intent_unless_the_option_names_one() -> None:
    def entry(status: str) -> dict[str, Any]:
        row = {"id": "R1", "status": status, "scope": {"nets": "all"}, "params": {"zone_mode": "wall"}}
        return {"routing": [row]}

    by_intent = _route(entry("approved"))
    assert by_intent.partition_zones is not None and by_intent.partition_zones.mode == "wall"
    assert _route(entry("approved"), zones="off").partition_zones is None
    assert _route(entry("proposed")).partition_zones is None
    assert _route(entry("proposed"), include_proposed=True).partition_zones is not None


# --------------------------------------------------------------------------- the zone cost is the lint's


def _spi_board() -> tuple[Any, Any, dict[str, Any]]:
    """A digital net SPI whose straight run crosses the analog square 0..10 mm (region given)."""
    parts = [
        Part("A1", [("1", 0, 0, "A")], at=(5 * MM, 8 * MM)),
        Part("D1", [("1", 0, 0, "SPI")], at=(-5 * MM, 5 * MM), half=(MM // 4, MM // 4)),
        Part("D2", [("1", 0, 0, "SPI")], at=(15 * MM, 5 * MM), half=(MM // 4, MM // 4)),
    ]
    static, pl, _ = build(parts)
    square = [[0, 0], [10, 0], [10, 10], [0, 10]]
    intent = {
        "partitions": [
            {**entry("ANA", "analog", ["A1"]), "region_mm": square},
            entry("DIG", "digital", ["D1", "D2"]),
        ]
    }
    return static, pl, intent


def _clock_board() -> tuple[Any, Any, dict[str, Any]]:
    """A clock net CLK whose straight run passes under the body of the converter U1 (courtyard 3 mm)."""
    parts = [
        Part("U1", [("1", 0, 0, "AIN"), ("2", MM, 0, "SCLK")], at=(0, 0), half=(3 * MM, 3 * MM)),
        Part("U2", [("1", 0, 0, "CLK"), ("2", 0, MM, "SCLK")], at=(-10 * MM, 1 * MM)),
        Part("U3", [("1", 0, 0, "CLK")], at=(10 * MM, 1 * MM)),
    ]
    static, pl, _ = build(parts)
    approved = {"provenance": {"by": "human"}, "status": "approved"}
    intent = {
        "data_converters": [
            {**approved, "id": "ADC1", "part": "U1", "analog_pins": ["U1.1"], "digital_pins": ["U1.2"]}
        ],
        "net_classes": [{**approved, "id": "N1", "nets": ["CLK"], "kind": "clock"}],
    }
    return static, pl, intent


def _routed_lint(make: Any, zones: str | None) -> tuple[RouteResult, list[Any]]:
    """The route of a fixture board in a zones mode, and the PART-AD net findings and AN-DIG-UNDER findings
    of its copper."""
    import copperlint.rules.builtin  # noqa: F401  (registers the rules)
    from copperlint.copper import CopperModel
    from copperlint.rules.base import RuleContext
    from copperlint.rules.builtin.an_dig_under import AnDigUnder
    from copperlint.rules.builtin.part_ad import PartAd

    static, pl, intent = make()
    static = replace(static, stackup=stackup(("F.Cu", "B.Cu")))
    pl = replace(pl, outline=Outline(rect(20 * MM, 20 * MM)))
    facts = simple_facts(static)
    r = route_board(
        static, pl, Routing((), (), (), ()), intent, {}, facts, WireRules(), RouteOptions(zones=zones)
    )
    routing = Routing(tracks=r.tracks, vias=r.vias)
    found: list[Any] = []
    for rule in (PartAd(), AnDigUnder()):
        ctx = RuleContext(rule.id, 1.0, {}, facts=facts)
        ctx.copper = CopperModel(static, pl, routing)
        vs = rule.violations(static, pl, routing, intent, ctx)
        found += [v for v in vs if rule.id != "PART-AD" or v.discriminator.startswith("net:")]
    return r, found


@pytest.mark.parametrize("make", [_spi_board, _clock_board], ids=["partition", "body"])
def test_the_zone_cost_is_zero_exactly_when_the_lint_finds_nothing(make: Any) -> None:
    """Zones off: the lint finds the foreign run. Cost and wall mode: the key's zone cost of the committed
    copper (after cleanup and chamfer) is above 0 exactly when PART-AD / AN-DIG-UNDER find it; a wall leaves
    nothing to find."""
    off, found_off = _routed_lint(make, "off")
    assert found_off, "the fixture's straight run is foreign copper"
    for mode in ("cost", "wall"):
        r, found = _routed_lint(make, mode)
        assert r.partition_zones is not None and r.partition_zones.zones
        assert r.key.open == 0
        assert (r.key.soft > 0) == bool(found), (mode, r.key, found)
        if mode == "wall":
            assert found == [] and r.zone_relaxed == 0 and r.relaxed == ()
    assert off.partition_zones is None


def test_partitions_without_a_zone_leave_a_note() -> None:
    """Zones asked for, partitions approved, nothing built (PART-AD off): the result says why; a board
    without partitions says nothing."""
    r = _route(
        {"priorities": {"status": "approved", "rules": {"PART-AD": "off", "AN-DIG-UNDER": "off"}}},
        zones="wall",
    )
    assert r.partition_zones is None
    assert any(
        n.startswith("zones (wall): none built for 2 partition(s)") and "PART-AD" in n for n in r.notes
    ), r.notes


def _gap_board() -> tuple[Any, Any, dict[str, Any]]:
    """Two analog partitions over the whole height of x 0..10 mm, a 0.3 mm gap between them at y 5 mm: the
    digital nets S1 (no speed information: slow) and S2 (a clock class: fast) both cross it, and on one track
    layer only one fits."""
    half = MM // 4
    parts = [
        Part("A1", [("1", 0, 0, "A1")], at=(5 * MM, -6 * MM)),
        Part("A2", [("1", 0, 0, "A2")], at=(5 * MM, 16 * MM)),
        Part("D1", [("1", 0, 0, "S1"), ("2", 0, MM, "S2")], at=(-5 * MM, 4 * MM), half=(half, half)),
        Part("D2", [("1", 0, 0, "S1"), ("2", 0, MM, "S2")], at=(15 * MM, 4 * MM), half=(half, half)),
    ]
    static, pl, _ = build(parts)
    approved = {"provenance": {"by": "human"}, "status": "approved"}
    intent = {
        "partitions": [
            {**entry("ANA1", "analog", ["A1"]), "region_mm": [[0, -40], [10, -40], [10, 4.85], [0, 4.85]]},
            {**entry("ANA2", "analog", ["A2"]), "region_mm": [[0, 5.15], [10, 5.15], [10, 40], [0, 40]]},
            entry("DIG", "digital", ["D1", "D2"]),
        ],
        "net_classes": [{**approved, "id": "C", "nets": ["S2"], "kind": "clock"}],
    }
    return static, pl, intent


def _route_gap(order: str, extra: dict[str, Any] | None = None) -> RouteResult:
    static, pl, intent = _gap_board()
    intent = {**intent, **(extra or {})}
    static = replace(static, stackup=stackup(("F.Cu", "B.Cu")))
    pl = replace(pl, outline=Outline(rect(20 * MM, 20 * MM)))
    options = RouteOptions(zones="wall", yield_by_speed=order, layers=("F.Cu",))
    return route_board(
        static, pl, Routing((), (), (), ()), intent, {}, simple_facts(static), WireRules(), options
    )


def test_in_a_gap_both_walled_nets_need_the_yield_order_says_who_gives_way() -> None:
    """``analog_first``: the slow net gives way; ``faster``: the fast one; ``off``: nobody, negotiation runs
    on and the legal stage relaxes a wall (cause ``walled_out``). Every connection is routed in all three, and
    the yield order spends fewer units."""
    off = _route_gap("off")
    assert off.partition_zones is not None and off.partition_zones.yields == ()
    assert [(net, cause) for net, _, cause in off.relaxed] == [("S1", "walled_out")]
    spent = sum(off.units.values())
    for order, who in (("analog_first", "S1"), ("faster", "S2")):
        r = _route_gap(order)
        assert r.key.open == 0 and off.key.open == 0
        assert [(net, cause) for net, _, cause in r.relaxed] == [(who, "yield")], order
        assert r.partition_zones is not None and r.partition_zones.summary()["yield_by_speed"] == order
        assert sum(r.units.values()) < spent
    assert _route_gap("analog_first").relaxed == _route_gap("analog_first").relaxed


def test_the_commit_order_stays_the_plans_unless_quiet_first_is_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """By default the nets keep their plan order inside each tier; the intent's ``yield_commit_order:
    quiet_first`` reorders them (and the summary names the order used)."""
    asked: list[int] = []
    original = route_module.quiet_first

    def spy(tiers: Any, factors: Any) -> list[int]:
        asked.append(len(tiers))
        return original(tiers, factors)

    monkeypatch.setattr(route_module, "quiet_first", spy)
    static, pl, intent = _gap_board()
    static = replace(static, stackup=stackup(("F.Cu", "B.Cu")))
    pl = replace(pl, outline=Outline(rect(20 * MM, 20 * MM)))
    options = RouteOptions(zones="wall", yield_by_speed="analog_first", layers=("F.Cu",))
    for commit, calls in (("plan", 0), ("quiet_first", 1)):
        asked.clear()
        entry = {"id": "R", "status": "approved", "scope": {"nets": "all"}}
        doc = {**intent, "routing": [{**entry, "params": {"yield_commit_order": commit}}]}
        r = route_board(
            static, pl, Routing((), (), (), ()), doc, {}, simple_facts(static), WireRules(), options
        )
        assert len(asked) == calls, commit
        assert r.partition_zones is not None and r.partition_zones.summary()["yield_commit_order"] == commit
    asked.clear()
    r = route_board(
        static, pl, Routing((), (), (), ()), intent, {}, simple_facts(static), WireRules(), options
    )
    assert asked == [] and r.partition_zones is not None
    assert r.partition_zones.summary()["yield_commit_order"] == "plan"


def test_the_result_names_the_rank_factor_and_source_of_each_relaxed_net() -> None:
    """``analog_first``: S1 gave way; its row in ``per_net`` says why (slow, 2000, no speed information), the
    cost words hold the factor table and the stall count, and the rows validate against route@0."""
    r = _route_gap("analog_first")
    assert r.partition_zones is not None
    doc = partition_zones_json(r.partition_zones, r.relaxed)
    assert doc["per_net"] == [
        {
            "net": "S1",
            "relaxed": 1,
            "yielded": 1,
            "unzoned": 0,
            "rank": 1,
            "factor": 2000,
            "source": "default",
        }
    ]
    assert doc["yield_by_speed"] == "analog_first" and doc["relaxed"][0]["cause"] == "yield"
    table = {k: v for k, v in r.costs.items() if k.startswith("yield_")}
    assert table == {
        "yield_quiet_permille": 500,
        "yield_slow_permille": 2000,
        "yield_medium_permille": 1500,
        "yield_fast_permille": 1000,
        "yield_stall": 3,
    }
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas" / "route.schema.json").read_text("utf-8")
    )
    pz_schema = schema["properties"]["body"]["properties"]["partition_zones"]
    item = {**pz_schema["properties"]["per_net"]["items"], "$defs": schema["$defs"]}
    for row in doc["per_net"]:
        assert not list(Draft202012Validator(item).iter_errors(row))
    off = _route_gap("off")
    assert off.partition_zones is not None
    rows = partition_zones_json(off.partition_zones, off.relaxed)["per_net"]
    assert rows == [{"net": "S1", "relaxed": 1, "yielded": 0, "unzoned": 0}], "no yield order: no rank"
    assert not any(k.startswith("yield_") for k in off.costs)


def test_a_walled_net_left_open_is_routed_once_more_without_its_zones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every zoned kernel call returns S1 open (as a capped relaxed search would): the reroute without zones
    routes it, the result is kept (fewer open), and its connection is relaxed with cause ``unzoned``. With
    yield ``off`` there is no such reroute."""
    original = commit_module.Session.run

    def run(self: Any, indices: Any, mode: int, stage: Any = None, **kw: Any) -> Any:
        out = original(self, indices, mode, stage, **kw)
        if not kw.get("zoned", True):
            return out
        for i, (_pins, conns) in zip(indices, out, strict=True):
            if self.nets[i].plan.name == "S1":
                conns[:] = [replace(c, status=maze.NO_PATH, path=()) for c in conns]
        return out

    monkeypatch.setattr(commit_module.Session, "run", run)
    r = _route_gap("analog_first")
    assert r.key.open == 0
    assert [(net, cause) for net, _, cause in r.relaxed] == [("S1", "unzoned")]
    assert r.partition_zones is not None
    rows = partition_zones_json(r.partition_zones, r.relaxed)["per_net"]
    assert rows[0]["unzoned"] == 1 and rows[0]["yielded"] == 0
    off = _route_gap("off")
    assert off.key.open == 1, "yield off: no reroute without zones, S1 stays open"
    assert not any("never gives way" in n for n in r.notes), "S1 may give way: no note"


def test_a_walled_net_the_first_call_left_open_is_searched_again_alone_with_its_zones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every call on all nets returns S1 open (as a walled search that ended on its cap in the negotiation):
    one call for S1 alone, with its zones, routes it (the walls first, then the priced retry), with the yield
    step on or off, and no reroute without zones follows."""
    original = commit_module.Session.run
    calls: list[tuple[int, bool]] = []

    def run(self: Any, indices: Any, mode: int, stage: Any = None, **kw: Any) -> Any:
        out = original(self, indices, mode, stage, **kw)
        calls.append((mode, kw.get("zoned", True)))
        if mode == 0:
            for i, (_pins, conns) in zip(indices, out, strict=True):
                if self.nets[i].plan.name == "S1":
                    conns[:] = [replace(c, status=maze.NO_PATH, path=()) for c in conns]
        return out

    monkeypatch.setattr(commit_module.Session, "run", run)
    for order in ("off", "analog_first"):
        calls.clear()
        r = _route_gap(order)
        assert r.key.open == 0, order
        assert (1, True) in calls and (1, False) not in calls, (order, calls)
        assert [(net, cause) for net, _, cause in r.relaxed] == [("S1", "walled_out")], order


def test_a_net_that_never_gives_way_routed_through_its_wall_gets_a_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S1 is a sensor chain net (yield rank 0) left open by every zoned call: the reroute without zones still
    routes it through its wall, and the route notes say that a net that never gives way had no way round."""
    original = commit_module.Session.run

    def run(self: Any, indices: Any, mode: int, stage: Any = None, **kw: Any) -> Any:
        out = original(self, indices, mode, stage, **kw)
        if not kw.get("zoned", True):
            return out
        for i, (_pins, conns) in zip(indices, out, strict=True):
            if self.nets[i].plan.name == "S1":
                conns[:] = [replace(c, status=maze.NO_PATH, path=()) for c in conns]
        return out

    monkeypatch.setattr(commit_module.Session, "run", run)
    chain = {"provenance": {"by": "human"}, "status": "approved", "id": "SC", "p": "S1", "n": "S1"}
    r = _route_gap("analog_first", {"sensor_chains": [chain]})
    assert [(net, cause) for net, _, cause in r.relaxed] == [("S2", "yield"), ("S1", "unzoned")], (
        "the clock gives way in the gap; S1 is routed without zones"
    )
    assert r.partition_zones is not None
    rows = partition_zones_json(r.partition_zones, r.relaxed)["per_net"]
    assert [(row["net"], row["rank"], row["factor"]) for row in rows] == [("S1", 0, 500), ("S2", 3, 1000)]
    assert [n for n in r.notes if "never gives way" in n] == [
        "zones: S1 never gives way (yield rank 0) but had no way round: routed through its wall in ANA1 "
        "(cause unzoned)"
    ]


# --------------------------------------------------------------------------- key and walls against the lint


def _lint_route(
    board: tuple[Any, Any, dict[str, Any]],
    zones: str | None,
    extra: dict[str, Any] | None = None,
    traces: tuple[str, ...] = (),
    size_mm: int = 20,
) -> tuple[RouteResult, list[dict[str, Any]]]:
    """The route of a code-built board in a zones mode, and what the whole lint (the built-in rules with
    their own weights) reports for its copper from PART-CROSS, PART-AD and AN-DIG-UNDER: the findings that
    name a net (where a part sits is not the router's). ``traces``: supply nets routed as tracks (the facts
    call every supply net a plane net otherwise)."""
    from copperlint.pipeline import default_ruleset
    from copperlint.rules.engine import lint

    static, pl, intent = board
    intent = {**intent, **(extra or {})}
    static = replace(static, stackup=stackup(("F.Cu", "B.Cu")))
    pl = replace(pl, outline=Outline(rect(size_mm * MM, size_mm * MM)))
    facts = simple_facts(static)
    for row in facts["nets"]:
        if row["name"] in traces:
            row["plane_net"] = False
    r = route_board(
        static, pl, Routing((), (), (), ()), intent, {}, facts, WireRules(), RouteOptions(zones=zones)
    )
    body = lint(
        static, pl, Routing(tracks=r.tracks, vias=r.vias), intent, {}, default_ruleset(), facts=facts
    )["body"]
    rules = ("PART-CROSS", "PART-AD", "AN-DIG-UNDER")
    return r, [v for v in body["violations"] if v["rule"] in rules and v.get("nets")]


def _through_board() -> tuple[Any, Any, dict[str, Any]]:
    """ANA (analog, drawn 0..10 mm square; boundary part F1 on its east edge at y 3 mm) and DIG (digital,
    two parts north-east of it). Z joins two parts of no partition west and east of ANA: its straight run
    passes through the analog region. The supply trace VDD joins A1 (in ANA, at y 8 mm) and R1 east of ANA:
    its straight run leaves ANA far from F1."""
    q = MM // 4
    parts = [
        Part("A1", [("1", 0, 0, "AN"), ("2", MM, 0, "VDD")], at=(5 * MM, 8 * MM), half=(MM, q)),
        Part("A2", [("1", 0, 0, "AN")], at=(5 * MM, 2 * MM), half=(q, q)),
        Part("F1", [("1", 0, 0, "FB")], at=(10 * MM, 3 * MM), half=(q, q)),
        Part("D1", [("1", 0, 0, "DD")], at=(15 * MM, 12 * MM), half=(q, q)),
        Part("D2", [("1", 0, 0, "DD")], at=(17 * MM, 12 * MM), half=(q, q)),
        Part("P1", [("1", 0, 0, "Z")], at=(-5 * MM, 5 * MM), half=(q, q)),
        Part("P2", [("1", 0, 0, "Z")], at=(15 * MM, 5 * MM), half=(q, q)),
        Part("R1", [("1", 0, 0, "VDD")], at=(15 * MM, 8 * MM), half=(q, q)),
    ]
    static, pl, _ = build(parts)
    square = [[0, 0], [10, 0], [10, 10], [0, 10]]
    ana = {**entry("ANA", "analog", ["A1", "A2"], boundary=["F1"]), "region_mm": square}
    return static, pl, {"partitions": [ana, entry("DIG", "digital", ["D1", "D2"])]}


def _unpriced(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Zones in the mode the option names with search prices of 0: nothing steers the search away from a
    zone, and the key carries the zone cost of what it found."""
    row = {"id": "R0", "status": "approved", "scope": {"nets": "all"}, "params": {"zone_mult": 0}}
    return {"routing": [{**row, **(extra or {})}]}


def test_unzoned_nets_and_supply_traces_get_the_walls_the_crossing_rule_implies() -> None:
    """Unzoned nets and supply traces, against the lint itself. Zones off: the digital net of parts outside
    every partition runs through the analog region (PART-CROSS ``unzoned``, in and out) and the supply trace
    leaves it outside the window (``outside``). Priced at 0 the search still takes both ways and the key
    carries exactly that cost: the rule's weight per crossing, from the first one. Walled, the net goes
    round the region, the supply trace leaves through the window of the boundary part, nothing is relaxed
    and the lint finds nothing."""
    off, found_off = _lint_route(_through_board(), "off", traces=("VDD",))
    by = {v["nets"][0]: v for v in found_off}
    assert set(by) == {"VDD", "Z"} and all(v["rule"] == "PART-CROSS" for v in found_off), found_off
    assert (by["Z"]["measured"], by["VDD"]["measured"]) == (2, 1)
    assert (
        "outside every partition" in by["Z"]["hint"] and "outside the crossing windows" in by["VDD"]["hint"]
    )
    assert off.key.soft == 0 and off.partition_zones is None

    priced, found = _lint_route(_through_board(), "cost", _unpriced(), traces=("VDD",))
    assert [(v["nets"], v["measured"]) for v in found] == [(v["nets"], v["measured"]) for v in found_off]
    assert priced.key.soft == round(sum(v["cost"] for v in found) * 65536) > 0
    pz = priced.partition_zones
    assert pz is not None and all(z.limit == 0 for z in pz.zones)
    w = next(z for z in pz.zones if z.id == "ANA").w_cross_q16
    assert priced.key.soft == 3 * w, "three crossings, each at the rule's weight"

    wall, found = _lint_route(_through_board(), "wall", traces=("VDD",))
    pz = wall.partition_zones
    assert pz is not None
    masks = {nz.net: nz for nz in pz.nets}
    index = {z.id: z.index for z in pz.zones}
    assert masks["Z"].wall_gate == 1 << index["ANA:unzoned"], "closed all round, no window"
    assert masks["VDD"].wall_gate == 1 << index["ANA"], "a supply trace is gated like a signal"
    assert found == [] and wall.key.soft == 0 and wall.key.open == 0
    assert wall.zone_relaxed == 0 and wall.relaxed == ()
    assert wall.key.tie > off.key.tie, "the way round and the way through the window are longer"


def _shared_board() -> tuple[Any, Any, dict[str, Any]]:
    """ANA (drawn, x -9..0 mm) and DIG (drawn, x 0..9 mm) share the edge x = 0. The converter U1 on that edge
    is a boundary part of ANA alone; DIG's own boundary part W2 sits 8 mm up the edge. X runs from A1 to D1
    straight past U1."""
    q = MM // 4
    parts = [
        Part("A1", [("1", 0, 0, "X")], at=(-5 * MM, 0), half=(q, q)),
        Part("A2", [("1", 0, 0, "AA")], at=(-5 * MM, 3 * MM), half=(q, q)),
        Part("A3", [("1", 0, 0, "AA")], at=(-7 * MM, 3 * MM), half=(q, q)),
        Part("D1", [("1", 0, 0, "X")], at=(5 * MM, 0), half=(q, q)),
        Part("D2", [("1", 0, 0, "DD")], at=(5 * MM, 3 * MM), half=(q, q)),
        Part("D3", [("1", 0, 0, "DD")], at=(7 * MM, 3 * MM), half=(q, q)),
        Part("U1", [("1", 0, 0, "U")], at=(0, 0), half=(MM // 2, MM // 2)),
        Part("W2", [("1", 0, 0, "W")], at=(0, 8 * MM), half=(MM // 2, MM // 2)),
    ]
    static, pl, _ = build(parts)
    ana = entry("ANA", "analog", ["A1", "A2", "A3"], boundary=["U1"])
    dig = entry("DIG", "digital", ["D1", "D2", "D3"], boundary=["W2"])
    intent = {
        "partitions": [
            {**ana, "region_mm": [[-9, -9], [0, -9], [0, 9], [-9, 9]]},
            {**dig, "region_mm": [[0, -9], [9, -9], [9, 9], [0, 9]]},
        ]
    }
    return static, pl, intent


def test_a_net_two_partitions_judge_crosses_their_shared_outline_at_a_window_of_either() -> None:
    """PART-CROSS accepts a crossing of an outline two partitions share in a window of either. X passes U1,
    ANA's boundary part: the lint is clean with zones off, so the walls may not refuse that route. X is
    walled on the ``:shared`` twins of both partitions, the route is the one of zones off, nothing is relaxed
    and the lint stays clean."""
    off, found_off = _lint_route(_shared_board(), "off", size_mm=10)
    assert found_off == []
    wall, found = _lint_route(_shared_board(), "wall", size_mm=10)
    pz = wall.partition_zones
    assert pz is not None
    index = {z.id: z.index for z in pz.zones}
    assert {"ANA:shared", "DIG:shared"} <= set(index)
    x = next(nz for nz in pz.nets if nz.net == "X")
    assert x.wall_gate == 1 << index["ANA:shared"] | 1 << index["DIG:shared"] and not x.price_gate
    assert wall.zone_relaxed == 0 and wall.relaxed == () and found == []
    assert (wall.tracks, wall.vias) == (off.tracks, off.vias) and wall.key.soft == 0
    summary = partition_zones_json(pz, wall.relaxed)
    assert {z["id"]: z["role"] for z in summary["zones"] if z["id"].endswith(":shared")} == {
        "ANA:shared": "shared",
        "DIG:shared": "shared",
    }


def _corner_board() -> tuple[Any, Any, dict[str, Any]]:
    """ANA (analog, drawn 0..10 mm square) shares its east edge with DIG (digital, x 10..20 mm) and its north
    edge with AN2 (analog, y 10..20 mm). Each has one boundary part: ANA's B0 on its west edge, DIG's B1 on
    the east edge, AN2's B2 on the north edge. S runs from ANA to DIG, T from ANA to AN2."""
    q = MM // 4
    parts = [
        Part("A1", [("1", 0, 0, "S")], at=(5 * MM, 5 * MM), half=(q, q)),
        Part("A2", [("1", 0, 0, "OWN")], at=(2 * MM, 2 * MM), half=(q, q)),
        Part("A3", [("1", 0, 0, "T")], at=(3 * MM, 7 * MM), half=(q, q)),
        Part("A4", [("1", 0, 0, "OWN")], at=(2 * MM, 4 * MM), half=(q, q)),
        Part("A5", [("1", 0, 0, "Q")], at=(2 * MM, 5 * MM), half=(q, q)),
        Part("B0", [("1", 0, 0, "Q")], at=(0, 5 * MM), half=(MM // 2, MM // 2)),
        Part("B1", [("1", 0, 0, "W")], at=(10 * MM, 5 * MM), half=(MM // 2, MM // 2)),
        Part("B2", [("1", 0, 0, "V")], at=(5 * MM, 10 * MM), half=(MM // 2, MM // 2)),
        Part("C1", [("1", 0, 0, "T")], at=(3 * MM, 15 * MM), half=(q, q)),
        Part("C2", [("1", 0, 0, "V")], at=(5 * MM, 15 * MM), half=(q, q)),
        Part("D1", [("1", 0, 0, "S")], at=(15 * MM, 5 * MM), half=(q, q)),
        Part("D2", [("1", 0, 0, "W")], at=(15 * MM, 8 * MM), half=(q, q)),
    ]
    static, pl, _ = build(parts)
    ana = entry("ANA", "analog", ["A1", "A2", "A3", "A4", "A5"], boundary=["B0"])
    dig = entry("DIG", "digital", ["D1", "D2"], boundary=["B1"])
    an2 = entry("AN2", "analog", ["C1", "C2"], boundary=["B2"])
    intent = {
        "partitions": [
            {**ana, "region_mm": [[0, 0], [10, 0], [10, 10], [0, 10]]},
            {**dig, "region_mm": [[10, 0], [20, 0], [20, 10], [10, 10]]},
            {**an2, "region_mm": [[0, 10], [10, 10], [10, 20], [0, 20]]},
        ]
    }
    return static, pl, intent


def test_a_partition_with_two_neighbours_opens_each_shared_outline_for_the_nets_of_that_neighbour() -> None:
    """A partition between two others, each sharing other nets with it. The rule accepts S at B1 (DIG's
    window) and T at B2 (AN2's window), so the walls may not refuse those ways. Each net is walled on the
    twin of ANA that holds its own neighbour, nothing is relaxed and the lint is clean (with one twin for
    both neighbours neither net was on it, and both were routed through ANA's wall and listed as
    relaxed)."""
    wall, found = _lint_route(_corner_board(), "wall", size_mm=20)
    pz = wall.partition_zones
    assert pz is not None
    index = {z.id: z.index for z in pz.zones}
    assert {"ANA:shared:AN2", "ANA:shared:DIG"} <= set(index) and "ANA:shared" not in index, sorted(index)
    masks = {nz.net: nz for nz in pz.nets}
    assert masks["S"].wall_gate == 1 << index["ANA:shared:DIG"] | 1 << index["DIG"]
    assert masks["T"].wall_gate == 1 << index["ANA:shared:AN2"] | 1 << index["AN2"]
    assert not (masks["S"].price_gate | masks["T"].price_gate)
    assert wall.zone_relaxed == 0 and wall.relaxed == () and found == []
    assert wall.key.soft == 0 and wall.key.open == 0


def test_a_net_inside_its_own_body_allowance_costs_nothing_and_routes_as_with_zones_off() -> None:
    """AN-DIG-UNDER with an approved ``max_under_mm`` of 10 mm for CLK alone (the body is 6 mm wide): the
    lint reports nothing for CLK under the converter, so the router neither walls it off the body, nor
    prices it there, nor carries a cost for it: the route of zones off, in wall and in cost mode."""
    lim = {
        "id": "L1", "rule": "AN-DIG-UNDER", "param": "max_under_mm", "value": 10.0, "on": {"net": "CLK"},
        "provenance": {"source": "test"}, "status": "approved",
    }  # fmt: skip
    off, found_off = _lint_route(_clock_board(), "off", {"limits": [lim]})
    assert found_off == []
    for mode in ("wall", "cost"):
        r, found = _lint_route(_clock_board(), mode, {"limits": [lim]})
        assert found == [] and r.key.soft == 0, mode
        assert (r.tracks, r.vias, r.key) == (off.tracks, off.vias, off.key), mode
        pz = r.partition_zones
        if pz is not None:
            clk = next(nz for nz in pz.nets if nz.net == "CLK")
            body = [z.index for z in pz.zones if z.kind == "body"]
            assert not any((clk.wall_in | clk.price_in) >> i & 1 for i in body)
            assert not [c for c in pz.cost_only if c.net == "CLK"]
    # without the net's own allowance the wall is there and the route goes round the body
    walled, found = _lint_route(_clock_board(), "wall")
    assert found == [] and walled.key.tie > off.key.tie


def test_a_routing_entrys_terms_switch_a_rules_zone_term_off_for_the_entrys_nets() -> None:
    """``routing[].terms``: for the nets of the entry's scope the rule's walls, prices and key cost are
    gone, other rules and other nets keep theirs, and of two entries that name a net and a rule the later
    by id decides (whatever their order in the file)."""
    base = _route(zones="wall").partition_zones
    assert base is not None
    index = {z.id: z.index for z in base.zones}
    was = {nz.net: nz for nz in base.nets}
    assert was["N3"].wall_in >> index["ANA"] & 1 and was["N3"].price_gate >> index["DIG"] & 1
    assert was["N4"].wall_gate >> index["ANA"] & 1
    rows = [
        {"id": "R2", "status": "approved", "scope": {"nets": ["N4"]}, "terms": {"PART-CROSS": "on"}},
        {"id": "R0", "status": "approved", "scope": {"nets": "all"}},
        {
            "id": "R1",
            "status": "approved",
            "scope": {"nets": ["N3", "N4"]},
            "terms": {"PART-AD": "off", "PART-CROSS": "off"},
        },
    ]
    r = _route({"routing": rows}, zones="wall")
    pz = r.partition_zones
    assert pz is not None and [z.id for z in pz.zones] == [z.id for z in base.zones]
    now = {nz.net: nz for nz in pz.nets}
    body = next(z.index for z in pz.zones if z.kind == "body")
    assert now["N3"].wall_in == 1 << body, "AN-DIG-UNDER's wall stays"
    assert not (now["N3"].wall_gate | now["N3"].price_gate | now["N3"].price_in)
    assert now["N4"] == was["N4"], "R2 switches PART-CROSS on again for N4, and PART-AD had no pair with it"
    assert all(now[n] == was[n] for n in was if n not in ("N3", "N4"))
    assert not [c for c in pz.cost_only if c.net == "N3"]
    assert sum("switched off by a routing entry's terms" in t for t in pz.notes) == 2
    proposed = [{**row, "status": "proposed"} if row["id"] == "R1" else row for row in rows]
    kept = _route({"routing": proposed}, zones="wall").partition_zones
    assert kept is not None and kept.nets == base.nets, "a proposed entry switches nothing"
