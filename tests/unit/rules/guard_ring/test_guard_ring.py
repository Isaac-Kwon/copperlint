from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.guard_ring import GuardRing
from copperlint.rules.registry import REGISTRY

RULE = GuardRing()


def guards(**extra: Any) -> dict[str, Any]:
    e = {"id": "G1", "guarded": ["HZ"], "guard": "GRD", "drive": "ground", "status": "approved",
         "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"guards": [e]}


def board(guard_to: float = 20.0, layer: str = "F.Cu", offset: float = 0.5) -> BoardSpec:
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))]),
        PartSpec("U1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(20, 0)),
        PartSpec("K1", [PadSpec("1", (0, 0), "GRD", size=(0.2, 0.2))], at=(0, 30)),
    ]
    tracks = [trk(0, 0, 20, 0, net="HZ")]
    for s in (1, -1):
        tracks.append(trk(0, s * offset, guard_to, s * offset, layer=layer, net="GRD"))
    return BoardSpec(parts=parts, tracks=tracks)


def test_registered() -> None:
    assert REGISTRY.get("GUARD-RING").needs == frozenset({"tracks"})


def test_a_closed_ring_is_clean() -> None:
    b = board().build()
    vs, ctx = run(RULE, b, intent=guards())
    assert vs == [] and RULE.instance_counts(*b, guards(), ctx, vs) == (1, 0)


def test_a_short_guard_leaves_the_far_flank_uncovered() -> None:
    (v,) = run(RULE, board(guard_to=15.0).build(), intent=guards())[0]
    # flanks run x = 1..19 (1 mm pad entry each end); guard track ends at 15 with a round cap 0.1 + tol 0.1
    assert v.measured == pytest.approx(2 * nm(19 - 15.2), abs=2000)
    assert v.nets == ("HZ", "GRD") and v.extra["layer"] == "F.Cu"


def test_no_guard_copper_on_the_layer_is_the_whole_flank() -> None:
    (v,) = run(RULE, board(layer="B.Cu").build(), intent=guards())[0]
    assert v.measured == pytest.approx(2 * nm(18), abs=2)


def test_guard_further_than_the_line_does_not_count() -> None:
    assert run(RULE, board(offset=0.9).build(), intent=guards())[0] != []
    assert run(RULE, board(offset=0.9).build(), intent=guards(guard_gap_mm=0.8))[0] == []


def test_entry_limits_replace_the_defaults() -> None:
    spec = board(guard_to=15.0)
    assert run(RULE, spec.build(), intent=guards(max_gap_mm=10.0))[0] == []
    (v,) = run(RULE, spec.build(), intent=guards(max_gap_mm=0.1))[0]
    assert v.limit_ref is not None
    assert (v.limit_ref.layer, v.limit_ref.entry) == ("instance", "guards/G1")


def test_not_applicable_without_a_guard_net() -> None:
    intent = guards()
    del intent["guards"][0]["guard"]
    assert run(RULE, board().build(), intent=intent)[1].not_applicable_reason is not None
