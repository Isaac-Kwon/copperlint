"""ROUTE-OPEN: open connections, on exact synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, zone
from soft_board_builder import run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Delta, RuleContext, Violation
from copperlint.rules.builtin.route_open import RouteOpen
from copperlint.rules.registry import REGISTRY, load_catalog

RULE = RouteOpen()


def board(**kw: Any) -> BoardSpec:
    """Net N with three pads at x = 0, 10 and 30 mm."""
    parts = [
        PartSpec(ref, [PadSpec("1", (0.0, 0.0), "N")], at=(x, 0.0))
        for ref, x in (("R1", 0.0), ("R2", 10.0), ("R3", 30.0))
    ]
    return BoardSpec(parts=parts, **kw)


def lint(spec: BoardSpec, params: Mapping[str, Any] | None = None) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    return run(RULE, static, pl, routing, params=params)


def test_registered() -> None:
    assert "ROUTE-OPEN" in REGISTRY
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]
    row = next(r for r in load_catalog() if r.id == "ROUTE-OPEN")
    assert (row.tier, row.stage, row.status) == ("SOFT", "routing", "implemented")


def test_unrouted_board_is_not_applicable() -> None:
    vs, ctx = lint(board())
    assert vs == [] and ctx.not_applicable_reason is not None


def test_half_routed_net_counts_open_connections_and_locates_the_nearest_pair() -> None:
    vs, _ = lint(board(tracks=[trk(0, 0, 10, 0)]))
    (v,) = vs
    assert (v.measured, v.limit, v.unit, v.cost) == (1, 0, "count", 1.0)
    assert v.nets == ("N",) and v.refs == ("R3",)
    assert v.at == (nm(20), nm(0))
    assert v.extra["connections"] == 2 and v.extra["component_sizes"] == (2, 1)
    assert v.extra["example"] == "R2.1 – R3.1" and v.extra["gap_mm"] == 20.0
    assert v.extra["routed_length_mm"] == 10.0
    assert "1 of 2 connections open" in RULE.hint(v)
    assert RULE.fix_actions(v)[0].tool == "route_net"


def test_fully_routed_net_is_clean() -> None:
    vs, ctx = lint(board(tracks=[trk(0, 0, 10, 0), trk(10, 0, 30, 0)]))
    assert vs == [] and ctx.not_applicable_reason is None


def test_max_open_and_ignore_nets() -> None:
    spec = board(tracks=[trk(0, 0, 10, 0)])
    assert lint(spec, {"max_open": 1.0})[0] == []
    assert lint(spec, {"ignore_nets": "X, N"})[0] == []


def test_unfilled_zone_is_unknown_and_skips_the_net() -> None:
    bare = replace(zone("F.Cu", "N", rect(-2, -2, 32, 2), uuid="z1"), filled=(), is_filled=False)
    vs, ctx = lint(board(tracks=[trk(0, 0, 10, 0)], zones=[bare]))
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["ROUTE-OPEN:zone_unfilled"]
