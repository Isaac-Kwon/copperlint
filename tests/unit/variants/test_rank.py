import random
from dataclasses import replace

from copperlint.solver.place.route_score import RankedSeed, rank_key
from copperlint.solver.variants.rank import Candidate, coarse_key, rank


def cand(
    i: int,
    hard: int = 0,
    mag: float = 0.0,
    soft: float = 1.0,
    open_: int = 0,
    strategy: str = "seed",
    **kw: object,
) -> Candidate:
    return Candidate(f"va-{i:010x}", strategy, i, "ready", hard, mag, soft, open_, **kw)  # type: ignore[arg-type]


def test_key_order_hard_then_mag_then_open_then_soft() -> None:
    cs = [cand(1, soft=0.5, open_=3), cand(2, open_=1, soft=9.0), cand(3, hard=1), cand(4, hard=0, mag=0.2)]
    assert [r.candidate.id for r in rank(cs, 0)] == [cs[1].id, cs[0].id, cs[3].id, cs[2].id]
    assert [r.rank for r in rank(cs, 0)] == [1, 2, 3, 4]


def test_first_four_equal_route_score_rank_key() -> None:
    class R:  # the fields rank_key reads
        def __init__(self, c: Candidate) -> None:
            self.key_after = (c.hard, c.hard_mag, c.soft)
            self.route_score = type("S", (), {"unrouted": c.coarse_open})()

    cs = [cand(i, hard=i % 2, mag=(i % 3) * 0.1, soft=float(i % 5), open_=i % 4) for i in range(1, 30)]
    by_ours = sorted(cs, key=coarse_key)
    by_theirs = sorted(cs, key=lambda c: rank_key(RankedSeed(c.seed, R(c))))  # type: ignore[arg-type]
    assert [c.id for c in by_ours] == [c.id for c in by_theirs]


def test_order_ignores_other_fields() -> None:
    cs = [
        cand(i, hard=i % 2, soft=float(i % 3), open_=i % 4, strategy=("seed", "rotations")[i % 2])
        for i in range(1, 20)
    ]
    want = [r.candidate.id for r in rank(cs, 0)]
    shuffled = cs[:]
    random.Random(3).shuffle(shuffled)
    assert [r.candidate.id for r in rank(shuffled, 0)] == want


def test_routed_resort_in_slots() -> None:
    a = cand(1, open_=0, route_open=5)
    b = cand(2, open_=1, route_open=0)
    c = cand(3, open_=2)
    out = rank([a, b, c], 2)
    assert [r.candidate.id for r in out] == [b.id, a.id, c.id]
    assert [r.basis for r in out] == ["routed", "routed", "coarse"]
    assert [r.candidate.id for r in rank([a, b, c], 0)] == [a.id, b.id, c.id]


def test_routed_uses_routed_lint() -> None:
    a = cand(1, open_=0, route_open=0, routed_hard=2, routed_hard_mag=1.0)
    b = cand(2, open_=1, route_open=3, routed_hard=0)
    assert [r.candidate.id for r in rank([a, b], 2)] == [b.id, a.id]


def test_failed_and_capped_last() -> None:
    ok = cand(1, hard=5)
    bad = replace(cand(2), status="failed")
    cap = replace(cand(3), status="capped")
    out = rank([bad, cap, ok], 0)
    assert [r.candidate.id for r in out] == [ok.id, bad.id, cap.id]
    assert [r.rank for r in out] == [1, 2, 3]


def test_ties_break_by_strategy_seed_id() -> None:
    x = cand(5, strategy="rotations")
    y = cand(6, strategy="seed")
    assert [r.candidate.id for r in rank([x, y], 0)] == [y.id, x.id]
