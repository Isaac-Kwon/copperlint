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


def analog(
    policy: str | None = "solid_partitioned",
    components: tuple[str, ...] = MEMBERS,
    region: list[list[int]] | None = ANA,
    **kw: Any,
) -> dict[str, Any]:
    more: dict[str, Any] = dict(kw)
    if policy is not None:
        more["ground_policy"] = policy
    if region is not None:
        more["region_mm"] = region
    return entry(id="ANA", kind="analog", components=list(components), boundary_components=["U1"], **more)


def digital_right(components: tuple[str, ...] = ("D1", "D2")) -> dict[str, Any]:
    """A digital partition on the right half, sharing the outline x = 20 mm with the analog one."""
    return entry(
        id="DIG",
        kind="digital",
        components=list(components),
        ground_policy="solid_partitioned",
        region_mm=[[20, 0], [40, 0], [40, 40], [20, 40]],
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
    tracks: list[Any],
    intent: Mapping[str, Any],
    extra: list[PartSpec] | None = None,
    run_params: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[Violation], RuleContext]:
    spec = BoardSpec(parts=parts() + (extra or []), tracks=tracks)
    static, pl, routing = spec.build()
    ctx = RuleContext(
        RULE.id, 9.0, {}, facts=facts_of(static, kinds=KINDS), run_params=dict(run_params or {})
    )
    return RULE.violations(static, pl, routing, intent, ctx), ctx


def path(net: str, pts: list[tuple[float, float]]) -> list[Any]:
    return [trk(a[0], a[1], b[0], b[1], net=net) for a, b in zip(pts, pts[1:], strict=False)]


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


def test_a_bridge_part_opens_a_window_only_on_a_solid_partitioned_partition() -> None:
    tracks = straight("AVDD", 10)  # crosses at (20, 10), on the ferrite FB1
    solid = {"partitions": [analog("solid_partitioned")], "ground_domains": [bridge()]}
    assert lint(tracks, solid)[0] == []
    split = {"partitions": [analog("split_at_boundary")], "ground_domains": [bridge()]}
    assert found(lint(tracks, split)[0]) == [("ANA|AVDD|outside", 1)]
    none = {"partitions": [analog(None)], "ground_domains": [bridge()]}
    assert found(lint(tracks, none)[0]) == [("ANA|AVDD|outside", 1)]


def test_the_policy_is_read_from_approved_entries_only() -> None:
    draft = analog("split_at_boundary", status="proposed")
    it = {"partitions": [draft, analog("solid_partitioned")], "ground_domains": [bridge()]}
    assert lint(straight("AVDD", 10), it)[0] == []


OWN = ("A1", "A2", "A3", "A4", "A5")


def own_parts() -> list[PartSpec]:
    return [one_pad("A4", (5, 35), "AOWN"), one_pad("A5", (10, 35), "AOWN")]


def test_a_net_of_the_partition_alone_is_judged_on_a_drawn_or_split_outline_only() -> None:
    tracks = path("AOWN", [(5, 35), (5, 38), (25, 38), (25, 36), (10, 36), (10, 35)])
    drawn = {"partitions": [analog(components=OWN)]}
    assert found(lint(tracks, drawn, own_parts())[0]) == [("ANA|AOWN|outside", 2)]
    # split without region_mm: the outline is the hull of the members' courtyards, where the pour splits
    split = {"partitions": [analog("split_at_boundary", OWN, None)]}
    assert found(lint(tracks, split, own_parts())[0]) == [("ANA|AOWN|outside", 2)]
    # an outline derived from clusters of parts: not judged
    derived = {"partitions": [analog("solid_partitioned", OWN, None)]}
    assert lint(tracks, derived, own_parts())[0] == []


def test_a_short_excursion_across_the_outline_is_no_crossing() -> None:
    it = {"partitions": [analog(components=OWN)]}
    # out to x = 20.1 and back: 0.4 mm of copper outside the region
    graze = path("AOWN", [(5, 35), (20.1, 35), (20.1, 35.2), (10, 35.2), (10, 35)])
    assert lint(graze, it, own_parts())[0] == []
    # out to x = 20.6 and back: 1.4 mm outside, two crossings
    real = path("AOWN", [(5, 35), (20.6, 35), (20.6, 35.2), (10, 35.2), (10, 35)])
    assert found(lint(real, it, own_parts())[0]) == [("ANA|AOWN|outside", 2)]
    # the threshold is a parameter
    ctx_params = {"min_excursion_mm": 0.1}
    spec = BoardSpec(parts=parts() + own_parts(), tracks=graze)
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 9.0, {}, facts=facts_of(static, kinds=KINDS), params=ctx_params)
    assert found(RULE.violations(static, pl, routing, it, ctx)) == [("ANA|AOWN|outside", 2)]


