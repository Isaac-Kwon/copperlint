import math
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Outline, Placement
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.builtin.hpwl import Hpwl
from copperlint.rules.registry import REGISTRY

RULE = Hpwl()
ROOT = Path(__file__).resolve().parents[4]


def two_pads(dx: int, dy: int, net: str = "A") -> list[Part]:
    return [Part("R1", [("1", 0, 0, net)]), Part("R2", [("1", 0, 0, net)], at=(dx, dy))]


def norm_of(static, n_pins: list[int]) -> float:  # type: ignore[no-untyped-def]
    area = sum(4 * 500_000 * 500_000 for _ in static.footprints)
    return math.fsum(math.sqrt(n) for n in n_pins) * math.isqrt(area) / 2


def test_registered() -> None:
    assert "HPWL" in REGISTRY


def test_two_pad_net_manhattan() -> None:
    static, pl, _ = build(two_pads(3 * MM, 4 * MM))
    vs, _ = run(RULE, static, pl)
    assert len(vs) == 1 and vs[0].measured == 7 * MM and vs[0].limit is None and vs[0].ids == ()
    assert vs[0].cost == pytest.approx(7 * MM / norm_of(static, [2]), rel=1e-12)
    assert vs[0].discriminator == "total" and vs[0].nets == ("A",)


def test_one_nm_exact() -> None:
    static, pl, _ = build(two_pads(1, 0))
    vs, _ = run(RULE, static, pl)
    assert vs[0].measured == 1


