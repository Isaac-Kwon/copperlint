import random
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from soft_board_builder import MM, Part, build, check_deltas, move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.geometry import segments_cross
from copperlint.core.model import Placement, Routing
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.cross import Cross, mst_pairs
from copperlint.rules.registry import REGISTRY

RULE = Cross()
ROOT = Path(__file__).resolve().parents[4]


def seg_parts(
    a: tuple[tuple[int, int], tuple[int, int]], b: tuple[tuple[int, int], tuple[int, int]]
) -> list[Part]:
    """Four one-pad parts: net A over segment a, net B over segment b (positions are pad centres)."""
    out = []
    for n, (p, q) in (("A", a), ("B", b)):
        out.append(Part(f"{n}1", [("1", 0, 0, n)], at=p))
        out.append(Part(f"{n}2", [("1", 0, 0, n)], at=q))
    return out


X_A = ((0, 0), (2 * MM, 2 * MM))


def test_registered() -> None:
    assert "CROSS" in REGISTRY


def test_x_crosses_once() -> None:
    static, pl, _ = build(seg_parts(X_A, ((0, 2 * MM), (2 * MM, 0))))
    vs, _ = run(RULE, static, pl)
    assert len(vs) == 1
    v = vs[0]
    # one aggregate: the count of crossing edge pairs over the two routable nets
    assert (v.measured, v.limit, v.cost, v.nets, v.discriminator) == (1, None, 0.5, ("A", "B"), "total")
    assert v.at == (MM, MM) and v.ids == () and v.refs == ()
    (pair,) = v.extra["pairs"]
    assert (pair["nets"], pair["count"], pair["at"]) == (("A", "B"), 1, (MM, MM))
    assert pair["refs"] == ("A1", "A2", "B1", "B2")


@pytest.mark.parametrize(("dx", "expected"), [(-1, 0), (0, 0), (1, 1)])
def test_touch_and_one_nm_shift(dx: int, expected: int) -> None:
    # net B ends at (1 mm + dx, 1 mm); segment A is y = x, so the end is on A (dx = 0), above or below it
    static, pl, _ = build(seg_parts(X_A, ((0, 2 * MM), (MM + dx, MM))))
    assert len(run(RULE, static, pl)[0]) == expected


def test_collinear_overlap_and_t_junction() -> None:
    static, pl, _ = build(seg_parts(((0, 0), (2 * MM, 0)), ((MM, 0), (3 * MM, 0))))
    assert run(RULE, static, pl)[0] == []
    static, pl, _ = build(seg_parts(((0, 0), (2 * MM, 0)), ((MM, 0), (MM, 2 * MM))))
    assert run(RULE, static, pl)[0] == []


def test_mst_tie_order_on_square() -> None:
    assert mst_pairs([(0, 0), (MM, 0), (0, MM), (MM, MM)]) == [(0, 1), (0, 2), (1, 3)]
    assert mst_pairs([(5, 5)]) == [] and mst_pairs([]) == []


