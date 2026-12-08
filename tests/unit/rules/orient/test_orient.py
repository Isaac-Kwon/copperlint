from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from perturb import rotate90, translate
from soft_board_builder import MM, Part, build, check_deltas, move_of, placed, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Routing
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Violation
from copperlint.rules.builtin.orient import Orient
from copperlint.rules.registry import REGISTRY

RULE = Orient()
ROOT = Path(__file__).resolve().parents[4]


def row(n: int, rots: list[int], sides: list[int] | None = None) -> tuple[BoardStatic, Any, dict[str, Any]]:
    """``n`` diodes in a row; ``rots[i]`` is the rotation of part i in millidegrees."""
    sides = sides or [0] * n
    static, pl, _ = build([Part(f"D{i}", at=(i * 3 * MM, 0), rot=rots[i], side=sides[i]) for i in range(n)])
    facts = simple_facts(static, {fp.key: {"role": "diode"} for fp in static.footprints})
    return static, pl, facts


def test_registered() -> None:
    assert REGISTRY.get("ORIENT").tier == "SOFT"


def test_one_reversed_part_in_a_row_of_four() -> None:
    static, pl, facts = row(4, [0, 0, 180_000, 0])
    vs, _ = run(RULE, static, pl, facts=facts)
    (v,) = vs
    assert (v.refs, v.measured, v.limit, v.unit, v.cost, v.discriminator) == (
        ("D2",), 180_000, 0, "deg", 1.0, "orient"
    )  # fmt: skip
    assert v.side == "top" and v.at == (6 * MM, 0)
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "rotate" and fix.args == {"ref": "D2", "rot_deg": 0.0}
    assert "D2" in RULE.hint(v)


def test_two_of_five_reversed_and_ties_and_share() -> None:
    static, pl, facts = row(6, [0, 90_000, 0, 0, 90_000, 0])
    assert [v.refs for v in run(RULE, static, pl, facts=facts)[0]] == [("D1",), ("D4",)]
    # 3 of 5 = 0.6 < 0.66: quiet at the default, fires when the share is relaxed
    static, pl, facts = row(5, [0, 0, 0, 90_000, 90_000])
    assert run(RULE, static, pl, facts=facts)[0] == []
    assert len(run(RULE, static, pl, facts=facts, params={"min_share": 0.6})[0]) == 2
    # a tie never fires
    static, pl, facts = row(4, [0, 0, 90_000, 90_000])
    assert run(RULE, static, pl, facts=facts, params={"min_share": 0.5})[0] == []


def test_sides_are_separate_classes() -> None:
    static, pl, facts = row(4, [0, 0, 0, 180_000], [0, 0, 0, 1])
    assert run(RULE, static, pl, facts=facts)[0] == []
    static, pl, facts = row(6, [0, 0, 0, 0, 90_000, 90_000], [0, 0, 0, 0, 1, 1])
    assert run(RULE, static, pl, facts=facts)[0] == []


def test_step_rounds_to_the_nearest_orientation() -> None:
    static, pl, facts = row(4, [0, 0, 0, 40_000])
    assert run(RULE, static, pl, facts=facts)[0] == []  # 40 degrees is nearest to 0 at a 90 degree step
    assert len(run(RULE, static, pl, facts=facts, params={"step_deg": 10.0})[0]) == 1


