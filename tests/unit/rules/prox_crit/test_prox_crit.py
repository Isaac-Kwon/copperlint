from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from prox_support import MM, Board, build, ctx, facts, key, pad, part, proximity_entry, run, with_placement

from copperlint.core.geometry import rotate
from copperlint.rules.base import Move
from copperlint.rules.builtin.prox_crit import ProxCrit

RULE = ProxCrit()
KINDS = {"GND": "ground", "OSC_IN": "signal", "OSC_OUT": "signal", "XO": "signal"}


def crystal_fact(b: Board, xtal: str, pins: list[tuple[str, str]], caps: list[str]) -> dict[str, Any]:
    return {
        "component": b.comp(xtal),
        "load_caps": [b.comp(c) for c in caps],
        "clock_pins": [b.pin(r, n) for r, n in pins],
    }


def basic(dx: int, *, caps: tuple[tuple[int, int, int], ...] = ()) -> tuple[Board, dict[str, Any]]:
    """Two-pad crystal at the origin, MCU pin on OSC_IN dx away; optional load caps (x, y, side)."""
    y = part(1, "Y1", [pad("1", "OSC_IN"), pad("2", "OSC_OUT")])
    u = part(2, "U1", [pad("1", "OSC_IN", function="OSC_IN"), pad("2", "OSC_OUT")])
    parts = [(y, (0, 0, 0, 0)), (u, (dx, 0, 0, 0))]
    names = []
    for i, (cx, cy, side) in enumerate(caps):
        c = part(3 + i, f"C{i + 1}", [pad("1", "OSC_IN" if i % 2 == 0 else "OSC_OUT"), pad("2", "GND")])
        parts.append((c, (cx, cy, 0, side)))
        names.append(f"C{i + 1}")
    b = build(parts)
    return b, facts(nets=KINDS, crystals=[crystal_fact(b, "Y1", [("U1", "1")], names)])


# ------------------------------------------------------------------ A: crystal to clock pin
@pytest.mark.parametrize(("dx", "fires"), [(6 * MM - 1, False), (6 * MM, False), (6 * MM + 1, True)])
def test_crystal_to_clock_pin_limit(dx: int, fires: bool) -> None:
    b, f = basic(dx)
    vs = run(RULE, b, f)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.nets) == (dx, 6 * MM, ("OSC_IN",))
        assert v.ids == (b.fp("Y1").key, b.fp("U1").key)
        assert v.discriminator == f"xtal/{b.fp('U1').key}#1"
        assert v.pins == ("Y1.1", "U1.1") and v.cost == pytest.approx(1 / (6 * MM))


def test_four_pad_crystal_ignores_ground_pads() -> None:
    y = part(
        1,
        "Y1",
        [
            pad("1", "OSC_IN", (-1 * MM, 0)),
            pad("2", "GND", (0, 1 * MM)),
            pad("3", "OSC_OUT", (1 * MM, 0)),
            pad("4", "GND", (0, -1 * MM)),
        ],
    )
    u = part(2, "U1", [pad("1", "OSC_IN"), pad("2", "GND")])
    b = build([(y, (0, 0, 0, 0)), (u, (-9 * MM, 0, 0, 0))])
    f = facts(nets=KINDS, crystals=[crystal_fact(b, "Y1", [("U1", "1")], [])])
    (v,) = run(RULE, b, f)
    assert v.measured == 8 * MM and v.pins == ("Y1.1", "U1.1")


def test_series_resistor_measures_from_the_resistor_side_pad() -> None:
    r = part(2, "R1", [pad("1", "XO"), pad("2", "OSC_OUT")])
    u = part(3, "U1", [pad("1", "OSC_OUT")])
    nets = {**KINDS}
    # y.2 sits on XO and is the only crystal pad that reaches OSC_OUT through R1; the OSC_IN pad is not used
    y2 = part(1, "Y1", [pad("1", "OSC_IN", (-2 * MM, 0)), pad("2", "XO", (2 * MM, 0))])
    b = build([(y2, (0, 0, 0, 0)), (r, (3 * MM, 0, 0, 0)), (u, (8 * MM + 1, 0, 0, 0))])
    f = facts(nets=nets, crystals=[crystal_fact(b, "Y1", [("U1", "1")], [])])
    f["components"] = [{"id": b.fp("R1").key, "ref": "R1", "role": "passive"}]
    (v,) = run(RULE, b, f)
    assert v.pins == ("Y1.2", "U1.1") and v.measured == 6 * MM + 1


