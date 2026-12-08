from __future__ import annotations

from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_input_chain import MsInputChain
from copperlint.rules.registry import REGISTRY

RULE = MsInputChain()
ROLES = {"J1": "connector", "R1": "passive", "C1": "passive", "U1": "ic"}
KINDS = {"GND": "ground"}


def board(r_x: float = 5.0, c_x: float = 8.0, u_x: float = 11.0):  # noqa: ANN201
    return finish(
        BoardSpec(
            parts=[
                PartSpec("J1", [PadSpec("1", (0, 0), "IN"), PadSpec("2", (0, 2), "GND")], at=(0, 0)),
                PartSpec("R1", [PadSpec("1", (0, 0), "IN"), PadSpec("2", (1, 0), "N2")], at=(r_x, 0)),
                PartSpec("C1", [PadSpec("1", (0, 0), "N2"), PadSpec("2", (0, 1), "GND")], at=(c_x, 0)),
                PartSpec("U1", [PadSpec("1", (0, 0), "N2")], at=(u_x, 0)),
            ]
        )
    )


def intent(**kw: Any) -> dict[str, Any]:
    return {
        "analog_channels": [
            entry(
                id="CH1",
                stages=[
                    {"role": "connector", "parts": ["J1"]},
                    {"role": "series_r", "parts": ["R1"]},
                    {"role": "filter", "parts": ["C1"]},
                    {"role": "converter", "pin": "U1.1"},
                ],
                **kw,
            )
        ]
    }


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES, KINDS), intent=it if it is not None else intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("MS-INPUT-CHAIN").tier == "SOFT"


def test_compact_ordered_chain_is_clean() -> None:
    assert go(board())[0] == []


def test_stage_distance_limit_to_the_nanometre() -> None:
    # R1 pad 2 at 6, J1 pad 1 at 0 ... nearest signal pads: J1.1 (0) to R1.1 (r_x)
    it = intent(max_stage_mm=15.0)
    assert go(board(r_x=15.0, c_x=18.0, u_x=21.0), it)[0] == []
    (v,) = go(board(r_x=15.000001, c_x=18.0, u_x=21.0), it)[0]
    assert (v.extra["check"], v.measured, v.limit) == ("distance", nm(15.000001), nm(15))


def test_stage_gap_is_not_judged_without_the_owners_number() -> None:
    assert go(board(r_x=40.0, c_x=43.0, u_x=46.0))[0] == []


def test_filter_near_the_converter_uses_the_tighter_limit() -> None:
    vs, _ = go(board(c_x=8.0, u_x=13.5))
    assert [(v.extra["check"], v.extra["from"]) for v in vs] == [("distance", "filter")]
    assert vs[0].limit == nm(5)
    assert go(board(c_x=8.0, u_x=13.5), intent(max_filter_mm=5.5))[0] == []


def test_stage_nearer_the_connector_than_the_previous_one_is_an_order_finding() -> None:
    # C1 (filter) next to the connector, R1 (series_r) beyond it
    vs, _ = go(board(r_x=10.0, c_x=2.0, u_x=12.0))
    orders = [v for v in vs if v.extra["check"] == "order"]
    assert len(orders) == 1
    assert orders[0].extra["from"] == "series_r" and orders[0].extra["to"] == "filter"
    assert orders[0].measured == nm(8) - nm(1.0)


def test_per_entry_limit_comes_from_the_entry() -> None:
    vs, _ = go(board(r_x=8.0, c_x=10.0, u_x=12.0), intent(max_stage_mm=5.0))
    assert vs and source(vs[0])["layer"] == "instance"


def test_not_applicable_without_entry_and_unknown_part() -> None:
    assert go(board(), {})[1].not_applicable_reason
    bad = intent()
    bad["analog_channels"][0]["stages"][1]["parts"] = ["R99"]
    vs, ctx = go(board(), bad)
    assert vs == [] and ctx.unknowns


def test_translation_invariance() -> None:
    from perturb import translate

    b = board(r_x=20.0)
    base = [(v.measured, v.discriminator) for v in go(b)[0]]
    assert base
    assert [(v.measured, v.discriminator) for v in go(translate(b))[0]] == base


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(0, 30),
    st.integers(0, 30),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board()
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent(), facts=facts_of(static, ROLES, KINDS))
