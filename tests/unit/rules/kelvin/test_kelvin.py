from __future__ import annotations

import dataclasses
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from routed_path_support import BoardSpec, BoardTuple, PadSpec, PartSpec, facts_of, nm, poly, run, trk, zone

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Track
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Move, RuleContext, Violation
from copperlint.rules.builtin.kelvin import Kelvin, parse_ohms
from copperlint.rules.registry import REGISTRY

RULE = Kelvin()
ROOT = Path(__file__).resolve().parents[4]
ROLES = {"U1": "ic", "U2": "ic", "J1": "connector", "J2": "connector", "R1": "passive", "L1": "passive"}
Xf = Callable[[float, float], tuple[float, float]]


def ident(x: float, y: float) -> tuple[float, float]:
    return (x, y)


def finish(
    spec: BoardSpec, value: str = "10m", pintypes: dict[str, str] | None = None, shunt: str = "R1"
) -> BoardTuple:
    """Build, then give the shunt its value and the named pins (``REF.pad``) their pin types."""
    static, pl, routing = spec.build()
    fps = []
    for fp in static.footprints:
        pads = tuple(
            dataclasses.replace(p, pintype=(pintypes or {}).get(f"{fp.ref}.{p.number}", p.pintype))
            for p in fp.pads
        )
        fields = (("Value", value),) if fp.ref == shunt else fp.fields
        fps.append(dataclasses.replace(fp, pads=pads, fields=fields))
    return dataclasses.replace(static, footprints=tuple(fps)), pl, routing


def shunt_spec(tee: float | None = None, f: Xf = ident, net: str = "VIN", out: str = "VOUT") -> BoardSpec:
    """A 10 mOhm shunt R1 at (10, 0), pad 1 on ``net`` (edge at x = 9.7), fed from J1 by a 2 mm track.

    The sense pin U1.1 reaches the pad directly (``tee`` None) or tees onto the track ``tee`` mm before the
    pad edge."""
    xj = 10.0 if tee is None else 9.7 - tee

    def at(x: float, y: float) -> tuple[float, float]:
        return f(x, y)

    def part(ref: str, x: float, y: float, pads: list[tuple[str, str, float, float, float]]) -> PartSpec:
        ox, oy = at(x, y)
        return PartSpec(
            ref,
            [
                PadSpec(n, (at(x + dx, y + dy)[0] - ox, at(x + dx, y + dy)[1] - oy), nt, size=(s, s))
                for n, nt, dx, dy, s in pads
            ],
            at=(ox, oy),
        )

    def t(x0: float, y0: float, x1: float, y1: float, nt: str, w: float) -> Track:
        (a, b), (c, d) = at(x0, y0), at(x1, y1)
        return trk(a, b, c, d, w=w, net=nt)

    return BoardSpec(
        parts=[
            part("J1", 0, 0, [("1", net, 0, 0, 0.6)]),
            part("R1", 10, 0, [("1", net, 0, 0, 0.6), ("2", out, 2, 0, 0.6)]),
            part("U1", xj, 5, [("1", net, 0, 0, 0.3)]),
            part("J2", 14, 0, [("1", out, 0, 0, 0.6)]),
        ],
        tracks=[t(0, 0, 10, 0, net, 2.0), t(xj, 5, xj, 0, net, 0.2), t(12, 0, 14, 0, out, 0.4)],
    )


PINS = {"U1.1": "input"}


def sigma(vs: list[Violation]) -> list[int]:
    return [v.measured for v in vs]


def test_registered_with_routed_needs() -> None:
    assert REGISTRY.get("KELVIN").needs == frozenset({"tracks"})


@pytest.mark.parametrize(
    ("text", "ohm"),
    [
        ("0R01", "0.01"),
        ("R010", "0.010"),
        ("10m", "0.010"),
        ("5mΩ", "0.005"),
        ("0.005", "0.005"),
        ("10mR 1% 1W", "0.010"),
        ("4k7", "4700"),
        ("0.01 ohm", "0.01"),
        ("1R", "1"),
        ("100k", "100000"),
        ("0R", "0"),
    ],
)
def test_resistance_values(text: str, ohm: str) -> None:
    assert parse_ohms(text) == Decimal(ohm)


@pytest.mark.parametrize("text", ["", "DNP", "100nF", "~", "R_Shunt"])
def test_non_resistances_do_not_parse(text: str) -> None:
    assert parse_ohms(text) is None


@pytest.mark.parametrize(("tee", "fires"), [(None, False), (0.199, False), (0.2, False), (0.201, True)])
def test_shared_length_limit_is_strict(tee: float | None, fires: bool) -> None:
    b = finish(shunt_spec(tee), pintypes=PINS)
    vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
    assert bool(vs) is fires and ctx.not_applicable_reason is None
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.nets) == (nm(0.201), nm(0.2), "mm", ("VIN",))
        assert v.pins == ("R1.1", "U1.1") and v.refs == ("R1", "U1")
        assert v.discriminator == f"{b[0].footprints[1].key}|1"
        assert v.cost == pytest.approx(0.005) and v.at == (nm(9.499), 0)


