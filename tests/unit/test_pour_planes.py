"""Plane zones: ``plan_planes`` on a 4-layer synthetic board with a local stand-in for the router's plane map.
Split keepouts or region zones on the ground plane from approved partitions, a solid power plane, a blocked
layer, determinism, and a plan without planes. No KiCad needed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect, zone

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.solver.pour import PourSettings, plan_planes, plan_pour

COPPER = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


@dataclass(frozen=True)
class Row:
    layer: str
    net: str
    role: str
    regions: tuple[tuple[str, str], ...] = ()
    source: str = "default"


@dataclass(frozen=True)
class Planes:
    rows: tuple[Row, ...]


def _intent(**sections: Any) -> dict[str, Any]:
    return {"schema": "copperlint/intent@0", **sections}


def _partition() -> dict[str, Any]:
    return {
        "id": "ANALOG",
        "kind": "analog",
        "components": ["U1"],
        "ground_policy": "split_at_boundary",
        "status": "approved",
    }


def _domains() -> dict[str, Any]:
    return {
        "id": "GD",
        "domains": [
            {"name": "A", "role": "analog", "nets": ["AGND"]},
            {"name": "D", "role": "digital", "nets": ["DGND"]},
        ],
        "status": "approved",
    }


def _board(**kw: Any) -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        PartSpec(
            "U1",
            [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND"), PadSpec("3", (2, 0), "+3V3")],
            at=(4, 4),
        )
    ]
    return BoardSpec(parts=parts, copper=COPPER, outline=rect(0, 0, 20, 20), **kw).build()


SETTINGS = PourSettings((), ())


def test_split_keepouts_on_the_ground_plane() -> None:
    s, pl, rt = _board()
    plan = plan_planes(
        s, pl, rt, _intent(partitions=[_partition()]), Planes((Row("In1.Cu", "DGND", "ground"),)), SETTINGS
    )
    assert plan.policy == "split" and plan.areas and not plan.fallback
    assert [(z.name, z.kind) for z in plan.zones] == [("copperlint:pour:DGND:In1.Cu", "board")]
    assert all(a.layers == ("In1.Cu",) for a in plan.areas)


def test_region_zone_from_a_two_domain_partition() -> None:
    s, pl, rt = _board()
    intent = _intent(partitions=[_partition()], ground_domains=[_domains()])
    row = Row("In1.Cu", "DGND", "ground", (("ANALOG", "AGND"),))
    plan = plan_planes(s, pl, rt, intent, Planes((row,)), SETTINGS)
    assert plan.region_nets == (("ANALOG", "AGND"),) and not plan.areas
    assert [(z.name, z.priority, z.layer) for z in plan.zones] == [
        ("copperlint:pour:DGND:In1.Cu", 0, "In1.Cu"),
        ("copperlint:pour:AGND:In1.Cu:ANALOG", 1, "In1.Cu"),
    ]


def test_power_plane_is_solid_next_to_a_split_ground_plane() -> None:
    s, pl, rt = _board()
    rows = Planes((Row("In1.Cu", "DGND", "ground"), Row("In2.Cu", "+3V3", "power")))
    plan = plan_planes(s, pl, rt, _intent(partitions=[_partition()]), rows, SETTINGS)
    assert {z.layer for z in plan.zones} == {"In1.Cu", "In2.Cu"}
    assert all(a.layers == ("In1.Cu",) for a in plan.areas)
    assert [z.net for z in plan.zones if z.layer == "In2.Cu"] == ["+3V3"]


def test_solid_partitioned_gives_one_plane() -> None:
    s, pl, rt = _board()
    part = {**_partition(), "ground_policy": "solid_partitioned"}
    plan = plan_planes(
        s, pl, rt, _intent(partitions=[part]), Planes((Row("In1.Cu", "DGND", "ground"),)), SETTINGS
    )
    assert plan.policy == "solid" and not plan.areas and len(plan.zones) == 1


def test_a_blocked_layer_gives_a_note_and_a_fallback() -> None:
    s, pl, rt = _board(zones=[zone("In1.Cu", "VCC", rect(1, 1, 5, 5))])
    rows = Planes((Row("In1.Cu", "DGND", "ground"), Row("In2.Cu", "+3V3", "power")))
    plan = plan_planes(s, pl, rt, _intent(), rows, SETTINGS)
    assert plan.fallback == (("In1.Cu", "DGND"),)
    assert [z.layer for z in plan.zones] == ["In2.Cu"]
    assert len(plan.notes) == 1 and "In1.Cu already has a priority-0 zone of VCC" in plan.notes[0]
    assert "DGND falls back to tracks" in plan.notes[0]


def test_unmatched_region_net_is_noted_not_raised() -> None:
    s, pl, rt = _board()
    row = Row("In1.Cu", "DGND", "ground", (("ANALOG", "AGND"),))
    plan = plan_planes(s, pl, rt, _intent(partitions=[_partition()]), Planes((row,)), SETTINGS)
    assert [z.net for z in plan.zones] == ["DGND"]
    assert any("region nets are left out" in n for n in plan.notes)


def test_empty_map_and_equality_with_plan_pour() -> None:
    s, pl, rt = _board()
    empty = plan_planes(s, pl, rt, _intent(), Planes(()), SETTINGS)
    assert not empty.zones and not empty.areas and not empty.notes and not empty.fallback
    one = plan_planes(s, pl, rt, _intent(), Planes((Row("In1.Cu", "DGND", "ground"),)), SETTINGS)
    ref = plan_pour(s, pl, rt, _intent(), PourSettings(("DGND",), ("In1.Cu",)))
    assert one.zones == ref.zones and one.areas == ref.areas and one.notes == ref.notes


def test_deterministic() -> None:
    s, pl, rt = _board()
    intent = _intent(partitions=[_partition()], ground_domains=[_domains()])
    rows = Planes((Row("In1.Cu", "DGND", "ground", (("ANALOG", "AGND"),)), Row("In2.Cu", "+3V3", "power")))
    a = plan_planes(s, pl, rt, intent, rows, SETTINGS)
    b = plan_planes(s, pl, rt, intent, rows, SETTINGS)
    assert a == b