def kruskal_ref(pts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    edges = sorted(
        ((pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2, i, j)
        for i in range(len(pts))
        for j in range(i + 1, len(pts))
    )
    parent = list(range(len(pts)))

    def find(a: int) -> int:
        while parent[a] != a:
            a = parent[a]
        return a

    out = []
    for _, i, j in edges:
        if find(i) != find(j):
            parent[find(i)] = find(j)
            out.append((i, j))
    return out


@settings(max_examples=30, deadline=None)
@given(st.integers(0, 10_000), st.sampled_from([5, 20, 66, 90]), st.sampled_from([3, 50]))
def test_prim_equals_kruskal_and_tree_is_planar(seed: int, n: int, span: int) -> None:
    rng = random.Random(seed)
    pts = [
        (rng.randrange(span) * 1000, rng.randrange(span) * 1000) for _ in range(n)
    ]  # many ties and duplicates
    tree = mst_pairs(pts)
    assert sorted(tree) == sorted(kruskal_ref(pts))
    segs = [(pts[i], pts[j]) for i, j in tree if pts[i] != pts[j]]
    assert not any(segments_cross(*a, *b) for k, a in enumerate(segs) for b in segs[k + 1 :])


def test_plane_nets_excluded() -> None:
    parts = [
        Part("A1", [("1", 0, 0, "GND")], at=(0, 0)),
        Part("A2", [("1", 0, 0, "GND")], at=(2 * MM, 2 * MM)),
        Part("B1", [("1", 0, 0, "B")], at=(0, 2 * MM)),
        Part("B2", [("1", 0, 0, "B")], at=(2 * MM, 0)),
    ]
    static, pl, _ = build(parts)
    assert run(RULE, static, pl)[0] == []


def test_rotating_a_two_pad_part_creates_one_crossing_and_back_fixes_it() -> None:
    parts = [
        Part("R1", [("1", -MM, 0, "A"), ("2", MM, 0, "B")], at=(0, 0)),
        Part("R2", [("1", -MM, 0, "A"), ("2", MM, 0, "B")], at=(0, 3 * MM)),
        Part("R3", [("1", -MM, 0, "C"), ("2", MM, 0, "D")], at=(10 * MM, 0)),
    ]
    static, pl, _ = build(parts)
    assert run(RULE, static, pl)[0] == []
    flipped = pl.with_pose(1, rot=180_000)  # A and B pads of R2 swap places: A and B edges now cross
    vs, _ = run(RULE, static, flipped)
    assert [v.measured for v in vs] == [1] and vs[0].nets == ("A", "B")
    fixes = RULE.fix_actions(vs[0])
    assert {(f.tool, f.args["ref"], f.args["rot_deg"]) for f in fixes} == {
        ("rotate", "R1", 180.0),
        ("rotate", "R2", 0.0),
    }


def test_rotate_one_part_of_clean_pair_changes_by_hand_count() -> None:
    static, pl, _ = build(seg_parts(((0, 0), (2 * MM, 0)), ((0, MM), (2 * MM, MM))))
    assert run(RULE, static, pl)[0] == []
    state = prepared(RULE, static, pl, weight=3.0)
    mv = move_of(pl, 3, x=0, y=MM)  # B2 onto B1's place: B shrinks to a point, no edge, no crossing
    assert RULE.delta_cost(state, mv).soft == 0.0
    mv = move_of(
        pl, 3, x=MM, y=-MM
    )  # B2 above... crosses nothing; A edge y=0 vs B (0,1mm)-(1mm,-1mm): crossing
    assert RULE.delta_cost(state, mv).soft == 1.5  # weight 3 x one crossing / two nets


def test_every_n_total_cost_matches_deltas() -> None:
    static, pl, _ = build(seg_parts(X_A, ((0, 2 * MM), (2 * MM, 0))))
    s0 = prepared(RULE, static, pl, weight=2.0)
    assert RULE.total_cost(s0) == 1.0 and RULE.every_n == 50 and RULE.every_n_of(s0) == 50
    mv = move_of(pl, 3, x=2 * MM, y=3 * MM)
    d = RULE.delta_cost(s0, mv).soft
    assert RULE.total_cost(RULE.apply(s0, mv)) == RULE.total_cost(s0) + d == 0.0


def test_translation_and_rot90_invariance() -> None:
    static, pl, _ = build(seg_parts(X_A, ((0, 2 * MM), (2 * MM, 0))))
    base = run(RULE, static, pl)[0]
    shifted = Placement(pl.x + 1_234_567, pl.y - 7_654_321, pl.rot, pl.side, pl.locked, pl.outline)
    s = run(RULE, static, shifted)[0]
    assert [(v.measured, v.cost) for v in s] == [(v.measured, v.cost) for v in base]
    rotated = Placement(-pl.y, pl.x, pl.rot, pl.side, pl.locked, pl.outline)
    r = run(RULE, static, rotated)[0]
    assert [(v.measured, v.cost) for v in r] == [(v.measured, v.cost) for v in base]


MOVE = st.tuples(
    st.integers(0, 6),
    st.integers(-6, 6),
    st.integers(-6, 6),
    st.sampled_from([0, 90_000, 180_000, 270_000, 45_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    parts = [
        Part("P1", [("1", -MM, 0, "A"), ("2", MM, 0, "B")], at=(0, 0)),
        Part("P2", [("1", -MM, 0, "B"), ("2", MM, 0, "C")], at=(3 * MM, 1 * MM)),
        Part("P3", [("1", -MM, 0, "C"), ("2", MM, 0, "A")], at=(-2 * MM, 4 * MM)),
        Part("P4", [("1", 0, 0, "A"), ("2", MM, MM, "D"), ("3", MM, -MM, "B")], at=(5 * MM, -3 * MM)),
        Part("P5", [("1", 0, 0, "D"), ("2", MM, 0, "C"), ("3", 0, MM, "GND")], at=(-4 * MM, -2 * MM)),
        Part("P6", [("1", 0, 0, "D"), ("2", 0, MM, "E")], at=(1 * MM, 6 * MM)),
        Part("P7", [("1", 0, 0, "E"), ("2", MM, 0, "GND")], at=(-6 * MM, 2 * MM)),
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
    assert a == b
    assert all(v.measured >= 1 and v.nets[0] < v.nets[1] for v in a)


def _comb(n: int) -> list[Part]:
    """``n`` horizontal nets H0..H(n-1) crossed by ``n`` vertical nets V0..V(n-1): n * n crossing pairs."""
    out: list[Part] = []
    for k in range(n):
        y = (k + 1) * MM
        out += [
            Part(f"H{k}a", [("1", 0, 0, f"H{k}")], at=(0, y)),
            Part(f"H{k}b", [("1", 0, 0, f"H{k}")], at=((n + 1) * MM, y)),
        ]
        x = (k + 1) * MM
        out += [
            Part(f"V{k}a", [("1", 0, 0, f"V{k}")], at=(x, 0)),
            Part(f"V{k}b", [("1", 0, 0, f"V{k}")], at=(x, (n + 1) * MM)),
        ]
    return out


def test_many_crossings_stay_one_violation_with_the_worst_pairs_in_extra() -> None:
    static, pl, _ = build(_comb(5))
    vs, _ = run(RULE, static, pl)
    (v,) = vs
    assert v.measured == 25 and v.extra["pair_count"] == 25 and v.extra["nets_involved"] == 10
    assert v.cost == pytest.approx(25 / 10)
    assert len(v.extra["pairs"]) == 10  # top ten only
    assert [p["nets"] for p in v.extra["pairs"][:2]] == [("H0", "V0"), ("H0", "V1")]  # equal counts: by name
    assert RULE.instance_counts(
        static, pl, Routing(), {}, RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static)), vs
    ) == (10, 10)
    assert "25 ratsnest crossings between 25 net pairs" in RULE.hint(v)
    assert RULE.fix_actions(v)  # at least the placer


def test_the_full_cost_is_still_the_sum_of_deltas_for_the_aggregate() -> None:
    static, pl, _ = build(_comb(3))
    state = prepared(RULE, static, pl, weight=3.0)
    full = 3.0 * run(RULE, static, pl)[0][0].cost  # type: ignore[operator]
    assert RULE.total_cost(state) == pytest.approx(full)
    mv = move_of(pl, 0, x=5 * MM, y=9 * MM)
    after = RULE.apply(state, mv)
    pl2 = pl.with_pose(0, x=5 * MM, y=9 * MM)
    vs = run(RULE, static, pl2)[0]
    expect = 3.0 * (vs[0].cost if vs else 0.0)  # type: ignore[operator]
    assert RULE.total_cost(state) + RULE.delta_cost(state, mv).soft == pytest.approx(expect)
    assert RULE.total_cost(after) == pytest.approx(expect)


def test_no_crossing_no_violation() -> None:
    static, pl, _ = build(seg_parts(((0, 0), (2 * MM, 0)), ((0, MM), (2 * MM, MM))))
    assert run(RULE, static, pl)[0] == []
