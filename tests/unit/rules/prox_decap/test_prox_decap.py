from __future__ import annotations

import itertools
import math
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from prox_support import (
    MM,
    Board,
    build,
    ctx,
    decap,
    facts,
    key,
    pad,
    part,
    proximity_entry,
    run,
    with_placement,
)

from copperlint.core.geometry import rotate
from copperlint.intent.facts import DECAP_REACH_MM
from copperlint.rules.base import Move
from copperlint.rules.builtin._prox import assign_cost, hungarian, hypot_round
from copperlint.rules.builtin.prox_decap import ProxDecap

RULE = ProxDecap()
S = "+3V3"


def single(dx: int, dy: int = 0, *, cap_side: int = 0, t: int = 1_600_000) -> tuple[Board, dict[str, Any]]:
    ic = part(1, "U1", [pad("1", S, pintype="power_in"), pad("2", "SIG")])
    cap = part(2, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic, (0, 0, 0, 0)), (cap, (dx, dy, 0, cap_side))], t)
    return b, facts(decaps=[decap(b, "C1", S, [("U1", "1")])])


LIM = 3_500_000  # small-decap limit, same side


# ------------------------------------------------------------------ exact limits
@pytest.mark.parametrize(("dx", "fires"), [(LIM - 1, False), (LIM, False), (LIM + 1, True)])
def test_same_side_limit_is_exclusive(dx: int, fires: bool) -> None:
    b, f = single(dx)
    vs = run(RULE, b, f)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.discriminator, v.nets) == (dx, LIM, S, (S,))
        assert v.cost == pytest.approx(1 / LIM)
        assert v.pins == ("C1.1", "U1.1") and v.side == "top"


def test_cost_is_excess_over_limit() -> None:
    b, f = single(5 * MM)
    (v,) = run(RULE, b, f)
    assert v.cost == pytest.approx(1.5 / 3.5)


def test_shaping_is_the_epsilon_gradient_below_limit() -> None:
    b, f = single(1 * MM)
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
    # 1 mm -> 2 mm: shaping rises by 0.05 * (2 - 1) / 3.5, weight 9
    assert RULE.shaping(state, b.move("C1", 2 * MM, 0)) == pytest.approx(9 * 0.05 / 3.5)
    assert RULE.delta_cost(state, b.move("C1", 2 * MM, 0)).soft == 0
    # lint never reports below-limit terms
    assert run(RULE, b, f) == []


# ------------------------------------------------------------------ opposite side
def test_directly_under_is_the_board_thickness() -> None:
    b, f = single(0, cap_side=1)
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
    assert state.results[0].pairs[0].d == 1_600_000  # type: ignore[attr-defined]
    assert run(RULE, b, f) == []


@pytest.mark.parametrize(("t", "fires"), [(3 * MM - 1, False), (3 * MM, False), (3 * MM + 1, True)])
def test_through_board_limit(t: int, fires: bool) -> None:
    b, f = single(0, cap_side=1, t=t)
    vs = run(RULE, b, f)
    assert bool(vs) is fires
    if fires:
        assert vs[0].limit == 3 * MM and vs[0].side == "both"


def test_via_in_pad_forbidden_reserves_the_via_land() -> None:
    b, f = single(0, cap_side=1)
    fab = {"via_in_pad": {"policy": "forbidden"}, "values": {}}
    c = ctx(RULE, f, fab)
    state = RULE.prepare(b.static, b.placement, b.routing, {}, c)
    land = 2 * (250_000 + 200_000 + 300_000)  # r_pin + r_cap with 0.5 mm pads, 0.2 clearance, 0.6 via
    assert state.results[0].pairs[0].d == hypot_round(land, 1_600_000)  # type: ignore[attr-defined]
    assert state.results[0].pairs[0].d == round(math.hypot(land, 1_600_000))  # type: ignore[attr-defined]
    assert c.fab_applied["min_clearance"]["level"] == "rule_default"
    allowed = ctx(RULE, f, {"via_in_pad": {"policy": "allowed"}})
    state = RULE.prepare(b.static, b.placement, b.routing, {}, allowed)
    assert state.results[0].pairs[0].d == 1_600_000  # type: ignore[attr-defined]
    assert allowed.fab_applied == {}


