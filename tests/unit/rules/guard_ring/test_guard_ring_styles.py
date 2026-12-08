"""GUARD-RING styles: a box guard (reach) and a via fence (fence) next to the hugging ring (hug)."""

from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, poly, run, trk, via, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.guard_ring import GuardRing

RULE = GuardRing()


def guards(**extra: Any) -> dict[str, Any]:
    e = {"id": "G1", "guarded": ["HZ"], "guard": "GRD", "drive": "ground", "status": "approved",
         "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"guards": [e]}


def spec(offset: float = 3.0, sides: tuple[int, ...] = (1, -1), vias: list[float] | None = None) -> BoardSpec:
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))]),
        PartSpec("U1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(20, 0)),
        PartSpec("K1", [PadSpec("1", (0, 0), "GRD", size=(0.2, 0.2))], at=(0, 30)),
    ]
    tracks = [trk(0, 0, 20, 0, net="HZ")]
    for s in sides:
        tracks.append(trk(0, s * offset, 20, s * offset, net="GRD"))
    vs = [via(x, s * offset, net="GRD") for x in vias or [] for s in sides]
    return BoardSpec(parts=parts, tracks=tracks, vias=vs)


def test_a_box_guard_is_not_a_hugging_ring_but_is_within_reach() -> None:
    b = spec().build()
    assert run(RULE, b, intent=guards())[0] != []
    assert run(RULE, b, intent=guards(style="reach"))[0] == []


def test_reach_is_measured_from_the_guarded_edge() -> None:
    b = spec(offset=3.0).build()  # edge to edge 3.0 - 0.1 - 0.1 = 2.8 mm
    assert run(RULE, b, intent=guards(style="reach", reach_mm=2.9))[0] == []
    assert run(RULE, b, intent=guards(style="reach", reach_mm=2.6))[0] != []


def test_reach_needs_the_guard_on_the_side_it_is_missing() -> None:
    b = spec(sides=(1,)).build()
    (v,) = run(RULE, b, intent=guards(style="reach"))[0]
    # only the right flank (18 mm between the pad entries) has no guard on its side
    assert v.measured == pytest.approx(nm(18), abs=2000)
    assert v.extra["style"] == "reach"


def test_a_pour_around_the_trace_counts_on_both_sides() -> None:
    pour = zone(
        "F.Cu", "GRD", poly((-2, -4), (22, -4), (22, -3), (-2, -3)), poly((-2, 3), (22, 3), (22, 4), (-2, 4))
    )
    s = spec(sides=())
    s.zones.append(pour)
    assert run(RULE, s.build(), intent=guards(style="reach"))[0] == []
    assert run(RULE, s.build(), intent=guards(style="reach", reach_mm=1.0))[0] != []


def test_a_via_fence_closes_with_vias_close_enough() -> None:
    xs = [float(x) for x in range(1, 20, 2)]
    ok = spec(sides=(1, -1), vias=xs).build()
    # vias 0.6 mm wide on a 2 mm pitch leave 1.4 mm between edges
    assert run(RULE, ok, intent=guards(style="fence", fence_pitch_mm=1.5))[0] == []
    (v,) = run(RULE, ok, intent=guards(style="fence", fence_pitch_mm=1.0))[0]
    assert v.extra["style"] == "fence" and v.measured == pytest.approx(nm(7.2), abs=nm(0.01))


def test_a_fence_ignores_guard_tracks_and_a_missing_via_opens_it() -> None:
    xs = [float(x) for x in range(1, 20, 2) if x != 9]
    b = spec(sides=(1, -1), vias=xs).build()
    (v,) = run(RULE, b, intent=guards(style="fence", fence_pitch_mm=1.5))[0]
    assert v.measured == pytest.approx(
        nm(3.8), abs=nm(0.01)
    )  # 4 mm between vias, 2.1 mm covered, both flanks
    assert run(RULE, spec().build(), intent=guards(style="fence"))[0] != []  # tracks alone are no fence


def test_the_default_style_is_hug_and_reports_no_style() -> None:
    (v,) = run(RULE, spec().build(), intent=guards())[0]
    assert "style" not in v.extra


def test_style_can_be_set_for_the_board() -> None:
    b = spec().build()
    vs, _ = run(RULE, b, intent=guards(), params={"style": "reach"})
    assert vs == []
