from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.guard_via import GuardVia
from copperlint.rules.registry import REGISTRY

RULE = GuardVia()


def guards(**extra: Any) -> dict[str, Any]:
    e = {"id": "G1", "guarded": ["HZ"], "guard": "GRD", "drive": "ground", "status": "approved",
         "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"guards": [e]}


def board(
    vias: list[float], bottom: bool = True, ic: bool = False, guard_pad_at: float | None = None
) -> BoardSpec:
    pads = [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))]
    if ic:
        pads += [PadSpec(str(i), (0, 0.5 * i), None, size=(0.2, 0.2)) for i in (2, 3, 4)]
    parts = [
        PartSpec("U1", pads, at=(0, 0)),
        PartSpec("J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(20, 0)),
        PartSpec(
            "K1",
            [PadSpec("1", (0, 0), "GRD", size=(0.2, 0.2))],
            at=(guard_pad_at if guard_pad_at is not None else 0, 30),
        ),
    ]
    tracks = [trk(0, 0, 20, 0, net="HZ")]
    for s in (1, -1):
        tracks.append(trk(0, s * 0.5, 20, s * 0.5, net="GRD"))
        if bottom:
            tracks.append(trk(0, s * 0.5, 20, s * 0.5, layer="B.Cu", net="GRD"))
    return BoardSpec(parts=parts, tracks=tracks, vias=[via(x, 1.0, net="GRD") for x in vias])


def test_registered() -> None:
    assert REGISTRY.get("GUARD-VIA").needs == frozenset({"tracks"})


def test_stitched_every_few_mm_is_clean() -> None:
    b = board([2.5, 7.5, 12.5, 17.5]).build()
    vs, ctx = run(RULE, b, intent=guards())
    assert vs == []
    assert RULE.instance_counts(*b, guards(), ctx, vs)[1] == 0


def test_no_vias_is_the_whole_track_unstitched() -> None:
    (v,) = run(RULE, board([]).build(), intent=guards())[0]
    assert v.extra["check"] == "stitch" and v.measured == nm(20) and v.limit == nm(2)


def test_a_gap_in_the_stitching_is_measured() -> None:
    # vias at 2.5 and 17.5 cover x 0..5 and 15..20: 10 mm of the track is further than half a pitch
    (v,) = run(RULE, board([2.5, 17.5]).build(), intent=guards())[0]
    assert v.measured == pytest.approx(nm(10), abs=2)


def test_pitch_and_limit_come_from_the_entry() -> None:
    b = board([2.5, 17.5]).build()
    assert run(RULE, b, intent=guards(stitch_pitch_mm=20.0))[0] == []
    assert run(RULE, b, intent=guards(max_unstitched_mm=10.0))[0] == []


def test_a_guard_on_one_layer_has_nothing_to_stitch() -> None:
    vs, ctx = run(RULE, board([], bottom=False).build(), intent=guards())
    assert vs == []


def test_a_via_farther_than_reach_does_not_count() -> None:
    b = board([2.5, 7.5, 12.5, 17.5]).build()
    assert run(RULE, b, intent=guards(reach_mm=0.5))[0] != []


def test_guarded_ic_pad_needs_guard_copper_beside_it() -> None:
    vs, _ = run(RULE, board([2.5, 7.5, 12.5, 17.5], ic=True).build(), intent=guards())
    # the guard tracks start 0.5 mm beside the pad: guarded
    assert [v.extra["check"] for v in vs] == []
    b = board([2.5, 7.5, 12.5, 17.5], ic=True)
    b.tracks = [t for t in b.tracks if t.net != "GRD"] + [
        trk(5, 0.5, 20, 0.5, net="GRD"),
        trk(5, -0.5, 20, -0.5, net="GRD"),
        trk(5, 0.5, 20, 0.5, layer="B.Cu", net="GRD"),
    ]
    vs, _ = run(RULE, b.build(), intent=guards())
    (v,) = [x for x in vs if x.extra["check"] == "pad_unguarded"]
    assert v.pins == ("U1.1",) and v.measured == pytest.approx(
        nm(2.263), abs=nm(0.002)
    )  # the nearest guard copper is the via at x 2.5


def test_passive_pads_are_not_judged() -> None:
    b = board([2.5, 7.5, 12.5, 17.5])
    b.tracks = [t for t in b.tracks if t.net != "GRD"] + [
        trk(5, 0.5, 20, 0.5, net="GRD"),
        trk(5, 0.5, 20, 0.5, layer="B.Cu", net="GRD"),
    ]
    assert all(v.extra["check"] != "pad_unguarded" for v in run(RULE, b.build(), intent=guards())[0])


def test_not_applicable_without_a_guard_net() -> None:
    intent = guards()
    del intent["guards"][0]["guard"]
    assert run(RULE, board([]).build(), intent=intent)[1].not_applicable_reason is not None
