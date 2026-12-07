from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Placement, Routing
from copperlint.core.model import Side as BoardSide
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.side import Side
from copperlint.rules.registry import REGISTRY

RULE = Side()
ROOT = Path(__file__).resolve().parents[4]
ALLOW = {"decap": {"allow_bottom_under_ic": True}}


def three(bottom: int = 1, **kw: object) -> list[Part]:
    return [
        Part("R1", at=(0, 0)),
        Part("R2", at=(5 * MM, 0)),
        Part("R3", at=(10 * MM, 0), side=bottom, **kw),  # type: ignore[arg-type]
    ]


def test_registered() -> None:
    assert "SIDE" in REGISTRY


def test_counts_bottom_parts_and_flip_clears() -> None:
    static, pl, _ = build(three())
    vs, _ = run(RULE, static, pl)
    assert [(v.refs, v.measured, v.limit, v.cost, v.discriminator, v.side) for v in vs] == [
        (("R3",), 1, 0, 1.0, "bottom", "bottom")
    ]
    assert vs[0].at == (10 * MM, 0)
    assert run(RULE, static, pl.with_pose(2, side=BoardSide.TOP))[0] == []
    d = RULE.delta_cost(prepared(RULE, static, pl, weight=3.0), move_of(pl, 2, side=0))
    assert d.soft == -3.0
    assert RULE.fix_actions(vs[0])[0].tool == "flip"


@pytest.mark.parametrize("attrs", [("dnp",), ("board_only",)])
def test_not_assembled_parts_are_exempt(attrs: tuple[str, ...]) -> None:
    static, pl, _ = build(three(attrs=attrs))
    assert run(RULE, static, pl)[0] == []


@pytest.mark.parametrize("role", ["test_point", "mechanical"])
def test_roles_are_exempt(role: str) -> None:
    static, pl, _ = build(three())
    facts = simple_facts(static, {static.footprints[2].key: {"role": role}})
    assert run(RULE, static, pl, facts=facts)[0] == []
    facts = simple_facts(static, {static.footprints[2].key: {"role": "passive"}})
    assert len(run(RULE, static, pl, facts=facts)[0]) == 1


def test_bottom_anchor_is_exempt_and_unresolved_is_unknown() -> None:
    static, pl, _ = build(three())
    intent = {
        "anchors": [{"id": "a", "status": "approved", "component": "R3", "edge": "N", "side": "bottom"}],
    }
    assert run(RULE, static, pl, intent=intent)[0] == []
    proposed = {
        "anchors": [{"id": "a", "status": "proposed", "component": "R3", "edge": "N", "side": "bottom"}]
    }
    assert len(run(RULE, static, pl, intent=proposed)[0]) == 1
    bad = {"anchors": [{"id": "a", "status": "approved", "component": "R9", "edge": "N", "side": "bottom"}]}
    vs, ctx = run(RULE, static, pl, intent=bad)
    assert len(vs) == 1 and [u.kind for u in ctx.unknowns] == ["other"]


def test_single_sided_false_is_not_applicable() -> None:
    static, pl, _ = build(three())
    intent = {"board": {"single_sided_assembly": False}}
    assert run(RULE, static, pl, intent=intent)[0] == []
    assert RULE.delta_cost(prepared(RULE, static, pl, intent=intent), move_of(pl, 0, side=1)).soft == 0.0
    assert len(run(RULE, static, pl, intent={"board": {"single_sided_assembly": True}})[0]) == 1


