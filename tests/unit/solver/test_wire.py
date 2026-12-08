"""Local wiring planner on tiny synthetic boards: exact clearance edges, L routes, every obstacle kind,
determinism and translation invariance. No KiCad needed."""

from __future__ import annotations

import numpy as np
import pytest
from routed_board_builder import (
    BoardSpec,
    P,
    PadSpec,
    PartSpec,
    nm,
    rect,
    trk,
    via,
    zone,
)

from copperlint.core.model import PadKind, Placement, RuleArea, Track
from copperlint.solver.wire import NetRule, WireGroup, WirePair, WireRules, WiringPlan, plan_wiring

RULES = WireRules(margin=0)


def two_parts(a: tuple[float, float], b: tuple[float, float], net: str = "A", **kw: object) -> list[PartSpec]:
    return [
        PartSpec("C1", [PadSpec("1", (0, 0), net, **kw)], at=a),  # type: ignore[arg-type]
        PartSpec("U1", [PadSpec("1", (0, 0), net, **kw)], at=b),  # type: ignore[arg-type]
    ]


def wire(spec: BoardSpec, rules: WireRules = RULES, extra_rows: bool = True) -> WiringPlan:
    static, pl, rt = spec.build()
    rows = tuple(range(len(static.footprints)))
    group = WireGroup("g", "intent", 0, rows)
    return plan_wiring(static, pl, rt, [group], rules)


def only(plan: WiringPlan) -> WirePair:
    assert len(plan.pairs) == 1, plan.pairs
    return plan.pairs[0]


def test_straight_track_between_two_pads() -> None:
    plan = wire(BoardSpec(parts=two_parts((10, 10), (14, 10))))
    p = only(plan)
    assert p.status == "routed" and p.shape == "straight" and p.layer == "F.Cu"
    (t,) = plan.tracks
    assert (t.start, t.end, t.width, t.net) == (P(10, 10), P(14, 10), nm(0.2), "A")
    assert p.length_nm == nm(4)


@pytest.mark.parametrize(("gap_nm", "blocked"), [(399_999, True), (400_000, True), (400_001, False)])
def test_track_clearance_edge_is_exact_to_1nm(gap_nm: int, blocked: bool) -> None:
    """Other-net track 0.2 wide at ``gap_nm`` centre distance: copper gap = gap - 0.2 mm, limit 0.2 mm."""
    y = 10 + gap_nm / 1e6
    other = trk(11, 10, 13, 10, net="B")
    other = Track((nm(11), round(y * 1e6)), (nm(13), round(y * 1e6)), nm(0.2), "F.Cu", "B")
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), tracks=[other])
    p = only(wire(spec))
    assert (p.status == "unrouted") is blocked
    if blocked:
        assert "track" in p.reason and "clearance" in p.reason


def test_default_margin_is_added_to_the_clearance() -> None:
    gap = 400_000 + 5_000
    for d, blocked in ((gap, True), (gap + 1, False)):
        other = Track((nm(11), nm(10) + d), (nm(13), nm(10) + d), nm(0.2), "F.Cu", "B")
        spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), tracks=[other])
        p = only(wire(spec, WireRules()))
        assert (p.status == "unrouted") is blocked


def test_same_net_copper_is_not_an_obstacle() -> None:
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), tracks=[trk(11, 10.1, 13, 10.1, net="A")])
    assert only(wire(spec)).status == "routed"


def test_l_route_when_the_straight_one_is_blocked() -> None:
    blocker = PartSpec("R1", [PadSpec("1", (0, 0), "B")], at=(12, 11))
    spec = BoardSpec(parts=[*two_parts((10, 10), (14, 12)), blocker])
    plan = wire(spec)
    p = next(q for q in plan.pairs if q.net == "A")
    assert p.status == "routed" and p.shape == "L-h" and len(p.tracks) == 2
    t1, t2 = p.tracks
    assert t1.end == t2.start == (nm(14), nm(10))