def test_tap_far_upstream_measures_from_the_pad_edge() -> None:
    b = finish(shunt_spec(3.0), pintypes=PINS)
    (v,) = run(RULE, b, facts=facts_of(b[0], ROLES))[0]
    assert v.measured == nm(3.0)


def test_pour_net_measures_the_straight_run_through_the_pour() -> None:
    spec = shunt_spec(None)
    spec.tracks = [trk(8.2, 4, 8.2, 0, w=0.2, net="VIN"), trk(12, 0, 14, 0, w=0.4, net="VOUT")]
    spec.parts[2].at = (8.2, 4)
    spec.zones = [zone("F.Cu", "VIN", poly((-1, -2), (11, -2), (11, 2), (-1, 2)))]
    b = finish(spec, pintypes=PINS)
    (v,) = run(RULE, b, facts=facts_of(b[0], ROLES))[0]
    assert v.measured == nm(1.5)


def test_filter_resistor_without_an_ic_pin_is_not_a_shunt() -> None:
    b = finish(shunt_spec(3.0), pintypes=PINS)
    vs, ctx = run(RULE, b, facts=facts_of(b[0], {**ROLES, "U1": "connector"}))
    assert vs == [] and ctx.not_applicable_reason is not None


def test_a_zero_ohm_link_and_a_large_resistor_are_not_shunts() -> None:
    for value in ("0R", "0.5", "10k"):
        b = finish(shunt_spec(3.0), value=value, pintypes=PINS)
        vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
        assert vs == [] and ctx.not_applicable_reason is not None
    b = finish(shunt_spec(3.0), value="0.5", pintypes=PINS)
    assert len(run(RULE, b, facts=facts_of(b[0], ROLES), params={"max_shunt_ohm": 0.5})[0]) == 1


def test_supply_pin_of_an_ic_is_a_current_pad_not_a_sense_pad() -> None:
    spec = shunt_spec(None)
    b = finish(spec, pintypes={"U1.1": "power_in"})
    vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
    assert vs == [] and ctx.not_applicable_reason is not None


def test_unparsable_value_is_unknown_and_unrouted_sense_is_unknown() -> None:
    b = finish(shunt_spec(3.0), value="SHUNT", pintypes=PINS)
    vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["KELVIN:value_unparsed"]
    spec = shunt_spec(3.0)
    spec.tracks = [t for t in spec.tracks if t.width != nm(0.2)]
    b = finish(spec, pintypes=PINS)
    vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["KELVIN:unrouted"]


def test_parts_marked_not_fitted_are_skipped_quietly() -> None:
    for value in ("DNP", "0R-DO_NOT_MOUNT", "NC"):
        b = finish(shunt_spec(3.0), value=value, pintypes=PINS)
        vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
        assert vs == [] and ctx.unknowns == []


def four_terminal(tee: bool) -> BoardTuple:
    """Pads 1 (force) and 2 (sense) of the shunt are both on VIN; the sense track goes to pad 2 only."""
    spec = shunt_spec(None)
    spec.parts[1].pads.append(PadSpec("3", (2.0, 1.0), "VOUT", size=(0.3, 0.3)))
    spec.parts[1].pads.append(PadSpec("4", (0.0, 1.0), "VIN", size=(0.3, 0.3)))
    spec.parts[2].at = (10.0, 5.0)
    spec.tracks = [
        trk(0, 0, 10, 0, w=2.0, net="VIN"),
        trk(10, 5, 10, 1, w=0.2, net="VIN"),
        trk(12, 0, 14, 0, w=0.4, net="VOUT"),
    ]
    return finish(spec, pintypes=PINS)


def test_four_terminal_shunt_with_separate_sense_pad_has_no_shared_copper() -> None:
    b = four_terminal(False)
    vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES))
    assert vs == [] and ctx.not_applicable_reason is None and ctx.unknowns == []
    assert RULE.instance_counts(*b, {}, ctx, vs) == (1, 0)


def intent_board(tee: float | None) -> BoardTuple:
    """Regulator U2 (output pin 5 at the origin) feeds L1.1 at (10, 0); FB pin U2.3 senses the same net."""
    xj = 10.0 if tee is None else tee
    spec = BoardSpec(
        parts=[
            PartSpec(
                "U2",
                [
                    PadSpec("5", (0, 0), "VOUT", size=(0.4, 0.4)),
                    PadSpec("3", (0, 3), "VOUT", size=(0.3, 0.3)),
                ],
            ),
            PartSpec("L1", [PadSpec("1", (0, 0), "VOUT", size=(0.6, 0.6))], at=(10, 0)),
        ],
        tracks=[
            trk(0, 0, 10, 0, w=1.0, net="VOUT"),
            trk(0, 3, xj, 3, w=0.2, net="VOUT"),
            trk(xj, 3, xj, 0, w=0.2, net="VOUT"),
        ],
    )
    return finish(spec, pintypes={"U2.5": "power_out", "U2.3": "input"}, shunt="L1")


ENTRY = {
    "kelvin": [
        {
            "id": "K1",
            "sense_pins": ["U2.3"],
            "at_pins": ["L1.1"],
            "status": "approved",
            "provenance": {},
        }
    ]
}


