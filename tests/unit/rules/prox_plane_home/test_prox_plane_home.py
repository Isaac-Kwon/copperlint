from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, move_of, placed, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.prox_plane_home import ProxPlaneHome, home_pads
from copperlint.rules.registry import REGISTRY

RULE = ProxPlaneHome()
UM = 1_000


def ic(ref: str = "U1", at: tuple[int, int] = (0, 0)) -> Part:
    return Part(ref, [("1", 0, 0, "+3V3"), ("2", 0, 0, "GND"), ("3", 0, 0, "SIG")], at=at)


def pull(ref: str, x: int, nets: tuple[str, str] = ("+3V3", "GND")) -> Part:
    return Part(ref, [("1", 0, 0, nets[0]), ("2", 0, 0, nets[1])], at=(x, 0))


def board(parts: Sequence[Part]):  # noqa: ANN201
    static, pl, routing = build(parts)
    roles = {fp.key: {"role": "ic" if fp.ref.startswith("U") else "passive"} for fp in static.footprints}
    return static, pl, routing, simple_facts(static, roles)


def go(b: Any, intent: dict[str, Any] | None = None) -> Any:
    static, pl, routing, facts = b
    return run(RULE, static, pl, routing, facts=facts, intent=intent)


def test_registered() -> None:
    assert REGISTRY.get("PROX-PLANE-HOME").tier == "SOFT"


def test_fires_only_beyond_the_limit() -> None:
    assert go(board([ic(), pull("R1", 10 * MM - UM)]))[0] == []
    assert go(board([ic(), pull("R1", 10 * MM)]))[0] == []
    (v,) = go(board([ic(), pull("R1", 10 * MM + UM)]))[0]
    assert (v.measured, v.limit, v.refs) == (10 * MM + UM, 10 * MM, ("R1", "U1"))
    assert v.discriminator == f"part:{v.ids[0]}"
    assert v.extra["pin"] == "U1.1" and v.cost is not None and v.cost > 0
    (a,) = RULE.fix_actions(v)
    assert a.args == {"ref": "R1", "target_ref": "U1", "target_pin": "1"}


def test_led_and_resistor_between_two_rails_are_both_judged() -> None:
    b = board([ic(), pull("D1", 20 * MM, ("MID", "GND")), pull("R1", 30 * MM, ("+3V3", "MID"))])
    assert [v.refs[0] for v in go(b)[0]] == ["D1", "R1"]
    assert [r for r, *_ in home_pads(b[0], {}, b[3], [False] * 3)] == [1, 2]


def test_part_with_a_signal_to_the_ic_is_not_judged() -> None:
    vs, ctx = go(board([ic(), pull("R1", 40 * MM, ("SIG", "GND"))]))
    assert vs == [] and ctx.not_applicable_reason


def test_a_rail_without_an_ic_is_unknown_not_an_instance() -> None:
    b = board([ic(), pull("R1", 40 * MM, ("+5V", "+12V"))])
    vs, ctx = go(b)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["plane_home"]


def test_decap_with_a_home_and_grouped_parts_are_left_out() -> None:
    static, pl, routing, facts = board([ic(), pull("C1", 40 * MM)])
    cap = next(fp for fp in static.footprints if fp.ref == "C1")
    facts["decap_candidates"] = [
        {
            "component": {"id": cap.key, "ref": "C1"},
            "class": "decap",
            "nets": ["+3V3", "GND"],
            "pins": [{"id": static.footprints[0].key, "ref": "U1", "pad": "1"}],
        }
    ]
    assert run(RULE, static, pl, routing, facts=facts)[0] == []
    group = {"groups": [{"id": "g", "components": ["R1"], "status": "approved"}]}
    assert go(board([ic(), pull("R1", 40 * MM)]), group)[0] == []


MOVE = st.tuples(st.integers(0, 3), st.integers(-40, 40), st.integers(-9, 9), st.sampled_from([0, 1]))


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int]]) -> None:
    static, pl, _, facts = board([ic(), ic("U2", (30 * MM, 0)), pull("R1", 15 * MM), pull("R2", -25 * MM)])
    moves = [move_of(pl, r, x=x * MM, y=y * MM, side=s) for r, x, y, s in seq]
    check_deltas(RULE, static, pl, moves, facts=facts)
    state = prepared(RULE, static, pl, facts=facts)
    total = RULE.shaping_total(state)
    cur = pl
    for mv in moves:
        total += RULE.shaping(state, mv)
        state = RULE.apply(state, mv)
        cur = placed(cur, mv)
    assert abs(total - RULE.shaping_total(prepared(RULE, static, cur, facts=facts))) < 1e-9
