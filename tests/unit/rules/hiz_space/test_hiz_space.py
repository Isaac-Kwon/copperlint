from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, poly, run, trk, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.hiz_space import HizSpace
from copperlint.rules.registry import REGISTRY

RULE = HizSpace()


def guards(**extra: Any) -> dict[str, Any]:
    e = {"id": "G1", "guarded": ["HZ"], "status": "approved", "provenance": {"source": "test"}, **extra}
    return {"guards": [e]}


def board(other_y: float | None = 0.4, other_net: str = "OTH", **kw: Any) -> BoardSpec:
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))]),
        PartSpec("U1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(20, 0)),
        PartSpec("K1", [PadSpec("1", (0, 0), other_net, size=(0.2, 0.2))], at=(0, 30)),
        PartSpec("K2", [PadSpec("1", (0, 0), "GRD", size=(0.2, 0.2))], at=(20, 30)),
    ]
    tracks = [trk(0, 0, 20, 0, net="HZ")]
    if other_y is not None:
        tracks.append(trk(2, other_y, 18, other_y, net=other_net))
    return BoardSpec(parts=parts, tracks=tracks, **kw)


def test_registered() -> None:
    assert REGISTRY.get("HIZ-SPACE").needs == frozenset({"tracks"})


@pytest.mark.parametrize(("y", "fires"), [(0.699, True), (0.7, False), (0.701, False)])
def test_clearance_limit_to_the_micrometre(y: float, fires: bool) -> None:
    vs, _ = run(RULE, board(y).build(), intent=guards())
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (nm(y - 0.2), nm(0.5), "mm")
        assert v.nets == ("HZ", "OTH") and v.extra["layer"] == "F.Cu"


def test_nothing_near_is_clean_and_counts_nothing() -> None:
    b = board(None).build()
    vs, ctx = run(RULE, b, intent=guards())
    assert vs == [] and RULE.instance_counts(*b, guards(), ctx, vs) == (0, 0)


def test_fired_never_exceeds_checked() -> None:
    b = board(0.4).build()
    vs, ctx = run(RULE, b, intent=guards())
    checked, fired = RULE.instance_counts(*b, guards(), ctx, vs)
    assert (checked, fired) == (1, 1)


def test_guard_and_ignored_nets_are_not_judged() -> None:
    b = board(0.4).build()
    assert run(RULE, b, intent=guards(ignore_nets=["OTH"]))[0] == []
    assert run(RULE, board(0.4, "GRD").build(), intent=guards(guard="GRD"))[0] == []
    assert run(RULE, board(0.4, "GRD").build(), intent=guards())[0] != []


def test_entry_limit_and_its_source() -> None:
    b = board(0.4).build()
    assert run(RULE, b, intent=guards(min_clearance_mm=0.2))[0] == []
    (v,) = run(RULE, b, intent=guards(min_clearance_mm=0.3))[0]
    assert v.limit_ref is not None
    assert (v.limit, v.limit_ref.layer, v.limit_ref.entry) == (nm(0.3), "instance", "guards/G1")


def test_pour_of_another_net_counts() -> None:
    spec = board(None)
    spec.zones = [zone("F.Cu", "OTH", poly((-2, 0.3), (22, 0.3), (22, 5), (-2, 5)))]
    (v,) = run(RULE, spec.build(), intent=guards())[0]
    assert v.measured == nm(0.2)


def test_pads_of_one_package_are_not_judged() -> None:
    spec = board(None)
    spec.parts.append(
        PartSpec(
            "U2",
            [PadSpec("1", (0, 5), "HZ", size=(0.2, 0.2)), PadSpec("2", (0, 5.3), "OTH", size=(0.2, 0.2))],
        )
    )
    assert run(RULE, spec.build(), intent=guards())[0] == []


def test_not_applicable_without_a_guards_entry() -> None:
    assert run(RULE, board().build(), intent={})[1].not_applicable_reason is not None


def _pitch_board(neighbour_on_same_part: bool) -> BoardSpec:
    """The HZ track leaves a pad of J1; an OTH pad sits 0.3 mm from it, on J1 or on a separate part."""
    near = PadSpec("2", (0.5, 0.5), "OTH", size=(0.2, 0.2))
    parts = [
        PartSpec(
            "J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2)), *([near] if neighbour_on_same_part else [])]
        ),
        PartSpec("U1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(20, 0)),
        PartSpec("K1", [PadSpec("1", (0.5, 0.5), "OTH", size=(0.2, 0.2))], at=(0, 0)),
    ]
    if neighbour_on_same_part:
        parts.pop()
    return BoardSpec(parts=parts, tracks=[trk(0, 0, 20, 0, net="HZ")])


def test_pad_of_the_package_the_track_leaves_is_not_judged() -> None:
    assert run(RULE, _pitch_board(True).build(), intent=guards())[0] == []


def test_the_same_pad_on_another_part_is_judged() -> None:
    assert len(run(RULE, _pitch_board(False).build(), intent=guards())[0]) == 1