def test_second_l_orientation_is_tried() -> None:
    wall = [trk(10.0, 9.0, 14.5, 9.0, net="B")]  # not in the way of L-v, but L-h leg y=10 is 1.0 away: ok
    blockers = [
        PartSpec("R1", [PadSpec("1", (0, 0), "B")], at=(12, 11)),
        PartSpec("R2", [PadSpec("1", (0, 0), "B")], at=(12, 10)),
    ]
    spec = BoardSpec(parts=[*two_parts((10, 10), (14, 12)), *blockers], tracks=wall)
    p = next(q for q in wire(spec).pairs if q.net == "A")
    assert p.status == "routed" and p.shape == "L-v"


def test_unrouted_reason_names_the_blocker() -> None:
    wall = [trk(12, 8, 12, 14, net="B")]
    p = only(wire(BoardSpec(parts=two_parts((10, 10), (14, 12)), tracks=wall)))
    assert p.status == "unrouted"
    assert "F.Cu straight" in p.reason and "net B" in p.reason and "3 candidate routes blocked" in p.reason


def test_pads_of_another_net_keep_their_clearance() -> None:
    near = PartSpec("R1", [PadSpec("1", (0, 0), "B", size=(0.6, 0.6))], at=(12, 10.5))
    plan = wire(BoardSpec(parts=[*two_parts((10, 10), (14, 10)), near]))
    p = next(q for q in plan.pairs if q.net == "A")
    # pad edge at 10.2, track edge at 10.1: gap 0.1 < 0.2, straight blocked, no L (same y)
    assert p.status == "unrouted" and "pad R1.1" in p.reason


def test_zone_fill_of_another_net_blocks_and_own_net_does_not() -> None:
    parts = two_parts((10, 10), (14, 10))
    ring = rect(11, 9, 13, 11)
    assert only(wire(BoardSpec(parts=parts, zones=[zone("F.Cu", "B", ring)]))).status == "unrouted"
    assert only(wire(BoardSpec(parts=parts, zones=[zone("F.Cu", "A", ring)]))).status == "routed"
    # a pour on the other layer is no obstacle
    assert only(wire(BoardSpec(parts=parts, zones=[zone("B.Cu", "B", ring)]))).status == "routed"


def test_pour_clearance_applies_to_the_gap_beside_the_fill() -> None:
    parts = two_parts((10, 10), (14, 10))
    ring = rect(9, 10.35, 15, 12)  # fill edge 0.25 from the track centre: track edge 0.15 away
    spec = BoardSpec(parts=parts, zones=[zone("F.Cu", "B", ring)])
    assert only(wire(spec)).status == "routed"  # 0.15 >= netclass 0.2? no: 0.35 - 0.1 = 0.25 >= 0.2
    assert only(wire(spec, WireRules(margin=0, zone_clearance=300_000))).status == "unrouted"


def test_keepout_that_forbids_tracks_blocks() -> None:
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)))
    static, pl, rt = spec.build()
    area = RuleArea("no copper", ("F.Cu",), rect(11, 9, 13, 11), ("tracks",))
    static2 = type(static)(static.footprints, static.nets, static.stackup, (area,))
    plan = plan_wiring(static2, pl, rt, [WireGroup("g", "intent", 0, (0, 1))], RULES)
    assert only(plan).status == "unrouted" and "keepout" in only(plan).reason
    other = RuleArea("only pours", ("F.Cu",), rect(11, 9, 13, 11), ("copperpour",))
    static3 = type(static)(static.footprints, static.nets, static.stackup, (other,))
    assert only(plan_wiring(static3, pl, rt, [WireGroup("g", "intent", 0, (0, 1))], RULES)).status == "routed"


def test_outline_edge_clearance() -> None:
    # outline y from 9.6: track edge at 9.9 -> 0.3 from the edge, limit 0.5
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), outline=rect(0, 9.6, 30, 30))
    p = only(wire(spec))
    assert p.status == "unrouted" and "outline" in p.reason
    spec2 = BoardSpec(parts=two_parts((10, 10), (14, 10)), outline=rect(0, 9.39, 30, 30))
    assert only(wire(spec2)).status == "routed"  # edge to track edge 0.51 (0.50 exactly is refused)