def test_a_crossing_of_a_shared_outline_is_judged_once_against_both_windows() -> None:
    it = {"partitions": [analog(), digital_right()]}
    # DIN crosses x = 20 in U1's window, a window of the analog partition only: allowed for both
    vs, ctx = lint(straight("DIN", 20), it)
    assert vs == []
    # DOUT crosses the shared outline outside every window: one finding under both ids
    vs, ctx = lint(straight("DOUT", 30), it)
    (v,) = vs
    assert (v.discriminator, v.measured, v.cost) == ("ANA+DIG|DOUT|outside", 1, 1.0)
    assert list(v.extra["partitions"]) == ["ANA", "DIG"]
    assert "partitions ANA and DIG" in RULE.hint(v) and "U1" in RULE.hint(v)
    # the digital partition has no window of its own: said once, as an unknown
    assert [u.kind for u in ctx.unknowns if u.kind.startswith("PART-CROSS")] == ["PART-CROSS:no_window"]
    spec = BoardSpec(parts=parts(), tracks=straight("DOUT", 30))
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 9.0, {}, facts=facts_of(static, kinds=KINDS))
    assert RULE.instance_counts(static, pl, routing, it, ctx, vs) == (2, 2)


def test_the_window_is_judged_where_the_outside_copper_meets_the_outline() -> None:
    # along the outline from U1's window at (20, 20) to (20, 28.5), then out: the exit is outside the window
    tracks = path("DIN", [(5, 20), (20, 20), (20, 28.5), (35, 28.5), (35, 20)])
    vs, _ = lint(tracks, {"partitions": [analog()]})
    (v,) = vs
    assert (v.discriminator, v.measured) == ("ANA|DIN|outside", 1)


def test_a_partly_routed_net_is_judged_by_the_copper_it_has() -> None:
    vs, _ = lint([trk(5, 30, 25, 30, net="DOUT")], {"partitions": [analog()]})
    assert found(vs) == [("ANA|DOUT|outside", 1)]


def test_the_run_values_of_gnd_policy_reach_the_windows() -> None:
    tracks = straight("DIN", 20.8)  # inside U1's window with the 1 mm margin, outside it with none
    it = {"partitions": [analog()]}
    assert lint(tracks, it)[0] == []
    vs, _ = lint(tracks, it, run_params={"GND-POLICY": {"bridge_margin_mm": 0.0}})
    assert found(vs) == [("ANA|DIN|outside", 1)]


def test_a_ruleset_override_of_gnd_policy_reaches_the_rule_through_the_engine() -> None:
    from copperlint.rules.engine import active_rules, rule_context
    from copperlint.rules.registry import RuleSet

    rs = RuleSet.from_registry(REGISTRY, load_catalog(), "0.0.1").with_param_overrides(
        ["GND-POLICY.bridge_margin_mm=0"]
    )
    it = {"partitions": [analog()]}
    spec = BoardSpec(parts=parts(), tracks=straight("DIN", 20.8))
    static, pl, routing = spec.build()
    act = next(a for a in active_rules(rs, it, routing) if a.rule.id == RULE.id)
    ctx = rule_context(act, {}, facts_of(static, kinds=KINDS))
    assert found(RULE.violations(static, pl, routing, it, ctx)) == [("ANA|DIN|outside", 1)]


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


def test_a_net_the_intent_marks_analog_in_any_way_is_not_judged_unzoned() -> None:
    names = ("GPIO", "SENS", "GRD", "BOTH")
    extra = [one_pad("D9", (50, 35), "FN"), one_pad("D8", (50, 5), None)]
    tracks: list[Any] = []
    for i, n in enumerate(names):
        y = 33.0 + i
        extra += [one_pad(f"X{i}a", (25, y), n), one_pad(f"X{i}b", (25, y + 0.5), n)]
        tracks += [
            trk(25, y, 15, y, net=n),
            trk(15, y, 15, y + 0.5, net=n),
            trk(15, y + 0.5, 25, y + 0.5, net=n),
        ]
    digital = entry(id="DIG", kind="digital", components=["D9", "D8"], ground_policy="solid_partitioned",
                    region_mm=[[40, 0], [60, 0], [60, 40], [40, 40]])  # fmt: skip
    base = {"partitions": [analog(), digital]}
    plain, _ = lint(tracks, base, extra)
    assert sorted(v.extra["net"] for v in plain if v.extra["check"] == "unzoned") == sorted(names)
    marks = {
        "sensor_chains": [entry(id="S1", p="SENS", n="SENSN")],
        "guards": [entry(id="G1", guarded=["SIGX"], guard="GRD")],
        "net_classes": [
            entry(id="NA", kind="analog", nets=["BOTH"]),
            entry(id="ND", kind="high_speed", nets=["BOTH"]),
        ],
    }
    vs, _ = lint(tracks, base | marks, extra)
    assert [v.extra["net"] for v in vs if v.extra["check"] == "unzoned"] == ["GPIO"]


