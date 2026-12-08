# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk, via
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ref_topo import RefTopo
from copperlint.rules.registry import REGISTRY

RULE = RefTopo()
ROLES = {"UR": "ic", "U1": "ic", "U3": "ic", "C1": "passive", "C2": "passive"}


def board(c1_x: float = 3.0, c2_x: float = 32.0, foreign: bool = False, vias: bool = False):  # noqa: ANN201
    """Reference UR.1 (VREF) at the origin with C1 on it; converter U1.1 at x = 30 with C2 at its pin."""
    parts = [
        PartSpec("UR", [PadSpec("1", (0, 0), "VREF"), PadSpec("2", (0, 2), "GND")], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), "VREF"), PadSpec("2", (0, 1), "GND")], at=(c1_x, 0)),
        PartSpec("U1", [PadSpec("1", (0, 0), "VREF"), PadSpec("2", (0, 2), "GND")], at=(30, 0)),
        PartSpec("C2", [PadSpec("1", (0, 0), "VREF"), PadSpec("2", (0, 1), "GND")], at=(c2_x, 0)),
    ]
    if foreign:
        parts.append(PartSpec("U3", [PadSpec("1", (0, 0), "VREF")], at=(15, 10)))
    tracks = []
    vs = []
    if vias:
        tracks = [
            trk(c2_x, 0, c2_x - 1, 0, net="VREF"),
            trk(c2_x - 1, 0, c2_x - 2, 0, net="VREF", layer="B.Cu"),
            trk(c2_x - 2, 0, 30, 0, net="VREF"),
        ]
        vs = [via(c2_x - 1, 0, net="VREF"), via(c2_x - 2, 0, net="VREF")]
    spec = BoardSpec(parts=parts, tracks=tracks, vias=vs)
    return finish(spec)


def intent(**more: Any) -> dict[str, Any]:
    ref = entry(id="R1", part="UR", output_pin="UR.1", ground_pin="UR.2", load_pins=["U1.1"])
    return {"references": [ref], **more}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it if it is not None else intent(), **kw)


def probs(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["problem"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("REF-TOPO").tier == "SOFT"


def test_caps_at_their_pins_are_clean() -> None:
    assert go(board())[0] == []


@pytest.mark.parametrize(("extra", "fires"), [(0, False), (1, True)])
def test_output_cap_limit_is_strict_to_the_nanometre(extra: int, fires: bool) -> None:
    vs, _ = go(board(c1_x=5.0 + extra / 1_000_000))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.extra["problem"]) == (nm(5) + 1, nm(5), "out_cap")
        assert v.refs == ("C1", "UR")


@pytest.mark.parametrize(("extra", "fires"), [(0, False), (1, True)])
def test_load_cap_limit_is_strict_to_the_nanometre(extra: int, fires: bool) -> None:
    vs, _ = go(board(c2_x=32.54 + extra / 1_000_000))
    assert bool(vs) is fires
    if fires:
        assert (vs[0].limit, vs[0].extra["problem"]) == (nm(2.54), "load_cap")


def test_instance_limits_on_a_pin_and_the_entry() -> None:
    lim = entry(id="L1", rule="REF-TOPO", param="max_load_cap_mm", value=1.0, on={"pin": "U1.1"})
    vs, _ = go(board(), intent(limits=[lim]))
    assert probs(vs) == ["load_cap"] and source(vs[0])["entry"] == "limits/L1"
    lim2 = entry(id="L2", rule="REF-TOPO", param="max_out_cap_mm", value=1.0, on={"group": "references/R1"})
    assert probs(go(board(), intent(limits=[lim2]))[0]) == ["out_cap"]


def test_an_undeclared_active_pad_on_the_reference_net_is_a_branch() -> None:
    (v,) = go(board(foreign=True))[0]
    assert v.extra["problem"] == "foreign_load" and v.pins == ("U3.1",)
    ex = entry(id="L3", rule="REF-TOPO", param="exempt", value=True, on={"part": "U3"})
    assert go(board(foreign=True), intent(limits=[ex]))[0] == []


def test_vias_between_cap_and_pin() -> None:
    (v,) = go(board(vias=True))[0]
    assert (v.extra["problem"], v.measured, v.limit) == ("via_between", 2, 0)
    lim = entry(id="L4", rule="REF-TOPO", param="max_vias_between", value=2, on={"pin": "U1.1"})
    assert go(board(vias=True), intent(limits=[lim]))[0] == []


def test_a_missing_capacitor_is_an_unknown() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("UR", [PadSpec("1", (0, 0), "VREF")], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "VREF")], at=(30, 0)),
        ]
    )
    vs, ctx = go(finish(spec))
    assert vs == [] and "REF-TOPO:no_cap" in {u.kind for u in ctx.unknowns}


