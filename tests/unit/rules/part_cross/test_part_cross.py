"""PART-CROSS: crossings of a partition outline in and outside the windows, on small synthetic boards."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np
from mixed_support import entry
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, trk
from routed_path_support import facts_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper.kernels import Ring
from copperlint.core.model import Polygon
from copperlint.rules.base import Delta, RuleContext, Violation
from copperlint.rules.builtin import part_cross as pc
from copperlint.rules.registry import REGISTRY, load_catalog

RULE = pc.PartCross()
MM = 1_000_000
# the analog region is the left half x <= 20 mm; U1 sits on its outline at (20, 20), so its window spans
# 18.5 .. 21.5 mm in x and y (a 1 mm pad box grown by GND-POLICY's 1 mm bridge margin)
ANA = [[0, 0], [20, 0], [20, 40], [0, 40]]
KINDS = {"AVDD": "power", "AGND": "ground", "DGND": "ground"}


def one_pad(ref: str, at: tuple[float, float], net: str | None) -> PartSpec:
    return PartSpec(ref, [PadSpec("1", (0, 0), net, size=(1, 1))], at=at)


def parts() -> list[PartSpec]:
    return [
        one_pad("U1", (20, 20), None),
        one_pad("A1", (5, 20), "DIN"),
        one_pad("D1", (35, 20), "DIN"),
        one_pad("A2", (5, 30), "DOUT"),
        one_pad("D2", (35, 30), "DOUT"),
        one_pad("A3", (5, 10), "AVDD"),
        one_pad("P1", (35, 10), "AVDD"),
        PartSpec("FB1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (0.5, 0), "DGND")], at=(20, 10)),
    ]


MEMBERS = ("A1", "A2", "A3")


def analog(policy: str = "solid_partitioned", components: tuple[str, ...] = MEMBERS) -> dict[str, Any]:
    return entry(
        id="ANA",
        kind="analog",
        components=list(components),
        boundary_components=["U1"],
        ground_policy=policy,
        region_mm=ANA,
    )


def bridge() -> dict[str, Any]:
    return entry(
        id="GD",
        domains=[
            {"name": "AGND", "role": "analog", "nets": ["AGND"]},
            {"name": "DGND", "role": "digital", "nets": ["DGND"]},
        ],
        bridge={"parts": ["FB1"], "kind": "ferrite"},
    )


def limit(on: Mapping[str, str], value: int, id_: str = "L1") -> dict[str, Any]:
    return entry(id=id_, rule="PART-CROSS", param="max_crossings", value=value, on=dict(on))


def lint(
    tracks: list[Any], intent: Mapping[str, Any], extra: list[PartSpec] | None = None
) -> tuple[list[Violation], RuleContext]:
    spec = BoardSpec(parts=parts() + (extra or []), tracks=tracks)
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 9.0, {}, facts=facts_of(static, kinds=KINDS))
    return RULE.violations(static, pl, routing, intent, ctx), ctx


def straight(net: str, y: float) -> list[Any]:
    return [trk(5, y, 35, y, net=net)]


def found(vs: list[Violation]) -> list[tuple[str, int]]:
    return [(v.discriminator, v.measured) for v in vs]


def test_registered() -> None:
    assert "PART-CROSS" in REGISTRY
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]
    row = next(r for r in load_catalog() if r.id == "PART-CROSS")
    assert (row.tier, row.stage, row.status) == ("SOFT", "routing", "implemented")
    assert RULE.default_priority is not None and RULE.default_priority.value == "P1"


def test_crossing_in_a_window_is_no_finding() -> None:
    vs, ctx = lint(straight("DIN", 20), {"partitions": [analog()]})
    assert vs == [] and ctx.not_applicable_reason is None


def test_crossing_outside_the_windows_is_one_finding_with_its_point() -> None:
    vs, _ = lint(straight("DIN", 20) + straight("DOUT", 30), {"partitions": [analog()]})
    (v,) = vs
    assert (v.discriminator, v.measured, v.limit, v.unit) == ("ANA|DOUT|outside", 1, 0, "count")
    assert v.at == (20 * MM, 30 * MM) and v.nets == ("DOUT",) and v.cost == 1.0
    assert "(20.00, 30.00)" in RULE.hint(v) and "U1" in RULE.hint(v)


def test_a_supply_line_crosses_only_in_a_window() -> None:
    vs, _ = lint(straight("AVDD", 10), {"partitions": [analog()]})
    assert found(vs) == [("ANA|AVDD|outside", 1)]
    # through the converter's window it is fine
    pts = [(5, 10), (5, 21), (35, 21), (35, 10)]
    tracks = [trk(a[0], a[1], b[0], b[1], net="AVDD") for a, b in zip(pts, pts[1:], strict=False)]
    assert lint(tracks, {"partitions": [analog()]})[0] == []


def test_a_bridge_part_opens_a_window_only_where_the_pour_is_open() -> None:
    tracks = straight("AVDD", 10)  # crosses at (20, 10), on the ferrite FB1
    solid = {"partitions": [analog("solid_partitioned")], "ground_domains": [bridge()]}
    assert lint(tracks, solid)[0] == []
    split = {"partitions": [analog("split_at_boundary")], "ground_domains": [bridge()]}
    assert found(lint(tracks, split)[0]) == [("ANA|AVDD|outside", 1)]


def test_a_net_of_the_partition_alone_is_not_judged() -> None:
    extra = [one_pad("A4", (5, 35), "AOWN"), one_pad("A5", (10, 35), "AOWN")]
    it = {"partitions": [analog(components=("A1", "A2", "A3", "A4", "A5"))]}
    pts = [(5, 35), (5, 38), (25, 38), (25, 36), (10, 36), (10, 35)]
    tracks = [trk(a[0], a[1], b[0], b[1], net="AOWN") for a, b in zip(pts, pts[1:], strict=False)]
    assert lint(tracks, it, extra)[0] == []


def test_without_a_partition_or_copper_not_applicable() -> None:
    vs, ctx = lint(straight("DIN", 20), {})
    assert vs == [] and ctx.not_applicable_reason == "no approved analog or digital partition in the intent"
    vs, ctx = lint([], {"partitions": [analog()]})
    assert vs == [] and ctx.not_applicable_reason == "unrouted board: no tracks"


def zigzag() -> list[Any]:
    """In and out three times, all inside U1's window."""
    pts = [(5, 20), (21, 20), (21, 21), (19, 21), (19, 19), (35, 19), (35, 20)]
    return [trk(a[0], a[1], b[0], b[1], net="DIN") for a, b in zip(pts, pts[1:], strict=False)]


