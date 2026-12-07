from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from prox_support import MM, Board, build, ctx, pad, part, run, with_placement

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.geometry import rotate, through_board
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Move, Violation
from copperlint.rules.builtin.timing_proxy import TimingProxy, TimingProxyMax
from copperlint.rules.registry import REGISTRY

SOFT = TimingProxy()
HARD = TimingProxyMax()
ROOT = Path(__file__).resolve().parents[4]
THICKNESS = 1_600_000


def group(nets: list[str], gid: str = "G1", status: str = "approved", **extra: Any) -> dict[str, Any]:
    return {
        "matched_groups": [
            {"id": gid, "nets": nets, "status": status, "provenance": {"source": "test"}, **extra}
        ]
    }


def two_nets(len1: int, len2: int, side: int = 0) -> Board:
    """A1 at the origin with both pads there; B1 holds the far ends, ``len1`` / ``len2`` to the right."""
    a = part(1, "A1", [pad("1", "N1"), pad("2", "N2")])
    b = part(2, "B1", [pad("1", "N1", (len1, 0)), pad("2", "N2", (len2, 0))])
    return build([(a, (0, 0, 0, 0)), (b, (0, 0, 0, side))])


def test_registered_with_their_tiers() -> None:
    assert REGISTRY.get("TIMING-PROXY").tier == "SOFT"
    assert REGISTRY.get("TIMING-PROXY-MAX").tier == "HARD"


@pytest.mark.parametrize(("extra", "fires"), [(-1, False), (0, False), (1, True)])
def test_spread_limit_is_strict(extra: int, fires: bool) -> None:
    b = two_nets(10 * MM, 12 * MM + extra)
    vs = run(SOFT, b, intent=group(["N1", "N2"], max_skew_mm=2.0))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.discriminator) == (2 * MM + 1, 2 * MM, "mm", "group:G1")
        assert v.cost == pytest.approx(1 / (2 * MM))
        assert v.extra["longest"] == "N2" and v.extra["shortest"] == "N1" and v.nets == ("N2", "N1")


def test_default_limit_is_five_percent_of_the_median_length() -> None:
    a = part(1, "A1", [pad("1", "N1"), pad("2", "N2"), pad("3", "N3")])
    b = part(
        2, "B1", [pad("1", "N1", (10 * MM, 0)), pad("2", "N2", (11 * MM, 0)), pad("3", "N3", (12 * MM, 0))]
    )
    board = build([(a, (0, 0, 0, 0)), (b, (0, 0, 0, 0))])
    (v,) = run(SOFT, board, intent=group(["N1", "N2", "N3"]))
    assert (v.measured, v.limit) == (2 * MM, 550_000)  # median 11 mm, 5 %
    assert run(SOFT, board, intent=group(["N1", "N2", "N3"]), params={"skew_fraction": 0.2}) == []


def test_manhattan_versus_straight_line_and_diagonals() -> None:
    a = part(1, "A1", [pad("1", "N1"), pad("2", "N2")])
    b = part(2, "B1", [pad("1", "N1", (3 * MM, 4 * MM)), pad("2", "N2", (7 * MM, 0))])
    board = build([(a, (0, 0, 0, 0)), (b, (0, 0, 0, 0))])
    intent = group(["N1", "N2"], max_skew_mm=0.5)
    assert run(SOFT, board, intent=intent) == []  # 7 mm and 7 mm
    (v,) = run(SOFT, board, intent=intent, params={"metric": "euclidean"})
    assert v.measured == 2 * MM  # 5 mm and 7 mm


@pytest.mark.parametrize(("limit", "fires"), [(5.0, False), (4.999, True)])
def test_hard_uses_the_straight_line_lower_bound(limit: float, fires: bool) -> None:
    a = part(1, "A1", [pad("1", "N1"), pad("2", "N2")])
    b = part(2, "B1", [pad("1", "N1", (3 * MM, 4 * MM)), pad("2", "N2", (1 * MM, 0))])
    board = build([(a, (0, 0, 0, 0)), (b, (0, 0, 0, 0))])
    vs = run(HARD, board, intent=group(["N1", "N2"], max_length_mm=limit))
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.magnitude, v.cost) == (5 * MM, 4_999_000, 1000, None)
        assert v.discriminator == "group:G1|net:N1" and v.nets == ("N1",)


def test_opposite_sides_add_the_board_thickness() -> None:
    same = run(SOFT, two_nets(10 * MM, 12 * MM), intent=group(["N1", "N2"], max_skew_mm=0.5))
    flipped = two_nets(10 * MM, 12 * MM, side=1)
    assert run(SOFT, flipped, intent=group(["N1", "N2"], max_skew_mm=0.5))[0].measured == same[0].measured
    mixed = build(
        [
            (part(1, "A1", [pad("1", "N1"), pad("2", "N2")]), (0, 0, 0, 0)),
            (part(2, "B1", [pad("1", "N1", (10 * MM, 0))]), (0, 0, 0, 1)),
            (part(3, "C1", [pad("1", "N2", (10 * MM, 0))]), (0, 0, 0, 0)),
        ]
    )
    (v,) = run(SOFT, mixed, intent=group(["N1", "N2"], max_skew_mm=0.5))
    assert v.measured == THICKNESS
    by_net = {h.nets[0]: h for h in run(HARD, mixed, intent=group(["N1", "N2"], max_length_mm=9.9))}
    assert by_net["N1"].measured == through_board((0, 0), 0, (10 * MM, 0), 1, THICKNESS)
    assert by_net["N2"].measured == 10 * MM


