"""Ground pour planner on tiny synthetic boards: zone layout, blocked layers, split strips and bridge windows,
two ground nets, stitching tests one obstacle kind at a time, fence geometry, determinism and translation.
No KiCad needed."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from routed_board_builder import BoardSpec, P, PadSpec, PartSpec, nm, rect, trk, via, zone

from copperlint.copper.kernels import Ring
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing, RuleArea
from copperlint.solver.pour import (
    PourSettings,
    StitchSettings,
    choose_policy,
    fence_pitch,
    fence_points,
    grid_points,
    item_uuid,
    plan_pour,
    plan_stitching,
    split_strips,
    stitch_uuid,
)
from copperlint.solver.wire import WireRules

RULES = WireRules()
OUTLINE = rect(0, 0, 20, 20)


def _intent(**sections: Any) -> dict[str, Any]:
    return {"schema": "copperlint/intent@0", **sections}


def _partition(**kw: Any) -> dict[str, Any]:
    e = {
        "id": "ANALOG",
        "kind": "analog",
        "components": ["U1"],
        "ground_policy": "split_at_boundary",
        "status": "approved",
    }
    e.update(kw)
    return e


def _board(**kw: Any) -> tuple[BoardStatic, Placement, Routing]:
    kw.setdefault("outline", OUTLINE)
    return BoardSpec(**kw).build()


def _gnd_parts() -> list[PartSpec]:
    return [PartSpec("U1", [PadSpec("1", (0, 0), "GND")], at=(4, 4))]


# --------------------------------------------------------------------------- zones


def test_one_board_zone_per_layer_on_the_outline() -> None:
    s, pl, rt = _board(parts=_gnd_parts())
    plan = plan_pour(s, pl, rt, _intent(), PourSettings(("GND",), ("F.Cu", "B.Cu"), clearance=nm(0.3)))
    assert plan.policy == "solid" and not plan.areas and not plan.notes
    assert [z.name for z in plan.zones] == ["copperlint:pour:GND:F.Cu", "copperlint:pour:GND:B.Cu"]
    for z in plan.zones:
        assert z.priority == 0 and z.net == "GND" and z.clearance == nm(0.3) and z.kind == "board"
        assert z.outline == tuple((int(x), int(y)) for x, y in OUTLINE.pts.tolist())
        assert z.uuid == item_uuid(z.name)


def test_a_layer_with_a_priority_0_zone_of_the_person_is_left_alone() -> None:
    theirs = zone("B.Cu", "VCC", rect(1, 1, 5, 5))
    s, pl, rt = _board(parts=_gnd_parts(), zones=[theirs])
    plan = plan_pour(s, pl, rt, _intent(), PourSettings(("GND",), ("F.Cu", "B.Cu")))
    assert [z.layer for z in plan.zones] == ["F.Cu"]
    assert len(plan.notes) == 1 and "B.Cu already has a priority-0 zone of VCC" in plan.notes[0]
    raised = replace(theirs, priority=1)
    s, pl, rt = _board(parts=_gnd_parts(), zones=[raised])
    plan = plan_pour(s, pl, rt, _intent(), PourSettings(("GND",), ("F.Cu", "B.Cu")))
    assert [z.layer for z in plan.zones] == ["F.Cu", "B.Cu"]


def test_policy_auto_follows_the_approved_partitions() -> None:
    s, pl, rt = _board(parts=_gnd_parts())
    split = plan_pour(s, pl, rt, _intent(partitions=[_partition()]), PourSettings(("GND",), ("F.Cu",)))
    assert split.policy == "split" and split.areas
    proposed = _intent(partitions=[_partition(status="proposed")])
    assert plan_pour(s, pl, rt, proposed, PourSettings(("GND",), ("F.Cu",))).policy == "solid"
    solid = _intent(partitions=[_partition(ground_policy="solid_partitioned")])
    plan = plan_pour(s, pl, rt, solid, PourSettings(("GND",), ("F.Cu",)))
    assert plan.policy == "solid" and not plan.areas and plan.partitions[0].id == "ANALOG"
    assert choose_policy("solid", split.partitions) == "solid"
    with pytest.raises(ValueError):
        choose_policy("both", ())


def test_split_strips_are_open_inside_the_bridge_windows_and_overlap_at_corners() -> None:
    sq = [P(0, 0), P(10, 0), P(10, 10), P(0, 10)]
    window = (nm(4), nm(-1), nm(6), nm(1))
    strips = split_strips(sq, [window], nm(1))
    assert len(strips) == 5  # the bottom edge is cut in two, the three others whole
    assert strips[0] == (P(-0.5, 0.5), P(4, 0.5), P(4, -0.5), P(-0.5, -0.5))
    assert strips[1] == (P(6, 0.5), P(10.5, 0.5), P(10.5, -0.5), P(6, -0.5))
    assert strips[2] == (P(9.5, -0.5), P(9.5, 10.5), P(10.5, 10.5), P(10.5, -0.5))
    assert split_strips(sq, [], nm(1))[0] == (P(-0.5, 0.5), P(10.5, 0.5), P(10.5, -0.5), P(-0.5, -0.5))


def test_split_areas_from_a_region_and_a_boundary_part() -> None:
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "GND")], at=(4, 4)),
        PartSpec("U2", [PadSpec("1", (0, 0), "GND", size=(1, 1))], at=(10, 2)),
    ]
    s, pl, rt = _board(parts=parts)
    region = [[2, 2], [10, 2], [10, 8], [2, 8]]
    intent = _intent(partitions=[_partition(region_mm=region, boundary_components=["U2"])])
    plan = plan_pour(s, pl, rt, intent, PourSettings(("GND",), ("F.Cu", "B.Cu"), bridge_margin=nm(0.5)))
    p = plan.partitions[0]
    assert p.region_source == "region_mm" and p.bridge_refs == ("U2",)
    assert p.bridges == ((nm(9), nm(1), nm(11), nm(3)),)  # pad box 1 x 1 grown by 0.5
    names = [a.name for a in plan.areas]
    assert names == [f"copperlint:split:ANALOG:{k}" for k in range(len(names))]
    assert all(a.layers == ("F.Cu", "B.Cu") for a in plan.areas)
    # no strip crosses the window around U2
    win = Ring(rect(9.01, 1.01, 10.99, 2.99))
    for a in plan.areas:
        assert all(win.contains(q) < 0 for q in a.outline)


def test_a_partition_without_members_or_region_is_noted() -> None:
    s, pl, rt = _board(parts=_gnd_parts())
    intent = _intent(partitions=[_partition(components=["U9"])])
    plan = plan_pour(s, pl, rt, intent, PourSettings(("GND",), ("F.Cu",)))
    assert not plan.partitions and any("U9" in n for n in plan.notes)


def _domains(**kw: Any) -> dict[str, Any]:
    e = {
        "id": "GD",
        "domains": [
            {"name": "A", "role": "analog", "nets": ["AGND"]},
            {"name": "D", "role": "digital", "nets": ["DGND"]},
        ],
        "status": "approved",
    }
    e.update(kw)
    return e


def test_two_ground_nets_give_a_region_zone_at_priority_1() -> None:
    parts = [PartSpec("U1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(4, 4))]
    s, pl, rt = _board(parts=parts)
    intent = _intent(partitions=[_partition()], ground_domains=[_domains()])
    plan = plan_pour(s, pl, rt, intent, PourSettings(("DGND", "AGND"), ("F.Cu",)))
    assert plan.region_nets == (("ANALOG", "AGND"),) and not plan.areas
    assert [(z.name, z.priority, z.kind) for z in plan.zones] == [
        ("copperlint:pour:DGND:F.Cu", 0, "board"),
        ("copperlint:pour:AGND:F.Cu:ANALOG", 1, "region"),
    ]
    # the analog net not named: never poured, the split falls back to keepouts
    plan = plan_pour(s, pl, rt, intent, PourSettings(("DGND",), ("F.Cu",)))
    assert [z.net for z in plan.zones] == ["DGND"] and plan.areas
    assert any("AGND is not named" in n for n in plan.notes)
    # two nets without a domain entry: refused
    with pytest.raises(ValueError, match="one ground net"):
        plan_pour(s, pl, rt, _intent(partitions=[_partition()]), PourSettings(("DGND", "AGND"), ("F.Cu",)))


# --------------------------------------------------------------------------- stitching


def _plane() -> list[Any]:
    return [zone(layer, "GND", rect(0.5, 0.5, 19.5, 19.5)) for layer in ("F.Cu", "B.Cu")]


def _stitch(spec: BoardSpec, **kw: Any) -> tuple[list[tuple[int, int]], dict[str, int]]:
    s, pl, rt = spec.build()
    if "areas" in kw:
        s = replace(s, rule_areas=tuple(kw.pop("areas")))
    settings = StitchSettings("GND", ("F.Cu", "B.Cu"), pitch=nm(5), **kw)
    plan = plan_stitching(s, pl, rt, RULES, settings)
    return [v.at for v in plan.vias], dict(plan.rejected)


def test_vias_on_the_grid_inside_the_fill() -> None:
    vias, rejected = _stitch(BoardSpec(zones=_plane(), outline=OUTLINE))
    assert vias == [P(x, y) for y in (5, 10, 15) for x in (5, 10, 15)]
    assert sum(rejected.values()) == 25 - 9 and set(rejected) == {"outside the pour"}


def test_each_obstacle_rejects_its_point() -> None:
    spec = BoardSpec(
        parts=[PartSpec("U1", [PadSpec("1", (0, 0), "GND")], at=(5, 5.6))],
        tracks=[trk(10.5, 1, 10.5, 19, net="SIG", layer="B.Cu")],
        vias=[via(15, 15.5, net="GND")],
        zones=_plane(),
        outline=OUTLINE,
    )
    keepout = RuleArea("no vias", ("B.Cu", "F.Cu"), rect(4, 14, 6, 16), ("vias",))
    vias, rejected = _stitch(spec, areas=[keepout])
    assert P(5, 5) not in vias and rejected["next to a pad"] == 1
    assert all(v[0] != nm(10) for v in vias) and rejected["clearance"] == 3
    assert P(15, 15) not in vias and rejected["near a via of the net"] == 1
    assert P(5, 15) not in vias and rejected["keepout"] == 1
    assert sorted(vias) == sorted([P(15, 5), P(5, 10), P(15, 10)])


def test_the_fill_edge_margin_is_via_radius_plus_clearance() -> None:
    # reach = 0.3 + 0.2 + margin 0.005 = 0.505 mm from the fill edge
    def fill_at(edge: float) -> list[Any]:
        return [zone(layer, "GND", rect(edge, 0.5, 19.5, 19.5)) for layer in ("F.Cu", "B.Cu")]

    ok, _ = _stitch(BoardSpec(zones=fill_at(5 - 0.505), outline=OUTLINE))
    near, rej = _stitch(BoardSpec(zones=fill_at(5 - 0.504), outline=OUTLINE))
    assert P(5, 5) in ok and P(5, 5) not in near and rej["near the pour edge"] == 3


def test_a_point_outside_the_fill_of_one_layer_is_rejected() -> None:
    zones = [zone("F.Cu", "GND", rect(0.5, 0.5, 19.5, 19.5)), zone("B.Cu", "GND", rect(0.5, 0.5, 12, 19.5))]
    vias, _ = _stitch(BoardSpec(zones=zones, outline=OUTLINE))
    assert vias == [P(x, y) for y in (5, 10, 15) for x in (5, 10)]


def test_translation_moves_the_vias_and_keeps_their_order() -> None:
    def shifted(dx: float, dy: float) -> BoardSpec:
        zs = [
            zone(layer, "GND", rect(0.5 + dx, 0.5 + dy, 19.5 + dx, 19.5 + dy)) for layer in ("F.Cu", "B.Cu")
        ]
        return BoardSpec(
            tracks=[trk(10.5 + dx, 1 + dy, 10.5 + dx, 19 + dy, net="SIG")],
            zones=zs,
            outline=rect(dx, dy, 20 + dx, 20 + dy),
        )

    a, ra = _stitch(shifted(0, 0))
    b, rb = _stitch(shifted(3.3, 7.1))
    assert [(x + nm(3.3), y + nm(7.1)) for x, y in a] == b and ra == rb


def test_via_ids_come_from_net_and_board_position() -> None:
    s, pl, rt = BoardSpec(zones=_plane(), outline=OUTLINE).build()
    origin = (nm(100), nm(50))
    plan = plan_stitching(s, pl, rt, RULES, StitchSettings("GND", ("F.Cu",), pitch=nm(5), origin=origin))
    for v in plan.vias:
        assert v.uuid == stitch_uuid("GND", v.at[0] + origin[0], v.at[1] + origin[1])
        assert v.net == "GND" and v.layers == ("F.Cu", "B.Cu") and (v.size, v.drill) == (nm(0.6), nm(0.3))
    again = plan_stitching(s, pl, rt, RULES, StitchSettings("GND", ("F.Cu",), pitch=nm(5), origin=origin))
    assert again == plan
    assert stitch_uuid("GND", 1, 2) != stitch_uuid("GND", 2, 1) != stitch_uuid("AGND", 2, 1)


def test_fence_points_sit_inside_the_edge_at_the_pitch() -> None:
    pts = fence_points(OUTLINE, nm(5), nm(1))
    assert len(pts) == 16
    ring = Ring(OUTLINE)
    assert all(ring.contains(p) > 0 for p in pts)
    # every point is one inset from the edge it was walked on (corner points: from both)
    assert all(min(p[0], p[1], nm(20) - p[0], nm(20) - p[1]) == nm(1) for p in pts)
    reverse = Polygon(OUTLINE.pts[::-1].copy())
    assert all(ring.contains(p) > 0 for p in fence_points(reverse, nm(5), nm(1)))


def test_the_fence_adds_vias_along_the_edge() -> None:
    zones = [zone(layer, "GND", rect(0.5, 0.5, 19.5, 19.5)) for layer in ("F.Cu", "B.Cu")]
    s, pl, rt = BoardSpec(zones=zones, outline=OUTLINE).build()
    plan = plan_stitching(
        s,
        pl,
        rt,
        RULES,
        StitchSettings("GND", ("F.Cu", "B.Cu"), pitch=nm(5), fence_pitch=nm(3), fence_inset=nm(1.1)),
    )
    fence = [v.at for v, k in zip(plan.vias, plan.kinds, strict=True) if k == "fence"]
    assert plan.candidates["fence"] == len(fence_points(OUTLINE, nm(3), nm(1.1))) and len(fence) > 10
    assert all(min(x, y, nm(20) - x, nm(20) - y) == nm(1.1) for x, y in fence)


def test_fence_pitch_is_a_twentieth_of_the_wavelength() -> None:
    p = fence_pitch(2_450_000)  # 2.45 GHz in FR-4: about 3 mm
    assert 2_980_000 < p < 2_990_000
    assert fence_pitch(1_000_000) > fence_pitch(2_000_000)
    with pytest.raises(ValueError):
        fence_pitch(0)


def test_grid_is_anchored_at_the_outline_minimum() -> None:
    pts = grid_points(rect(1, 2, 11, 7), nm(5))
    assert pts == [P(1, 2), P(6, 2), P(11, 2), P(1, 7), P(6, 7), P(11, 7)]
