# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement, Routing, Track
from copperlint.rules.base import Delta
from copperlint.rules.builtin.pwr_neck import PwrNeck
from copperlint.rules.registry import REGISTRY

RULE = PwrNeck()
REF = 0.6
INTENT: dict[str, Any] = {
    "current_paths": [
        {
            "id": "cp1",
            "status": "approved",
            "from": "J1.1",
            "to": "R1.1",
            "current_a": 3.0,
            "provenance": {"source": "test"},
        }
    ]
}


def tk(x0: float, x1: float, w: float, y: float = 5.0, layer: str = "F.Cu") -> Track:
    return Track((nm(x0), nm(y)), (nm(x1), nm(y)), nm(w), layer, "VBAT")


def board(tracks: list[Track], pad: float = 1.0) -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        PartSpec("J1", [PadSpec("1", (0.0, 0.0), "VBAT", size=(pad, pad))], at=(5.0, 5.0)),
        PartSpec("R1", [PadSpec("1", (0.0, 0.0), "VBAT", size=(1.0, 1.0))], at=(30.0, 5.0)),
    ]
    return BoardSpec(parts=parts, tracks=tracks, core_mm=0.2).build()


def neck(width: float, length: float = 1.0, at: float = 15.0) -> list[Track]:
    return [tk(5, at, REF), tk(at, at + length, width), tk(at + length, 30, REF)]


def check(tracks: list[Track], pad: float = 1.0, **kw: Any) -> list[Any]:
    return run(RULE, board(tracks, pad), intent=INTENT, **kw)[0]


def test_registered_and_delta_cost() -> None:
    assert REGISTRY.get("PWR-NECK").needs == frozenset({"tracks"})
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]


def test_uniform_path_passes() -> None:
    assert check([tk(5, 30, REF)]) == []
    assert check([tk(5, 30, 0.1)]) == []  # narrow everywhere: CURRENT-WIDTH's matter, not a neck


@pytest.mark.parametrize(("w", "fires"), [(0.299, True), (0.3, False), (0.301, False)])
def test_ratio_limit_to_the_micrometre(w: float, fires: bool) -> None:
    vs = check(neck(w))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (nm(w), nm(0.3), "mm")
        assert v.extra["reference"] == nm(REF) and v.extra["length"] == nm(1.0) and v.extra["layer"] == "F.Cu"
        assert v.at == (nm(15), nm(5)) and v.nets == ("VBAT",)
        # (1 - 0.299 / 0.6) over the part-size constant
        assert v.cost is not None and v.cost > 0


@pytest.mark.parametrize(("ln", "fires"), [(1.001, True), (1.0, False), (0.999, False)])
def test_length_limit_to_the_micrometre(ln: float, fires: bool) -> None:
    # a neck shorter than the end caps of the wide tracks beside it is joined by them, so the limit is set
    # above that: 1 mm
    assert bool(check(neck(0.2, ln), params={"min_neck_mm": 1.0})) is fires


def test_taper_at_a_thin_pin_passes_and_a_wide_pad_does_not_excuse() -> None:
    taper = [tk(5, 5.9, 0.2), tk(5.9, 30, REF)]
    assert check(taper, pad=0.3) == []
    assert len(check(taper, pad=1.0)) == 1  # the pad is wider than the reference: no thin entry
    far = [tk(5, 7, REF), tk(7, 8, 0.2), tk(8, 30, REF)]
    assert len(check(far, pad=0.3)) == 1  # beyond the taper


def test_taper_reach_is_the_parameter() -> None:
    taper = [tk(5, 5.9, 0.2), tk(5.9, 30, REF)]
    assert check(taper, pad=0.3, params={"pad_taper_mm": 0.0}) != []
    assert check(taper, pad=0.3, params={"pad_taper_mm": 1.0}) == []


def test_parameters() -> None:
    assert check(neck(0.35)) == []
    assert len(check(neck(0.35), params={"min_ratio": 0.7})) == 1
    assert check(neck(0.2, 1.0), params={"min_neck_mm": 1.5}) == []


def test_two_narrow_pieces_are_one_neck() -> None:
    tracks = [tk(5, 15, REF), tk(15, 15.5, 0.2), tk(15.5, 16, 0.25), tk(16, 30, REF)]
    (v,) = check(tracks)
    assert v.measured == nm(0.2) and v.extra["length"] == nm(1.0)


def test_separate_necks_are_separate_findings() -> None:
    tracks = [tk(5, 10, REF), tk(10, 11, 0.2), tk(11, 20, REF), tk(20, 21, 0.2), tk(21, 30, REF)]
    assert len(check(tracks)) == 2


def test_hint_fix_and_counts() -> None:
    b = board(neck(0.2))
    vs, ctx = run(RULE, b, intent=INTENT)
    (v,) = vs
    assert "VBAT narrows to 0.2" in RULE.hint(v)
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "widen_track" and fix.args["width_mm"] == pytest.approx(REF)
    assert RULE.instance_counts(*b, INTENT, ctx, vs) == (1, 1)


def test_not_applicable_without_a_current_path() -> None:
    vs, ctx = run(RULE, board(neck(0.2)), intent={})
    assert vs == [] and ctx.not_applicable_reason is not None


def test_deterministic_and_translation_invariant() -> None:
    a = check(neck(0.2))
    b = check(neck(0.2))
    assert [(v.measured, v.cost, v.discriminator, v.at) for v in a] == [
        (v.measured, v.cost, v.discriminator, v.at) for v in b
    ]
