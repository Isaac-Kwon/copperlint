"""HARD-KEEPOUT: exact limit cases, layer matching, pads, properties, delta == full, committed boards."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from hard_boards import MM, Part, build, move_of, pose_after, rect, run, smd_pad, tht_pad, totals
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Routing, RuleArea
from copperlint.rules.base import Move, RuleContext
from copperlint.rules.builtin.hard_keepout import HardKeepout, area_sides
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = HardKeepout()
ROOT = Path(__file__).resolve().parents[4]


def area(
    forbids: tuple[str, ...] = ("footprints",),
    layers: tuple[str, ...] = ("F.Cu",),
    name: str = "KO",
    poly=None,
    uuid: str | None = None,
) -> RuleArea:
    return RuleArea(
        name, layers, poly if poly is not None else rect(4 * MM, 4 * MM, 6 * MM, 6 * MM), forbids, uuid
    )


def part_left_of_area(delta: int, **kw: object) -> Part:
    """1 x 1 mm courtyard whose right edge is ``delta`` nm past the area's left edge (x = 4 mm)."""
    return Part("A", MM, MM, 4 * MM + delta - MM // 2, 5 * MM, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(("delta", "fires"), [(-1, False), (0, False), (1, True)])
def test_footprint_limit(delta: int, fires: bool) -> None:
    static, placement, _ = build([part_left_of_area(delta)], areas=[area()])
    vs, _ = run(RULE, static, placement)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.magnitude, v.discriminator, v.side, v.limit) == (MM, 1, "KO/top/fp", "top", 0)
        assert v.at == (4 * MM, 5 * MM)


def test_side_match_and_wildcards() -> None:
    p = part_left_of_area(500_000, side=1)
    static, placement, _ = build([p], areas=[area()])
    assert run(RULE, static, placement)[0] == []
    static, placement, _ = build([p], areas=[area(layers=("B.Cu",))])
    assert len(run(RULE, static, placement)[0]) == 1
    for layers in (("*.Cu",), ("F&B.Cu",), ("B.Cu", "F.Cu")):
        static, placement, _ = build([p], areas=[area(layers=layers)])
        assert len(run(RULE, static, placement)[0]) == 1
    static, placement, _ = build([p], areas=[area(layers=("In1.Cu",))])
    assert run(RULE, static, placement)[0] == []
    assert area_sides(area(layers=("In1.Cu",))) == ()


