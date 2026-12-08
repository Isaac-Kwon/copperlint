from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from perturb import rotate90, translate
from soft_board_builder import MM, Part, build, check_deltas, move_of, placed, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Routing
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Violation
from copperlint.rules.builtin.therm_sep import ThermSep
from copperlint.rules.registry import REGISTRY

RULE = ThermSep()
ROOT = Path(__file__).resolve().parents[4]
HALF = (MM, MM)  # 2 x 2 mm courtyards


def pair(limit: float | None = 5.0, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "T1",
        "source": "U1",
        "sensitive": "Y1",
        "status": "approved",
        "provenance": {"source": "test"},
        **extra,
    }
    if limit is not None:
        entry["min_distance_mm"] = limit
    return {"thermal_pairs": [entry]}


def board(dx: int, **kw: Any) -> tuple[Any, Any]:
    static, pl, _ = build(
        [
            Part("U1", at=(0, 0), half=HALF),
            Part("Y1", at=(dx, 0), half=HALF, **kw),
            Part("R1", at=(0, 40 * MM)),
        ]
    )
    return static, pl


def test_registered() -> None:
    assert REGISTRY.get("THERM-SEP").tier == "SOFT"


@pytest.mark.parametrize(("extra", "fires"), [(-1, True), (0, False), (1, False)])
def test_limit_is_strict_to_the_nanometre(extra: int, fires: bool) -> None:
    static, pl = board(2 * MM + 5 * MM + extra)  # gap = 5 mm + extra
    vs, _ = run(RULE, static, pl, intent=pair())
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.discriminator) == (5 * MM - 1, 5 * MM, "mm", "pair:T1")
        assert v.cost == pytest.approx(1 / (5 * MM))
        assert v.refs == ("U1", "Y1")


def test_touching_and_overlapping_courtyards_cost_one() -> None:
    for dx in (2 * MM, MM):
        static, pl = board(dx)
        (v,) = run(RULE, static, pl, intent=pair())[0]
        assert v.measured == 0 and v.cost == 1.0
    static, pl = board(MM // 2, side=1)  # a bottom part under the source
    (v,) = run(RULE, static, pl, intent=pair())[0]
    assert v.measured == 0 and v.side == "both"


def test_param_default_and_entry_override() -> None:
    static, pl = board(2 * MM + 6 * MM)  # gap 6 mm
    assert [v.limit for v in run(RULE, static, pl, intent=pair(limit=None))[0]] == [8 * MM]
    assert run(RULE, static, pl, intent=pair(limit=None), params={"min_distance_mm": 4.0})[0] == []
    assert run(RULE, static, pl, intent=pair(limit=5.0))[0] == []


def test_not_applicable_unknown_dnp_and_same_part() -> None:
    static, pl = board(3 * MM)
    vs, ctx = run(RULE, static, pl, intent={})
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, ctx = run(
        RULE, static, pl, intent={"thermal_pairs": [{**pair()["thermal_pairs"][0], "status": "proposed"}]}
    )
    assert ctx.not_applicable_reason is not None
    vs, ctx = run(RULE, static, pl, intent=pair(sensitive="NOPE"))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["THERM-SEP:token"]
    assert run(RULE, static, pl, intent=pair(sensitive="U1"))[1].not_applicable_reason is not None
    static, pl = board(3 * MM, attrs=("dnp",))
    assert run(RULE, static, pl, intent=pair())[0] == []


def test_fix_nudges_the_sensitive_part_by_the_shortfall() -> None:
    static, pl = board(2 * MM + 3 * MM)  # gap 3 mm, limit 5
    (v,) = run(RULE, static, pl, intent=pair())[0]
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "nudge" and fix.args == {"ref": "Y1", "dx_mm": 2.0, "dy_mm": 0.0}
    assert "Y1" in RULE.hint(v)
    static, pl = board(2 * MM + 3 * MM, locked=True)
    (v,) = run(RULE, static, pl, intent=pair())[0]
    assert RULE.fix_actions(v)[0].args["ref"] == "U1" and RULE.fix_actions(v)[0].args["dx_mm"] == -2.0


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.discriminator, v.measured, v.limit, v.cost) for v in vs)


def test_translation_rotation_and_far_part_change_nothing() -> None:
    static, pl = board(2 * MM + 3 * MM)
    base = key(run(RULE, static, pl, intent=pair())[0])
    assert len(base) == 1
    for f in (translate, rotate90):
        s2, p2, r2 = f((static, pl, Routing()))
        assert key(run(RULE, s2, p2, r2, intent=pair())[0]) == base
    far = placed(pl, move_of(pl, 2, x=-30 * MM, y=-30 * MM))
    assert key(run(RULE, static, far, intent=pair())[0]) == base


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(-8, 8),
    st.integers(-8, 8),
    st.sampled_from([0, 90_000, 45_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, _ = build(
        [
            Part("U1", at=(0, 0), half=HALF),
            Part("Y1", at=(6 * MM, 0), half=HALF),
            Part("R1", at=(0, 6 * MM), half=HALF),
        ]
    )
    intent = {
        "thermal_pairs": [
            *pair(limit=5.0)["thermal_pairs"],
            {
                "id": "T2",
                "source": "U1",
                "sensitive": "R1",
                "min_distance_mm": 4.0,
                "status": "approved",
                "provenance": {"source": "test"},
            },
        ]
    }
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    refs = [fp.ref for fp in res.static.footprints][:2]
    intent = {
        "thermal_pairs": [
            {
                "id": "T1",
                "source": refs[0],
                "sensitive": refs[1],
                "status": "approved",
                "provenance": {"source": "test"},
            }
        ]
    }
    first, _ = run(RULE, res.static, res.placement, res.routing, intent=intent)
    again, _ = run(RULE, res.static, res.placement, res.routing, intent=intent)
    assert first == again
