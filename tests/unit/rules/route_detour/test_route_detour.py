"""ROUTE-DETOUR: routed length against the Manhattan distance on fast and medium nets, on synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mixed_support import entry
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, trk
from soft_board_builder import run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Delta, RuleContext, Violation
from copperlint.rules.builtin.route_detour import RouteDetour
from copperlint.rules.registry import REGISTRY, load_catalog

RULE = RouteDetour()


def fast_intent(net: str = "N", edge_ps: int = 500) -> dict[str, Any]:
    rec = entry(id="R1", nets=[net], edge_rise_ps=edge_ps, basis={"edge_rise_ps": "heuristic"})
    return {"net_signals": [rec]}


def board(tracks: list[Any], net: str = "N", dx: float = 20.0, dy: float = 0.0) -> BoardSpec:
    parts = [
        PartSpec("R0", [PadSpec("1", (0.0, 0.0), net)], at=(0.0, 0.0)),
        PartSpec("R1", [PadSpec("1", (0.0, 0.0), net)], at=(dx, dy)),
    ]
    return BoardSpec(parts=parts, tracks=tracks)


def straight() -> list[Any]:
    return [trk(0, 0, 20, 0)]


def long_detour() -> list[Any]:
    """Out 10 mm up, across, and back down: 40 mm of copper for 20 mm of Manhattan distance."""
    return [trk(0, 0, 0, 10), trk(0, 10, 20, 10), trk(20, 10, 20, 0)]


def lint(
    spec: BoardSpec, intent: Mapping[str, Any], params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    return run(RULE, static, pl, routing, intent=intent, params=params)


def test_registered() -> None:
    assert "ROUTE-DETOUR" in REGISTRY
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]
    row = next(r for r in load_catalog() if r.id == "ROUTE-DETOUR")
    assert (row.tier, row.stage, row.status) == ("SOFT", "routing", "implemented")


def test_fast_net_with_a_long_detour_gives_one_finding() -> None:
    (v,) = lint(board(long_detour()), fast_intent())[0]
    assert v.measured == nm(40) and v.limit == nm(26) and v.unit == "mm"
    assert v.nets == ("N",) and v.extra["tier"] == "fast"
    assert v.cost == (nm(40) - nm(26)) / nm(20)


def test_medium_net_uses_the_looser_ratio() -> None:
    spec = board([trk(0, 0, 0, 4), trk(0, 4, 20, 4), trk(20, 4, 20, 0)])  # 28 mm for 20 mm: 1.3 < 1.4 < 1.6
    assert lint(spec, fast_intent(edge_ps=2000))[0] == []
    (v,) = lint(spec, fast_intent(edge_ps=500))[0]
    assert v.extra["tier"] == "fast" and v.limit == nm(26)
    (m,) = lint(board(long_detour()), fast_intent(edge_ps=2000))[0]
    assert m.extra["tier"] == "medium" and m.limit == nm(32)


def test_slow_net_with_the_same_detour_gives_none() -> None:
    assert lint(board(long_detour()), fast_intent(edge_ps=20000))[0] == []
    assert lint(board(long_detour()), {})[0] == []


def test_straight_fast_net_gives_none() -> None:
    assert lint(board(straight()), fast_intent())[0] == []


def test_excess_below_the_minimum_is_not_a_finding() -> None:
    spec = board([trk(0, 0, 0, 0.4), trk(0, 0.4, 3, 0.4), trk(3, 0.4, 3, 0)], dx=3.0)
    assert lint(spec, fast_intent())[0] == []


def test_net_with_a_length_owner_is_not_judged() -> None:
    intent = fast_intent()
    intent["matched_groups"] = [entry(id="G", nets=["N"], max_length_mm=50)]
    assert lint(board(long_detour()), intent)[0] == []


def test_unrouted_net_is_not_judged() -> None:
    spec = board([trk(0, 0, 0, 10)])
    assert lint(spec, fast_intent())[0] == []


def test_ratio_param_is_read() -> None:
    assert lint(board(long_detour()), fast_intent(), {"ratio_fast_permille": 2500})[0] == []


def test_two_runs_are_identical() -> None:
    a = lint(board(long_detour()), fast_intent())[0]
    b = lint(board(long_detour()), fast_intent())[0]
    assert a == b
