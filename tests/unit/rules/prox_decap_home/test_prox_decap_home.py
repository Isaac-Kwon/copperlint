from __future__ import annotations

import dataclasses
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from mixed_support import BoardSpec, PadSpec, PartSpec, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic
from copperlint.rules.builtin._decap_home import derive_homes
from copperlint.rules.builtin.prox_decap_home import ProxDecapHome
from copperlint.rules.registry import REGISTRY

RULE = ProxDecapHome()
KINDS = {"GND": "ground", "+3V3": "power", "+5V": "power"}
ROLES = {"U1": "ic", "U2": "ic", "C1": "passive", "C2": "passive"}
NETLIST = {"homes": "netlist"}


def board(cap_x: float = 3.0, two_ics: bool = False, u2_x: float = 40.0, value: str = "100n", sheets=None):  # noqa: ANN001, ANN201
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(cap_x, 0)),
    ]
    if two_ics:
        parts.append(
            PartSpec("U2", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(u2_x, 0))
        )
    static, pl, routing = finish(BoardSpec(parts=parts), values={"C1": value})
    if sheets:
        fps = tuple(
            dataclasses.replace(fp, symbol_path=f"/{sheets[fp.ref]}/{i:04d}")
            for i, fp in enumerate(static.footprints)
        )
        static = BoardStatic(footprints=fps, nets=static.nets, stackup=static.stackup)
    return static, pl, routing


def facts(b, klass: str = "decap"):  # noqa: ANN001, ANN201
    static = b[0]
    f = facts_of(static, ROLES, KINDS)
    pins = [
        {"id": fp.key, "ref": fp.ref, "pad": "1"}
        for fp in static.footprints
        if fp.ref.startswith("U") and any(p.net == "+3V3" for p in fp.pads)
    ]
    cap = next(fp for fp in static.footprints if fp.ref == "C1")
    f["decap_candidates"] = [
        {"component": {"id": cap.key, "ref": "C1"}, "class": klass, "nets": ["+3V3", "GND"], "pins": pins}
    ]
    return f


def go(b, intent=None, params=None, klass="decap"):  # noqa: ANN001, ANN201
    return run(RULE, b, facts=facts(b, klass), intent=intent or {}, params=params)


def entry(target: dict[str, str] | None = None) -> dict[str, Any]:
    e: dict[str, Any] = {"id": "d1", "rule": "PROX-DECAP", "component": "C1", "status": "approved"}
    if target is not None:
        e["target"] = target
    return {"proximity_rules": [e]}


def test_registered() -> None:
    assert REGISTRY.get("PROX-DECAP-HOME").tier == "SOFT"


def test_off_until_a_home_is_known() -> None:
    vs, ctx = go(board(cap_x=20.0))
    assert vs == [] and ctx.not_applicable_reason


def test_netlist_mode_limit_is_exclusive_at_the_reach() -> None:
    assert go(board(cap_x=6.0), params=NETLIST)[0] == []
    (v,) = go(board(cap_x=6.000001), params=NETLIST)[0]
    assert (v.measured, v.limit, v.nets, v.refs) == (nm(6.000001), nm(6), ("+3V3",), ("C1", "U1"))
    assert v.extra["source"] == "sole_ic" and v.pins == ("C1.1", "U1.1")
    assert v.cost is not None and v.cost > 0


def test_declared_home_without_netlist_mode() -> None:
    b = board(cap_x=20.0, two_ics=True)
    vs, _ = go(b, intent=entry({"ref": "U1"}))
    assert [v.extra["source"] for v in vs] == ["declared"] and vs[0].refs == ("C1", "U1")
    # the declared IC wins over a nearer IC of the rail
    vs, _ = go(board(cap_x=38.0, two_ics=True), intent=entry({"ref": "U1"}))
    assert [v.refs for v in vs] == [("C1", "U1")]


def test_declared_pin_target_and_bad_target() -> None:
    vs, _ = go(board(cap_x=20.0), intent=entry({"ref": "U1", "pin": "1"}))
    assert vs[0].pins[1] == "U1.1"
    vs, ctx = go(board(cap_x=20.0), intent=entry({"ref": "U1", "pin": "9"}))
    assert vs == [] and ctx.unknowns and ctx.not_applicable_reason


def test_proposed_entry_is_ignored() -> None:
    i = entry({"ref": "U1"})
    i["proximity_rules"][0]["status"] = "proposed"
    assert go(board(cap_x=20.0), intent=i)[1].not_applicable_reason


def test_rail_with_two_ics_is_ambiguous_not_guessed() -> None:
    vs, ctx = go(board(cap_x=20.0, two_ics=True), params=NETLIST)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["decap_home_ambiguous"]


def test_sheet_decides_between_two_ics() -> None:
    sheets = {"U1": "aaaa", "C1": "aaaa", "U2": "bbbb"}
    vs, _ = go(board(cap_x=20.0, two_ics=True, sheets=sheets), params=NETLIST)
    assert [(v.refs, v.extra["source"]) for v in vs] == [(("C1", "U1"), "sheet")]
    same = {"U1": "aaaa", "C1": "aaaa", "U2": "aaaa"}
    assert go(board(cap_x=20.0, two_ics=True, sheets=same), params=NETLIST)[0] == []