def test_chain_through_a_series_part_adds_both_nets() -> None:
    a = part(1, "A1", [pad("1", "D1"), pad("2", "E1")])
    r1 = part(2, "R1", [pad("1", "D1", (-1 * MM, 0)), pad("2", "D1B", (1 * MM, 0))])
    z = part(3, "B1", [pad("1", "D1B", (0, 0)), pad("2", "E1", (14 * MM, 0))])
    board = build([(a, (0, 0, 0, 0)), (r1, (5 * MM, 0, 0, 0)), (z, (9 * MM, 0, 0, 0))])
    intent = group(["D1+D1B", "E1"], max_skew_mm=0.5)
    # D1 pads: A1 (0) and R1.1 (4 mm) -> 4; D1B: R1.2 (6 mm) to B1.1 (9 mm) -> 3; chain 7 mm; E1: 0 to 23 mm
    (v,) = run(SOFT, board, intent=intent)
    assert v.measured == 16 * MM and v.nets == ("E1", "D1+D1B")


def test_missing_proposed_and_degenerate_entries() -> None:
    board = two_nets(10 * MM, 12 * MM)
    c = ctx(SOFT)
    assert SOFT.violations(board.static, board.placement, board.routing, {}, c) == []
    assert c.not_applicable_reason is not None
    c = ctx(SOFT)
    SOFT.violations(board.static, board.placement, board.routing, group(["N1", "N2"], status="proposed"), c)
    assert c.not_applicable_reason is not None
    c = ctx(SOFT)
    vs = SOFT.violations(
        board.static, board.placement, board.routing, group(["N1", "NOPE", "N2"], max_skew_mm=1), c
    )
    assert [v.measured for v in vs] == [2 * MM] and [u.kind for u in c.unknowns] == [
        "TIMING-PROXY:net_missing"
    ]
    one = build(
        [
            (part(1, "A1", [pad("1", "N1"), pad("2", "N2")]), (0, 0, 0, 0)),
            (part(2, "B1", [pad("1", "N1", (MM, 0))]), (0, 0, 0, 0)),
        ]
    )
    c = ctx(SOFT)
    assert SOFT.violations(one.static, one.placement, one.routing, group(["N1", "N2"]), c) == []
    assert [u.kind for u in c.unknowns] == ["TIMING-PROXY:degenerate_net"]
    c = ctx(HARD)
    HARD.violations(board.static, board.placement, board.routing, group(["N1", "N2"]), c)
    assert c.not_applicable_reason is not None


# --------------------------------------------------------------------------- metamorphic and perturbation


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.rule, v.ids, v.discriminator, v.measured, v.limit, v.cost, v.magnitude) for v in vs)


def moved_board(b: Board, dx: int, dy: int) -> Board:
    p = b.placement
    return with_placement(
        b,
        [int(x) + dx for x in p.x],
        [int(y) + dy for y in p.y],
        list(map(int, p.rot)),
        list(map(int, p.side)),
    )


def test_translation_quarter_turn_and_renaming_change_nothing() -> None:
    b = two_nets(10 * MM, 12 * MM + 5)
    intent = group(["N1", "N2"], max_skew_mm=1.0, max_length_mm=11.5)
    base = [key(run(r, b, intent=intent)) for r in (SOFT, HARD)]
    assert all(len(k) == 1 for k in base)
    moved = moved_board(b, 1_234_567, -7_654_321)
    assert [key(run(r, moved, intent=intent)) for r in (SOFT, HARD)] == base
    p = b.placement
    pts = [rotate((int(x), int(y)), 90_000) for x, y in zip(p.x, p.y, strict=True)]
    turned = with_placement(
        b,
        [q[0] for q in pts],
        [q[1] for q in pts],
        [(int(r) + 90_000) % 360_000 for r in p.rot],
        list(map(int, p.side)),
    )
    assert [key(run(r, turned, intent=intent)) for r in (SOFT, HARD)] == base