def decap_board(cap_x: int) -> tuple[object, Placement, dict[str, object]]:
    parts = [
        Part("U1", [("1", 0, 0, "+3V3")], at=(0, 0), half=(2 * MM, 2 * MM)),
        Part("C1", [("1", 0, 0, "+3V3"), ("2", 0, 0, "GND")], at=(cap_x, 0), side=1, half=(MM // 2, MM // 2)),
    ]
    static, pl, _ = build(parts)
    u, c = static.footprints[0], static.footprints[1]
    facts = simple_facts(static, {u.key: {"role": "ic"}, c.key: {"role": "passive"}})
    facts["decap_candidates"] = [
        {
            "component": {"id": c.key, "ref": "C1"},
            "class": "decap",
            "nets": ["+3V3", "GND"],
            "pins": [{"id": u.key, "ref": "U1", "pad": "1"}],
        }
    ]
    return static, pl, facts


@pytest.mark.parametrize(
    ("cap_x", "exempt"),
    [(2 * MM + MM // 2 - 1, True), (2 * MM + MM // 2, False), (2 * MM + MM // 2 + 1, False)],
)
def test_bottom_decap_under_ic_exemption_boundary(cap_x: int, exempt: bool) -> None:
    static, pl, facts = decap_board(cap_x)
    vs, _ = run(RULE, static, pl, intent=ALLOW, facts=facts)  # type: ignore[arg-type]
    assert (vs == []) is exempt
    # switched off (the default): always counted
    assert len(run(RULE, static, pl, facts=facts)[0]) == 1  # type: ignore[arg-type]


def test_moving_the_ic_away_loses_the_exemption() -> None:
    static, pl, facts = decap_board(MM)
    state = prepared(RULE, static, pl, intent=ALLOW, facts=facts, weight=3.0)  # type: ignore[arg-type]
    assert run(RULE, static, pl, intent=ALLOW, facts=facts)[0] == []  # type: ignore[arg-type]
    assert RULE.delta_cost(state, move_of(pl, 0, x=20 * MM)).soft == 3.0
    assert RULE.delta_cost(state, move_of(pl, 1, x=20 * MM)).soft == 3.0
    assert RULE.delta_cost(state, move_of(pl, 1, side=0)).soft == 0.0


def test_decap_under_a_different_ic_is_not_exempt() -> None:
    static, pl, facts = decap_board(MM)
    facts["decap_candidates"][0]["pins"] = []  # type: ignore[index]
    assert len(run(RULE, static, pl, intent=ALLOW, facts=facts)[0]) == 1  # type: ignore[arg-type]


def test_translation_invariance() -> None:
    static, pl, _ = build(three())
    shifted = Placement(pl.x + 1_234_567, pl.y - 7_654_321, pl.rot, pl.side, pl.locked, pl.outline)
    a, b = run(RULE, static, pl)[0], run(RULE, static, shifted)[0]
    assert [(v.ids, v.cost) for v in a] == [(v.ids, v.cost) for v in b]


def test_flipping_a_top_resistor_adds_one() -> None:
    static, pl, _ = build(three())
    assert len(run(RULE, static, pl.with_pose(0, side=BoardSide.BOTTOM))[0]) == 2


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(-4, 4),
    st.integers(-4, 4),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8), st.booleans())
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]], allow: bool) -> None:
    static, pl, facts = decap_board(MM)
    static2, pl2, _ = build(
        [
            Part("U1", [("1", 0, 0, "+3V3")], at=(0, 0), half=(2 * MM, 2 * MM)),
            Part("C1", [("1", 0, 0, "+3V3"), ("2", 0, 0, "GND")], at=(MM, 0), side=1),
            Part("U2", [("1", 0, 0, "+3V3")], at=(6 * MM, 0), half=(2 * MM, 2 * MM)),
            Part("R1", at=(3 * MM, 3 * MM), side=1),
        ]
    )
    facts2 = simple_facts(static2)
    facts2["decap_candidates"] = [
        {
            "component": {"id": static2.footprints[1].key, "ref": "C1"},
            "class": "decap",
            "nets": ["+3V3", "GND"],
            "pins": [
                {"id": static2.footprints[i].key, "ref": f"U{k}", "pad": "1"} for i, k in ((0, 1), (2, 2))
            ],
        }
    ]
    moves = [move_of(pl2, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static2, pl2, moves, intent=ALLOW if allow else {}, facts=facts2)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    facts = simple_facts(res.static)
    a, _ = run(RULE, res.static, res.placement, res.routing, facts=facts)
    b, _ = run(RULE, res.static, res.placement, res.routing, facts=facts)
    assert a == b
    assert len(a) == sum(1 for s in res.placement.side.tolist() if s == 1) - sum(
        1
        for i, fp in enumerate(res.static.footprints)
        if res.placement.side[i] == 1 and {"dnp", "board_only"} & set(fp.attributes)
    )


# ------------------------------------------------------------------ double-sided boards
def _ten(bottom: int) -> list[Part]:
    return [Part(f"R{k}", at=(k * 3 * MM, 0), side=1 if k < bottom else 0) for k in range(10)]


def _eval(static: object, pl: Placement, **params: object) -> tuple[list[object], RuleContext]:
    ctx = RuleContext(RULE.id, 3.0, {}, facts=simple_facts(static), params=params)  # type: ignore[arg-type]
    return RULE.violations(static, pl, Routing(), {}, ctx), ctx  # type: ignore[arg-type]


@pytest.mark.parametrize(("bottom", "applies"), [(2, True), (3, False)])
def test_default_double_sided_share_is_exact(bottom: int, applies: bool) -> None:
    static, pl, _ = build(_ten(bottom))  # 2 of 10 = 20 %, 3 of 10 = 30 % (25 % is not reachable with 10)
    vs, ctx = _eval(static, pl)
    assert bool(vs) is applies and (ctx.not_applicable_reason is None) is applies
    if not applies:
        assert "double-sided" in str(ctx.not_applicable_reason) and "3 of 10" in str(
            ctx.not_applicable_reason
        )
    assert RULE.params["double_sided_share"].default == 0.25
    assert "15 public boards" in RULE.params["double_sided_share"].source


def test_the_share_boundary_is_inclusive() -> None:
    static, pl, _ = build(_ten(2)[:8])  # 2 of 8 = 25 %
    vs, ctx = _eval(static, pl)
    assert vs == [] and ctx.not_applicable_reason is not None
    static, pl, _ = build(_ten(2)[:9])  # 2 of 9 = 22 %
    assert len(_eval(static, pl)[0]) == 2


def test_exempt_parts_do_not_count_in_the_share() -> None:
    parts = _ten(0)
    parts[0] = Part("R0", at=(0, 0), side=1)
    parts[1] = Part("R1", at=(3 * MM, 0), side=1, attrs=("dnp",))
    static, pl, _ = build(parts)  # 1 counted bottom part of 9 assembled: 11 %
    assert len(_eval(static, pl)[0]) == 1


def test_intent_can_declare_the_board_double_sided() -> None:
    static, pl, _ = build(_ten(1))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=simple_facts(static))
    intent = {"board": {"single_sided_assembly": False}}
    assert RULE.violations(static, pl, Routing(), intent, ctx) == []


