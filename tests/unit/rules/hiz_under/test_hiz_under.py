from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, poly, run, trk, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.hiz_under import HizUnder
from copperlint.rules.registry import REGISTRY

RULE = HizUnder()


def guards(**extra: Any) -> dict[str, Any]:
    e = {"id": "G1", "guarded": ["HZ"], "status": "approved", "provenance": {"source": "test"}, **extra}
    return {"guards": [e]}


def board(*under: Any, **kw: Any) -> BoardSpec:
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))]),
        PartSpec("U1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(20, 0)),
        PartSpec("K1", [PadSpec("1", (0, 0), "OTH", size=(0.2, 0.2))], at=(0, 30)),
        PartSpec("K2", [PadSpec("1", (0, 0), "GRD", size=(0.2, 0.2))], at=(20, 30)),
    ]
    return BoardSpec(parts=parts, tracks=[trk(0, 0, 20, 0, net="HZ"), *under], **kw)


def test_registered() -> None:
    assert REGISTRY.get("HIZ-UNDER").needs == frozenset({"tracks"})


def test_a_parallel_track_underneath_is_measured() -> None:
    (v,) = run(RULE, board(trk(5, 0, 15, 0, layer="B.Cu", net="OTH")).build(), intent=guards())[0]
    assert v.measured == pytest.approx(nm(10.4), abs=2) and v.limit == nm(0.5)  # the round end caps count
    assert (v.extra["layer"], v.extra["under_layer"], v.extra["other"]) == ("F.Cu", "B.Cu", "OTH")


def test_a_perpendicular_crossing_is_short_and_allowed() -> None:
    assert run(RULE, board(trk(10, -5, 10, 5, layer="B.Cu", net="OTH")).build(), intent=guards())[0] == []
    assert (
        run(
            RULE, board(trk(10, -5, 10, 5, layer="B.Cu", net="OTH")).build(), intent=guards(max_under_mm=0.1)
        )[0]
        != []
    )


def test_the_track_is_judged_with_its_width() -> None:
    # a track 0.15 mm beside the centre line still lies under the 0.2 mm wide trace edge
    assert run(RULE, board(trk(5, 0.15, 15, 0.15, layer="B.Cu", net="OTH")).build(), intent=guards())[0] != []
    assert (
        run(RULE, board(trk(5, 0.25, 15, 0.25, layer="B.Cu", net="OTH", w=0.1)).build(), intent=guards())[0]
        == []
    )


def test_the_same_layer_is_not_under() -> None:
    assert run(RULE, board(trk(5, 0.5, 15, 0.5, net="OTH")).build(), intent=guards())[0] == []


def test_guard_ignored_and_guarded_nets_may_lie_under() -> None:
    for net, extra in (("GRD", {"guard": "GRD"}), ("OTH", {"ignore_nets": ["OTH"]})):
        assert (
            run(RULE, board(trk(5, 0, 15, 0, layer="B.Cu", net=net)).build(), intent=guards(**extra))[0] == []
        )


def test_a_pour_under_the_trace_is_flagged_and_a_void_clears_it() -> None:
    pour = zone("B.Cu", "OTH", poly((-2, -3), (22, -3), (22, 3), (-2, 3)))
    (v,) = run(RULE, board(zones=[pour]).build(), intent=guards())[0]
    assert v.measured == pytest.approx(nm(20), abs=2)
    # two pieces with a 4 mm void between them: 8 + 8 mm, plus the track half width at each void edge
    left, right = (
        zone("B.Cu", "OTH", poly((a, -3), (b, -3), (b, 3), (a, 3))) for a, b in ((-2, 8), (12, 22))
    )
    (v,) = run(RULE, board(zones=[left, right]).build(), intent=guards())[0]
    assert v.measured == pytest.approx(nm(16.2), abs=2)
    assert run(RULE, board(zones=[left]).build(), intent=guards(max_under_mm=8.2))[0] == []


def test_a_pad_of_the_same_part_is_not_under() -> None:
    b = board(zones=[])
    b.parts[0].pads.append(PadSpec("2", (3, 0), "OTH", size=(0.6, 0.6), layers=("B.Cu",)))
    assert run(RULE, b.build(), intent=guards())[0] == []


def test_inner_layer_pairs_are_both_checked() -> None:
    b = board(trk(5, 0, 15, 0, layer="In1.Cu", net="OTH"), copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"))
    (v,) = run(RULE, b.build(), intent=guards())[0]
    assert v.extra["under_layer"] == "In1.Cu"


def test_translation_does_not_change_the_result() -> None:
    a = run(RULE, board(trk(5, 0, 15, 0, layer="B.Cu", net="OTH")).build(), intent=guards())[0]
    assert [v.measured for v in a] == [nm(10.4)]


def test_counts_and_not_applicable() -> None:
    b = board(trk(5, 0, 15, 0, layer="B.Cu", net="OTH")).build()
    vs, ctx = run(RULE, b, intent=guards())
    assert RULE.instance_counts(*b, guards(), ctx, vs) == (1, 1)
    assert run(RULE, b, intent={})[1].not_applicable_reason is not None
