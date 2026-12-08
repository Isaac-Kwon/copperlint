from __future__ import annotations

from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.acnet_check import AcnetCheck
from copperlint.rules.registry import REGISTRY

RULE = AcnetCheck()
ROLES = {"J1": "connector", "C1": "passive", "R1": "passive", "U1": "ic"}


def board(
    c_x: float = 12.0,
    bias_to: str = "VMID",
    with_bias: bool = True,
    c_value: str = "1u",
    r_value: str = "100k",
):  # noqa: ANN201
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "SIG")], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), "SIG"), PadSpec("2", (1, 0), "AIN")], at=(c_x, 0)),
        PartSpec("U1", [PadSpec("1", (0, 0), "AIN")], at=(14, 0)),
    ]
    if with_bias:
        parts.append(PartSpec("R1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), bias_to)], at=(14, 5)))
    return finish(BoardSpec(parts=parts), values={"C1": c_value, "R1": r_value})


def intent(**kw: Any) -> dict[str, Any]:
    base = {"cap": "C1", "bias_parts": ["R1"], "bias_net": "VMID", "end_pin": "U1.1"}
    return {"ac_couplings": [entry(id="AC1", **{**base, **kw})]}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it if it is not None else intent(), **kw)


def checks(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["check"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("ACNET-CHECK").tier == "SOFT"


def test_complete_network_is_quiet_and_asks_for_the_signal_band() -> None:
    vs, ctx = go(board())
    assert vs == []
    assert any("min_signal_hz_missing" in u.kind for u in ctx.unknowns)


def test_bias_to_the_wrong_net_and_missing_bias() -> None:
    assert checks(go(board(bias_to="GND"))[0]) == ["bias_wrong"]
    assert checks(go(board(with_bias=False))[0]) == ["bias_missing"]


def test_corner_limit_is_strict() -> None:
    # 1 uF with 100 kohm: corner 1.5915 Hz; allowed = f_min / 3
    assert go(board(), intent(min_signal_hz=4.78))[0] == []
    vs, _ = go(board(), intent(min_signal_hz=4.7))
    (v,) = vs
    assert v.extra["check"] == "corner" and v.measured > 1_000_000 and v.limit == 1_000_000
    assert go(board(), intent(min_signal_hz=4.7, corner_ratio=2.0))[0] == []


def test_unparsable_value_is_unknown() -> None:
    vs, ctx = go(board(r_value="pot"), intent(min_signal_hz=20))
    assert vs == [] and any("value" in u.kind for u in ctx.unknowns)


def test_position_limit() -> None:
    assert (
        go(board(c_x=9.0), intent(min_signal_hz=20, max_dist_mm=5.0))[0] == []
    )  # C1 pad 2 at 10, U1 at 14: 4 mm
    assert go(board(c_x=2.0), intent(min_signal_hz=20))[0] == []  # no distance given: not judged
    vs, _ = go(board(c_x=2.0), intent(min_signal_hz=20, max_dist_mm=5.0))
    (v,) = vs
    assert (v.extra["check"], v.limit) == ("position", nm(5)) and v.measured == nm(11)
    vs, _ = go(board(c_x=9.0), intent(min_signal_hz=20, max_dist_mm=3.0))
    assert vs and source(vs[0])["layer"] == "instance"


def test_not_applicable() -> None:
    assert go(board(), {})[1].not_applicable_reason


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
    check_deltas(RULE, static, pl, moves, intent=intent(min_signal_hz=20), facts=facts_of(static, ROLES))