def test_delta_steps_to_zero_when_a_move_crosses_the_share() -> None:
    static, pl, _ = build(_ten(2))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=simple_facts(static))
    state = RULE.prepare(static, pl, Routing(), {}, ctx)
    # flipping a third part: 3 of 10 bottom, the rule stops applying: cost 6 -> 0
    d = RULE.delta_cost(state, move_of(pl, 5, side=1))
    assert d.soft == -6.0
    again = RULE.apply(state, move_of(pl, 5, side=1))
    assert RULE.delta_cost(again, move_of(pl, 5, side=0)).soft == 6.0
    assert RULE.delta_cost(again, move_of(pl, 2, side=1)).soft == 0.0  # 4 of 10: still double-sided


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.tuples(st.integers(0, 9), st.integers(0, 1)), min_size=1, max_size=12))
def test_sum_of_deltas_across_the_share(seq: list[tuple[int, int]]) -> None:
    static, pl, _ = build(_ten(2))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=simple_facts(static))
    state = RULE.prepare(static, pl, Routing(), {}, ctx)
    cost = 3.0 * len(RULE.violations(static, pl, Routing(), {}, ctx))
    for r, sd in seq:
        mv = move_of(pl, r, side=sd)
        d = RULE.delta_cost(state, mv)
        state = RULE.apply(state, mv)
        pl = pl.with_pose(r, side=BoardSide(sd))
        fresh = 3.0 * len(RULE.violations(static, pl, Routing(), {}, ctx))
        assert fresh - cost == pytest.approx(d.soft)
        cost = fresh
    assert state == RULE.prepare(static, pl, Routing(), {}, ctx)
