from __future__ import annotations

from typing import Any

import pytest
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.star_return import StarReturn
from copperlint.rules.registry import REGISTRY

RULE = StarReturn()
ROLES = {"U1": "ic", "U2": "ic", "U3": "ic"}


def board(load_x: float = 10.0, direct: bool = False):  # noqa: ANN201
    """Star pad U1.1 at the origin; trunk to sense pad U2.1 at x = 20; load U3.1 tees in at ``load_x``."""
    tracks = [trk(0, 0, 20, 0, w=0.5, net="GND")]
    tracks.append(
        trk(load_x, 5, 0, 0, w=0.3, net="GND") if direct else trk(load_x, 5, load_x, 0, w=0.3, net="GND")
    )
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "GND")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "GND")], at=(20, 0)),
            PartSpec("U3", [PadSpec("1", (0, 0), "GND")], at=(load_x, 5)),
        ],
        tracks=tracks,
    )
    return finish(spec)


def intent(**more: Any) -> dict[str, Any]:
    gd = entry(
        id="GD1",
        domains=[{"name": "ground", "nets": ["GND"]}],
        star_point="U1.1",
        sense_pins=["U2.1"],
        return_pins=["U3.1"],
    )
    return {"ground_domains": [gd], **more}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it if it is not None else intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("STAR-RETURN").tier == "SOFT"


def test_a_load_tee_on_the_sense_trunk_shares_the_stretch_to_the_star() -> None:
    (v,) = go(board())[0]
    assert (v.measured, v.limit, v.nets) == (nm(10), nm(0.2), ("GND",))
    assert v.pins == ("U3.1", "U2.1") and v.extra["star"] == "U1.1"


def test_the_shared_stretch_follows_the_join_point() -> None:
    (v,) = go(board(load_x=5.0))[0]
    assert v.measured == nm(5)


def test_a_load_with_its_own_path_to_the_star_does_not_fire() -> None:
    assert go(board(direct=True))[0] == []


@pytest.mark.parametrize(("limit", "fires"), [(10.0, False), (9.999999, True)])
def test_limit_per_entry_is_strict(limit: float, fires: bool) -> None:
    lim = entry(
        id="L1", rule="STAR-RETURN", param="max_shared_mm", value=limit, on={"group": "ground_domains/GD1"}
    )
    vs, _ = go(board(), intent(limits=[lim]))
    assert bool(vs) is fires
    if fires:
        assert source(vs[0])["entry"] == "limits/L1"


def test_unrouted_net_is_an_unknown_not_a_finding() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "GND")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "GND")], at=(20, 0)),
            PartSpec("U3", [PadSpec("1", (0, 0), "GND")], at=(10, 5)),
        ],
        tracks=[trk(0, 0, 20, 0, net="GND")],
    )
    vs, ctx = go(finish(spec))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["STAR-RETURN:unrouted"]


def test_not_applicable_without_a_star_point() -> None:
    gd = entry(id="G", domains=[{"name": "g", "nets": ["GND"]}], sense_pins=["U2.1"], return_pins=["U3.1"])
    assert go(board(), {"ground_domains": [gd]})[1].not_applicable_reason
    assert go(board(), {})[1].not_applicable_reason