def test_intent_entry_measures_the_feedback_tap_against_the_load_pin() -> None:
    b = intent_board(5.0)
    (v,) = run(RULE, b, facts=facts_of(b[0], ROLES), intent=ENTRY)[0]
    assert v.measured == nm(4.7)
    assert v.discriminator.endswith("|1") and v.discriminator.startswith("K1|") and v.nets == ("VOUT",)
    at_load = intent_board(10.0)
    assert run(RULE, at_load, facts=facts_of(at_load[0], ROLES), intent=ENTRY)[0] == []
    ENTRY["kelvin"][0]["status"] = "proposed"
    try:
        assert run(RULE, b, facts=facts_of(b[0], ROLES), intent=ENTRY)[1].not_applicable_reason is not None
    finally:
        ENTRY["kelvin"][0]["status"] = "approved"


def test_intent_entry_with_missing_pin_is_unknown() -> None:
    b = intent_board(5.0)
    bad = {"kelvin": [{**ENTRY["kelvin"][0], "at_pins": ["L1.9"]}]}
    vs, ctx = run(RULE, b, facts=facts_of(b[0], ROLES), intent=bad)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["KELVIN:pin_missing"]


# --------------------------------------------------------------------------- metamorphic


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.discriminator, v.measured, v.limit, v.cost, v.nets, v.pins) for v in vs)


def test_translation_rotation_mirror_and_net_names_change_nothing() -> None:
    def shifted(x: float, y: float) -> tuple[float, float]:
        return (x + 1.234567, y - 7.654321)

    def turned(x: float, y: float) -> tuple[float, float]:
        return (-y, x)

    def mirrored(x: float, y: float) -> tuple[float, float]:
        return (-x, y)

    b = finish(shunt_spec(1.0), pintypes=PINS)
    base = key(run(RULE, b, facts=facts_of(b[0], ROLES))[0])
    assert len(base) == 1 and base[0][1] == nm(1.0)
    for f in (shifted, turned, mirrored):
        b = finish(shunt_spec(1.0, f=f), pintypes=PINS)
        assert key(run(RULE, b, facts=facts_of(b[0], ROLES))[0]) == base
    b = finish(shunt_spec(1.0, net="BAT_P", out="BAT_N"), pintypes=PINS)
    got = key(run(RULE, b, facts=facts_of(b[0], ROLES))[0])
    assert [g[1:3] for g in got] == [x[1:3] for x in base]


def test_split_track_file_order_and_unrelated_copper_change_nothing() -> None:
    b = finish(shunt_spec(1.0), pintypes=PINS)
    base = key(run(RULE, b, facts=facts_of(b[0], ROLES))[0])
    spec = shunt_spec(1.0)
    power = spec.tracks[0]
    mid = (power.start[0] + power.end[0]) // 2
    spec.tracks[0] = Track(power.start, (mid, 0), power.width, power.layer, power.net)
    spec.tracks.append(Track((mid, 0), power.end, power.width, power.layer, power.net))
    spec.tracks.reverse()
    spec.tracks.append(trk(100, 100, 130, 100, net="OTHER"))
    spec.parts.append(
        PartSpec("R9", [PadSpec("1", (0, 0), "OTHER"), PadSpec("2", (30, 0), "OTHER")], at=(100, 100))
    )
    b = finish(spec, pintypes=PINS)
    assert key(run(RULE, b, facts=facts_of(b[0], ROLES))[0]) == base


def test_moving_the_tap_along_the_current_track_moves_sigma_by_the_same_amount() -> None:
    values = []
    for tee in (0.5, 1.5):
        b = finish(shunt_spec(tee), pintypes=PINS)
        values.append(run(RULE, b, facts=facts_of(b[0], ROLES))[0][0].measured)
    assert values == [nm(0.5), nm(1.5)]


@given(
    st.lists(
        st.tuples(
            st.integers(0, 3), st.integers(-30, 30), st.integers(-30, 30), st.sampled_from([0, 90_000])
        ),
        min_size=1,
        max_size=5,
    )
)
def test_placement_moves_never_change_the_cost(moves: list[tuple[int, int, int, int]]) -> None:
    b = finish(shunt_spec(1.0), pintypes=PINS)
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts_of(b[0], ROLES))
    state = RULE.prepare(*b, {}, ctx)
    for row, x, y, rot in moves:
        mv = Move((row,), (x * 1_000_000,), (y * 1_000_000,), (rot,), (0,))
        d = RULE.delta_cost(state, mv)
        assert (d.hard_count, d.hard_magnitude, d.soft) == (0, 0, 0.0)
        state = RULE.apply(state, mv)


def test_hint_and_fix_read_only_the_violation() -> None:
    b = finish(shunt_spec(3.0), pintypes=PINS)
    (v,) = run(RULE, b, facts=facts_of(b[0], ROLES))[0]
    assert "R1.1" in RULE.hint(v) and "U1.1" in RULE.hint(v)
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "reroute_hint" and fix.args["net"] == "VIN"


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    b = (res.static, res.placement, res.routing)
    first, _ = run(RULE, b)
    second, _ = run(RULE, b)
    assert first == second
