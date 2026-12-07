from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Param
from copperlint.rules.builtin import dfa_space
from copperlint.rules.builtin.dfa_space import DfaSpace
from copperlint.rules.registry import REGISTRY

RULE = DfaSpace()
ROOT = Path(__file__).resolve().parents[4]
HALF = (MM // 2, MM // 2)
DEFAULT_K = dfa_space.PARAMS["k"]
ORIGINAL = dict(dfa_space.PARAMS)


@pytest.fixture(autouse=True)
def unit_k(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hand-checkable numbers: height term on, k = 1, 1 mm minimum difference (the shipped defaults are
    corpus values, tested separately)."""
    monkeypatch.setitem(dfa_space.PARAMS, "k", Param(1.0, "none", "test"))  # type: ignore[index]
    monkeypatch.setitem(dfa_space.PARAMS, "height_term", Param(True, "none", "test"))  # type: ignore[index]
    monkeypatch.setitem(dfa_space.PARAMS, "min_dh_mm", Param(1.0, "mm", "test"))  # type: ignore[index]


def pair(
    gap: int, h1: float | None, h2: float | None, *, side: int = 0
) -> tuple[object, Placement, dict[str, object]]:
    """Two 1 mm courtyards ``gap`` nm apart; heights in mm via the facts."""
    parts = [Part("A1", at=(0, 0), half=HALF, side=side), Part("B1", at=(MM + gap, 0), half=HALF, side=side)]
    static, pl, _ = build(parts)
    comps = {
        fp.key: {"height_mm": h, "height_source": "field" if h is not None else "none"}
        for fp, h in zip(static.footprints, (h1, h2), strict=True)
    }
    return static, pl, simple_facts(static, comps)


def fab(value_mm: float) -> dict[str, object]:
    return {
        "values": {
            "min_component_spacing": {
                "unit": "mm",
                "preferred": value_mm,
                "source": {"title": "t", "retrieved": "2026-01-01"},
            }
        }
    }


def test_registered() -> None:
    assert "DFA-SPACE" in REGISTRY


@pytest.mark.parametrize(("gap", "fires"), [(4 * MM - 1, True), (4 * MM, False), (4 * MM + 1, False)])
def test_height_shadow_limit_plus_minus_one_nm(gap: int, fires: bool) -> None:
    static, pl, facts = pair(gap, 5.0, 1.0)
    vs, _ = run(RULE, static, pl, facts=facts)  # type: ignore[arg-type]
    assert bool(vs) is fires
    if fires:
        v = vs[0]
        assert (v.measured, v.limit, v.discriminator, v.side) == (4 * MM - 1, 4 * MM, "cy/top", "top")
        assert v.cost == pytest.approx(1 / (4 * MM), rel=1e-12)
        assert v.ids == tuple(sorted(v.ids))


def test_small_height_difference_has_no_shadow_term() -> None:
    static, pl, facts = pair(MM // 2, 1.9, 1.0)
    assert run(RULE, static, pl, facts=facts)[0] == []  # type: ignore[arg-type]
    static, pl, facts = pair(MM // 2, 2.0, 1.0)
    assert len(run(RULE, static, pl, facts=facts)[0]) == 1  # type: ignore[arg-type]


def test_unknown_height_gives_unknown_not_a_term() -> None:
    static, pl, facts = pair(MM, None, 9.0)
    vs, ctx = run(RULE, static, pl, facts=facts)  # type: ignore[arg-type]
    assert vs == [] and [(u.kind, u.refs) for u in ctx.unknowns] == [("height", ("A1",))]
    # out of the broad-phase reach: not listed
    static, pl, facts = pair(30 * MM, None, 9.0)
    assert run(RULE, static, pl, facts=facts)[1].unknowns == []  # type: ignore[arg-type]


@pytest.mark.parametrize(("gap", "fires"), [(300_000 - 1, True), (300_000, False), (300_000 + 1, False)])
def test_fab_spacing_courtyard_basis(gap: int, fires: bool) -> None:
    static, pl, facts = pair(gap, None, None)
    vs, ctx = run(RULE, static, pl, facts=facts, fab=fab(0.3))  # type: ignore[arg-type]
    assert bool(vs) is fires
    assert ctx.fab_applied["min_component_spacing"]["value"] == 0.3


def test_no_fab_value_and_no_heights_never_fires_and_records_no_fab() -> None:
    static, pl, facts = pair(0, 3.0, 3.0)
    vs, ctx = run(RULE, static, pl, facts=facts)  # type: ignore[arg-type]
    assert vs == [] and ctx.fab_applied == {}


def test_overlap_costs_one() -> None:
    static, pl, facts = pair(-MM // 2, 5.0, 1.0)
    vs, _ = run(RULE, static, pl, facts=facts)  # type: ignore[arg-type]
    assert vs[0].measured == 0 and vs[0].cost == 1.0


def test_opposite_sides_do_not_interact() -> None:
    parts = [Part("A1", at=(0, 0), half=HALF), Part("B1", at=(MM, 0), half=HALF, side=1)]
    static, pl, _ = build(parts)
    comps = {fp.key: {"height_mm": h} for fp, h in zip(static.footprints, (5.0, 1.0), strict=True)}
    assert run(RULE, static, pl, facts=simple_facts(static, comps))[0] == []


def test_bottom_pair_and_fix() -> None:
    static, pl, facts = pair(MM, 5.0, 1.0, side=1)
    vs, _ = run(RULE, static, pl, facts=facts)  # type: ignore[arg-type]
    assert vs[0].side == "bottom" and vs[0].discriminator == "cy/bottom"
    fix = RULE.fix_actions(vs[0])[0]
    assert fix.tool == "nudge" and fix.args["ref"] == "B1" and fix.args["dx_mm"] == pytest.approx(3.001)
    assert "mm apart" in RULE.hint(vs[0])


def test_height_field_is_used_when_facts_lack_the_part() -> None:
    parts = [
        Part("A1", at=(0, 0), half=HALF, height=5 * MM),
        Part("B1", at=(MM + MM, 0), half=HALF, height=MM),
    ]
    static, pl, _ = build(parts)
    vs, _ = run(RULE, static, pl, facts={})
    assert len(vs) == 1


def test_perturbation_tall_part_next_to_small_one_adds_one_pair() -> None:
    parts = [
        Part("A1", at=(0, 0), half=HALF),
        Part("B1", at=(20 * MM, 0), half=HALF),
        Part("C1", at=(40 * MM, 0), half=(5 * MM, 5 * MM)),
    ]
    static, pl, _ = build(parts)
    comps = {fp.key: {"height_mm": h} for fp, h in zip(static.footprints, (0.5, 0.5, 10.0), strict=True)}
    facts = simple_facts(static, comps)
    assert run(RULE, static, pl, facts=facts)[0] == []
    near = pl.with_pose(2, x=int(MM * 0.5 + 5 * MM + MM + 20 * MM))
    assert len(run(RULE, static, near, facts=facts)[0]) == 1


def test_translation_and_rot90_invariance() -> None:
    static, pl, facts = pair(MM, 5.0, 1.0)
    base = run(RULE, static, pl, facts=facts)[0]  # type: ignore[arg-type]
    for q in (
        Placement(pl.x + 1_234_567, pl.y - 7_654_321, pl.rot, pl.side, pl.locked, pl.outline),
        Placement(-pl.y, pl.x, pl.rot, pl.side, pl.locked, pl.outline),
    ):
        got = run(RULE, static, q, facts=facts)[0]  # type: ignore[arg-type]
        assert [(v.measured, v.cost) for v in got] == [(v.measured, v.cost) for v in base]


MOVE = st.tuples(
    st.integers(0, 4),
    st.integers(-8, 8),
    st.integers(-8, 8),
    st.sampled_from([0, 90_000, 30_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8), st.sampled_from([0.0, 0.5]))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]], fab_mm: float) -> None:
    parts = [
        Part("P1", at=(0, 0), half=(MM, MM)),
        Part("P2", at=(4 * MM, 0), half=(MM, MM // 2)),
        Part("P3", at=(-4 * MM, 3 * MM), half=(MM // 2, MM)),
        Part("P4", at=(2 * MM, 5 * MM), half=(MM, MM)),
        Part("P5", at=(-3 * MM, -4 * MM), half=(MM, MM)),
    ]
    static, pl, _ = build(parts)
    comps = {
        fp.key: {"height_mm": h} for fp, h in zip(static.footprints, (6.0, 1.0, 3.5, None, 0.5), strict=True)
    }
    facts = simple_facts(static, comps)
    moves = [move_of(pl, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, facts=facts, fab=fab(fab_mm) if fab_mm else None)


def test_pad_basis_is_not_default() -> None:
    assert RULE.params["fab_spacing_basis"].default == "courtyard"
    static, pl, facts = pair(0, None, None)
    assert prepared(RULE, static, pl, facts=facts, fab=fab(0.3)).pad_basis is False  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    facts = simple_facts(res.static)
    f = fab(0.3)
    a, _ = run(RULE, res.static, res.placement, res.routing, facts=facts, fab=f)
    b, _ = run(RULE, res.static, res.placement, res.routing, facts=facts, fab=f)
    assert a == b and all(v.cost is not None and 0 < v.cost <= 1 for v in a)


@pytest.mark.parametrize(("d", "fires"), [(800_000 - 1, True), (800_000, False), (800_000 + 1, False)])
def test_pad_basis_checks_pad_copper_gap(monkeypatch: pytest.MonkeyPatch, d: int, fires: bool) -> None:
    monkeypatch.setitem(dfa_space.PARAMS, "fab_spacing_basis", Param("pad", "none", "test"))  # type: ignore[index]
    parts = [
        Part("A1", [("1", 0, 0, "A")], at=(0, 0), half=HALF),
        Part("B1", [("1", 0, 0, "B")], at=(d, 0), half=HALF),
    ]
    static, pl, _ = build(parts)
    # 0.3 mm square pads: pad gap = d - 0.3 mm, fab value 0.5 mm (the courtyard term is off in this basis)
    vs, _ = run(RULE, static, pl, fab=fab(0.5))
    pads = [v for v in vs if v.discriminator.startswith("pad/")]
    assert bool(pads) is fires
    assert not [v for v in vs if v.discriminator.startswith("cy/")]
    if fires:
        assert (pads[0].measured, pads[0].limit) == (d - 300_000, 500_000)
    moves = [move_of(pl, 1, x=400_000), move_of(pl, 0, y=100_000, rot=90_000)]
    check_deltas(RULE, static, pl, moves, fab=fab(0.5))


def test_default_height_term_is_off_and_k_is_the_corpus_percentile(monkeypatch: pytest.MonkeyPatch) -> None:
    assert DEFAULT_K.default == 0.03 and "535" in DEFAULT_K.source
    monkeypatch.setitem(dfa_space.PARAMS, "height_term", ORIGINAL["height_term"])  # type: ignore[index]
    monkeypatch.setitem(dfa_space.PARAMS, "min_dh_mm", ORIGINAL["min_dh_mm"])  # type: ignore[index]
    assert ORIGINAL["height_term"].default is False and ORIGINAL["min_dh_mm"].default == 2.0
    monkeypatch.setitem(dfa_space.PARAMS, "k", DEFAULT_K)  # type: ignore[index]
    static, pl, _ = build([Part("A1", at=(0, 0), half=HALF), Part("B1", at=(MM + 10_000, 0), half=HALF)])
    comps = {fp.key: {"height_nm": h} for fp, h in zip(static.footprints, (11 * MM, MM), strict=True)}
    facts = simple_facts(static, comps)
    assert run(RULE, static, pl, facts=facts)[0] == []  # off: a tall part beside a small one is fine
    vs, _ = run(RULE, static, pl, facts=facts, params={"height_term": True})
    assert [(v.measured, v.limit) for v in vs] == [(10_000, 300_000)]  # 10 mm x 0.03


def test_height_nm_key_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    static, pl, _ = build(
        [Part("A1", at=(0, 0), half=HALF), Part("B1", at=(MM + 1_500_000 - 1, 0), half=HALF)]
    )
    comps = {fp.key: {"height_nm": h} for fp, h in zip(static.footprints, (11 * MM, MM), strict=True)}
    monkeypatch.setitem(dfa_space.PARAMS, "k", Param(0.15, "none", "test"))  # type: ignore[index]
    vs, _ = run(RULE, static, pl, facts=simple_facts(static, comps))
    assert [(v.measured, v.limit) for v in vs] == [(1_500_000 - 1, 1_500_000)]