def test_via_land_not_added_when_pads_are_apart() -> None:
    b, f = single(2 * MM, cap_side=1)
    fab = {"via_in_pad": {"policy": "forbidden"}}
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f, fab))
    assert state.results[0].pairs[0].d == hypot_round(2 * MM, 1_600_000)  # type: ignore[attr-defined]


# ------------------------------------------------------------------ assignment
def pair_board(cap_x: tuple[int, int]) -> tuple[Board, dict[str, Any]]:
    ic1 = part(1, "U1", [pad("1", S)])
    ic2 = part(2, "U2", [pad("1", S)])
    ca = part(3, "C1", [pad("1", S), pad("2", "GND")])
    cb = part(4, "C2", [pad("1", S), pad("2", "GND")])
    b = build(
        [(ic1, (0, 0, 0, 0)), (ic2, (3 * MM, 0, 0, 0)), (ca, (cap_x[0], 0, 0, 0)), (cb, (cap_x[1], 0, 0, 0))]
    )
    pins = [("U1", "1"), ("U2", "1")]
    return b, facts(decaps=[decap(b, "C1", S, pins), decap(b, "C2", S, pins)])


def assigned(b: Board, f: dict[str, Any]) -> dict[str, str]:
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
    fps = b.static.footprints
    return {
        fps[p.cap.row].ref: fps[p.pin.row].ref
        for p in state.results[0].pairs  # type: ignore[attr-defined]
    }


def test_optimal_assignment_beats_greedy() -> None:
    # caps at x = 1 and -1, pins at 0 and 3: greedy gives C1 -> U1; the optimum crosses over.
    b, f = pair_board((1 * MM, -1 * MM))
    assert assigned(b, f) == {"C1": "U2", "C2": "U1"}
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
    assert state.results[0].cost == 0.0  # type: ignore[attr-defined]
    assert state.results[0].shaping == pytest.approx((0.05 * 1.0 + 0.05 * 0.5) * 2 / 3.5)  # type: ignore[attr-defined]


def test_spare_cap_scores_against_nearest_pin_and_both_pins_covered() -> None:
    ic1 = part(1, "U1", [pad("1", S)])
    ic2 = part(2, "U2", [pad("1", S)])
    caps = [part(3 + i, f"C{i + 1}", [pad("1", S), pad("2", "GND")]) for i in range(3)]
    xs = [-1 * MM, 1 * MM, 20 * MM]
    b = build(
        [(ic1, (0, 0, 0, 0)), (ic2, (30 * MM, 0, 0, 0))]
        + [(c, (x, 0, 0, 0)) for c, x in zip(caps, xs, strict=True)]
    )
    pins = [("U1", "1"), ("U2", "1")]
    f = facts(decaps=[decap(b, c.ref, S, pins) for c in caps])
    got = assigned(b, f)
    assert set(got.values()) == {"U1", "U2"}
    assert got["C3"] == "U2"  # the far cap serves U2, one of the near ones is the spare of U1
    assert sorted(got.values()).count("U1") == 2


def test_fewer_caps_than_pins_leaves_pins_unscored() -> None:
    ic = part(1, "U1", [pad("1", S), pad("2", S), pad("3", S)])
    cap = part(2, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic, (0, 0, 0, 0)), (cap, (9 * MM, 0, 0, 0))])
    f = facts(decaps=[decap(b, "C1", S, [("U1", "1"), ("U1", "2"), ("U1", "3")])])
    state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
    assert len(state.results[0].pairs) == 1  # type: ignore[attr-defined]


def test_tied_costs_resolve_to_the_lowest_pin() -> None:
    ic = part(1, "U1", [pad("1", S, (-1 * MM, 0)), pad("2", S, (1 * MM, 0))])
    cap = part(2, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic, (0, 0, 0, 0)), (cap, (0, 1 * MM, 0, 0))])
    f = facts(decaps=[decap(b, "C1", S, [("U1", "2"), ("U1", "1")])])
    for _ in range(3):
        state = RULE.prepare(b.static, b.placement, b.routing, {}, ctx(RULE, f))
        assert state.results[0].pairs[0].pin.pad == 0  # type: ignore[attr-defined]


