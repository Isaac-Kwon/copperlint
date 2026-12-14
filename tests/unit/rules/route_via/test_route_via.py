"""ROUTE-VIA: vias per routed connection, on exact synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone
from soft_board_builder import run

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper.ids import stitch_uuid
from copperlint.rules.base import Delta, RuleContext, Violation
from copperlint.rules.builtin.route_via import RouteVia
from copperlint.rules.registry import REGISTRY, load_catalog

RULE = RouteVia()


def board(vias: list[Any], refs: int = 2, **kw: Any) -> BoardSpec:
    """Net N with pads every 10 mm, joined by one track; the vias sit on the track."""
    parts = [PartSpec(f"R{i}", [PadSpec("1", (0.0, 0.0), "N")], at=(10.0 * i, 0.0)) for i in range(refs)]
    return BoardSpec(parts=parts, tracks=[trk(0, 0, 10.0 * (refs - 1), 0)], vias=vias, **kw)


def lint(spec: BoardSpec, params: Mapping[str, Any] | None = None) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    return run(RULE, static, pl, routing, params=params)


def vias_at(*xs: float) -> list[Any]:
    return [via(x, 0) for x in xs]


def test_registered() -> None:
    assert "ROUTE-VIA" in REGISTRY
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]
    row = next(r for r in load_catalog() if r.id == "ROUTE-VIA")
    assert (row.tier, row.stage, row.status) == ("SOFT", "routing", "implemented")


def test_unrouted_board_is_not_applicable() -> None:
    spec = board([])
    spec.tracks = []
    vs, ctx = lint(spec)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_limit_is_exclusive() -> None:
    assert lint(board(vias_at(2, 4)))[0] == []
    (v,) = lint(board(vias_at(2, 4, 6)))[0]
    assert (v.measured, v.limit, v.unit, v.cost) == (3_000_000, 2_000_000, "ratio", 0.5)
    assert v.at == (nm(2), nm(0)) and v.nets == ("N",)
    assert v.extra == {"vias": 3, "routed_connections": 1}
    assert RULE.fix_actions(v)[0].tool == "reroute_hint"


def test_ratio_is_per_routed_connection_in_ppm() -> None:
    spec = board(vias_at(1, 2, 3, 4, 5, 6, 7), refs=4)  # 7 vias, 3 connections
    (v,) = lint(spec)[0]
    assert v.measured == 2_333_333


def test_stitching_vias_are_not_counted() -> None:
    stitched = [via(x, 0, uuid=stitch_uuid("N", nm(x), 0)) for x in (6, 7, 8)]
    assert lint(board(vias_at(2, 4) + stitched))[0] == []


def test_unfilled_zone_is_unknown_and_skips_the_net() -> None:
    bare = replace(zone("F.Cu", "N", rect(-2, -2, 12, 2), uuid="z1"), filled=(), is_filled=False)
    vs, ctx = lint(board(vias_at(2, 4, 6), zones=[bare]))
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["ROUTE-VIA:zone_unfilled"]


def test_plane_nets_are_left_out_unless_asked() -> None:
    parts = [PartSpec(f"R{i}", [PadSpec("1", (0.0, 0.0), "GND")], at=(10.0 * i, 0.0)) for i in range(2)]
    spec = BoardSpec(
        parts=parts,
        tracks=[trk(0, 0, 10, 0, net="GND")],
        vias=[via(x, 0, net="GND") for x in (2, 4, 6)],
    )
    assert lint(spec)[0] == []
    assert len(lint(spec, {"count_plane_nets": True})[0]) == 1