def test_not_applicable_without_a_reference() -> None:
    assert go(board(), {})[1].not_applicable_reason


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(-5, 40),
    st.integers(-5, 10),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board()
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent(), facts=facts_of(static, ROLES))


def test_static_findings_are_counted_as_instances() -> None:
    for kw in ({"foreign": True}, {"vias": True}, {"foreign": True, "vias": True}):
        b = board(**kw)
        vs, ctx = go(b)
        checked, fired = RULE.instance_counts(*b, intent(), ctx, vs)
        assert 0 < len(vs) == fired <= checked, kw


# --------------------------------------------------------------------------- internal reference


def internal_board(cap_x: float = 1.0, load_cap_x: float = 11.0):  # noqa: ANN201
    """Converter U1 with its reference output pin 1 (cap C1) and a separate reference input pin 2 (cap C2)."""
    spec = BoardSpec(
        parts=[
            PartSpec(
                "U1",
                [
                    PadSpec("1", (0, 0), "VREFOUT"),
                    PadSpec("2", (10, 0), "VREFOUT"),
                    PadSpec("3", (5, 5), "GND"),
                ],
                at=(0, 0),
            ),
            PartSpec("C1", [PadSpec("1", (0, 0), "VREFOUT"), PadSpec("2", (0, 1), "GND")], at=(cap_x, 0)),
            PartSpec(
                "C2", [PadSpec("1", (0, 0), "VREFOUT"), PadSpec("2", (0, 1), "GND")], at=(load_cap_x, 0)
            ),
        ]
    )
    return finish(spec)


def internal_intent(load_pins: list[str], **more: Any) -> dict[str, Any]:
    return {
        "references": [
            entry(id="RI", part="U1", internal=True, output_pin="U1.1", load_pins=load_pins, **more)
        ]
    }


def test_internal_output_cap_uses_its_own_limit() -> None:
    b = internal_board(cap_x=2.54 + 1e-6)
    vs, _ = go(b, internal_intent(["U1.1"]))
    (v,) = vs
    assert (v.extra["problem"], v.limit, v.refs[0]) == ("out_cap", nm(2.54), "C1")
    # the same distance is fine for an external reference (5 mm output limit)
    ext = {"references": [entry(id="RI", part="U1", output_pin="U1.1", load_pins=["U1.2"], caps=["C1"])]}
    assert [v.extra["problem"] for v in go(b, ext)[0]] == [
        "load_cap"
    ]  # only the 2.54 mm load term, not the output


def test_internal_output_and_load_terms_are_kept_apart() -> None:
    b = internal_board(cap_x=3.0, load_cap_x=14.0)
    vs, _ = go(b, internal_intent(["U1.1", "U1.2"]))
    assert probs(vs) == ["load_cap", "out_cap"]
    by = {v.extra["problem"]: v for v in vs}
    assert by["out_cap"].limit == nm(2.54) and by["load_cap"].limit == nm(2.54)


def test_internal_load_that_is_the_output_is_judged_once() -> None:
    b = internal_board(cap_x=3.0)
    vs, _ = go(b, internal_intent(["U1.1"]))
    assert probs(vs) == ["out_cap"]


def test_internal_converter_pads_are_not_foreign_loads() -> None:
    b = internal_board(cap_x=1.0, load_cap_x=11.0)
    assert go(b, internal_intent(["U1.1"]))[0] == []


def test_internal_via_check_covers_the_output_pin() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "VREFOUT"), PadSpec("3", (5, 5), "GND")], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "VREFOUT"), PadSpec("2", (0, 1), "GND")], at=(8, 0)),
        ],
        tracks=[
            trk(8, 0, 6, 0, net="VREFOUT"),
            trk(6, 0, 4, 0, net="VREFOUT", layer="B.Cu"),
            trk(4, 0, 0, 0, net="VREFOUT"),
        ],
        vias=[via(6, 0, net="VREFOUT"), via(4, 0, net="VREFOUT")],
    )
    vs, _ = go(finish(spec), internal_intent(["U1.1"]))
    assert [(v.extra["problem"], v.measured) for v in vs if v.extra["problem"] == "via_between"] == [
        ("via_between", 2)
    ]


def test_internal_flag_changes_the_report_only_for_internal_entries() -> None:
    b = board()
    assert go(b, {"references": [entry(id="R1", part="UR", output_pin="UR.1", load_pins=["U1.1"])]})[0] == []