def test_a_digital_net_to_an_isolator_of_the_digital_side_only_is_reported_by_part_ad() -> None:
    from copperlint.copper import CopperModel
    from copperlint.rules.builtin.part_ad import PartAd

    # D9 (digital member) to ISO; the copper dips into the analog interior on its way
    extra = [one_pad("D9", (50, 35), "SPI"), one_pad("ISO", (25, 35), "SPI")]
    copper = path("SPI", [(50, 35), (45, 35), (15, 37), (25, 35)])
    DIG_RIGHT = [[40, 0], [60, 0], [60, 40], [40, 40]]  # noqa: N806
    static, pl, routing = BoardSpec(parts=parts() + extra, tracks=copper).build()
    # ISO a boundary part of DIG alone, and ISO in no partition: the net is foreign to ANA both times
    for boundary in (["ISO"], []):
        digital = entry(id="DIG", kind="digital", components=["D9"], boundary_components=boundary,
                        ground_policy="solid_partitioned", region_mm=DIG_RIGHT)  # fmt: skip
        intent = {"partitions": [analog(), digital]}
        vs, _ = lint(copper, intent, extra)
        assert [v.discriminator for v in vs if "ANA" in v.extra["partitions"]] == []  # PART-CROSS leaves it
        ctx = RuleContext("PART-AD", 1.0, {}, facts=facts_of(static, kinds=KINDS))
        ctx.copper = CopperModel(static, pl, routing)
        hit = [
            v
            for v in PartAd().violations(static, pl, routing, intent, ctx)
            if v.discriminator == "net:SPI:ANA"
        ]
        assert [v.extra["routed"] for v in hit] == [True]


def test_touching_or_running_along_the_outline() -> None:
    ring = [Ring(Polygon(np.array([[0, 0], [nm(20), 0], [nm(20), nm(40)], [0, nm(40)]], dtype=np.int64)))]

    def seg(*pts: tuple[float, float]) -> list[Any]:
        return [(nm(a[0]), nm(a[1]), nm(b[0]), nm(b[1]), -1, -1) for a, b in zip(pts, pts[1:], strict=False)]

    assert pc.crossings(seg((25, 25), (20, 26), (25, 27)), ring) == []  # touches at one point
    assert pc.crossings(seg((25, 5), (20, 5), (20, 8), (25, 8)), ring) == []  # along it, back out
    (c,) = pc.crossings(seg((25, 5), (20, 5), (20, 8), (15, 8)), ring)  # along it, then in: one crossing
    assert c.points == ((20 * MM, 5 * MM), (20 * MM, 8 * MM)) and c.exits == ((20 * MM, 5 * MM),)
    assert len(pc.crossings(seg((25, 5), (15, 5), (25, 6)), ring)) == 2


def test_a_corner_graze_and_a_short_stub() -> None:
    ring = [Ring(Polygon(np.array([[0, 0], [nm(20), 0], [nm(20), nm(40)], [0, nm(40)]], dtype=np.int64)))]
    half = nm(0.5)

    def seg(*pts: tuple[float, float]) -> list[Any]:
        return [(nm(a[0]), nm(a[1]), nm(b[0]), nm(b[1]), -1, -1) for a, b in zip(pts, pts[1:], strict=False)]

    # outside copper that clips the corner (20, 40) for 0.14 mm: two crossings without the tolerance, none
    # with it
    clip = seg((20.2, 39.7), (19.7, 40.2))
    assert [c.points for c in pc.crossings(clip, ring)] == [((nm(19.9), nm(40)),), ((nm(20), nm(39.9)),)]
    assert pc.crossings(clip, ring, half) == []
    # a real excursion: 1 mm out and back
    assert len(pc.crossings(seg((15, 5), (21, 5), (21, 6), (15, 6)), ring, half)) == 2
    # a short stub that ends just outside (at a pad) still crosses
    assert len(pc.crossings(seg((15, 5), (20.2, 5)), ring, half)) == 1
    # a wiggle on the outline between a long inside and a long outside run is one crossing
    wiggle = seg((10, 5), (20.1, 5), (20.1, 5.1), (19.9, 5.1), (19.9, 5.2), (30, 5.2))
    assert len(pc.crossings(wiggle, ring)) == 3 and len(pc.crossings(wiggle, ring, half)) == 1


def test_two_runs_are_identical() -> None:
    it = {"partitions": [analog("split_at_boundary")], "ground_domains": [bridge()]}
    tracks = zigzag() + straight("DOUT", 30) + straight("AVDD", 10)

    def rows(ts: list[Any]) -> list[tuple[Any, ...]]:
        return [(v.discriminator, v.measured, v.at, v.cost, RULE.hint(v)) for v in lint(ts, it)[0]]

    a, b = rows(tracks), rows(list(reversed(tracks)))
    assert a == b and len(a) == 3
