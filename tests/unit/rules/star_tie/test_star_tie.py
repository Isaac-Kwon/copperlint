from __future__ import annotations

from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.star_tie import StarTie
from copperlint.rules.registry import REGISTRY

RULE = StarTie()
ROLES = {"U1": "ic", "FB1": "inductor", "R0": "passive", "C1": "passive", "J1": "connector"}


def board(fb_x: float | None = 12.0, second: bool = False, cap: bool = True):  # noqa: ANN201
    parts = [PartSpec("U1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(10, 10))]
    if fb_x is not None:
        parts.append(
            PartSpec("FB1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(fb_x, 10))
        )
    if second:
        parts.append(
            PartSpec("R0", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(30, 10))
        )
    if cap:
        parts.append(
            PartSpec("C1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(40, 10))
        )
    return finish(BoardSpec(parts=parts))


def intent(
    kind: str | None = "ferrite", parts: list[str] | None = None, star: str | None = "U1.1", **more: Any
):  # noqa: ANN201
    bridge: dict[str, Any] = {"parts": ["FB1"] if parts is None else parts}
    if kind:
        bridge["kind"] = kind
    gd = entry(
        id="GD1",
        domains=[
            {"name": "analog", "role": "analog", "nets": ["AGND"]},
            {"name": "digital", "nets": ["DGND"]},
        ],
        bridge=bridge,
        **({"star_point": star} if star else {}),
    )
    return {"ground_domains": [gd], **more}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it if it is not None else intent(), **kw)


def problems(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["problem"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("STAR-TIE").tier == "SOFT"


def test_one_declared_tie_near_the_star_point_is_clean_and_a_capacitor_is_not_a_tie() -> None:
    assert go(board())[0] == []


def test_a_second_tie_is_one_finding_and_names_both() -> None:
    vs, _ = go(board(second=True))
    assert problems(vs) == ["far", "multiple"]  # R0 also sits 20 mm from the star point
    (v,) = [v for v in vs if v.extra["problem"] == "multiple"]
    assert (v.measured, v.limit, v.cost) == (2, 1, 1.0)
    assert v.refs == ("FB1", "R0")


def test_no_tie_when_one_is_declared() -> None:
    (v,) = go(board(fb_x=None))[0]
    assert v.extra["problem"] == "missing" and v.measured == 0


def test_declared_none_with_a_tie_present() -> None:
    (v,) = go(board(), intent(kind="none", parts=[]))[0]
    assert v.extra["problem"] == "declared_none"


def test_no_bridge_declared_and_no_tie_is_quiet() -> None:
    it = intent(kind=None, parts=[])
    assert go(board(fb_x=None), it)[0] == []


def test_wrong_kind_of_declared_part() -> None:
    (v,) = go(board(), intent(kind="zero_ohm"))[0]
    assert v.extra["problem"] == "kind" and v.refs == ("FB1",)


@pytest.mark.parametrize(("extra", "fires"), [(0, False), (1, True)])
def test_distance_limit_is_strict_to_the_nanometre(extra: int, fires: bool) -> None:
    b = board(fb_x=15.0 + extra / 1_000_000)  # FB1 pad 1 is exactly 5 mm (+ extra nm) from U1 pad 1
    vs, _ = go(b)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.extra["problem"]) == (nm(5) + 1, nm(5), "far")


def test_instance_limit_on_the_entry() -> None:
    lim = entry(
        id="L1", rule="STAR-TIE", param="max_tie_dist_mm", value=1.0, on={"group": "ground_domains/GD1"}
    )
    vs, _ = go(board(), intent(limits=[lim]))
    assert problems(vs) == ["far"] and source(vs[0])["entry"] == "limits/L1"
    assert go(board(), params={"max_tie_dist_mm": 1.0})[0] != []


def test_not_applicable_without_an_entry_or_with_one_domain_net() -> None:
    assert go(board(), {})[1].not_applicable_reason
    one = {
        "ground_domains": [
            entry(id="G", domains=[{"name": "a", "nets": ["AGND"]}, {"name": "b", "nets": ["NOPE"]}])
        ]
    }
    assert go(board(), one)[1].not_applicable_reason


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(0, 40),
    st.integers(0, 40),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board(second=True)
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent(), facts=facts_of(static, ROLES))
