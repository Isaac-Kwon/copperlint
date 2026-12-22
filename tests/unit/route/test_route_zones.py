"""Partition zones in a whole route: the mode comes from the option, else the intent; zones off is the route
without zones; the zones lie on the track layers and list the routed nets."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from part_ad_support import mixed_board
from routed_board_builder import stackup
from soft_board_builder import MM, rect, simple_facts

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