def test_swapping_identical_caps_changes_nothing() -> None:
    b, f = pair_board((9 * MM, 14 * MM))
    swapped, _ = pair_board((14 * MM, 9 * MM))
    a = run(RULE, b, f)
    c = run(RULE, swapped, f)
    assert math.fsum(v.cost or 0 for v in a) == math.fsum(v.cost or 0 for v in c)


@given(
    n=st.integers(1, 4),
    extra=st.integers(0, 2),
    data=st.data(),
)
@settings(max_examples=50, deadline=None)
def test_hungarian_matches_brute_force(n: int, extra: int, data: st.DataObject) -> None:
    m = n + extra
    cost = [[data.draw(st.integers(0, 12)) for _ in range(m)] for _ in range(n)]
    cols = hungarian(cost)
    assert len(set(cols)) == n
    got = sum(cost[i][c] for i, c in enumerate(cols))
    best = min(sum(cost[i][c] for i, c in enumerate(p)) for p in itertools.permutations(range(m), n))
    assert got == best


def test_hungarian_ties_go_to_the_lowest_column() -> None:
    assert hungarian([[5, 5, 5], [5, 5, 5]]) == [0, 1]
    assert hungarian([]) == []


def test_assign_cost_is_exact() -> None:
    tie = 1 << 48
    # lint excess (parts per 1e9 of the limit) in the high part, the distance as the tie-break below it
    assert assign_cost(MM, 2 * MM) == MM
    assert assign_cost(3 * MM, 2 * MM) == 500_000_000 * tie + 3 * MM


# ------------------------------------------------------------------ intent
def test_fixed_pair_overrides_pool_and_bulk_class() -> None:
    b, f = single(5 * MM)
    f = facts(decaps=[decap(b, "C1", S, [("U1", "1")], cls="bulk")])
    entry = proximity_entry("DEC1", "PROX-DECAP", "C1", {"ref": "U1", "pin": "1"}, {"max_distance_mm": 6.0})
    assert run(RULE, b, f) == []
    assert run(RULE, b, f, {"proximity_rules": [entry]}) == []  # 5 mm <= 6 mm
    tight = proximity_entry("DEC1", "PROX-DECAP", "C1", {"ref": "U1", "pin": "1"}, {"max_distance_mm": 4.0})
    (v,) = run(RULE, b, f, {"proximity_rules": [tight]})
    assert (v.measured, v.limit) == (5 * MM, 4 * MM)
    proposed = proximity_entry("DEC1", "PROX-DECAP", "C1", {"ref": "U1", "pin": "1"}, status="proposed")
    assert run(RULE, b, f, {"proximity_rules": [proposed]}) == []


def test_target_ref_restricts_eligibility() -> None:
    ic1 = part(1, "U1", [pad("1", S)])
    ic2 = part(2, "U2", [pad("1", S)])
    cap = part(3, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic1, (0, 0, 0, 0)), (ic2, (10 * MM, 0, 0, 0)), (cap, (9 * MM, 0, 0, 0))])
    f = facts(decaps=[decap(b, "C1", S, [("U1", "1"), ("U2", "1")])])
    assert assigned(b, f) == {"C1": "U2"}
    entry = proximity_entry("E", "PROX-DECAP", "C1", {"ref": "U1"})
    intent = {"proximity_rules": [entry]}
    state = RULE.prepare(b.static, b.placement, b.routing, intent, ctx(RULE, f))
    assert b.fp("U1").ref == state.model.fps[state.results[0].pairs[0].pin.row].ref  # type: ignore[attr-defined]
    (v,) = run(RULE, b, f, intent)
    assert v.refs == ("C1", "U1") and v.measured == 9 * MM


def test_high_speed_net_class_tightens_the_limit() -> None:
    ic = part(1, "U1", [pad("1", S), pad("2", "CLK")])
    cap = part(2, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic, (0, 0, 0, 0)), (cap, (1_800_000, 0, 0, 0))])
    f = facts(decaps=[decap(b, "C1", S, [("U1", "1")])])
    assert run(RULE, b, f) == []
    intent = {"net_classes": [{"id": "N", "nets": ["CLK"], "kind": "clock", "status": "approved"}]}
    (v,) = run(RULE, b, f, intent)
    assert v.limit == 1_500_000
    intent["net_classes"][0]["status"] = "proposed"
    assert run(RULE, b, f, intent) == []


