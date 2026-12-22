from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from perturb import rotate90, translate
from soft_board_builder import MM, Part, build, check_deltas, move_of, placed, prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Routing
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.prox_group import ProxGroup
from copperlint.rules.registry import REGISTRY

RULE = ProxGroup()
ROOT = Path(__file__).resolve().parents[4]
HALF = (MM, MM)  # 2 x 2 mm courtyards, 4 mm2 each


def group(tokens: list[str], **extra: Any) -> dict[str, Any]:
    entry = {
        "id": "G1",
        "components": tokens,
        "status": "approved",
        "provenance": {"source": "test"},
        **extra,
    }
    return {"groups": [entry]}


def two(dx: int, dy: int = 0) -> Any:
    static, pl, _ = build([Part("U1", at=(0, 0), half=HALF), Part("C1", at=(dx, dy), half=HALF)])
    return static, pl


def test_registered() -> None:
    assert REGISTRY.get("PROX-GROUP").tier == "SOFT"


def test_ratio_limit_is_strict() -> None:
    # two 2 x 2 mm parts in a row: baseline 8 mm2; hull of the pair is (2 + dx) x 2 mm
    # kappa 2.0 gives a limit of 16 mm2, reached at a hull 8 mm wide: dx = 6 mm
    for extra, fires in ((-1, False), (0, False), (1, True)):
        static, pl = two(6 * MM + extra)
        vs, _ = run(RULE, static, pl, intent=group(["U1", "C1"]), params={"max_spread_ratio": 2.0})
        assert bool(vs) is fires
        if fires:
            (v,) = vs
            assert (v.measured, v.limit, v.unit, v.discriminator) == (
                (8 * MM + 1) * 2 * MM, 16 * MM * MM, "mm2", "group:G1"
            )  # fmt: skip
            assert v.cost == pytest.approx(2 * MM / (16 * MM * MM))
            assert v.refs == ("U1", "C1") and v.extra["farthest"] in ("U1", "C1")


def test_touching_and_overlapping_parts_are_within_ratio_one() -> None:
    for dx in (2 * MM, MM):
        static, pl = two(dx)
        assert run(RULE, static, pl, intent=group(["U1", "C1"]), params={"max_spread_ratio": 1.0})[0] == []


def test_default_ratio_and_a_far_part() -> None:
    static, pl = two(40 * MM)
    (v,) = run(RULE, static, pl, intent=group(["U1", "C1"]))[0]
    assert v.limit == 8.0 * 8 * MM * MM and v.measured == 42 * 2 * MM * MM


def test_only_planner_groups_use_2_5_and_every_other_source_keeps_8() -> None:
    # two 2 x 2 mm parts 9 mm apart: hull 11 x 2 mm = 22 mm2, over the planner limit 20 mm2, under 64 mm2
    static, pl = two(9 * MM)
    (v,) = run(RULE, static, pl, intent=group(["U1", "C1"], provenance={"by": "ai"}))[0]
    assert v.limit == 20 * MM * MM and v.limit_ref is not None
    assert v.limit_ref.layer == "default" and v.limit_ref.entry == "planner default (PLAN_SPREAD_RATIO)"
    for prov in (
        {"by": "auto", "source": "sheet '/PSU'", "evidence": "2 footprints on this sheet"},
        {"by": "human"},
        {"by": "skill"},
        {"by": "policy"},
        None,
    ):
        extra = {} if prov is None else {"provenance": prov}
        intent = {"groups": [{"id": "G1", "components": ["U1", "C1"], "status": "approved", **extra}]}
        # 22 mm2 is under the declared limit 8 x 8 mm2 = 64 mm2: no finding for these sources
        assert run(RULE, static, pl, intent=intent)[0] == [], prov
    static, pl = two(40 * MM)
    for prov in ({"by": "human"}, {"by": "skill"}, {"by": "policy"}, None):
        extra = {} if prov is None else {"provenance": prov}
        intent = {"groups": [{"id": "G1", "components": ["U1", "C1"], "status": "approved", **extra}]}
        (v,) = run(RULE, static, pl, intent=intent)[0]
        assert v.limit == 8 * 8 * MM * MM and v.limit_ref is not None and v.limit_ref.layer == "default"
        assert v.limit_ref.entry is None, prov


def test_pad_box_fallback_and_missing_area() -> None:
    static, pl, _ = build(
        [
            Part("U1", [("1", 0, 0, "N")], at=(0, 0), half=None),
            Part("C1", [("1", 0, 0, "N")], at=(30 * MM, 0), half=None),
        ]
    )
    vs, _ = run(RULE, static, pl, intent=group(["U1", "C1"]))
    assert len(vs) == 1
    static, pl, _ = build([Part("U1", at=(0, 0), half=None), Part("C1", at=(30 * MM, 0), half=None)])
    vs, ctx = run(RULE, static, pl, intent=group(["U1", "C1"]))
    assert vs == [] and ctx.not_applicable_reason is not None
    assert "courtyard_missing" in [u.kind for u in ctx.unknowns]