def test_crystal_without_clock_pins_has_no_terms() -> None:
    b, f = basic(50 * MM)
    f["crystals"][0]["clock_pins"] = []
    assert run(RULE, b, f) == []
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
    assert state.model.terms == ()  # type: ignore[attr-defined]


# ------------------------------------------------------------------ B: load capacitors
@pytest.mark.parametrize(("cx", "fires"), [(2 * MM - 1, False), (2 * MM, False), (2 * MM + 1, True)])
def test_load_cap_limit(cx: int, fires: bool) -> None:
    b, f = basic(1 * MM, caps=((cx, 0, 0),))
    vs = run(RULE, b, f)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.discriminator, v.nets) == (cx, 2 * MM, "load/OSC_IN", ("OSC_IN",))
        assert v.ids == (b.fp("C1").key, b.fp("Y1").key) and v.side == "top"


def test_opposite_side_load_cap_pays_the_penalty() -> None:
    b, f = basic(1 * MM, caps=((0, 0, 1),))
    (v,) = run(RULE, b, f)
    assert v.measured == 1_600_000 + 2 * MM and v.side == "both"
    assert [a.tool for a in RULE.fix_actions(v)] == ["place_adjacent", "flip"]
    assert "same side" not in RULE.hint(v)


def test_load_caps_on_both_nets_give_two_terms() -> None:
    b, f = basic(1 * MM, caps=((5 * MM, 0, 0), (0, 5 * MM, 0)))
    vs = run(RULE, b, f)
    assert sorted(v.discriminator for v in vs) == ["load/OSC_IN", "load/OSC_OUT"]
    assert len({v.ids for v in vs}) == 2


# ------------------------------------------------------------------ C: intent pairs
def intent_board(dx: int, shared: bool) -> Board:
    r = part(1, "R1", [pad("1", "FB"), pad("2", "GND")])
    u = part(2, "U1", [pad("1", "FB" if shared else "OTHER"), pad("2", "GND")])
    return build([(r, (0, 0, 0, 0)), (u, (dx, 0, 0, 0))])


def test_intent_pair_with_pin_and_default_limit() -> None:
    b = intent_board(6 * MM + 1, True)  # the pair names no limit: it follows the crystal limit, 6 mm
    entry = proximity_entry("FBK", "PROX-CRIT", "R1", {"ref": "U1", "pin": "1"})
    (v,) = run(RULE, b, facts(nets={"GND": "ground"}), {"proximity_rules": [entry]})
    assert (v.measured, v.limit, v.discriminator) == (6 * MM + 1, 6 * MM, "intent/FBK")
    assert v.pins == ("R1.1", "U1.1")
    loose = run(
        RULE, b, facts(nets={"GND": "ground"}), {"proximity_rules": [entry]}, params={"max_distance_mm": 7.0}
    )
    assert loose == []  # the default follows the parameter
    tighter = run(RULE, b, facts(), {"proximity_rules": [entry]}, params={"max_distance_mm": 5.0})
    assert tighter[0].limit == 5 * MM
    own = proximity_entry("FBK", "PROX-CRIT", "R1", {"ref": "U1", "pin": "1"}, {"max_distance_mm": 7.0})
    assert run(RULE, b, facts(), {"proximity_rules": [own]}) == []  # the pair's own limit wins


def test_intent_pair_without_pin_uses_shared_signal_nets_then_origins() -> None:
    entry = proximity_entry("FBK", "PROX-CRIT", "R1", {"ref": "U1"})
    shared = intent_board(7 * MM, True)
    (v,) = run(RULE, shared, facts(nets={"GND": "ground"}), {"proximity_rules": [entry]})
    assert v.measured == 7 * MM and v.nets == ("FB",)
    apart = intent_board(7 * MM, False)
    (v,) = run(RULE, apart, facts(nets={"GND": "ground"}), {"proximity_rules": [entry]})
    assert v.measured == 7 * MM and v.pins == () and v.nets == ()  # origin to origin


def test_intent_alias_and_unresolved_entries() -> None:
    b = intent_board(9 * MM, True)
    intent = {
        "components": {"FB_R": {"sym_path": b.fp("R1").key}},
        "proximity_rules": [
            proximity_entry("A", "PROX-CRIT", "FB_R", {"ref": "U1", "pin": "1"}),
            proximity_entry("B", "PROX-CRIT", "NOPE", {"ref": "U1", "pin": "1"}),
            proximity_entry("C", "PROX-CRIT", "R1", {"ref": "U1", "pin": "99"}),
            proximity_entry("D", "PROX-DECAP", "R1", {"ref": "U1", "pin": "1"}),
        ],
    }
    c = ctx(RULE)
    vs = RULE.violations(b.static, b.placement, b.routing, intent, c)
    assert [v.discriminator for v in vs] == ["intent/A"]
    assert len(c.unknowns) == 2