def test_three_pad_bbox_and_normaliser() -> None:
    parts = [
        Part("R1", [("1", 0, 0, "A")]),
        Part("R2", [("1", 0, 0, "A")], at=(2 * MM, MM)),
        Part("R3", [("1", 0, 0, "A")], at=(1 * MM, 5 * MM)),
    ]
    static, pl, _ = build(parts)
    vs, _ = run(RULE, static, pl)
    assert vs[0].measured == (2 + 5) * MM
    assert vs[0].cost == pytest.approx(7 * MM / norm_of(static, [3]), rel=1e-12)
    assert vs[0].at == (MM, 5 * MM // 2)


def test_plane_and_single_pad_nets_are_ignored() -> None:
    parts = [
        Part("R1", [("1", 0, 0, "GND"), ("2", MM, 0, "S")]),
        Part("R2", [("1", 0, 0, "GND"), ("2", MM, 0, "unconnected-(R2-Pad2)")], at=(9 * MM, 0)),
    ]
    static, pl, _ = build(parts)
    vs, _ = run(RULE, static, pl)
    assert vs == []


def test_critical_net_doubles_only_that_net() -> None:
    parts = [
        Part("R1", [("1", 0, 0, "A"), ("2", 0, MM, "B")]),
        Part("R2", [("1", 0, 0, "A"), ("2", 0, MM, "B")], at=(3 * MM, 0)),
    ]
    static, pl, _ = build(parts)
    base = run(RULE, static, pl)[0][0]
    intent = {"net_classes": [{"id": "c", "status": "approved", "nets": ["A"], "critical": True}]}
    crit = run(RULE, static, pl, intent=intent)[0][0]
    assert base.measured == 6 * MM and crit.measured == 9 * MM
    proposed = {"net_classes": [{"id": "c", "status": "proposed", "nets": ["A"], "critical": True}]}
    assert run(RULE, static, pl, intent=proposed)[0][0].measured == 6 * MM


def test_rotation_by_90_degrees_hand_value() -> None:
    parts = [Part("R1", [("1", 0, 0, "A")]), Part("R2", [("1", MM, 0, "A")], at=(0, 0))]
    static, pl, _ = build(parts)
    assert run(RULE, static, pl)[0][0].measured == MM
    # R(90 deg) maps (1 mm, 0) to (0, -1 mm); R1 pad at the origin: still 1 mm
    rot = pl.with_pose(1, rot=90_000)
    assert run(RULE, static, rot)[0][0].measured == MM
    moved = pl.with_pose(0, x=2 * MM)  # R1 pad (2, 0), R2 pad (1, 0) -> 1 mm; rotated R2 pad (0, -1) -> 3 mm
    assert run(RULE, static, moved)[0][0].measured == MM
    assert run(RULE, static, moved.with_pose(1, rot=90_000))[0][0].measured == 3 * MM


def test_perturbation_far_move_raises_cost() -> None:
    static, pl, _ = build(two_pads(3 * MM, 0))
    near = run(RULE, static, pl)[0][0].cost or 0.0
    far = run(RULE, static, pl.with_pose(1, x=23 * MM))[0][0].cost or 0.0
    assert far > near


def test_translation_and_outline_invariance_and_scale() -> None:
    parts = two_pads(3 * MM, 4 * MM) + [Part("R3", [("1", 0, 0, "A"), ("2", 0, MM, "B")], at=(MM, 2 * MM))]
    static, pl, _ = build(parts)
    base = run(RULE, static, pl)[0][0]
    shifted = Placement(pl.x + 1_234_567, pl.y - 7_654_321, pl.rot, pl.side, pl.locked, pl.outline)
    s = run(RULE, static, shifted)[0][0]
    assert (s.measured, s.cost) == (base.measured, base.cost)
    grown = Placement(
        pl.x, pl.y, pl.rot, pl.side, pl.locked, Outline(pl.outline.outer.__class__(pl.outline.outer.pts * 2))
    )
    assert run(RULE, static, grown)[0][0].cost == base.cost
    # scale x2: poses and courtyards
    big = [
        Part(
            p.ref, [(n, 2 * x, 2 * y, k) for n, x, y, k in p.pads], (2 * p.at[0], 2 * p.at[1]), half=(MM, MM)
        )
        for p in parts
    ]
    sb, pb, _ = build(big)
    scaled = run(RULE, sb, pb)[0][0]
    assert scaled.measured == 2 * base.measured
    assert scaled.cost == pytest.approx(base.cost, rel=2e-6)  # L0 is an integer isqrt (error ~ 1 nm of L0)


def test_courtyard_missing_falls_back_to_the_pad_boxes() -> None:
    parts = [Part("R1", [("1", 0, 0, "A")], half=None), Part("R2", [("1", 0, 0, "A")], at=(MM, 0), half=None)]
    static, pl, _ = build(parts)
    vs, ctx = run(RULE, static, pl)
    assert len(vs) == 1 and ctx.unknowns == []
    area = 2 * 300_000 * 300_000  # one 0.3 mm pad per part
    assert vs[0].cost == pytest.approx(MM / (math.isqrt(area) / 2 * math.sqrt(2)), rel=1e-12)
    assert RULE.delta_cost(prepared(RULE, static, pl), move_of(pl, 0, x=5)).soft != 0.0
    # a part without a courtyard counts its pad box next to the courtyards of the others
    mixed = [Part("R1", [("1", 0, 0, "A")]), Part("R2", [("1", 0, 0, "A")], at=(MM, 0), half=None)]
    s2, p2, _ = build(mixed)
    l0 = math.isqrt(MM * MM + 300_000 * 300_000)
    assert run(RULE, s2, p2)[0][0].cost == pytest.approx(MM / (l0 / 2 * math.sqrt(2)), rel=1e-9)


def test_l0_falls_back_to_the_outline_when_nothing_has_an_area() -> None:
    from copperlint.rules.builtin._soft_common import courtyard_l0

    static, pl, _ = build([Part("R1", [], half=None)])
    assert courtyard_l0(static) == 0
    assert courtyard_l0(static, pl.outline) == 200 * MM  # a 200 mm square outline


def test_the_l0_fallback_does_not_depend_on_the_pose() -> None:
    parts = [Part("R1", [("1", 0, 0, "A")], half=None), Part("R2", [("1", 0, 0, "A")], at=(MM, 0), half=None)]
    static, pl, _ = build(parts)
    a = prepared(RULE, static, pl)
    b = prepared(RULE, static, pl.with_pose(0, x=7 * MM, y=3 * MM, rot=90_000))
    assert a.norm == b.norm > 0  # type: ignore[attr-defined]


def test_missing_facts_listed_as_unknown() -> None:
    static, pl, _ = build(two_pads(MM, 0))
    vs, ctx = run(RULE, static, pl, facts={})
    assert len(vs) == 1 and ctx.unknowns and ctx.unknowns[0].kind == "facts"


def test_fix_and_hint() -> None:
    static, pl, _ = build(two_pads(3 * MM, 4 * MM))
    v = run(RULE, static, pl)[0][0]
    assert [f.tool for f in RULE.fix_actions(v)] == ["run_placer"] and "HPWL" in RULE.hint(v)


MOVE = st.tuples(
    st.integers(0, 4),
    st.integers(-9, 9),
    st.integers(-9, 9),
    st.sampled_from([0, 90_000, 180_000, 270_000, 30_500]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    parts = [
        Part("R1", [("1", 0, 0, "A"), ("2", MM, 0, "B")], at=(0, 0)),
        Part("R2", [("1", 0, 0, "A"), ("2", MM, MM // 3, "C")], at=(3 * MM, MM)),
        Part("R3", [("1", 0, 0, "B"), ("2", -MM, 0, "C"), ("3", 0, MM, "A")], at=(-2 * MM, 4 * MM)),
        Part("R4", [("1", 0, 0, "C"), ("2", 0, MM, "GND")], at=(5 * MM, -3 * MM)),
        Part("R5", [("1", 0, 0, "B"), ("2", MM, 0, "GND")], at=(-4 * MM, -2 * MM)),
    ]
    static, pl, _ = build(parts)
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    facts = simple_facts(res.static)
    a, _ = run(RULE, res.static, res.placement, res.routing, facts=facts)
    b, _ = run(RULE, res.static, res.placement, res.routing, facts=facts)
    assert a == b and len(a) <= 1
    if a:
        assert a[0].cost is not None and a[0].cost > 0


def test_a_pin_of_a_part_off_the_board_is_left_out() -> None:
    parts = [*two_pads(3 * MM, 0), Part("R3", [("1", 0, 0, "A")], at=(0, 4 * MM))]
    static, pl, _ = build(parts)
    on = run(RULE, static, pl)[0][0]
    assert on.measured == 7 * MM and "off_board" not in on.extra
    off = run(RULE, static, pl.with_pose(2, x=300 * MM))[0][0]
    assert off.measured == 3 * MM and off.extra == {"off_board": 1}
    assert prepared(RULE, static, pl).norm == prepared(RULE, static, pl.with_pose(2, x=300 * MM)).norm  # type: ignore[attr-defined]
    assert run(RULE, static, pl.with_pose(1, x=300 * MM).with_pose(2, x=300 * MM))[0] == []


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.tuples(st.integers(0, 2), st.sampled_from([-300, -100, 0, 5, 100, 300])), max_size=10))
def test_full_equals_sum_of_deltas_across_the_outline(seq: list[tuple[int, int]]) -> None:
    static, pl, _ = build([*two_pads(3 * MM, 0), Part("R3", [("1", 0, 0, "A")], at=(0, 4 * MM))])
    check_deltas(RULE, static, pl, [move_of(pl, r, x=x * MM) for r, x in seq])


def test_outline_allowed_matches_the_part_key_exactly(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from copperlint.rules.builtin import _soft_common

    static, _, _ = build([Part("R1", [("1", 0, 0, "A")]), Part("R10", [("1", 0, 0, "A")])])
    keys = {fp.ref: fp.key for fp in static.footprints}
    row = SimpleNamespace(rule="HARD-OUTLINE", key=f"part:{keys['R1']}")
    prefix = SimpleNamespace(rule="HARD-OUTLINE", key=f"part:{keys['R10']}X")
    other = SimpleNamespace(rule="HARD-KEEPOUT", key=f"part:{keys['R10']}")
    monkeypatch.setattr(
        _soft_common, "resolve_allowances", lambda *a: SimpleNamespace(rows=(row, prefix, other))
    )
    assert _soft_common.outline_allowed(static, {"limits": [1]}) == frozenset({keys["R1"]})
