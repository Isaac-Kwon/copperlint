# ruff: noqa: E501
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
    vs, _ = run(RULE, b, intent=intent(r), params={"max_tap_distance_mm": 9.5})
    (v,) = vs
    assert (v.extra["kind"], v.measured) == ("tap", nm(15))


def test_unrouted_feedback_is_unknown_not_a_finding() -> None:
    spec = stage(None)
    vs, ctx = run(RULE, spec.build(), intent=intent(reg()))
    assert vs == [] and any("unrouted" in u.kind for u in ctx.unknowns)


def test_not_applicable_without_feedback_data() -> None:
    assert run(RULE, board(), intent={})[1].not_applicable_reason is not None
    assert run(RULE, board(), intent=intent(regulator()))[1].not_applicable_reason is not None


# ---- fixed-output parts: the feedback pin is tied straight to the output net


def direct_board(tail_y: float = 5.0, with_cap_track: bool = True) -> tuple[Any, Any, Any]:
    """U1 pin 2 on VOUT, a sense trace from it to C1 (10 mm), an unrelated VOUT power track beside the switch node."""
    from routed_path_support import PadSpec, PartSpec

    parts = [
        PartSpec(
            "U1",
            [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)), PadSpec("2", (0, 5), "VOUT", size=(0.4, 0.4))],
            at=(0, 0),
        ),
        PartSpec(
            "L1",
            [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)), PadSpec("2", (3, 0), "VOUT", size=(0.4, 0.4))],
            at=(10, 0),
        ),
        PartSpec("C1", [PadSpec("1", (0, 0), "VOUT", size=(0.4, 0.4))], at=(3, tail_y + 7)),
    ]
    tracks = [
        trk(0, 0, 10, 0, net="SW"),
        trk(0, 5, 0, tail_y + 7, net="VOUT"),
        trk(0, tail_y + 7, 3, tail_y + 7, net="VOUT"),
    ]
    if with_cap_track:
        # power path of the output net near the switch node, not part of the sense trace
        tracks.append(trk(13, 0, 13, 6, net="VOUT"))
        tracks.append(trk(13, 6, 3, 6, net="VOUT"))
    from routed_path_support import BoardSpec as B

    return B(parts=parts, tracks=tracks).build()


def direct_reg(**kw: Any) -> dict[str, Any]:
    return regulator(feedback_pin="U1.2", inductor="L1", output_net="VOUT", output_caps=["C1"], **kw)


def test_fixed_output_sense_trace_is_judged_by_tap_length_not_divider_length() -> None:
    b = direct_board(tail_y=5.0)
    vs, ctx = run(RULE, b, intent=intent(direct_reg()))
    assert vs == [] and not ctx.not_applicable_reason
    assert RULE.instance_counts(*b, intent(direct_reg()), ctx, vs)[0] >= 1
    # the sense trace is 7 + 3 mm long
    vs, _ = run(RULE, b, intent=intent(direct_reg()), params={"max_tap_distance_mm": 9.5})
    (v,) = vs
    assert (v.extra["kind"], v.extra["direct"], v.measured) == ("tap", True, nm(10))


def test_fixed_output_ignores_the_power_path_of_the_output_net() -> None:
    # the VOUT power track at x = 13 runs 0.0 mm from the inductor body and near the switch node; the sense
    # trace itself is 3+ mm away from both, so nothing fires
    vs, _ = run(RULE, direct_board(), intent=intent(direct_reg()))
    assert vs == []


def test_fixed_output_sense_trace_near_the_switch_node_fires() -> None:
    from routed_path_support import BoardSpec, PadSpec, PartSpec

    parts = [
        PartSpec(
            "U1",
            [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)), PadSpec("2", (0, 5), "VOUT", size=(0.4, 0.4))],
            at=(0, 0),
        ),
        PartSpec("C1", [PadSpec("1", (0, 0), "VOUT", size=(0.4, 0.4))], at=(8, 0.9)),
    ]
    tracks = [trk(0, 0, 10, 0, net="SW"), trk(0, 5, 8, 5, net="VOUT"), trk(8, 5, 8, 0.9, net="VOUT")]
    vs, _ = run(
        RULE,
        BoardSpec(parts=parts, tracks=tracks).build(),
        intent=intent(regulator(feedback_pin="U1.2", output_net="VOUT", output_caps=["C1"])),
    )
    assert kinds(vs) == ["switch_node"] and vs[0].measured < nm(1.0)


def test_fixed_output_without_output_caps_is_unknown_not_a_finding() -> None:
    vs, ctx = run(RULE, direct_board(), intent=intent(regulator(feedback_pin="U1.2", output_net="VOUT")))
    assert vs == [] and any("no_output_caps" in u.kind for u in ctx.unknowns)