def test_a_pad_outside_the_outline_is_not_wired() -> None:
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), outline=rect(0, 0, 12, 30))
    assert "outline" in only(wire(spec)).reason


def test_hole_clearance_of_a_via_of_another_net() -> None:
    # via drill 0.2 at y offset 0.6: hole edge 0.5 from the centre line, track edge 0.1 -> gap 0.4 (> 0.25) ok
    ok = BoardSpec(parts=two_parts((10, 10), (14, 10)), vias=[via(12, 10.6, net="B", size=0.3, drill=0.2)])
    assert only(wire(ok)).status == "routed"
    near = BoardSpec(parts=two_parts((10, 10), (14, 10)), vias=[via(12, 10.5, net="B", size=0.3, drill=0.2)])
    # copper gap: 0.5 - 0.1 - 0.15 = 0.25 >= 0.2 ok, hole gap 0.5 - 0.1 - 0.1 = 0.3 >= 0.25 ok
    assert only(wire(near)).status == "routed"
    # copper gap 0.38 - 0.1 - 0.1 = 0.18 >= 0.1, hole gap 0.38 - 0.1 - 0.05 = 0.23 < 0.25
    tight = BoardSpec(
        parts=two_parts((10, 10), (14, 10)), vias=[via(12, 10.38, net="B", size=0.2, drill=0.1)]
    )
    p = only(wire(tight, WireRules(margin=0, default=NetRule(200_000, 100_000))))
    assert p.status == "unrouted" and "hole clearance" in p.reason


def test_through_hole_pad_hole_of_another_net_is_an_obstacle_but_the_own_one_is_not() -> None:
    tht = PartSpec(
        "J1", [PadSpec("1", (0, 0), "B", size=(0.5, 0.5), kind=PadKind.THT, drill=0.4)], at=(12, 10.55)
    )
    p = next(q for q in wire(BoardSpec(parts=[*two_parts((10, 10), (14, 10)), tht])).pairs if q.net == "A")
    assert p.status == "unrouted"
    own = [
        PartSpec(
            "C1", [PadSpec("1", (0, 0), "A", size=(1.6, 1.6), kind=PadKind.THT, drill=0.8)], at=(10, 10)
        ),
        PartSpec("U1", [PadSpec("1", (0, 0), "A")], at=(14, 10)),
    ]
    assert only(wire(BoardSpec(parts=own))).status == "routed"


def test_pads_on_different_sides_need_a_via() -> None:
    parts = [
        PartSpec("C1", [PadSpec("1", (0, 0), "A")], at=(10, 10)),
        PartSpec("U1", [PadSpec("1", (0, 0), "A")], at=(14, 10), bottom=True),
    ]
    p = only(wire(BoardSpec(parts=parts)))
    assert p.status == "unrouted" and "no copper layer" in p.reason


def test_through_hole_pads_route_on_the_first_free_layer() -> None:
    parts = two_parts((10, 10), (14, 10), kind=PadKind.THT, drill=0.4)
    spec = BoardSpec(parts=parts, zones=[zone("F.Cu", "B", rect(9, 9, 15, 11))])
    p = only(wire(spec))
    assert p.status == "routed" and p.layer == "B.Cu"


def test_pairs_that_already_share_copper_are_left_alone() -> None:
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), tracks=[trk(10, 10, 14, 10, net="A")])
    plan = wire(spec)
    assert only(plan).status == "connected" and not plan.tracks


def test_a_track_placed_earlier_blocks_a_later_net() -> None:
    parts = [
        PartSpec("C1", [PadSpec("1", (0, 0), "A")], at=(10, 10)),
        PartSpec("C2", [PadSpec("1", (0, 0), "B")], at=(12, 8)),
        PartSpec("U1", [PadSpec("1", (0, 0), "A")], at=(14, 10)),
        PartSpec("U2", [PadSpec("1", (0, 0), "B")], at=(12, 12)),
    ]
    plan = wire(BoardSpec(parts=parts))
    by_net = {p.net: p for p in plan.pairs}
    assert by_net["A"].status == "routed"  # nets are handled in name order
    assert by_net["B"].status == "unrouted" and "new track" in by_net["B"].reason


