"""ROUTE-DETOUR: routed length against the Manhattan distance on fast and medium nets, on synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mixed_support import entry
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, trk, via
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


# ---- L route, layer changes, multi-pad nets, owners, overrides ---------------------------------------


def multi(pads: list[tuple[float, float]], tracks: list[Any]) -> BoardSpec:
    parts = [PartSpec(f"R{i}", [PadSpec("1", (0.0, 0.0), "N")], at=at) for i, at in enumerate(pads)]
    return BoardSpec(parts=parts, tracks=tracks)


def test_l_route_equals_its_manhattan_bound() -> None:
    spec = board([trk(0, 0, 20, 0), trk(20, 0, 20, 10)], dy=10.0)
    vs, ctx = lint(spec, fast_intent())
    assert vs == []
    assert RULE.instance_counts(*spec.build(), {**fast_intent()}, ctx, vs) == (1, 0)  # type: ignore[arg-type]


def test_via_barrel_is_not_counted_on_a_layer_change() -> None:
    parts = [
        PartSpec("R0", [PadSpec("1", (0.0, 0.0), "N")], at=(0.0, 0.0)),
        PartSpec("R1", [PadSpec("1", (0.0, 0.0), "N")], at=(3.0, 0.0), bottom=True),
    ]
    spec = BoardSpec(
        parts=parts, tracks=[trk(0, 0, 1.5, 0), trk(1.5, 0, 3, 0, layer="B.Cu")], vias=[via(1.5, 0)]
    )
    assert lint(spec, fast_intent())[0] == []


def test_via_pair_on_a_straight_same_layer_hop_is_not_counted() -> None:
    spec = board([trk(0, 0, 8, 0), trk(8, 0, 9, 0, layer="B.Cu"), trk(9, 0, 10, 0)], dx=10.0)
    spec.vias = [via(8, 0), via(9, 0)]
    assert lint(spec, fast_intent())[0] == []


def test_comb_and_rectilinear_tree_at_the_spanning_length_give_none() -> None:
    comb = multi(
        [(0, 0), (10, 0), (0, 10), (10, 10)],
        [trk(0, 0, 0, 10), trk(0, 0, 10, 0), trk(0, 10, 10, 10)],
    )
    assert lint(comb, fast_intent())[0] == []
    tee = multi(
        [(0, 0), (10, 0), (5, 10)],
        [trk(0, 0, 0, 5), trk(0, 5, 10, 5), trk(10, 5, 10, 0), trk(5, 5, 5, 10)],
    )
    assert lint(tee, fast_intent())[0] == []


def test_multi_pad_net_with_a_detour_gives_one_finding_per_net() -> None:
    spec = multi(
        [(0, 0), (10, 0), (20, 0)],
        [trk(0, 0, 10, 0), trk(10, 0, 10, 10), trk(10, 10, 20, 10), trk(20, 10, 20, 0)],
    )
    (v,) = lint(spec, fast_intent())[0]
    assert v.measured == nm(40) and v.limit == nm(26) and v.discriminator == "N|tree"
    assert v.extra["scope"] == "tree" and v.extra["rank_source"] == "record:R1"
    assert len(v.pins) == 3


def test_length_owners_are_not_judged() -> None:
    pin_clock = {"id": "C", "source": "R0.1", "loads": ["R1.1"]}
    owners: list[tuple[str, dict[str, Any]]] = [
        ("diff_pairs", {"p": "N", "n": "M"}),
        ("matched_groups", {"nets": ["N", "M"], "max_skew_mm": 1.0}),
        ("matched_groups", {"nets": ["N", "M"], "max_delay_ps": 100}),
        ("clocks", {**pin_clock, "max_length_mm": 50}),
        ("clocks", {**pin_clock, "matched": True}),
        ("net_classes", {"nets": ["N"], "kind": "other", "max_length_mm": 50}),
        ("constraints", {"kind": "CON-NET-LEN", "net": "N", "max_length_mm": 50}),
        ("constraints", {"kind": "CON-NET-LEN", "from": "R0.1", "to": "R1.1", "max_length_mm": 50}),
    ]
    assert len(lint(board(long_detour()), fast_intent())[0]) == 1
    for section, e in owners:
        intent = {**fast_intent(), section: [entry(**{"id": "X", **e})]}
        assert lint(board(long_detour()), intent)[0] == [], (section, e)


def test_limitless_group_and_proposed_entry_do_not_own() -> None:
    intent = {**fast_intent(), "matched_groups": [entry(id="G", nets=["N", "M"])]}
    assert len(lint(board(long_detour()), intent)[0]) == 1


def test_per_net_override_and_medium_ratio_param() -> None:
    limit = {
        "id": "L1",
        "rule": "ROUTE-DETOUR",
        "param": "ratio_fast_permille",
        "value": 2500,
        "on": {"net": "N"},
        "provenance": {"by": "human"},
        "status": "approved",
    }
    assert lint(board(long_detour()), {**fast_intent(), "limits": [limit]})[0] == []
    assert lint(board(long_detour()), fast_intent(edge_ps=2000), {"ratio_medium_permille": 2500})[0] == []