def test_pads_forbidden_smd_mount_side_only_tht_every_side() -> None:
    pads_area = area(("pads",), ("B.Cu",))
    smd = Part("A", MM, MM, 5 * MM, 5 * MM, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([smd], areas=[pads_area])
    assert run(RULE, static, placement)[0] == []
    tht = Part("A", MM, MM, 5 * MM, 5 * MM, pads=(tht_pad("1", 0, 0),))
    static, placement, _ = build([tht], areas=[pads_area])
    (v,), _ = run(RULE, static, placement)
    assert v.discriminator == "KO/bottom/pads" and v.side == "bottom"
    # an SMD part on the bottom does hit a B.Cu area
    smd_b = Part("A", MM, MM, 5 * MM, 5 * MM, side=1, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([smd_b], areas=[pads_area])
    assert len(run(RULE, static, placement)[0]) == 1


def test_footprint_and_pads_fire_independently() -> None:
    p = Part("A", MM, MM, 5 * MM, 5 * MM, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([p], areas=[area(("footprints", "pads"))])
    vs, _ = run(RULE, static, placement)
    assert sorted(v.discriminator for v in vs) == ["KO/top/fp", "KO/top/pads"]


def test_contained_courtyard_magnitude_is_the_way_out() -> None:
    p = Part("A", MM, MM, 4 * MM + MM // 2, 5 * MM)  # courtyard x 4..5, y 4.5..5.5 inside the 4..6 area
    static, placement, _ = build([p], areas=[area()])
    (v,), _ = run(RULE, static, placement)
    assert v.measured == MM * MM and v.magnitude == MM


def test_part_without_courtyard_or_pads_is_unknown_and_not_checked() -> None:
    p = Part("A", x=5 * MM, y=5 * MM, no_courtyard=True)
    static, placement, _ = build([p], areas=[area()])
    vs, ctx = run(RULE, static, placement)
    assert vs == [] and [(u.kind, u.refs) for u in ctx.unknowns] == [("courtyard_missing", ("A",))]
    assert RULE.instance_counts(static, placement, Routing(), {}, ctx, vs)[0] == 0


def test_stand_in_courtyard_is_checked_against_a_footprints_keepout() -> None:
    p = Part("A", x=5 * MM, y=5 * MM, no_courtyard=True, pads=(smd_pad("1", 0, 0),))
    static, placement, _ = build([p], areas=[area()])
    vs, ctx = run(RULE, static, placement)
    assert [v.discriminator for v in vs] == ["KO/top/fp"] and not ctx.unknowns
    assert RULE.instance_counts(static, placement, Routing(), {}, ctx, vs)[0] == 1


def test_area_named_after_its_own_footprint_is_exempt() -> None:
    p = Part("MH1", 3 * MM, 3 * MM, 5 * MM, 5 * MM)
    static, placement, _ = build([p], areas=[area(name="MH1")])
    assert run(RULE, static, placement)[0] == []
    static, placement, _ = build([p], areas=[area(name="OTHER")])
    assert len(run(RULE, static, placement)[0]) == 1


def test_duplicate_names_get_distinct_discriminators() -> None:
    a1 = area(name="K", uuid="u1")
    a2 = area(name="K", uuid="u2", poly=rect(4 * MM, 6 * MM, 6 * MM, 8 * MM))
    p = Part("A", 4 * MM, 4 * MM, 5 * MM, 6 * MM)
    static, placement, _ = build([p], areas=[a1, a2])
    discs = sorted(v.discriminator for v in run(RULE, static, placement)[0])
    assert discs == ["K@u1/top/fp", "K@u2/top/fp"]
    unnamed = area(name="")
    static, placement, _ = build([p], areas=[unnamed])
    assert run(RULE, static, placement)[0][0].discriminator == "area0/top/fp"


def test_fix_and_hint() -> None:
    static, placement, _ = build([part_left_of_area(300_000)], areas=[area()])
    (v,), ctx = run(
        RULE, static, placement, facts={"components": [{"id": static.footprints[0].key, "role": "passive"}]}
    )
    # run() builds its own context; the facts reach the rule through it
    fixes = RULE.fix_actions(v)
    assert [f.tool for f in fixes] == ["move_out", "flip", "legalise"]
    assert fixes[0].args["dx_mm"] == -0.301 and fixes[0].args["dy_mm"] == 0
    assert "inside keepout 'KO'" in RULE.hint(v)
    (v,), _ = run(
        RULE, static, placement, facts={"components": [{"id": static.footprints[0].key, "role": "connector"}]}
    )
    assert [f.tool for f in RULE.fix_actions(v)] == ["move_out", "legalise"]
    static, placement, _ = build([part_left_of_area(300_000)], areas=[area(layers=("*.Cu",))])
    (v,), _ = run(RULE, static, placement)
    assert [f.tool for f in RULE.fix_actions(v)] == [
        "move_out",
        "legalise",
    ]  # area on both sides: flip does not help


# ----------------------------------------------------------------------------- properties


def _areas() -> list[RuleArea]:
    return [
        area(name="K1"),
        area(("footprints", "pads"), ("*.Cu",), "K2", rect(8 * MM, 0, 10 * MM, 3 * MM)),
        area(("pads",), ("B.Cu",), "K3", rect(0, 6 * MM, 3 * MM, 9 * MM)),
    ]


def _scene() -> list[Part]:
    parts = [
        Part(
            f"R{k}",
            2 * MM,
            MM,
            MM + (k % 4) * 2_500_000,
            MM + (k // 4) * 2_200_000,
            pads=(smd_pad("1", 0, 0),),
        )
        for k in range(12)
    ]
    parts.append(Part("J1", 2 * MM, 2 * MM, 9 * MM, 8 * MM, pads=(tht_pad("1", 0, 0),)))
    return parts


def _key(vs: list) -> list[tuple]:
    return [(v.ids, v.discriminator, v.measured, v.magnitude) for v in vs]


def test_translation_and_quarter_turn_invariance() -> None:
    parts = _scene()
    s, p, _ = build(parts, areas=_areas())
    base = _key(run(RULE, s, p)[0])
    assert base
    dx, dy = 1_234_567, -7_654_321
    shifted = [dataclasses.replace(q, x=q.x + dx, y=q.y + dy) for q in parts]
    moved_areas = [
        dataclasses.replace(a, polygon=type(a.polygon)(a.polygon.pts + [dx, dy])) for a in _areas()
    ]
    s1, p1, _ = build(shifted, areas=moved_areas)
    assert _key(run(RULE, s1, p1)[0]) == base
    turned = [dataclasses.replace(q, x=q.y, y=-q.x, rot=(q.rot + 90_000) % 360_000) for q in parts]
    turned_areas = [
        dataclasses.replace(a, polygon=type(a.polygon)(a.polygon.pts[:, ::-1] * [1, -1])) for a in _areas()
    ]
    s2, p2, _ = build(turned, areas=turned_areas)
    assert [(i, d.split("/", 1)[1], m, g) for i, d, m, g in _key(run(RULE, s2, p2)[0])] == [
        (i, d.split("/", 1)[1], m, g) for i, d, m, g in base
    ]


def test_moving_an_uninvolved_part_changes_nothing() -> None:
    s, p, _ = build(_scene(), areas=_areas())
    base = {v.ids + (v.discriminator,): v.magnitude for v in run(RULE, s, p)[0]}
    i = next(k for k, fp in enumerate(s.footprints) if fp.ref == "R11")
    p2 = p.with_pose(i, x=int(p.x[i]) + 50_000)
    after = {v.ids + (v.discriminator,): v.magnitude for v in run(RULE, s, p2)[0]}
    for k, v in base.items():
        if k[0] != s.footprints[i].key:
            assert after[k] == v


def test_perturbation_dragging_into_a_keepout_adds_one() -> None:
    parts = [Part("A", MM, MM, 1 * MM, 1 * MM)]
    s, p, _ = build(parts, areas=[area()])
    assert run(RULE, s, p)[0] == []
    p2 = p.with_pose(0, x=5 * MM, y=5 * MM)
    assert len(run(RULE, s, p2)[0]) == 1


moves_strategy = st.lists(
    st.tuples(
        st.integers(0, 12),
        st.integers(-2 * MM, 13 * MM),
        st.integers(-2 * MM, 12 * MM),
        st.sampled_from([0, 90_000, 45_000, 30_500]),
        st.sampled_from([0, 0, 1]),
        st.integers(0, 12),
        st.booleans(),
    ),
    min_size=1,
    max_size=12,
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(moves_strategy)
def test_full_evaluation_equals_sum_of_deltas(moves: list[tuple]) -> None:
    static, placement, routing = build(_scene(), areas=_areas())
    ctx = RuleContext(RULE.id, 0.0, {})
    state = RULE.prepare(static, placement, routing, {}, ctx)
    cur = totals(RULE.violations(static, placement, routing, {}, ctx))
    for a, x, y, rot, side, b, swap in moves:
        if swap and a != b:
            mv = Move(
                (a, b),
                (int(placement.x[b]), int(placement.x[a])),
                (int(placement.y[b]), int(placement.y[a])),
                (int(placement.rot[a]), int(placement.rot[b])),
                (int(placement.side[a]), int(placement.side[b])),
            )
        else:
            mv = move_of(placement, a, x, y, rot, side)
        d = RULE.delta_cost(state, mv)
        state = RULE.apply(state, mv)
        placement = pose_after(placement, mv)
        new = totals(RULE.violations(static, placement, routing, {}, ctx))
        assert (new[0] - cur[0], new[1] - cur[1]) == (d.hard_count, d.hard_magnitude)
        cur = new


def test_no_areas_gives_zero_delta() -> None:
    static, placement, routing = build(_scene())
    ctx = RuleContext(RULE.id, 0.0, {})
    state = RULE.prepare(static, placement, routing, {}, ctx)
    assert RULE.delta_cost(state, move_of(placement, 0, 0, 0)) == RULE.delta_cost(
        state, move_of(placement, 1, 5, 5)
    )
    assert RULE.violations(static, placement, routing, {}, ctx) == []


BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_smoke_and_determinism(name: str) -> None:
    from copperlint.io.kicad_file.reader import load_board

    res = load_board(ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb")
    a, _ = run(RULE, res.static, res.placement)
    b, _ = run(RULE, res.static, res.placement)
    assert a == b
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    body = lint_body(res.static, res.placement, res.routing, {}, {}, ruleset)
    assert body == lint_body(res.static, res.placement, res.routing, {}, {}, ruleset)
    assert "HARD-KEEPOUT" in body["summary"]["by_rule"]