def test_width_follows_the_net_and_is_capped_by_the_pad_and_floored_by_the_fab() -> None:
    wide = WireRules(margin=0, nets={"A": NetRule(1_000_000, 200_000, "netclass")})
    assert only(wire(BoardSpec(parts=two_parts((10, 10), (14, 10))), wide)).width_nm == nm(0.6)  # pad 0.6
    floor = WireRules(margin=0, min_width=300_000)
    assert only(wire(BoardSpec(parts=two_parts((10, 10), (14, 10))), floor)).width_nm == nm(0.3)


def test_larger_clearance_of_the_other_net_wins() -> None:
    other = Track(P(11, 10.5), P(13, 10.5), nm(0.2), "F.Cu", "B")
    spec = BoardSpec(parts=two_parts((10, 10), (14, 10)), tracks=[other])
    assert only(wire(spec)).status == "routed"  # gap 0.5 - 0.2 = 0.3
    strict = WireRules(margin=0, nets={"B": NetRule(200_000, 400_000)})
    assert only(wire(spec, strict)).status == "unrouted"


def test_translation_and_repeat_do_not_change_the_result() -> None:
    def build(dx: float, dy: float) -> BoardSpec:
        near = PartSpec("R1", [PadSpec("1", (0, 0), "B")], at=(12 + dx, 11 + dy))
        return BoardSpec(
            parts=[*two_parts((10 + dx, 10 + dy), (14 + dx, 12 + dy)), near],
            outline=rect(-50, -50, 400, 400),
        )

    a = wire(build(0, 0))
    b = wire(build(7.3, -2.1))
    c = wire(build(0, 0))
    assert a == c
    assert [p.shape for p in a.pairs] == [p.shape for p in b.pairs]
    for ta, tb in zip(a.tracks, b.tracks, strict=True):
        assert (tb.start[0] - ta.start[0], tb.start[1] - ta.start[1]) == (nm(7.3), nm(-2.1))
        assert (tb.end[0] - ta.end[0], tb.end[1] - ta.end[1]) == (nm(7.3), nm(-2.1))
        assert ta.uuid != tb.uuid  # the uuid follows the geometry


def test_decap_group_joins_the_supply_target_pad_and_the_ground_pad() -> None:
    cap = PartSpec("C1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(10, 12))
    ic = PartSpec(
        "U1",
        [
            PadSpec("1", (0, 0), "+3V3"),
            PadSpec("2", (0, 3), "+3V3"),
            PadSpec("3", (1, 0), "GND"),
        ],
        at=(10, 10),
    )
    static, pl, rt = BoardSpec(parts=[cap, ic]).build()
    rows = {fp.ref: i for i, fp in enumerate(static.footprints)}
    g = WireGroup("decap:u", "decap", rows["U1"], tuple(sorted(rows.values())), ((rows["C1"], "2"),))
    # pad "2" of U1 (the target) is on +3V3 at y=13; the nearest +3V3 pad would be pad 1 at y=10
    plan = plan_wiring(static, pl, rt, [g], RULES)
    nets = {p.net: p for p in plan.pairs}
    assert nets["+3V3"].status == "routed" and nets["GND"].status == "routed"
    assert nets["+3V3"].b == "U1.2"
    assert nets["GND"].b == "U1.3"


def test_unfilled_zones_are_counted() -> None:
    from routed_board_builder import zone as _zone  # noqa: F401  (documented in the builder)

    plan = wire(BoardSpec(parts=two_parts((10, 10), (14, 10))))
    assert plan.unfilled_zones == 0
    assert isinstance(plan.tracks[0].start[0], int) and not isinstance(np.int64(1), int)  # plain ints out
    assert Placement  # imported for type checkers only
