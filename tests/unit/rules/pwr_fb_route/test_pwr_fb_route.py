from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import nm, run, trk
from switcher_support import intent, regulator, stage

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_fb_route import PwrFbRoute

RULE = PwrFbRoute()


def reg(**kw: Any) -> dict[str, Any]:
    return regulator(feedback_pin="U1.2", divider=["R1"], inductor="L1", output_net="VOUT", **kw)


def board(stub_y: float | None = None, fb_len_to: float = 12.0) -> tuple[Any, Any, Any]:
    spec = stage(None)
    spec.tracks.append(trk(0, 5, 0, fb_len_to, net="FB"))
    if stub_y is not None:
        spec.tracks.append(trk(2, stub_y, 8, stub_y, net="FB"))
    return spec.build()


def kinds(vs: list[Any]) -> list[str]:
    return sorted(v.extra["kind"] for v in vs)


def test_clean_board_is_quiet_and_counted() -> None:
    b = board()
    vs, ctx = run(RULE, b, intent=intent(reg()))
    assert vs == []
    assert RULE.instance_counts(*b, intent(reg()), ctx, vs)[0] >= 1


@pytest.mark.parametrize(("limit", "fires"), [(6.999, True), (7.0, False), (7.001, False)])
def test_length_limit_to_the_micrometre(limit: float, fires: bool) -> None:
    vs, _ = run(RULE, board(), intent=intent(reg(fb_max_length_mm=limit)))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.extra["kind"]) == (nm(7), nm(limit), "length")


@pytest.mark.parametrize(("y", "fires"), [(1.199, True), (1.2, False)])
def test_switch_node_clearance(y: float, fires: bool) -> None:
    vs, _ = run(RULE, board(y), intent=intent(reg()))
    assert (kinds(vs) == ["switch_node"]) is fires
    assert fires or vs == []


def test_trace_under_the_inductor_is_reported_as_under() -> None:
    spec = stage(None)
    spec.tracks.append(trk(0, 5, 0, 12, net="FB"))
    spec.tracks.append(trk(11, -3, 11, 3, net="FB", layer="B.Cu"))
    vs, _ = run(RULE, spec.build(), intent=intent(reg()))
    (v,) = [v for v in vs if v.extra["kind"] == "inductor"]
    assert v.measured == 0 and v.extra["under"] is True


def test_tap_far_from_the_output_capacitors() -> None:
    from routed_path_support import trk as t

    spec = stage(None)
    spec.tracks += [t(0, 5, 0, 12, net="FB"), t(0, 14, 13, 14, net="VOUT"), t(13, 14, 13, 12, net="VOUT")]
    b = spec.build()
    r = (
        reg(output_caps=["C1"])
        if False
        else regulator(feedback_pin="U1.2", divider=["R1"], output_net="VOUT", output_caps=["C1"])
    )
    assert run(RULE, b, intent=intent(r))[0] == []
    vs, _ = run(RULE, b, intent=intent(r), params={"max_tap_distance_mm": 14.0})
    (v,) = vs
    assert (v.extra["kind"], v.measured) == ("tap", nm(15))


def test_unrouted_feedback_is_unknown_not_a_finding() -> None:
    spec = stage(None)
    vs, ctx = run(RULE, spec.build(), intent=intent(reg()))
    assert vs == [] and any("unrouted" in u.kind for u in ctx.unknowns)


def test_not_applicable_without_feedback_data() -> None:
    assert run(RULE, board(), intent={})[1].not_applicable_reason is not None
    assert run(RULE, board(), intent=intent(regulator()))[1].not_applicable_reason is not None
