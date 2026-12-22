"""Plane map: inner ground and power planes from intent, board zones or the default stack, and the plan."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect, zone
from wire_support import strip_copper

from copperlint.copper import CopperModel
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import _board_provider  # pyright: ignore[reportPrivateUsage]
from copperlint.solver.route import RouteOptions
from copperlint.solver.route.plan import POUR, TRACE, make_plan
from copperlint.solver.route.planes import GROUND, POWER, PlaneMap, build_plane_map
from copperlint.solver.wire import WireRules
from copperlint.wiring import build_rules

ROOT = Path(__file__).resolve().parents[3]
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
FACTS: dict[str, Any] = {
    "nets": [
        {"name": "GND", "kind": "ground"},
        {"name": "+3V3", "kind": "power"},
        {"name": "SIG", "kind": "signal"},
    ]
}


def board(copper: tuple[str, ...] = FOUR, zones: list[Any] | None = None) -> BoardSpec:
    parts = [
        PartSpec(
            f"C{i}",
            [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")],
            at=(2 + 3 * i, 3),
        )
        for i in range(3)
    ]
    parts.append(PartSpec("R1", [PadSpec("1", (0, 0), "SIG"), PadSpec("2", (1, 0), "GND")], at=(2, 7)))
    parts.append(PartSpec("R2", [PadSpec("1", (0, 0), "SIG"), PadSpec("2", (1, 0), "+3V3")], at=(6, 7)))
    return BoardSpec(parts=parts, copper=copper, core_mm=0.2, outline=rect(0, 0, 15, 10), zones=zones or [])


def plan(spec: BoardSpec, intent: dict[str, Any] | None = None, options: RouteOptions | None = None):  # noqa: ANN201
    static, pl, rt = spec.build()
    model = CopperModel(static, pl, rt)
    return make_plan(static, pl, rt, intent or {}, {}, FACTS, WireRules(), model, options or RouteOptions())


def test_default_stack_gives_ground_then_power_and_tracks_on_outer() -> None:
    p = plan(board())
    assert [(r.layer, r.net, r.role, r.source) for r in p.planes.rows] == [
        ("In1.Cu", "GND", GROUND, "default"),
        ("In2.Cu", "+3V3", POWER, "default"),
    ]
    assert p.layers == ("F.Cu", "B.Cu")
    by = {n.name: n for n in p.nets}
    assert (by["GND"].method, by["GND"].pour_layers) == (POUR, ("In1.Cu",))
    assert (by["+3V3"].method, by["+3V3"].pour_layers) == (POUR, ("In2.Cu",))
    assert by["SIG"].method == TRACE


def test_two_layer_plan_is_unchanged() -> None:
    p = plan(board(("F.Cu", "B.Cu")))
    assert not p.planes
    assert p.layers == ("F.Cu", "B.Cu")
    assert {n.name: n.pour_layers for n in p.nets}["GND"] == ("B.Cu",)


def test_intent_override_binds() -> None:
    intent = {
        "routing": [
            {
                "id": "r1",
                "status": "approved",
                "planes": [{"layer": "In1.Cu", "net": "+3V3", "role": "power"}],
            }
        ]
    }
    p = plan(board(), intent)
    assert [(r.layer, r.net, r.source) for r in p.planes.rows] == [("In1.Cu", "+3V3", "intent:r1")]


def test_conflicting_intent_planes_name_both_entries() -> None:
    def entry(i: str, net: str) -> dict[str, Any]:
        return {"id": i, "status": "approved", "planes": [{"layer": "In1.Cu", "net": net, "role": "ground"}]}

    with pytest.raises(ValueError, match="r1 and r2"):
        plan(board(), {"routing": [entry("r1", "GND"), entry("r2", "+3V3")]})


def test_proposed_intent_counts_only_when_asked() -> None:
    intent = {
        "routing": [
            {
                "id": "r1",
                "status": "proposed",
                "planes": [{"layer": "In2.Cu", "net": "GND", "role": "ground"}],
            }
        ]
    }
    assert plan(board(), intent).planes.rows[0].source == "default"
    asked = plan(board(), intent, RouteOptions(include_proposed=True))
    assert [(r.layer, r.net) for r in asked.planes.rows] == [("In2.Cu", "GND")]


def test_board_zone_covering_half_gives_a_plane() -> None:
    z = zone("In2.Cu", "GND", rect(0, 0, 15, 10))
    p = plan(board(zones=[z]))
    assert [(r.layer, r.net, r.source) for r in p.planes.rows] == [("In2.Cu", "GND", "board_zone")]
    small = zone("In2.Cu", "GND", rect(0, 0, 3, 3))
    assert plan(board(zones=[small])).planes.rows[0].source == "default"


def test_layer_usage_marks_the_slots() -> None:
    spec = board()
    static, pl, rt = spec.build()
    layers = tuple(
        s if s.name != "In2.Cu" or s.kind != "copper" else type(s)(s.name, s.kind, s.thickness, usage="power")
        for s in static.stackup.layers
    )
    static = type(static)(
        static.footprints, static.nets, type(static.stackup)(layers, static.stackup.board_thickness, True)
    )
    pm, _ = build_plane_map(static, pl, rt, {}, FACTS, CopperModel(static, pl, rt))
    assert pm.rows[0].source == "layer_usage"
    assert pm.layers == ("In1.Cu", "In2.Cu")


def test_explicit_layers_keep_a_plane_layer_for_tracks() -> None:
    p = plan(board(), options=RouteOptions(layers=("F.Cu", "In2.Cu", "B.Cu")))
    assert p.layers == ("F.Cu", "In2.Cu", "B.Cu")


def test_blocked_plane_layer_falls_back_to_tracks() -> None:
    blocker = zone("In1.Cu", "OTHER", rect(0, 0, 2, 2))
    p = plan(board(zones=[blocker]))
    by = {n.name: n for n in p.nets}
    assert by["GND"].method == TRACE
    assert any("In1.Cu" in n and "blocked" in n for n in p.notes)


def test_plane_map_api() -> None:
    pm = plan(board()).planes
    assert isinstance(pm, PlaneMap) and pm
    assert pm.row_for_net("GND") is pm.rows[0]
    assert pm.row_for_layer("In2.Cu") is pm.rows[1]
    assert pm.row_for_net("SIG") is None
    assert pm.plane_nets() == ("+3V3", "GND")
    assert not PlaneMap()


def test_plan_is_deterministic() -> None:
    assert plan(board()) == plan(board())


def test_stripped_i2c_fixture_reads_board_zones() -> None:
    path = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moisture-sensor.kicad_pcb"
    if not path.exists():
        found = sorted(path.parent.glob("*.kicad_pcb"))
        assert found, path
        path = found[0]
    text = strip_copper(path.read_bytes().decode("utf-8"))
    read = parse_board(text)
    facts = _board_provider(text, read, None)(read.static, read.placement, read.routing, {})
    model = CopperModel(read.static, read.placement, read.routing)
    rules = build_rules(path, text, read.static, read.routing, {})
    pm, _ = build_plane_map(read.static, read.placement, read.routing, {}, facts, model)
    assert pm and all(r.source == "board_zone" for r in pm.rows)
    assert all(r.role == GROUND for r in pm.rows)
    p = make_plan(read.static, read.placement, read.routing, {}, {}, facts, rules, model, RouteOptions())
    assert p.planes == pm
    assert not set(pm.layers) & set(p.layers)