# ------------------------------------------------------------------ metamorphic and perturbation
def full() -> tuple[Board, dict[str, Any]]:
    b, f = basic(7 * MM, caps=((5 * MM, 1 * MM, 0), (-1 * MM, 4 * MM, 1)))
    return b, f


def test_translation_quarter_turn_and_unrelated_moves() -> None:
    b, f = full()
    base = [key(v) for v in run(RULE, b, f)]
    assert len(base) == 3
    p = b.placement
    xs, ys = list(map(int, p.x)), list(map(int, p.y))
    rot, side = list(map(int, p.rot)), list(map(int, p.side))
    moved = with_placement(b, [x + 1_234_567 for x in xs], [y - 7_654_321 for y in ys], rot, side)
    assert [key(v) for v in run(RULE, moved, f)] == base
    pts = [rotate((x, y), 90_000) for x, y in zip(xs, ys, strict=True)]
    turned = with_placement(
        b, [q[0] for q in pts], [q[1] for q in pts], [(r + 90_000) % 360_000 for r in rot], side
    )
    assert [key(v) for v in run(RULE, turned, f)] == base


def test_moving_the_crystal_away_raises_the_cost_and_other_parts_are_unaffected() -> None:
    b, f = basic(3 * MM, caps=((1 * MM, 0, 0),))
    assert run(RULE, b, f) == []
    far = with_placement(b, [10 * MM, 3 * MM, 1 * MM], [0, 0, 0], [0, 0, 0], [0, 0, 0])
    vs = run(RULE, far, f)
    assert {v.discriminator.split("/")[0] for v in vs} == {"xtal", "load"}


@given(
    st.lists(
        st.tuples(
            st.lists(st.integers(0, 3), min_size=1, max_size=2, unique=True),
            st.lists(
                st.tuples(
                    st.integers(-15, 15),
                    st.integers(-15, 15),
                    st.sampled_from([0, 90_000, 77_777]),
                    st.integers(0, 1),
                ),
                min_size=2,
                max_size=2,
            ),
        ),
        min_size=1,
        max_size=6,
    )
)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_full_evaluation_equals_sum_of_deltas(moves: list[Any]) -> None:
    b, f = full()
    entry = proximity_entry("FBK", "PROX-CRIT", "C1", {"ref": "U1"})
    intent = {"proximity_rules": [entry]}
    c = ctx(RULE, f)

    def total(board: Board) -> float:
        return 9 * math.fsum(
            v.cost or 0 for v in RULE.violations(board.static, board.placement, board.routing, intent, c)
        )

    state = RULE.prepare(b.static, b.placement, b.routing, intent, c)
    before = total(b)
    shape0 = sum(v.shaping for v in state.values)  # type: ignore[attr-defined]
    acc = shaping = 0.0
    cur = b
    for rows, poses in moves:
        n = len(rows)
        move = Move(tuple(rows), *(tuple(p[i] * (MM if i < 2 else 1) for p in poses[:n]) for i in range(4)))
        acc += RULE.delta_cost(state, move).soft
        shaping += RULE.shaping(state, move)
        state = RULE.apply(state, move)
        pl = cur.placement
        x, y, r, s = (list(map(int, a)) for a in (pl.x, pl.y, pl.rot, pl.side))
        for i, row in enumerate(rows):
            x[row], y[row], r[row], s[row] = move.x[i], move.y[i], move.rot[i], move.side[i]
        cur = with_placement(cur, x, y, r, s)
    assert total(cur) - before == pytest.approx(acc, abs=1e-9)
    fresh = RULE.prepare(cur.static, cur.placement, cur.routing, intent, c)
    assert fresh.values == state.values  # type: ignore[attr-defined]
    assert 9 * (sum(v.shaping for v in fresh.values) - shape0) == pytest.approx(shaping, abs=1e-9)  # type: ignore[attr-defined]


def test_rule_metadata() -> None:
    assert RULE.id == "PROX-CRIT" and RULE.tier == "SOFT"
    sources = RULE.params["max_distance_mm"].source
    assert "12 mm" in sources and "Microchip" in sources
    assert {k: p.default for k, p in RULE.params.items() if k != "epsilon"} == {
        "load_cap_max_distance_mm": 5.0,
        "filter_max_distance_mm": 5.0,
        "max_distance_mm": 7.5,
        "opposite_side_penalty_mm": 2.0,
    }
    assert "n = 28" in RULE.params["load_cap_max_distance_mm"].source