def test_moving_the_receiver_changes_every_net_through_it_by_at_most_the_move() -> None:
    b = two_nets(10 * MM, 12 * MM)
    intent = group(["N1", "N2"], max_skew_mm=1.0)
    before = run(SOFT, b, intent=intent)[0].measured
    p = b.placement
    row = b.rows["B1"]
    xs = [int(x) + (10 * MM if i == row else 0) for i, x in enumerate(p.x)]
    after_board = with_placement(b, xs, list(map(int, p.y)), list(map(int, p.rot)), list(map(int, p.side)))
    # both nets grow by 10 mm exactly, the spread stays 2 mm
    assert run(SOFT, after_board, intent=intent)[0].measured == before
    # a group part that is not in the group does not matter
    other = build(
        [
            (part(1, "A1", [pad("1", "N1"), pad("2", "N2")]), (0, 0, 0, 0)),
            (part(2, "B1", [pad("1", "N1", (10 * MM, 0)), pad("2", "N2", (12 * MM, 0))]), (0, 0, 0, 0)),
            (part(3, "C1", [pad("1", "N9", (0, 0))]), (50 * MM, 50 * MM, 0, 0)),
        ]
    )
    assert key(run(SOFT, other, intent=intent)) == key(run(SOFT, b, intent=intent))


def three_part_board() -> Board:
    a = part(1, "A1", [pad("1", "N1"), pad("2", "N2")])
    b = part(2, "B1", [pad("1", "N1", (10 * MM, 0)), pad("2", "N2", (12 * MM, 0))])
    c = part(3, "C1", [pad("1", "N1", (0, 3 * MM)), pad("2", "N3", (1 * MM, 0))])
    d = part(4, "D1", [pad("1", "N3", (0, 0)), pad("2", "N2", (0, 2 * MM))])
    return build(
        [(a, (0, 0, 0, 0)), (b, (0, 0, 0, 0)), (c, (4 * MM, 4 * MM, 0, 0)), (d, (-6 * MM, 1 * MM, 0, 0))]
    )


INTENT = group(["N1", "N2", "N3"], max_skew_mm=1.5, max_length_mm=11.0)


@given(
    st.lists(
        st.tuples(
            st.lists(st.integers(0, 3), min_size=1, max_size=2, unique=True),
            st.lists(
                st.tuples(
                    st.integers(-20, 20),
                    st.integers(-20, 20),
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
def test_full_evaluation_equals_sum_of_deltas(moves: list[Any]) -> None:
    b = three_part_board()
    c_soft, c_hard = ctx(SOFT), ctx(HARD)

    def totals(board: Board) -> tuple[float, int, int]:
        soft = SOFT.violations(board.static, board.placement, board.routing, INTENT, ctx(SOFT))
        hard = HARD.violations(board.static, board.placement, board.routing, INTENT, ctx(HARD))
        return (
            9 * math.fsum(v.cost or 0 for v in soft),
            len(hard),
            sum(v.magnitude or 0 for v in hard),
        )

    s_state = SOFT.prepare(b.static, b.placement, b.routing, INTENT, c_soft)
    h_state = HARD.prepare(b.static, b.placement, b.routing, INTENT, c_hard)
    before = totals(b)
    soft = 0.0
    count = mag = 0
    cur = b
    for rows, poses in moves:
        n = len(rows)
        move = Move(tuple(rows), *(tuple(p[i] * (MM if i < 2 else 1) for p in poses[:n]) for i in range(4)))
        soft += SOFT.delta_cost(s_state, move).soft
        dh = HARD.delta_cost(h_state, move)
        count += dh.hard_count
        mag += dh.hard_magnitude
        s_state = SOFT.apply(s_state, move)
        h_state = HARD.apply(h_state, move)
        pl = cur.placement
        x, y, r, s = (list(map(int, a)) for a in (pl.x, pl.y, pl.rot, pl.side))
        for i, row in enumerate(rows):
            x[row], y[row], r[row], s[row] = move.x[i], move.y[i], move.rot[i], move.side[i]
        cur = with_placement(cur, x, y, r, s)
    after = totals(cur)
    assert after[0] - before[0] == pytest.approx(soft, abs=1e-9)
    assert (after[1] - before[1], after[2] - before[2]) == (count, mag)
    fresh = SOFT.prepare(cur.static, cur.placement, cur.routing, INTENT, ctx(SOFT))
    assert fresh.values == s_state.values  # type: ignore[attr-defined]


def test_hint_fix_and_counts() -> None:
    b = two_nets(10 * MM, 14 * MM)
    intent = group(["N1", "N2"], max_skew_mm=1.0, max_length_mm=12.0)
    (v,) = run(SOFT, b, intent=intent)
    assert "G1" in SOFT.hint(v) and SOFT.fix_actions(v)[0].tool == "move_to"
    (h,) = run(HARD, b, intent=intent)
    assert "N2" in HARD.hint(h) and HARD.fix_actions(h)[0].tool == "move_to"
    assert SOFT.instance_counts(b.static, b.placement, b.routing, intent, ctx(SOFT), [v]) == (1, 1)
    assert HARD.instance_counts(b.static, b.placement, b.routing, intent, ctx(HARD), [h]) == (2, 1)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    nets = sorted({p.net for fp in res.static.footprints for p in fp.pads if p.net})[:4]
    intent = group(nets, max_skew_mm=1.0, max_length_mm=30.0) if len(nets) >= 2 else {}
    for rule in (SOFT, HARD):
        first = rule.violations(res.static, res.placement, res.routing, intent, ctx(rule))
        second = rule.violations(res.static, res.placement, res.routing, intent, ctx(rule))
        assert first == second
