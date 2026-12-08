from __future__ import annotations

from typing import Any

from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, poly, run, trk, via, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_loop_image import PwrLoopImage
from copperlint.rules.builtin.pwr_loop_via import PwrLoopVia

VIA, IMAGE = PwrLoopVia(), PwrLoopImage()


def loop_intent(**params: Any) -> dict[str, Any]:
    e = {
        "id": "HL",
        "pins": ["Q1.1", "C1.1", "C1.2", "Q1.2"],
        "status": "approved",
        "provenance": {"source": "test"},
    }
    if params:
        e["params"] = params
    return {"hot_loops": [e]}


def board(through_via: bool = False, plane: bool = True) -> BoardSpec:
    """Q1 pad1 (SW) ... C1 pad1 on net VIN; Q1 pad2 and C1 pad2 on GND. The loop is Q1.1 -> C1.1 -> C1.2."""
    parts = [
        PartSpec(
            "Q1", [PadSpec("1", (0, 0), "VIN", size=(0.5, 0.5)), PadSpec("2", (1, 0), "GND", size=(0.5, 0.5))]
        ),
        PartSpec(
            "C1",
            [PadSpec("1", (0, 0), "VIN", size=(0.5, 0.5)), PadSpec("2", (1, 0), "GND", size=(0.5, 0.5))],
            at=(0, 4),
        ),
    ]
    tracks = [trk(0, 0, 0, 4, net="VIN"), trk(1, 0, 1, 4, net="GND")]
    vias = []
    if through_via:
        tracks = [
            trk(0, 0, 0, 2, net="VIN"),
            trk(0, 2, 0, 3, net="VIN", layer="B.Cu"),
            trk(0, 3, 0, 4, net="VIN"),
        ]
        vias = [via(0, 2, net="VIN"), via(0, 3, net="VIN")]
    zones = [zone("B.Cu", "GND", poly((-5, -5), (200, -5), (200, 200), (-5, 200)))] if plane else []
    return BoardSpec(parts=parts, tracks=tracks, vias=vias, zones=zones, plane_nets=("GND",))


def gnd_facts(b: Any) -> dict[str, Any]:
    f = facts_of(b[0], kinds={"GND": "ground"})
    for n in f["nets"]:
        n["plane_net"] = n["name"] == "GND"
    return f


def test_via_count_and_limit() -> None:
    assert run(VIA, board().build(), intent=loop_intent())[0] == []
    (v,) = run(VIA, board(True).build(), intent=loop_intent())[0]
    assert (v.measured, v.limit, v.unit) == (2, 0, "count")
    assert run(VIA, board(True).build(), intent=loop_intent(max_vias=2))[0] == []
    assert len(run(VIA, board(True).build(), intent=loop_intent(max_vias=1))[0]) == 1


def test_via_entry_limit_source() -> None:
    (v,) = run(VIA, board(True).build(), intent=loop_intent(max_vias=0))[0]
    assert v.limit_ref is not None and v.limit_ref.entry == "hot_loops/HL"


def test_image_plane_present_and_missing() -> None:
    b1, b2 = board().build(), board(plane=False).build()
    assert run(IMAGE, b1, facts=gnd_facts(b1), intent=loop_intent())[0] == []
    (v,) = run(IMAGE, b2, facts=gnd_facts(b2), intent=loop_intent())[0]
    assert v.measured > 0 and v.extra["loop"] == "HL"


def test_not_applicable_without_loops() -> None:
    for rule in (VIA, IMAGE):
        assert run(rule, board().build(), intent={})[1].not_applicable_reason is not None