def test_unusable_inputs_are_listed_not_guessed() -> None:
    b, f = single(1 * MM)
    entry = proximity_entry("E", "PROX-DECAP", "NOPE", {"ref": "U1", "pin": "1"})
    c = ctx(RULE, f)
    RULE.violations(b.static, b.placement, b.routing, {"proximity_rules": [entry]}, c)
    assert [u.kind for u in c.unknowns] == ["other"]


# ------------------------------------------------------------------ metamorphic
def multi() -> tuple[Board, dict[str, Any]]:
    ic1 = part(1, "U1", [pad("1", S, (-500_000, 0)), pad("2", S, (500_000, 300_000)), pad("3", "+1V8")])
    ic2 = part(2, "U2", [pad("1", S), pad("2", "+1V8", (400_000, 0))])
    caps = [
        part(3 + i, f"C{i + 1}", [pad("1", S if i < 3 else "+1V8", (200_000, 0)), pad("2", "GND")])
        for i in range(5)
    ]
    poses = [(0, 0, 0, 0), (12 * MM, 3 * MM, 90_000, 0)]
    cap_poses = [
        (2 * MM, 1 * MM, 0, 0),
        (9 * MM, 1 * MM, 270_000, 0),
        (-4 * MM, 5 * MM, 0, 1),
        (1 * MM, -3 * MM, 180_000, 0),
        (13 * MM, 6 * MM, 0, 0),
    ]
    b = build(list(zip([ic1, ic2, *caps], [*poses, *cap_poses], strict=True)))
    f = facts(
        decaps=[
            *(decap(b, f"C{i + 1}", S, [("U1", "1"), ("U1", "2"), ("U2", "1")]) for i in range(3)),
            *(decap(b, f"C{i + 1}", "+1V8", [("U1", "3"), ("U2", "2")]) for i in range(3, 5)),
        ]
    )
    return b, f


def shifted(b: Board, dx: int, dy: int) -> Board:
    p = b.placement
    return with_placement(
        b,
        [int(v) + dx for v in p.x],
        [int(v) + dy for v in p.y],
        list(map(int, p.rot)),
        list(map(int, p.side)),
    )


def test_translation_and_quarter_turn_change_nothing() -> None:
    b, f = multi()
    base = [key(v) for v in run(RULE, b, f)]
    assert base  # the layout has violations
    assert [key(v) for v in run(RULE, shifted(b, 1_234_567, -7_654_321), f)] == base
    p = b.placement
    pts = [rotate((int(x), int(y)), 90_000) for x, y in zip(p.x, p.y, strict=True)]
    turned = with_placement(
        b,
        [q[0] for q in pts],
        [q[1] for q in pts],
        [(int(r) + 90_000) % 360_000 for r in p.rot],
        list(map(int, p.side)),
    )
    assert [key(v) for v in run(RULE, turned, f)] == base


def test_uninvolved_part_moves_change_nothing() -> None:
    b, f = multi()
    other = part(99, "R9", [pad("1", "SIG"), pad("2", "GND")])
    parts = [(fp, b.pose(fp.ref)) for fp in b.static.footprints]
    b2 = build([*parts, (other, (50 * MM, 50 * MM, 0, 0))])
    f2 = facts(
        decaps=[
            decap(b2, d["component"]["ref"], d["nets"][0], [(p["ref"], p["pad"]) for p in d["pins"]])
            for d in f["decap_candidates"]
        ]
    )
    b3 = build([*parts, (other, (-77 * MM, 3 * MM, 0, 1))])
    assert [key(v) for v in run(RULE, b2, f2)] == [key(v) for v in run(RULE, b3, f2)]
    assert [key(v) for v in run(RULE, b2, f2)] == [key(v) for v in run(RULE, b, f)]