def test_cap_beside_another_ic_of_the_rail_is_not_displaced() -> None:
    sheets = {"U1": "aaaa", "C1": "aaaa", "U2": "bbbb"}
    b = board(cap_x=39.0, two_ics=True, sheets=sheets)  # next to U2, far from its sheet's U1
    assert go(b, params=NETLIST)[0] == []


def test_bulk_class_is_not_judged() -> None:
    vs, ctx = go(board(cap_x=20.0), params=NETLIST, klass="bulk")
    assert vs == [] and ctx.not_applicable_reason


def test_per_instance_limit_from_the_intent() -> None:
    i = {
        "limits": [
            {
                "id": "L1",
                "rule": "PROX-DECAP-HOME",
                "param": "max_distance_mm",
                "value": 2.0,
                "on": {"part": "C1"},
                "provenance": {"by": "human"},
                "status": "approved",
            }
        ]
    }
    (v,) = go(board(cap_x=3.0), intent=i, params=NETLIST)[0]
    assert v.limit == nm(2) and v.limit_ref is not None and v.limit_ref.entry == "limits/L1"


def test_homes_helper_is_deterministic_and_pure() -> None:
    b = board(cap_x=3.0)
    f = facts(b)
    a = derive_homes(b[0], {}, f, netlist=True)
    assert a == derive_homes(b[0], {}, f, netlist=True)
    assert derive_homes(b[0], {}, f, netlist=False)[0] == []


def test_translation_changes_nothing() -> None:
    static, pl, routing = board(cap_x=20.0)
    moved = dataclasses.replace(pl, x=pl.x + 7_000_000, y=pl.y - 3_000_000)
    a = go((static, pl, routing), params=NETLIST)[0]
    c = go((static, moved, routing), params=NETLIST)[0]
    assert [(v.measured, v.cost, v.discriminator) for v in a] == [
        (v.measured, v.cost, v.discriminator) for v in c
    ]


def test_fix_action_places_next_to_the_ic_pin() -> None:
    (v,) = go(board(cap_x=20.0), params=NETLIST)[0]
    (a, *_) = RULE.fix_actions(v)
    assert a.tool == "place_adjacent" and a.args == {"ref": "C1", "target_ref": "U1", "target_pin": "1"}
    assert "C1" in RULE.hint(v)


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(0, 45),
    st.integers(0, 10),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    sheets = {"U1": "aaaa", "C1": "aaaa", "U2": "bbbb"}
    b = board(cap_x=20.0, two_ics=True, sheets=sheets)
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, facts=facts(b))


def test_unlabelled_supply_pin_of_a_second_ic_makes_the_rail_ambiguous() -> None:
    b = board(cap_x=20.0, two_ics=True)
    f = facts(b)
    f["decap_candidates"][0]["pins"] = f["decap_candidates"][0]["pins"][:1]  # U2's pin has no metadata
    vs, ctx = run(RULE, b, facts=f, params=NETLIST)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["decap_home_ambiguous"]


def test_distance_is_to_any_pad_of_the_ic_on_the_rail() -> None:
    b = board(cap_x=20.0)
    f = facts(b)
    f["decap_candidates"][0]["pins"] = []  # no pin labelled power input: the class is not a decoupling one
    assert run(RULE, b, facts=f, params=NETLIST)[1].not_applicable_reason


def test_cap_beside_the_series_part_of_a_rail_filter_is_not_displaced() -> None:
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(20, 0)),
        PartSpec("FB1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "+5V")], at=(21, 0)),
    ]
    b = finish(BoardSpec(parts=parts), values={"C1": "100n"})
    assert go(b, params=NETLIST)[0] == []
    moved = finish(BoardSpec(parts=[*parts[:2], PartSpec("FB1", parts[2].pads, at=(40, 0))]))
    assert len(go(moved, params=NETLIST)[0]) == 1


def test_session_rows_name_the_netlist_home_of_a_displaced_capacitor() -> None:
    from types import SimpleNamespace

    from copperlint.daemon.board import BoardSession

    b = board(cap_x=20.0, two_ics=True, sheets={"U1": "aaaa", "C1": "aaaa", "U2": "bbbb"})
    static = b[0]
    key = {fp.ref: fp.key for fp in static.footprints}
    fake = SimpleNamespace(_static=static, _intent_doc={}, _facts=facts(b))
    # the layout says C1 was never near U1 (no home known); it now sits beside U2 and serves it by distance
    rows = [{"cap": "C1", "cap_id": key["C1"], "ic": "U2", "ic_id": key["U2"]}]
    BoardSession._add_netlist_homes(fake, rows)  # type: ignore[arg-type]
    assert rows[0]["netlist_ic"] == "U1" and rows[0]["netlist_source"] == "sheet"
    assert rows[0]["home_ic"] == "U1"
    rows = [{"cap": "C1", "cap_id": key["C1"], "ic": "U1", "ic_id": key["U1"]}]
    BoardSession._add_netlist_homes(fake, rows)  # type: ignore[arg-type]
    assert "home_ic" not in rows[0] and rows[0]["netlist_ic"] == "U1"
