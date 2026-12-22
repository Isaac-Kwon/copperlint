"""Partition zones in a whole route: the mode comes from the option, else the intent; zones off is the route
without zones; the zones lie on the track layers and list the routed nets; the key's zone cost agrees with the
lint of the routed copper; partitions without a zone leave a note; in a gap both walled nets need, the yield
order says which one gives way."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from part_ad_support import entry, mixed_board
from routed_board_builder import stackup
from soft_board_builder import MM, Part, build, rect, simple_facts

from copperlint.core.model import Outline, Routing
from copperlint.solver.route import RouteOptions, RouteResult, route_board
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
    assert cost.summary()["priced_pairs"] == wall.summary()["walled_pairs"] > 0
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


def _route_gap(order: str) -> RouteResult:
    static, pl, intent = _gap_board()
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