def test_roles_dnp_and_polarised_caps() -> None:
    static, pl, facts = row(4, [0, 0, 180_000, 0])
    plain = simple_facts(static)  # no role: nothing is polarised
    vs, ctx = run(RULE, static, pl, facts=plain)
    assert vs == [] and ctx.not_applicable_reason is not None
    assert len(run(RULE, static, pl, facts=facts, params={"roles": "diode,ic"})[0]) == 1
    static, pl, _ = build(
        [
            Part(f"D{i}", at=(i * 3 * MM, 0), rot=r, attrs=a)
            for i, (r, a) in enumerate([(0, ()), (0, ()), (180_000, ("dnp",)), (0, ())])
        ]
    )
    facts = simple_facts(static, {fp.key: {"role": "diode"} for fp in static.footprints})
    assert run(RULE, static, pl, facts=facts)[0] == []
    caps = [replace(fp, lib_id="Capacitor_Tantalum_SMD:CP_EIA-3216-18") for fp in static.footprints]
    static2 = replace(static, footprints=tuple(caps))
    pl2 = placed(pl, move_of(pl, 2, rot=180_000))
    facts2 = simple_facts(static2, {fp.key: {"role": "passive"} for fp in static2.footprints})
    assert run(RULE, static2, pl2, facts=facts2)[0] == []  # the reversed one is DNP
    pl3 = placed(placed(pl, move_of(pl, 2, rot=0)), move_of(pl, 3, rot=180_000))
    static3 = replace(static2, footprints=tuple(replace(fp, attributes=()) for fp in caps))
    assert len(run(RULE, static3, pl3, facts=facts2)[0]) == 1
    assert run(RULE, static3, pl3, facts=facts2, params={"roles": "diode"})[0] == []


def test_peer_distance_gate_is_inclusive() -> None:
    static, pl, facts = row(4, [0, 0, 180_000, 0])  # D2 is 3 mm from D1 and D3
    assert len(run(RULE, static, pl, facts=facts, params={"max_peer_mm": 3.0})[0]) == 1
    assert run(RULE, static, pl, facts=facts, params={"max_peer_mm": 2.999999})[0] == []


def test_bidirectional_parts_are_left_out() -> None:
    static, pl, facts = row(4, [0, 0, 180_000, 0])
    for fp_i, text in ((2, "TVS-BI"), (2, "SMAJ_BIDIR")):
        fps = list(static.footprints)
        fps[fp_i] = replace(fps[fp_i], fields=(("Value", text),))
        s2 = replace(static, footprints=tuple(fps))
        assert (
            run(RULE, s2, pl, facts=simple_facts(s2, {f.key: {"role": "diode"} for f in s2.footprints}))[0]
            == []
        )
    fps = [replace(f, fields=(("Value", "BAT54"),)) for f in static.footprints]
    s3 = replace(static, footprints=tuple(fps))
    assert (
        len(run(RULE, s3, pl, facts=simple_facts(s3, {f.key: {"role": "diode"} for f in s3.footprints}))[0])
        == 1
    )


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.measured, v.cost, v.side) for v in vs)


def test_translation_rotation_far_move_and_renaming_change_nothing() -> None:
    static, pl, facts = row(5, [0, 0, 180_000, 0, 0])
    base = key(run(RULE, static, pl, facts=facts)[0])
    assert len(base) == 1
    s2, p2, _ = translate((static, pl, Routing()))
    assert key(run(RULE, s2, p2, facts=facts)[0]) == base
    s3, p3, _ = rotate90((static, pl, Routing()))
    assert key(run(RULE, s3, p3, facts=facts)[0]) == base
    far = placed(pl, move_of(pl, 0, x=500 * MM, y=500 * MM))
    assert key(run(RULE, static, far, facts=facts)[0]) == base


MOVE = st.tuples(
    st.integers(0, 4),
    st.integers(-6, 6),
    st.integers(-6, 6),
    st.sampled_from([0, 90_000, 180_000, 45_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=10))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, facts = row(5, [0, 0, 90_000, 0, 0])
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, facts=facts)


def test_counts() -> None:
    static, pl, facts = row(4, [0, 0, 180_000, 0])
    vs, ctx = run(RULE, static, pl, facts=facts)
    from copperlint.rules.base import RuleContext

    c = RuleContext("ORIENT", 1.0, {}, facts=facts)
    assert RULE.instance_counts(static, pl, Routing(), {}, c, vs) == (4, 1)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    from copperlint.pipeline import board_facts

    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    facts = board_facts(path)
    first, _ = run(RULE, res.static, res.placement, res.routing, facts=facts)
    again, _ = run(RULE, res.static, res.placement, res.routing, facts=facts)
    assert first == again