def test_window_crossings_over_the_limit_per_net_and_per_partition() -> None:
    vs, _ = lint(zigzag(), {"partitions": [analog()]})
    (v,) = vs
    assert (v.discriminator, v.measured, v.limit, v.cost) == ("ANA|DIN|window", 3, 2, 1.0)
    assert v.limit_ref is not None and v.limit_ref.layer == "default"
    # a per-net value lifts the limit for that net only
    it = {"partitions": [analog()], "limits": [limit({"net": "DIN"}, 3)]}
    assert lint(zigzag(), it)[0] == []
    # a per-partition value applies to every net of the partition; the strictest value wins
    it = {"partitions": [analog()], "limits": [limit({"group": "partitions/ANA"}, 0)]}
    assert found(lint(straight("DIN", 20), it)[0]) == [("ANA|DIN|window", 1)]
    it["limits"].append(limit({"net": "DIN"}, 5, "L2"))
    (v,) = lint(straight("DIN", 20), it)[0]
    assert v.limit == 0 and v.limit_ref is not None and v.limit_ref.entry == "limits/L1"


def test_a_digital_net_from_parts_outside_every_partition_may_not_enter_the_analog_zone() -> None:
    extra = [
        one_pad("X1", (25, 35), "GPIO"),
        one_pad("X2", (25, 38), "GPIO"),
        one_pad("D9", (50, 35), "FN"),
        one_pad("X3", (25, 36.5), "FN"),
        one_pad("D8", (50, 5), None),
    ]
    digital = entry(id="DIG", kind="digital", components=["D9", "D8"], ground_policy="solid_partitioned",
                    region_mm=[[40, 0], [60, 0], [60, 40], [40, 40]])  # fmt: skip
    gpio = [trk(25, 35, 15, 35, net="GPIO"), trk(15, 35, 15, 38, net="GPIO"), trk(15, 38, 25, 38, net="GPIO")]
    fn = [trk(50, 35, 45, 35, net="FN"), trk(45, 35, 15, 36.5, net="FN"), trk(15, 36.5, 25, 36.5, net="FN")]
    vs, _ = lint(gpio + fn + straight("DIN", 20), {"partitions": [analog(), digital]}, extra)
    ana = [v for v in vs if v.extra["partition"] == "ANA"]
    # FN is foreign to ANA (PART-AD reports it), DIN crosses in the window
    assert found(ana) == [("ANA|GPIO|unzoned", 2)]
    assert "outside every partition" in RULE.hint(ana[0])


def test_touching_or_running_along_the_outline() -> None:
    ring = [Ring(Polygon(np.array([[0, 0], [nm(20), 0], [nm(20), nm(40)], [0, nm(40)]], dtype=np.int64)))]

    def seg(*pts: tuple[float, float]) -> list[Any]:
        return [(nm(a[0]), nm(a[1]), nm(b[0]), nm(b[1]), -1, -1) for a, b in zip(pts, pts[1:], strict=False)]

    assert pc.crossings(seg((25, 25), (20, 26), (25, 27)), ring) == []  # touches at one point
    assert pc.crossings(seg((25, 5), (20, 5), (20, 8), (25, 8)), ring) == []  # along it, back out
    (c,) = pc.crossings(seg((25, 5), (20, 5), (20, 8), (15, 8)), ring)  # along it, then in: one crossing
    assert c == ((20 * MM, 5 * MM), (20 * MM, 8 * MM))
    assert len(pc.crossings(seg((25, 5), (15, 5), (25, 6)), ring)) == 2


def test_two_runs_are_identical() -> None:
    it = {"partitions": [analog("split_at_boundary")], "ground_domains": [bridge()]}
    tracks = zigzag() + straight("DOUT", 30) + straight("AVDD", 10)

    def rows(ts: list[Any]) -> list[tuple[Any, ...]]:
        return [(v.discriminator, v.measured, v.at, v.cost, RULE.hint(v)) for v in lint(ts, it)[0]]

    a, b = rows(tracks), rows(list(reversed(tracks)))
    assert a == b and len(a) == 3