def test_refs_do_not_change_ids_or_values() -> None:
    b, f = multi()
    renamed = [part(int(fp.fp_uuid[-12:]), fp.ref + "x", fp.pads) for fp in b.static.footprints]
    b2 = build([(r, b.pose(o.ref)) for r, o in zip(renamed, b.static.footprints, strict=True)])
    f2 = {
        **f,
        "decap_candidates": [
            {**d, "component": {**d["component"], "ref": d["component"]["ref"] + "x"}}
            for d in f["decap_candidates"]
        ],
    }
    a, c = run(RULE, b, f), run(RULE, b2, f2)
    assert [key(v)[:-1] for v in a] == [key(v)[:-1] for v in c]
    assert [v.refs for v in a] != [v.refs for v in c]


def test_moving_a_cap_away_raises_the_cost() -> None:
    b, f = single(1 * MM)
    near = sum(v.cost or 0 for v in run(RULE, b, f))
    far = sum(v.cost or 0 for v in run(RULE, single(6 * MM)[0], f))
    assert near == 0 and far == pytest.approx(2.5 / 3.5)


# ------------------------------------------------------------------ full == sum of deltas
@given(
    st.lists(
        st.tuples(
            st.lists(st.integers(0, 6), min_size=1, max_size=2, unique=True),
            st.lists(
                st.tuples(
                    st.integers(-20, 20),
                    st.integers(-20, 20),
                    st.sampled_from([0, 90_000, 123_456]),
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
    b, f = multi()
    c = ctx(RULE, f)
    state = RULE.prepare(b.static, b.placement, b.routing, {}, c)
    full0 = 9 * math.fsum(v.cost or 0 for v in run(RULE, b, f))
    shape0 = sum(r.shaping for r in state.results)  # type: ignore[attr-defined]
    total = shaping = 0.0
    cur = b
    for rows, poses in moves:
        move = Move(
            tuple(rows),
            tuple(p[0] * MM for p in poses[: len(rows)]),
            tuple(p[1] * MM for p in poses[: len(rows)]),
            tuple(p[2] for p in poses[: len(rows)]),
            tuple(p[3] for p in poses[: len(rows)]),
        )
        total += RULE.delta_cost(state, move).soft
        shaping += RULE.shaping(state, move)
        state = RULE.apply(state, move)
        p = cur.placement
        x, y, r, s = (list(map(int, a)) for a in (p.x, p.y, p.rot, p.side))
        for i, row in enumerate(rows):
            x[row], y[row], r[row], s[row] = move.x[i], move.y[i], move.rot[i], move.side[i]
        cur = with_placement(cur, x, y, r, s)
    full1 = 9 * math.fsum(v.cost or 0 for v in run(RULE, cur, f))
    assert full1 - full0 == pytest.approx(total, abs=1e-9)
    fresh = RULE.prepare(cur.static, cur.placement, cur.routing, {}, c)
    assert fresh.results == state.results  # type: ignore[attr-defined]
    assert 9 * (sum(r.shaping for r in fresh.results) - shape0) == pytest.approx(shaping, abs=1e-9)  # type: ignore[attr-defined]


def test_rule_metadata() -> None:
    assert RULE.id == "PROX-DECAP" and RULE.tier == "SOFT" and RULE.needs == frozenset()
    sources = " ".join(p.source for p in RULE.params.values())
    assert "6 mm" in sources and "Microchip" in sources
    assert {p.default for k, p in RULE.params.items() if k.startswith("max")} == {5.0, 1.5, 5.5, 3.0}
    assert RULE.params["reach_mm"].default == DECAP_REACH_MM == 6.0
    assert (
        "n = 153" in RULE.params["max_distance_mm"].source and "99th" in RULE.params["max_distance_mm"].source
    )


# ------------------------------------------------------------------ reach
def test_tuned_defaults_limit_and_reach_are_exact() -> None:
    for dx, fires, unknown in (
        (5_000_000, False, False),
        (5_000_001, True, False),
        (6_000_000, True, False),
        (6_000_001, False, True),
    ):
        b, f = single(dx)
        c = ctx(RULE, f, tuned=True)
        vs = RULE.violations(b.static, b.placement, b.routing, {}, c)
        assert bool(vs) is fires, dx
        kinds = [u.kind for u in c.unknowns]
        assert ("decap_out_of_reach" in kinds) is unknown, dx


def _array_ic(balls: int) -> Any:
    pads = [pad("A1", S, at=(-3 * MM, -3 * MM), pintype="power_in")]
    pads += [
        pad(f"{chr(65 + i)}{j + 1}", "SIG", at=((i - 2) * 3 * MM // 2, (j - 2) * 3 * MM // 2))
        for i in range(balls)
        for j in range(balls)
        if (i, j) != (0, 0)
    ]
    return part(1, "U1", pads)


@pytest.mark.parametrize(
    ("balls", "dx", "fires"), [(5, 5_400_000, False), (5, 5_600_000, True), (2, 5_400_000, True)]
)
def test_grid_array_package_has_its_own_same_side_limit(balls: int, dx: int, fires: bool) -> None:
    ic = _array_ic(balls)
    cap = part(2, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic, (0, 0, 0, 0)), (cap, (-3 * MM + dx, -3 * MM, 0, 0))], 1_600_000)
    f = facts(decaps=[decap(b, "C1", S, [("U1", "A1")])])
    c = ctx(RULE, f, tuned=True)
    vs = RULE.violations(b.static, b.placement, b.routing, {}, c)
    assert bool(vs) is fires
    if fires and balls == 5:
        assert vs[0].limit_ref is not None and vs[0].limit_ref.param == "max_distance_array_mm"


def test_a_cap_with_two_pins_keeps_the_pin_in_reach() -> None:
    ic1 = part(1, "U1", [pad("1", S, pintype="power_in")])
    ic2 = part(3, "U2", [pad("1", S, pintype="power_in")])
    cap = part(2, "C1", [pad("1", S), pad("2", "GND")])
    b = build([(ic1, (0, 0, 0, 0)), (ic2, (20 * MM, 0, 0, 0)), (cap, (19 * MM, 0, 0, 0))])
    f = facts(decaps=[decap(b, "C1", S, [("U1", "1"), ("U2", "1")])])
    c = ctx(RULE, f, tuned=True)
    vs = RULE.violations(b.static, b.placement, b.routing, {}, c)
    assert vs == [] and c.unknowns == []  # U2 is 1 mm away: no violation, no unknown


def test_out_of_reach_cap_costs_nothing_in_the_lint_but_stays_in_the_solver_term() -> None:
    b, f = single(8 * MM)
    c = ctx(RULE, f, tuned=True)
    state = RULE.prepare(b.static, b.placement, b.routing, {}, c)
    assert RULE.violations(b.static, b.placement, b.routing, {}, c) == []
    assert RULE.shaping_total(state) > 0  # type: ignore[attr-defined]
    away = RULE.delta_cost(state, b.move("C1", 20 * MM, 0))
    assert away.soft == 0.0
    assert RULE.shaping(state, b.move("C1", 20 * MM, 0)) > 0  # farther is worse for the solver


@given(
    st.lists(
        st.tuples(
            st.integers(0, 1),
            st.integers(-12, 12),
            st.integers(-12, 12),
        ),
        min_size=1,
        max_size=8,
    )
)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_sum_of_deltas_across_the_reach_boundary(moves: list[Any]) -> None:
    b, f = multi()
    c = ctx(RULE, f, tuned=True)
    state = RULE.prepare(b.static, b.placement, b.routing, {}, c)
    full0 = 9 * math.fsum(v.cost or 0 for v in RULE.violations(b.static, b.placement, b.routing, {}, c))
    total = 0.0
    cur = b
    for row, x, y in moves:
        mv = Move((row,), (x * MM,), (y * MM,), (0,), (0,))
        total += RULE.delta_cost(state, mv).soft
        state = RULE.apply(state, mv)
        p = cur.placement
        xs, ys, rs, ss = (list(map(int, a)) for a in (p.x, p.y, p.rot, p.side))
        xs[row], ys[row], rs[row], ss[row] = x * MM, y * MM, 0, 0
        cur = with_placement(cur, xs, ys, rs, ss)
    full1 = 9 * math.fsum(v.cost or 0 for v in RULE.violations(cur.static, cur.placement, cur.routing, {}, c))
    assert full1 - full0 == pytest.approx(total, abs=1e-9)
    fresh = RULE.prepare(cur.static, cur.placement, cur.routing, {}, c)
    assert fresh.results == state.results  # type: ignore[attr-defined]
