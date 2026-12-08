# ruff: noqa: E501
from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from routed_board_builder import rect
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ref_stress import RefStress
from copperlint.rules.registry import REGISTRY

RULE = RefStress()
ROLES = {"UR": "ic", "H1": "mechanical", "J1": "connector", "Q1": "ic"}


def board(ur_at: tuple[float, float] = (20.0, 20.0), hole_at: tuple[float, float] = (30.0, 20.0)):  # noqa: ANN201
    """Reference UR (one pad), a mounting hole H1, a connector J1 and a heat source Q1 on a 0..100 mm board."""
    spec = BoardSpec(
        parts=[
            PartSpec("UR", [PadSpec("1", (0, 0), "VREF")], at=ur_at),
            PartSpec("H1", [PadSpec("1", (0, 0), None)], at=hole_at),
            PartSpec("J1", [PadSpec("1", (0, 0), "X")], at=(20.0, 50.0)),
            PartSpec("Q1", [PadSpec("1", (0, 0), "Y")], at=(40.0, 20.0)),
        ],
        outline=rect(0, 0, 100, 100),
    )
    static, pl, routing = finish(spec)
    fps = tuple(
        dataclasses.replace(f, lib_id="MountingHole:MountingHole_3.2mm") if f.ref == "H1" else f
        for f in static.footprints
    )
    return dataclasses.replace(static, footprints=fps), pl, routing


def intent(**kw: Any) -> dict[str, Any]:
    return {"references": [entry(id="R1", part="UR", output_pin="UR.1", load_pins=["UR.1"], **kw)]}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it if it is not None else intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("REF-STRESS").tier == "SOFT"


def test_no_distance_is_not_judged_and_asks_for_a_manual_review() -> None:
    vs, ctx = go(board())
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["REF-STRESS:manual"]
    assert ctx.not_applicable_reason is None


def test_not_applicable_without_a_reference_entry() -> None:
    assert go(board(), {})[1].not_applicable_reason


def test_internal_reference_entries_are_not_judged() -> None:
    it = intent(internal=True, min_hole_mm=50.0)
    vs, ctx = go(board(), it)
    assert vs == [] and ctx.not_applicable_reason


@pytest.mark.parametrize(("extra", "fires"), [(0, False), (-1, True)])
def test_hole_distance_is_strict_to_the_nanometre(extra: int, fires: bool) -> None:
    vs, _ = go(board(hole_at=(30.0 + extra / 1_000_000, 20.0)), intent(min_hole_mm=10.0))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (nm(10) - 1, nm(10), "mm")
        assert v.refs == ("UR", "H1") and v.extra["check"] == "min_hole_mm"


def test_edge_minimum_and_maximum() -> None:
    assert go(board(), intent(min_edge_mm=20.0))[0] == []
    (v,) = go(board(), intent(min_edge_mm=20.001))[0]
    assert (v.measured, v.extra["other"]) == (nm(20), "board edge")
    assert go(board(), intent(max_edge_mm=20.0))[0] == []
    (v,) = go(board(), intent(max_edge_mm=19.999))[0]
    assert (v.measured, v.limit, v.extra["check"]) == (nm(20), nm(19.999), "max_edge_mm")


def test_connector_and_heat_source() -> None:
    (v,) = go(board(), intent(min_connector_mm=40.0))[0]
    assert (v.measured, v.refs) == (nm(30), ("UR", "J1"))
    it = intent(min_heat_mm=25.0, heat_sources=["Q1"])
    (v,) = go(board(), it)[0]
    assert (v.measured, v.refs) == (nm(20), ("UR", "Q1"))


def test_heat_distance_without_sources_is_an_unknown() -> None:
    vs, ctx = go(board(), intent(min_heat_mm=25.0))
    assert vs == [] and "REF-STRESS:no_target" in {u.kind for u in ctx.unknowns}


def test_limit_on_the_entry_through_the_limits_section() -> None:
    lim = entry(id="L1", rule="REF-STRESS", param="min_hole_mm", value=10.1, on={"group": "references/R1"})
    vs, _ = go(board(), {**intent(), "limits": [lim]})
    assert len(vs) == 1 and source(vs[0])["layer"] == "instance"


def test_no_default_distance() -> None:
    assert all(p.default == 0.0 and "no default" in p.source for p in RULE.params.values())


def test_translation_invariance() -> None:
    from perturb import translate

    b = board()
    it = intent(min_hole_mm=10.5, min_connector_mm=40.0)
    base = [(v.measured, v.discriminator) for v in go(b, it)[0]]
    assert len(base) == 2
    assert [(v.measured, v.discriminator) for v in go(translate(b), it)[0]] == base


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(-5, 110),
    st.integers(-5, 110),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board()
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    it = intent(
        min_edge_mm=15.0, min_hole_mm=12.0, min_connector_mm=35.0, min_heat_mm=22.0, heat_sources=["Q1"]
    )
    check_deltas(RULE, static, pl, moves, intent=it, facts=facts_of(static, ROLES))


def test_instance_counts() -> None:
    b = board()
    it = intent(min_hole_mm=10.5, min_connector_mm=10.0)
    vs, ctx = go(b, it)
    static, pl, routing = b
    assert RULE.instance_counts(static, pl, routing, it, ctx, vs) == (2, 1)