def test_tokens_status_and_small_groups() -> None:
    static, pl = two(40 * MM)
    vs, ctx = run(RULE, static, pl, intent=group(["U1", "C1", "NOPE"]))
    assert len(vs) == 1 and [u.kind for u in ctx.unknowns] == ["PROX-GROUP:token"]
    vs, ctx = run(RULE, static, pl, intent=group(["U1", "NOPE"]))
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, ctx = run(
        RULE, static, pl, intent={"groups": [{**group(["U1", "C1"])["groups"][0], "status": "proposed"}]}
    )
    assert ctx.not_applicable_reason is not None
    assert run(RULE, static, pl, intent={})[1].not_applicable_reason is not None


def test_hint_fix_and_counts() -> None:
    static, pl = two(40 * MM)
    intent = group(["U1", "C1"])
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert "G1" in RULE.hint(vs[0])
    fix = RULE.fix_actions(vs[0])[0]
    assert fix.tool == "pack_and_lock_group" and fix.args["who"] and fix.args["members"]
    c = RuleContext("PROX-GROUP", 1.0, {})
    assert RULE.instance_counts(static, pl, Routing(), intent, c, vs) == (1, 1)


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.discriminator, v.measured, v.limit, v.cost) for v in vs)


def test_translation_rotation_far_part_and_a_rotated_member() -> None:
    static, pl, _ = build(
        [
            Part("U1", at=(0, 0), half=HALF),
            Part("C1", at=(40 * MM, 0), half=(MM, 3 * MM)),
            Part("R9", at=(0, 60 * MM), half=HALF),
        ]
    )
    intent = group(["U1", "C1"])
    base = key(run(RULE, static, pl, intent=intent)[0])
    assert len(base) == 1
    for f in (translate, rotate90):
        s2, p2, _ = f((static, pl, Routing()))
        assert key(run(RULE, s2, p2, intent=intent)[0]) == base
    assert key(run(RULE, static, placed(pl, move_of(pl, 2, x=-90 * MM)), intent=intent)[0]) == base
    # a 45 degree member: the hull uses the rotated corners, exact integers
    rot = placed(pl, move_of(pl, 1, rot=45_000))
    assert run(RULE, static, rot, intent=intent)[0][0].measured != base[0][2]


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(-12, 12),
    st.integers(-12, 12),
    st.sampled_from([0, 90_000, 45_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, _ = build([Part(f"P{i}", at=(i * 3 * MM, 0), half=HALF) for i in range(4)])
    intent = {
        "groups": [
            *group(["P0", "P1", "P2"])["groups"],
            {**group(["P2", "P3"])["groups"][0], "id": "G2"},
        ]
    }
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    refs = [fp.ref for fp in res.static.footprints][:6]
    intent = group(refs)
    first, _ = run(RULE, res.static, res.placement, res.routing, intent=intent)
    again, _ = run(RULE, res.static, res.placement, res.routing, intent=intent)
    assert first == again


def test_shaping_pulls_a_group_inside_its_limit_and_is_never_reported() -> None:
    # two 2 x 2 mm parts 4 mm apart: hull 6 x 2 = 12 mm2 on a baseline of 8 mm2, inside every limit used here
    static, pl = two(4 * MM)
    closer = move_of(pl, 1, x=3 * MM)
    intent = group(["U1", "C1"])
    assert run(RULE, static, pl, intent=intent)[0] == []
    state = prepared(RULE, static, pl, intent=intent)
    assert RULE.delta_cost(state, closer).soft == 0.0  # the reported cost stays 0 under the limit
    assert RULE.shaping(state, closer) < 0.0  # packing tighter lowers the solver term


def test_shaping_is_stronger_for_a_smaller_group_limit() -> None:
    static, pl = two(4 * MM)
    closer = move_of(pl, 1, x=3 * MM)

    def drop(ratio: float) -> float:
        lim = {
            "id": "L1", "rule": "PROX-GROUP", "param": "max_spread_ratio", "value": ratio,
            "on": {"group": "groups/G1"}, "provenance": {"by": "human"}, "status": "approved",
        }  # fmt: skip
        intent = {**group(["U1", "C1"]), "limits": [lim]}
        return RULE.shaping(prepared(RULE, static, pl, intent=intent), closer)

    assert drop(1.6) < drop(3.0) < drop(8.0) < 0.0


def test_shaping_stops_at_the_limit() -> None:
    # beyond the limit only the reported cost moves; the shaping term is flat there
    static, pl = two(40 * MM)
    state = prepared(RULE, static, pl, intent=group(["U1", "C1"]))
    assert RULE.shaping(state, move_of(pl, 1, x=30 * MM)) == 0.0
    assert RULE.delta_cost(state, move_of(pl, 1, x=30 * MM)).soft < 0.0


def test_shaping_total_equals_sum_of_shaping_deltas() -> None:
    static, pl, _ = build([Part(f"P{i}", at=(i * 3 * MM, 0), half=HALF) for i in range(4)])
    intent = group(["P0", "P1", "P2", "P3"])
    moves = [move_of(pl, 3, x=5 * MM), move_of(pl, 0, y=4 * MM), move_of(pl, 2, x=-7 * MM, y=MM)]
    state = prepared(RULE, static, pl, intent=intent, weight=3.0)
    total = RULE.shaping_total(state)
    cur = pl
    for mv in moves:
        total += RULE.shaping(state, mv)
        state = RULE.apply(state, mv)
        cur = placed(cur, mv)
    assert abs(total - RULE.shaping_total(prepared(RULE, static, cur, intent=intent, weight=3.0))) < 1e-9
